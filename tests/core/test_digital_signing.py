from types import SimpleNamespace



# --- revocation and timestamps (security review 2026-11-21) -------------------------------------------


def _status(**kw):
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from pyhanko.sign.validation.status import SignatureCoverageLevel

    subject = SimpleNamespace(native={"common_name": "Pat Signer"}, human_friendly="Pat Signer")
    values = dict(signing_cert=SimpleNamespace(subject=subject), intact=True, valid=True, trusted=True,
                  coverage=SignatureCoverageLevel.ENTIRE_FILE, modification_level=None, docmdp_ok=True,
                  timestamp_validity=None, signer_reported_dt=datetime(2026, 1, 2, tzinfo=timezone.utc),
                  revoked=False, revocation_details=None)
    values.update(kw)
    return SimpleNamespace(**values)


def test_a_revoked_certificate_makes_the_signature_invalid():
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from planetpdf.core.signing.digital import Verdict, _summarize

    revoked = _status(revoked=True, revocation_details=SimpleNamespace(
        revocation_date=datetime(2026, 3, 4, tzinfo=timezone.utc)))
    s = _summarize("Sig1", revoked, revocation_checked=True)
    assert s.verdict is Verdict.INVALID and s.revoked and "revoked on March 04, 2026" in s.summary


def test_each_signature_says_whether_revocation_was_checked():
    from planetpdf.core.signing.digital import Verdict, _summarize

    offline = _summarize("Sig1", _status())
    assert offline.verdict is Verdict.VALID and "wasn't checked" in offline.summary
    online = _summarize("Sig1", _status(), revocation_checked=True)
    assert online.revocation_checked and "checked online" in online.summary


def test_a_timestamp_that_doesnt_check_out_proves_no_time():
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from planetpdf.core.signing.digital import _summarize

    bad = SimpleNamespace(intact=False, valid=False, trusted=False, timestamp=datetime(2020, 1, 1, tzinfo=timezone.utc))
    s = _summarize("Sig1", _status(timestamp_validity=bad))
    assert not s.timestamped and s.signing_time.year == 2026 and "timestamp doesn't check out" in s.summary
    untrusted = SimpleNamespace(intact=True, valid=True, trusted=False, timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc))
    s = _summarize("Sig1", _status(timestamp_validity=untrusted))
    # (an untrusted server proves no time: the time shown is the signer's own; security review 2026-11-25)
    assert not s.timestamped and s.signing_time.year == 2026 and "isn't proven" in s.summary
    trusted = SimpleNamespace(intact=True, valid=True, trusted=True, timestamp=datetime(2025, 1, 1, tzinfo=timezone.utc))
    s = _summarize("Sig1", _status(timestamp_validity=trusted))
    assert s.timestamped and s.signing_time.year == 2025


def test_revocation_is_checked_only_when_a_server_answered(pdf_copy, test_certs, tmp_path):
    """Security review 2026-11-27, finding 15: with nothing listening at the signer's revocation
    address, or no address at all, the signature said "Revocation was checked online"."""
    from planetpdf.core.signing.digital import SignOptions, sign_pdf, validate_signatures
    from planetpdf.core.signing.providers.pkcs12 import FileTrustStore, Pkcs12Provider
    from tests.fixtures.certs import PFX_PASSWORD

    target = tmp_path / "signed.pdf"
    sign_pdf(pdf_copy("text.pdf"), target, Pkcs12Provider(test_certs.pfx, PFX_PASSWORD), 0, (72, 600, 300, 680),
             SignOptions())
    [status] = validate_signatures(target, FileTrustStore(tmp_path / "t"), check_revocation=True)
    assert not status.revocation_checked
    assert "checked online" not in status.summary and "couldn't be checked" in status.summary
    # (strict when the check is on: no answer = unknown, never valid)
    assert status.verdict.name == "UNKNOWN" and status.summary.startswith("UNKNOWN")


def test_strict_revocation_no_answer_is_unknown_not_valid():
    from planetpdf.core.signing.digital import Verdict, _summarize

    for trusted in (True, False):
        s = _summarize("Sig1", _status(trusted=trusted), revocation_checked=False, asked=True)
        assert s.verdict is Verdict.UNKNOWN and "no revocation server answered" in s.summary
        assert ("isn't in your trusted certificates" in s.summary) is (not trusted)
    assert _summarize("Sig1", _status(), revocation_checked=True, asked=True).verdict is Verdict.VALID
    assert _summarize("Sig1", _status(), asked=False).verdict is Verdict.VALID  # (not asked: valid, and says so)
    altered = _summarize("Sig1", _status(intact=False), asked=True)
    assert altered.verdict is Verdict.INVALID  # (worse verdicts stay what they are)


def _pki():
    """A CA, a signer it issued, and an impostor CA with the same name and another key."""
    import datetime

    from asn1crypto import x509 as ax509
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    now = datetime.datetime.now(datetime.timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Issuing CA")])

    def cert(subject, issuer, key, signer_key, serial):
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(key.public_key())
                .serial_number(serial).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=30))
                .sign(signer_key, hashes.SHA256()))

    ca_key, fake_key, signer_key = (ec.generate_private_key(ec.SECP256R1()) for _ in range(3))
    ca = cert(name, name, ca_key, ca_key, 1)
    fake = cert(name, name, fake_key, fake_key, 2)
    signer = cert(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Signer")]), name, signer_key, ca_key, 7)

    def load(c):
        return ax509.Certificate.load(c.public_bytes(serialization.Encoding.DER))

    return SimpleNamespace(ca=ca, fake=fake, signer=signer, ca_key=ca_key, fake_key=fake_key, now=now,
                           a_ca=load(ca), a_fake=load(fake), a_signer=load(signer))


def _crl(pki, key):
    import datetime

    from asn1crypto import crl as acrl
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization

    built = (x509.CertificateRevocationListBuilder().issuer_name(pki.ca.subject).last_update(pki.now)
             .next_update(pki.now + datetime.timedelta(days=1)).sign(key, hashes.SHA256()))
    return acrl.CertificateList.load(built.public_bytes(serialization.Encoding.DER))


def _ocsp(pki, issuer, key):
    import datetime

    from asn1crypto import ocsp as aocsp
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.x509 import ocsp

    built = (ocsp.OCSPResponseBuilder()
             .add_response(cert=pki.signer, issuer=issuer, algorithm=hashes.SHA1(), cert_status=ocsp.OCSPCertStatus.GOOD,
                           this_update=pki.now, next_update=pki.now + datetime.timedelta(days=1), revocation_time=None,
                           revocation_reason=None)
             .responder_id(ocsp.OCSPResponderEncoding.HASH, issuer).sign(key, hashes.SHA256()))
    return aocsp.OCSPResponse.load(built.public_bytes(serialization.Encoding.DER))


def _context(pki, ocsps=(), crls=(), known=True):
    registry = SimpleNamespace(retrieve_by_name=lambda name: [pki.a_ca] if known and name == pki.a_ca.subject else [])
    return SimpleNamespace(ocsps=list(ocsps), crls=list(crls), certificate_registry=registry)


def test_an_answer_counts_only_from_the_signers_own_issuer():
    """Security review 2026-12-07, finding 6, and review 2026-12-11, finding 13: an answer counted by
    the serial number alone, and a revocation list by its issuer's name alone."""
    from planetpdf.core.signing.digital import _revocation_answered

    pki = _pki()
    assert _revocation_answered(_context(pki, crls=[_crl(pki, pki.ca_key)]), pki.a_signer)
    assert not _revocation_answered(_context(pki, crls=[_crl(pki, pki.fake_key)]), pki.a_signer)  # (same name)
    assert _revocation_answered(_context(pki, ocsps=[_ocsp(pki, pki.ca, pki.ca_key)]), pki.a_signer)
    assert not _revocation_answered(_context(pki, ocsps=[_ocsp(pki, pki.fake, pki.fake_key)]), pki.a_signer)
    assert not _revocation_answered(_context(pki, crls=[_crl(pki, pki.ca_key)], known=False), pki.a_signer)
    assert not _revocation_answered(_context(pki), pki.a_signer)


def test_the_command_line_fails_the_check_for_a_signature_that_isnt_valid(pdf_copy, test_certs, tmp_path, capsys):
    """A revoked (invalid) signature ended with exit code 0."""
    from planetpdf import cli
    from planetpdf.core.signing.digital import SignOptions, sign_pdf
    from planetpdf.core.signing.providers.pkcs12 import Pkcs12Provider
    from tests.fixtures.certs import PFX_PASSWORD

    target = tmp_path / "signed.pdf"
    sign_pdf(pdf_copy("text.pdf"), target, Pkcs12Provider(test_certs.pfx, PFX_PASSWORD), 0, (72, 600, 300, 680),
             SignOptions())
    assert cli.main(["planetpdf", "signatures", str(target), "--quiet"]) == cli.OK
    data = bytearray(target.read_bytes())
    at = data.find(b"stream") + 20
    data[at] ^= 0x01
    target.write_bytes(bytes(data))
    assert cli.main(["planetpdf", "signatures", str(target), "--quiet"]) == cli.CHECK_FAILED
    assert "Traceback" not in capsys.readouterr().err
