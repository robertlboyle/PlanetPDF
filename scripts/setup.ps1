# Creates (or rebuilds) the project virtual environment on this machine.
# Run once per computer, and again if the app or tests fail to start after switching machines:
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
#
# Uses uv (https://docs.astral.sh/uv/, MIT / Apache-2.0; `winget install astral-sh.uv`) when it is
# installed: the same hash-checked files as pip, installed in seconds. Without uv it falls back to
# pip and says so. Either way the venv's Python is the python.org 3.14 installed here (`py -3.14`),
# the interpreter the Windows build bundles.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Set-DropboxIgnored([string]$dir) {
    # .venv and .pytest_cache stay local; the marker is per machine (NTFS alternate stream).
    New-Item -ItemType Directory -Force $dir | Out-Null
    Set-Content -Path $dir -Stream com.dropbox.ignored -Value 1
}

function Find-Uv {
    $cmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    # winget puts it here; a shell started before the install doesn't have it on its PATH yet.
    $links = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links\uv.exe'
    if (Test-Path $links) { return $links }
    return $null
}

# The interpreter to build the venv from: python.org's 3.14, never a uv download.
$base = (& py -3.14 -c 'import sys; print(sys.executable)').Trim()
if (-not $base -or -not (Test-Path $base)) { throw 'Python 3.14 is not installed (py -3.14 found nothing).' }

if (Test-Path .venv) {
    Write-Host 'Removing existing .venv ...'
    Remove-Item -Recurse -Force .venv
}
Set-DropboxIgnored '.venv'
Set-DropboxIgnored '.pytest_cache'
$python = Join-Path $root '.venv\Scripts\python.exe'

$uv = Find-Uv
if ($uv) {
    Write-Host "Creating .venv with $base (uv $((& $uv --version) -replace '^uv ',''))..."
    & $uv venv .venv --python $base --allow-existing --no-python-downloads
    if ($LASTEXITCODE) { throw 'uv venv failed.' }
    # Exactly the files pinned (scripts\hash_requirements.py); uv checks every SHA-256 like pip.
    & $uv pip install --python $python --require-hashes -r requirements-dev.txt
    if ($LASTEXITCODE) { throw 'Installing requirements-dev.txt failed.' }
    & $uv pip install --python $python --no-deps -e .
    if ($LASTEXITCODE) { throw 'Installing PlanetPDF (editable) failed.' }
    & $uv pip check --python $python
    if ($LASTEXITCODE) { throw 'uv pip check found a problem.' }
} else {
    Write-Host 'uv is not installed (winget install astral-sh.uv), so pip is used: slower, same files.'
    Write-Host "Creating .venv with $base ..."
    & $base -m venv .venv
    # No pip self-upgrade: it is the step most likely to be broken by file locks.
    & $python -m pip install --no-compile --require-hashes -r requirements-dev.txt
    & $python -m pip install --no-compile --no-deps -e .
    & $python -m pip check
}
# The sandboxed reader runs from source in an AppContainer, which can't read the user's folders:
# let only its container read Python, .venv and src (scripts\sandbox_dev_access.py)
& $python scripts\sandbox_dev_access.py
Write-Host 'Done. Run tests with:  .venv\Scripts\python.exe -m pytest'
Write-Host 'Run the app with:      .venv\Scripts\python.exe -m planetpdf'
