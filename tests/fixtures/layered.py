"""A PDF with layers for the Layers tests: A (shown), a "Group" heading holding B (hidden) and C
(shown, locked), and a layer whose name carries markup."""

from __future__ import annotations

from pathlib import Path

import pymupdf


def layered_pdf(path: Path, *, indirect: bool = False) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=300)
    names = ("A", "B", "C", "<b>Bold</b> & co")
    refs = [doc.add_ocg(name, on=True) for name in names]
    for i, (name, xref) in enumerate(zip(("ALPHA", "BRAVO", "CHARLIE", "DELTA"), refs)):
        page.insert_text((30, 40 + 40 * i), name, fontsize=14, oc=xref)
    a, b, c, d = refs
    config = (f"<</ON[{a} 0 R {c} 0 R {d} 0 R]/OFF[{b} 0 R]/Order[{a} 0 R[(Group){b} 0 R {c} 0 R]{d} 0 R]"
              f"/Locked[{c} 0 R]>>")
    catalog = doc.pdf_catalog()
    ocgs = f"[{a} 0 R {b} 0 R {c} 0 R {d} 0 R]"
    if indirect:
        dx = doc.get_new_xref()
        doc.update_object(dx, config)
        px = doc.get_new_xref()
        doc.update_object(px, f"<</OCGs{ocgs}/D {dx} 0 R>>")
        doc.xref_set_key(catalog, "OCProperties", f"{px} 0 R")
    else:
        doc.xref_set_key(catalog, "OCProperties", f"<</OCGs{ocgs}/D{config}>>")
    doc.save(path)
    doc.close()
    return path
