"""The document's layers (optional content) for the Layers panel (like Acrobat's Layers
navigation pane).

Showing or hiding a layer changes only the view: MuPDF keeps those switches in memory, so what is
drawn, printed, searched, and selected follows them, while the file, a save, and every copy made for
work in the background keep the file's own settings. ``save_as_default`` writes the current
visibility into the file (the default configuration's ``/ON`` and ``/OFF``), as one undo step in
the window.

Layers are listed as the file orders them for viewers (``/OCProperties /D /Order``), with their
labels and nesting, as MuPDF reads them. A file without that order shows its layers, but they
can't be switched here (MuPDF offers no switches then); its layers are listed from ``/OCGs``.

Names come from the file: the window shows them as plain text only.
"""

from __future__ import annotations

from dataclasses import dataclass

import pymupdf

from planetpdf.core.redaction.ocg import Ref, _load, _resolve


@dataclass(frozen=True)
class Layer:
    number: int  # MuPDF's number for the entry (the switch); -1 when it can't be switched here
    name: str
    depth: int  # nesting in the file's order, 0 = top
    kind: str  # "checkbox", "radio" (one of a group: showing it hides the others), or "label"
    shown: bool
    locked: bool  # the file locks it: it can't be switched
    ocg: Ref | None = None  # the layer object (None for labels, or when it couldn't be matched)
    by_rule: bool = False  # other viewers may show / hide it by themselves (zoom, language, printing)

    @property
    def switchable(self) -> bool:
        return self.kind != "label" and not self.locked and self.number >= 0


class LayerError(Exception):
    """A change to the layers that can't be made (said to the user as it is)."""


# what follows a backslash in a literal string: n r t b f ( ) and the backslash itself
_ESCAPES = {0x6E: bytes([10]), 0x72: bytes([13]), 0x74: bytes([9]), 0x62: bytes([8]), 0x66: bytes([12]),
            0x28: bytes([0x28]), 0x29: bytes([0x29]), 0x5C: bytes([0x5C])}


def string_bytes(raw: bytes) -> bytes:
    """A string token as ``parse_object`` keeps it (a literal in parentheses, with its escapes, or
    a hex string in angle brackets) as its bytes."""
    raw = bytes(raw)
    if raw.startswith(b"<"):
        digits = bytes(c for c in raw[1:-1] if chr(c) in "0123456789abcdefABCDEF")
        return bytes.fromhex((digits + b"0" * (len(digits) % 2)).decode())
    if not raw.startswith(b"("):
        return raw
    body, out, i = raw[1:-1], bytearray(), 0
    while i < len(body):
        c = body[i]
        if c != 0x5C or i + 1 >= len(body):  # (not a backslash)
            out.append(c)
            i += 1
            continue
        nxt = body[i + 1]
        if nxt in _ESCAPES:
            out += _ESCAPES[nxt]
            i += 2
        elif 0x30 <= nxt <= 0x37:  # (\ddd octal, up to three digits)
            j = i + 1
            while j < len(body) and j < i + 4 and 0x30 <= body[j] <= 0x37:
                j += 1
            out.append(int(body[i + 1:j], 8) & 0xFF)
            i = j
        elif nxt in (0x0D, 0x0A):  # (a line continued)
            i += 3 if body[i + 1:i + 3] == bytes([13, 10]) else 2
        else:
            out.append(nxt)
            i += 2
    return bytes(out)


def text_of(value) -> str:
    """A PDF text string (a token from ``parse_object``) as text: UTF-16 with its byte order mark,
    UTF-8 with its mark, else PDFDocEncoding (Latin-1 for what matters here)."""
    if isinstance(value, str):
        return value
    if not isinstance(value, (bytes, bytearray)):
        return ""
    data = string_bytes(value)
    if data.startswith(b"\xfe\xff"):
        return data[2:].decode("utf-16-be", "replace")
    if data.startswith(b"\xff\xfe"):
        return data[2:].decode("utf-16-le", "replace")
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    return data.decode("latin-1")


def _properties(doc: pymupdf.Document) -> dict:
    catalog = _load(doc, doc.pdf_catalog())
    props = _resolve(doc, catalog.get("OCProperties")) if isinstance(catalog, dict) else None
    return props if isinstance(props, dict) else {}


def _config(props: dict, doc: pymupdf.Document) -> dict:
    config = _resolve(doc, props.get("D"))
    return config if isinstance(config, dict) else {}


def _refs(doc: pymupdf.Document, value) -> list[Ref]:
    value = _resolve(doc, value) if isinstance(value, Ref) else value
    return [v for v in value if isinstance(v, Ref)] if isinstance(value, list) else []


def _ordered(doc: pymupdf.Document, order, depth: int = 0) -> list[tuple[str, Ref | None, str]]:
    """The entries MuPDF makes from ``/Order``, in its numbering: ("ocg", ref, name) for a layer,
    ("label", None, text) for a heading (a string), arrays walked in place."""
    out: list[tuple[str, Ref | None, str]] = []
    if depth > 32:
        return out
    for item in order if isinstance(order, list) else ():
        if isinstance(item, Ref):
            value = _resolve(doc, item)
            if isinstance(value, list):
                out += _ordered(doc, value, depth + 1)
            elif isinstance(value, dict) and value.get("Type") == "OCG":
                out.append(("ocg", item, text_of(value.get("Name"))))
        elif isinstance(item, list):
            out += _ordered(doc, item, depth + 1)
        elif isinstance(item, (bytes, bytearray)):
            out.append(("label", None, text_of(item)))
    return out


def _ruled(doc: pymupdf.Document, config: dict) -> set[Ref]:
    """Layers an automatic-state rule (``/AS``: viewing at a zoom, in a language, printing,
    exporting) names: other viewers may switch them by themselves."""
    out: set[Ref] = set()
    rules = _resolve(doc, config.get("AS"))
    for rule in rules if isinstance(rules, list) else ():
        rule = _resolve(doc, rule)
        if isinstance(rule, dict):
            out |= set(_refs(doc, rule.get("OCGs")))
    return out


def layers(doc: pymupdf.Document) -> list[Layer]:
    """The document's layers as a viewer lists them, each with whether it is shown now (the view's
    switches included). Empty when the file has none."""
    if not doc.is_pdf:
        return []
    props = _properties(doc)
    if not props:
        return []
    config = _config(props, doc)
    ruled = _ruled(doc, config)
    try:
        ui = doc.layer_ui_configs()
    except Exception:  # noqa: BLE001 (a file MuPDF can't read the layers of: listed from /OCGs below)
        ui = []
    if ui:
        entries = _ordered(doc, _resolve(doc, config.get("Order")))
        matched = len(entries) == len(ui) and all(
            (kind == "label") == (u.get("type") == "label") and name == u.get("text", "")
            for (kind, _ref, name), u in zip(entries, ui))
        out = []
        for i, u in enumerate(ui):
            ref = entries[i][1] if matched else None
            out.append(Layer(int(u["number"]), str(u.get("text", "")), int(u.get("depth", 0)),
                             str(u.get("type", "checkbox")), bool(u.get("on")),
                             bool(u.get("locked")) or u.get("type") == "label", ref,
                             ref is not None and ref in ruled))
        return out
    # (no /Order: listed from /OCGs as the file sets them, not switchable here)
    try:
        states = doc.get_ocgs()  # (read fresh: the document was just opened or reloaded)
    except Exception:  # noqa: BLE001
        states = {}
    out = []
    for ref in _refs(doc, props.get("OCGs")):
        value = _resolve(doc, ref)
        if isinstance(value, dict):
            shown = bool(states.get(ref.num, {}).get("on", True))
            out.append(Layer(-1, text_of(value.get("Name")), 0, "checkbox", shown, True, ref, ref in ruled))
    return out


def has_layers(doc: pymupdf.Document) -> bool:
    return bool(_properties(doc)) if doc.is_pdf else False


def set_shown(doc: pymupdf.Document, number: int, shown: bool) -> None:
    """Show or hide one layer in the view (the file isn't changed)."""
    entry = next((layer for layer in layers(doc) if layer.number == number), None)
    if entry is None or not entry.switchable:
        raise LayerError("This layer can't be shown or hidden here: the file locks it." if entry and entry.locked
                         else "There's no such layer.")
    doc.set_layer_ui_config(number, 0 if shown else 2)


View = tuple[tuple[int, str, bool], ...]


def view_state(doc: pymupdf.Document) -> View:
    """Each switchable layer: (number, name, shown), to put back on the same document read again
    (after a save, an undo, a revert)."""
    return tuple((layer.number, layer.name, layer.shown) for layer in layers(doc) if layer.switchable)


def apply_view(doc: pymupdf.Document, view: View) -> None:
    """``view_state`` put back: only where the layer at that number still has that name."""
    current = {layer.number: layer for layer in layers(doc) if layer.switchable}
    for number, name, shown in view:
        layer = current.get(number)
        if layer is not None and layer.name == name and layer.shown != shown:
            doc.set_layer_ui_config(number, 0 if shown else 2)


def file_defaults(doc: pymupdf.Document) -> dict[Ref, bool]:
    """Each layer object: whether the file itself shows it (its default configuration)."""
    props = _properties(doc)
    config = _config(props, doc)
    everything = _refs(doc, props.get("OCGs"))
    if config.get("BaseState") == "OFF":
        on = set(_refs(doc, config.get("ON")))
        return {ref: ref in on for ref in everything}
    off = set(_refs(doc, config.get("OFF")))
    return {ref: ref not in off for ref in everything}


def differs_from_file(doc: pymupdf.Document) -> bool:
    """Whether the view shows or hides any layer differently from the file's own settings."""
    defaults = file_defaults(doc)
    return any(layer.ocg in defaults and defaults[layer.ocg] != layer.shown
               for layer in layers(doc) if layer.switchable)


def reset_view(doc: pymupdf.Document) -> None:
    """Every layer shown or hidden again as the file sets it."""
    defaults = file_defaults(doc)
    for layer in layers(doc):
        if layer.switchable and layer.ocg in defaults and defaults[layer.ocg] != layer.shown:
            doc.set_layer_ui_config(layer.number, 0 if defaults[layer.ocg] else 2)


def save_as_default(doc: pymupdf.Document) -> int:
    """The layers' current visibility written into the file as its default (``/D /ON`` and
    ``/OFF``; the order, labels, locks, and rules stay as they are). Returns how many layers it
    covers. ``LayerError`` when the layers couldn't be matched to their objects."""
    listed = [layer for layer in layers(doc) if layer.kind != "label"]
    if not listed or any(layer.ocg is None for layer in listed):
        raise LayerError("PlanetPDF couldn't match this file's list of layers to the layers themselves, so it "
                         "can't save their visibility. The file is unchanged.")
    props = _properties(doc)
    config = _config(props, doc)
    on = set(_refs(doc, config.get("ON")))
    off = set(_refs(doc, config.get("OFF")))
    everything = _refs(doc, props.get("OCGs"))
    if config.get("BaseState") == "OFF":
        on_now = set(on)
    else:
        on_now = set(everything) - off
    for layer in listed:
        (on_now.add if layer.shown else on_now.discard)(layer.ocg)
    shown = [r for r in everything if r in on_now]
    hidden = [r for r in everything if r not in on_now]
    write = " ".join(f"{r.num} {r.gen} R" for r in shown)
    holder, prefix = _config_holder(doc)
    doc.xref_set_key(holder, prefix + "ON", f"[{write}]")
    doc.xref_set_key(holder, prefix + "OFF", "[" + " ".join(f"{r.num} {r.gen} R" for r in hidden) + "]")
    doc.xref_set_key(holder, prefix + "BaseState", "/ON")
    return len(listed)


def _config_holder(doc: pymupdf.Document) -> tuple[int, str]:
    """The object holding the default configuration's entries, and the key path to them there
    (PyMuPDF writes a path only within one object: ``OCProperties`` and ``D`` may each be one)."""
    catalog = doc.pdf_catalog()
    kind, value = doc.xref_get_key(catalog, "OCProperties")
    holder, prefix = (int(value.split()[0]), "") if kind == "xref" else (catalog, "OCProperties/")
    kind, value = doc.xref_get_key(holder, prefix + "D")
    return (int(value.split()[0]), "") if kind == "xref" else (holder, prefix + "D/")


__all__ = ["Layer", "LayerError", "apply_view", "differs_from_file", "file_defaults", "has_layers", "layers", "reset_view", "save_as_default",
           "set_shown", "string_bytes", "text_of", "view_state"]
