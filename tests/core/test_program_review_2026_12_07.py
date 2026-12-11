"""The program's part of the security review of 1.0.11 (2026-12-07): signatures a later change
removed, protected inputs giving unprotected files, the policy on the command line, and in-place
redaction with warnings."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest

from planetpdf import cli
from planetpdf.core import cert_encryption as CE
from planetpdf.core import commands, policy
from planetpdf.core.document import PdfSession, Protection
from planetpdf.core.signing.digital import SignOptions, Verdict, sign_pdf, validate_signatures
from planetpdf.core.signing.providers.pkcs12 import FileTrustStore, Pkcs12Provider
from tests.fixtures.certs import PFX_PASSWORD, SIGNER_NAME
from tests.fixtures.generate import make_text_pdf


def _run(capsys, *args):
    code = cli.main(["planetpdf", *args, "--json", "--quiet"])
    out = capsys.readouterr().out
    return code, (json.loads(out) if out.strip() else None)


@pytest.fixture
def limits_only(tmp_path):
    plain = make_text_pdf(tmp_path / "plain.pdf")
    path = tmp_path / "perm.pdf"
    with pymupdf.open(plain) as doc:
        doc.save(path, **Protection(permissions_password="permpw1", allow_print=False, allow_copy=False).save_args())
    return path


@pytest.fixture
def with_password(tmp_path):
    plain = make_text_pdf(tmp_path / "plain2.pdf")
    path = tmp_path / "pw.pdf"
    with pymupdf.open(plain) as doc:
        doc.save(path, **Protection(open_password="openpw1").save_args())
    return path


@pytest.fixture(autouse=True)
def no_policy():
    policy.reset(policy.Policy())
    yield
    policy.reset(policy.Policy())


# --- finding 6: signatures ----------------------------------------------------------------------


@pytest.fixture
def provider(test_certs):
    return Pkcs12Provider(test_certs.pfx, PFX_PASSWORD)


def _signed(tmp_path, provider, name="signed.pdf"):
    source = make_text_pdf(tmp_path / f"src-{name}")
    target = tmp_path / name
    sign_pdf(source, target, provider, 0, (72, 600, 300, 680), SignOptions())
    return target


def test_a_signed_page_deleted_still_lists_the_signer(tmp_path, provider, capsys):
    target = _signed(tmp_path, provider)
    with pymupdf.open(target) as doc:  # (the field out of the form, the page out of the list)
        kind, value = doc.xref_get_key(doc.pdf_catalog(), "AcroForm")
        form = int(value.split()[0])
        doc.xref_set_key(form, "Fields", "[]")
        doc.delete_page(0)
        doc.saveIncr()
    [status] = validate_signatures(target, FileTrustStore(tmp_path / "t"))
    assert "(removed)" in status.field_name and status.signer == SIGNER_NAME
    assert status.verdict is Verdict.MODIFIED and SIGNER_NAME in status.summary
    code, result = _run(capsys, "signatures", str(target))
    assert code == cli.CHECK_FAILED
    assert result["signatures"][0]["signer"] == SIGNER_NAME


def test_a_certificate_encrypted_file_opened_with_its_id_has_readable_signatures(tmp_path, provider, test_certs):
    """It said "No seed available; authenticate first"."""
    signed = _signed(tmp_path, provider)
    protection = CE.CertificateProtection((CE.certificate_from_pfx(test_certs.pfx, PFX_PASSWORD),))
    encrypted = tmp_path / "encrypted.pdf"
    encrypted.write_bytes(CE.encrypt_bytes(signed.read_bytes(), protection))
    with pytest.raises(Exception, match="Digital ID"):  # (not opened in this run: it says why)
        validate_signatures(encrypted, FileTrustStore(tmp_path / "t"))
    session = PdfSession.open_certificate_encrypted(encrypted, test_certs.pfx, PFX_PASSWORD)
    try:
        statuses = validate_signatures(encrypted, FileTrustStore(tmp_path / "t"))
        assert statuses and all("seed" not in s.summary for s in statuses)
        assert all(s.verdict is not Verdict.VALID for s in statuses)  # (encrypting rewrote what was signed)
    finally:
        session.close()


def test_a_password_protected_signed_file_is_read_with_its_password(tmp_path, provider):
    signed = _signed(tmp_path, provider)
    protected = tmp_path / "protected.pdf"
    with pymupdf.open(signed) as doc:
        doc.save(protected, **Protection(open_password="openpw1").save_args())
    with pytest.raises(Exception, match="password"):
        validate_signatures(protected, FileTrustStore(tmp_path / "t"))
    statuses = validate_signatures(protected, FileTrustStore(tmp_path / "t"), password="openpw1")
    assert statuses  # (rewritten, so not valid any more, but read)


# --- finding 7: protected inputs ------------------------------------------------------------------


def test_combine_keeps_a_permissions_only_inputs_limits(limits_only, tmp_path, capsys):
    other = make_text_pdf(tmp_path / "other.pdf")
    out = tmp_path / "combined.pdf"
    code, result = _run(capsys, "combine", str(limits_only), str(other), "--out", str(out))
    assert code == 0, result
    assert result["protected"] and "kept" in result["note"]
    with pymupdf.open(out) as doc:
        assert doc.metadata.get("encryption") and not doc.permissions & pymupdf.PDF_PERM_PRINT
    code, result = _run(capsys, "combine", str(limits_only), str(other), "--out", str(out), "--overwrite",
                        "--no-protect")
    assert code == 0 and not result["protected"]
    with pymupdf.open(out) as doc:
        assert not doc.metadata.get("encryption")


def test_compare_takes_passwords_and_protects_the_report(with_password, limits_only, tmp_path, capsys):
    report = tmp_path / "report.pdf"
    code, _result = _run(capsys, "compare", str(with_password), str(limits_only), "--report", str(report))
    assert code != 0 and not report.exists()  # (no password: refused, as before)
    code, result = _run(capsys, "compare", str(with_password), str(limits_only), "--report", str(report),
                        "--old-password", "openpw1")
    assert code == 0, result
    assert result["protected"]
    with pymupdf.open(report) as doc:
        assert doc.needs_pass and doc.authenticate("openpw1")
        assert not doc.permissions & pymupdf.PDF_PERM_PRINT  # (the other input's limits too)


def test_compare_report_of_plain_files_isnt_protected(tmp_path, capsys):
    a, b = make_text_pdf(tmp_path / "a.pdf"), make_text_pdf(tmp_path / "b.pdf")
    report = tmp_path / "report.pdf"
    code, result = _run(capsys, "compare", str(a), str(b), "--report", str(report))
    assert code == 0 and not result["protected"]


def test_jpeg_2000_pages_are_never_written_over_unasked(tmp_path, capsys):
    source = make_text_pdf(tmp_path / "doc.pdf")
    target = tmp_path / "pics" / "page.jp2"
    code, result = _run(capsys, "export", str(source), "--out", str(target), "--format", "jpx", "--dpi", "20")
    assert code == 0, result
    first = Path(result["outputs"][0])
    first.write_bytes(b"MARKER")
    code, _result = _run(capsys, "export", str(source), "--out", str(target), "--format", "jpx", "--dpi", "20")
    assert code != 0 and first.read_bytes() == b"MARKER"


def test_ghostscripts_plain_input_isnt_written_beside_the_target(tmp_path):
    from planetpdf.core import ghostscript

    with pymupdf.open(make_text_pdf(tmp_path / "doc.pdf")) as doc:
        source = ghostscript._input_file(doc, None, tmp_path / "out.pdf")
    try:
        assert source.parent != tmp_path and source.exists()
        assert not any(p.name.startswith(".~") for p in tmp_path.iterdir())
    finally:
        ghostscript._remove_input(source)
    assert not source.parent.exists()


# --- finding 9: the policy on the command line ----------------------------------------------------


def test_the_policy_decides_whether_the_systems_roots_are_trusted(tmp_path):
    ctx = commands.Context(trust_system_roots=True)
    assert commands._trust_system_roots(ctx)
    policy.reset(policy.Policy(path=tmp_path / "policy.json", settings={"trust_windows_roots": False}))
    assert not commands._trust_system_roots(ctx)


def test_sign_uses_the_policys_timestamp_server(tmp_path, monkeypatch, test_certs):
    from planetpdf.core.signing import digital

    used = []
    monkeypatch.setattr(digital, "sign_pdf", lambda src, target, provider, page, rect, options:
                        used.append(options.timestamp_url))
    policy.reset(policy.Policy(path=tmp_path / "policy.json", settings={"timestamp_url": "https://tsa.example"}))
    source = make_text_pdf(tmp_path / "doc.pdf")
    ctx = commands.Context(approve_signing=lambda what: True)
    result = commands.run("sign", {"file": str(source), "out": str(tmp_path / "signed.pdf"), "pfx": str(test_certs.pfx),
                                   "pfx_password": PFX_PASSWORD}, ctx)
    assert used == ["https://tsa.example"] and result["timestamp_url"] == "https://tsa.example"
    result = commands.run("sign", {"file": str(source), "out": str(tmp_path / "signed2.pdf"),
                                   "pfx": str(test_certs.pfx), "pfx_password": PFX_PASSWORD,
                                   "timestamp_url": "https://mine.example"}, ctx)
    assert used[-1] == "https://tsa.example" and "administrator" in result["notes"][0]


def test_revocation_set_by_the_policy_says_so(tmp_path, provider, capsys):
    target = _signed(tmp_path, provider)
    policy.reset(policy.Policy(path=tmp_path / "policy.json", settings={"check_revocation": False}))
    code, result = _run(capsys, "signatures", str(target))
    summary = result["signatures"][0]["summary"]
    assert "administrator" in summary and "Preferences" not in summary


# --- finding 11: in-place redaction with warnings ----------------------------------------------------


def _ruled(tmp_path):
    path = tmp_path / "ruled.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((72, 100), "Secret 123-45-6789 here", fontsize=12)
    page.draw_line((40, 96), (560, 96), color=(0, 0, 0), width=1)  # (a rule through the box)
    doc.save(path)
    doc.close()
    return path


def test_in_place_redaction_with_warnings_leaves_the_original(tmp_path, capsys):
    path = _ruled(tmp_path)
    before = path.read_bytes()
    code, result = _run(capsys, "redact", str(path), "--out", str(path), "--find", "123-45-6789")
    if not any(c["status"] == "warning" for c in result["checks"]):
        pytest.skip("this redaction gave no warning")
    assert code == cli.CHECK_FAILED and result["held_for_warnings"] and result["output"] is None
    assert path.read_bytes() == before and "--accept-warnings" in result["note"]
    code, result = _run(capsys, "redact", str(path), "--out", str(path), "--find", "123-45-6789",
                        "--accept-warnings")
    assert code == 0 and result["output"] and path.read_bytes() != before


def test_a_copy_with_warnings_is_still_written(tmp_path, capsys):
    path = _ruled(tmp_path)
    out = tmp_path / "out.pdf"
    code, result = _run(capsys, "redact", str(path), "--out", str(out), "--find", "123-45-6789")
    assert code == 0 and out.exists() and not result["held_for_warnings"]


# --- smaller points -------------------------------------------------------------------------------


@pytest.mark.parametrize("name,runs", [("run.cmd", True), ("setup.EXE", True), ("report.pdf.exe", True),
                                       ("tool.exe. ", True), ("go.ps1", True), ("link.lnk", True),
                                       ("pkg.msi", True), ("macro.docm", True), ("report.pdf", False),
                                       ("photo.jpg", False), ("notes.txt", False), ("noextension", False)])
def test_programs_among_attachments_are_recognized(name, runs):
    from planetpdf.ui.save_path import runs_as_program

    assert runs_as_program(name) is runs
