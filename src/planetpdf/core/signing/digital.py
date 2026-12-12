"""Digital (cryptographic) signatures with pyHanko: sign (PAdES) and validate.

Signing always appends an incremental update to the *saved* file, so it's the last
write (CLAUDE.md): callers save pending edits first. Any later change shows up as a
modification after signing (and full rewrites invalidate the signature entirely).
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path

import pymupdf

from planetpdf.core import checked_open
from planetpdf.core.document import PdfError
from planetpdf.core.signing.providers.base import SigningProvider, TrustStore
from planetpdf.core.storage.files import remove_quietly, replace_with_retry, temp_path_beside


@dataclass
class SignOptions:
    field_name: str = ""  # empty: a new unique name
    reason: str = ""
    location: str = ""
    contact: str = ""
    timestamp_url: str = ""  # RFC 3161 server; empty = no timestamp (PAdES B-B)
    signature_image: bytes | None = None  # optional visual signature shown in the box
    timestamper: object | None = None  # tests: a pyHanko TimeStamper to use instead of the URL
    # Save as Other ▸ Certified PDF (Acrobat; 2026-10-02): the author's certification
    # signature, the first in the file, saying which later changes are allowed:
    # "none", "forms" (fill in forms and sign) or "comments" (that, plus comments)
    certify: str = ""


CERTIFY_LEVELS = {
    "none": "No changes allowed",
    "forms": "Filling in forms and signing",
    "comments": "Filling in forms, signing, and commenting",
}


def _pdf_box(doc: pymupdf.Document, page_index: int, rect) -> tuple[float, float, float, float]:
    """PyMuPDF unrotated top-left rect -> PDF user-space box (x1, y1, x2, y2) for pyHanko."""
    page = doc[page_index]
    # page.transformation_matrix maps PDF space -> PyMuPDF (unrotated) space.
    r = pymupdf.Rect(rect) * ~page.transformation_matrix
    r.normalize()
    return (r.x0, r.y0, r.x1, r.y1)


def _has_signature(path: Path) -> bool:
    with checked_open.open_path(path) as doc:
        for page in doc:
            for widget in page.widgets():
                if widget.field_type == pymupdf.PDF_WIDGET_TYPE_SIGNATURE and widget.field_value:
                    return True
    return False


def _unique_field_name(path: Path) -> str:
    with checked_open.open_path(path) as doc:
        existing = {w.field_name for page in doc for w in page.widgets()}
    n = 1
    while f"Signature{n}" in existing:
        n += 1
    return f"Signature{n}"


def sign_pdf(
    source: Path,
    target: Path,
    provider: SigningProvider,
    page_index: int,
    rect,
    options: SignOptions,
) -> Path:
    """Sign ``source`` into ``target`` (may be the same file) with a visible box at
    ``rect`` (unrotated page coordinates) on ``page_index``; ``rect`` None = an invisible
    signature (e.g. a certification without a box)."""
    from pyhanko import stamp
    from pyhanko.pdf_utils import images
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.pdf_utils.layout import SimpleBoxLayoutRule, AxisAlignment, Margins
    from pyhanko.sign import fields, signers, timestamps

    source, target = Path(source), Path(target)
    with checked_open.open_path(source) as doc:
        if doc.needs_pass or doc.is_encrypted:
            raise PdfError("Password-protected PDFs can't be signed yet. Save an unprotected copy first.")
        if not 0 <= page_index < doc.page_count:
            raise PdfError("Page out of range.")
        box = _pdf_box(doc, page_index, rect) if rect is not None else None
    name = options.field_name or _unique_field_name(source)
    if options.certify and options.certify not in CERTIFY_LEVELS:
        raise PdfError(f"Unknown certification level {options.certify!r}.")
    if options.certify and _has_signature(source):
        raise PdfError("This document is already signed. A certification must be the first signature.")

    timestamper = options.timestamper
    if timestamper is None and options.timestamp_url:
        timestamper = timestamps.HTTPTimeStamper(options.timestamp_url)

    lines = ["Certified by %(signer)s" if options.certify else "Digitally signed by %(signer)s", "Date: %(ts)s"]
    if options.reason:
        lines.append(f"Reason: {options.reason}")
    if options.location:
        lines.append(f"Location: {options.location}")
    background = None
    if options.signature_image:
        from PIL import Image

        background = images.PdfImage(Image.open(io.BytesIO(options.signature_image)))
    style = stamp.TextStampStyle(
        stamp_text="\n".join(lines),
        background=background,
        background_opacity=1.0,
        background_layout=SimpleBoxLayoutRule(
            x_align=AxisAlignment.ALIGN_MIN, y_align=AxisAlignment.ALIGN_MID, margins=Margins.uniform(2)
        ),
        border_width=1,
        timestamp_format="%Y-%m-%d %H:%M %Z",
    )
    certify = {}
    if options.certify:
        mdp = {"none": fields.MDPPerm.NO_CHANGES, "forms": fields.MDPPerm.FILL_FORMS,
               "comments": fields.MDPPerm.ANNOTATE}[options.certify]
        certify = {"certify": True, "docmdp_permissions": mdp}
    meta =signers.PdfSignatureMetadata(
        field_name=name,
        md_algorithm="sha256",
        subfilter=fields.SigSeedSubFilter.PADES,
        reason=options.reason or None,
        location=options.location or None,
        contact_info=options.contact or None,
        **certify,
    )
    pdf_signer = signers.PdfSigner(meta, signer=provider.signer(), stamp_style=style, timestamper=timestamper)

    tmp = temp_path_beside(target)
    try:
        with io.BytesIO(checked_open.read_path(source)) as inf:  # (the bytes checked, never the file again)
            writer = IncrementalPdfFileWriter(inf, strict=False)
            # (box None: an invisible signature field)
            fields.append_signature_field(writer, sig_field_spec=fields.SigFieldSpec(name, box=box, on_page=page_index))
            with open(tmp, "wb") as out:
                pdf_signer.sign_pdf(writer, output=out)
        replace_with_retry(tmp, target)
    except PdfError:
        raise
    except Exception as exc:
        raise PdfError(f"Signing failed: {exc}") from exc
    finally:
        remove_quietly(tmp)
    return target


# --- validation --------------------------------------------------------------------------------


class Verdict(Enum):
    VALID = "valid"  # intact, trusted signer, no disallowed changes
    VALID_UNTRUSTED = "valid_untrusted"  # intact, but the signer isn't in the trusted roots
    # intact, but revocation was to be checked and no server answered for the signer's certificate
    # (the check is strict when it's on)
    UNKNOWN = "unknown"
    MODIFIED = "modified"  # intact, but the document was changed afterwards
    INVALID = "invalid"  # the signed content was altered / the signature doesn't verify


@dataclass
class SignatureStatus:
    field_name: str
    signer: str
    signing_time: datetime | None
    timestamped: bool
    intact: bool
    trusted: bool
    covers_whole_file: bool
    changes_after: str  # "", "form filling", "annotations", "other changes"
    verdict: Verdict
    summary: str
    certified: str = ""  # a certification signature: its CERTIFY_LEVELS key ("" = an ordinary signature)
    revocation_checked: bool = False  # asked online whether the signer's certificate was revoked
    revoked: bool = False


def validate_signatures(path: Path, trust: TrustStore | None = None, *,
                        check_revocation: bool = False, password: str | None = None,
                        revocation_locked: bool = False) -> list[SignatureStatus]:
    """Check every signature in the file. Offline unless ``check_revocation`` (Preferences ▸
    Signatures, security review 2026-11-21): then the certificate authorities' revocation lists /
    OCSP servers named in the certificates are asked whether the signer's certificate was revoked
    (where they can't be reached, that is said, not counted as revoked). ``password``: a
    password-protected file's; a certificate-encrypted file is read with the Digital ID it was
    opened with in this run (``cert_encryption.unlock_for_reading``). ``revocation_locked``: an
    administrator's policy decides whether revocation is checked (the summary says so).

    Signatures a later change removed (their field no longer in the form, as after the signed
    page was deleted) are listed too, as "(removed)" rows naming the signer where the file says
    (security review 2026-12-07, finding 6)."""
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.validation import validate_pdf_signature
    from pyhanko_certvalidator import ValidationContext

    roots = trust.roots() if trust is not None else []
    intermediates = trust.intermediates() if trust is not None else []
    results = []
    try:
        data = checked_open.read_path(path)
    except OSError as exc:
        raise PdfError(f"The signatures couldn't be read: {exc}") from exc
    try:
        reader = PdfFileReader(io.BytesIO(data), strict=False)
        _unlock(reader, data, password)
    except PdfError:
        raise
    except Exception as exc:
        raise PdfError(f"The signatures couldn't be read: {exc}") from exc
    try:
        signatures = list(reader.embedded_signatures)
    except Exception as exc:
        if not reader.encrypted:
            raise PdfError(f"The signatures couldn't be read: {exc}") from exc
        # (a signed file encrypted afterwards as a whole new file: its signatures' data was encrypted
        # with the rest, so what was signed is gone; said, not "couldn't be read")
        return [SignatureStatus("(unreadable)", "Unknown", None, False, False, False, False, "other changes",
                                Verdict.INVALID, ENCRYPTED_AFTER_SIGNING)]
    for sig in signatures:
        context = ValidationContext(trust_roots=roots, other_certs=intermediates,
                                    allow_fetching=check_revocation, revocation_mode="soft-fail")
        try:
            with _quiet_validation():  # (its stack traces went to the command line's stderr)
                status = validate_pdf_signature(sig, context)
        except Exception as exc:
            results.append(
                SignatureStatus(sig.field_name, "Unknown", None, False, False, False, False, "", Verdict.INVALID,
                                f"The signature couldn't be checked: {exc}")
            )
            continue
        # "Checked" only when a revocation server answered (security review 2026-11-27, finding
        # 15: an OCSP address with nothing listening, or none at all, said "checked online")
        answered = check_revocation and _revocation_answered(context, getattr(status, "signing_cert", None),
                                                             getattr(status, "validation_path", None))
        results.append(_summarize(sig.field_name, status, getattr(sig, "docmdp_level", None), answered,
                                  asked=check_revocation, locked=revocation_locked))
    try:
        removed = _removed_signatures(reader, signatures)
    except Exception:  # noqa: BLE001 (an earlier revision that can't be read: the plain check below)
        removed = []
    if not removed and not signatures:
        fallback = _removed_signature(data)
        if fallback is not None:
            removed = [fallback]
    results.extend(removed)
    return results


ENCRYPTED_AFTER_SIGNING = ("This file was signed and then encrypted as a whole new file, which changed what was "
                           "signed: its signatures can't be checked, and the document as it is now isn't signed.")


def might_be_signed(path: Path) -> bool:
    """A quick look, for opening a file: does it hold a signature anywhere, even in an earlier
    revision (a signed page deleted later)? Then the full check runs, as Check Again does."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return False
    return b"/ByteRange" in data


def _unlock(reader, data: bytes, password: str | None) -> None:
    """An encrypted file's reader unlocked, or a PdfError saying why its signatures can't be read."""
    if not reader.encrypted:
        return
    from pyhanko.pdf_utils.crypt import PubKeySecurityHandler, StandardSecurityHandler
    from pyhanko.pdf_utils.crypt.api import AuthStatus

    handler = reader.security_handler
    if isinstance(handler, PubKeySecurityHandler):
        from planetpdf.core.cert_encryption import unlock_for_reading

        if not unlock_for_reading(reader, data):
            raise PdfError("The signatures couldn't be read: this file is encrypted for certificates, and it "
                           "wasn't opened with a Digital ID in PlanetPDF.")
        return
    if isinstance(handler, StandardSecurityHandler):
        for attempt in ([password] if password else []) + [""]:
            try:
                if reader.decrypt(attempt).status != AuthStatus.FAILED:
                    return
            except Exception:  # noqa: BLE001 (the next one, then the message)
                continue
        raise PdfError("The signatures couldn't be read: the file's password is needed.")


def _removed_signatures(reader, current) -> list[SignatureStatus]:
    """Signatures in an earlier revision of the file whose field the current version no longer
    has, each as a "(removed)" row naming its signer where the signature says."""
    kept = set()
    for sig in current:
        try:
            kept.add(tuple(int(v) for v in sig.sig_object["/ByteRange"]))
        except Exception:  # noqa: BLE001
            continue
    seen: dict[tuple, SignatureStatus] = {}
    for revision in range(reader.xrefs.total_revisions):
        try:
            root = reader.get_historical_root(revision)
            form = root.get("/AcroForm")
            form = form.get_object() if form is not None else None
            fields = form.get("/Fields") if form is not None else None
        except Exception:  # noqa: BLE001 (that revision has no readable form)
            continue
        for name, value in _signed_fields(fields):
            try:
                key = tuple(int(v) for v in value["/ByteRange"])
            except Exception:  # noqa: BLE001
                continue
            if key in kept or key in seen:
                continue
            seen[key] = _removed_status(name, value)
    return list(seen.values())


def _signed_fields(fields, prefix: str = "", depth: int = 0):
    """(name, signature dictionary) for every signed signature field in a form's field tree."""
    if fields is None or depth > 32:
        return
    try:
        items = list(fields.get_object())
    except Exception:  # noqa: BLE001
        return
    for item in items:
        try:
            field = item.get_object()
            part = str(field.get("/T", "") or "")
            name = f"{prefix}.{part}" if prefix and part else (part or prefix)
            kids = field.get("/Kids")
            value = field.get("/V")
            value = value.get_object() if value is not None else None
        except Exception:  # noqa: BLE001
            continue
        if value is not None and hasattr(value, "get") and value.get("/ByteRange") is not None:
            yield name or "(unnamed)", value
        if kids is not None:
            yield from _signed_fields(kids, name, depth + 1)


def _removed_status(name: str, value) -> SignatureStatus:
    signer = "Unknown"
    try:
        signer = _cms_signer(bytes(value["/Contents"])) or str(value.get("/Name", "") or "") or "Unknown"
    except Exception:  # noqa: BLE001 (unreadable: "Unknown")
        pass
    when = None
    try:
        from pyhanko.pdf_utils.misc import parse_pdf_date

        when = parse_pdf_date(str(value["/M"]))
    except Exception:  # noqa: BLE001
        pass
    who = f" by {signer}" if signer != "Unknown" else ""
    summary = (f"A signature{who} (field {name}) was removed by a later change (for example, the page it was on "
               "was deleted, or its field was taken out of the form). The signed version is still inside the "
               "file; the document as it is now isn't signed by it.")
    return SignatureStatus(f"{name} (removed)", signer, when, False, False, False, False, "other changes",
                           Verdict.MODIFIED, summary)


def _cms_signer(contents: bytes) -> str:
    """The signer's common name from a signature's CMS data (not checked: only for naming)."""
    from asn1crypto import cms

    signed = cms.ContentInfo.load(contents)["content"]
    info = signed["signer_infos"][0]
    sid = info["sid"]
    certs = [c.chosen for c in signed["certificates"] if c.name == "certificate"]
    chosen = None
    for cert in certs:
        if sid.name == "issuer_and_serial_number":
            if cert.issuer == sid.chosen["issuer"] and cert.serial_number == sid.chosen["serial_number"].native:
                chosen = cert
                break
        elif cert.key_identifier == sid.chosen.native:
            chosen = cert
            break
    if chosen is None:
        return ""
    return chosen.subject.native.get("common_name") or chosen.subject.human_friendly


def _revocation_answered(context, cert=None, path=None) -> bool:
    """Whether a revocation server answered *for the signer's certificate*: an OCSP response naming
    its serial number, or a revocation list from its issuer (security review 2026-12-07, finding 6: a
    list fetched only for an intermediate said "checked online")."""
    try:
        ocsps, crls = list(context.ocsps), list(context.crls)
    except Exception:  # noqa: BLE001 (not known: not claimed)
        return False
    if cert is None:
        return bool(ocsps or crls)
    # Matched strictly (review 2026-12-11, finding 13): an OCSP answer must name the signer's serial
    # number *and* its issuer, by the hashes of the issuer's name and key; a revocation list must be
    # signed by the issuer's key, not only carry its name. Without the issuer's certificate nothing
    # counts: "unknown", never "checked".
    try:
        issuers = [c for c in context.certificate_registry.retrieve_by_name(cert.issuer)]
    except Exception:  # noqa: BLE001
        issuers = []
    try:  # (and the chain the signature was validated through: ``path``)
        issuers += [c for c in path.iter_certs(include_root=True)
                    if getattr(c, "subject", None) == cert.issuer and c not in issuers]
    except Exception:  # noqa: BLE001 (no path, or one that can't be walked)
        pass
    if not issuers:
        return False
    for response in ocsps:
        try:
            data = response["response_bytes"]["response"].parsed["tbs_response_data"]
            for single in data["responses"]:
                cert_id = single["cert_id"]
                if cert_id["serial_number"].native == cert.serial_number and _names_issuer(cert_id, cert, issuers):
                    return True
        except Exception:  # noqa: BLE001 (an answer that can't be read doesn't count)
            continue
    for crl in crls:
        try:
            if crl["tbs_cert_list"]["issuer"] == cert.issuer and _signed_by_one_of(crl, issuers):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _names_issuer(cert_id, cert, issuers) -> bool:
    """An OCSP CertID's issuer name and key hashes are those of ``cert``'s issuer (one of ``issuers``)."""
    import hashlib

    algorithm = cert_id["hash_algorithm"]["algorithm"].native
    try:
        name_hash = hashlib.new(algorithm, cert.issuer.dump()).digest()
    except (ValueError, TypeError):
        return False
    if cert_id["issuer_name_hash"].native != name_hash:
        return False
    key_hash = cert_id["issuer_key_hash"].native
    for issuer in issuers:
        bits = issuer.public_key["public_key"].contents[1:]  # (the key's bits, without the unused-bits byte)
        if hashlib.new(algorithm, bits).digest() == key_hash:
            return True
    return False


def _signed_by_one_of(crl, issuers) -> bool:
    """The revocation list's signature checks out with one of ``issuers``' keys."""
    from cryptography import x509

    try:
        loaded = x509.load_der_x509_crl(crl.dump())
    except ValueError:
        return False
    for issuer in issuers:
        try:
            if loaded.is_signature_valid(x509.load_der_x509_certificate(issuer.dump()).public_key()):
                return True
        except (ValueError, TypeError):
            continue
    return False


class _quiet_validation:
    """pyHanko's validation logs each failed path with its stack trace; PlanetPDF says what it means."""

    NAMES = ("pyhanko", "pyhanko_certvalidator")

    def __enter__(self):
        import logging

        self._levels = {n: logging.getLogger(n).level for n in self.NAMES}
        for name in self.NAMES:
            logging.getLogger(name).setLevel(logging.CRITICAL)

    def __exit__(self, *exc):
        import logging

        for name, level in self._levels.items():
            logging.getLogger(name).setLevel(level)
        return False


REMOVED_SUMMARY = ("This file was signed, but a later change removed the signature (for example, the page it was "
                   "on was deleted). The signed version is still inside the file; the document as it is now isn't "
                   "signed.")


def _removed_signature(data: bytes) -> SignatureStatus | None:
    """A file whose current version shows no signature but which holds a signed earlier version
    (security review 2026-11-27: after the signed page was deleted and saved, ``signatures`` listed
    none at all, as if the file had never been signed). The plain check, when the earlier
    revisions' forms can't be read (``_removed_signatures``)."""
    if b"/ByteRange" not in data or b"/Contents" not in data or data.count(b"%%EOF") < 2:
        return None
    return SignatureStatus("(removed)", "Unknown", None, False, False, False, False, "other changes", Verdict.MODIFIED,
                           REMOVED_SUMMARY)


def _summarize(field_name: str, status, mdp=None, revocation_checked: bool = False, *,
               asked: bool = False, locked: bool = False) -> SignatureStatus:
    from pyhanko.sign.diff_analysis import ModificationLevel
    from pyhanko.sign.validation.status import SignatureCoverageLevel

    cert = status.signing_cert
    try:
        signer = cert.subject.native.get("common_name") or cert.subject.human_friendly
    except Exception:
        signer = "Unknown signer"
    intact = bool(status.intact and status.valid)
    trusted = bool(getattr(status, "trusted", False))
    coverage = getattr(status, "coverage", None)
    whole = coverage == SignatureCoverageLevel.ENTIRE_FILE
    level = getattr(status, "modification_level", None)
    changes = ""
    if not whole and level is not None:
        changes = {
            ModificationLevel.NONE: "",
            ModificationLevel.LTA_UPDATES: "",
            ModificationLevel.FORM_FILLING: "form filling",
            ModificationLevel.ANNOTATIONS: "annotations",
            ModificationLevel.OTHER: "other changes",
        }.get(level, "other changes")
    docmdp_ok = getattr(status, "docmdp_ok", True)
    ts = getattr(status, "timestamp_validity", None)
    when = getattr(status, "signer_reported_dt", None)
    notes = []
    if ts is not None and not (getattr(ts, "intact", False) and getattr(ts, "valid", False)):
        # (a timestamp that doesn't check out proves nothing: security review 2026-11-21)
        notes.append("Its timestamp doesn't check out, so the signing time is only what the signer's computer said.")
        ts = None
    elif ts is not None and not getattr(ts, "trusted", False):
        # (a timestamp proves the time only when its server is trusted: security review 2026-11-25)
        notes.append("Its timestamp is from a timestamp server you don't trust, so the signing time isn't proven: "
                     "it's what the signer's computer said.")
        ts = None
    if ts is not None and getattr(ts, "timestamp", None):
        when = ts.timestamp
    revoked = bool(getattr(status, "revoked", False))
    details = getattr(status, "revocation_details", None)

    # Rules: damaged -> INVALID; disallowed later changes -> MODIFIED; otherwise VALID
    # or VALID_UNTRUSTED depending on the trust store. Allowed later changes (form
    # filling, comments) are mentioned but don't change the verdict.
    allowed_note = f" Later changes ({changes}) are allowed by the signer." if changes in ("form filling", "annotations") else ""
    if not whole and not allowed_note:
        # (saved again after signing, with no change to the signed pages, fields, or comments: the
        # document's information, such as its title, which pyHanko counts with validation data; it
        # said "not changed since signing", security review 2026-11-27)
        allowed_note = (" Saved again after signing, without changes to its pages, form fields, or comments (for "
                        "example, a new title, or validation data added).")
    if not intact:
        verdict, summary = Verdict.INVALID, "INVALID: the signed content has been altered, or the signature is damaged."
    elif revoked:
        on = getattr(details, "revocation_date", None)
        verdict, summary = (Verdict.INVALID, "INVALID: the signer's certificate was revoked"
                            + (f" on {on:%B %d, %Y}." if on else ".") + " Don't rely on this signature.")
    elif changes == "other changes" or docmdp_ok is False:
        verdict, summary = Verdict.MODIFIED, "Signature intact, but the document was changed after signing in ways the signer didn't allow."
    elif trusted:
        verdict, summary = Verdict.VALID, "Valid: signed by a trusted certificate." + (allowed_note or " Not changed since signing.")
    else:
        verdict, summary = (
            Verdict.VALID_UNTRUSTED,
            "Signature intact" + (allowed_note or " and not changed since signing") + ", but the signer isn't in your trusted certificates.",
        )
    if verdict in (Verdict.VALID, Verdict.VALID_UNTRUSTED) and asked and not revocation_checked:
        # Strict when the check is on: no answer for the signer's certificate is
        # "unknown", never valid; a stolen key's signature must not pass because a server was down.
        untrusted = "" if verdict is Verdict.VALID else " The signer also isn't in your trusted certificates."
        verdict, summary = (Verdict.UNKNOWN, "UNKNOWN: the signature is intact, but whether the signer's certificate "
                            "was revoked couldn't be checked: no revocation server answered. Check again when this "
                            "computer is online, or ask the signer." + untrusted)
    elif verdict in (Verdict.VALID, Verdict.VALID_UNTRUSTED):
        notes.append("Revocation was checked online." if revocation_checked else "Whether the certificate was revoked wasn't checked (your administrator set this "
                     "for this computer)." if locked else
                     "Whether the certificate was revoked wasn't checked (Preferences ▸ Signatures).")
    if notes:
        summary += " " + " ".join(notes)
    certified = ""
    if mdp is not None:  # (a certification signature: the changes it allows)
        certified = {1: "none", 2: "forms", 3: "comments"}.get(int(getattr(mdp, "value", mdp)), "")
        if certified:
            allowed = {"none": "no changes allowed", "forms": "form filling and signing allowed",
                       "comments": "form filling, signing, and comments allowed"}[certified]
            summary = f"Certified ({allowed}). " + summary
    return SignatureStatus(field_name, signer, when, ts is not None, intact, trusted, whole, changes, verdict, summary,
                           certified, revocation_checked, revoked)
