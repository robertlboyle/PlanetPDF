"""Every file is read in the sandboxed reader before PlanetPDF reads it itself (docs/SANDBOX-PLAN.md,
Phase 1). No Qt.

`check(data, name, …)` gives the bytes to a fresh reader (`core/sandbox`), which parses the whole
document (every object, the outline, attachments, layers, form fields) and then draws every page
small and reads its text, links, comments, and fields, so every picture decoder and font loader in
MuPDF runs there first. A file that makes the reader crash, break the protocol, or take too long
raises `SuspiciousFile`: PlanetPDF then doesn't read it, unless the user, warned, opens it anyway
(`settings.offer_unprotected_open`, which an administrator's policy can lock off).
Ordinary problems (not a PDF, a damaged page, a wrong password) are not suspicious: MuPDF in
PlanetPDF reports those the usual way. But an error while the whole document is read (the step
that walks every object) is: the rest of the file was then never read in the reader.

What PlanetPDF opens afterwards is the bytes that were checked, never the file again: ``remember``
keeps them (by the file's path) and ``open_path`` / ``checked_bytes`` give them back, so a file
swapped on disk during or after the check is never read (review 2026-12-11, finding 3).

A reader that couldn't be locked counts as a failure too (``UnprotectedReader``): the window asks
(or refuses, with ``offer_unprotected_open`` off), and the command line refuses unless told
``--unprotected`` (finding 2).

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


class UnprotectedReader(Exception):
    """The reader ran, but not locked (``reason`` says why): the file wasn't read under protection."""

    def __init__(self, name: str, reason: str):
        super().__init__(f"{name}: {reason}")
        self.name, self.reason = name, reason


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


# What a file's first bytes say it is (MuPDF decides by content too, whatever the name says)
MAGIC = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF87a", "gif"), (b"GIF89a", "gif"),
         (b"II*\x00", "tif"), (b"MM\x00*", "tif"), (b"BM", "bmp"), (b"8BPS", "psd"), (b"\x00\x00\x00\x0cjP  ", "jp2"),
         (b"\xff\x4f\xff\x51", "jpx"), (b"II\xbc", "jxr"))


def sniff(head: bytes) -> str | None:
    """The reader's name for a file's type from its first bytes (``head``: at least 1 KB), or None.
    A PDF is one wherever "%PDF-" is in the first kilobyte, as MuPDF and Acrobat take it."""
    if b"%PDF-" in head[:1024]:
        return "pdf"
    for magic, kind in MAGIC:
        if head.startswith(magic):
            return kind
    return None


def filetype_of(path, head: bytes | None = None) -> str | None:
    """What the reader should open ``path`` as: by its content first (a PDF named ".dat" is a PDF:
    review 2026-12-11, finding 4), else by its name; None = not a kind of file PlanetPDF reads as a
    document (a Digital ID, an Office file, a list)."""
    from pathlib import Path

    from planetpdf.reader import FILETYPES

    if head is None:
        try:
            with open(path, "rb") as f:
                head = f.read(1024)
        except OSError:
            head = b""
    found = sniff(head)
    if found:
        return found
    suffix = Path(path).suffix.lower().lstrip(".")
    return suffix if suffix in FILETYPES else None


def filetype_for(path, head: bytes | None = None) -> str:
    """``filetype_of``, PDF when it says None."""
    return filetype_of(path, head) or "pdf"


# -- the bytes that were checked -------------------------------------------------------------------
_checked: dict[str, bytes] = {}
_checked_lock = threading.Lock()
_scopes = 0
MAX_REMEMBERED = 16


def _key(path) -> str:
    import os
    from pathlib import Path

    return os.path.normcase(str(Path(path).resolve()))


def remember(path, data: bytes) -> None:
    """These are the bytes of ``path`` that were checked: what PlanetPDF reads for it next."""
    with _checked_lock:
        _checked.pop(_key(path), None)
        _checked[_key(path)] = data
        while len(_checked) > MAX_REMEMBERED:
            _checked.pop(next(iter(_checked)))


def checked_bytes(path) -> bytes | None:
    """The checked bytes of ``path`` (None: none were kept). Outside a ``scope`` they are given once:
    a later read (Revert, a reload after saving) reads the file as it is then."""
    with _checked_lock:
        key = _key(path)
        return _checked.get(key) if _scopes else _checked.pop(key, None)


def forget(path) -> None:
    """``path`` was written by PlanetPDF: its checked bytes are no longer the file."""
    with _checked_lock:
        _checked.pop(_key(path), None)


class scope:
    """A command: the checked bytes of its inputs are kept for every read until it ends."""

    def __enter__(self):
        global _scopes
        with _checked_lock:
            _scopes += 1
        return self

    def __exit__(self, *exc):
        global _scopes
        with _checked_lock:
            _scopes -= 1
            if not _scopes:
                _checked.clear()


def open_path(path, filetype: str | None = None):
    """``pymupdf.open`` of ``path``: its checked bytes when there are some, else the file."""
    import pymupdf

    data = checked_bytes(path)
    if data is None:
        return pymupdf.open(path)
    return pymupdf.open(stream=data, filetype=filetype or filetype_for(path, data[:1024]))


def read_path(path) -> bytes:
    """The bytes of ``path``: the checked ones when there are some, else the file's."""
    from pathlib import Path

    data = checked_bytes(path)
    return Path(path).read_bytes() if data is None else data


# -- one spare reader, started ahead ------------------------------------------------------------------
_spare: sandbox.Reader | None = None
_spare_lock = threading.Lock()
_starting = threading.Event()
_said_unlocked = False
_want_spare = False  # (the window keeps a spare; the command line never does: it would outlive the command)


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
    global _want_spare
    if not ENABLED or _starting.is_set():
        return
    _want_spare = True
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
    if _want_spare:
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
          progress: Progress | None = None, *, path=None, unprotected_ok: bool = False) -> Checked:
    """Read ``data`` fully in a fresh reader. Raises SuspiciousFile, UnprotectedReader (the reader
    couldn't be locked, unless ``unprotected_ok``), or CheckCanceled when ``progress`` says stop.
    ``path``: the file ``data`` came from; what PlanetPDF then reads for it is ``data`` (``remember``)."""
    global _said_unlocked
    if path is not None:
        remember(path, data)
    if not ENABLED:
        return Checked(password=password)
    report(progress, 0, 0, f"Opening {name} in the protected reader")
    reader = _take()
    result = Checked(locked=reader.locked, how=reader.how, reason=reader.reason)
    if not reader.locked:
        if not _said_unlocked:
            _said_unlocked = True
            LOG.warning("Files are read in a separate process, but it isn't locked: %s", reader.reason)
        if not unprotected_ok:
            reader.close()
            raise UnprotectedReader(name, reader.reason or "it isn't locked")
    try:
        try:
            result.pages = reader.open_document(data, password or "", filetype, timeout=OPEN_SECONDS)
        except sandbox.ReaderError as error:
            if "password" in str(error):
                result.needs_password = True
            else:
                result.unreadable = str(error)
            return result
        try:
            reader.request("check_document", timeout=OPEN_SECONDS)
        except sandbox.ReaderError as error:
            # (the rest of the file was never read in the reader: PlanetPDF would be the first to)
            raise SuspiciousFile(name, f"it couldn't read the whole document: {error}", reader.locked) from None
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


def unprotected_text(error: UnprotectedReader) -> str:
    """What PlanetPDF says when the reader couldn't be locked."""
    return (f"PlanetPDF's protected reader couldn't be locked on this computer ({error.reason}), so “{error.name}” "
            "can't be read under its protection.")


def suspicious_text(error: SuspiciousFile) -> str:
    """What PlanetPDF says about such a file (the window's question and the command line's refusal)."""
    return (f"“{error.name}” made PlanetPDF's protected reader fail ({error.detail}).\n\n"
            "This file is suspicious: files that make PDF programs fail are often made to attack them. "
            "A damaged file can do this too.")
