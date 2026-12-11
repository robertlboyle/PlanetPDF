"""Every file is read in the sandboxed reader before PlanetPDF reads it itself (docs/SANDBOX-PLAN.md,
Phase 1). No Qt.

`check(data, name, …)` gives the bytes to a fresh reader (`core/sandbox`), which parses the whole
document (every object, the outline, attachments, layers, form fields) and then draws every page
small and reads its text, links, comments, and fields, so every picture decoder and font loader in
MuPDF runs there first. A file that makes the reader crash, break the protocol, or take too long
raises `SuspiciousFile`: PlanetPDF then doesn't read it, unless the user, warned, opens it anyway
(`settings.offer_unprotected_open`, which an administrator's policy can lock off).
Ordinary problems (not a PDF, a damaged page, a wrong password) are not suspicious: MuPDF in
PlanetPDF reports those the usual way.

Each file gets a reader of its own (a reader that read a hostile file might lie about the next one);
one spare is kept started in the background so opening doesn't wait for a reader to start.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

from planetpdf.core import sandbox
from planetpdf.core.progress import Progress, report

LOG = logging.getLogger(__name__)
# The tests switch the check off for the hundreds of tests that open files (tests/conftest.py) and on
# again where it's what is being tested. Never an environment variable or a setting: nothing outside
# PlanetPDF's own code may turn the check off.
ENABLED = True
OPEN_SECONDS = 120   # parsing (and repairing) the whole file
PAGE_SECONDS = 60    # one page, drawn small: far more than any real page takes


class SuspiciousFile(Exception):
    """The reader failed on this file (crashed, broke the rules, hung): treat the file as hostile."""

    def __init__(self, name: str, detail: str, locked: bool):
        super().__init__(f"{name}: {detail}")
        self.name, self.detail, self.locked = name, detail, locked


class CheckCanceled(Exception):
    pass


@dataclass
class Checked:
    pages: int = 0
    needs_password: bool = False
    unreadable: str = ""      # not a document the reader could open (an ordinary error, not suspicious)
    locked: bool = False      # read in a locked reader (False: a separate process only; `reason` says why)
    how: str = ""
    reason: str = ""
    password: str | None = None  # (the one that opened it, when it needed one: the window passes it on)
    unprotected: bool = False    # the user opened a suspicious file anyway (never on the command line)


class NotOpened(Exception):
    """The check said no (a suspicious file the user didn't open anyway, or a canceled check)."""


def filetype_for(path) -> str:
    """The reader's name for a file's type, from its suffix (PDF when it isn't one it knows)."""
    from pathlib import Path

    from planetpdf.reader import FILETYPES

    suffix = Path(path).suffix.lower().lstrip(".")
    return suffix if suffix in FILETYPES else "pdf"


# -- one spare reader, started ahead ------------------------------------------------------------------
_spare: sandbox.Reader | None = None
_spare_lock = threading.Lock()
_starting = threading.Event()
_said_unlocked = False


def _start_spare() -> None:
    global _spare
    try:
        reader = sandbox.start_reader()
    except Exception:  # (a broken install: the next check starts one itself and reports it)
        LOG.exception("The spare reader didn't start")
        _starting.clear()
        return
    with _spare_lock:
        old, _spare = _spare, reader
    _starting.clear()
    if old is not None:
        old.close()


def prepare() -> None:
    """Start a spare reader in the background (PlanetPDF's start, and after each check)."""
    if not ENABLED or _starting.is_set():
        return
    with _spare_lock:
        if _spare is not None:
            return
    _starting.set()
    threading.Thread(target=_start_spare, daemon=True, name="spare-reader").start()


def _take() -> sandbox.Reader:
    global _spare
    with _spare_lock:
        reader, _spare = _spare, None
    if reader is None or reader._dead:
        reader = sandbox.start_reader()
    prepare()
    return reader


def shut_down() -> None:
    global _spare
    with _spare_lock:
        reader, _spare = _spare, None
    if reader is not None:
        reader.close()


# -- the check ------------------------------------------------------------------------------------------
def check(data: bytes, name: str, password: str | None = None, filetype: str = "pdf",
          progress: Progress | None = None) -> Checked:
    """Read ``data`` fully in a fresh reader. Raises SuspiciousFile, or CheckCanceled when ``progress``
    says stop."""
    global _said_unlocked
    if not ENABLED:
        return Checked(password=password)
    report(progress, 0, 0, f"Opening {name} in the protected reader")
    reader = _take()
    result = Checked(locked=reader.locked, how=reader.how, reason=reader.reason)
    if not reader.locked and not _said_unlocked:
        _said_unlocked = True
        LOG.warning("Files are read in a separate process, but it isn't locked: %s", reader.reason)
    try:
        try:
            result.pages = reader.open_document(data, password or "", filetype, timeout=OPEN_SECONDS)
        except sandbox.ReaderError as error:
            if "password" in str(error):
                result.needs_password = True
            else:
                result.unreadable = str(error)
            return result
        reader.request("check_document", timeout=OPEN_SECONDS)
        for page in range(result.pages):
            if not report(progress, page, result.pages, "Checking page"):
                raise CheckCanceled()
            try:
                reader.request("check_page", page=page, timeout=PAGE_SECONDS)
            except sandbox.ReaderError:
                pass  # (a damaged page: PlanetPDF shows it the usual way)
        report(progress, result.pages, result.pages, "Checking page")
        return result
    except sandbox.ReaderError:
        return result  # (the document part raised an ordinary error: not suspicious)
    except sandbox.ReaderFailed as failure:
        raise SuspiciousFile(name, str(failure), reader.locked) from None
    finally:
        reader.close()


def suspicious_text(error: SuspiciousFile) -> str:
    """What PlanetPDF says about such a file (the window's question and the command line's refusal)."""
    return (f"“{error.name}” made PlanetPDF's protected reader fail ({error.detail}).\n\n"
            "This file is suspicious: files that make PDF programs fail are often made to attack them. "
            "A damaged file can do this too.")
