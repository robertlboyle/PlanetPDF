"""The messages between PlanetPDF and its sandboxed reader (docs/SANDBOX-PLAN.md, Phase 0).

One frame = an 8-byte prefix (two little-endian unsigned 32-bit numbers: the JSON header's length,
then the body's length), the header (UTF-8 JSON, always an object), and the body (raw bytes: a
document going in, pixels coming out). Nothing is ever pickled or evaluated: a reader that has
been taken over can only send numbers, text, and bytes, and PlanetPDF checks their sizes and shapes
before using them (`core/sandbox.py`). No Qt (core rule).
"""

from __future__ import annotations

import json
import struct
from typing import BinaryIO

PREFIX = struct.Struct("<II")
# What PlanetPDF accepts from the reader. A rendered page is capped by MAX_RENDER_PIXELS (core/render
# keeps pages under it too); anything bigger means the reader is misbehaving.
MAX_HEADER = 1 << 20                     # 1 MB of JSON
MAX_RENDER_PIXELS = 100_000_000          # 100 megapixels (e.g. 10,000 x 10,000)
MAX_BODY = MAX_RENDER_PIXELS * 3         # RGB
# What the reader accepts from PlanetPDF (a document's bytes)
MAX_DOCUMENT = 2 << 30                   # 2 GB: larger than any PDF PlanetPDF can hold in memory anyway
PROTOCOL = 1


class ProtocolError(Exception):
    """A frame that breaks the rules: too big, not JSON, not an object, or cut off."""


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    chunks, left = [], size
    while left:
        chunk = stream.read(left)
        if not chunk:
            raise EOFError("the other side closed the pipe")
        chunks.append(chunk)
        left -= len(chunk)
    return b"".join(chunks)


def write_frame(stream: BinaryIO, header: dict, body: bytes = b"") -> None:
    data = json.dumps(header, separators=(",", ":")).encode("utf-8")
    stream.write(PREFIX.pack(len(data), len(body)) + data)
    if body:
        stream.write(body)
    stream.flush()


def read_frame(stream: BinaryIO, max_header: int = MAX_HEADER, max_body: int = MAX_BODY) -> tuple[dict, bytes]:
    """(header, body). EOFError when the pipe closed between frames; ProtocolError for anything
    malformed (the caller then stops talking to that process)."""
    first = stream.read(PREFIX.size)
    if not first:
        raise EOFError("the other side closed the pipe")
    if len(first) < PREFIX.size:
        first += _read_exact(stream, PREFIX.size - len(first))
    header_size, body_size = PREFIX.unpack(first)
    if header_size > max_header or body_size > max_body:
        raise ProtocolError(f"frame too big ({header_size:,} + {body_size:,} bytes)")
    try:
        raw = _read_exact(stream, header_size)
        body = _read_exact(stream, body_size) if body_size else b""
    except EOFError as error:
        raise ProtocolError("frame cut off") from error
    try:
        header = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise ProtocolError("header isn't JSON") from error
    if not isinstance(header, dict):
        raise ProtocolError("header isn't a JSON object")
    return header, body
