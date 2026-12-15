"""The bar that says the PlanetPDF printer is paused: offered Resume only in a way the user can
finish (as they are, or Windows' Yes / No prompt), never a prompt on a shared or managed computer
or for a standard user, and never anything that waits on anyone."""

from __future__ import annotations

import sys
import time

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from planetpdf.ui import printer_notice as N
from planetpdf.ui.main_window import MainWindow


def _yes():
    return True


def _no():
    return False


def _none():
    return ""


@pytest.mark.parametrize(("manage", "managed", "remote", "elevate", "refusal", "expected"), [
    (True, "it is a terminal server", True, False, "x", "direct"),  # (allowed as they are: no prompt anywhere)
    (False, "", False, True, "", "prompt"),
    (False, "it is a terminal server", False, True, "", "ask"),
    (False, "", True, True, "", "ask"),  # (Remote Desktop)
    (False, "", False, False, "", "ask"),  # (a standard user: the prompt would want someone else's password)
    (False, "", False, True, "the folder is open", "ask"),
])
def test_way(manage, managed, remote, elevate, refusal, expected):
    assert N.way(lambda: manage, lambda: managed, lambda: remote, lambda: elevate, lambda: refusal) == expected


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def notice(qapp, tmp_path, monkeypatch):
    w = MainWindow(tmp_path / "profile")
    monkeypatch.setattr(w, "save_settings_now", lambda: None)
    w.show()
    bar = N.PrinterNotice(w)
    w.centralWidget().layout().insertWidget(0, bar)
    state = {"paused": True}
    monkeypatch.setattr(bar, "printer_paused", lambda: state["paused"])
    bar.state = state
    yield bar
    w.undo_stack.setClean()
    w.close()


def _wait(condition, seconds=5.0):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    return condition()


def test_ask_has_no_button_and_says_whom_to_ask(notice, monkeypatch):
    monkeypatch.setattr(notice, "resume_way", lambda: "ask")
    notice.check()
    assert notice.isVisible() and not notice.resume_button.isVisible()
    assert "Ask whoever looks after this computer" in notice.label.text()
    notice.resume()  # (nothing to start: no prompt for this user)
    assert not notice._busy


def test_direct_resumes_without_a_prompt(notice, monkeypatch):
    monkeypatch.setattr(notice, "resume_way", lambda: "direct")
    monkeypatch.setattr(notice, "run_as_administrator", lambda: pytest.fail("no prompt when allowed as they are"))

    def resumed():
        notice.state["paused"] = False
        return True

    monkeypatch.setattr(notice, "resume_directly", resumed)
    notice.check()
    notice.resume_button.click()
    assert _wait(lambda: not notice.isVisible())


def test_prompt_canceled_changes_nothing_and_can_be_tried_again(notice, monkeypatch):
    if sys.platform != "win32":
        pytest.skip("Windows' prompt")
    from planetpdf.core import windows_elevate as E
    monkeypatch.setattr(notice, "resume_way", lambda: "prompt")

    def canceled():
        raise E.ElevationCanceled()

    monkeypatch.setattr(notice, "run_as_administrator", canceled)
    notice.check()
    notice.resume_button.click()
    assert _wait(lambda: not notice._busy)
    assert notice.isVisible() and notice.resume_button.isEnabled()
    assert "canceled" in notice.label.text()


def test_prompt_runs_in_the_background(notice, monkeypatch):
    monkeypatch.setattr(notice, "resume_way", lambda: "prompt")
    started, release = [], []

    def slow():
        started.append(1)
        while not release:
            time.sleep(0.01)
        notice.state["paused"] = False
        return 0

    monkeypatch.setattr(notice, "run_as_administrator", slow)
    notice.check()
    notice.resume_button.click()
    assert _wait(lambda: started)
    QCoreApplication.processEvents()  # (the window keeps working while Windows' prompt is up)
    assert notice._busy and "PlanetPDF works as usual" in notice.label.text()
    release.append(1)
    assert _wait(lambda: not notice.isVisible())


def test_close_and_dont_tell_me_again(notice, monkeypatch):
    monkeypatch.setattr(notice, "resume_way", lambda: "ask")
    notice.check()
    notice.dismiss()
    notice.check()
    assert not notice.isVisible()  # (closed: not again this run)
    notice.state["paused"] = False
    notice.check()
    notice.state["paused"] = True
    notice.check()
    assert notice.isVisible()  # (resumed, then paused again: said again)
    notice.never()
    assert notice.window_.settings.printer_paused_notice is False
    notice.dismissed = False
    notice.check()
    assert not notice.isVisible()


def test_not_shown_when_not_paused(notice, monkeypatch):
    notice.state["paused"] = False
    notice.check()
    assert not notice.isVisible()
