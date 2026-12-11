"""macOS only: the sandboxed reader locks itself (docs/SANDBOX-PLAN.md, Phase 0).

Called by `planetpdf/reader.py` after it has loaded its libraries and before it reads a byte of
input: Apple's `sandbox_init` with a deny-by-default profile (the same engine as the App Sandbox;
the API is marked deprecated but is what Chrome and Firefox still use). Allowed: reading the
reader's own program folders and the system's libraries; everything else (the user's files, the
network, starting programs, other processes) is refused. The pipes it was started with stay open.
Also 4 GB of memory at most and no core dumps.

**Written on Windows; first tried on a Mac 2026-12-10** (the 1.0.16 Mac build: see `mac_folders`). The built Mac app may later sign
`planetpdf-reader` with the App Sandbox entitlement as well.

Per-OS code because no cross-platform library does this; `core/sandbox.start_reader` is the one
entry point.
"""

from __future__ import annotations

import ctypes
import os

from planetpdf.core.linux_sandbox import readable_folders  # (the same rule; that module loads only libc)

ADDRESS_SPACE = 4 << 30


def _quote(path: str) -> str:
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def profile(folders: list[str]) -> str:
    reads = " ".join(f"(subpath {_quote(f)})" for f in folders)
    return f"""(version 1)
(deny default)
(allow file-read* {reads}
    (subpath "/usr/lib") (subpath "/System/Library") (subpath "/Library/Apple/System")
    (literal "/dev/urandom") (literal "/dev/null"))
(allow file-read-metadata)
(allow sysctl-read)
(allow mach-lookup (global-name "com.apple.system.logger"))
"""


def mac_folders() -> list[str]:
    """`readable_folders`, plus the whole app bundle's Contents when the reader runs from one
    (tried 2026-12-10: PyInstaller's Contents/Frameworks holds links into Contents/Resources, and
    the sandbox checks where a link points, so base_library.zip was refused)."""
    import sys

    folders = set(readable_folders())
    program = os.path.realpath(sys.executable)
    marker = ".app/Contents/"
    if getattr(sys, "frozen", False) and marker in program:
        folders.add(program[:program.index(marker) + len(marker) - 1])
    return sorted(folders)


def lock_self() -> dict:
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        resource.setrlimit(resource.RLIMIT_AS, (ADDRESS_SPACE, ADDRESS_SPACE))
    except (ValueError, OSError):
        pass
    library = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    library.sandbox_init.argtypes = [ctypes.c_char_p, ctypes.c_uint64, ctypes.POINTER(ctypes.c_char_p)]
    library.sandbox_init.restype = ctypes.c_int
    library.sandbox_free_error.argtypes = [ctypes.c_char_p]
    error = ctypes.c_char_p()
    folders = mac_folders()
    if library.sandbox_init(profile(folders).encode("utf-8"), 0, ctypes.byref(error)):
        message = error.value.decode("utf-8", "replace") if error.value else os.strerror(ctypes.get_errno())
        return {"locked": False, "how": "", "reason": f"sandbox_init refused: {message}"}
    return {"locked": True, "how": "macOS sandbox (deny by default)", "reason": ""}
