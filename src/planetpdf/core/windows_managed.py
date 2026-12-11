"""Whether this Windows computer is shared or run by an organization (a terminal
server, or joined to a domain): ``core/managed.py`` asks these.

Each answer comes from Windows itself (ctypes, no new library):
- a **terminal server** (Remote Desktop Session Host, or Windows multi-session such as Azure
  Virtual Desktop): ``RtlGetVersion``'s suite mask has Terminal Services without "single user"
  (Microsoft: "If VER_SUITE_TERMINAL is set but VER_SUITE_SINGLEUSERTS is not set, the system is
  running in application server mode");
- joined to an **Active Directory domain**: ``NetGetJoinInformation`` says NetSetupDomainName;
- joined to **Microsoft Entra ID** (the cloud directory, formerly Azure AD; a company's Windows 11
  computers usually are): ``NetGetAadJoinInformation`` says DSREG_DEVICE_JOIN. A personal computer
  where someone only added a work account ("workplace join") doesn't count.

Every function answers False / "" when Windows can't say. Windows-only module.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

VER_SUITE_TERMINAL = 0x0010
VER_SUITE_SINGLEUSERTS = 0x0100
NET_SETUP_DOMAIN_NAME = 3
DSREG_DEVICE_JOIN = 1


class _VersionInfo(ctypes.Structure):
    _fields_ = [("dwOSVersionInfoSize", wintypes.DWORD), ("dwMajorVersion", wintypes.DWORD),
                ("dwMinorVersion", wintypes.DWORD), ("dwBuildNumber", wintypes.DWORD),
                ("dwPlatformId", wintypes.DWORD), ("szCSDVersion", wintypes.WCHAR * 128),
                ("wServicePackMajor", wintypes.WORD), ("wServicePackMinor", wintypes.WORD),
                ("wSuiteMask", wintypes.WORD), ("wProductType", ctypes.c_ubyte), ("wReserved", ctypes.c_ubyte)]


class _AadJoinInfo(ctypes.Structure):
    _fields_ = [("joinType", ctypes.c_int), ("pJoinCertificate", ctypes.c_void_p),
                ("pszDeviceId", wintypes.LPWSTR), ("pszIdpDomain", wintypes.LPWSTR),
                ("pszTenantId", wintypes.LPWSTR), ("pszJoinUserEmail", wintypes.LPWSTR),
                ("pszTenantDisplayName", wintypes.LPWSTR)]  # (more fields follow; not read)


def terminal_server() -> bool:
    """Several people can work on this computer at once over Remote Desktop."""
    info = _VersionInfo()
    info.dwOSVersionInfoSize = ctypes.sizeof(info)
    try:
        if ctypes.WinDLL("ntdll").RtlGetVersion(ctypes.byref(info)) != 0:
            return False
    except (AttributeError, OSError):
        return False
    return bool(info.wSuiteMask & VER_SUITE_TERMINAL) and not info.wSuiteMask & VER_SUITE_SINGLEUSERTS


def domain_name() -> str:
    """The Active Directory domain this computer is joined to ("" = none)."""
    try:
        netapi = ctypes.WinDLL("netapi32")
    except OSError:
        return ""
    name = wintypes.LPWSTR()
    status = ctypes.c_int()
    try:
        if netapi.NetGetJoinInformation(None, ctypes.byref(name), ctypes.byref(status)) != 0:
            return ""
    except AttributeError:
        return ""
    try:
        return (name.value or "") if status.value == NET_SETUP_DOMAIN_NAME else ""
    finally:
        netapi.NetApiBufferFree(name)


def entra_organization() -> str:
    """The organization this computer is joined to in Microsoft Entra ID ("" = not joined;
    "your organization" when Windows doesn't give its name)."""
    try:
        netapi = ctypes.WinDLL("netapi32")
        get = netapi.NetGetAadJoinInformation
        free = netapi.NetFreeAadJoinInformation
    except (OSError, AttributeError):
        return ""
    get.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.POINTER(_AadJoinInfo))]
    get.restype = ctypes.c_long
    free.argtypes = [ctypes.POINTER(_AadJoinInfo)]
    free.restype = None
    info = ctypes.POINTER(_AadJoinInfo)()
    if get(None, ctypes.byref(info)) != 0 or not info:
        return ""
    try:
        if info.contents.joinType != DSREG_DEVICE_JOIN:
            return ""
        return info.contents.pszTenantDisplayName or info.contents.pszIdpDomain or "your organization"
    finally:
        free(info)
