"""Hidden layers written in the ways the security review of 1.0.11 (finding 4) found Sanitize
misreading: escaped names, layers written in place, references of another generation, layers hidden
by usage rules, comments with their own layer, hidden pictures inside forms, and resources shared
by several pages. Each file is written by hand, so the PDF says exactly what the case needs."""

from __future__ import annotations

import pymupdf
import pytest

from planetpdf.core.redaction import ocg
from planetpdf.core.redaction.ocg import LayerError, Name, Ref, parse_object, remove_hidden_layers

RED, BLUE, GREEN = (255, 0, 0), (0, 0, 255), (0, 160, 0)
MIDDLE = (250, 392)  # (the middle of a picture drawn at 150, 300, 200 points square, on a Letter page)
LOW = (250, 632)  # (the same for one drawn at 150, 60)


class Pdf:
    """A PDF written object by object. Object 1 is the catalog, 2 the page tree, 3 a font, then
    whatever the case adds (any generation)."""

    def __init__(self):
        self.objects: list = [None, None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
        self.gens: dict[int, int] = {}
        self.pages: list[int] = []
        self.oc = ""

    def add(self, body, gen=0) -> int:
        self.objects.append(body)
        number = len(self.objects)
        if gen:
            self.gens[number] = gen
        return number

    def ref(self, number: int) -> str:
        return f"{number} {self.gens.get(number, 0)} R"

    def stream(self, dictionary: str, content, gen=0) -> int:
        content = content.encode("latin-1") if isinstance(content, str) else content
        return self.add(f"<< {dictionary} /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream", gen)

    def picture(self, marker: str, rgb, extra="") -> int:
        """An 8 x 8 picture of one color whose data starts with ``marker``."""
        marker += " " * (-len(marker) % 3)
        data = (marker.encode() + bytes(rgb) * 64)[:192]
        return self.stream("/Type /XObject /Subtype /Image /Width 8 /Height 8 /ColorSpace /DeviceRGB "
                           f"/BitsPerComponent 8 {extra}", data)

    def layers(self, extra_config="", l2_off=True, l2_gen=0) -> tuple[int, int]:
        """L1 (on) and L2 (off unless ``l2_off`` is False)."""
        l1 = self.add("<< /Type /OCG /Name (L1) >>")
        l2 = self.add("<< /Type /OCG /Name (L2) >>", gen=l2_gen)
        off = f"/OFF [{self.ref(l2)}]" if l2_off else ""
        self.oc = (f"/OCProperties << /OCGs [{self.ref(l1)} {self.ref(l2)}] /D << /ON [{self.ref(l1)}] {off} "
                   f"{extra_config} >> >>")
        return l1, l2

    def page(self, resources, content: str, extra="") -> int:
        """``resources``: the inside of a dictionary, or an object number for one of its own."""
        res = self.ref(resources) if isinstance(resources, int) else f"<< /Font << /F1 3 0 R >> {resources} >>"
        number = self.add(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources {res} "
                          f"/Contents {self.ref(self.stream('', content))} {extra} >>")
        self.pages.append(number)
        return number

    def open(self) -> pymupdf.Document:
        self.objects[0] = f"<< /Type /Catalog /Pages 2 0 R {self.oc} >>"
        self.objects[1] = (f"<< /Type /Pages /Kids [{' '.join(self.ref(p) for p in self.pages)}] "
                           f"/Count {len(self.pages)} >>")
        data = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for number, body in enumerate(self.objects, 1):
            offsets.append(len(data))
            body = body.encode("latin-1") if isinstance(body, str) else body
            data += f"{number} {self.gens.get(number, 0)} obj\n".encode() + body + b"\nendobj\n"
        start = len(data)
        data += f"xref\n0 {len(self.objects) + 1}\n0000000000 65535 f \n".encode()
        for number, offset in enumerate(offsets, 1):
            data += f"{offset:010d} {self.gens.get(number, 0):05d} n \n".encode()
        data += f"trailer\n<< /Size {len(self.objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()
        return pymupdf.open("pdf", bytes(data))


def title(words: str) -> str:
    return f"BT /F1 14 Tf 72 720 Td (VISIBLE {words}) Tj ET\n"


def draw(name: str, at=(150, 300)) -> str:
    return f"q 200 0 0 200 {at[0]} {at[1]} cm /{name} Do Q"


def marked(body: str, tag="/OC", properties="/MC1") -> str:
    return f"{tag} {properties} BDC\n{body}\nEMC"


def pixel(doc: pymupdf.Document, page: int, xy=MIDDLE):
    return doc[page].get_pixmap(dpi=72).pixel(*xy)


def sanitized(doc: pymupdf.Document) -> pymupdf.Document:
    """``doc`` after removing hidden layers, saved and opened again as a new file is."""
    remove_hidden_layers(doc)
    return pymupdf.open("pdf", doc.tobytes(garbage=4))


def holds(doc: pymupdf.Document, marker: str) -> bool:
    """Whether any object or stream of ``doc`` still holds ``marker`` (a picture's data)."""
    for xref in range(1, doc.xref_length()):
        if marker in doc.xref_object(xref):
            return True
        if doc.xref_is_stream(xref) and marker.encode() in (doc.xref_stream(xref) or b""):
            return True
    return False


def one_hidden_picture(*, tag="/OC", target=None, config="", l2_off=True, picture_extra=None, mark=True,
                       l2_gen=0) -> pymupdf.Document:
    """A red picture hidden by marked content (``target``: what /MC1 names, by default L2) or by
    its own /OC (``picture_extra``)."""
    pdf = Pdf()
    l1, l2 = pdf.layers(config, l2_off, l2_gen)
    names = target(pdf, l1, l2) if target else pdf.ref(l2)
    picture = pdf.picture("HIDDENIMG", RED, picture_extra(pdf, l1, l2) if picture_extra else "")
    body = marked(draw("Im1"), tag) if mark else draw("Im1")
    pdf.page(f"/Properties << /MC1 {names} >> /XObject << /Im1 {pdf.ref(picture)} >>", title("WORDS") + body)
    return pdf.open()


def assert_removed(doc: pymupdf.Document) -> None:
    assert pixel(doc, 0) == (255, 255, 255)  # (hidden to begin with)
    after = sanitized(doc)
    assert pixel(after, 0) == (255, 255, 255)
    assert not holds(after, "HIDDENIMG")
    assert not holds(after, "(L2)") and not holds(after, "(L1)")  # (the layers' names go too: review 2026-12-11)
    assert "VISIBLE" in after[0].get_text()


# --- reading objects -----------------------------------------------------------------------------


def test_objects_are_read_as_values():
    value = parse_object(b"<< /O#43 5 1 R /List [1 0 R /N#61me (a) <41>] /Nested << /K true >> /N null >>")
    assert value == {"OC": Ref(5, 1), "List": [Ref(1, 0), Name("Name"), b"(a)", b"<41>"],
                     "Nested": {"K": True}, "N": None}


# --- the review's cases --------------------------------------------------------------------------


def test_a_layer_tag_written_with_an_escape_is_read():
    """``/O#43`` is ``/OC``: the picture was drawn after Sanitize."""
    assert_removed(one_hidden_picture(tag="/O#43"))


def test_a_layer_written_in_place_on_the_picture_is_read():
    assert_removed(one_hidden_picture(mark=False, picture_extra=lambda p, l1, l2: f"/OC << /Type /OCMD /OCGs [{p.ref(l2)}] >>"))


def test_a_layer_written_in_place_in_the_content_is_read():
    pdf = Pdf()
    l1, l2 = pdf.layers()
    picture = pdf.picture("HIDDENIMG", RED)
    pdf.page(f"/XObject << /Im1 {pdf.ref(picture)} >>",
             title("WORDS") + f"/OC << /Type /OCMD /OCGs [{pdf.ref(l2)}] >> BDC {draw('Im1')} EMC")
    assert_removed(pdf.open())


def test_a_layer_of_generation_one_in_marked_content():
    assert_removed(one_hidden_picture(l2_gen=1))


def test_a_layer_of_generation_one_on_the_picture():
    assert_removed(one_hidden_picture(mark=False, l2_gen=1, picture_extra=lambda p, l1, l2: f"/OC {p.ref(l2)}"))


def test_a_layer_of_generation_one_through_a_membership_dictionary():
    assert_removed(one_hidden_picture(l2_gen=1, target=lambda p, l1, l2: p.ref(p.add(f"<< /Type /OCMD /OCGs [{p.ref(l2)}] >>"))))


def test_a_layer_named_with_two_generations_stops_sanitize():
    """MuPDF takes ``5 0 R`` and ``5 1 R`` as different objects; other viewers may not."""
    doc = one_hidden_picture(l2_gen=1, target=lambda p, l1, l2: f"{l2} 0 R")
    with pytest.raises(LayerError, match="two different ways"):
        remove_hidden_layers(doc)


def _usage_off(pdf: Pdf, l2: int, usage="/View << /ViewState /OFF >>") -> str:
    pdf.objects[l2 - 1] = f"<< /Type /OCG /Name (L2) /Usage << {usage} >> >>"
    return pdf.ref(l2)


def test_a_layer_hidden_for_viewing_by_its_usage_rules_is_removed():
    """On by default, off for viewing through /AS and /Usage: hidden in PlanetPDF and in Acrobat."""
    doc = one_hidden_picture(l2_off=False, config="/AS [<< /Event /View /Category [/View] /OCGs [5 0 R] >>]",
                             target=lambda p, l1, l2: _usage_off(p, l2))
    assert_removed(doc)


def test_a_layer_hidden_by_its_usage_alone_is_removed():
    """Without an /AS rule PlanetPDF (MuPDF) still hides it, so it goes."""
    assert_removed(one_hidden_picture(l2_off=False, target=lambda p, l1, l2: _usage_off(p, l2)))


def test_a_layer_hidden_only_at_some_zooms_stops_sanitize():
    doc = one_hidden_picture(l2_off=False, config="/AS [<< /Event /View /Category [/Zoom] /OCGs [5 0 R] >>]",
                             target=lambda p, l1, l2: _usage_off(p, l2, "/Zoom << /min 4 >>"))
    assert pixel(doc, 0) == RED  # (PlanetPDF shows it)
    with pytest.raises(LayerError, match="zoom"):
        remove_hidden_layers(doc)


def test_a_comment_with_its_own_layer_written_in_place_is_removed():
    """Comments kept: the square was drawn after Sanitize."""
    pdf = Pdf()
    l1, l2 = pdf.layers()
    look = pdf.stream("/Type /XObject /Subtype /Form /BBox [0 0 200 200]", "1 0 0 rg 0 0 200 200 re f")
    note = pdf.add(f"<< /Type /Annot /Subtype /Square /Rect [150 300 350 500] /F 4 /C [1 0 0] /IC [1 0 0] "
                   f"/Contents (HIDDENNOTE) /AP << /N {pdf.ref(look)} >> /OC << /Type /OCMD /OCGs [{pdf.ref(l2)}] >> >>")
    pdf.page("", title("WORDS"), f"/Annots [{pdf.ref(note)}]")
    doc = pdf.open()
    assert pixel(doc, 0) == (255, 255, 255)
    after = sanitized(doc)
    assert pixel(after, 0) == (255, 255, 255)
    assert not list(after[0].annots()) and not holds(after, "HIDDENNOTE")


def test_a_hidden_picture_inside_a_form_leaves_the_file():
    pdf = Pdf()
    l1, l2 = pdf.layers()
    picture = pdf.picture("HIDDENIMG", RED)
    form = pdf.stream(f"/Type /XObject /Subtype /Form /BBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> "
                      f"/Properties << /MC1 {pdf.ref(l2)} >> /XObject << /Im1 {pdf.ref(picture)} >> >>",
                      "BT /F1 12 Tf 72 690 Td (FORMWORDS) Tj ET\n" + marked(draw("Im1")))
    pdf.page(f"/XObject << /Fm1 {pdf.ref(form)} >>", title("WORDS") + "/Fm1 Do")
    after = sanitized(pdf.open())
    assert pixel(after, 0) == (255, 255, 255)
    assert not holds(after, "HIDDENIMG")
    assert "FORMWORDS" in after[0].get_text()


def test_pages_sharing_their_resources_keep_each_others_pictures():
    """Both visible pictures were deleted: each page dropped what only the other drew."""
    pdf = Pdf()
    l1, l2 = pdf.layers()
    red, blue, green = (pdf.picture("REDIMG", RED), pdf.picture("BLUEIMG", BLUE), pdf.picture("GREENIMG", GREEN))
    shared = pdf.add(f"<< /Font << /F1 3 0 R >> /Properties << /MC1 {pdf.ref(l2)} >> "
                     f"/XObject << /Im1 {pdf.ref(red)} /Im2 {pdf.ref(blue)} /Im3 {pdf.ref(green)} >> >>")
    pdf.page(shared, title("ONE") + draw("Im1"))
    pdf.page(shared, title("TWO") + draw("Im2") + "\n" + marked(draw("Im3", (150, 60))))
    after = sanitized(pdf.open())
    assert pixel(after, 0) == RED and pixel(after, 1) == BLUE
    assert pixel(after, 1, LOW) == (255, 255, 255)
    assert holds(after, "REDIMG") and holds(after, "BLUEIMG") and not holds(after, "GREENIMG")


def test_a_hidden_block_left_open_is_removed_to_the_end():
    pdf = Pdf()
    l1, l2 = pdf.layers()
    picture = pdf.picture("HIDDENIMG", RED)
    pdf.page(f"/Properties << /MC1 {pdf.ref(l2)} >> /XObject << /Im1 {pdf.ref(picture)} >>",
             title("WORDS") + "/OC /MC1 BDC\n" + draw("Im1"))
    assert_removed(pdf.open())


# --- visibility rules (/VE) ----------------------------------------------------------------------


def _rule_case(rule: str) -> pymupdf.Document:
    def target(pdf, l1, l2):
        text = rule.format(on=pdf.ref(l1), off=pdf.ref(l2))
        return pdf.ref(pdf.add(f"<< /Type /OCMD /OCGs [{pdf.ref(l1)} {pdf.ref(l2)}] /VE {text} >>"))
    return one_hidden_picture(target=target)


@pytest.mark.parametrize("rule", ["[/And {on} {off}]", "[/Not {on}]", "[/And {on} [/Not [/Or {on} {off}]]]"])
def test_a_rule_that_hides_what_planetpdf_shows_stops_sanitize(rule):
    """PlanetPDF (MuPDF) doesn't evaluate /VE rules, so it shows the picture; Acrobat hides it.
    Removing it would delete what the user sees, keeping it would show it in Acrobat: stop
    (security review of 1.0.11, the /VE case; 1.0.9 finding 7)."""
    doc = _rule_case(rule)
    assert pixel(doc, 0) == RED
    with pytest.raises(LayerError, match="other PDF viewers"):
        remove_hidden_layers(doc)


def test_a_rule_that_shows_the_content_keeps_it():
    doc = _rule_case("[/Or {on} {off}]")
    after = sanitized(doc)
    assert pixel(after, 0) == RED and holds(after, "HIDDENIMG")


def test_a_rule_that_cant_be_read_stops_sanitize():
    with pytest.raises(LayerError, match="can't be read"):
        remove_hidden_layers(_rule_case("[/Xor {on} {off}]"))


def test_what_planetpdf_hides_is_still_counted_hidden(monkeypatch):
    """The safety net: if a layer were misread as shown, the hidden picture would appear, and
    Sanitize stops instead."""
    monkeypatch.setattr(ocg.Layers, "hidden", lambda self, value: False)
    with pytest.raises(LayerError, match="hidden picture on page 1"):
        remove_hidden_layers(one_hidden_picture())


def test_layer_names_and_group_labels_in_separate_objects_leave_the_file():
    """Review 2026-12-11: after Sanitize a hidden layer's object stayed with its name
    ("<</Type/OCG/Name(L2 off)>>"), which can say what was hidden."""
    pdf = Pdf()
    l1 = pdf.add("<< /Type /OCG /Name (Public) >>")
    l2 = pdf.add("<< /Type /OCG /Name (Salaries 2026) /Usage << /CreatorInfo << /Creator (HR) >> >> >>")
    order = pdf.add(f"[ (Finance group) {pdf.ref(l1)} {pdf.ref(l2)} ]")
    config = pdf.add(f"<< /Name (Default view) /ON [{pdf.ref(l1)}] /OFF [{pdf.ref(l2)}] /Order {pdf.ref(order)} >>")
    props = pdf.add(f"<< /OCGs [{pdf.ref(l1)} {pdf.ref(l2)}] /D {pdf.ref(config)} >>")
    pdf.oc = f"/OCProperties {pdf.ref(props)}"
    picture = pdf.picture("HIDDENIMG", RED)
    pdf.page(f"/Properties << /MC1 {pdf.ref(l2)} /MC2 {pdf.ref(l1)} >> /XObject << /Im1 {pdf.ref(picture)} >>",
             title("WORDS") + marked("BT /F1 12 Tf 72 600 Td (SHOWN) Tj ET", properties="/MC2") + marked(draw("Im1")))
    after = sanitized(pdf.open())
    for gone in ("HIDDENIMG", "Salaries", "Finance group", "Default view", "(Public)", "(HR)"):
        assert not holds(after, gone), gone
    assert "SHOWN" in after[0].get_text() and "VISIBLE" in after[0].get_text()
