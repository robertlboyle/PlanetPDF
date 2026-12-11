"""Sanitize Document asks what to do with content PlanetPDF shows but other viewers hide by a layer
rule, unless the administrator's policy decides."""

from __future__ import annotations

import pymupdf
import pytest
from PySide6.QtWidgets import QApplication

from planetpdf.core.redaction.sanitize import SanitizeOptions
from planetpdf.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(qapp, tmp_path):
    doc = pymupdf.open()
    page = doc.new_page()
    on = doc.add_ocg("L1 on", on=True)
    off = doc.add_ocg("L2 off", on=False)
    page.insert_text((72, 72), "VISIBLE-TEXT")
    page.insert_text((72, 100), "VE-DISPUTED", oc=doc.set_ocmd(ve=["and", on, off]))
    path = tmp_path / "layers.pdf"
    doc.save(path)
    w = MainWindow(tmp_path / "profile")
    w.open_file(path)
    yield w
    w.undo_stack.setClean()
    w.close()


def _text(win) -> str:
    return win.session.doc[0].get_text()


@pytest.mark.parametrize("answer, shown", [("remove", False), ("keep", True)])
def test_the_user_is_asked(win, monkeypatch, answer, shown):
    asked = []
    monkeypatch.setattr(win, "ask_disputed_layers", lambda reason: asked.append(reason) or answer)
    assert win.sanitize_document(SanitizeOptions())
    assert asked and "other PDF viewers" in asked[0]
    assert ("VE-DISPUTED" in _text(win)) is shown


def test_cancel_changes_nothing(win, monkeypatch):
    monkeypatch.setattr(win, "ask_disputed_layers", lambda reason: None)
    assert not win.sanitize_document(SanitizeOptions())
    assert "VE-DISPUTED" in _text(win) and not win.undo_stack.count()


def test_the_administrators_choice_isnt_asked(win, monkeypatch):
    win.settings.sanitize_disputed_layers = "remove"  # (what a policy holds it at)
    monkeypatch.setattr(win, "ask_disputed_layers", lambda reason: pytest.fail("asked"))
    assert win.sanitize_document(SanitizeOptions())
    assert "VE-DISPUTED" not in _text(win)
