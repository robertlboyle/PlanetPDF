"""Office files are turned into PDFs from a copy that can't reach the network (security review
2026-11-25: a .docx naming a template on a server made Word, driven by PlanetPDF, fetch it and
sign in to that server; Word itself would have opened the downloaded file in Protected View).

- Word, Excel, and PowerPoint files in the Office Open XML formats (.docx, .xlsx, .pptx and their
  kin) are copied with every link to an outside file pointed at a place that doesn't exist on this
  computer: attached templates, linked pictures, linked objects, external data. Hyperlinks stay:
  nothing opens them while converting.
  Each relationship part is read as XML (security review 2026-11-27, finding 5: a pattern missed
  ``TargetMode = "External"``, an entity in the value, and a part written in UTF-16), and any
  relationship that names a place outside the file is pointed nowhere, whatever its TargetMode
  says; a part that can't be read as XML is refused.
- RTF files are cleaned the same way: their attached template (``\\*\\template``), field
  instructions (``\\*\\fldinst``: INCLUDEPICTURE, INCLUDETEXT, LINK…; a field keeps only its shown
  result), shapes' linked pictures, and objects are taken out of the copy.
  An RTF object keeps only the picture of what it showed (``\\result``): an object can make Word
  start the program behind it. What is kept is cleaned the same way, however deep (security review
  of 1.0.11, finding 3: an INCLUDEPICTURE field inside an object's result reached Word).
- Data connections that refresh when a workbook opens (under any part name), a document's mail
  merge (its data source is queried when it opens), and links that start another program (DDE,
  OLE) make PlanetPDF refuse the file: they are found by reading every XML part as XML.
- So does a workbook formula, name, or rule that fetches from elsewhere or starts something when
  Excel calculates it (WEBSERVICE, RTD, IMAGE, STOCKHISTORY, DDE, a workbook named by its path…),
  or a linked data type (security review of 1.0.11, finding 3: Excel fetched a WEBSERVICE
  formula's address). Refused rather than replaced by the value Excel saved: rewriting the sheets
  risks Excel's "found a problem with some content" question, which would stop the conversion.
  **Except data from the internet** (refused by default on a terminal server or a computer joined
  to a domain; elsewhere asked about, with a warning): stock prices (STOCKHISTORY), linked
  data types (Stocks, Geography), Microsoft's online functions (TRANSLATE, DETECTLANGUAGE, PY,
  COPILOT), and WEBSERVICE / IMAGE (``ONLINE_FUNCTIONS``) are collected as ``OnlineData``. A file
  with only those is refused on a shared or managed computer (``core/managed.py``) and asked about
  elsewhere (``OnlineDataQuestion``; converted with ``allow_online=True`` after a yes); an
  administrator's policy ``office_online_data`` decides when it sets one (``online_rule``). What
  runs a program or reaches the office network (RTD, CALL, DDE, cube functions, a workbook named by
  its path, refreshing connections) is refused everywhere.
- A part bigger than PlanetPDF will check (``MAX_XML_PART``…), or one that grows more than 100 times
  when unpacked, is refused before it is read (security review of 1.0.11: a 1.5 GB settings part
  took 3.2 GB of memory). XML parts are parsed a piece at a time; other parts are copied, never held.
- The older binary formats (.doc and .xls) are turned into the newer ones first by Office's own
  file converters (``wordconv.exe``, ``excelcnv.exe``: they translate the format, without opening
  the file in Word or Excel), then cleaned as above; Word or Excel only ever opens the clean copy.
  Before that, a file that holds a server path or a field that fetches from elsewhere is refused.
  Where the converters aren't there (the Mac, an Office without them), these formats are refused.
- A CSV file becomes a workbook made by PlanetPDF, every cell a value exactly as written (a CSV's
  formulas, such as WEBSERVICE or DDE, never reach Excel; 00123 and long numbers stay as written).
- Everything else that can't be cleaned (.ppt, OpenDocument, WordPerfect) is refused, and so is any
  older-format file that came from the internet or an e-mail (Windows' "mark of the web", the
  Mac's quarantine flag): PlanetPDF says how to convert it safely (open it in Office, save it in
  the newer format, convert that). Not converting is preferred over a security risk.

Pure Python (no Qt).
"""

from __future__ import annotations

import re
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

from planetpdf.core.document import PdfError

OOXML = {".docx", ".docm", ".dotx", ".dotm", ".xlsx", ".xlsm", ".xltx", ".xltm",
         ".pptx", ".pptm", ".potx", ".potm", ".ppsx", ".ppsm"}
NEWER = {".doc": ".docx", ".rtf": ".docx", ".wpd": ".docx", ".odt": ".docx", ".xls": ".xlsx", ".ods": ".xlsx",
         ".csv": ".xlsx", ".ppt": ".pptx", ".odp": ".pptx"}
REMOVED_TARGET = "file:///C:/PlanetPDF-removed-link" if sys.platform == "win32" else "file:///PlanetPDF-removed-link"
RELATIONSHIPS = "http://schemas.openxmlformats.org/package/2006/relationships"
_OUTSIDE = re.compile(r"^\s*([a-z][a-z0-9+.-]*:|\\\\|//)", re.IGNORECASE)  # (a scheme, a share, a server)


class OfficeRefused(PdfError):
    """An Office file PlanetPDF won't hand to Office (it could reach the network)."""


class OnlineDataQuestion(OfficeRefused):
    """A workbook that only fetches data from the internet, on a computer where the user is asked
    first: converted with ``allow_online=True`` once they say yes. A caller that doesn't ask
    treats it as refused (it is an ``OfficeRefused``)."""

    def __init__(self, source: Path, found: OnlineData) -> None:
        self.source = Path(source)
        self.found = found
        super().__init__(f"{self.source.name} needs your OK before it's converted: {found.summary()}.")


CONVERTED = {".doc": ".docx", ".xls": ".xlsx"}  # (by Office's own converters: ``windows_office.convert_old``)
# What a field or a stored path that fetches from elsewhere looks like in an old binary file, in
# its 8-bit or its UTF-16 text. Only ever a reason to refuse (never to let a file through).
_FETCHING = [re.compile(p, re.IGNORECASE) for p in (
    r"\\\\[a-z0-9._$-]+\\",  # (a share: \\server\share)
    r"file:",
    # (a field that fetches: the code after the field mark, 0x13, that begins every field in .doc text)
    r"\x13\s*(includepicture|includetext|ddeauto|dde|import|link|database)\b",
)]


def fetching_text(data: bytes) -> str:
    """The first text in an old binary Office file that names a server, a file, or a field that
    fetches from elsewhere ("" when none): the file is then refused before anything opens it."""
    for text in (data.decode("latin-1"), data.decode("utf-16-le", errors="ignore"),
                 data[1:].decode("utf-16-le", errors="ignore")):
        for pattern in _FETCHING:
            found = pattern.search(text)
            if found:
                return found.group(0).strip()
    return ""


def downloaded(path: Path) -> bool:
    """Whether ``path`` came from the internet or an e-mail, as the operating system marked it."""
    path = Path(path)
    if sys.platform == "win32":
        try:
            with open(f"{path}:Zone.Identifier", encoding="utf-8", errors="replace") as marks:
                found = re.search(r"ZoneId\s*=\s*(\d+)", marks.read())
            return bool(found and int(found.group(1)) >= 3)  # (3 = internet, 4 = restricted)
        except OSError:
            return False
    if sys.platform == "darwin":
        try:
            return subprocess.run(["xattr", "-p", "com.apple.quarantine", str(path)],
                                  capture_output=True, timeout=10).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    return False


def unlinked_rels(data: bytes | str) -> tuple[bytes, int]:
    """A ``.rels`` part, read as XML (any encoding its declaration names, entities decoded), with
    every relationship that leads outside the file pointed nowhere: ``TargetMode`` External, or a
    target that is an address, a share, or a server, but hyperlinks (nothing opens them while
    converting). Returns (the part, how many were changed). ``OfficeRefused`` when it can't be read."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise OfficeRefused(f"A part of this Office file can't be read as XML ({exc}), so PlanetPDF can't make sure "
                            "it doesn't reach other places. Open it in Office, save it again, and try again.") from exc
    count = 0
    for element in root.iter():
        if element.tag.rsplit("}", 1)[-1] != "Relationship":
            continue
        mode = (element.get("TargetMode") or "").strip().lower()
        target = element.get("Target") or ""
        if mode != "external" and not _OUTSIDE.match(target):
            continue
        if (element.get("Type") or "").strip().lower().endswith("/hyperlink"):
            continue
        element.set("Target", REMOVED_TARGET)
        count += 1
    if not count:
        return data, 0
    ElementTree.register_namespace("", RELATIONSHIPS)
    return ElementTree.tostring(root, encoding="utf-8", xml_declaration=True), count


# --- RTF ----------------------------------------------------------------------------------------

_RTF_REMOVED = re.compile(rb"\{\s*(?:\\\*\s*)?\\(template|fldinst|linkval)(?![a-z])")
_RTF_OBJECT = re.compile(rb"\{\s*\\object(?![a-z])")
_RTF_RESULT = re.compile(rb"\{\s*\\result(?![a-z])")
_RTF_FIELD = re.compile(rb"\{\s*\\field(?![a-z])")
_RTF_FIELD_RESULT = re.compile(rb"\{\s*\\fldrslt(?![a-z])")
_RTF_SHAPE_PROPERTY = re.compile(rb"\{\s*\\sp(?![a-z])")
# (a shape's linked picture: where it is, and that it is linked)
_RTF_LINKED_PICTURE = re.compile(rb"\{\s*\\sn\s+pib(?:Name|Flags)\s*\}")
_RTF_BIN = re.compile(rb"\\bin(-?\d+) ?")
_RTF_DEPTH = 32  # (objects and fields inside one another: deeper than this, only their outside is kept)


def _rtf_token_end(data: bytes, i: int) -> int:
    """Where the token starting with the backslash at ``i`` ends (binary data included)."""
    binary = _RTF_BIN.match(data, i)
    return binary.end() + max(int(binary.group(1)), 0) if binary else i + 2


def _rtf_group_end(data: bytes, start: int) -> int:
    """Where the group opened at ``start`` ends (after its closing brace)."""
    depth, i, n = 0, start, len(data)
    while i < n:
        c = data[i]
        if c == 0x5C:  # (a backslash: an escaped character, a control word, or binary data)
            i = _rtf_token_end(data, i)
            continue
        if c == 0x7B:
            depth += 1
        elif c == 0x7D:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def _rtf_children(data: bytes, start: int, end: int):
    """The (start, end) of each group directly inside the group from ``start`` to ``end``."""
    i = start + 1
    while i < end - 1:
        c = data[i]
        if c == 0x5C:
            i = _rtf_token_end(data, i)
            continue
        if c == 0x7B:
            child_end = min(_rtf_group_end(data, i), end)
            yield i, child_end
            i = child_end
            continue
        i += 1


def _rtf_clean(data: bytes, start: int, end: int, out: bytearray, depth: int = 0) -> int:
    """Copies ``data[start:end]`` into ``out`` without what reaches elsewhere; how many groups went.
    What is kept from an object (its ``\\result``) or a field (its ``\\fldrslt``) is cleaned the same
    way, however deep (security review of 1.0.11, finding 3: an INCLUDEPICTURE field inside an
    object's result reached Word)."""
    count, i = 0, start
    while i < end:
        c = data[i]
        if c == 0x5C:
            token_end = min(_rtf_token_end(data, i), end)
            out += data[i:token_end]
            i = token_end
            continue
        if c != 0x7B:
            out.append(c)
            i += 1
            continue
        group_end = min(_rtf_group_end(data, i), end)
        if _RTF_REMOVED.match(data, i):
            i, count = group_end, count + 1
            continue
        if _RTF_OBJECT.match(data, i):
            # (every object, linked or embedded: only the picture of what it showed stays, from its
            # \result group; an embedded object can be made to start its program on open)
            count += 1
            if depth < _RTF_DEPTH:
                for child, child_end in _rtf_children(data, i, group_end):
                    if _RTF_RESULT.match(data, child):
                        count += _rtf_clean(data, child, child_end, out, depth + 1)
            i = group_end
            continue
        if _RTF_FIELD.match(data, i):
            # (a field keeps only its shown result: its instructions, however they're written, go)
            kept, dropped = bytearray(b"{\\field"), False
            for child, child_end in _rtf_children(data, i, group_end):
                if depth < _RTF_DEPTH and _RTF_FIELD_RESULT.match(data, child):
                    count += _rtf_clean(data, child, child_end, kept, depth + 1)
                else:
                    dropped = True
            out += kept + b"}"
            count += dropped
            i = group_end
            continue
        if _RTF_SHAPE_PROPERTY.match(data, i) and any(
                _RTF_LINKED_PICTURE.match(data, child) for child, _ in _rtf_children(data, i, group_end)):
            i, count = group_end, count + 1
            continue
        out.append(c)
        i += 1
    return count


def unlinked_rtf(data: bytes) -> tuple[bytes, int]:
    """An RTF file without its attached template, its fields' instructions, objects (only the
    picture of what they showed stays), and shapes' linked pictures (security review 2026-11-27,
    finding 5: Word read an RTF's template from a server, and stopped on its own question about a
    picture field). Returns (the file, how many groups went)."""
    out = bytearray()
    count = _rtf_clean(data, 0, len(data), out)
    return bytes(out), count


# --- Office Open XML ----------------------------------------------------------------------------

# How big a part may be (security review of 1.0.11: a 1.5 MB .docx with a 1.5 GB settings part
# took PlanetPDF to 3.2 GB of memory). The sizes are those the file's own index gives, and a part
# is never read past its size.
MAX_XML_PART = 100 * 1024 * 1024  # (one XML part, unpacked)
MAX_PART = 1024 ** 3  # (any other part: pictures, video)
MAX_TOTAL = 2 * 1024 ** 3  # (the whole file, unpacked)
MAX_RATIO = 100  # (how much a part may grow when unpacked, once it is over RATIO_FROM)
RATIO_FROM = 10 * 1024 * 1024
WORKBOOKS = {".xlsx", ".xlsm", ".xltx", ".xltm"}

# Workbook functions that fetch from elsewhere or start something when Excel calculates them
# (security review of 1.0.11, finding 3: Excel fetched a WEBSERVICE formula's address).
FETCHING_FUNCTIONS = (
    "WEBSERVICE", "RTD", "IMAGE", "STOCKHISTORY", "CALL", "REGISTER", "REGISTER.ID", "EXEC", "SQL.REQUEST",
    "CUBEVALUE", "CUBEMEMBER", "CUBESET", "CUBESETCOUNT", "CUBERANKEDMEMBER", "CUBEKPIMEMBER",
    "CUBEMEMBERPROPERTY", "TRANSLATE", "DETECTLANGUAGE", "PY", "COPILOT")
_FUNCTION = re.compile(r"(?<![\w.])(?:_xl\w*\.)*("
                       + "|".join(re.escape(f) for f in sorted(FETCHING_FUNCTIONS, key=len, reverse=True))
                       + r")\s*\(", re.IGNORECASE)
_STRING = re.compile(r'"(?:[^"]|"")*"')  # (a text in a formula: "…", "" for a quote)
_SHEET_NAME = re.compile(r"'(?:[^']|'')*'")  # (a quoted sheet or workbook name)
_PATH = re.compile(r"\\\\|://|\bfile:", re.IGNORECASE)
_FORMULA_ELEMENTS = {"f", "formula", "formula1", "formula2", "definedName"}

# Of those, the ones that only fetch data from the internet, which a user may allow on their own
# computer: from Microsoft's online services, or from an address in the file.
MICROSOFT_FUNCTIONS = {"STOCKHISTORY": "stock prices (STOCKHISTORY)", "TRANSLATE": "translation (TRANSLATE)",
                       "DETECTLANGUAGE": "language detection (DETECTLANGUAGE)", "PY": "Python in Excel (PY)",
                       "COPILOT": "Copilot (COPILOT)"}
SENDS_CELLS = {"TRANSLATE", "DETECTLANGUAGE", "PY", "COPILOT"}  # (these send the cells' contents too)
ADDRESS_FUNCTIONS = {"WEBSERVICE", "IMAGE"}
ONLINE_FUNCTIONS = set(MICROSOFT_FUNCTIONS) | ADDRESS_FUNCTIONS
_ADDRESS = re.compile(r"\b(?:https?|ftp)://([^/\s\"?#:@]+)", re.IGNORECASE)


@dataclass
class OnlineData:
    """What a workbook fetches from the internet when Excel opens it."""

    microsoft: set = field(default_factory=set)  # what goes to Microsoft (in words)
    hosts: set = field(default_factory=set)  # the web servers WEBSERVICE / IMAGE name
    functions: set = field(default_factory=set)  # WEBSERVICE, IMAGE: the ones used
    unnamed: bool = False  # an address worked out from the sheet's cells
    pictures: bool = False  # pictures Excel shows from the web (IMAGE's saved results)
    sends_cells: bool = False  # TRANSLATE, PY, COPILOT…: the cells' contents go to Microsoft too

    def __bool__(self) -> bool:
        return bool(self.microsoft or self.hosts or self.unnamed or self.pictures)

    def add(self, other: OnlineData) -> None:
        self.microsoft |= other.microsoft
        self.hosts |= other.hosts
        self.functions |= other.functions
        self.unnamed |= other.unnamed
        self.pictures |= other.pictures
        self.sends_cells |= other.sends_cells

    def add_formula(self, text: str) -> None:
        for found in _FUNCTION.finditer(_STRING.sub('""', text or "")):
            name = found.group(1).upper()
            if name in MICROSOFT_FUNCTIONS:
                self.microsoft.add(MICROSOFT_FUNCTIONS[name])
                self.sends_cells |= name in SENDS_CELLS
            elif name in ADDRESS_FUNCTIONS:
                hosts = {h.lower() for h in _ADDRESS.findall(text or "")}
                self.functions.add(name)
                self.hosts |= hosts
                self.unnamed |= not hosts

    def lines(self) -> list[str]:
        """What it fetches, one line each, for a question or a message."""
        out = sorted(self.microsoft)
        through = f" ({', '.join(sorted(self.functions))})" if self.functions else ""
        if self.hosts:
            names = sorted(self.hosts)
            shown = ", ".join(names[:6]) + (f", and {len(names) - 6} more" if len(names) > 6 else "")
            out.append(f"web addresses written in the file{through}: {shown}")
        if self.unnamed:
            out.append(f"web addresses the sheet works out from its cells{through}")
        if self.pictures:
            out.append("pictures from the web")
        return out

    def summary(self) -> str:
        return "when Excel opens it, it fetches data from the internet (" + "; ".join(self.lines()) + ")"

    def warning(self) -> str:
        """What going ahead does, for the question."""
        who = []
        if self.microsoft:
            who.append("Microsoft")
        if self.hosts or self.unnamed or self.pictures:
            who.append("the owners of those web addresses (chosen by whoever made the file)")
        text = ("To make the PDF, PlanetPDF has Excel open the file, and Excel will fetch this data. That tells "
                f"{' and '.join(who)} that this file was opened on this computer, and from which internet address.")
        if self.sends_cells:
            text += (" Translation, language detection, Python in Excel, and Copilot also send Microsoft the contents "
                     "of the cells they use.")
        return text + (" The PDF shows the data as it is now, which may differ from what the file showed when it "
                       "was saved.")


def _names_share(quoted: str) -> bool:
    """A formula's text in quotes that names a shared folder or a file, not a web address."""
    inner = quoted[1:-1].strip().lower()
    return inner.startswith(("\\\\", "//", "file:")) or "\\\\" in inner or inner.startswith("\\")


def formula_problem(text: str, online: OnlineData | None = None) -> str:
    """Why a workbook formula would reach elsewhere when Excel calculates it ("" = it wouldn't): a
    function that fetches (WEBSERVICE, RTD, IMAGE…), another program by DDE (``=cmd|'…'!A0``), or
    a workbook named by its path (``'\\\\server\\share\\[book.xlsx]Sheet1'!A1``). Texts in quotes don't
    count. References to other workbooks by number (``[1]Sheet1!A1``) do no harm: where those
    workbooks are is in the file's relationships, which are pointed nowhere.
    With ``online``, functions that only fetch from the internet (``ONLINE_FUNCTIONS``) are noted
    there instead of being a reason, unless the formula names a shared folder or a file (Windows
    would send the user's sign-in to a share)."""
    bare = _STRING.sub('""', text or "")
    for found in _FUNCTION.finditer(bare):
        name = found.group(1).upper()
        if online is None or name not in ONLINE_FUNCTIONS:
            return f"a formula that fetches from elsewhere or starts something ({name})"
        if name in ADDRESS_FUNCTIONS and any(_names_share(s) for s in _STRING.findall(text)):
            return f"a formula that fetches from a shared folder or a file ({name})"
    if online is not None:
        online.add_formula(text or "")
    if "|" in _SHEET_NAME.sub("''", bare):
        return "a formula that asks another program for data (DDE)"
    if _PATH.search(bare):
        return "a formula that reads a workbook elsewhere"
    return ""


def _part_problem(name: str, stream, workbook: bool, online: OnlineData | None = None) -> str:
    """Why a part makes Office reach elsewhere when the file opens ("" = it doesn't): a data
    connection or query table set to refresh on opening (under any part name), a document's mail
    merge (its data source is queried when it opens), a link to another program (DDE, OLE), and in
    a workbook a formula, a name, or a rule that fetches, or a linked data type. Read as XML a
    piece at a time (a big part isn't held whole); a part that can't be read is a reason too.
    With ``online``, what only fetches from the internet is noted there instead (``OnlineData``)."""
    rich = "richdata" in name.lower()
    stack: list = []
    try:
        for event, element in ElementTree.iterparse(stream, events=("start", "end")):
            if event == "start":
                stack.append(element)
                continue
            stack.pop()
            local = element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""
            attributes = ({k.rsplit("}", 1)[-1]: v for k, v in element.attrib.items()}
                          if element.attrib else {})
            why = ""
            if local == "mailMerge":
                why = "it is a mail merge document, whose data source Word would ask for"
            elif attributes.get("refreshOnLoad", "").strip().lower() in ("1", "true"):
                why = "it has data that refreshes from elsewhere when it opens"
            elif local in ("ddeLink", "oleLink"):
                why = "it has a link that would start another program (DDE or OLE)"
            elif workbook:
                if local in _FORMULA_ELEMENTS:
                    why = formula_problem(element.text or "", online)
                if not why and "formula" in attributes:
                    why = formula_problem(attributes["formula"], online)
                kind = attributes.get("t", "").lower() if rich and local == "s" else ""
                if not why and kind.startswith(("_linkedentity", "_webimage")):
                    if online is None:
                        why = "it has data types or pictures that Excel fetches from the internet"
                    elif kind.startswith("_linkedentity"):
                        online.microsoft.add("linked data types, such as Stocks and Geography")
                    else:
                        online.pictures = True
            if why:
                return why
            element.clear()
            if stack:
                stack[-1].remove(element)  # (the parent keeps nothing already checked)
    except ElementTree.ParseError:
        return f"its part {name} can't be read"
    return ""


CONTENT_TYPES = "[Content_Types].xml"
# Parts whose content Office acts on when it opens or calculates the file: one of these that PlanetPDF
# can't read as XML (a binary sheet, say) is refused, never passed on unread
ACTIVE_KINDS = ("worksheet", "macrosheet", "dialogsheet", "chartsheet", "connections", "querytable", "externallink",
                "pivotcache", "sheetmetadata", "richdata", "settings", "document.main", "template.main",
                "sheet.main", "presentation.main", "slideshow.main", "slide+", "slidelayout", "slidemaster")


class _Kinds:
    """What ``[Content_Types].xml`` says each part is, as Office decides it (an Override by the part's
    name, else a Default by its extension), whatever the part is called: Excel loads a worksheet named
    ``sheet1.dat`` when the content types say it is one (review 2026-12-11, finding 8: PlanetPDF checked
    only parts named ``.xml``, so such a sheet's formulas reached Excel unchecked)."""

    def __init__(self, data: bytes | None):
        self.defaults: dict[str, str] = {}
        self.overrides: dict[str, str] = {}
        if not data:
            return
        for element in ElementTree.fromstring(data):
            local = element.tag.rsplit("}", 1)[-1]
            kind = (element.get("ContentType") or "").strip().lower()
            if local == "Default" and element.get("Extension"):
                self.defaults[element.get("Extension").strip().lower()] = kind
            elif local == "Override" and element.get("PartName"):
                self.overrides[element.get("PartName").strip().lstrip("/").lower()] = kind

    def of(self, name: str) -> str:
        lower = name.lower()
        return self.overrides.get(lower) or self.defaults.get(lower.rsplit(".", 1)[-1] if "." in lower else "", "")

    def is_xml(self, name: str) -> bool:
        kind = self.of(name)
        return (name.lower().endswith((".xml", ".rels")) or kind.endswith("+xml")
                or kind in ("application/xml", "text/xml"))

    def unread_active(self, name: str) -> bool:
        """An active part (``ACTIVE_KINDS``) that isn't XML, which PlanetPDF can't check."""
        kind = self.of(name)
        return not self.is_xml(name) and any(k in kind for k in ACTIVE_KINDS)


def _kinds(archive: zipfile.ZipFile) -> _Kinds:
    for info in archive.infolist():
        if info.filename.lower() == CONTENT_TYPES.lower() and info.file_size <= MAX_XML_PART:
            try:
                return _Kinds(archive.read(info))
            except ElementTree.ParseError:
                raise PdfError(f"its part {CONTENT_TYPES} can't be read") from None
    return _Kinds(None)


def _size_problem(infos, kinds: _Kinds | None = None) -> str:
    """Why the parts are too big to unpack safely ("" = they aren't)."""
    total = 0
    for info in infos:
        total += info.file_size
        xml = kinds.is_xml(info.filename) if kinds is not None else info.filename.lower().endswith((".xml", ".rels"))
        if info.file_size > (MAX_XML_PART if xml else MAX_PART):
            return f"its part {info.filename} is too big to check ({info.file_size // (1024 * 1024):,} MB unpacked)"
        if info.file_size > RATIO_FROM and info.file_size > MAX_RATIO * max(info.compress_size, 1):
            return (f"its part {info.filename} grows from {info.compress_size // 1024:,} KB to "
                    f"{info.file_size // (1024 * 1024):,} MB when unpacked, which no real document does")
    if total > MAX_TOTAL:
        return f"it unpacks to {total // (1024 * 1024):,} MB, more than PlanetPDF will check"
    return ""


def _unlinked_copy(source: Path, target: Path, workbook: bool | None = None, *, allow_online: bool = False,
                   shown_name: str | None = None) -> int:
    """Copies an Office Open XML file with its outside links pointed nowhere; ``OfficeRefused``
    when a part reaches elsewhere in a way that can't be taken out, or is too big to check. A
    workbook that only fetches data from the internet: ``online_refusal`` (a question or a
    refusal) unless ``allow_online``. ``shown_name``: the user's file, when ``source`` is a
    converted copy of it."""
    import io
    import shutil

    if workbook is None:
        workbook = Path(source).suffix.lower() in WORKBOOKS
    changed = 0
    online = OnlineData()
    shown = Path(shown_name or Path(source).name)

    def refuse(why: str) -> OfficeRefused:
        return OfficeRefused(f"{shown.name} wasn't converted: {why}. Open it in Office yourself if you trust it, "
                             "and save it as a PDF there.")

    try:
        with zipfile.ZipFile(source) as original:
            infos = original.infolist()
            why = _size_problem(infos)
            if why:
                raise refuse(why)
            try:
                kinds = _kinds(original)
            except PdfError as exc:
                raise refuse(str(exc)) from None
            why = _size_problem(infos, kinds)
            if why:
                raise refuse(why)
            with zipfile.ZipFile(target, "w") as copy:
                for info in infos:
                    lower = info.filename.lower()
                    if kinds.unread_active(info.filename):
                        raise refuse(f"its part {info.filename} is a kind PlanetPDF can't check "
                                     f"({kinds.of(info.filename)})")
                    if not kinds.is_xml(info.filename):
                        with original.open(info) as part, copy.open(info, "w") as written:
                            shutil.copyfileobj(part, written, 1024 * 1024)
                        continue
                    data = original.read(info)  # (never more than its size, checked above)
                    if lower.endswith(".rels"):
                        cleaned, count = unlinked_rels(data)
                        if count:
                            data, changed = cleaned, changed + count
                    else:
                        why = _part_problem(info.filename, io.BytesIO(data), workbook, online)
                        if why:
                            raise refuse(why)
                    copy.writestr(info, data)
            if online and not allow_online:
                raise online_refusal(shown, online)
    except zipfile.BadZipFile as exc:
        Path(target).unlink(missing_ok=True)
        raise PdfError(f"{shown.name} isn't a readable Office file ({exc}).") from exc
    except OfficeRefused:
        Path(target).unlink(missing_ok=True)
        raise
    return changed


# --- CSV ----------------------------------------------------------------------------------------

_PLAIN_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d*[1-9])?")
NUMBER_CHARACTERS = 11  # (the most Excel's General format shows before rounding or 1.2E+19)
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")  # (characters a workbook can't hold)


def csv_value(text: str):
    """A CSV value as it goes into the workbook: a number only when Excel shows it exactly as
    written (no leading zeros, no + or exponent, no trailing zeros after the point, at most 11
    characters), else the text as written (00123 stays 00123, a 20-digit number stays whole)."""
    if len(text) <= NUMBER_CHARACTERS and _PLAIN_NUMBER.fullmatch(text) and text != "-0":
        return float(text) if "." in text else int(text)
    return _ILLEGAL.sub("", text)


def _csv_workbook(source: Path, target: Path) -> None:
    """A CSV as a workbook PlanetPDF writes itself: values exactly as written, never a formula
    (=WEBSERVICE(…) in a CSV makes Excel fetch from the address when it opens it)."""
    import csv
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Alignment
    from openpyxl.utils import get_column_letter

    raw = source.read_bytes()
    text = raw.decode("utf-8-sig") if raw.startswith(b"\xef\xbb\xbf") else raw.decode("utf-8", errors="replace")
    book = Workbook()
    sheet = book.active
    widths: dict[int, int] = {}
    for row in csv.reader(io.StringIO(text, newline="")):  # (a quoted value may hold line breaks)
        sheet.append([csv_value(value) for value in row])
        for column, value in enumerate(row, 1):
            longest = max((len(line) for line in value.splitlines()), default=0)
            widths[column] = max(widths.get(column, 0), longest)
    for row in sheet.iter_rows():
        for cell in row:
            if isinstance(cell.value, str):
                cell.data_type = "s"  # (never a formula, whatever it starts with)
                if "\n" in cell.value or "\r" in cell.value:
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
    for column, width in widths.items():  # (wide enough that nothing is cut off or shortened)
        sheet.column_dimensions[get_column_letter(column)].width = min(max(width + 2, 8), 100)
    book.save(target)


def _refuse_old(source: Path, why: str) -> OfficeRefused:
    newer = NEWER.get(source.suffix.lower(), "a newer format")
    return OfficeRefused(f"{source.name} wasn't converted: {why}. Open it in Office yourself (a file from elsewhere "
                         f"opens in Protected View), save it as {newer}, and make the PDF from that copy.")


ONLINE_CHOICES = ("auto", "ask", "refuse")


def online_rule() -> tuple[str, str]:
    """Whether a workbook that fetches data from the internet is asked about ("ask") or refused
    ("refuse") on this computer, and why it is refused. An administrator's policy
    (``office_online_data``) decides when it says "ask" or "refuse"; otherwise ("auto") it is
    refused on a shared or managed computer (``core/managed.py``: a terminal server, or one joined
    to a domain or to Microsoft Entra ID) and asked about elsewhere. The user's own settings never
    decide it: they could loosen what the computer refuses."""
    from planetpdf.core import managed, policy

    rules = policy.current()
    chosen = rules.settings.get("office_online_data", "auto") if rules.locks("office_online_data") else "auto"
    if chosen == "ask":
        return "ask", ""
    if chosen == "refuse":
        return "refuse", "your administrator's policy doesn't allow that on this computer"
    why = managed.reason()
    if why:
        return "refuse", f"PlanetPDF doesn't allow that on this computer, because {why}"
    return "ask", ""


def online_refusal(source: Path, found: OnlineData) -> OfficeRefused:
    """The refusal of a workbook that only fetches from the internet: a question where the user may
    allow it, else a plain refusal saying why not."""
    rule, why = online_rule()
    if rule == "ask":
        return OnlineDataQuestion(source, found)
    return OfficeRefused(f"{Path(source).name} wasn't converted: {found.summary()}, and {why}. Open it in Excel "
                         "yourself if you trust it, and save it as a PDF there.")


def safe_copy(source: Path, folder: Path, *, allow_online: bool = False) -> Path:
    """The copy of ``source`` in ``folder`` (a private one) that Office is given. ``allow_online``:
    the user said yes to a workbook that fetches data from the internet (``OnlineDataQuestion``);
    it counts only where ``online_rule`` asks."""
    source = Path(source)
    target = Path(folder) / source.name
    suffix = source.suffix.lower()
    if allow_online and online_rule()[0] != "ask":
        allow_online = False  # (never on a computer that refuses it, whoever passes it)
    if suffix in OOXML:
        _unlinked_copy(source, target, allow_online=allow_online)
        return target
    if downloaded(source):
        raise _refuse_old(source, "it came from the internet or an e-mail, and in this older format PlanetPDF "
                                  "can't take out its links to other places before Office opens it")
    if suffix == ".rtf":
        target.write_bytes(unlinked_rtf(source.read_bytes())[0])
        return target
    if suffix == ".csv":
        target = target.with_suffix(".xlsx")
        _csv_workbook(source, target)
        return target
    if suffix in CONVERTED:
        found = fetching_text(source.read_bytes())
        if found:
            raise _refuse_old(source, f"it names something outside the file (\u201c{found[:60]}\u201d), and in this "
                                      "older format PlanetPDF can't take that out first")
        if sys.platform != "win32":
            raise _refuse_old(source, "on this computer PlanetPDF can't turn this older format into the newer one "
                                      "safely first")
        from planetpdf.core import windows_office

        import secrets

        # (a name of its own: a file called converted.doc used to have its copy written over the
        # converted one while it was being read; review 2026-12-11, finding 14)
        middle = Path(folder) / f"planetpdf-converting-{secrets.token_hex(6)}{CONVERTED[suffix]}"
        windows_office.convert_old(source, middle)  # (OfficeRefused when it can't)
        target = target.with_suffix(CONVERTED[suffix])
        _unlinked_copy(middle, target, allow_online=allow_online, shown_name=source.name)
        middle.unlink(missing_ok=True)
        return target
    raise _refuse_old(source, "PlanetPDF can't make sure a file in this format doesn't reach other places when "
                              "Office opens it")
