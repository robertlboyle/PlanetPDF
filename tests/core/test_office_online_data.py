"""Workbooks that only fetch data from the internet (stock prices, data types, WEBSERVICE, IMAGE…):
refused on a terminal server or a computer joined to a domain or Microsoft Entra ID, asked about
elsewhere, and an administrator's policy decides when it sets one."""

from __future__ import annotations

import pytest

from planetpdf.core import batch, managed, policy
from planetpdf.core import office_safety as S
from planetpdf.core.commands import Context, run
from tests.core.test_office_safety_fetching import XML, _xlsx

RICH = ('<rvStructures xmlns="http://schemas.microsoft.com/office/spreadsheetml/2017/richdata" count="1">'
        '<s t="_linkedentity"><k n="%EntityId" t="s"/></s></rvStructures>')


@pytest.fixture(autouse=True)
def no_policy():
    policy.reset(policy.Policy())
    yield
    policy.reset()


def _stocks(tmp_path, name="stocks.xlsx"):
    return _xlsx(tmp_path / name, '<c r="A1"><f>_xlfn.STOCKHISTORY("MSFT",TODAY())</f><v>1</v></c>')


def _copy(tmp_path, source, allow=False):
    folder = tmp_path / "private"
    folder.mkdir(exist_ok=True)
    return S.safe_copy(source, folder, allow_online=allow)


def test_a_personal_computer_asks(tmp_path):
    with pytest.raises(S.OnlineDataQuestion) as asked:
        _copy(tmp_path, _stocks(tmp_path))
    assert asked.value.found.microsoft == {"stock prices (STOCKHISTORY)"}
    assert "Microsoft" in asked.value.found.warning()
    assert not (tmp_path / "private" / "stocks.xlsx").exists()


def test_after_a_yes_the_formulas_reach_excel(tmp_path):
    copy = _copy(tmp_path, _stocks(tmp_path), allow=True)
    assert copy.is_file()


@pytest.mark.parametrize("why", ["it is a terminal server that several people use", "it is joined to X"])
def test_a_shared_or_managed_computer_refuses_without_asking(tmp_path, monkeypatch, why):
    monkeypatch.setattr(managed, "reason", lambda: why)
    for allow in (False, True):  # (a yes passed anyway is never used there)
        with pytest.raises(S.OfficeRefused) as refused:
            _copy(tmp_path, _stocks(tmp_path), allow=allow)
        assert not isinstance(refused.value, S.OnlineDataQuestion)
        assert why in str(refused.value) and "STOCKHISTORY" in str(refused.value)


@pytest.mark.parametrize("chosen, managed_here, outcome", [
    ("ask", True, "ask"), ("refuse", False, "refuse"), ("auto", True, "refuse"), ("auto", False, "ask")])
def test_an_administrators_policy_decides(monkeypatch, chosen, managed_here, outcome):
    monkeypatch.setattr(managed, "reason", lambda: "it is joined to X" if managed_here else "")
    policy.reset(policy.Policy(path=None, settings={"office_online_data": chosen}))
    assert S.online_rule()[0] == outcome


def test_the_users_own_setting_never_loosens_it(monkeypatch):
    monkeypatch.setattr(managed, "reason", lambda: "it is joined to X")
    assert S.online_rule()[0] == "refuse"  # (Settings.office_online_data isn't read)


def test_linked_data_types_and_web_addresses_are_described(tmp_path):
    source = _xlsx(tmp_path / "mixed.xlsx",
                   '<c r="A1"><f>_xlfn.WEBSERVICE("https://Api.Example.com/q?a=1")</f><v></v></c>'
                   '<c r="B1"><f>_xlfn.IMAGE(C1)</f><v></v></c>',
                   extra={"xl/richData/rdrichvaluestructure.xml": XML + RICH})
    with pytest.raises(S.OnlineDataQuestion) as asked:
        _copy(tmp_path, source)
    lines = asked.value.found.lines()
    assert "linked data types, such as Stocks and Geography" in lines
    assert any("api.example.com" in line and "WEBSERVICE" in line for line in lines)
    assert any("works out" in line for line in lines)
    assert "owners of those web addresses" in asked.value.found.warning()


def test_microsofts_functions_that_send_cells_say_so(tmp_path):
    source = _xlsx(tmp_path / "t.xlsx", '<c r="A1"><f>_xlfn.TRANSLATE(B1,"en","fr")</f><v></v></c>')
    with pytest.raises(S.OnlineDataQuestion) as asked:
        _copy(tmp_path, source)
    assert "contents of the cells" in asked.value.found.warning()


@pytest.mark.parametrize("cells", [
    '<c r="A1"><f>RTD("prog.id",,"topic")</f><v></v></c>',  # (starts a program)
    '<c r="A1"><f>_xlfn.STOCKHISTORY("MSFT",TODAY())+RTD("p",,"t")</f><v></v></c>',  # (with one that's askable)
    '<c r="A1"><f>_xlfn.WEBSERVICE("\\\\server\\share\\x")</f><v></v></c>',  # (a share: the sign-in goes there)
    '<c r="A1"><f>_xlfn.IMAGE("file:///C:/x.png")</f><v></v></c>',
])
def test_what_runs_a_program_or_reaches_a_share_is_refused_everywhere(tmp_path, cells):
    with pytest.raises(S.OfficeRefused) as refused:
        _copy(tmp_path, _xlsx(tmp_path / "x.xlsx", cells), allow=True)
    assert not isinstance(refused.value, S.OnlineDataQuestion)


def test_create_multiple_reports_them_for_a_question(tmp_path, monkeypatch):
    def fake(source, target, *, allow_online=False):
        S.safe_copy(source, tmp_path, allow_online=allow_online)
        target.write_bytes(b"%PDF-1.4\n")

    monkeypatch.setattr(batch.office, "to_pdf", fake)
    monkeypatch.setattr(batch.office, "app_for", lambda path: "excel")
    (tmp_path / "in").mkdir()
    source = _stocks(tmp_path / "in")
    first = batch.create_multiple([source], tmp_path / "out")
    assert first[0].output is None and first[0].online
    again = batch.create_multiple([source], tmp_path / "out", allow_online=True)
    assert again[0].output is not None


def test_the_command_line_needs_its_flag(tmp_path, monkeypatch):
    def fake(source, target, *, allow_online=False):
        S.safe_copy(source, tmp_path, allow_online=allow_online)
        target.write_bytes(b"%PDF-1.4\n")

    monkeypatch.setattr(batch.office, "to_pdf", fake)
    monkeypatch.setattr(batch.office, "app_for", lambda path: "excel")
    (tmp_path / "in").mkdir()
    source = _stocks(tmp_path / "in")
    result = run("create", {"files": [str(source)], "folder": str(tmp_path / "out")}, Context())
    assert result["files"][0]["output"] is None and "--allow-online-data" in result["files"][0]["error"]
    result = run("create", {"files": [str(source)], "folder": str(tmp_path / "out"), "allow_online_data": True},
                 Context())
    assert result["files"][0]["output"]
    monkeypatch.setattr(managed, "reason", lambda: "it is joined to X")
    result = run("create", {"files": [str(source)], "folder": str(tmp_path / "out2"), "allow_online_data": True},
                 Context())
    assert result["files"][0]["output"] is None and "wasn't used" in result["note"]


def test_reason_can_be_decided_for_tests(monkeypatch):
    monkeypatch.setenv("PLANETPDF_MANAGED", "1")
    assert managed.reason()
    monkeypatch.setenv("PLANETPDF_MANAGED", "0")
    assert managed.reason() == ""


def test_a_users_own_variable_can_only_make_an_installed_copy_stricter(monkeypatch):
    """Review 2026-12-11, finding 7: PLANETPDF_MANAGED=0 turned a domain-joined computer's refusal
    into a question in the installed program."""
    import sys

    from planetpdf.core import managed

    monkeypatch.setattr(managed, "_found", lambda: "it is joined to the EXAMPLE domain")
    monkeypatch.setenv("PLANETPDF_MANAGED", "0")
    assert managed.reason() == ""  # (from source: the tests)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert managed.reason() == "it is joined to the EXAMPLE domain"
    monkeypatch.setenv("PLANETPDF_MANAGED", "1")
    monkeypatch.setattr(managed, "_found", lambda: "")
    assert managed.reason() == "it is managed by your organization"
