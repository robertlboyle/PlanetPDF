"""The window's part of the security review of 1.0.11 (2026-12-07): signatures on opening,
protected inputs, the permissions password before protection changes, a temporary printout
folder, program attachments, and the sanitized copy's note."""

from __future__ import annotations

import pymupdf
import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

from planetpdf.core.document import Protection
from planetpdf.core.signing.digital import SignOptions, sign_pdf
from planetpdf.core.signing.providers.pkcs12 import Pkcs12Provider
from planetpdf.ui.main_window import MainWindow
from tests.fixtures.certs import PFX_PASSWORD, SIGNER_NAME
from tests.fixtures.generate import make_text_pdf


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(qapp, tmp_path):
    w = MainWindow(tmp_path / "profile")
    w.resize(1100, 850)
    w.show()
    QCoreApplication.processEvents()
    yield w
    w.undo_stack.setClean()
    w.close()


def _limits_only(tmp_path):
    plain = make_text_pdf(tmp_path / "plain.pdf")
    path = tmp_path / "perm.pdf"
    with pymupdf.open(plain) as doc:
        doc.save(path, **Protection(permissions_password="permpw1", allow_print=False).save_args())
    return path


def test_a_file_whose_signed_page_was_deleted_shows_its_signature_on_opening(win, tmp_path, test_certs):
    """It said "This document has no digital signatures"; Check Again said it was changed."""
    source = make_text_pdf(tmp_path / "src.pdf")
    signed = tmp_path / "signed.pdf"
    sign_pdf(source, signed, Pkcs12Provider(test_certs.pfx, PFX_PASSWORD), 0, (72, 600, 300, 680), SignOptions())
    with pymupdf.open(signed) as doc:
        doc.delete_page(0)
        doc.saveIncr()
    win.open_file(signed)
    QCoreApplication.processEvents()
    assert not win.session.has_digital_signatures  # (no signature widget on a page any more)
    statuses = win.document.signature_statuses
    assert statuses and [s.summary for s in statuses] == [s.summary for s in win.check_signatures()]
    assert any(s.signer == SIGNER_NAME for s in statuses)
    assert "no digital signatures" not in win.signatures_panel.summary.text()


def test_protection_changes_need_the_permissions_password(win, tmp_path, monkeypatch):
    win.open_file(_limits_only(tmp_path))
    assert win.permissions_password_needed(win.session)
    answers = iter([("wrong", True), ("permpw1", True)])
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: next(answers)))
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: warned.append(a[2])))
    assert win.may_change_protection("Protect Using Password")
    assert warned and not win.permissions_password_needed(win.session)  # (asked once per document)


def test_protect_isnt_offered_without_the_permissions_password(win, tmp_path, monkeypatch):
    win.open_file(_limits_only(tmp_path))
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("", False)))  # (Cancel)
    from planetpdf.ui.dialogs import document_tools

    monkeypatch.setattr(document_tools.ProtectDialog, "exec", lambda self: pytest.fail("not without the password"))
    win.protect_dialog()
    win.remove_protection()
    assert win.session.pending_protection is None and win.undo_stack.count() == 0


def test_a_plain_file_needs_no_permissions_password(win, tmp_path):
    win.open_file(make_text_pdf(tmp_path / "plain.pdf"))
    assert not win.permissions_password_needed(win.session)


def test_combining_a_permissions_only_pdf_asks_about_protection(win, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(win, "ask_three", lambda title, text: asked.append(text) or None)  # (Cancel)
    assert win.ask_combined_protection([_limits_only(tmp_path), make_text_pdf(tmp_path / "b.pdf")]) is False
    assert asked and "perm.pdf" in asked[0]


def test_the_comparison_report_of_a_protected_document_asks(win, tmp_path, monkeypatch):
    win.open_file(make_text_pdf(tmp_path / "mine.pdf"))
    dialog = win.compare_documents(_limits_only(tmp_path))
    try:
        monkeypatch.setattr(win, "ask_three", lambda title, text: None)  # (Cancel)
        assert dialog.save_report(tmp_path / "report.pdf", open_it=False) is None
        assert not (tmp_path / "report.pdf").exists()
        protection = Protection(open_password="reportpw")
        monkeypatch.setattr(dialog, "report_protection", lambda: protection)
        report = dialog.save_report(tmp_path / "report.pdf", open_it=False)
        with pymupdf.open(report) as doc:
            assert doc.needs_pass
    finally:
        dialog.close()


def test_a_temporary_printout_folder_is_warned_about(win, monkeypatch):
    import tempfile

    from planetpdf.ui.dialogs.preferences import PreferencesDialog

    dialog = PreferencesDialog(win)
    try:
        dialog.print_to_folder.setChecked(True)
        dialog.print_folder.setText(tempfile.gettempdir())
        assert dialog.temporary_print_folder() == "a temporary folder"
        monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.StandardButton.No))
        before = win.settings.print_folder
        dialog._save()
        assert win.settings.print_folder == before  # (not saved: No)
        dialog.print_folder.setText(str(win.profile.root))
        assert dialog.temporary_print_folder() is None
    finally:
        dialog.reject()


def test_a_program_attachment_is_never_saved(win, tmp_path, monkeypatch):
    """Executable attachments are always blocked, and the user is told that PlanetPDF does not
    allow saving or extracting them."""
    from PySide6.QtWidgets import QFileDialog

    told = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: told.append(box.text()) or QMessageBox.StandardButton.Ok)
    for name, data, chosen in (("run.cmd", b"echo hi", "run.cmd"),  # (by its name)
                               ("invoice.txt", b"MZ\x90\x00program", "invoice.txt"),  # (by its content)
                               ("notes.txt", b"plain words", "notes.cmd")):  # (renamed in the Save dialog)
        out = tmp_path / chosen
        monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(out), "")))
        assert win.save_attachment(name, data) is None and not out.exists(), name
    assert len(told) == 3 and all("does not allow saving or extracting executable files" in t for t in told)
    assert "different PDF editor" in told[0]
    out = tmp_path / "notes.txt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(out), "")))
    assert win.save_attachment("notes.txt", b"plain words") == out and len(told) == 3  # (a document: saved)
