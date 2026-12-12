"""Is this computer shared, or run by an organization (a terminal server, or joined to a
domain)? Such a computer gets PlanetPDF's stricter choices unless an administrator's policy says
otherwise (``core/policy.py``); a personal computer is asked instead.

- Windows: a terminal server, a computer joined to an Active Directory domain, or one joined to
  Microsoft Entra ID (``core/windows_managed.py``).
- Mac: bound to an Active Directory domain (``dsconfigad -show`` names it).
- Linux: none of PlanetPDF's choices depend on it yet (Office doesn't run there); never managed.

Asked once per run (it doesn't change while PlanetPDF runs). ``PLANETPDF_MANAGED`` = 1 makes any
copy count as managed; = 0 makes it count as personal only when PlanetPDF runs from its source (the
tests): in an installed copy a user's own variable could otherwise loosen what the computer's
setting decides (review 2026-12-11, finding 7). Pure Python, no Qt.
"""

from __future__ import annotations

import functools
import os
import subprocess
import sys


def reason() -> str:
    """Why this computer counts as shared or run by an organization, as the end of a sentence
    ("it is a terminal server"); "" when it doesn't."""
    forced = os.environ.get("PLANETPDF_MANAGED", "").strip()
    if forced == "1":
        return "it is managed by your organization"
    if forced == "0" and not getattr(sys, "frozen", False):
        return ""
    return _found()


@functools.lru_cache(maxsize=1)
def _found() -> str:
    if sys.platform == "win32":
        from planetpdf.core import windows_managed as w

        if w.terminal_server():
            return "it is a terminal server that several people use"
        domain = w.domain_name()
        if domain:
            return f"it is joined to the {domain} domain"
        organization = w.entra_organization()
        if organization:
            return f"it is joined to {organization} (Microsoft Entra ID)"
        return ""
    if sys.platform == "darwin":
        try:
            shown = subprocess.run(["/usr/sbin/dsconfigad", "-show"], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return ""
        for line in shown.stdout.splitlines():
            name, _, value = line.partition("=")
            if name.strip().lower() == "active directory domain" and value.strip():
                return f"it is joined to the {value.strip()} domain"
    return ""
