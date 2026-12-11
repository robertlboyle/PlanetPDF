"""The sandboxed reader (docs/SANDBOX-PLAN.md, Phase 0): the messages, the reader's requests, the
lock on this system, and that PlanetPDF survives a reader that crashes, lies, or hangs."""

from __future__ import annotations

import io
import subprocess
import sys
import textwrap
import time

import pymupdf
import pytest

from planetpdf.core import reader_protocol as P
from planetpdf.core import sandbox

WINDOWS = sys.platform == "win32"


def _pdf(text: str = "Hello reader", pages: int = 1) -> bytes:
    doc = pymupdf.open()
    for n in range(pages):
        doc.new_page(width=612, height=792).insert_text((72, 72), f"{text} {n + 1}")
    return doc.tobytes()


# -- the messages ---------------------------------------------------------------------------------
def test_frames_round_trip():
    stream = io.BytesIO()
    P.write_frame(stream, {"op": "render", "page": 2}, b"\x00\x01\x02")
    P.write_frame(stream, {"op": "quit"})
    stream.seek(0)
    assert P.read_frame(stream) == ({"op": "render", "page": 2}, b"\x00\x01\x02")
    assert P.read_frame(stream) == ({"op": "quit"}, b"")
    with pytest.raises(EOFError):
        P.read_frame(stream)


@pytest.mark.parametrize("raw, problem", [
    (P.PREFIX.pack(P.MAX_HEADER + 1, 0), "too big"),
    (P.PREFIX.pack(10, P.MAX_BODY + 1), "too big"),
    (P.PREFIX.pack(5, 0) + b"[1,2]", "object"),
    (P.PREFIX.pack(5, 0) + b"nope!", "JSON"),
    (P.PREFIX.pack(20, 0) + b"{}", "cut off"),
])
def test_malformed_frames_are_refused(raw, problem):
    with pytest.raises(P.ProtocolError, match=problem):
        P.read_frame(io.BytesIO(raw))


# -- an unlocked reader: the requests themselves ------------------------------------------------------
@pytest.fixture(scope="module")
def unlocked():
    with sandbox.start_reader(lock=False) as reader:
        yield reader


def test_reader_reads_and_draws(unlocked):
    assert not unlocked.locked and unlocked.reason == "not asked for"
    assert unlocked.open_document(_pdf(pages=3)) == 3
    assert "Hello reader 2" in unlocked.text(1)
    width, height, pixels = unlocked.render(0, 0.5)
    assert (width, height) == (306, 396) and len(pixels) == width * height * 3
    assert pixels[:3] == b"\xff\xff\xff"  # (white paper in the corner)


def test_ordinary_errors_keep_the_reader(unlocked):
    unlocked.open_document(_pdf())
    with pytest.raises(sandbox.ReaderError, match="no page 5"):
        unlocked.text(4)
    with pytest.raises(sandbox.ReaderError):
        unlocked.open_document(b"not a pdf at all")
    with pytest.raises(sandbox.ReaderError, match="too big"):
        unlocked.open_document(_pdf()) and unlocked.render(0, 1000.0)
    assert unlocked.open_document(_pdf()) == 1  # (still there, still answering)


def test_password_documents(unlocked):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "secret")
    data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="owner")
    with pytest.raises(sandbox.ReaderError, match="password"):
        unlocked.open_document(data)
    assert unlocked.open_document(data, password="pw") == 1


# -- the lock on this system --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def locked():
    reader = sandbox.start_reader()
    if not reader.locked and WINDOWS and "AppContainer" in reader.reason:
        reader.close()
        pytest.fail("The reader couldn't start in its AppContainer from source: run "
                    f"scripts\\sandbox_dev_access.py once on this computer ({reader.reason})")
    yield reader
    reader.close()


def test_the_reader_is_locked(locked):
    assert locked.locked, locked.reason
    assert locked.how
    assert locked.open_document(_pdf()) == 1 and "Hello reader" in locked.text(0)
    results = sandbox.prove_locked(locked)
    assert set(results) == {"read_file", "write_file", "connect", "start_program"}
    assert all(value.startswith("blocked") for value in results.values()), results


def test_a_crash_is_a_message_not_a_crash():
    reader = sandbox.start_reader()
    reader.open_document(_pdf())
    with pytest.raises(sandbox.ReaderFailed) as caught:
        reader.request("crash", timeout=30)
    text = str(caught.value)
    assert ("access violation" in text) if WINDOWS else ("SIGSEGV" in text or "stopped" in text), text
    with pytest.raises(sandbox.ReaderFailed, match="already been stopped"):
        reader.text(0)
    with sandbox.start_reader() as again:  # (and PlanetPDF can start another)
        assert again.open_document(_pdf()) == 1


# -- a reader that lies or hangs (a stand-in program speaking the protocol) ---------------------------
def _fake(body: str):
    """A reader stand-in: reads one frame, then runs ``body`` (with write_frame, out available)."""
    code = textwrap.dedent(f"""
        import os, sys, time
        sys.path.insert(0, {str(sandbox.Path(sandbox.__file__).resolve().parents[2])!r})
        from planetpdf.core.reader_protocol import read_frame, write_frame
        inp, out = os.fdopen(0, "rb", buffering=0), os.fdopen(1, "wb", buffering=0)
        read_frame(inp)
    """) + textwrap.dedent(body)
    process = sandbox._Process([sys.executable, "-c", code], dict(__import__("os").environ), sandbox.Path.cwd())
    return sandbox.Reader(process, False, "", "test stand-in")


@pytest.mark.parametrize("body, problem", [
    ('write_frame(out, {"width": 10, "height": 10}, b"x" * 299)', "doesn't match its size"),
    ('write_frame(out, {"width": 100000, "height": 100000}, b"")', "doesn't match its size"),
    ('out.write(b"\\xff\\xff\\xff\\xff\\x00\\x00\\x00\\x00"); out.flush(); time.sleep(5)', "malformed"),
    ('sys.exit(0)', "stopped"),
])
def test_bad_answers_end_the_reader(body, problem):
    reader = _fake(body)
    started = time.monotonic()
    with pytest.raises(sandbox.ReaderFailed, match=problem):
        reader.render(0, 1.0, timeout=20)
    assert time.monotonic() - started < 15
    assert reader.process.wait(5) is not None  # (ended, not left running)


def test_a_reader_that_never_answers_is_ended():
    reader = _fake("time.sleep(60)")
    with pytest.raises(sandbox.ReaderFailed, match="didn't answer within 1 seconds"):
        reader.request("hello", timeout=1)
    assert reader.process.wait(5) is not None


@pytest.mark.skipif(not WINDOWS, reason="the Job object is Windows'")
def test_the_reader_ends_with_planetpdf():
    """A reader never outlives PlanetPDF: the job kills it when PlanetPDF's process goes."""
    import ctypes

    script = ("import sys, time; from planetpdf.core import sandbox; r = sandbox.start_reader(); "
              "print(r.pid, r.locked, flush=True); time.sleep(60)")
    parent = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    try:
        pid, was_locked = parent.stdout.readline().split()
        assert was_locked == "True"
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
        assert handle
        parent.kill()
        assert kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 10_000) == 0  # (it ended)
        kernel32.CloseHandle(ctypes.c_void_p(handle))
    finally:
        parent.kill()
