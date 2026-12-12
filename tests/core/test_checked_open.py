"""Phase 1 of the sandboxed reader (docs/SANDBOX-PLAN.md): every file is read in a reader before
PlanetPDF reads it, and a file that makes the reader fail is suspicious."""

from __future__ import annotations

import pymupdf
import pytest

from planetpdf.core import commands, sandbox
from planetpdf.core.document import PdfError


def _pdf(path, pages=3, **save):
    doc = pymupdf.open()
    for n in range(pages):
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 72), f"Page {n + 1}")
        page.add_text_annot((300, 300), "a note")
    doc.save(path, **save)
    return path


@pytest.fixture
def crashing(monkeypatch):
    """Readers that really crash (the test-only "crash" request) when asked to check page 2, as a
    hostile file's page would make them."""
    real = sandbox.Reader.request

    def request(self, op, body=b"", timeout=sandbox.REQUEST_SECONDS, **fields):
        if op == "check_page" and fields.get("page") == 1:
            return real(self, "crash", timeout=timeout)
        return real(self, op, body, timeout, **fields)

    monkeypatch.setattr(sandbox.Reader, "request", request)


def test_a_good_file_is_read_page_by_page(checked_open_on, tmp_path):
    seen = []
    result = checked_open_on.check(_pdf(tmp_path / "a.pdf").read_bytes(), "a.pdf",
                                   progress=lambda done, total, stage="": seen.append((done, total, stage)) or True)
    assert result.pages == 3 and not result.needs_password and not result.unreadable
    assert (0, 3, "Checking page") in seen and (2, 3, "Checking page") in seen  # (counted)
    if sandbox.sys.platform in ("win32", "linux"):
        assert result.locked, result.reason


def test_passwords_and_ordinary_problems_are_not_suspicious(checked_open_on, tmp_path):
    path = _pdf(tmp_path / "p.pdf", 1, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="o")
    assert checked_open_on.check(path.read_bytes(), "p.pdf").needs_password
    assert checked_open_on.check(path.read_bytes(), "p.pdf", "pw").pages == 1
    assert checked_open_on.check(b"this isn't a PDF", "x.pdf").unreadable


def test_a_file_that_crashes_the_reader_is_suspicious(checked_open_on, crashing, tmp_path):
    with pytest.raises(checked_open_on.SuspiciousFile) as caught:
        checked_open_on.check(_pdf(tmp_path / "bad.pdf").read_bytes(), "bad.pdf")
    assert caught.value.name == "bad.pdf"
    assert "suspicious" in checked_open_on.suspicious_text(caught.value)


def test_canceling_stops_the_check(checked_open_on, tmp_path):
    with pytest.raises(checked_open_on.CheckCanceled):
        checked_open_on.check(_pdf(tmp_path / "a.pdf").read_bytes(), "a.pdf",
                              progress=lambda done, total, stage="": stage != "Checking page")


def test_a_spare_reader_is_ready_and_replaced(checked_open_on, tmp_path):
    checked_open_on.prepare()
    for _ in range(300):
        if checked_open_on._spare is not None:
            break
        sandbox.threading.Event().wait(0.05)
    first = checked_open_on._spare
    assert first is not None
    checked_open_on.check(_pdf(tmp_path / "a.pdf", 1).read_bytes(), "a.pdf")
    assert first._dead  # (used for that file, then ended: never used for another)


def test_the_command_line_never_opens_a_suspicious_file(checked_open_on, crashing, tmp_path):
    path = _pdf(tmp_path / "bad.pdf")
    with pytest.raises(PdfError, match="never opens such files from the command line"):
        commands.run("info", {"file": str(path)})


def test_the_command_line_checks_then_works(checked_open_on, tmp_path):
    assert commands.run("info", {"file": str(_pdf(tmp_path / "a.pdf"))})["pages"] == 3


# --- review 2026-12-11: the bytes checked are the bytes read; content decides; errors and lost locks fail


def test_what_a_file_is_comes_from_its_content():
    from planetpdf.core import checked_open as CO

    assert CO.sniff(b"%PDF-1.7\n...") == "pdf" and CO.sniff(b"junk\n%PDF-1.4") == "pdf"
    assert CO.sniff(b"\x89PNG\r\n\x1a\n...") == "png" and CO.sniff(b"PK\x03\x04") is None
    assert CO.filetype_of("x.dat", b"%PDF-1.7") == "pdf"  # (finding 4: a PDF named .dat)
    assert CO.filetype_of("x.xps", b"PK\x03\x04") == "xps" and CO.filetype_of("x.docx", b"PK\x03\x04") is None
    assert CO.filetype_of("id.pfx", b"0\x82\x05") is None


def test_the_document_opened_is_the_one_checked_even_if_the_file_is_swapped(tmp_path):
    """Finding 3: PlanetPDF read the file again after the check, so a file swapped meanwhile was opened
    unchecked."""
    from planetpdf.core import checked_open as CO
    from planetpdf.core.document import PdfSession

    path = _pdf(tmp_path / "a.pdf", 3)
    CO.check(path.read_bytes(), "a.pdf", path=path)  # (with the check off, the bytes are still kept)
    _pdf(tmp_path / "swap.pdf", 1)
    (tmp_path / "swap.pdf").replace(path)  # (swapped after the check)
    session = PdfSession.open(path)
    assert session.page_count == 3
    session.close()
    session = PdfSession.open(path)  # (outside a command: given once; Revert reads the file as it is)
    assert session.page_count == 1
    session.close()


def test_a_command_reads_only_what_was_checked(checked_open_on, tmp_path, monkeypatch):
    """Finding 3 on the command line, and finding 4: a PDF named .dat is checked too."""
    path = _pdf(tmp_path / "a.dat", 3)
    real = checked_open_on.check
    seen = []

    def check(data, name, *args, **kwargs):
        seen.append(name)
        result = real(data, name, *args, **kwargs)
        _pdf(tmp_path / "swap.pdf", 1).replace(path)  # (swapped while it was being checked)
        return result

    monkeypatch.setattr(checked_open_on, "check", check)
    assert commands.run("info", {"file": str(path)})["pages"] == 3
    assert seen == ["a.dat"]
    assert not checked_open_on._checked  # (nothing kept once the command ended)


def test_an_error_reading_the_whole_document_is_suspicious(checked_open_on, tmp_path, monkeypatch):
    """Finding 3: an error in the step that reads every object was taken as clean, and PlanetPDF
    then parsed the rest of the file itself (a cycle in the page tree)."""
    real = sandbox.Reader.request

    def request(self, op, body=b"", timeout=sandbox.REQUEST_SECONDS, **fields):
        if op == "check_document":
            raise sandbox.ReaderError("cycle in page tree")
        return real(self, op, body, timeout, **fields)

    monkeypatch.setattr(sandbox.Reader, "request", request)
    with pytest.raises(checked_open_on.SuspiciousFile, match="whole document"):
        checked_open_on.check(_pdf(tmp_path / "a.pdf").read_bytes(), "a.pdf")


def test_a_reader_that_isnt_locked_is_refused_unless_allowed(checked_open_on, tmp_path, monkeypatch):
    """Finding 2: without a desktop the reader ran unlocked, and the command line went on with one line
    of warning."""
    real = sandbox.start_reader
    monkeypatch.setattr(checked_open_on.sandbox, "start_reader", lambda lock=True: real(lock=False))
    path = _pdf(tmp_path / "a.pdf", 1)
    with pytest.raises(checked_open_on.UnprotectedReader):
        checked_open_on.check(path.read_bytes(), "a.pdf")
    assert checked_open_on.check(path.read_bytes(), "a.pdf", unprotected_ok=True).pages == 1
    with pytest.raises(PdfError, match="--unprotected"):
        commands.run("info", {"file": str(path)})
    allowed = commands.Context(allow_unprotected=True)
    assert commands.run("info", {"file": str(path)}, allowed)["pages"] == 1


def test_the_command_line_keeps_no_spare_reader(checked_open_on, tmp_path):
    """Finding 2: one reader per command was left running after the command ended."""
    commands.run("info", {"file": str(_pdf(tmp_path / "a.pdf", 1))})
    assert checked_open_on._spare is None and not checked_open_on._starting.is_set()
