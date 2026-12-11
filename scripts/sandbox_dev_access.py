"""Windows, running from source only: let the sandboxed reader's AppContainer read the folders it
needs (docs/SANDBOX-PLAN.md, Phase 0).

An installed PlanetPDF needs nothing: its folder grants "ALL APPLICATION PACKAGES" read and run
(PlanetPDF.iss). From source the reader runs Python from the user's own folders, which an
AppContainer can't read, so this grants **only the reader's container** (its own SID, not every
app) read and run on exactly three folders: the base Python, the project's .venv, and src.

    .venv\\Scripts\\python.exe scripts\\sandbox_dev_access.py           # grant
    .venv\\Scripts\\python.exe scripts\\sandbox_dev_access.py --remove  # take it back
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from planetpdf.core.sandbox import development_folders  # noqa: E402
from planetpdf.core.windows_sandbox import container_sid_text  # noqa: E402


def main() -> int:
    if sys.platform != "win32":
        print("Only needed on Windows.")
        return 0
    sid = container_sid_text()
    remove = "--remove" in sys.argv
    for n, folder in enumerate(development_folders(), 1):
        args = (["icacls", str(folder), "/remove:g", f"*{sid}", "/C", "/Q"] if remove else
                ["icacls", str(folder), "/grant", f"*{sid}:(OI)(CI)RX", "/C", "/Q"])
        print(f"Folder {n} of {len(development_folders())}: {'removing' if remove else 'granting'} read for the "
              f"reader's container on {folder}", flush=True)
        result = subprocess.run(args, capture_output=True, text=True)
        if result.returncode:
            print(result.stdout + result.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
