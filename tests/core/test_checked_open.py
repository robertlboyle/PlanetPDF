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
