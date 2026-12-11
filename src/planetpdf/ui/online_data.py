"""The question before a workbook that fetches data from the internet is turned into a PDF, with a
warning that converting it sends information to Microsoft.
Asked only where ``office_safety.online_rule`` allows it: on a terminal server, or a computer
joined to a domain or Microsoft Entra ID, such files are refused without a question."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox, QWidget

from planetpdf.core.office_safety import OnlineData


def question_text(files: Sequence[tuple[str, OnlineData]]) -> str:
    """The question's words: what each file fetches, and what going ahead does."""
    together = OnlineData()
    for _name, found in files:
        together.add(found)
    if len(files) == 1:
        name, found = files[0]
        head = (f"“{name}” fetches data from the internet when Excel opens it:\n\n"
                + "\n".join(f"• {line}" for line in found.lines()))
        ending = "Convert it anyway?"
    else:
        head = "These files fetch data from the internet when Excel opens them:\n\n" + "\n".join(
            f"• {name}: {'; '.join(found.lines())}" for name, found in files[:12])
        if len(files) > 12:
            head += f"\n• and {len(files) - 12} more"
        ending = "Convert them anyway?"
    return f"{head}\n\n{together.warning()}\n\nOnly go ahead if you trust where the file came from. {ending}"


def ask_online(parent: QWidget | None, files: Sequence[tuple[str, OnlineData]]) -> bool:
    """True when the user chose to convert the files anyway (the default is not to)."""
    if not files:
        return False
    box = QMessageBox(QMessageBox.Icon.Warning, "Data from the Internet", "", parent=parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(question_text(files))
    go = box.addButton("Convert Anyway" if len(files) == 1 else f"Convert All {len(files)}",
                       QMessageBox.ButtonRole.AcceptRole)
    stop = box.addButton("Don't Convert", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(stop)
    box.setEscapeButton(stop)
    box.exec()
    return box.clickedButton() is go
