"""What Office would fetch while converting is refused or taken out (security review of 1.0.11,
finding 3: Excel fetched a WEBSERVICE formula's address, and an INCLUDEPICTURE field inside an RTF
object's result reached Word; smaller points: a 1.5 GB XML part was read whole, and a CSV's 00123
became 123)."""

from __future__ import annotations

import zipfile

import pytest

from planetpdf.core import office_safety as S

XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _xlsx(path, cells="", names="", extra=None, sheet_extra=""):
    """A small workbook: ``cells`` inside row 1, ``names`` inside definedNames, ``extra`` more parts."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", XML + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
                   'content-types"><Default Extension="xml" ContentType="application/xml"/></Types>')
        z.writestr("xl/workbook.xml", XML + f'<workbook xmlns="{MAIN}"><sheets><sheet name="Sheet1" sheetId="1"/>'
                   f'</sheets>{f"<definedNames>{names}</definedNames>" if names else ""}</workbook>')
        z.writestr("xl/worksheets/sheet1.xml", XML + f'<worksheet xmlns="{MAIN}"><sheetData><row r="1">{cells}'
                   f'</row></sheetData>{sheet_extra}</worksheet>')
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return path


def _copy(tmp_path, source):
    folder = tmp_path / "private"
    folder.mkdir(exist_ok=True)
    return S.safe_copy(source, folder)


@pytest.mark.parametrize("formula", [
    '_xlfn.WEBSERVICE("http://10.0.0.9/p-x1")',
    'webservice("http://10.0.0.9/p-x1")',
    '_xlfn.FILTERXML(_xlfn.WEBSERVICE(A2),"//a")',
    'RTD("prog.id",,"topic")',
    '_xlfn.IMAGE("https://example.com/a.png")',
    '_xlfn.STOCKHISTORY("MSFT",TODAY())',
    "cmd|' /c calc'!A0",
    "'\\\\server\\share\\[book.xlsx]Sheet1'!A1",
    "'file:///C:/x/[book.xlsx]Sheet1'!A1",
])
def test_a_formula_that_reaches_elsewhere_is_found(formula):
    assert S.formula_problem(formula)


@pytest.mark.parametrize("formula", [
    "SUM(A1:A3)",
    '"a|b"&A1',  # (a | in a text)
    "'a|b'!A1",  # (a | in a sheet's name)
    "[1]Sheet1!A1",  # (another workbook by number: where it is was pointed nowhere in the relationships)
    "Table1[Amount]",
    'HYPERLINK("http://example.com/","site")',  # (nothing opens a hyperlink while converting)
    'CONCAT("WEBSERVICE(",A1)',
    "MYWEBSERVICE(A1)",
])
def test_ordinary_formulas_pass(formula):
    assert S.formula_problem(formula) == ""


def test_a_workbook_with_webservice_is_refused_before_excel_sees_it(tmp_path):
    source = _xlsx(tmp_path / "p-x1-webservice.xlsx",
                   '<c r="A1" t="str"><f>_xlfn.WEBSERVICE("http://10.0.0.9/p-x1")</f><v></v></c>')
    with pytest.raises(S.OfficeRefused, match="WEBSERVICE"):
        _copy(tmp_path, source)
    assert not (tmp_path / "private" / source.name).exists()


@pytest.mark.parametrize("where", ["name", "shared", "rule", "validation", "pivot"])
def test_fetching_formulas_are_found_wherever_a_workbook_keeps_them(tmp_path, where):
    fetch = '_xlfn.WEBSERVICE("http://10.0.0.9/x")'
    cells, names, sheet_extra, extra = '<c r="A1"><f>web</f><v>1</v></c>', "", "", None
    if where == "name":
        names = f'<definedName name="web">{fetch}</definedName>'
    elif where == "shared":  # (the first cell of a shared formula holds its text; the others only point to it)
        cells = (f'<c r="A1"><f t="shared" ref="A1:B1" si="0">{fetch}</f><v>1</v></c>'
                 '<c r="B1"><f t="shared" si="0"/><v>1</v></c>')
    elif where == "rule":
        sheet_extra = (f'<conditionalFormatting sqref="A1"><cfRule type="expression" priority="1">'
                       f'<formula>LEN({fetch})&gt;0</formula></cfRule></conditionalFormatting>')
    elif where == "validation":
        sheet_extra = (f'<dataValidations count="1"><dataValidation type="custom" sqref="A1">'
                       f'<formula1>LEN({fetch})</formula1></dataValidation></dataValidations>')
    else:
        extra = {"xl/pivotCache/pivotCacheDefinition1.xml": XML + f'<pivotCacheDefinition xmlns="{MAIN}">'
                 f'<cacheFields count="1"><cacheField name="w" formula="{fetch.replace(chr(34), "&quot;")}"/>'
                 "</cacheFields></pivotCacheDefinition>"}
    source = _xlsx(tmp_path / f"{where}.xlsx", cells, names, extra, sheet_extra)
    with pytest.raises(S.OfficeRefused, match="WEBSERVICE"):
        _copy(tmp_path, source)


def test_an_ordinary_workbook_is_copied_as_it_was(tmp_path):
    source = _xlsx(tmp_path / "budget.xlsx", '<c r="A1"><f>SUM(B1:C1)</f><v>3</v></c>'
                   '<c r="B1" t="inlineStr"><is><t>WEBSERVICE("http://x/") is only words here</t></is></c>',
                   '<definedName name="total">Sheet1!$A$1</definedName>')
    copy = _copy(tmp_path, source)
    with zipfile.ZipFile(source) as a, zipfile.ZipFile(copy) as b:
        assert a.namelist() == b.namelist()
        assert all(a.read(n) == b.read(n) for n in a.namelist())


def test_a_word_document_may_mention_webservice(tmp_path):
    source = tmp_path / "notes.docx"
    with zipfile.ZipFile(source, "w") as z:
        z.writestr("word/document.xml", XML + '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                   'wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>=WEBSERVICE("http://x/")</w:t></w:r>'
                   "</w:p></w:body></w:document>")
    assert _copy(tmp_path, source).exists()


@pytest.mark.parametrize("part, xml, why", [
    ("xl/conns.xml",  # (a connections part under another name)
     f'<connections xmlns="{MAIN}"><connection id="1" name="q1" type="4" refreshOnLoad="1">'
     '<webPr url="http://10.0.0.9/q"/></connection></connections>', "refreshes"),
    ("xl/externalLinks/externalLink1.xml",
     f'<externalLink xmlns="{MAIN}"><ddeLink ddeService="cmd" ddeTopic="/c calc"/></externalLink>', "DDE"),
    ("xl/richData/rdrichvaluestructure.xml",
     '<rvStructures xmlns="http://schemas.microsoft.com/office/spreadsheetml/2017/richdata" count="1">'
     '<s t="_linkedEntity2"><k n="%EntityId" t="s"/></s></rvStructures>', "data types"),
])
def test_parts_that_reach_elsewhere_are_found_by_what_they_hold(tmp_path, part, xml, why):
    source = _xlsx(tmp_path / "linked.xlsx", extra={part: XML + xml})
    with pytest.raises(S.OfficeRefused, match=why):
        _copy(tmp_path, source)


# --- sizes --------------------------------------------------------------------------------------

def test_a_part_that_unpacks_far_bigger_is_refused_before_it_is_read(tmp_path, monkeypatch):
    source = _xlsx(tmp_path / "x2-big.docx")
    with zipfile.ZipFile(source, "a", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/settings.xml", b"<a>" + b" " * (12 * 1024 * 1024) + b"</a>")
    read = []
    monkeypatch.setattr(S, "_part_problem", lambda *a: read.append(a) or "")
    with pytest.raises(S.OfficeRefused, match="grows from"):
        _copy(tmp_path, source)
    assert read == []  # (refused from the file's index alone)


def test_an_xml_part_over_the_limit_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "MAX_XML_PART", 1000)
    source = _xlsx(tmp_path / "wide.xlsx", "".join(f'<c r="A{i}"><v>{i}</v></c>' for i in range(100)))
    with pytest.raises(S.OfficeRefused, match="too big to check"):
        _copy(tmp_path, source)


def test_other_parts_are_copied_exactly(tmp_path):
    picture = bytes(range(256)) * 4000
    source = _xlsx(tmp_path / "pictures.xlsx", extra={"xl/media/image1.png": picture})
    with zipfile.ZipFile(_copy(tmp_path, source)) as z:
        assert z.read("xl/media/image1.png") == picture


# --- RTF ----------------------------------------------------------------------------------------

def _field(name):
    return ('{\\field{\\*\\fldinst INCLUDEPICTURE "\\\\\\\\SERVER\\\\s\\\\' + name + '" \\\\d}{\\fldrslt picture}}')


def test_a_field_inside_an_objects_result_is_taken_out():
    # (as the review made it: Word asked about the picture, and on Yes read it from the server)
    rtf = ("{\\rtf1\\ansi{\\object\\objemb{\\*\\objclass Package}\\objw1440\\objh1440{\\*\\objdata 00}{\\result "
           + _field("r1.png") + "}}\\par p r1\\par}").encode("ascii")
    cleaned, count = S.unlinked_rtf(rtf)
    assert b"SERVER" not in cleaned and b"INCLUDEPICTURE" not in cleaned and b"objdata" not in cleaned
    assert b"picture" in cleaned and b"p r1" in cleaned and count == 2


def test_objects_inside_results_inside_objects_are_cleaned_too():
    inner = "{\\object\\objautlink{\\*\\objdata 00}{\\result " + _field("deep.png") + "}}"
    rtf = ("{\\rtf1{\\object\\objemb{\\*\\objdata 00}{\\result {\\pard " + inner + " shown}}} end}").encode("ascii")
    cleaned, count = S.unlinked_rtf(rtf)
    assert b"SERVER" not in cleaned and b"objautlink" not in cleaned
    assert b"shown" in cleaned and b"picture" in cleaned and cleaned.endswith(b"end}") and count == 3


@pytest.mark.parametrize("instruction", [
    '{\\b\\*\\fldinst INCLUDETEXT "\\\\\\\\SERVER\\\\s\\\\t.docx"}',  # (another word before \*)
    '{\\fldinst LINK Excel.Sheet "\\\\\\\\SERVER\\\\s\\\\b.xlsx" ""}',  # (no \*)
    '{\\*\\fldinst {DDEAUTO cmd "/c calc"}}',
])
def test_a_fields_instructions_go_however_they_are_written(instruction):
    rtf = ("{\\rtf1 before {\\field" + instruction + "{\\fldrslt kept}} after}").encode("ascii")
    cleaned, count = S.unlinked_rtf(rtf)
    assert b"SERVER" not in cleaned and b"calc" not in cleaned and count == 1
    assert cleaned == b"{\\rtf1 before {\\field{\\fldrslt kept}} after}"


def test_a_shapes_linked_picture_goes():
    rtf = (b"{\\rtf1{\\shp{\\*\\shpinst{\\sp{\\sn shapeType}{\\sv 75}}"
           b"{\\sp{\\sn pibName}{\\sv \\\\\\\\SERVER\\\\s\\\\p.png}}{\\sp{\\sn pibFlags}{\\sv 10}}}} end}")
    cleaned, count = S.unlinked_rtf(rtf)
    assert b"SERVER" not in cleaned and b"pibFlags" not in cleaned and b"shapeType" in cleaned and count == 2


# --- CSV ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, value", [
    ("123", 123), ("-45", -45), ("0", 0), ("1.5", 1.5), ("-0.25", -0.25), ("12345678901", 12345678901),
    ("00123", "00123"), ("12345678901234567890", "12345678901234567890"), ("123456789012", "123456789012"),
    ("1.50", "1.50"), ("+5", "+5"), ("1e5", "1e5"), (" 12", " 12"), ("-0", "-0"), (".5", ".5"),
])
def test_csv_values_stay_as_written(text, value):
    got = S.csv_value(text)
    assert got == value and type(got) is type(value)


def test_a_csv_becomes_a_workbook_of_values_exactly_as_written(tmp_path):
    from openpyxl import load_workbook

    source = tmp_path / "p-c1.csv"
    source.write_bytes(b'kind,value\r\nformula,=1+1\r\nzeros,00123\r\ntwenty,12345678901234567890\r\n'
                       b'lines,"first line\r\nsecond line"\r\nweb,"=WEBSERVICE(""http://10.0.0.9/c1"")"\r\nn,42\r\n')
    copy = _copy(tmp_path, source)
    assert copy.suffix == ".xlsx"
    with zipfile.ZipFile(copy) as z:
        assert b"<f>" not in z.read("xl/worksheets/sheet1.xml")  # (never a formula)
    sheet = load_workbook(copy).active
    values = {row[0].value: row[1].value for row in sheet.iter_rows()}
    assert values["zeros"] == "00123" and values["twenty"] == "12345678901234567890" and values["n"] == 42
    assert values["formula"] == "=1+1" and values["lines"] == "first line\r\nsecond line"
    assert sheet.column_dimensions["B"].width >= len("12345678901234567890")


WORKSHEET = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"


def _renamed_sheet(path, cells, content_types):
    """A workbook whose sheet is stored as ``xl/worksheets/sheet1.dat``, which Excel loads as a sheet when
    the content types say it is one."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", XML + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
                   f'content-types"><Default Extension="xml" ContentType="application/xml"/>{content_types}</Types>')
        z.writestr("xl/workbook.xml", XML + f'<workbook xmlns="{MAIN}"><sheets><sheet name="Sheet1" sheetId="1"/>'
                   '</sheets></workbook>')
        z.writestr("xl/worksheets/sheet1.dat", XML + f'<worksheet xmlns="{MAIN}"><sheetData><row r="1">{cells}'
                   '</row></sheetData></worksheet>')
    return path


@pytest.mark.parametrize("content_types", [
    f'<Override PartName="/xl/worksheets/sheet1.dat" ContentType="{WORKSHEET}"/>',
    f'<Default Extension="dat" ContentType="{WORKSHEET}"/>',
])
def test_a_sheet_not_named_xml_is_checked_all_the_same(tmp_path, content_types):
    """Review 2026-12-11, finding 8: a worksheet stored as sheet1.dat went to Excel unchecked, and Excel
    fetched its WEBSERVICE address."""
    source = _renamed_sheet(tmp_path / "book.xlsx", '<c r="A1"><f>RTD("prog.id",,"topic")</f></c>', content_types)
    with pytest.raises(S.OfficeRefused, match="RTD"):
        _copy(tmp_path, source)


def test_a_sheet_part_that_isnt_xml_is_refused(tmp_path):
    source = _renamed_sheet(tmp_path / "book.xlsx", "", '<Override PartName="/xl/worksheets/sheet1.dat" '
                            'ContentType="application/vnd.ms-excel.worksheet"/>')
    with pytest.raises(S.OfficeRefused, match="can't check"):
        _copy(tmp_path, source)
