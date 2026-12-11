"""Windows only: start PlanetPDF's reader locked in an AppContainer (docs/SANDBOX-PLAN.md, Phase 0).

The AppContainer ("PlanetPDF.Reader") has **no capabilities**: no network (not even this computer's
own addresses), none of the user's files or registry, no other programs' windows. The process can
read only what grants "ALL APPLICATION PACKAGES" or the container itself: Windows' own folders and
PlanetPDF's install folder (`PlanetPDF.iss` grants `*S-1-15-2-1` read and run). On top of that:
- it may start **no child processes** (PROC_THREAD_ATTRIBUTE_CHILD_PROCESS_POLICY, and the Job
  object's limit of one process);
- a **Job object** caps its memory, takes away the clipboard, desktop, and other windows (UI
  restrictions), and kills it when PlanetPDF lets go of the job (KILL_ON_JOB_CLOSE), so a reader
  never outlives PlanetPDF;
- it inherits **only its three pipe ends** (PROC_THREAD_ATTRIBUTE_HANDLE_LIST), nothing else of
  PlanetPDF's.

Per-OS code because no cross-platform library does this (shared rule: cross-platform first, per-OS
code small and behind one function: `core/sandbox.start_reader`). ctypes only, like
`windows_elevate.py`; imported only on Windows.
"""

from __future__ import annotations

import ctypes
import msvcrt
import os
from ctypes import wintypes
from dataclasses import dataclass

CONTAINER = "PlanetPDF.Reader"
CONTAINER_DISPLAY = "PlanetPDF reader"
CONTAINER_DESCRIPTION = "Reads PDF files for PlanetPDF with no access to your files or the network."
MEMORY_LIMIT = 3 << 30  # 3 GB per reader

ERROR_ALREADY_EXISTS_HR = 0x800700B7 - (1 << 32)  # HRESULT_FROM_WIN32(ERROR_ALREADY_EXISTS), signed
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
PROC_THREAD_ATTRIBUTE_CHILD_PROCESS_POLICY = 0x0002000E
PROCESS_CREATION_CHILD_PROCESS_RESTRICTED = 0x01
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_SUSPENDED = 0x00000004
DETACHED_PROCESS = 0x00000008  # (no console: a console would start conhost.exe, a child process the reader may not have)
CREATE_UNICODE_ENVIRONMENT = 0x00000400
STARTF_USESTDHANDLES = 0x00000100
HANDLE_FLAG_INHERIT = 0x01
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_UILIMIT_ALL = 0x000000FF
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
JOB_OBJECT_BASIC_UI_RESTRICTIONS_CLASS = 4
TOKEN_QUERY = 0x0008
TOKEN_IS_APP_CONTAINER = 29
WAIT_OBJECT_0 = 0
STILL_ACTIVE = 259


class SandboxUnavailable(OSError):
    """Windows wouldn't make or use the AppContainer (the reader then runs unlocked, and says so)."""


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


class _SecurityCapabilities(ctypes.Structure):
    _fields_ = [("AppContainerSid", ctypes.c_void_p), ("Capabilities", ctypes.POINTER(_SidAndAttributes)),
                ("CapabilityCount", wintypes.DWORD), ("Reserved", wintypes.DWORD)]


class _StartupInfo(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
    ]


class _StartupInfoEx(ctypes.Structure):
    _fields_ = [("StartupInfo", _StartupInfo), ("lpAttributeList", ctypes.c_void_p)]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p),
                ("bInheritHandle", wintypes.BOOL)]


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in ("ReadOps", "WriteOps", "OtherOps", "ReadBytes",
                                                     "WriteBytes", "OtherBytes")]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BasicLimits), ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


_k = ctypes.WinDLL("kernel32", use_last_error=True)
_a = ctypes.WinDLL("advapi32", use_last_error=True)
_u = ctypes.WinDLL("userenv", use_last_error=True)
_o = ctypes.WinDLL("ole32", use_last_error=True)

_u.CreateAppContainerProfile.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
                                         wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
_u.CreateAppContainerProfile.restype = ctypes.c_long
_u.DeriveAppContainerSidFromAppContainerName.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
_u.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long
_u.GetAppContainerFolderPath.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_wchar_p)]
_u.GetAppContainerFolderPath.restype = ctypes.c_long
_a.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
_a.ConvertSidToStringSidW.restype = wintypes.BOOL
_a.FreeSid.argtypes = [ctypes.c_void_p]
_a.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
_a.OpenProcessToken.restype = wintypes.BOOL
_a.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                   ctypes.POINTER(wintypes.DWORD)]
_a.GetTokenInformation.restype = wintypes.BOOL
_o.CoTaskMemFree.argtypes = [ctypes.c_void_p]
_k.LocalFree.argtypes = [ctypes.c_void_p]
_k.LocalFree.restype = ctypes.c_void_p
_k.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE),
                          ctypes.POINTER(_SecurityAttributes), wintypes.DWORD]
_k.CreatePipe.restype = wintypes.BOOL
_k.SetHandleInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
_k.SetHandleInformation.restype = wintypes.BOOL
_k.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                                 ctypes.POINTER(ctypes.c_size_t)]
_k.InitializeProcThreadAttributeList.restype = wintypes.BOOL
_k.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                         ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
_k.UpdateProcThreadAttribute.restype = wintypes.BOOL
_k.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
_k.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
                              wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p,
                              ctypes.POINTER(_ProcessInformation)]
_k.CreateProcessW.restype = wintypes.BOOL
_k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
_k.CreateJobObjectW.restype = wintypes.HANDLE
_k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
_k.SetInformationJobObject.restype = wintypes.BOOL
_k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
_k.AssignProcessToJobObject.restype = wintypes.BOOL
_k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
_k.TerminateJobObject.restype = wintypes.BOOL
_k.ResumeThread.argtypes = [wintypes.HANDLE]
_k.ResumeThread.restype = wintypes.DWORD
_k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
_k.CloseHandle.argtypes = [wintypes.HANDLE]
_k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_k.WaitForSingleObject.restype = wintypes.DWORD
_k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
_k.GetExitCodeProcess.restype = wintypes.BOOL
_k.GetCurrentProcess.restype = wintypes.HANDLE
_k.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
_k.IsProcessInJob.restype = wintypes.BOOL


def _check(ok, what: str):
    if not ok:
        raise SandboxUnavailable(ctypes.get_last_error(), f"{what} failed ({ctypes.WinError(ctypes.get_last_error()).strerror})")
    return ok


def _container_sid() -> ctypes.c_void_p:
    """The reader's AppContainer SID, making the container's profile the first time (per user, no
    administrator rights needed). Free with FreeSid."""
    sid = ctypes.c_void_p()
    hr = _u.CreateAppContainerProfile(CONTAINER, CONTAINER_DISPLAY, CONTAINER_DESCRIPTION, None, 0,
                                      ctypes.byref(sid))
    if hr == ERROR_ALREADY_EXISTS_HR:
        hr = _u.DeriveAppContainerSidFromAppContainerName(CONTAINER, ctypes.byref(sid))
    if hr < 0 or not sid.value:
        raise SandboxUnavailable(hr & 0xFFFFFFFF, f"Windows wouldn't make the reader's AppContainer (0x{hr & 0xFFFFFFFF:08X})")
    return sid


def _sid_text(sid) -> str:
    text = ctypes.c_wchar_p()
    _check(_a.ConvertSidToStringSidW(sid, ctypes.byref(text)), "ConvertSidToStringSid")
    try:
        return text.value
    finally:
        _k.LocalFree(ctypes.cast(text, ctypes.c_void_p))


def container_sid_text() -> str:
    """The container's SID as text (S-1-15-2-…), e.g. to grant it read access to a development
    folder (scripts/sandbox_dev_access.py)."""
    sid = _container_sid()
    try:
        return _sid_text(sid)
    finally:
        _a.FreeSid(sid)


def _container_folder(sid_text: str) -> str | None:
    """The one folder the container may write to (its own, under the user's local app data)."""
    path = ctypes.c_wchar_p()
    if _u.GetAppContainerFolderPath(sid_text, ctypes.byref(path)) < 0 or not path.value:
        return None
    try:
        return path.value
    finally:
        _o.CoTaskMemFree(ctypes.cast(path, ctypes.c_void_p))


def _pipe(child_reads: bool):
    """(our end, the child's end): the child's end inheritable, ours not."""
    sa = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), None, True)
    read, write = wintypes.HANDLE(), wintypes.HANDLE()
    _check(_k.CreatePipe(ctypes.byref(read), ctypes.byref(write), ctypes.byref(sa), 1 << 20), "CreatePipe")
    ours, theirs = (write, read) if child_reads else (read, write)
    _check(_k.SetHandleInformation(ours, HANDLE_FLAG_INHERIT, 0), "SetHandleInformation")
    return ours, theirs


def _stream(handle, mode: str):
    fd = msvcrt.open_osfhandle(handle.value, os.O_WRONLY if "w" in mode else os.O_RDONLY)
    return os.fdopen(fd, mode, buffering=0)


def _environment_block(environment: dict[str, str]) -> ctypes.Array:
    text = "".join(f"{k}={v}\0" for k, v in sorted(environment.items(), key=lambda kv: kv[0].upper())) + "\0"
    return ctypes.create_unicode_buffer(text, len(text))


def _job() -> wintypes.HANDLE:
    job = _check(_k.CreateJobObjectW(None, None), "CreateJobObject")
    limits = _ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = (JOB_OBJECT_LIMIT_ACTIVE_PROCESS | JOB_OBJECT_LIMIT_PROCESS_MEMORY
                                               | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
                                               | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
    limits.BasicLimitInformation.ActiveProcessLimit = 1
    limits.ProcessMemoryLimit = MEMORY_LIMIT
    _check(_k.SetInformationJobObject(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS, ctypes.byref(limits),
                                      ctypes.sizeof(limits)), "SetInformationJobObject (limits)")
    ui = wintypes.DWORD(JOB_OBJECT_UILIMIT_ALL)
    _check(_k.SetInformationJobObject(job, JOB_OBJECT_BASIC_UI_RESTRICTIONS_CLASS, ctypes.byref(ui),
                                      ctypes.sizeof(ui)), "SetInformationJobObject (UI)")
    return wintypes.HANDLE(job)


@dataclass
class Started:
    """A reader started in the AppContainer. `stdin` / `stdout` / `stderr` are binary streams."""
    pid: int
    process: wintypes.HANDLE
    job: wintypes.HANDLE
    stdin: object
    stdout: object
    stderr: object
    container_sid: str

    def exit_code(self) -> int | None:
        code = wintypes.DWORD()
        if not _k.GetExitCodeProcess(self.process, ctypes.byref(code)) or code.value == STILL_ACTIVE:
            return None
        return code.value

    def wait(self, seconds: float) -> int | None:
        _k.WaitForSingleObject(self.process, int(seconds * 1000))
        return self.exit_code()

    def kill(self) -> None:
        if self.job:
            _k.TerminateJobObject(self.job, 1)

    def close(self) -> None:
        for stream in (self.stdin, self.stdout, self.stderr):
            try:
                stream.close()
            except OSError:
                pass
        for name in ("job", "process"):  # (closing the job kills the reader: KILL_ON_JOB_CLOSE)
            handle = getattr(self, name)
            if handle:
                _k.CloseHandle(handle)
                setattr(self, name, None)


def start(command: list[str], environment: dict[str, str], folder: str | None = None) -> Started:
    """Start ``command`` (program + arguments) in the reader's AppContainer and Job object, its
    standard input, output, and error on pipes. ``environment`` is the whole environment it gets
    (TEMP / TMP are set to the container's own folder). Raises SandboxUnavailable."""
    import subprocess

    sid = _container_sid()
    handles: list = []
    attributes = None
    try:
        sid_text = _sid_text(sid)
        environment = dict(environment)
        own = _container_folder(sid_text)
        if own:
            environment["TEMP"] = environment["TMP"] = own
        stdin_ours, stdin_theirs = _pipe(child_reads=True)
        stdout_ours, stdout_theirs = _pipe(child_reads=False)
        stderr_ours, stderr_theirs = _pipe(child_reads=False)
        handles += [stdin_theirs, stdout_theirs, stderr_theirs]

        capabilities = _SecurityCapabilities(sid, None, 0, 0)
        inherit = (wintypes.HANDLE * 3)(stdin_theirs, stdout_theirs, stderr_theirs)
        child_policy = wintypes.DWORD(PROCESS_CREATION_CHILD_PROCESS_RESTRICTED)
        size = ctypes.c_size_t()
        _k.InitializeProcThreadAttributeList(None, 3, 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        _check(_k.InitializeProcThreadAttributeList(attributes, 3, 0, ctypes.byref(size)),
               "InitializeProcThreadAttributeList")
        for attribute, value, length in (
                (PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES, ctypes.byref(capabilities), ctypes.sizeof(capabilities)),
                (PROC_THREAD_ATTRIBUTE_HANDLE_LIST, ctypes.byref(inherit), ctypes.sizeof(inherit)),
                (PROC_THREAD_ATTRIBUTE_CHILD_PROCESS_POLICY, ctypes.byref(child_policy), ctypes.sizeof(child_policy))):
            _check(_k.UpdateProcThreadAttribute(attributes, 0, attribute, value, length, None, None),
                   f"UpdateProcThreadAttribute(0x{attribute:X})")

        info = _StartupInfoEx()
        info.StartupInfo.cb = ctypes.sizeof(_StartupInfoEx)
        info.StartupInfo.dwFlags = STARTF_USESTDHANDLES
        info.StartupInfo.hStdInput, info.StartupInfo.hStdOutput, info.StartupInfo.hStdError = (
            stdin_theirs, stdout_theirs, stderr_theirs)
        info.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
        process = _ProcessInformation()
        line = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
        block = _environment_block(environment)
        job = _job()
        handles.append(job)
        _check(_k.CreateProcessW(command[0], line, None, None, True,
                                 EXTENDED_STARTUPINFO_PRESENT | CREATE_SUSPENDED | DETACHED_PROCESS
                                 | CREATE_UNICODE_ENVIRONMENT, block, folder, ctypes.byref(info),
                                 ctypes.byref(process)), "CreateProcess (AppContainer)")
        if not _k.AssignProcessToJobObject(job, process.hProcess):
            error = ctypes.get_last_error()
            _k.TerminateProcess(process.hProcess, 1)
            _k.CloseHandle(process.hThread)
            _k.CloseHandle(process.hProcess)
            raise SandboxUnavailable(error, "AssignProcessToJobObject failed")
        _k.ResumeThread(process.hThread)
        _k.CloseHandle(process.hThread)
        handles.remove(job)
        return Started(process.dwProcessId, wintypes.HANDLE(process.hProcess), job, _stream(stdin_ours, "wb"),
                       _stream(stdout_ours, "rb"), _stream(stderr_ours, "rb"), sid_text)
    finally:
        for handle in handles:  # (the child's ends: it has its own copies now)
            _k.CloseHandle(handle)
        if attributes is not None:
            _k.DeleteProcThreadAttributeList(attributes)
        _a.FreeSid(sid)


def own_lock() -> dict:
    """In the reader: whether this process really is in an AppContainer and a job (its own token
    says so; PlanetPDF compares it with what it started)."""
    token = wintypes.HANDLE()
    in_container = wintypes.DWORD()
    if _a.OpenProcessToken(_k.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
        try:
            size = wintypes.DWORD()
            _a.GetTokenInformation(token, TOKEN_IS_APP_CONTAINER, ctypes.byref(in_container),
                                   ctypes.sizeof(in_container), ctypes.byref(size))
        finally:
            _k.CloseHandle(token)
    in_job = wintypes.BOOL()
    _k.IsProcessInJob(_k.GetCurrentProcess(), None, ctypes.byref(in_job))
    locked = bool(in_container.value) and bool(in_job.value)
    return {"locked": locked, "how": "AppContainer + Job object" if locked else "",
            "reason": "" if locked else ("not in an AppContainer" if not in_container.value else "not in a job")}
