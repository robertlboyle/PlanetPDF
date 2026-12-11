"""Content PlanetPDF shows but other viewers hide by a layer rule (/VE): Sanitize asks, or does what
the user or the administrator's policy chose (the user is asked, and an administrator's rule
always wins)."""

from __future__ import annotations

import json

import pymupdf
import pytest

from planetpdf.core import commands, policy
from planetpdf.core.document import PdfError
from planetpdf.core.redaction.ocg import DisputedLayers, remove_hidden_layers
from planetpdf.core.redaction.sanitize import SanitizeOptions, sanitize


def _disputed_pdf() -> pymupdf.Document:
    doc = pymupdf.open()
    page = doc.new_page()
    on = doc.add_ocg("L1 on", on=True)
    off = doc.add_ocg("L2 off", on=False)
    page.insert_text((72, 72), "VISIBLE-TEXT")
    page.insert_text((72, 100), "VE-DISPUTED", oc=doc.set_ocmd(ve=["and", on, off]))
    page.insert_text((72, 130), "PLAIN-HIDDEN", oc=off)
    return pymupdf.open("pdf", doc.tobytes())


def _text(doc) -> str:
    return pymupdf.open("pdf", doc.tobytes())[0].get_text()


def test_asks_by_default():
    with pytest.raises(DisputedLayers, match="other PDF viewers"):
        remove_hidden_layers(_disputed_pdf())
    assert SanitizeOptions().disputed_layers == "ask"


def test_remove_takes_it_out():
    doc = _disputed_pdf()
    remove_hidden_layers(doc, "remove")
    text = _text(doc)
    assert "VE-DISPUTED" not in text and "PLAIN-HIDDEN" not in text and "VISIBLE-TEXT" in text


def test_keep_leaves_it_and_still_removes_what_is_hidden_everywhere():
    doc = _disputed_pdf()
    sanitize(doc, SanitizeOptions(disputed_layers="keep"))
    text = _text(doc)
    assert "VE-DISPUTED" in text and "PLAIN-HIDDEN" not in text


def test_options_count_only_what_is_removed():
    nothing = SanitizeOptions(**{name: False for name in ("metadata", "xmp_metadata", "bookmarks", "embedded_files",
                                                          "javascript", "hidden_layers", "comments", "form_values",
                                                          "structure")})
    assert not nothing.any()  # (the disputed-layers choice isn't something to remove)


def test_policy_accepts_only_the_three_words(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({"settings": {"sanitize_disputed_layers": "remove"}}), encoding="utf-8")
    assert policy.load(path, trust=lambda p: "").settings == {"sanitize_disputed_layers": "remove"}
    path.write_text(json.dumps({"settings": {"sanitize_disputed_layers": "maybe"}}), encoding="utf-8")
    rules = policy.load(path, trust=lambda p: "")
    assert rules.settings == {} and any("must be one of" in p for p in rules.problems)


def _run(tmp_path, monkeypatch, rules: dict, **args):
    src = tmp_path / "in.pdf"
    _disputed_pdf().save(src)
    monkeypatch.setattr(policy, "current", lambda: policy.Policy(path=tmp_path / "p.json", settings=rules))
    out = tmp_path / "out.pdf"
    ctx = commands.Context(progress=lambda *a, **k: True, approve_signing=lambda *a: False, profile_root=tmp_path)
    result = commands.run("sanitize", {"file": str(src), "out": str(out), **args}, ctx)
    return result, pymupdf.open(out)[0].get_text()


def test_command_line_stops_without_a_choice(tmp_path, monkeypatch):
    with pytest.raises(PdfError, match="disputed-layers"):
        _run(tmp_path, monkeypatch, {})


def test_command_line_choice(tmp_path, monkeypatch):
    _result, text = _run(tmp_path, monkeypatch, {}, disputed_layers="keep")
    assert "VE-DISPUTED" in text


def test_the_policy_wins_over_the_command_line(tmp_path, monkeypatch):
    result, text = _run(tmp_path, monkeypatch, {"sanitize_disputed_layers": "remove"}, disputed_layers="keep")
    assert "VE-DISPUTED" not in text and "administrator" in result["note"]
