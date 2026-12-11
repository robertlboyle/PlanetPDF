"""The Layers panel (2026-12-09): opens for files with layers, switches them in the view only, saves
their visibility as one undo step, and shows names from the file as plain text."""

from __future__ import annotations

import pymupdf
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMenu

from planetpdf.ui.main_window import MainWindow
from tests.fixtures.layered import layered_pdf


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(qapp, tmp_path):
    w = MainWindow(tmp_path / "profile")
    yield w
    for other in MainWindow.open_windows():
        other.undo_stack.setClean()
        other.close()


def _items(panel):
    out = []

    def walk(item):
        out.append(item)
        for i in range(item.childCount()):
            walk(item.child(i))

    for i in range(panel.tree.topLevelItemCount()):
        walk(panel.tree.topLevelItem(i))
    return out


def _words(w):
    return w.session.doc[0].get_text().split()


def test_a_file_with_layers_opens_on_the_layers_panel(win, tmp_path):
    win.open_file(layered_pdf(tmp_path / "l.pdf"))
    assert win._layers_dock.isVisibleTo(win)
    names = [item.text(0) for item in _items(win.layers_panel)]
    assert names == ["A", "Group", "B", "C", "<b>Bold</b> & co"]  # (markup shown as written)
    assert win.layers_panel.heading.text() == "4 layers"
    assert win.layers_panel.heading.textFormat() == Qt.TextFormat.PlainText
    menus = win.findChildren(QMenu)
    assert any(win.act_layers_panel in menu.actions() for menu in menus)  # (View > Show/Hide > Navigation Panes)


def test_checking_a_layer_shows_it_without_changing_the_file(win, tmp_path):
    win.open_file(layered_pdf(tmp_path / "l.pdf"))
    b = _items(win.layers_panel)[2]
    assert b.checkState(0) == Qt.CheckState.Unchecked and "BRAVO" not in _words(win)
    b.setCheckState(0, Qt.CheckState.Checked)
    assert "BRAVO" in _words(win)
    assert win.undo_stack.isClean() and not win.session.is_modified  # (a view change, not an edit)
    assert win.layers_panel.save_button.isEnabled() and win.layers_panel.reset_button.isEnabled()
    locked = _items(win.layers_panel)[3]
    assert not (locked.flags() & Qt.ItemFlag.ItemIsUserCheckable)
    win.layers_panel.reset()
    assert "BRAVO" not in _words(win) and not win.layers_panel.save_button.isEnabled()


def test_save_as_default_is_one_undo_step(win, tmp_path):
    path = layered_pdf(tmp_path / "l.pdf")
    win.open_file(path)
    _items(win.layers_panel)[2].setCheckState(0, Qt.CheckState.Checked)
    win.layers_panel.save_as_default()
    assert win.undo_stack.count() == 1 and win.undo_stack.undoText() == "Save Layer Visibility"
    with pymupdf.open(stream=win.session.snapshot(), filetype="pdf") as saved:
        assert "BRAVO" in saved[0].get_text()
    win.undo_stack.undo()
    assert "BRAVO" not in _words(win)
    assert _items(win.layers_panel)[2].checkState(0) == Qt.CheckState.Unchecked


def test_a_file_without_layers_says_so(win, pdf_copy):
    win.open_file(pdf_copy("text.pdf"))
    assert not win._layers_dock.isVisibleTo(win)
    win._layers_dock.show()
    assert win.layers_panel.heading.text() == "This document has no layers."
