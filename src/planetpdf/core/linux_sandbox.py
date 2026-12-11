"""Linux only: the sandboxed reader locks itself (docs/SANDBOX-PLAN.md, Phase 0).

Called by `planetpdf/reader.py` after it has loaded its libraries and before it reads a byte of
input. Three layers, all from the kernel, through ctypes (no new library):
- **no new privileges** (PR_SET_NO_NEW_PRIVS): nothing it starts can gain rights (setuid);
- **Landlock** (kernel 5.13+): it may only *read* its own program's folders; no other file can be
  read, written, made, or removed; on kernels with Landlock ABI 4+ it may not connect or listen on
  TCP, and with ABI 6+ it may not signal other processes or reach abstract UNIX sockets;
- **seccomp**: the calls that open sockets, connect, start programs, or touch other processes'
  memory fail with EPERM; any other system-call convention (x32, 32-bit) ends the process.
And limits: 4 GB of address space, no core dumps.

Per-OS code because no cross-platform library does this (shared rule: cross-platform first;
`core/sandbox.start_reader` is the one entry point).
"""

from __future__ import annotations

import ctypes
import os
import platform
import struct
import sys

ADDRESS_SPACE = 4 << 30
PR_SET_NO_NEW_PRIVS = 38
PR_SET_SECCOMP = 22
SECCOMP_MODE_FILTER = 2
# Landlock (include/uapi/linux/landlock.h); the system-call numbers are the same on x86-64 and ARM64
SYS_LANDLOCK_CREATE_RULESET, SYS_LANDLOCK_ADD_RULE, SYS_LANDLOCK_RESTRICT_SELF = 444, 445, 446
LANDLOCK_CREATE_RULESET_VERSION = 1
LANDLOCK_RULE_PATH_BENEATH = 1
FS_EXECUTE, FS_READ_FILE, FS_READ_DIR = 1 << 0, 1 << 2, 1 << 3
FS_BY_ABI = {1: (1 << 13) - 1, 2: (1 << 14) - 1, 3: (1 << 15) - 1, 4: (1 << 15) - 1, 5: (1 << 16) - 1}
NET_BIND_TCP, NET_CONNECT_TCP = 1, 2
SCOPE_ABSTRACT_UNIX_SOCKET, SCOPE_SIGNAL = 1, 2
O_PATH, O_CLOEXEC = 0o10000000, 0o2000000
# seccomp
AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
DENIED = {  # socket, socketpair, connect, bind, listen, accept, accept4, execve, execveat, ptrace,
            # process_vm_readv, process_vm_writev
    "x86_64": (41, 53, 42, 49, 50, 43, 288, 59, 322, 101, 310, 311),
    "aarch64": (198, 199, 203, 200, 201, 202, 242, 221, 281, 117, 270, 271),
}
X32_BIT = 0x40000000
BPF_LD_W_ABS, BPF_JEQ_K, BPF_JGE_K, BPF_RET_K = 0x20, 0x15, 0x35, 0x06
RET_ALLOW, RET_KILL_PROCESS, RET_EPERM = 0x7FFF0000, 0x80000000, 0x00050000 | 1

_loaded = None


def _c():
    """libc, loaded on first use (this module is imported, never used, on other systems)."""
    global _loaded
    if _loaded is None:
        _loaded = ctypes.CDLL(None, use_errno=True)
        _loaded.syscall.restype = ctypes.c_long
        _loaded.prctl.restype = ctypes.c_int
    return _loaded


class _Filter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_uint16), ("jt", ctypes.c_uint8), ("jf", ctypes.c_uint8), ("k", ctypes.c_uint32)]


class _Program(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(_Filter))]


def _error(what: str) -> OSError:
    number = ctypes.get_errno()
    return OSError(number, f"{what}: {os.strerror(number)}")


def readable_folders() -> list[str]:
    """What the reader may still read once locked: its own program (built: the folder holding the
    program and its parts, inside the AppImage's mount when it runs from one) or, from source,
    Python and the folders on its path."""
    folders = {os.path.dirname(os.path.realpath(sys.executable))}
    if getattr(sys, "frozen", False):
        folders.add(os.path.realpath(getattr(sys, "_MEIPASS", folders.copy().pop())))
    else:
        folders |= {os.path.realpath(p) for p in (sys.prefix, sys.base_prefix, *sys.path) if p}
    return sorted(f for f in folders if os.path.isdir(f))


def landlock(folders: list[str]) -> int:
    """Apply Landlock; returns its ABI version. Raises OSError when the kernel has none."""
    abi = _c().syscall(SYS_LANDLOCK_CREATE_RULESET, None, ctypes.c_size_t(0),
                        ctypes.c_uint32(LANDLOCK_CREATE_RULESET_VERSION))
    if abi < 1:
        raise _error("Landlock isn't available")
    fs = FS_BY_ABI.get(abi, FS_BY_ABI[5])
    net = (NET_BIND_TCP | NET_CONNECT_TCP) if abi >= 4 else 0
    scoped = (SCOPE_ABSTRACT_UNIX_SOCKET | SCOPE_SIGNAL) if abi >= 6 else 0
    attr = struct.pack("<QQQ", fs, net, scoped)[:8 if abi < 4 else 16 if abi < 6 else 24]
    buffer = ctypes.create_string_buffer(attr, len(attr))
    ruleset = _c().syscall(SYS_LANDLOCK_CREATE_RULESET, buffer, ctypes.c_size_t(len(attr)), ctypes.c_uint32(0))
    if ruleset < 0:
        raise _error("landlock_create_ruleset")
    try:
        for folder in folders:
            fd = os.open(folder, O_PATH | O_CLOEXEC)
            try:
                rule = ctypes.create_string_buffer(struct.pack("<Qi", FS_READ_FILE | FS_READ_DIR | FS_EXECUTE, fd), 12)
                if _c().syscall(SYS_LANDLOCK_ADD_RULE, ctypes.c_int(ruleset), ctypes.c_int(LANDLOCK_RULE_PATH_BENEATH),
                                 rule, ctypes.c_uint32(0)) < 0:
                    raise _error(f"landlock_add_rule {folder}")
            finally:
                os.close(fd)
        if _c().syscall(SYS_LANDLOCK_RESTRICT_SELF, ctypes.c_int(ruleset), ctypes.c_uint32(0)) < 0:
            raise _error("landlock_restrict_self")
    finally:
        os.close(ruleset)
    return abi


def seccomp() -> None:
    machine = platform.machine()
    if machine not in DENIED:
        raise OSError(f"no seccomp filter for {machine}")
    denied = DENIED[machine]
    code = [
        (BPF_LD_W_ABS, 0, 0, 4),                       # the calling convention
        (BPF_JEQ_K, 1, 0, AUDIT_ARCH[machine]),
        (BPF_RET_K, 0, 0, RET_KILL_PROCESS),           # any other one: end the process
        (BPF_LD_W_ABS, 0, 0, 0),                       # the call's number
    ]
    if machine == "x86_64":
        code += [(BPF_JGE_K, 0, 1, X32_BIT), (BPF_RET_K, 0, 0, RET_KILL_PROCESS)]
    for number in denied:
        code += [(BPF_JEQ_K, 0, 1, number), (BPF_RET_K, 0, 0, RET_EPERM)]
    code.append((BPF_RET_K, 0, 0, RET_ALLOW))
    filters = (_Filter * len(code))(*[_Filter(*c) for c in code])
    program = _Program(len(code), filters)
    if _c().prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, ctypes.byref(program), 0, 0):
        raise _error("seccomp")


def lock_self() -> dict:
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        resource.setrlimit(resource.RLIMIT_AS, (ADDRESS_SPACE, ADDRESS_SPACE))
    except (ValueError, OSError):
        pass
    if _c().prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0):
        raise _error("no_new_privs")
    problems = []
    try:
        abi = landlock(readable_folders())
    except OSError as error:
        abi = 0
        problems.append(f"no Landlock, so files aren't locked ({error.strerror or error})")
    seccomp()  # (always: if this fails, the reader isn't locked at all and says so)
    how = f"Landlock ABI {abi} + seccomp" if abi else "seccomp only"
    return {"locked": not problems, "how": how, "reason": "; ".join(problems)}
