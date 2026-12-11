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
             "'stop'", "'uninstall'", "TakeOwnershipInside;", "EmptyFolder(App)", "TidyFolder;"]
    places = [prepare.index(step) for step in order]
    assert places == sorted(places)
    assert "if not FolderProtected then" in prepare  # (refused, never installed open)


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
