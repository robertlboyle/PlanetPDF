"""A file taken out of a PDF carries the PDF's "came from the internet" mark (security review
2026-11-27: a saved attachment had none, so Windows opened even a .cmd without warning)."""

from __future__ import annotations

import sys

import pytest

from planetpdf.core.zone_mark import carry_mark, mark_of

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows' Zone.Identifier stream")

MARK = "[ZoneTransfer]\nZoneId=3\nReferrerUrl=https://example.com/\n"


def test_an_attachment_gets_the_pdfs_mark(tmp_path):
    pdf = tmp_path / "from-the-web.pdf"
    pdf.write_bytes(b"%PDF-1.7")
    with open(f"{pdf}:Zone.Identifier", "w", encoding="utf-8") as stream:
        stream.write(MARK)
    saved = tmp_path / "note.cmd"
    saved.write_bytes(b"echo hi")
    assert carry_mark(pdf, saved)
    assert "ZoneId=3" in mark_of(saved)


def test_a_pdf_of_ones_own_gives_no_mark(tmp_path):
    pdf = tmp_path / "mine.pdf"
    pdf.write_bytes(b"%PDF-1.7")
    saved = tmp_path / "note.txt"
    saved.write_bytes(b"x")
    assert not carry_mark(pdf, saved) and mark_of(saved) is None
    assert not carry_mark(None, saved)


@pytest.mark.skipif(sys.platform not in ("win32", "darwin"), reason="the system's own mark")
def test_every_saved_attachment_is_marked(tmp_path):
    """Review 2026-12-11, finding 12: from a PDF without a mark, attachments were saved unmarked, so
    Office didn't block their macros."""
    pdf, saved = tmp_path / "own.pdf", tmp_path / "book.xlsx"
    pdf.write_bytes(b"%PDF-1.7")
    saved.write_bytes(b"x")
    assert carry_mark(pdf, saved, always=True) and "ZoneId=3" in mark_of(saved)


def test_macro_carrying_office_files_are_never_saved_out():
    from planetpdf.ui.save_path import RUNNABLE_SUFFIXES

    for suffix in (".xlsb", ".xls", ".doc", ".ppt", ".slk", ".iqy", ".xlsm"):
        assert suffix in RUNNABLE_SUFFIXES
    assert ".xlsx" not in RUNNABLE_SUFFIXES and ".docx" not in RUNNABLE_SUFFIXES
