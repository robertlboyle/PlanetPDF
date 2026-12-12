"""The Windows installer's script (packaging/PlanetPDF.iss): what the security reviews asked of it,
read from the script, and that it compiles (when Inno Setup is installed) on a tiny stand-in stage."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packaging" / "PlanetPDF.iss"


def _section(text: str, name: str) -> str:
    found = re.search(rf"^\[{name}\]\s*$(.*?)(?=^\[|\Z)", text, re.MULTILINE | re.DOTALL)
    return found.group(1) if found else ""


def _function(text: str, header: str) -> str:
    start = text.index(header)
    return text[start:text.index("\nend;", start)]


def test_uninstall_runs_nothing_from_the_install_folder():
    """Review 2026-12-07, finding 1: on a drive without permissions the uninstaller ran a program a
    user had put in PlanetPDF's folder, as administrator."""
    text = SCRIPT.read_text(encoding="utf-8")
    for line in _section(text, "UninstallRun").splitlines():
        if line.strip() and not line.lstrip().startswith(";"):
            assert "{app}" not in line and line.startswith('Filename: "{sys}\\')
    remove = _function(text, "procedure RemovePrinter;")
    assert "GetSHA256OfFile(Copied)" in remove and "{tmp}" in remove  # (a checked private copy only)


def test_uninstall_removes_only_the_spool_folder_the_service_recorded():
    """Finding 5: every ProgramData\\PlanetPDF-Spool-* folder went, and any user can make those."""
    text = SCRIPT.read_text(encoding="utf-8")
    deletes = [line for line in _section(text, "UninstallDelete").splitlines() if not line.lstrip().startswith(";")]
    assert not [line for line in deletes if "Spool" in line]
    assert "'SpoolFallback'" in text and "RegDeleteKeyIncludingSubkeys(HKEY_LOCAL_MACHINE_64, OurKey)" in text


def test_setup_checks_and_closes_the_folder_before_anything_is_copied():
    """Findings 1 and 2: another program's folder, a drive without permissions, and a folder that was
    open before are dealt with before the copy, not after."""
    prepare = _function(SCRIPT.read_text(encoding="utf-8"), "function PrepareToInstall(")
    order = ["IsPlanetPDFFolder(App)", "DriveKeepsPermissions(App)", "check-folder", "ProtectFolder;",
             "'stop'", "TakeOwnershipInside;", "SetFolderAside(App, Aside)", "EmptyFolder(Aside)", "TidyFolder;"]
    places = [prepare.index(step) for step in order]
    assert places == sorted(places)
    assert "if not FolderProtected then" in prepare  # (refused, never installed open)


def test_setup_refuses_a_folder_others_can_move_or_claim():
    """Review 2026-12-11, findings 5 and 6: a folder whose parent users could rename, and a folder of
    other software with an empty PlanetPDF.exe and current.txt in it."""
    text = SCRIPT.read_text(encoding="utf-8")
    prepare = _function(text, "function PrepareToInstall(")
    assert prepare.index("ParentsOpenMessage(App)") < prepare.index("check-folder")  # (before anything)
    assert "'check-parents" in _function(text, "function ParentsOpenMessage(")
    assert "ParentsOpenMessage(WizardDirValue)" in _function(text, "function NextButtonClick(")
    claimed = _function(text, "function IsPlanetPDFFolder(")
    assert "'InstallDir'" in claimed and "FileExists(Folder" not in claimed and "'\\current.txt'" not in claimed


def test_a_file_in_use_stops_setup_before_anything_is_removed():
    """Review 2026-12-11: in a folder that had been open, Setup removed the print service and the
    installed PlanetPDF, then stopped on a file it couldn't remove, leaving no PlanetPDF at all. Now
    the whole folder is moved aside in one step first; nothing is removed when that fails."""
    prepare = _function(SCRIPT.read_text(encoding="utf-8"), "function PrepareToInstall(")
    aside = prepare.index("if not SetFolderAside(App, Aside) then")
    refused = prepare.index("exit;", aside)
    assert prepare.rindex("RemovePrinterBeforeInstall") > refused  # (the service goes only after)
    assert prepare.index("EmptyFolder(") > refused and "EmptyFolder(App)" not in prepare


def test_removing_the_printer_says_when_it_could_not():
    """Review 2026-12-11: with the Print Spooler stopped, /COMPONENTS="main" removed the service but
    left the printer, pointing at a pipe no PlanetPDF service held."""
    text = SCRIPT.read_text(encoding="utf-8")
    remove = _function(text, "procedure RemovePrinterBeforeInstall;")
    assert "'uninstall'" in remove and "PrinterLeft" in remove
    assert "TellPrinterLeft;" in _function(text, "procedure CurStepChanged(")
    setup = (ROOT / "printer" / "src" / "bin" / "setup.rs").read_text(encoding="utf-8")
    start = setup.index("pub fn uninstall()")
    assert "SpoolerRunning::start()" in setup[start:setup.index("pub fn ", start + 1)]


@pytest.mark.skipif(sys.platform != "win32", reason="Inno Setup is Windows'")
def test_the_installer_script_compiles(tmp_path):
    iscc = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe"
    if not iscc.is_file():
        iscc = Path(shutil.which("ISCC") or "")
    if not iscc.is_file():
        pytest.skip("Inno Setup isn't installed")
    stage = tmp_path / "stage"
    (stage / "app" / "printer").mkdir(parents=True)
    (stage / "versions" / "9.9.9").mkdir(parents=True)
    shutil.copy(ROOT / "src" / "planetpdf" / "resources" / "icons" / "planetpdf.ico", stage / "app" / "PlanetPDF.ico")
    for stand_in in ("app/PlanetPDF.exe", "app/printer/planetpdf-printer-setup.exe", "versions/9.9.9/PlanetPDF.exe"):
        (stage / stand_in).write_bytes(b"stand-in")
    out = tmp_path / "out"
    done = subprocess.run([str(iscc), "/Q", "/DAppVersion=9.9.9", f"/DStage={stage}", f"/DOutput={out}",
                           "/DVoicesFile=PlanetPDF-Voices-Setup-1.0.0.exe", "/DVoicesSha256=" + "0" * 64,
                           "/DVoicesMB=436", str(SCRIPT)], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (out / "PlanetPDF-Setup-9.9.9.exe").is_file()
