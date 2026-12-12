"""PlanetPDF's sandboxed reader (docs/SANDBOX-PLAN.md, Phase 0): a process that reads untrusted
PDFs for PlanetPDF and can do nothing else.

Started by `core/sandbox.start_reader` as ``planetpdf-reader --reader`` (built) or
``python -I -c …`` (from source), never by a user. It talks only over its standard input and output
(`core/reader_protocol`): it is given a document's bytes, never a path, and answers with numbers,
text, and pixels. No Qt.

The lock: on Windows PlanetPDF starts it inside an AppContainer with no capabilities and a Job
object (`core/windows_sandbox`); on Linux and the Mac it locks itself (`core/linux_sandbox`,
`core/mac_sandbox`) after loading its libraries and before reading a single byte of input.
"""

from __future__ import annotations

import os
import sys

FLAG = "--reader"
# What the reader opens (MuPDF's names): PDFs, and what Combine Files turns into PDF pages
FILETYPES = ("pdf", "xps", "oxps", "epub", "cbz", "fb2", "svg", "png", "jpg", "jpeg", "gif", "bmp", "tif",
             "tiff", "jxr", "jp2", "jpx", "pnm", "pam", "psd", "txt")
# Phase 1 draws each page this big (its longest side, pixels): enough to decode every picture and
# load every font, small enough to stay quick
CHECK_SIZE = 300
UNLOCKED = "--unlocked"  # (only PlanetPDF passes it, when the lock can't be had or isn't wanted)


def _pipes():
    """(input, output) as binary streams. Anything a library prints goes to standard error, so it
    can't corrupt the frames on standard output (PyMuPDF prints notices)."""
    data_in = os.fdopen(os.dup(0), "rb", buffering=0)
    data_out = os.fdopen(os.dup(1), "wb", buffering=0)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return data_in, data_out


def _lock() -> dict:
    """Lock this process (Linux, the Mac) or report the lock it was started in (Windows)."""
    try:
        if sys.platform == "win32":
            from planetpdf.core.windows_sandbox import own_lock

            return own_lock()
        if sys.platform == "darwin":
            from planetpdf.core.mac_sandbox import lock_self
        else:
            from planetpdf.core.linux_sandbox import lock_self
        return lock_self()
    except Exception as error:  # (reported; PlanetPDF decides whether an unlocked reader may be used)
        return {"locked": False, "how": "", "reason": f"{type(error).__name__}: {error}"}


class Reader:
    def __init__(self, lock: dict):
        import pymupdf

        self.pymupdf = pymupdf
        self.lock = lock
        self.doc = None

    # -- requests -------------------------------------------------------------------------------
    def hello(self, header, body):
        from planetpdf import __version__
        from planetpdf.core.reader_protocol import PROTOCOL

        return {"protocol": PROTOCOL, "version": __version__, "pid": os.getpid(), "lock": self.lock}, b""

    def open(self, header, body):
        if self.doc is not None:
            self.doc.close()
            self.doc = None
        kind = str(header.get("filetype") or "pdf")
        if kind not in FILETYPES:
            raise ValueError(f"the reader doesn't read {kind!r} files")
        try:
            doc = self.pymupdf.open(stream=body, filetype=kind)
        except Exception as error:
            # (PyMuPDF says only "Failed to open stream"; MuPDF's own reason is the cause, such as
            # "unknown encryption handler: 'Adobe.PubSec'", which tells PlanetPDF the file is
            # certificate-encrypted)
            cause = error.__cause__ or error.__context__
            raise ValueError(f"{error} ({cause})" if cause is not None and str(cause) else str(error)) from None
        if doc.needs_pass:
            if not doc.authenticate(str(header.get("password") or "")):
                doc.close()
                return {"needs_password": True}, b""
        self.doc = doc
        return {"pages": doc.page_count, "needs_password": False}, b""

    def _page(self, header):
        if self.doc is None:
            raise ValueError("no document is open")
        number = int(header["page"])
        if not 0 <= number < self.doc.page_count:
            raise ValueError(f"no page {number + 1}")
        return self.doc[number]

    def render(self, header, body):
        from planetpdf.core.reader_protocol import MAX_RENDER_PIXELS

        page = self._page(header)
        scale = float(header.get("scale", 1.0))
        rect = page.rect
        if not 0 < scale or rect.width * rect.height * scale * scale > MAX_RENDER_PIXELS:
            raise ValueError("that page would be too big to draw at this size")
        pix = page.get_pixmap(matrix=self.pymupdf.Matrix(scale, scale), alpha=False,
                              colorspace=self.pymupdf.csRGB)
        samples = pix.samples
        if pix.stride != pix.width * 3:  # (always packed for RGB without alpha; checked, never assumed)
            samples = b"".join(samples[y * pix.stride:y * pix.stride + pix.width * 3] for y in range(pix.height))
        return {"width": pix.width, "height": pix.height}, samples

    def check_document(self, header, body):
        """Phase 1's check, document part: everything PlanetPDF reads from a document as a whole when it
        opens it (every object, the outline, the metadata, attachments, layers, form fields)."""
        if self.doc is None:
            raise ValueError("no document is open")
        doc = self.doc
        objects = doc.xref_length() if doc.is_pdf else 0
        for xref in range(1, objects):
            doc.xref_object(xref, compressed=True)
        doc.get_toc(simple=False)
        doc.metadata
        if doc.is_pdf:
            doc.embfile_names()
            doc.layer_ui_configs()
            doc.get_page_labels()
            doc.is_form_pdf
        return {"objects": objects, "repaired": bool(getattr(doc, "is_repaired", False))}, b""

    def check_page(self, header, body):
        """Phase 1's check, page part: the page drawn small (its pictures decoded, its fonts loaded,
        its comments and fields drawn) and its text, links, comments, and fields read."""
        page = self._page(header)
        rect = page.rect
        longest = max(rect.width, rect.height, 1)
        page.get_pixmap(matrix=self.pymupdf.Matrix(CHECK_SIZE / longest, CHECK_SIZE / longest), alpha=False)
        page.get_text("rawdict")
        page.get_links()
        for annot in page.annots():
            annot.info
        for widget in page.widgets():
            widget.field_value
        return {}, b""

    def text(self, header, body):
        return {"text": self._page(header).get_text()}, b""

    def probe(self, header, body):
        """Test-only (the self-test, the tests): try what the lock must stop, and say what happened.
        Harmless when the lock works; when it doesn't, PlanetPDF refuses to call the reader protected."""
        results = {}

        def attempt(name, action):
            try:
                action()
                results[name] = "allowed"
            except Exception as error:
                results[name] = f"blocked ({type(error).__name__})"

        if header.get("path"):
            attempt("read_file", lambda: open(header["path"], "rb").read(1))
        if header.get("folder"):
            def write():
                target = os.path.join(header["folder"], f"planetpdf-reader-probe-{os.getpid()}.txt")
                with open(target, "wb") as handle:
                    handle.write(b"x")
                os.remove(target)
            attempt("write_file", write)
        if header.get("port"):
            def connect():
                import socket

                with socket.create_connection(("127.0.0.1", int(header["port"])), timeout=3):
                    pass
            attempt("connect", connect)
        if header.get("program"):
            def start():
                import subprocess

                subprocess.run([header["program"]] + list(header.get("arguments", [])), timeout=10,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            attempt("start_program", start)
        return {"results": results}, b""

    def crash(self, header, body):
        """Test-only: crash the way a memory bug would, to check that PlanetPDF survives it."""
        import faulthandler

        faulthandler.disable()
        faulthandler._read_null()  # (a real read of address 0 in C: ctypes would turn it into an exception)
        return {}, b""

    HANDLERS = ("hello", "open", "check_document", "check_page", "render", "text", "probe", "crash")


def main() -> int:
    data_in, data_out = _pipes()
    # Load everything a request can need before the lock: afterwards the reader may not be able
    # to read its own program folder (Linux, the Mac) and must never need the network.
    import faulthandler  # noqa: F401 (crash)
    import json  # noqa: F401 (the frames)
    import socket  # noqa: F401 (probe)
    import subprocess  # noqa: F401 (probe)

    import pymupdf  # noqa: F401 (the reading itself)

    from planetpdf import __version__  # noqa: F401 (hello)
    from planetpdf.core.reader_protocol import MAX_DOCUMENT, MAX_HEADER, ProtocolError, read_frame, write_frame

    pymupdf.open().close()  # (MuPDF's first document loads its own parts)
    unlocked = {"locked": False, "how": "", "reason": "started without the lock"}
    reader = Reader(unlocked if UNLOCKED in sys.argv else _lock())
    while True:
        try:
            header, body = read_frame(data_in, MAX_HEADER, MAX_DOCUMENT)
        except EOFError:
            return 0
        except ProtocolError:
            return 2
        op = header.get("op")
        if op == "quit":
            return 0
        if op not in Reader.HANDLERS:
            write_frame(data_out, {"error": f"unknown request {op!r}"})
            continue
        try:
            reply, out = getattr(reader, op)(header, body)
        except Exception as error:
            reply, out = {"error": f"{type(error).__name__}: {error}"}, b""
        write_frame(data_out, reply, out)
