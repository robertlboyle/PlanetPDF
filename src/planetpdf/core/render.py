"""Page rendering to raw RGB bytes. The UI wraps the result in a QImage."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass

import pymupdf

from planetpdf.core.document import PdfSession

# Guard against absurd allocations at extreme zoom levels on huge pages.
MAX_RENDER_PIXELS = 40_000_000


def _unsigned_signature_fields(page: pymupdf.Page) -> list[int]:
    """The xrefs of the field dictionaries holding ``/FT /Sig`` for the page's signature widgets
    that hold no signature (``/V`` empty)."""
    doc = page.parent
    found: list[int] = []
    for annot in page.widgets(types=[pymupdf.PDF_WIDGET_TYPE_SIGNATURE]):
        xref, seen = annot.xref, set()
        while xref and xref not in seen:  # (the widget, then its parent fields: /FT and /V are inherited)
            seen.add(xref)
            kind, value = doc.xref_get_key(xref, "V")
            if kind not in ("null", "none") and value not in ("", "null"):
                break  # (signed: MuPDF draws it as it is)
            if doc.xref_get_key(xref, "FT") == ("name", "/Sig"):
                found.append(xref)
                break
            kind, parent = doc.xref_get_key(xref, "Parent")
            xref = int(parent.split()[0]) if kind == "xref" else 0
    return found


@contextmanager
def stored_signature_looks(page: pymupdf.Page):
    """While drawing ``page``: unsigned signature fields show their own stored appearance, as in
    Acrobat and every other viewer. MuPDF instead draws a red "SIGN" tag over them, whatever the
    appearance holds (and that tag sat over a signature drawn on the page itself, e.g. by Apple's
    Markup). Their ``/FT /Sig`` is set aside for the drawing only and always put back: the
    document is never changed."""
    held = _unsigned_signature_fields(page)
    doc = page.parent
    for xref in held:
        doc.xref_set_key(xref, "FT", "/Btn")  # (a push button: drawn just as its stored look)
    try:
        yield
    finally:
        for xref in held:
            doc.xref_set_key(xref, "FT", "/Sig")


def pixmap(page: pymupdf.Page, **options) -> pymupdf.Pixmap:
    """``page.get_pixmap(**options)`` with annotations drawn as other viewers draw them
    (``stored_signature_looks``)."""
    if not options.get("annots", True):
        return page.get_pixmap(**options)
    with stored_signature_looks(page):
        return page.get_pixmap(**options)


@dataclass(frozen=True)
class RenderedPage:
    width: int
    height: int
    stride: int
    samples: bytes  # RGB888, ``stride`` bytes per row


def render_page(session: PdfSession, index: int, scale: float) -> RenderedPage:
    """Render page ``index`` at ``scale`` pixels per PDF point (annotations included)."""
    page = session.doc[index]
    rect = page.rect
    pixels = rect.width * rect.height * scale * scale
    if pixels > MAX_RENDER_PIXELS:
        scale *= (MAX_RENDER_PIXELS / pixels) ** 0.5
    pix = pixmap(page, matrix=pymupdf.Matrix(scale, scale), alpha=False, annots=True)
    return RenderedPage(pix.width, pix.height, pix.stride, pix.samples)


def render_area(session: PdfSession, index: int, area: tuple[float, float, float, float], scale: float) -> RenderedPage:
    """Render only ``area`` (x0, y0, x1, y1 in points, as the page is displayed) of page
    ``index`` at ``scale``: the Loupe Tool's sharp close-up."""
    page = session.doc[index]
    clip = pymupdf.Rect(area) & page.rect
    if clip.is_empty:
        clip = pymupdf.Rect(page.rect.x0, page.rect.y0, page.rect.x0 + 1, page.rect.y0 + 1)
    pixels = clip.width * clip.height * scale * scale
    if pixels > MAX_RENDER_PIXELS:
        scale *= (MAX_RENDER_PIXELS / pixels) ** 0.5
    pix = pixmap(page, matrix=pymupdf.Matrix(scale, scale), clip=clip, alpha=False, annots=True)
    return RenderedPage(pix.width, pix.height, pix.stride, pix.samples)


def content_bounds(session: PdfSession, index: int) -> tuple[float, float, float, float] | None:
    """Where page ``index`` has anything drawn (points, as displayed), for Fit Visible:
    the page's margins left out. None for a blank page."""
    from PIL import Image

    page = session.doc[index]
    scale = 0.5  # (1/144 in per pixel is plenty for fitting)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False, annots=True)
    image = Image.frombytes("L", (pix.width, pix.height), pix.samples, "raw", "L", pix.stride)
    box = image.point(lambda v: 255 if v < 245 else 0).getbbox()
    if box is None:
        return None
    x0, y0, x1, y1 = box
    r = page.rect
    return (r.x0 + x0 / scale, r.y0 + y0 / scale, r.x0 + x1 / scale, r.y0 + y1 / scale)
