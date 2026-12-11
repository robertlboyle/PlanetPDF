"""The Layers panel's core (2026-12-09): listing, showing / hiding in the view only, saving as default."""

from __future__ import annotations

import pymupdf
import pytest

from planetpdf.core import layers as L
from planetpdf.core.document import PdfSession
from tests.fixtures.layered import layered_pdf


def _words(doc) -> list[str]:
    return doc[0].get_text().split()


@pytest.mark.parametrize("indirect", [False, True])
def test_layers_are_listed_as_the_file_orders_them(tmp_path, indirect):
    with pymupdf.open(layered_pdf(tmp_path / "l.pdf", indirect=indirect)) as doc:
        listed = L.layers(doc)
    assert [(x.name, x.kind, x.depth, x.shown, x.locked) for x in listed] == [
        ("A", "checkbox", 0, True, False), ("Group", "label", 0, False, True), ("B", "checkbox", 1, False, False),
        ("C", "checkbox", 1, True, True), ("<b>Bold</b> & co", "checkbox", 0, True, False)]
    assert all(x.ocg is not None for x in listed if x.kind != "label")
    assert [x.switchable for x in listed] == [True, False, True, False, True]


def test_showing_a_layer_changes_the_view_not_the_file(tmp_path):
    with pymupdf.open(layered_pdf(tmp_path / "l.pdf")) as doc:
        assert "BRAVO" not in _words(doc)
        L.set_shown(doc, 2, True)
        L.set_shown(doc, 0, False)
        assert "BRAVO" in _words(doc) and "ALPHA" not in _words(doc)
        assert L.differs_from_file(doc)
        with pymupdf.open(stream=doc.tobytes(), filetype="pdf") as saved:  # (what a save writes)
            assert "ALPHA" in _words(saved) and "BRAVO" not in _words(saved)
        L.reset_view(doc)
        assert "ALPHA" in _words(doc) and "BRAVO" not in _words(doc) and not L.differs_from_file(doc)


def test_a_locked_layer_cant_be_switched(tmp_path):
    with pymupdf.open(layered_pdf(tmp_path / "l.pdf")) as doc:
        with pytest.raises(L.LayerError):
            L.set_shown(doc, 3, False)


@pytest.mark.parametrize("indirect", [False, True])
def test_save_as_default_writes_the_visibility_into_the_file(tmp_path, indirect):
    with pymupdf.open(layered_pdf(tmp_path / "l.pdf", indirect=indirect)) as doc:
        L.set_shown(doc, 2, True)
        L.set_shown(doc, 4, False)
        assert L.save_as_default(doc) == 4
        with pymupdf.open(stream=doc.tobytes(), filetype="pdf") as saved:
            assert _words(saved) == ["ALPHA", "BRAVO", "CHARLIE"]
            assert [x.name for x in L.layers(saved)] == ["A", "Group", "B", "C", "<b>Bold</b> & co"]  # (order kept)
            assert not L.differs_from_file(saved)


def test_the_session_keeps_the_view_through_a_save_and_a_snapshot(tmp_path):
    session = PdfSession.open(layered_pdf(tmp_path / "l.pdf"))
    try:
        L.set_shown(session.doc, 2, True)
        session.layer_view = L.view_state(session.doc)
        session.restore_snapshot(session.snapshot())  # (as an undo does: a new document object)
        assert "BRAVO" in _words(session.doc)
        session.save()
        assert "BRAVO" in _words(session.doc)
        with pymupdf.open(tmp_path / "l.pdf") as on_disk:
            assert "BRAVO" not in _words(on_disk)
    finally:
        session.close()


def test_strings_are_decoded():
    bs = bytes([0x5C])
    assert L.text_of(b"(A" + bs + b"051 b" + bs + bs + b"c)") == "A) b" + chr(92) + "c"
    assert L.text_of(b"<FEFF00480069>") == "Hi"
    assert L.text_of(b"(caf" + bs + b"351)") == "café"


def test_a_file_without_an_order_lists_its_layers_but_cant_switch_them(tmp_path):
    doc = pymupdf.open()
    doc.new_page()
    a = doc.add_ocg("A", on=True)
    b = doc.add_ocg("B", on=False)
    doc.xref_set_key(doc.pdf_catalog(), "OCProperties", f"<</OCGs[{a} 0 R {b} 0 R]/D<</OFF[{b} 0 R]>>>>")
    doc = pymupdf.open(stream=doc.tobytes(), filetype="pdf")
    listed = L.layers(doc)
    assert [(x.name, x.shown, x.switchable) for x in listed] == [("A", True, False), ("B", False, False)]
