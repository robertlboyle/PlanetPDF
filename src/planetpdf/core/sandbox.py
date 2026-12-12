"""Start and talk to PlanetPDF's sandboxed reader (docs/SANDBOX-PLAN.md, Phase 0). No Qt.

`start_reader()` is the one entry point on every system. It starts `planetpdf/reader.py` in its
own process, locked the strongest way the system allows (Windows: an AppContainer with no
capabilities + a Job object, `core/windows_sandbox`; Linux: Landlock + seccomp,
`core/linux_sandbox`; the Mac: the App Sandbox, `core/mac_sandbox`, the latter two applied by the
reader itself before it reads any input). When the lock can't be had, the reader still runs as a
separate process (a crash in it can't take PlanetPDF down), `Reader.locked` is False, and
`Reader.reason` says why.

`Reader.request()` sends one request and checks the answer: frame sizes, JSON shape, and for
pictures that the pixels match the size claimed. A reader that breaks a rule, crashes, or takes too
long is ended (`ReaderFailed`); a reader that only reports an ordinary error (a damaged page, a
wrong password) stays (`ReaderError`).
"""

from __future__ import annotations

import collections
import os
import queue
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from planetpdf.core.reader_protocol import MAX_BODY, MAX_HEADER, MAX_RENDER_PIXELS, PROTOCOL, ProtocolError, read_frame, write_frame

START_SECONDS = 30
REQUEST_SECONDS = 120
WINDOWS = sys.platform == "win32"


class ReaderError(Exception):
    """The reader couldn't do what was asked (a damaged page, a wrong password); it is still fine."""


class ReaderFailed(Exception):
    """The reader crashed, broke the protocol, or didn't answer in time: it has been ended."""


def _program_folder() -> Path:
    return Path(sys.executable).resolve().parent


def reader_command(lock: bool = True) -> tuple[list[str], Path]:
    """(the command that starts the reader, the folder it runs in). ``lock`` False adds
    ``--unlocked`` (Linux and the Mac lock the reader from inside, so it has to be told not to)."""
    extra = [] if lock else ["--unlocked"]
    if getattr(sys, "frozen", False):
        exe = _program_folder() / ("planetpdf-reader.exe" if WINDOWS else "planetpdf-reader")
        return [str(exe), "--reader", *extra], exe.parent
    # From source: the base interpreter itself, isolated (-I: no user site, no PYTHON* variables, no
    # current folder on the path), given exactly the venv's packages and the source folder. (On
    # Windows the venv's python.exe only starts the base one as a child process, which the reader
    # may not do.)
    import sysconfig

    base = Path(getattr(sys, "_base_executable", sys.executable))
    site_packages = sysconfig.get_paths()["purelib"]
    source = str(Path(__file__).resolve().parents[2])
    boot = (f"import site,sys; site.addsitedir({site_packages!r}); sys.path.insert(0, {source!r}); "
            "from planetpdf.reader import main; raise SystemExit(main())")
    return [str(base), "-I", "-c", boot, "--reader", *extra], base.parent


def development_folders() -> list[Path]:
    """From source: the folders the locked reader must be able to read (scripts/sandbox_dev_access.py
    grants them on Windows). Empty for a built copy."""
    if getattr(sys, "frozen", False):
        return []
    import sysconfig

    base = Path(getattr(sys, "_base_executable", sys.executable)).resolve().parent
    return [base, Path(sysconfig.get_paths()["purelib"]).resolve().parent.parent,
            Path(__file__).resolve().parents[2]]


def _environment(folder: Path) -> dict[str, str]:
    """The whole environment the reader gets: nothing of the user's."""
    if WINDOWS:
        system_root = os.environ.get("SystemRoot") or os.environ.get("windir", "")
        # (LOCALAPPDATA must be there: Windows points it, TEMP, and TMP at the container's own
        # folder when it starts an AppContainer, and refuses to start one without it, error 203)
        return {"SystemRoot": system_root, "windir": system_root,
                "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", ""),
                "PATH": os.pathsep.join([str(folder), os.path.join(system_root, "System32"), system_root]),
                "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
    return {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}


class _Process:
    """subprocess.Popen in the shape of windows_sandbox.Started."""

    def __init__(self, command: list[str], environment: dict[str, str], folder: Path):
        flags = subprocess.CREATE_NO_WINDOW if WINDOWS else 0
        self.popen = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      env=environment, cwd=str(folder), close_fds=True, creationflags=flags,
                                      start_new_session=not WINDOWS)
        self.pid, self.stdin, self.stdout, self.stderr = (self.popen.pid, self.popen.stdin, self.popen.stdout,
                                                          self.popen.stderr)

    def exit_code(self):
        return self.popen.poll()

    def wait(self, seconds):
        try:
            return self.popen.wait(seconds)
        except subprocess.TimeoutExpired:
            return None

    def kill(self):
        if self.popen.poll() is None:
            self.popen.kill()

    def close(self):
        for stream in (self.stdin, self.stdout, self.stderr):
            try:
                stream.close()
            except OSError:
                pass


def describe_exit(code: int | None) -> str:
    if code is None:
        return "it stopped answering"
    if WINDOWS:
        code &= 0xFFFFFFFF
        names = {0xC0000005: "a memory access violation", 0xC0000409: "a stack buffer overrun",
                 0xC00000FD: "a stack overflow", 0xC0000017: "running out of memory",
                 0xC0000135: "a missing program part (DLL)", 0xC0000022: "being refused access"}
        if code in names:
            return f"it stopped with {names[code]} (0x{code:08X})"
        if code >= 0x80000000:
            return f"it stopped with error 0x{code:08X}"
    elif code < 0:
        import signal

        try:
            return f"it was stopped by {signal.Signals(-code).name}"
        except ValueError:
            return f"it was stopped by signal {-code}"
    return f"it ended with exit code {code}"


class Reader:
    """One running reader. Not thread-safe: one request at a time (PlanetPDF gives each document,
    and each long job, a reader of its own)."""

    def __init__(self, process, locked: bool, how: str, reason: str):
        self.process = process
        self.locked, self.how, self.reason = locked, how, reason
        self.version = ""
        self._frames: queue.Queue = queue.Queue()
        self._errors = collections.deque(maxlen=40)
        self._dead = False
        threading.Thread(target=self._read_frames, daemon=True, name="reader-out").start()
        threading.Thread(target=self._read_errors, daemon=True, name="reader-err").start()

    @property
    def pid(self) -> int:
        return self.process.pid

    def _read_frames(self):
        while True:
            try:
                self._frames.put(read_frame(self.process.stdout, MAX_HEADER, MAX_BODY))
            except (EOFError, ProtocolError, OSError, ValueError) as error:
                self._frames.put(error)
                return

    def _read_errors(self):
        try:
            for line in iter(self.process.stderr.readline, b""):
                self._errors.append(line.decode("utf-8", "replace").rstrip())
        except (OSError, ValueError):
            pass

    def error_output(self) -> str:
        """What the reader wrote to standard error (its last lines), for logs."""
        return "\n".join(self._errors)

    def _fail(self, why: str) -> ReaderFailed:
        self._dead = True
        self.process.kill()
        code = self.process.wait(5)
        self.process.close()
        return ReaderFailed(f"{why}: {describe_exit(code)}" if code is not None or why.startswith("the reader")
                            else why)

    def request(self, op: str, body: bytes = b"", timeout: float = REQUEST_SECONDS, **fields) -> tuple[dict, bytes]:
        if self._dead:
            raise ReaderFailed("the reader has already been stopped")
        try:
            write_frame(self.process.stdin, {"op": op, **fields}, body)
        except (OSError, ValueError):
            raise self._fail("the reader closed its input") from None
        try:
            answer = self._frames.get(timeout=timeout)
        except queue.Empty:
            raise self._fail(f"the reader didn't answer within {timeout:g} seconds") from None
        if isinstance(answer, ProtocolError):
            raise self._fail(f"the reader sent something malformed ({answer})")
        if isinstance(answer, Exception):
            raise self._fail("the reader stopped")
        header, data = answer
        if "error" in header:
            raise ReaderError(str(header["error"])[:500])
        return header, data

    # -- typed requests: every answer checked before it's used --------------------------------------
    def hello(self, timeout: float = START_SECONDS) -> dict:
        header, _ = self.request("hello", timeout=timeout)
        if header.get("protocol") != PROTOCOL or not isinstance(header.get("lock"), dict):
            raise self._fail("the reader speaks another protocol")
        self.version = str(header.get("version", ""))
        return header

    def open_document(self, data: bytes, password: str = "", filetype: str = "pdf",
                      timeout: float = REQUEST_SECONDS) -> int:
        header, _ = self.request("open", data, password=password, filetype=filetype, timeout=timeout)
        if header.get("needs_password"):
            raise ReaderError("the document needs a password")
        pages = header.get("pages")
        if not isinstance(pages, int) or pages < 0:
            raise self._fail("the reader gave a page count that isn't a number")
        return pages

    def render(self, page: int, scale: float = 1.0, timeout: float = REQUEST_SECONDS) -> tuple[int, int, bytes]:
        """(width, height, RGB bytes) of the page drawn at ``scale`` (1 = 72 dpi)."""
        header, data = self.request("render", page=page, scale=scale, timeout=timeout)
        width, height = header.get("width"), header.get("height")
        if (not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0
                or width * height > MAX_RENDER_PIXELS or len(data) != width * height * 3):
            raise self._fail("the reader sent a picture that doesn't match its size")
        return width, height, data

    def text(self, page: int) -> str:
        header, _ = self.request("text", page=page)
        text = header.get("text")
        if not isinstance(text, str):
            raise self._fail("the reader sent text that isn't text")
        return text

    def close(self) -> None:
        if not self._dead:
            self._dead = True
            try:
                write_frame(self.process.stdin, {"op": "quit"})
            except (OSError, ValueError):
                pass
            if self.process.wait(3) is None:
                self.process.kill()
                self.process.wait(3)
            self.process.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _start_unlocked(reason: str) -> Reader:
    command, folder = reader_command(lock=False)
    reader = Reader(_Process(command, _environment(folder), folder), False, "", reason)
    reader.hello()
    return reader


def _program_unreadable(program: Path) -> str:
    """Windows, a built copy: why the AppContainer couldn't read the reader's own program ("" = it
    can). In a folder that doesn't let app packages read (a copy unpacked in the user's own folder,
    a version folder only administrators can open), the locked reader failed after 30 seconds and
    PyInstaller showed an error box over PlanetPDF (review 2026-12-11, finding 2): said at once now."""
    if not getattr(sys, "frozen", False):
        return ""
    from planetpdf.core import windows_acl

    try:
        if windows_acl.app_packages_can_read(windows_acl.sddl_of(program)):
            return ""
    except (OSError, ValueError):
        return ""  # (unknown: try it)
    return (f"its program ({program.parent}) is in a folder the protected reader isn't allowed to read; install "
            "PlanetPDF with its installer")


def start_reader(lock: bool = True) -> Reader:
    """A running reader, locked if the system allows. Raises ReaderFailed when even an unlocked
    reader doesn't start (a broken install)."""
    command, folder = reader_command()
    if not lock:
        return _start_unlocked("not asked for")
    if WINDOWS:
        from planetpdf.core.windows_sandbox import SandboxUnavailable, start

        unreadable = _program_unreadable(Path(command[0]))
        if unreadable:
            return _start_unlocked(unreadable)
        try:
            started = start(command, _environment(folder), str(folder))
        except SandboxUnavailable as error:
            return _start_unlocked(f"Windows wouldn't start it in an AppContainer: {error.strerror}")
        reader = Reader(started, True, "AppContainer + Job object", "")
        try:
            report = reader.hello()["lock"]
        except (ReaderFailed, ReaderError) as error:
            detail = reader.error_output().splitlines()[-1:] or [""]
            return _start_unlocked(f"it couldn't start in its AppContainer ({error}) {detail[0]}".strip())
        if not report.get("locked"):  # (it says it isn't: believe the worse answer)
            reader.locked, reader.how, reader.reason = False, "", str(report.get("reason") or "not locked")
        return reader
    reader = Reader(_Process(command, _environment(folder), folder), False, "", "")
    report = reader.hello()["lock"]
    reader.locked = bool(report.get("locked"))
    reader.how = str(report.get("how") or "")
    reader.reason = "" if reader.locked else str(report.get("reason") or "not locked")
    return reader


def prove_locked(reader: Reader) -> dict[str, str]:
    """Ask the reader to do what the lock must stop: read and write the user's files, connect to a
    program on this computer, start a program. Returns {attempt: "blocked (…)" / "allowed"}. Used by
    the self-test and the tests; all must be blocked for a reader that says it's locked."""
    with tempfile.TemporaryDirectory(prefix="planetpdf-probe-") as folder:
        secret = Path(folder) / "private.txt"
        secret.write_text("private", encoding="utf-8")
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(0.1)
        try:
            program = (os.path.join(os.environ.get("SystemRoot") or os.environ.get("windir", ""), "System32", "cmd.exe") if WINDOWS
                       else "/bin/sh")
            arguments = ["/c", "exit 0"] if WINDOWS else ["-c", "exit 0"]
            header, _ = reader.request("probe", path=str(secret), folder=folder, port=listener.getsockname()[1],
                                       program=program, arguments=arguments, timeout=60)
        finally:
            listener.close()
    results = header.get("results")
    if not isinstance(results, dict):
        raise ReaderFailed("the reader's probe answer wasn't readable")
    return {str(k): str(v) for k, v in results.items()}
