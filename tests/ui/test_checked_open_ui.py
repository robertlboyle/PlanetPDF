"""Phase 1 of the sandboxed reader in the window: every way a file comes in is checked first; a
suspicious file is asked about (Don't Open by default), or never opened when the setting or an
administrator's policy says so."""

from __future__ import annotations

import pymupdf
import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from planetpdf.core import sandbox
from planetpdf.core.combine import CombineOptions
from planetpdf.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _pdf(path, pages=2):
    doc = pymupdf.open()
    for n in range(pages):
        doc.new_page(width=612, height=792).insert_text((72, 72), f"Page {n + 1}")
    doc.save(path)
    return path


@pytest.fixture
def window(qapp, tmp_path):
    win = MainWindow(tmp_path / "profile")
    yield win
    for doc in list(win.documents):
        doc.undo_stack.setClean()
    win.close()


@pytest.fixture
def crashing(monkeypatch):
    real = sandbox.Reader.request

    def request(self, op, body=b"", timeout=sandbox.REQUEST_SECONDS, **fields):
        if op == "check_page":
            return real(self, "crash", timeout=timeout)
        return real(self, op, body, timeout, **fields)

    monkeypatch.setattr(sandbox.Reader, "request", request)


def test_a_good_file_opens_after_the_check(checked_open_on, window, tmp_path):
    assert window.open_file(_pdf(tmp_path / "a.pdf"))
    assert window.session.page_count == 2


def test_a_suspicious_file_is_asked_about(checked_open_on, crashing, window, tmp_path, monkeypatch):
    asked = []
    answer = {"open": False}

    def ask(text, suspicious=True):
        asked.append(text)
        return answer["open"]

    monkeypatch.setattr(window, "open_suspicious_anyway", ask)
    path = _pdf(tmp_path / "bad.pdf")
    assert not window.open_file(path) and window.session is None
    assert "suspicious" in asked[0] and "bad.pdf" in asked[0]
    answer["open"] = True
    assert window.open_file(path) and window.session.page_count == 2  # (opened anyway, warned)


def test_the_question_defaults_to_dont_open(window, monkeypatch):
    seen = {}

    def run(box):
        seen["default"] = box.defaultButton().text()
        seen["buttons"] = [b.text() for b in box.buttons()]
        return 0

    monkeypatch.setattr(QMessageBox, "exec", run)
    assert window.open_suspicious_anyway("“bad.pdf” made it fail. This file is suspicious.") is False
    assert seen["default"] == "Don't Open"
    assert "Open Anyway (Not Protected)" in seen["buttons"]


@pytest.mark.parametrize("locked_by_policy", [False, True])
def test_with_the_setting_off_it_is_never_opened(window, monkeypatch, locked_by_policy):
    window.settings.offer_unprotected_open = False
    monkeypatch.setattr(type(window.settings), "locked", lambda self, name: locked_by_policy)
    said = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda parent, title, text: said.append(text)))
    monkeypatch.setattr(QMessageBox, "exec", lambda box: pytest.fail("asked although the setting is off"))
    assert window.open_suspicious_anyway("This file is suspicious.") is False
    assert ("your administrator" if locked_by_policy else "Preferences") in said[0]


def test_every_way_in_goes_through_the_check(window, tmp_path, monkeypatch):
    """Open, Insert Pages, Replace Pages, Compare, and Combine all check the file first (and stop
    when the check says no)."""
    checked = []
    monkeypatch.setattr(window, "check_untrusted",
                        lambda data, name, title, password=None, filetype="pdf", path=None: checked.append((name, title)))
    a, b, c = (_pdf(tmp_path / f"{n}.pdf") for n in "abc")
    assert not window.open_file(a)
    monkeypatch.undo()
    assert window.open_file(a)  # (now really open, to insert into)
    monkeypatch.setattr(window, "check_untrusted",
                        lambda data, name, title, password=None, filetype="pdf", path=None: checked.append((name, title)))
    assert not window.insert_pages_from_file(b, 0)
    assert not window.replace_pages([0], b)
    assert window.compare_documents(b) is None
    assert not window.combine_files([b, c], tmp_path / "out.pdf", CombineOptions())
    assert not window.create_pdf_from_file(c)  # (review 2026-12-11, finding 4: the Create tools too)
    from planetpdf.ui.batch_ui import BatchUi

    assert BatchUi(window).create_multiple([b, c], tmp_path / "made") == []
    assert [t for _, t in checked] == ["Open", "Insert Pages", "Replace Pages", "Compare Documents", "Combine Files",
                                       "Create PDF", "Create Multiple PDF Files", "Create Multiple PDF Files"]
    assert window.session.page_count == 2  # (nothing came in)
    assert not (tmp_path / "made").exists() or not list((tmp_path / "made").iterdir())


def test_a_comment_naming_certificate_encryption_doesnt_make_a_file_certificate_encrypted(
        checked_open_on, window, tmp_path, monkeypatch):
    """Review 2026-12-11, finding 4: "/Adobe.PubSec" in a comment brought up the Digital ID question
    without the reader; now the reader, which parses the file, decides."""
    path = tmp_path / "plain.pdf"
    data = _pdf(tmp_path / "x.pdf", 1).read_bytes().replace(b"%PDF-1.7", b"%PDF-1.7\n% /Adobe.PubSec", 1)
    path.write_bytes(data)
    monkeypatch.setattr(window, "open_certificate_encrypted", lambda *a, **k: pytest.fail("asked for a Digital ID"))
    assert window.open_file(path) and window.session.page_count == 1


def test_a_reader_that_isnt_locked_is_asked_about_once_a_run(checked_open_on, window, tmp_path, monkeypatch):
    """Review 2026-12-11, finding 2: an unlocked reader was used without a word in the window."""
    real = sandbox.start_reader
    monkeypatch.setattr(sandbox, "start_reader", lambda lock=True: real(lock=False))
    monkeypatch.setattr(MainWindow, "_unprotected_allowed", False)
    asked = []
    monkeypatch.setattr(window, "open_suspicious_anyway",
                        lambda text, suspicious=True: asked.append((text, suspicious)) or len(asked) > 1)
    path = _pdf(tmp_path / "a.pdf")
    assert not window.open_file(path)  # (Don't Open)
    assert "couldn't be locked" in asked[0][0] and asked[0][1] is False
    assert window.open_file(path) and window.open_file(_pdf(tmp_path / "b.pdf"))
    assert len(asked) == 2  # (once a run, after a yes)
