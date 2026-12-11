"""View ▸ Show/Hide ▸ Navigation Panes ▸ Layers (Acrobat's Layers pane): the
document's layers, as the file orders them, each with a check box that shows or hides it.

Showing or hiding a layer changes only the view (and printing, which draws what the view shows); the
file keeps its own settings until **Save as Default** writes the current visibility into it, as one
undo step. Layers the file locks can't be switched; layers that other viewers show or hide by
themselves (by zoom, language, or for printing) say so. Names come from the file and are shown as
plain text only.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                               QWidget)

from planetpdf.core import layers as L
from planetpdf.ui import plain

if TYPE_CHECKING:
    from planetpdf.ui.main_window import MainWindow

NUMBER = Qt.ItemDataRole.UserRole
LOCKED_TIP = "The file locks this layer, so it can't be shown or hidden."
RADIO_TIP = "One of a group: showing it hides the others in its group."
RULE_TIP = ("Other PDF viewers may show or hide this layer by themselves (for example at some zooms, in some "
            "languages, or when printing).")
VIEW_NOTE = ("Showing or hiding layers changes only what you see and print here. Click Save as Default to keep "
             "it in the file.")
NO_ORDER_NOTE = ("This file doesn't list its layers for viewers, so PlanetPDF shows them as the file sets them and "
                 "can't switch them.")


class LayersPanel(QWidget):
    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self._window = window
        self._filling = False
        self.heading = plain.plain(QLabel(self))
        self.tree = QTreeWidget(self)
        self.tree.setHeaderHidden(True)
        self.tree.setAccessibleName("Layers")
        self.tree.setAccessibleDescription("Each layer of the document; check one to show it, uncheck it to hide it.")
        self.tree.itemChanged.connect(self._changed)
        self.show_all_button = QPushButton("Show All", self)
        self.show_all_button.setToolTip("Show every layer that can be switched")
        self.show_all_button.clicked.connect(self.show_all)
        self.reset_button = QPushButton("Reset", self)
        self.reset_button.setToolTip("Show and hide the layers as the file sets them")
        self.reset_button.clicked.connect(self.reset)
        self.save_button = QPushButton("Save as Default", self)
        self.save_button.setToolTip("Keep the layers shown and hidden as they are now in the file (Edit ▸ Undo "
                                    "takes it back)")
        self.save_button.clicked.connect(self.save_as_default)
        row = QHBoxLayout()
        for button in (self.show_all_button, self.reset_button, self.save_button):
            row.addWidget(button)
        self.note = plain.plain(QLabel(self))
        self.note.setWordWrap(True)
        self.note.setStyleSheet("color: palette(placeholder-text);")
        layout = QVBoxLayout(self)
        layout.addWidget(self.heading)
        layout.addWidget(self.tree, 1)
        layout.addLayout(row)
        layout.addWidget(self.note)
        self.refresh()

    # --- showing ----------------------------------------------------------------------------------

    def _layers(self) -> list[L.Layer]:
        session = self._window.session
        if session is None:
            return []
        try:
            return L.layers(session.doc)
        except Exception:  # noqa: BLE001 (a file whose layers can't be read: none listed)
            return []

    def refresh(self) -> None:
        """List the open document's layers as they are shown now."""
        session = self._window.session
        items = self._layers()
        self._filling = True
        try:
            self.tree.clear()
            parents: list[QTreeWidgetItem | None] = [None]
            for layer in items:
                depth = max(0, min(layer.depth, len(parents) - 1))
                parent = parents[depth]
                item = QTreeWidgetItem(parent) if parent is not None else QTreeWidgetItem(self.tree)
                item.setText(0, layer.name or "(unnamed layer)")  # (plain text: names come from the file)
                item.setData(0, NUMBER, layer.number)
                tips = []
                if layer.kind == "label":
                    font = QFont(item.font(0))
                    font.setBold(True)
                    item.setFont(0, font)
                    item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                else:
                    flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                    if layer.switchable:
                        flags |= Qt.ItemFlag.ItemIsUserCheckable
                    item.setFlags(flags)
                    item.setCheckState(0, Qt.CheckState.Checked if layer.shown else Qt.CheckState.Unchecked)
                    if layer.locked and layer.number >= 0:
                        tips.append(LOCKED_TIP)
                    if layer.kind == "radio":
                        tips.append(RADIO_TIP)
                    if layer.by_rule:
                        tips.append(RULE_TIP)
                    item.setData(0, Qt.ItemDataRole.AccessibleDescriptionRole,
                                 ("shown" if layer.shown else "hidden") + ("; locked" if layer.locked else ""))
                item.setToolTip(0, plain.tip("\n".join([layer.name, *tips]) if tips else layer.name))
                del parents[depth + 1:]
                parents.append(item)
            self.tree.expandAll()
        finally:
            self._filling = False
        switchable = [layer for layer in items if layer.switchable]
        if session is None:
            self.heading.setText("")
        elif not items:
            self.heading.setText("This document has no layers.")
        else:
            count = sum(1 for layer in items if layer.kind != "label")
            self.heading.setText(f"{count} layer{'s' if count != 1 else ''}")
        self.note.setText("" if not items else VIEW_NOTE if switchable else NO_ORDER_NOTE)
        changed = bool(session is not None and session.layer_view and L.differs_from_file(session.doc))
        self.show_all_button.setEnabled(any(not layer.shown for layer in switchable))
        self.reset_button.setEnabled(changed)
        self.save_button.setEnabled(changed and all(layer.ocg is not None for layer in items if layer.kind != "label"))

    # --- switching --------------------------------------------------------------------------------

    def _changed(self, item: QTreeWidgetItem, _column: int) -> None:
        if self._filling:
            return
        number = item.data(0, NUMBER)
        if number is None or number < 0:
            return
        self.set_shown(int(number), item.checkState(0) == Qt.CheckState.Checked)

    def set_shown(self, number: int, shown: bool) -> None:
        """Show or hide layer ``number`` (its entry's number) in the view."""
        session = self._window.session
        if session is None:
            return
        try:
            L.set_shown(session.doc, number, shown)
        except L.LayerError as exc:
            self._window.statusBar().showMessage(str(exc), 8000)
        self._shown_changed()

    def show_all(self) -> None:
        session = self._window.session
        if session is None:
            return
        for layer in L.layers(session.doc):
            if layer.switchable and not layer.shown:
                L.set_shown(session.doc, layer.number, True)
        self._shown_changed()

    def reset(self) -> None:
        """Back to the file's own settings."""
        session = self._window.session
        if session is None or not session.layer_view:
            return
        L.reset_view(session.doc)
        self._shown_changed()

    def _shown_changed(self) -> None:
        session = self._window.session
        session.layer_view = L.view_state(session.doc)
        if not L.differs_from_file(session.doc):
            session.layer_view = ()
        self._window.content_changed(set(range(session.page_count)))
        self.refresh()
        shown = sum(1 for _n, _name, on in L.view_state(session.doc) if on)
        self._window.statusBar().showMessage(f"Layers: {shown} shown (the file is unchanged)", 5000)

    def save_as_default(self) -> None:
        """The layers' visibility now written into the file, as one undo step."""
        from planetpdf.ui.commands import DocumentSnapshotCommand

        def save(session) -> None:
            count = L.save_as_default(session.doc)
            session.layer_view = ()
            session.mark_modified()
            return count

        try:
            self._window.push_command(DocumentSnapshotCommand.applied(self._window, save, "Save Layer Visibility"))
        except L.LayerError as exc:
            self._window.statusBar().showMessage(str(exc), 10000)
            return
        self.refresh()
        self._window.statusBar().showMessage("The layers' visibility is saved in the document as its default "
                                             "(save the file to keep it).", 8000)

