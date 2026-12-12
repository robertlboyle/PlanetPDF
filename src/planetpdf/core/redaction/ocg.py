"""Remove content that belongs to hidden optional-content layers (OCGs).

Hidden = hidden in PlanetPDF (MuPDF) by default: see ``Layers`` for how that is decided and checked
against the PDF standard other viewers follow. Removed, in page content, every form and pattern
(comments' looks too), and Type 3 glyphs:
* marked-content blocks ``/OC /Name BDC ... EMC`` (or a property list written in place) whose
  OCG/OCMD is hidden;
* ``/Name Do`` invocations of XObjects that carry a hidden ``/OC`` (a reference or a dictionary);
* annotations with a hidden ``/OC``;
* the hidden pictures and forms themselves, from every /XObject dictionary nothing visible draws
  them from, so their data leaves the file.
Afterwards ``/OCProperties`` is deleted, so any remaining optional content is simply
always visible. That must never show what was hidden (security review 2026-11-25: a file whose
list of hidden layers was its own object, ``/OFF 5 0 R``, was read as "nothing hidden", and
Sanitize showed the hidden text; 1.0.11, finding 4: escaped names, layers written in place, and
generation 1 references were misread): objects are parsed rather than matched as text, content
whose layer can't be told stops it (``LayerError``), and the words and pictures on each page
afterwards are checked against those shown before.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import NamedTuple

import pymupdf

from planetpdf.core.contents import replace_contents

_WS = b" \t\r\n\f\x00"
_DELIM = b"()<>[]{}/%"
_EI = re.compile(rb"[\s\x00]EI(?=[\s\x00/<\[(%]|$)")


@dataclass(frozen=True)
class Token:
    kind: str  # name, num, str, hex, op, dict_start, dict_end, arr_start, arr_end
    value: bytes
    start: int
    end: int


def tokenize(data: bytes):
    """Tokens of a PDF content stream. Inline image data is skipped as one 'op' token."""
    i, n = 0, len(data)
    while i < n:
        c = data[i : i + 1]
        if c in _WS:
            i += 1
        elif c == b"%":
            while i < n and data[i : i + 1] not in b"\r\n":
                i += 1
        elif c == b"(":
            start, depth = i, 0
            while i < n:
                ch = data[i : i + 1]
                if ch == b"\\":
                    i += 2
                    continue
                if ch == b"(":
                    depth += 1
                elif ch == b")":
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                i += 1
            yield Token("str", data[start:i], start, i)
        elif data.startswith(b"<<", i):
            yield Token("dict_start", b"<<", i, i + 2)
            i += 2
        elif data.startswith(b">>", i):
            yield Token("dict_end", b">>", i, i + 2)
            i += 2
        elif c == b"<":
            end = data.find(b">", i)
            end = n if end < 0 else end + 1
            yield Token("hex", data[i:end], i, end)
            i = end
        elif c == b"[":
            yield Token("arr_start", c, i, i + 1)
            i += 1
        elif c == b"]":
            yield Token("arr_end", c, i, i + 1)
            i += 1
        elif c == b"/":
            start = i
            i += 1
            while i < n and data[i : i + 1] not in _WS and data[i : i + 1] not in _DELIM:
                i += 1
            yield Token("name", data[start:i], start, i)
        else:
            start = i
            while i < n and data[i : i + 1] not in _WS and data[i : i + 1] not in _DELIM:
                i += 1
            if i == start:  # stray delimiter such as ')' or '{'
                i += 1
            word = data[start:i]
            if word == b"ID":
                # Inline image: binary data runs until whitespace + EI.
                match = _EI.search(data, i + 1)
                end = match.end() if match else n
                yield Token("op", b"ID", start, end)
                i = end
                continue
            kind = "num" if re.fullmatch(rb"[+-]?(\d+\.?\d*|\.\d+)", word) else "op"
            yield Token(kind, word, start, i)


class LayerError(Exception):
    """Hidden layers couldn't be removed without the risk of showing what they hide."""


# --- reading PDF objects -------------------------------------------------------------------------
# Layers are named in many ways: a reference of any generation (``5 1 R``), a dictionary written in
# place (``/OC << /Type /OCMD … >>``), names spelled with escapes (``/O#43``). Comparing the text of
# objects missed each of these (security review of 1.0.11, finding 4), so objects are parsed into
# values first and compared as values.


class Ref(NamedTuple):
    """A reference to an object: its number and generation (``5 1 R``)."""

    num: int
    gen: int


class Name(str):
    """A PDF name, decoded (``/O#43`` is ``Name("OC")``), without its slash."""


class _Unreadable(ValueError):
    pass


_ANY_REF = re.compile(r"(\d+)\s+(\d+)\s+R\b")
_NAMED_REF = re.compile(r"/([^\s/<>\[\]()]+)\s+(\d+)\s+\d+\s+R\b")
_OBJECT_ERRORS = (RuntimeError, ValueError, pymupdf.mupdf.FzErrorBase)
_HEX_ESCAPE = re.compile(rb"#([0-9A-Fa-f]{2})")


def decode_name(raw: bytes) -> str:
    """A name token as it reads (``/O#43`` → ``OC``), without its slash."""
    if raw.startswith(b"/"):
        raw = raw[1:]
    return _HEX_ESCAPE.sub(lambda m: bytes([int(m.group(1), 16)]), raw).decode("latin-1")


def parse_object(text) -> object:
    """A PDF object written as text (``xref_object``, ``xref_get_key``, an inline dictionary) as
    Python values: dict (decoded keys), list, ``Ref``, ``Name``, numbers, bytes (strings), True /
    False / None. ``_Unreadable`` when it isn't one object."""
    data = text.encode("latin-1", "replace") if isinstance(text, str) else text
    tokens = list(tokenize(data))
    if not tokens:
        raise _Unreadable("empty")
    value, end = _parse_at(tokens, 0)
    if end != len(tokens):
        raise _Unreadable("more than one object")
    return value


def _parse_at(tokens: list[Token], i: int) -> tuple[object, int]:
    if i >= len(tokens):
        raise _Unreadable("ends early")
    tok = tokens[i]
    if tok.kind == "dict_start":
        out, i = {}, i + 1
        while i < len(tokens) and tokens[i].kind != "dict_end":
            if tokens[i].kind != "name":
                raise _Unreadable("a dictionary key isn't a name")
            key = decode_name(tokens[i].value)
            value, i = _parse_at(tokens, i + 1)
            out[key] = value
        if i >= len(tokens):
            raise _Unreadable("dictionary not closed")
        return out, i + 1
    if tok.kind == "arr_start":
        items, i = [], i + 1
        while i < len(tokens) and tokens[i].kind != "arr_end":
            value, i = _parse_at(tokens, i)
            items.append(value)
        if i >= len(tokens):
            raise _Unreadable("array not closed")
        return items, i + 1
    if tok.kind == "num":
        if (i + 2 < len(tokens) and tokens[i + 1].kind == "num" and tokens[i + 2].kind == "op"
                and tokens[i + 2].value == b"R" and tok.value.isdigit() and tokens[i + 1].value.isdigit()):
            return Ref(int(tok.value), int(tokens[i + 1].value)), i + 3
        number = float(tok.value)
        return (int(number) if number.is_integer() and b"." not in tok.value else number), i + 1
    if tok.kind == "name":
        return Name(decode_name(tok.value)), i + 1
    if tok.kind in ("str", "hex"):
        return tok.value, i + 1
    if tok.kind == "op" and tok.value in (b"true", b"false", b"null"):
        return {b"true": True, b"false": False, b"null": None}[tok.value], i + 1
    raise _Unreadable(f"unexpected {tok.value[:20]!r}")


def _load(doc: pymupdf.Document, num: int) -> object:
    """Object ``num`` parsed (a stream: its dictionary), None when there's no such object."""
    if not 0 < num < doc.xref_length():
        return None
    try:
        return parse_object(doc.xref_object(num))
    except (_Unreadable, *_OBJECT_ERRORS):
        return None


def _resolve(doc: pymupdf.Document, value: object, depth: int = 0) -> object:
    while isinstance(value, Ref) and depth < 32:
        value, depth = _load(doc, value.num), depth + 1
    return None if isinstance(value, Ref) else value


def _refs(value: str) -> list[int]:
    """Object numbers referred to in ``value`` (any generation)."""
    return [int(m.group(1)) for m in _ANY_REF.finditer(value)]


def _listed(doc: pymupdf.Document, xref: int, key: str) -> list[int]:
    """The objects an entry lists, whether the list is written in place (``[5 0 R 6 0 R]``), is an
    object of its own (``7 0 R`` holding the list), or is a single object (``5 0 R``)."""
    kind, value = doc.xref_get_key(xref, key)
    if kind == "array":
        return _refs(value)
    if kind == "xref":
        target = _refs(value)
        if not target:
            return []
        text = doc.xref_object(target[0]).strip()
        return _refs(text) if text.startswith("[") else target
    return []


# --- which layers are hidden ---------------------------------------------------------------------
# What counts is what PlanetPDF itself shows (MuPDF), checked against the PDF standard, which other
# viewers such as Adobe Acrobat follow:
# * MuPDF hides a layer that is OFF in the default configuration (/OCProperties/D: /OFF, or
#   /BaseState /OFF without it in /ON), and also one whose own /Usage says /View /ViewState /OFF,
#   with or without an /AS rule applying it. The standard hides the first, and the second only
#   through an /AS rule for the View event (security review of 1.0.11: a layer hidden that way was
#   shown after Sanitize).
# * MuPDF shows anything whose membership dictionary has a visibility rule (/VE) at all (it doesn't
#   evaluate them); the standard evaluates the rule.
# Content PlanetPDF hides is removed. Content PlanetPDF shows but the standard hides (a /VE rule
# that evaluates to hidden, a layer whose state depends on the zoom, the reader, or the language)
# stops Sanitize: removing it would delete something the user sees, and keeping it without the
# layer settings would show it in every viewer that hid it (security review of 1.0.11, the /VE
# case; 1.0.9 finding 7).

_POLICIES = {
    "AllOn": all,
    "AnyOff": lambda states: not all(states),
    "AllOff": lambda states: not any(states),
}
DISAGREE = ("Some content is in a layer that PlanetPDF shows but other PDF viewers, such as Adobe "
            "Acrobat, hide by the layer's visibility rule, so Sanitize can't tell whether it should "
            "be removed.")
UNSURE = ("Some content is in a layer that other PDF viewers show or hide depending on the zoom, the "
          "reader, or the language, so Sanitize can't tell whether it should be removed.")


# What to do with content PlanetPDF shows but other viewers hide (``DISAGREE`` / ``UNSURE``): stop
# and ask ("ask": ``DisputedLayers`` is raised), remove it as other viewers hide it, or keep it as
# PlanetPDF shows it. An administrator can decide for everyone with the policy setting
# ``sanitize_disputed_layers``.
DISPUTED_CHOICES = ("ask", "remove", "keep")


class DisputedLayers(LayerError):
    """Content PlanetPDF shows but other viewers, such as Adobe Acrobat, hide (or show only at some
    zooms, readers, or languages). Sanitize again with ``disputed="remove"`` or ``"keep"``."""


def _shown(states: list[bool], policy) -> bool:
    """An OCMD's /P policy over its members' visibility (no members: shown)."""
    if not states:
        return True
    return _POLICIES.get(str(policy) if isinstance(policy, Name) else "AnyOn", any)(states)


def _as_refs(value: object) -> list[Ref]:
    return [v for v in value if isinstance(v, Ref)] if isinstance(value, list) else (
        [value] if isinstance(value, Ref) else [])


class Layers:
    """The default configuration's layer states. ``off_numbers``: the OCG objects PlanetPDF hides
    (``hidden_ocgs``); computed when not given."""

    def __init__(self, doc: pymupdf.Document, off_numbers: set[int] | None = None, disputed: str = "ask"):
        if disputed not in DISPUTED_CHOICES:
            raise ValueError(f"disputed must be one of {DISPUTED_CHOICES}, not {disputed!r}")
        self.doc = doc
        self.disputed = disputed
        self.gens: dict[int, int] = {}
        catalog = _load(doc, doc.pdf_catalog()) or {}
        props = _resolve(doc, catalog.get("OCProperties")) if isinstance(catalog, dict) else None
        self.present = isinstance(props, dict)
        props = props if isinstance(props, dict) else {}
        self.all = _as_refs(_resolve(doc, props.get("OCGs")))
        config = _resolve(doc, props.get("D"))
        config = config if isinstance(config, dict) else {}
        on = set(_as_refs(_resolve(doc, config.get("ON"))))
        off = set(_as_refs(_resolve(doc, config.get("OFF"))))
        if config.get("BaseState") == "OFF":
            self.default_off = set(self.all) - on
        else:
            self.default_off = off
        for ref in [*self.all, *on, *off]:
            self.note(ref)
        self.view_rules: list[tuple[set[Ref], list[str]]] = []
        rules = _resolve(doc, config.get("AS"))
        for rule in rules if isinstance(rules, list) else ():
            rule = _resolve(doc, rule)
            if isinstance(rule, dict) and rule.get("Event") == "View":
                members = _as_refs(_resolve(doc, rule.get("OCGs")))
                for ref in members:
                    self.note(ref)
                categories = _resolve(doc, rule.get("Category"))
                categories = categories if isinstance(categories, list) else [categories]
                self.view_rules.append((set(members), [str(c) for c in categories if isinstance(c, Name)]))
        self.off_numbers = off_numbers if off_numbers is not None else self._mupdf_off_numbers()
        self._cache: dict[Ref, bool] = {}

    def note(self, ref: Ref) -> None:
        """Every layer object must be named with one generation: MuPDF treats ``5 0 R`` and ``5 1 R``
        as different objects, other viewers may not."""
        known = self.gens.setdefault(ref.num, ref.gen)
        if known != ref.gen:
            raise LayerError(f"A layer is named in two different ways (object {ref.num}, generations "
                             f"{known} and {ref.gen}), so Sanitize can't tell what it hides.")

    def _mupdf_off_numbers(self) -> set[int]:
        out = {ref.num for ref in self.default_off}
        for ref in self.all:
            obj = _resolve(self.doc, ref)
            if isinstance(obj, dict) and self._view_state(obj) == "OFF":
                out.add(ref.num)
        return out

    def _usage(self, obj: dict, category: str) -> object:
        usage = _resolve(self.doc, obj.get("Usage"))
        return _resolve(self.doc, usage.get(category)) if isinstance(usage, dict) else None

    def _view_state(self, obj: dict) -> str | None:
        view = self._usage(obj, "View")
        state = view.get("ViewState") if isinstance(view, dict) else None
        return str(state) if isinstance(state, Name) else None

    def _mupdf_hidden(self, ref: Ref | None, obj: dict) -> bool:
        if ref is not None and ref.num in self.off_numbers:
            return True
        return self._view_state(obj) == "OFF"

    def _standard_hidden(self, ref: Ref | None, obj: dict) -> bool:
        """The standard's state: the default configuration, then /AS rules for viewing."""
        hidden = ref is not None and ref in self.default_off
        for members, categories in self.view_rules:
            if ref is None or ref not in members:
                continue
            for category in categories:
                if category == "View":
                    state = self._view_state(obj)
                    if state in ("ON", "OFF"):
                        hidden = state == "OFF"
                elif self._usage(obj, category) is not None:
                    raise DisputedLayers(UNSURE)
        return hidden

    def _member(self, value: object) -> tuple[Ref | None, dict] | None:
        ref = value if isinstance(value, Ref) else None
        if ref is not None:
            self.note(ref)
        obj = _resolve(self.doc, value)
        if isinstance(obj, dict) and obj.get("Type") == "OCG":
            return ref, obj
        return None

    def hidden(self, value: object) -> bool:
        """For an /OC value (a reference or a dictionary written in place, an OCG or an OCMD): is
        the content hidden in PlanetPDF? ``LayerError`` when PlanetPDF shows it but the standard
        hides it, or when that can't be read."""
        if isinstance(value, Ref):
            if value in self._cache:
                return self._cache[value]
            self.note(value)
            result = self._decided(value)
            self._cache[value] = result
            return result
        return self._decided(value)

    def _decided(self, value: object) -> bool:
        """``_hidden``, with disputed content settled by ``self.disputed`` (see ``DISPUTED_CHOICES``)."""
        try:
            return self._hidden(value)
        except DisputedLayers:
            if self.disputed == "ask":
                raise
            return self.disputed == "remove"

    def _hidden(self, value: object) -> bool:
        obj = _resolve(self.doc, value)
        if not isinstance(obj, dict):
            return False
        kind = obj.get("Type")
        if kind == "OCG":
            ref = value if isinstance(value, Ref) else None
            if self._mupdf_hidden(ref, obj):
                return True
            if self._standard_hidden(ref, obj):
                raise DisputedLayers(DISAGREE)
            return False
        if kind != "OCMD":
            return False
        listed = _resolve(self.doc, obj.get("OCGs"))
        items = listed if isinstance(listed, list) else ([] if listed is None else [obj.get("OCGs")])
        members = [m for m in (self._member(v) for v in items) if m is not None]
        policy = obj.get("P")
        rule = _resolve(self.doc, obj.get("VE")) if "VE" in obj else None
        if isinstance(rule, list):
            mupdf_shown = True  # (MuPDF doesn't evaluate /VE: anything with a rule is shown)
        else:
            mupdf_shown = _shown([not self._mupdf_hidden(r, o) for r, o in members], policy)
        if not mupdf_shown:
            return True
        if "VE" in obj:
            standard_shown = self._rule(obj.get("VE"))
        else:
            standard_shown = _shown([not self._standard_hidden(r, o) for r, o in members], policy)
        if not standard_shown:
            raise DisputedLayers(DISAGREE)
        return False

    def _rule(self, value: object, depth: int = 0) -> bool:
        """A visibility expression (``/VE``: ``[/And 5 0 R [/Not 6 0 R]]``) by the standard: shown?
        ``LayerError`` when it can't be read (security review 2026-11-27, finding 7)."""
        if depth > 32:
            raise LayerError("A layer's visibility rule is nested too deeply to be read.")
        if isinstance(value, Ref):
            self.note(value)
        rule = _resolve(self.doc, value)
        if not isinstance(rule, list) or not rule or not isinstance(rule[0], Name):
            raise LayerError("A layer's visibility rule can't be read.")
        values = []
        for operand in rule[1:]:
            target = _resolve(self.doc, operand)
            if isinstance(target, list):
                values.append(self._rule(operand, depth + 1))
                continue
            member = self._member(operand)
            if member is None:
                raise LayerError("A layer's visibility rule names something that isn't a layer.")
            values.append(not self._standard_hidden(*member))
        op = str(rule[0])
        if not values:
            raise LayerError("A layer's visibility rule can't be read.")
        if op == "And":
            return all(values)
        if op == "Or":
            return any(values)
        if op == "Not" and len(values) == 1:
            return not values[0]
        raise LayerError("A layer's visibility rule can't be read.")


def hidden_ocgs(doc: pymupdf.Document) -> set[int]:
    """Numbers of the OCG objects PlanetPDF hides by default: OFF in the default configuration, or
    hidden for viewing by their own /Usage (see ``Layers``)."""
    try:
        return Layers(doc).off_numbers
    except LayerError:  # (layers named in ways that can't be told apart: count them all as hidden)
        return set(_listed(doc, doc.pdf_catalog(), "OCProperties/OCGs"))


# --- resources -----------------------------------------------------------------------------------


def _dict_entries(doc: pymupdf.Document, xref: int, key: str) -> dict[str, int]:
    """Name -> object number for a resource sub-dictionary such as Properties or XObject (entries
    that are references; names decoded)."""
    kind, value = doc.xref_get_key(xref, key)
    if kind == "xref":
        target = _refs(value)
        if not target:
            return {}
        value = doc.xref_object(target[0])
    elif kind != "dict":
        return {}
    try:
        parsed = parse_object(value)
    except _Unreadable:
        return {decode_name(b"/" + name.encode("latin-1")): int(ref) for name, ref in _NAMED_REF.findall(value)}
    if not isinstance(parsed, dict):
        return {}
    return {name: v.num for name, v in parsed.items() if isinstance(v, Ref)}


def _page_resources_xref_key(doc: pymupdf.Document, page_xref: int) -> tuple[int, str]:
    """Where a page's /Resources lives, following /Parent inheritance."""
    xref = page_xref
    for _ in range(64):
        kind, value = doc.xref_get_key(xref, "Resources")
        if kind != "null":
            return xref, "Resources"
        kind, value = doc.xref_get_key(xref, "Parent")
        if kind != "xref" or not _refs(value):
            break
        xref = _refs(value)[0]
    return page_xref, "Resources"


@dataclass
class _Resources:
    """A resource dictionary as one content stream sees it."""

    holder: int  # the object whose /Resources this is (page, page-tree node, form, Type 3 font)
    ref: Ref | None  # the dictionary's own object, when it is one
    properties: dict
    xobjects: dict  # name -> value (a reference for every proper entry)
    xobject_ref: Ref | None  # the /XObject dictionary's own object, when it is one

    @property
    def place(self) -> tuple:
        """Where the /XObject dictionary is, so streams sharing it count together."""
        if self.xobject_ref is not None:
            return ("obj", self.xobject_ref.num)
        if self.ref is not None:
            return ("res", self.ref.num)
        return ("in", self.holder)

    def drop(self, doc: pymupdf.Document, name: str) -> None:
        kind, where = self.place
        if kind == "obj":
            doc.xref_set_key(where, name, "null")
        elif kind == "res":
            doc.xref_set_key(where, f"XObject/{name}", "null")
        else:
            doc.xref_set_key(where, f"Resources/XObject/{name}", "null")


def _read_resources(doc: pymupdf.Document, holder: int) -> _Resources:
    kind, value = doc.xref_get_key(holder, "Resources")
    ref = None
    parsed: object = None
    try:
        if kind == "xref":
            ref = parse_object(value)
            parsed = _resolve(doc, ref)
        elif kind == "dict":
            parsed = parse_object(value)
    except _Unreadable:
        raise LayerError("A page's or form's resources can't be read.") from None
    parsed = parsed if isinstance(parsed, dict) else {}
    properties = _resolve(doc, parsed.get("Properties"))
    xobject = parsed.get("XObject")
    xobjects = _resolve(doc, xobject)
    return _Resources(holder, ref if isinstance(ref, Ref) else None,
                      properties if isinstance(properties, dict) else {},
                      xobjects if isinstance(xobjects, dict) else {},
                      xobject if isinstance(xobject, Ref) else None)


# --- content streams -----------------------------------------------------------------------------


def _bdc_operands(tokens: list[Token], i: int) -> tuple[int | None, Token | None, tuple[int, int] | None]:
    """For the BDC at ``i``: the tag's token index, the property list's name token (or None), and
    the token span of a property list written in place (or None)."""
    if i < 2:
        return None, None, None
    prev = tokens[i - 1]
    if prev.kind == "name":
        return i - 2, prev, None
    if prev.kind == "dict_end":
        depth, j = 0, i - 1
        while j >= 0:
            if tokens[j].kind == "dict_end":
                depth += 1
            elif tokens[j].kind == "dict_start":
                depth -= 1
                if depth == 0:
                    break
            j -= 1
        if j >= 1:
            return j - 1, None, (j, i - 1)
    return None, None, None


def _strip_stream(data: bytes, properties: dict, hidden_xobjects: set[str], is_hidden,
                  strict: bool = False) -> tuple[bytes, int, set[str]]:
    """Remove hidden marked-content blocks and Do's of hidden XObjects. ``is_hidden(value)`` tells
    for an /OC value; ``properties``: name -> value. ``strict``: content whose layer can't be found
    or read raises ``LayerError`` (it might be hidden). Returns the new data, the blocks removed,
    and the names of the XObjects whose drawing was removed."""
    tokens = list(tokenize(data))
    cut: list[tuple[int, int]] = []
    stack: list[tuple[bool, int]] = []  # (hidden?, start offset) per open marked-content
    hidden_depth = 0
    for i, tok in enumerate(tokens):
        if tok.kind != "op":
            continue
        if tok.value in (b"BDC", b"BMC"):
            is_hidden_block = False
            start = tok.start
            if tok.value == b"BDC":
                tag_at, prop, inline = _bdc_operands(tokens, i)
                tag = tokens[tag_at] if tag_at is not None and tag_at >= 0 else None
                if tag is not None and tag.kind == "name" and decode_name(tag.value) == "OC":
                    start = tag.start
                    value, known = None, False
                    if prop is not None:
                        name = decode_name(prop.value)
                        known = name in properties
                        value = properties.get(name)
                        if not known and strict:
                            raise LayerError(f"Some content belongs to a layer the file doesn't define "
                                             f"(/{name}).")
                    elif inline is not None:
                        try:
                            value = parse_object(data[tokens[inline[0]].start:tokens[inline[1]].end])
                            known = True
                        except _Unreadable:
                            if strict:
                                raise LayerError("Some content names its layer in a way PlanetPDF can't read.") from None
                    elif strict:
                        raise LayerError("Some content names its layer in a way PlanetPDF can't read.")
                    is_hidden_block = known and is_hidden(value)
            stack.append((is_hidden_block, start))
            if is_hidden_block:
                hidden_depth += 1
        elif tok.value == b"EMC" and stack:
            is_hidden_block, start = stack.pop()
            if is_hidden_block:
                hidden_depth -= 1
                if hidden_depth == 0:
                    cut.append((start, tok.end))
        elif tok.value == b"Do" and hidden_depth == 0 and i >= 1:
            name = tokens[i - 1]
            if name.kind == "name" and decode_name(name.value) in hidden_xobjects:
                cut.append((name.start, tok.end))
    if hidden_depth:
        # (a hidden block never closed: hidden to the end of the stream)
        for is_hidden_block, start in stack:
            if is_hidden_block:
                cut.append((start, len(data)))
                break
    if not cut:
        return data, 0, set()
    cut.sort()
    dropped = {decode_name(tokens[i - 1].value) for i, tok in enumerate(tokens)
               if tok.kind == "op" and tok.value == b"Do" and i and tokens[i - 1].kind == "name"
               and any(s <= tok.start < e for s, e in cut)}
    out, pos = bytearray(), 0
    for start, end in cut:
        if start < pos:
            continue
        out += data[pos:start] + b" "
        pos = end
    out += data[pos:]
    return bytes(out), len(cut), dropped


def _drawn(data: bytes) -> set[str]:
    """The XObject names a content stream draws (``/Name Do``)."""
    tokens = list(tokenize(data))
    return {decode_name(tokens[i - 1].value) for i, tok in enumerate(tokens)
            if tok.kind == "op" and tok.value == b"Do" and i and tokens[i - 1].kind == "name"}


def remove_layer_content(doc: pymupdf.Document, layers: set[int], pages) -> int:
    """Delete marked content belonging to the OCGs ``layers`` (whatever their visibility)
    from the page content of ``pages``. Used to undo OCR text. Returns blocks removed."""

    def in_layers(value: object) -> bool:
        obj = _resolve(doc, value)
        if not isinstance(obj, dict):
            return False
        if obj.get("Type") == "OCG":
            return isinstance(value, Ref) and value.num in layers
        if obj.get("Type") == "OCMD":
            members = _as_refs(_resolve(doc, obj.get("OCGs")))
            return not _shown([m.num not in layers for m in members], obj.get("P"))
        return False

    removed = 0
    for index in pages:
        page = doc[index]
        owner, _key = _page_resources_xref_key(doc, page.xref)
        resources = _read_resources(doc, owner)
        new_data, count, _ = _strip_stream(page.read_contents(), resources.properties, set(), in_layers)
        if count:
            replace_contents(doc, index, new_data)  # (never in place: streams can be shared)
            removed += count
    return removed


def _shown_words(doc: pymupdf.Document) -> list[Counter]:
    """The words each page shows (text in hidden layers isn't read)."""
    return [Counter(w[4] for w in page.get_text("words")) for page in doc]


def _shown_pictures(doc: pymupdf.Document) -> list[Counter]:
    """The pictures each page shows, by object and place (pictures in hidden layers aren't drawn)."""
    out = []
    for page in doc:
        try:
            info = page.get_image_info(xrefs=True)
        except _OBJECT_ERRORS:
            info = []
        out.append(Counter((i.get("xref", 0), tuple(round(v) for v in i["bbox"])) for i in info))
    return out


class _Sweep:
    """One pass over every content stream: hidden content cut, what each /XObject dictionary's
    users still draw counted, and the pictures and forms that were hidden noted."""

    def __init__(self, doc: pymupdf.Document, layers: Layers):
        self.doc, self.layers = doc, layers
        self.removed = 0
        self.done: set = set()
        self.drawn: dict[tuple, set[str]] = {}  # /XObject dictionary place -> names drawn
        self.places: dict[tuple, _Resources] = {}
        self.holders: dict[int, set[int]] = {}  # an indirect dictionary -> objects known to use it
        self.hidden_targets: set[int] = set()
        self._oc_cache: dict[int, bool] = {}

    def _xobject_hidden(self, ref: object) -> bool:
        if not isinstance(ref, Ref):
            return False
        if ref.num not in self._oc_cache:
            obj = _resolve(self.doc, ref)
            self._oc_cache[ref.num] = isinstance(obj, dict) and "OC" in obj and self.layers.hidden(obj["OC"])
        return self._oc_cache[ref.num]

    def _register(self, res: _Resources) -> None:
        place = res.place
        self.places.setdefault(place, res)
        self.drawn.setdefault(place, set())
        if res.ref is not None:
            self.holders.setdefault(res.ref.num, set()).add(res.holder)
        if res.xobject_ref is not None:
            self.holders.setdefault(res.xobject_ref.num, set()).add(
                res.ref.num if res.ref is not None else res.holder)

    def stream(self, data: bytes, res: _Resources, strict: bool = True) -> tuple[bytes, int]:
        """Strip one content stream with its resources; then the forms it draws."""
        self._register(res)
        hidden_xobjects = {name for name, ref in res.xobjects.items() if self._xobject_hidden(ref)}
        for name in hidden_xobjects:
            self.hidden_targets.add(res.xobjects[name].num)
        new_data, count, dropped = _strip_stream(data, res.properties, hidden_xobjects, self.layers.hidden,
                                                 strict=strict)
        for name in dropped:
            if isinstance(res.xobjects.get(name), Ref):
                self.hidden_targets.add(res.xobjects[name].num)
        drawn = _drawn(new_data) if count else _drawn(data)
        self.drawn[res.place] |= drawn
        self.removed += count
        for name in drawn:
            ref = res.xobjects.get(name)
            if isinstance(ref, Ref):
                self.form(ref.num, res)
        return new_data, count

    def form(self, num: int, parent: _Resources | None) -> None:
        doc = self.doc
        try:
            if not doc.xref_is_stream(num) or (doc.xref_get_key(num, "Subtype")[1] != "/Form"
                                               and doc.xref_get_key(num, "PatternType")[1] != "1"):
                return
        except _OBJECT_ERRORS:
            return
        own = doc.xref_get_key(num, "Resources")[0] != "null"
        key = num if own or parent is None else (num, parent.place)
        if key in self.done:
            return
        self.done.add(key)
        res = _read_resources(doc, num) if own or parent is None else parent
        data = doc.xref_stream(num) or b""
        new_data, count = self.stream(data, res, strict=own or parent is not None)
        if count:
            doc.update_stream(num, new_data)  # (shared by whoever draws it: hidden is hidden everywhere)

    def page(self, page: pymupdf.Page) -> None:
        owner, _key = _page_resources_xref_key(self.doc, page.xref)
        res = _read_resources(self.doc, owner)
        new_data, count = self.stream(page.read_contents(), res)
        if count:
            # (a fresh stream: one shared with another page would change that page;
            # the old one goes at the garbage-collecting save once nothing uses it)
            replace_contents(self.doc, page.number, new_data)

    def rest(self) -> None:
        """Forms and patterns no page draws (comments' looks, …) and Type 3 fonts' glyphs."""
        doc = self.doc
        for num in range(1, doc.xref_length()):
            try:
                if doc.xref_is_stream(num):
                    self.form(num, None)
                elif doc.xref_get_key(num, "Subtype")[1] == "/Type3":
                    res = _read_resources(doc, num)
                    font = _load(doc, num)
                    procs = _resolve(doc, font.get("CharProcs")) if isinstance(font, dict) else None
                    for proc in (procs.values() if isinstance(procs, dict) else ()):
                        if isinstance(proc, Ref) and ("glyph", proc.num) not in self.done:
                            self.done.add(("glyph", proc.num))
                            new_data, count = self.stream(doc.xref_stream(proc.num) or b"", res)
                            if count:
                                doc.update_stream(proc.num, new_data)
            except _OBJECT_ERRORS:  # (a free or broken object: nothing of it is shown)
                continue

    def drop_hidden_xobjects(self) -> None:
        """Hidden pictures and forms that nothing still draws are taken out of every /XObject
        dictionary naming them, so the file's clean-up drops their data too (security review
        2026-11-27; 1.0.11, finding 4: a hidden picture inside a form kept its data, and two pages
        sharing one dictionary lost each other's pictures). What a dictionary's streams draw is
        counted over every stream using it, and a dictionary that something else refers to (that
        this pass didn't read) is left alone."""
        if not self.hidden_targets:
            return
        candidates = {place: res for place, res in self.places.items()
                      if any(isinstance(r, Ref) and r.num in self.hidden_targets and name not in self.drawn[place]
                             for name, r in res.xobjects.items())}
        if not candidates:
            return
        referrers = self._referrers(set(self.holders))
        for place, res in candidates.items():
            if not self._only_known_users(res, referrers):
                continue
            for name, ref in res.xobjects.items():
                if isinstance(ref, Ref) and ref.num in self.hidden_targets and name not in self.drawn[place] \
                        and "/" not in name and not any(c in name for c in " \t\r\n()<>[]{}%#"):
                    res.drop(self.doc, name)

    def _only_known_users(self, res: _Resources, referrers: dict[int, set[int]]) -> bool:
        for indirect in (res.xobject_ref, res.ref):
            if indirect is None:
                continue
            if referrers.get(indirect.num, set()) - self.holders.get(indirect.num, set()):
                return False
        return True

    def _referrers(self, targets: set[int]) -> dict[int, set[int]]:
        out: dict[int, set[int]] = {}
        if not targets:
            return out
        doc = self.doc
        for num in range(1, doc.xref_length()):
            try:
                text = doc.xref_object(num)
            except _OBJECT_ERRORS:
                continue
            for m in _ANY_REF.finditer(text):
                target = int(m.group(1))
                if target in targets and target != num:
                    out.setdefault(target, set()).add(num)
        return out


def _delete_annotation(page: pymupdf.Page, xref: int, kind: int) -> None:
    if kind == pymupdf.PDF_ANNOT_WIDGET:
        for widget in page.widgets():
            if widget.xref == xref:
                page.delete_widget(widget)
                return
    elif kind == pymupdf.PDF_ANNOT_LINK:
        for link in page.get_links():
            if link.get("xref") == xref:
                page.delete_link(link)
                return
    else:
        annot = page.load_annot(xref)
        if annot is not None:
            page.delete_annot(annot)
            return
    # (not found through PyMuPDF: taken out of the page's /Annots)
    doc = page.parent
    annots = _resolve(doc, (_load(doc, page.xref) or {}).get("Annots"))
    if isinstance(annots, list):
        kept = [f"{r.num} {r.gen} R" for r in annots if isinstance(r, Ref) and r.num != xref]
        doc.xref_set_key(page.xref, "Annots", f"[{' '.join(kept)}]")


def _forget_layer_definitions(doc: pymupdf.Document, catalog: int) -> None:
    """Before ``/OCProperties`` goes: every layer object loses its name and its usage (a layer's name
    can say what was hidden: "Salaries"), and the layer configurations, whose lists can hold group
    labels, are emptied. Content of shown layers may still point at a layer object, so the objects
    stay, nameless (review 2026-12-11: 13 of 18 sanitized files still held the hidden layers' names)."""
    for number in _listed(doc, catalog, "OCProperties/OCGs"):
        obj = _load(doc, number)
        if isinstance(obj, dict) and obj.get("Type") == "OCG":
            doc.update_object(number, "<</Type/OCG/Name()>>")
    configs: list[int] = []
    for key in ("OCProperties/D", "OCProperties/Configs"):
        configs += _listed(doc, catalog, key)
    for number in configs:
        for key in ("Order", "ON", "OFF", "RBGroups", "Locked", "AS"):
            kind, value = doc.xref_get_key(number, key)
            if kind == "xref":
                for inner in _refs(value):
                    doc.update_object(inner, "[]")
        doc.update_object(number, "<<>>")
    kind, value = doc.xref_get_key(catalog, "OCProperties")
    if kind == "xref":
        for number in _refs(value):
            doc.update_object(number, "<<>>")


def remove_hidden_layers(doc: pymupdf.Document, disputed: str = "ask") -> int:
    """Delete hidden-layer content and the layer definitions. Returns items removed. Raises
    ``LayerError`` (with ``doc`` part done: the caller puts it back) rather than show anything
    that was hidden, or remove anything PlanetPDF shows (see ``Layers``); ``DisputedLayers`` for
    content PlanetPDF shows but other viewers hide, unless ``disputed`` says what to do with it."""
    catalog = doc.pdf_catalog()
    has_layers = doc.xref_get_key(catalog, "OCProperties")[0] != "null"
    if not has_layers:
        return 0
    layers = Layers(doc, off_numbers=hidden_ocgs(doc), disputed=disputed)
    before_words, before_pictures = _shown_words(doc), _shown_pictures(doc)
    # (every page is looked at even with no layer off: a /VE rule with /Not can hide content then)
    sweep = _Sweep(doc, layers)
    for page in doc:
        sweep.page(page)
    sweep.rest()
    removed = sweep.removed
    for page in doc:
        for xref, kind, _id in list(page.annot_xrefs()):
            obj = _load(doc, xref)
            if isinstance(obj, dict) and "OC" in obj and layers.hidden(obj["OC"]):
                _delete_annotation(page, xref, kind)
                removed += 1
    sweep.drop_hidden_xobjects()
    _forget_layer_definitions(doc, catalog)
    doc.xref_set_key(catalog, "OCProperties", "null")
    # (MuPDF keeps the layers it read when the file opened: a fresh copy shows what will be seen)
    fresh = pymupdf.open("pdf", doc.tobytes(garbage=0, encryption=pymupdf.PDF_ENCRYPT_NONE))
    for number, (was, now) in enumerate(zip(before_words, _shown_words(fresh)), 1):
        if now - was:
            raise LayerError(f"Removing the hidden layers would have shown hidden text on page {number} "
                             f"(\"{' '.join(list((now - was).elements())[:6])}\").")
    for number, (was, now) in enumerate(zip(before_pictures, _shown_pictures(fresh)), 1):
        if now - was:
            raise LayerError(f"Removing the hidden layers would have shown a hidden picture on page {number}.")
    return removed
