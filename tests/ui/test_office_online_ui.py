"""The window asks before a workbook that fetches data from the internet is converted (2026-12-08)."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from planetpdf.core import office
from planetpdf.core.office_safety import OnlineData, OnlineDataQuestion
from planetpdf.ui import online_data
from planetpdf.ui.main_window import MainWindow
from planetpdf.ui.tasks import TaskCanceled


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(qapp, tmp_path):
    w = MainWindow(tmp_path / "profile")
    w.show()
    QCoreApplication.processEvents()
    yield w
    w.undo_stack.setClean()
    w.close()


def _found() -> OnlineData:
    return OnlineData(microsoft={"stock prices (STOCKHISTORY)"})


def _fake_office(monkeypatch, calls):
    def to_pdf(source, target, *, allow_online=False):
        calls.append(allow_online)
        if not allow_online:
            raise OnlineDataQuestion(Path(source), _found())
        Path(target).write_bytes(b"%PDF-1.4\n%done\n")

    monkeypatch.setattr(office, "to_pdf", to_pdf)
    monkeypatch.setattr(office, "app_for", lambda path: "excel")


@pytest.mark.parametrize("answer", [True, False])
def test_create_pdf_asks_and_converts_only_after_a_yes(win, tmp_path, monkeypatch, answer):
    calls, asked = [], []
    _fake_office(monkeypatch, calls)
    monkeypatch.setattr(online_data, "ask_online", lambda parent, files: asked.append(files) or answer)
    source = tmp_path / "stocks.xlsx"
    source.write_bytes(b"x")
    if answer:
        assert win._office_pdf(source).startswith(b"%PDF")
        assert calls == [False, True]
    else:
        with pytest.raises(TaskCanceled):
            win._office_pdf(source)
        assert calls == [False]
    assert asked and asked[0][0][0] == "stocks.xlsx"


def test_create_multiple_asks_once_for_all_of_them(win, tmp_path, monkeypatch):
    calls, asked = [], []
    _fake_office(monkeypatch, calls)
    monkeypatch.setattr(online_data, "ask_online", lambda parent, files: asked.append(files) or True)
    monkeypatch.setattr(win, "show_message", lambda title, text: None)
    files = []
    for name in ("a.xlsx", "b.xlsx"):
        files.append(tmp_path / name)
        files[-1].write_bytes(b"x")
    results = win.batch.create_multiple(files, tmp_path / "out")
    assert len(asked) == 1 and [n for n, _ in asked[0]] == ["a.xlsx", "b.xlsx"]
    assert all(r.output is not None for r in results)


def test_the_question_warns_and_defaults_to_no(qapp, monkeypatch):
    text = online_data.question_text([("stocks.xlsx", _found())])
    assert "Microsoft" in text and "stocks.xlsx" in text and "STOCKHISTORY" in text
    shown = []

    def exec_(box):
        shown.append((box.text(), box.defaultButton().text()))
        return 0  # (closed without choosing: the default, Don't Convert)

    monkeypatch.setattr(QMessageBox, "exec", exec_)
    assert online_data.ask_online(None, [("stocks.xlsx", _found())]) is False
    assert shown and shown[0][1] == "Don't Convert"
