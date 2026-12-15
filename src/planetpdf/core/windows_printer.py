"""Windows only: the PlanetPDF printer's paused state, and resuming it (ctypes only, no Qt).

The print service pauses the printer itself only while it can't receive printouts, records that
(HKLM ``PrinterAway``), and undoes it once it can. A pause made by anyone else stays (an
administrator's pause is theirs), so PlanetPDF tells the user and offers to resume it, but only in
a way this user can really finish: by themselves when they may manage the printer, through
Windows' Yes / No prompt when they are an administrator, otherwise not at all (they are told whom
to ask, and nothing waits on anyone)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

PRINTER = "PlanetPDF"
PIPE = r"\\.\pipe\PlanetPDF"
REGISTRY_KEY = r"SOFTWARE\Planet Networks\PlanetPDF"
PRINTER_AWAY = "PrinterAway"
AWAY_PAUSED = 1

PRINTER_ACCESS_ADMINISTER = 0x4
PRINTER_ACCESS_USE = 0x8
PRINTER_CONTROL_RESUME = 2
PRINTER_STATUS_PAUSED = 0x1


class _PrinterDefaults(ctypes.Structure):
    _fields_ = [("pDatatype", wintypes.LPWSTR), ("pDevMode", ctypes.c_void_p), ("DesiredAccess", wintypes.DWORD)]


def _winspool():
    spool = ctypes.WinDLL("winspool.drv", use_last_error=True)
    spool.OpenPrinterW.argtypes = [wintypes.LPWSTR, ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(_PrinterDefaults)]
    spool.OpenPrinterW.restype = wintypes.BOOL
    spool.ClosePrinter.argtypes = [wintypes.HANDLE]
    spool.GetPrinterW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                  ctypes.POINTER(wintypes.DWORD)]
    spool.GetPrinterW.restype = wintypes.BOOL
    spool.SetPrinterW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    spool.SetPrinterW.restype = wintypes.BOOL
    return spool


def _open(spool, access: int):
    """A handle to the PlanetPDF printer with ``access``, or None (not installed, or not allowed)."""
    handle = wintypes.HANDLE()
    defaults = _PrinterDefaults(None, None, access)
    if not spool.OpenPrinterW(PRINTER, ctypes.byref(handle), ctypes.byref(defaults)):
        return None
    return handle


def paused() -> bool:
    """The PlanetPDF printer is installed, points at the print service's pipe, and is paused.
    Anyone may ask; False when it can't be told."""
    try:
        spool = _winspool()
    except OSError:
        return False
    handle = _open(spool, PRINTER_ACCESS_USE)
    if handle is None:
        return False
    try:
        needed = wintypes.DWORD()
        spool.GetPrinterW(handle, 2, None, 0, ctypes.byref(needed))
        if not needed.value:
            return False
        buffer = ctypes.create_string_buffer(needed.value)
        if not spool.GetPrinterW(handle, 2, buffer, needed, ctypes.byref(needed)):
            return False
        # PRINTER_INFO_2: pServerName, pPrinterName, pShareName, pPortName, … (13 pointers), then
        # Attributes, Priority, DefaultPriority, StartTime, UntilTime, Status (DWORDs)
        pointer = ctypes.sizeof(ctypes.c_void_p)
        port = ctypes.c_wchar_p.from_buffer(buffer, 3 * pointer).value or ""
        status = ctypes.c_uint32.from_buffer(buffer, 13 * pointer + 5 * 4).value
    finally:
        spool.ClosePrinter(handle)
    return port.lower() == PIPE.lower() and bool(status & PRINTER_STATUS_PAUSED)


def paused_by_service() -> bool:
    """The print service recorded that it paused the printer itself (it resumes it on its own)."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, REGISTRY_KEY, 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            value, _kind = winreg.QueryValueEx(key, PRINTER_AWAY)
    except OSError:
        return False
    return isinstance(value, int) and bool(value & AWAY_PAUSED)


def can_manage() -> bool:
    """This user may manage the PlanetPDF printer as they are (no prompt): Windows lets them open
    it to administer it. Asking changes nothing."""
    try:
        spool = _winspool()
    except OSError:
        return False
    handle = _open(spool, PRINTER_ACCESS_ADMINISTER)
    if handle is None:
        return False
    spool.ClosePrinter(handle)
    return True


def resume() -> bool:
    """Resumes the PlanetPDF printer with this process's rights. True when Windows did it."""
    try:
        spool = _winspool()
    except OSError:
        return False
    handle = _open(spool, PRINTER_ACCESS_ADMINISTER)
    if handle is None:
        return False
    try:
        return bool(spool.SetPrinterW(handle, 0, None, PRINTER_CONTROL_RESUME))
    finally:
        spool.ClosePrinter(handle)
