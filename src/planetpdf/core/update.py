"""Updates: check a web server for a newer PlanetPDF, download it, install it.

**On the server** (one folder, made by ``scripts/release_update.py publish``):

* ``latest.json``: ``{"app": "PlanetPDF", "version": "1.2.0", "file": "PlanetPDF-1.2.0.zip",
  "size": …, "sha256": "…", "notes": "…", "published": "2026-10-04"}``
* ``latest.json.sig``: an Ed25519 signature of those exact bytes (base64). Only the holder
  of the private key (kept off the server, never in the project) can make one; PlanetPDF
  carries the public key (``resources/update/update_key.pub``). A changed or stolen server
  can't push a program: an unsigned / wrongly signed file is refused, and so is a download
  whose size or SHA-256 differs from the signed file.
* the zip: the one-folder build (``PlanetPDF.exe`` and its files at the top).

**Installed** (per machine, e.g. ``C:\\Program Files\\PlanetPDF``)::

    PlanetPDF.exe          the launcher: starts versions/<current>/PlanetPDF.exe
    current.txt            "1.2.0"
    update.json            optional {"url": "https://…/"}: where to look (set by IT)
    versions/1.1.0/…       still used by anyone who hasn't restarted (terminal server)
    versions/1.2.0/…

A new version goes into a folder of its own, so nothing in use is ever overwritten; old
folders are removed once nobody runs them (a folder in use can't be renamed on Windows).

**Mac app** (2026-10-10): the server folder also holds ``latest-macos.json`` (+ ``.sig``,
``"platform": "macos"``) for a zip of ``PlanetPDF.app`` made with ``ditto`` (it keeps the
app's symbolic links and code signature). The installed copy is the app bundle itself
(e.g. ``/Applications/PlanetPDF.app``): the new app is unpacked beside it and swapped in
whole (a running program on macOS keeps its files when the bundle is renamed).

**Linux**: one manifest per processor
and package kind, ``latest-linux-<x86_64|arm64>-<appimage|deb|rpm>.json``, naming that file. The
build writes the kind into ``package-kind`` beside the program. An AppImage replaces its own file
(``$APPIMAGE``; the running copy keeps the old one open, so it's done as PlanetPDF closes); a
.deb / .rpm is installed by the installing step as root (``pkexec``: the system asks for an
administrator's password) with ``dpkg -i`` / ``rpm -U``, after the same signature and checksum
checks.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform as _machine
import re
import shutil
import sys
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from planetpdf import APP_NAME
from planetpdf.core.progress import report

KIND_FILE = "package-kind"  # Linux: "appimage", "deb" or "rpm", beside the program (scripts/build_linux.py)
LINUX_KINDS = ("appimage", "deb", "rpm")


def package_kind(program_dir: Path | None = None) -> str | None:
    """How this Linux copy was installed (None: from source, or not Linux)."""
    if program_dir is None:
        if not getattr(sys, "frozen", False):
            return None
        program_dir = Path(sys.executable).resolve().parent
    try:
        kind = (program_dir / KIND_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return kind if kind in LINUX_KINDS else None


def platform_name(system: str = sys.platform, machine: str | None = None, kind: str | None = None) -> str:
    """"windows", "macos", or "linux-<x86_64|arm64>[-<appimage|deb|rpm>]": which build fits this copy."""
    if system == "darwin":
        return "macos"
    if system == "win32":
        return "windows"
    machine = (machine if machine is not None else _machine.machine()).lower()
    name = "linux-arm64" if machine in ("aarch64", "arm64") else "linux-x86_64"
    return f"{name}-{kind}" if kind else name


def linux_target(path: Path) -> tuple[str, str]:
    """(processor, kind) of a built Linux package, from its name: PlanetPDF-1.2-aarch64.AppImage,
    planetpdf_1.2_arm64.deb, planetpdf-1.2-1.aarch64.rpm."""
    kind = {".appimage": "appimage", ".deb": "deb", ".rpm": "rpm"}.get(path.suffix.lower())
    if kind is None:
        raise ValueError(f"{path.name} isn't an AppImage, .deb or .rpm")
    stem = path.name[: -len(path.suffix)]
    machine = re.split(r"[-_.]", stem)[-1]
    return platform_name("linux", machine), kind


PLATFORM = platform_name(kind=package_kind()) if sys.platform.startswith("linux") else platform_name()


def manifest_name(platform: str) -> str:
    return {"macos": "latest-macos.json", "windows": "latest.json"}.get(platform, f"latest-{platform}.json")


MANIFEST = manifest_name(PLATFORM)
SIGNATURE = MANIFEST + ".sig"
APP_BUNDLE = f"{APP_NAME}.app"
EXE_NAME = "PlanetPDF.exe" if sys.platform == "win32" else "PlanetPDF"
CURRENT_FILE = "current.txt"
CONFIG_FILE = "update.json"
URL_ENV_VAR = "PLANETPDF_UPDATE_URL"
VERSIONS = "versions"
TIMEOUT = 30  # seconds for the check
CHUNK = 256 * 1024


class UpdateError(Exception):
    """Shown to the user as is."""


@dataclass(frozen=True)
class Release:
    version: str
    file: str
    size: int
    sha256: str
    notes: str = ""
    published: str = ""


@dataclass(frozen=True)
class SignedRelease:
    """The release with the exact manifest bytes and signature, so the elevated helper can
    check them again itself (it trusts nothing it's handed)."""
    release: Release
    manifest: bytes
    signature: bytes


def parse_version(text: str) -> tuple[int, ...]:
    parts = re.findall(r"\d+", text)
    if not parts:
        raise UpdateError(f"“{text}” isn't a version number.")
    return tuple(int(p) for p in parts)


def is_newer(candidate: str, current: str) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


# --- keys and signatures ------------------------------------------------------------------------

def key_path() -> Path:
    from planetpdf.core.resources import resources_dir

    return resources_dir() / "update" / "update_key.pub"


def public_key(path: Path | None = None):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    path = path or key_path()
    try:
        raw = base64.b64decode(path.read_text(encoding="ascii").strip())
        return Ed25519PublicKey.from_public_bytes(raw)
    except FileNotFoundError:
        raise UpdateError("This copy of PlanetPDF has no update key, so it can't check that an update is genuine.") \
            from None
    except ValueError as exc:
        raise UpdateError(f"PlanetPDF's update key is damaged: {exc}") from exc


def verify(manifest: bytes, signature: bytes, key) -> Release:
    """The release the manifest describes, if its signature is good; else UpdateError."""
    from cryptography.exceptions import InvalidSignature

    try:
        key.verify(base64.b64decode(signature.strip()), manifest)
    except (InvalidSignature, ValueError):
        raise UpdateError("The update on the server isn't signed with PlanetPDF's update key, so it wasn't installed.") from None
    try:
        data = json.loads(manifest.decode("utf-8"))
        if data.get("app") != APP_NAME:
            raise ValueError(f"it's for {data.get('app')!r}")
        if data.get("platform", "windows") != PLATFORM:
            raise ValueError(f"it's for {data.get('platform')}, not {PLATFORM}")
        file = str(data["file"])
        if "/" in file or "\\" in file or file.startswith("."):
            raise ValueError(f"odd file name {file!r}")
        release = Release(str(data["version"]), file, int(data["size"]), str(data["sha256"]).lower(),
                          str(data.get("notes", "")), str(data.get("published", "")))
        parse_version(release.version)
    except (ValueError, KeyError, TypeError) as exc:
        raise UpdateError(f"The update information on the server can't be read ({exc}).") from exc
    return release


def sign(manifest: bytes, private_key) -> bytes:
    return base64.b64encode(private_key.sign(manifest)) + b"\n"


# --- the server -----------------------------------------------------------------------------------

Opener = Callable[[str, int], "urllib.response.addinfourl"]


def _open(url: str, timeout: int):
    if not url.lower().startswith("https://"):
        raise UpdateError(f"Updates are only fetched over HTTPS (not “{url}”).")
    request = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}-updater", "Cache-Control": "no-cache"})
    return urllib.request.urlopen(request, timeout=timeout)


def _url(base: str, name: str) -> str:
    return base.rstrip("/") + "/" + name


def _read(opener: Opener, url: str, limit: int = 1 << 20) -> bytes:
    try:
        with opener(url, TIMEOUT) as response:
            data = response.read(limit + 1)
    except UpdateError:
        raise
    except Exception as exc:  # (no network, 404, certificate problem…)
        raise UpdateError(f"PlanetPDF couldn't reach the update server ({_reason(exc)}).") from exc
    if len(data) > limit:
        raise UpdateError("The update information on the server is far too large.")
    return data


def _reason(exc: Exception) -> str:
    reason = getattr(exc, "reason", None)
    code = getattr(exc, "code", None)
    return f"HTTP {code}" if code else str(reason or exc)


def check(base_url: str, current: str, *, key=None, opener: Opener = _open) -> SignedRelease | None:
    """The newer release on the server, or None when this is the latest."""
    if not base_url.strip():
        raise UpdateError("No update server address is set.")
    manifest = _read(opener, _url(base_url, MANIFEST))
    signature = _read(opener, _url(base_url, SIGNATURE), 4096)
    release = verify(manifest, signature, key or public_key())
    if not is_newer(release.version, current):
        return None
    return SignedRelease(release, manifest, signature)


def download(base_url: str, signed: SignedRelease, folder: Path, progress=None, *,
             opener: Opener = _open) -> Path:
    """The release's zip in ``folder``, checked against the signed size and SHA-256.
    ``progress(done, total)`` counts bytes."""
    release = signed.release
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / release.file
    if target.is_file() and _matches(target, release):
        report(progress, release.size, release.size)
        return target  # (downloaded already, e.g. by the automatic check)
    part = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    done = 0
    try:
        with opener(_url(base_url, release.file), TIMEOUT) as response, open(part, "wb") as out:
            while True:
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                done += len(chunk)
                if done > release.size:
                    raise UpdateError("The download is larger than the update information says: it was thrown away.")
                digest.update(chunk)
                out.write(chunk)
                if not report(progress, done, release.size):
                    raise UpdateCanceled()
    except (UpdateError, UpdateCanceled):
        part.unlink(missing_ok=True)
        raise
    except Exception as exc:
        part.unlink(missing_ok=True)
        raise UpdateError(f"The download didn't finish ({_reason(exc)}).") from exc
    if done != release.size or digest.hexdigest() != release.sha256:
        part.unlink(missing_ok=True)
        raise UpdateError("The downloaded update doesn't match its checksum: it was thrown away. Try again later.")
    os.replace(part, target)
    (folder / MANIFEST).write_bytes(signed.manifest)
    (folder / SIGNATURE).write_bytes(signed.signature)
    return target


class UpdateCanceled(Exception):
    pass


def _matches(path: Path, release: Release) -> bool:
    if path.stat().st_size != release.size:
        return False
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest() == release.sha256


def downloaded(folder: Path, current: str, *, key=None) -> tuple[SignedRelease, Path] | None:
    """An update downloaded earlier and still good (signed, newer, checksum), else None."""
    try:
        manifest = (folder / MANIFEST).read_bytes()
        signature = (folder / SIGNATURE).read_bytes()
        release = verify(manifest, signature, key or public_key())
    except (OSError, UpdateError):
        return None
    path = folder / release.file
    if not is_newer(release.version, current) or not path.is_file() or not _matches(path, release):
        return None
    return SignedRelease(release, manifest, signature), path


# --- installing -----------------------------------------------------------------------------------

def install_root(executable: Path | None = None) -> Path | None:
    """The folder holding ``versions/`` when this copy runs from one, the Mac app bundle
    when it runs from one, else None (a plain build or the source code: nothing to update
    in place)."""
    exe = Path(executable or sys.executable).resolve()
    version_dir = exe.parent
    kind = package_kind(version_dir) if (getattr(sys, "frozen", False) or executable is not None) else None
    if kind == "appimage":
        image = os.environ.get("APPIMAGE", "")
        return Path(image) if image and Path(image).is_file() else None
    if kind in ("deb", "rpm"):
        return version_dir  # (/opt/planetpdf)
    if getattr(sys, "frozen", False) or executable is not None:
        if version_dir.parent.name == VERSIONS:
            return version_dir.parent.parent
        bundle = version_dir.parent.parent  # PlanetPDF.app/Contents/MacOS/PlanetPDF
        if version_dir.name == "MacOS" and version_dir.parent.name == "Contents" and bundle.suffix == ".app":
            return bundle
    return None


def is_app_bundle(root: Path) -> bool:
    return root.suffix == ".app"


def is_appimage(root: Path) -> bool:
    return root.suffix.lower() == ".appimage" or (root.is_file() and root.name != EXE_NAME)


def linux_package(root: Path) -> str | None:
    """"deb" / "rpm" when ``root`` is a Linux package's program folder."""
    kind = package_kind(root) if root.is_dir() else None
    return kind if kind in ("deb", "rpm") else None


def bundle_version(app: Path) -> str | None:
    """CFBundleShortVersionString from the app's Info.plist."""
    import plistlib

    try:
        with open(app / "Contents" / "Info.plist", "rb") as f:
            return str(plistlib.load(f).get("CFBundleShortVersionString") or "") or None
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None


def needs_admin(root: Path) -> bool:
    """Mac / AppImage: replacing it needs an administrator when its folder isn't writable. A Linux
    package always does (the package manager installs it)."""
    if linux_package(root):
        return True
    return not (os.access(root.parent, os.W_OK) and os.access(root, os.W_OK))


def elevation_refusal(root: Path | None) -> str:
    """Windows: why PlanetPDF won't run its own programs from ``root`` as administrator ("": it
    may). Security review 2026-11-27, finding 3: in a folder other users can change (a custom
    folder installed or updated by 1.0.6 or earlier, or one that already existed), any of its
    programs or DLLs could have been replaced, and the update's administrator step ran them; closing
    the folder afterwards didn't undo what was put there. Only PlanetPDF's installer, which comes
    from outside the folder, can put it right: so PlanetPDF asks for no administrator rights there,
    and says so."""
    if sys.platform != "win32" or root is None or is_app_bundle(root):
        return ""
    from planetpdf.core import windows_acl

    above = windows_acl.open_above(root)  # (review 2026-12-11, finding 5)
    if above:
        return (f"Other users of this computer can move a folder above PlanetPDF's ({above[0]}), so PlanetPDF's "
                "folder could have been replaced with one of theirs, and PlanetPDF won't run a program from it as "
                "administrator. Ask whoever looks after this computer to install PlanetPDF in Program Files.")
    found = windows_acl.open_in_tree(root)
    if not found:
        return ""
    return (f"PlanetPDF's folder can be changed by other users of this computer ({found[0]}), so a program "
            "in it could have been replaced, and PlanetPDF won't run one there as administrator. Ask whoever "
            "looks after this computer to run PlanetPDF's installer from the download page: it closes the "
            "folder and puts back PlanetPDF's own files.")


def user_may_install(root: Path) -> bool:
    """Whether this user can install an update of the copy at ``root``: one in a folder they can
    write, or as an administrator (who can approve the prompt). A standard user on a per-machine
    install, as on a terminal server, can't: PlanetPDF then only says a new version is out and
    doesn't download it (security review 2026-11-25; the ethos: downloads the user asks for)."""
    if sys.platform == "win32":
        from planetpdf.core import windows_elevate

        return windows_elevate.can_elevate()
    if not needs_admin(root):
        return True
    import grp

    try:
        names = {grp.getgrgid(gid).gr_name for gid in os.getgroups()}
    except (KeyError, OSError):
        names = set()
    return bool(names & {"admin", "sudo", "wheel"})


def _config(root: Path | None) -> dict:
    """``update.json`` next to the launcher (set by IT), or nothing."""
    if root is not None:
        try:
            read = json.loads((root / CONFIG_FILE).read_text(encoding="utf-8"))
            return read if isinstance(read, dict) else {}
        except (OSError, ValueError):
            pass
    return {}


def checks_off(root: Path | None) -> str:
    """Why this PlanetPDF doesn't check for updates ("" = it may): IT turned checks off for
    everyone on the computer, in ``update.json`` or with a policy."""
    from planetpdf.core import policy

    if _config(root).get("check") is False or not policy.current().allows("updates"):
        return "Updates of PlanetPDF on this computer are handled by your administrator."
    return ""


def configured_url(root: Path | None, default: str, *, even_if_off: bool = False) -> str:
    """``PLANETPDF_UPDATE_URL`` (tests set it empty: no test may reach the real server),
    then ``update.json`` next to the launcher (set by IT), then the built-in address.

    "" = this PlanetPDF doesn't check: IT turned checks off for everyone on the computer, with
    ``{"check": false}`` in ``update.json`` or with a policy (``core/policy.py``, "updates" off).
    ``even_if_off``: the address all the same, for IT's own update (``--install-updates``, a
    scheduled task) and for the voices' download, which has its own switch; turning checks off
    is about what users' PlanetPDF does by itself."""
    # (IT's "off" first: a user's own PLANETPDF_UPDATE_URL made the checks happen against the policy;
    # security review 2026-11-27, finding 14)
    if not even_if_off and checks_off(root):
        return ""
    if URL_ENV_VAR in os.environ:
        return os.environ[URL_ENV_VAR].strip()
    return str(_config(root).get("url", "")).strip() or default


def administrators_url(root: Path | None, default: str) -> str:
    """The address IT set (``update.json`` next to the launcher), else the built-in one: never a
    user's own ``PLANETPDF_UPDATE_URL``. Used for what a user's PlanetPDF fetches while IT has
    turned updates off (security review 2026-12-07, finding 9: "Download Natural Voices" asked the
    user's own address despite the policy)."""
    return str(_config(root).get("url", "")).strip() or default


def current_version(root: Path) -> str | None:
    if is_app_bundle(root):
        return bundle_version(root)
    if is_appimage(root) or linux_package(root):
        from planetpdf import __version__

        return __version__
    try:
        text = (root / CURRENT_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        text = ""
    if text and (root / VERSIONS / text / EXE_NAME).is_file():
        return text
    found = [d.name for d in _version_dirs(root)]
    return max(found, key=parse_version) if found else None


def _version_dirs(root: Path) -> Iterator[Path]:
    folder = root / VERSIONS
    if folder.is_dir():
        for d in folder.iterdir():
            if d.is_dir() and re.fullmatch(r"\d+(\.\d+)*", d.name) and (d / EXE_NAME).is_file():
                yield d


def apply(root: Path, zip_path: Path, manifest: bytes, signature: bytes, *, key=None, progress=None) -> str:
    """Install the update: checked again here (the helper trusts nothing it's handed),
    unpacked into ``versions/<version>``, made current; old versions nobody uses removed.
    Returns the version.

    Security review 2026-11-21: the download sits in the user's own folder, which other programs
    running as the user can change, so it is first copied somewhere only this step (as
    administrator) can write, and that copy is checked and installed (no swapping the file between
    the check and the unpacking). And an update never takes PlanetPDF back to an older version (a
    genuinely signed old release could bring back a problem fixed since)."""
    release = verify(manifest, signature, key or public_key())
    installed = current_version(root)
    if installed and is_newer(installed, release.version):
        raise UpdateError(f"PlanetPDF {installed} is installed and this update is the older version "
                          f"{release.version}, so it wasn't installed: updates never go back to an older version.")
    folder = _private_folder(root)
    try:
        private = folder / Path(release.file).name
        shutil.copyfile(zip_path, private)
        if not _matches(private, release):
            raise UpdateError("The downloaded update doesn't match its checksum, so it wasn't installed.")
        return _apply_checked(root, private, release, progress)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


INCOMING = ".incoming"  # (Windows: the update's private copy, inside versions/)


def _private_folder(root: Path) -> Path:
    """An empty folder only this process's user can write: inside the installed program's own
    folder on Windows (Program Files: administrators only), else a new private temporary folder
    (0700, owned by whoever runs this step: root when it runs as administrator)."""
    import tempfile

    if sys.platform == "win32" and not (is_app_bundle(root) or is_appimage(root) or linux_package(root)):
        versions = root / VERSIONS
        versions.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(versions / INCOMING, ignore_errors=True)  # (left by versions before 1.0.12)
        # a new name every time, made by this step: never a folder that was there before (security
        # review 2026-12-07, finding 1)
        return Path(tempfile.mkdtemp(prefix=INCOMING + "-", dir=versions))
    return Path(tempfile.mkdtemp(prefix="planetpdf-update-"))


def _named_current(root: Path) -> str:
    """The version ``current.txt`` names ("" when none): only an administrator's step (Setup, an
    update's installing step) writes it, unlike a version folder that may have been there before."""
    try:
        return (root / CURRENT_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _is_link(path: Path) -> bool:
    try:
        return path.is_symlink() or path.is_junction()
    except OSError:
        return False


def remove_completely(folder: Path) -> None:
    """``folder`` is gone afterwards, whatever was in it, or ``UpdateError``. A link (junction,
    symbolic link) is removed itself, never followed. The folder is first renamed to a new name, so
    nothing can be added to it while it is being removed."""
    import secrets

    if _is_link(folder):
        try:
            os.rmdir(folder) if folder.is_dir() else folder.unlink()
        except OSError:
            folder.unlink(missing_ok=True)
    elif folder.exists():
        aside = folder.with_name(f"{folder.name}.old-{secrets.token_hex(4)}")
        try:
            os.replace(folder, aside)
        except OSError as exc:
            raise UpdateError(f"The folder {folder} was already there and couldn't be removed ({exc}), so the "
                              "update wasn't installed. Close every PlanetPDF and try again, or run PlanetPDF's "
                              "installer.") from exc
        shutil.rmtree(aside, ignore_errors=True)
    if folder.exists() or _is_link(folder):
        raise UpdateError(f"The folder {folder} was already there and couldn't be removed, so the update "
                          "wasn't installed.")


def _apply_checked(root: Path, zip_path: Path, release: Release, progress=None) -> str:
    if is_app_bundle(root):
        return _apply_app(root, zip_path, release, progress)
    if is_appimage(root):
        return _apply_appimage(root, zip_path, release, progress)
    if linux_package(root):
        return _apply_package(linux_package(root), zip_path, release, progress)
    versions = root / VERSIONS
    versions.mkdir(parents=True, exist_ok=True)
    target = versions / release.version
    # A version folder already there is used only when it is the version current.txt names (put in
    # place by an earlier administrator's step). Any other one could have been made by anyone while
    # the folder was open, with programs or DLLs of their own in it, which this step (as
    # administrator) would then have started (security review 2026-12-07, finding 1): it is
    # removed completely, or the update stops, and the update is unpacked into a new folder.
    keep = _named_current(root) == release.version and (target / EXE_NAME).is_file() and not _is_link(target)
    if not keep:
        remove_completely(target)
        # A plain new folder, not tempfile.mkdtemp: since Python 3.13 that gives a folder on Windows
        # permissions for administrators only, which the rename keeps, so users couldn't start the new
        # version and the protected reader couldn't read its own program (review 2026-12-11, finding 1).
        staging = _new_folder(versions, f"{release.version}.partial-")
        try:
            with zipfile.ZipFile(zip_path) as archive:
                members = archive.infolist()
                for n, member in enumerate(members):
                    destination = (staging / member.filename).resolve()
                    if not destination.is_relative_to(staging.resolve()):
                        raise UpdateError(f"The update holds a file outside its folder ({member.filename}).")
                    archive.extract(member, staging)
                    report(progress, n + 1, len(members))
            if not (staging / EXE_NAME).is_file():
                raise UpdateError(f"The update has no {EXE_NAME}, so it wasn't installed.")
            remove_completely(target)  # (nothing may have appeared there meanwhile)
            _move_into_place(staging, target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)  # (gone already when it was moved into place)
    said = share_version_folder(target)
    if said:
        _log_quietly(root, said)
    tmp = root / (CURRENT_FILE + ".new")
    tmp.write_text(release.version + "\n", encoding="utf-8")
    os.replace(tmp, root / CURRENT_FILE)
    update_root_files(root, target / ROOT_FILES)
    remove_old_versions(root, keep={release.version})
    return release.version


def _new_folder(parent: Path, prefix: str) -> Path:
    """A folder made now under ``parent`` with a new random name (never one that was there before),
    taking ``parent``'s permissions."""
    import secrets

    while True:
        folder = parent / f"{prefix}{secrets.token_hex(6)}"
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            continue


def share_version_folder(folder: Path) -> str:
    """Windows, as administrator: a version folder that only administrators can open (unpacked by
    PlanetPDF 1.0.12 to 1.0.16, which used ``tempfile.mkdtemp``) takes the install folder's
    permissions again, so every user can start PlanetPDF and its protected reader can read its own
    program. Returns what it did, for the log ("" = nothing to do). Never stops the update."""
    if sys.platform != "win32" or not folder.is_dir():
        return ""
    from planetpdf.core import windows_acl

    try:
        opened = windows_acl.open_to_users(folder)
    except Exception as exc:  # noqa: BLE001
        return f"WARNING: whether users can open {folder} couldn't be checked: {exc}"
    if opened is None:
        return ""
    if opened:
        return f"{folder} could be opened by administrators only; it now has the install folder's permissions"
    return (f"WARNING: {folder} can be opened by administrators only and its permissions couldn't be reset. "
            "Run PlanetPDF's installer to repair it.")


MOVE_TRIES = 20  # (half a second apart: about 10 seconds)


def _move_into_place(staging: Path, target: Path, *, tries: int = MOVE_TRIES, pause: float = 0.5) -> None:
    """Renames the unpacked folder to its version's name. Windows refuses to rename a folder while
    anything has a file in it open, and virus scanners and the search indexer open freshly written
    files for a moment (seen as "Access is denied" renaming a ``.partial``
    folder). So the rename is tried again for a while, and if it still can't be done the
    files are copied instead (reading a file someone else has open is allowed), then the unpacked
    folder is removed. A copy that fails part way is removed, so no half version is left."""
    import time

    for attempt in range(tries):
        try:
            os.replace(staging, target)
            return
        except PermissionError:
            if attempt + 1 < tries:
                time.sleep(pause)
    _log_quietly(target.parent.parent,
                 f"the folder {staging.name} couldn't be renamed; copying it to {target.name} instead")
    shutil.rmtree(target, ignore_errors=True)
    try:
        shutil.copytree(staging, target)
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise
    shutil.rmtree(staging, ignore_errors=True)


def _log_quietly(root: Path, text: str) -> None:
    """A line in the install's update log; never stops the update."""
    try:
        from planetpdf.core import update_helper

        update_helper.log(update_helper.status_folder(root), text)
    except Exception:
        pass


# --- what lives beside versions/: the launchers and the print service (security review 2026-11-25:
# updates replaced only the program, so installs kept their first print service and launcher) ---

ROOT_FILES = "install-root"  # (in a Windows build's version folder: copies of the install folder's own programs)
PRINT_SERVICE = "PlanetPDFPrint"
LAUNCHERS = ("PlanetPDF.exe", "PlanetPDF.com")


def _sc(*args: str) -> str:
    """Windows' service control program, by its full path (this runs as administrator: never a
    program found on the PATH)."""
    import subprocess

    from planetpdf.core import windows_elevate

    sc = Path(windows_elevate.system_dir()) / "sc.exe"  # (asked of Windows, not read from SystemRoot)
    done = subprocess.run([str(sc), *args], capture_output=True, text=True, timeout=60,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return done.stdout


def _service_state() -> str:
    """"RUNNING", "STOPPED", …, or "" when the print service isn't installed."""
    import re

    found = re.search(r"STATE\s*:\s*\d+\s+(\w+)", _sc("query", PRINT_SERVICE))
    return found.group(1) if found else ""


def _stop_print_service() -> bool:
    """Stops the print service; True if it was running (to start it again)."""
    import time

    if _service_state() != "RUNNING":
        return False
    _sc("stop", PRINT_SERVICE)
    for _ in range(60):
        if _service_state() in ("STOPPED", ""):
            break
        time.sleep(0.5)
    return True


def _replace_file(new: Path, old: Path) -> None:
    """``old`` becomes ``new`` (a running program can be renamed on Windows, not overwritten: the
    old one is set aside as ``.old`` and removed when it can be)."""
    tmp = old.with_name(old.name + ".new")
    shutil.copy2(new, tmp)
    aside = old.with_name(old.name + ".old")
    if old.exists():
        aside.unlink(missing_ok=True)
        os.replace(old, aside)
    os.replace(tmp, old)
    try:
        aside.unlink(missing_ok=True)
    except OSError:
        pass  # (still running: removed by the next update)


def _same(a: Path, b: Path) -> bool:
    return b.is_file() and a.stat().st_size == b.stat().st_size and a.read_bytes() == b.read_bytes()


def _stale_parts(root: Path, source: Path) -> tuple[list[Path], list[str]]:
    """(the print service's files, the launchers' names) in ``root`` that differ from ``source``."""
    printer_new, printer = source / "printer", root / "printer"
    parts = []
    if printer_new.is_dir() and printer.is_dir():
        parts = [p for p in sorted(printer_new.iterdir()) if p.is_file() and not _same(p, printer / p.name)]
    launchers = [name for name in LAUNCHERS
                 if (source / name).is_file() and (root / name).is_file() and not _same(source / name, root / name)]
    return parts, launchers


def stale_root_files(root: Path, source: Path | None = None) -> list[str]:
    """Windows: which of the install folder's own programs (the launchers, the PlanetPDF printer's
    service) aren't the ones this version came with (``source``: its ``install-root`` folder).
    Empty when they are, or when this isn't such an install.

    Security list 2026-11-26, item 6: an update is installed by the version being replaced, and
    versions up to 1.0.6 replaced only the program, so an install updated from one of them kept
    its old print service and launcher. PlanetPDF says so when it starts (``ui/updates.py``) and
    an administrator can bring them up to date in one step (``update_helper`` ``--refresh-install``)."""
    if sys.platform != "win32" or root is None or is_app_bundle(root):
        return []
    if source is None:
        version = current_version(root)
        source = root / VERSIONS / str(version) / ROOT_FILES
    if not source.is_dir():
        return []
    parts, launchers = _stale_parts(root, source)
    return [f"printer\\{p.name}" for p in parts] + launchers


# (sc.exe's words for: start it again 5 seconds after it ends by itself, then after 30; a third
# time within a day, leave it; as planetpdf-printer-setup sets for new installs)
SERVICE_RECOVERY = ("reset=", "86400", "actions=", "restart/1000/restart/30000//1000")


def update_root_files(root: Path, source: Path) -> list[str]:
    """Windows: the install folder's launchers and print service from ``source`` (the new
    version's ``install-root``), where they differ. The print service's files are replaced while it
    runs (a running program can be renamed aside), and only then is it restarted, so it is stopped
    for a moment, not for the whole copy: an update cut off part way leaves it running (review
    2026-12-11: one cut off while the files were copied left printing off until an administrator
    started PlanetPDF). Returns what changed (for the log)."""
    if sys.platform != "win32" or not source.is_dir():
        return []
    changed = []
    for leftover in [*root.glob("*.old"), *(root / "printer").glob("*.old")]:
        try:
            leftover.unlink()
        except OSError:
            pass
    parts, launchers = _stale_parts(root, source)
    if parts:
        for part in parts:
            _replace_file(part, root / "printer" / part.name)
            changed.append(f"printer\\{part.name}")
        _sc("failure", PRINT_SERVICE, *SERVICE_RECOVERY)  # (Windows restarts it if it ever ends by itself)
        if any(part.name == PRINTER_SETUP for part in parts):
            record_printer_setup(root / "printer" / PRINTER_SETUP)
        if _stop_print_service():  # (running the old program, set aside: now the new one)
            _sc("start", PRINT_SERVICE)
    for name in launchers:
        _replace_file(source / name, root / name)
        changed.append(name)
    return changed


PRINTER_SETUP = "planetpdf-printer-setup.exe"
REGISTRY_KEY = r"SOFTWARE\Planet Networks\PlanetPDF"
PRINTER_SETUP_HASH = "PrinterSetupSha256"  # (Setup writes it too; the uninstaller checks its copy against it)


def record_printer_setup(program: Path) -> bool:
    """Windows, as administrator: the SHA-256 of the PlanetPDF printer's setup program now in the
    install folder, where only administrators write (HKLM). The uninstaller runs a private copy of
    that program only when the copy has this checksum, and otherwise removes the printer with
    Windows' own tools (security review 2026-12-07, finding 1: the uninstaller ran whatever was in
    the folder as administrator). Never in the way of the update."""
    if sys.platform != "win32":
        return False
    import hashlib

    from planetpdf.core import windows_elevate

    try:
        digest = hashlib.sha256(program.read_bytes()).hexdigest()
        windows_elevate.set_machine_string(REGISTRY_KEY, PRINTER_SETUP_HASH, digest)
        return True
    except OSError:
        return False


def print_service_stopped() -> bool:
    """Windows: the PlanetPDF printer is installed but its service isn't running (an update cut off
    part way, or stopped by hand). Anyone may ask."""
    if sys.platform != "win32":
        return False
    try:
        return _service_state() not in ("", "RUNNING", "START_PENDING")
    except Exception:  # noqa: BLE001 (sc.exe missing or slow: say nothing)
        return False


def ensure_printing() -> str:
    """Windows, as administrator, after an update: the PlanetPDF Print Service runs again if it is
    installed (the PlanetPDF printer component). An update stopped part way, after the service was
    stopped to replace its files, left it stopped, and with it the printer paused (the service
    pauses the printer while it isn't there and resumes it once it holds its pipe again). Returns
    what it did, for the log ("" = nothing to do)."""
    if sys.platform != "win32":
        return ""
    import time

    state = _service_state()
    if state in ("", "RUNNING"):
        return ""
    _sc("failure", PRINT_SERVICE, *SERVICE_RECOVERY)
    _sc("start", PRINT_SERVICE)
    for _ in range(20):
        if _service_state() == "RUNNING":
            return "the PlanetPDF Print Service was stopped and is running again (it resumes the printer)"
        time.sleep(0.5)
    return f"the PlanetPDF Print Service was {state.lower()} and didn't start again"


def remove_old_versions(root: Path, keep: set[str]) -> list[str]:
    """Delete version folders other than ``keep`` that nobody is running (a folder whose
    program is running can't be renamed on Windows: it's left for next time)."""
    removed = []
    for folder in list(_version_dirs(root)):
        if folder.name in keep:
            continue
        doomed = folder.with_name(folder.name + ".old")
        try:
            os.replace(folder, doomed)
        except OSError:
            continue  # (in use)
        shutil.rmtree(doomed, ignore_errors=True)
        removed.append(folder.name)
    # (and what an update stopped part way left: set-aside, half-unpacked, and private folders)
    for pattern in ("*.old", "*.old-*", "*.partial", "*.partial-*", INCOMING + "-*"):
        for leftover in (root / VERSIONS).glob(pattern):
            if _is_link(leftover):
                leftover.unlink(missing_ok=True)
            else:
                shutil.rmtree(leftover, ignore_errors=True)
    return removed


def _apply_app(app: Path, zip_path: Path, release: Release, progress=None) -> str:
    """Mac: unpack the new PlanetPDF.app beside the installed one, check it, swap it in."""
    import subprocess

    staging = app.parent / f".{app.stem}-update-{release.version}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    try:
        report(progress, 0, 3, "Unpacking")
        unpacked = subprocess.run([DITTO, "-x", "-k", str(zip_path), str(staging)], capture_output=True, text=True)
        if unpacked.returncode != 0:
            raise UpdateError(f"The update couldn't be unpacked ({unpacked.stderr.strip() or unpacked.returncode}).")
        new = staging / APP_BUNDLE
        if not (new / "Contents" / "MacOS" / EXE_NAME).is_file():
            raise UpdateError(f"The update has no {APP_BUNDLE}, so it wasn't installed.")
        report(progress, 1, 3, "Checking the app's signature")
        team = _team_id(app)
        checked = subprocess.run([CODESIGN, "--verify", "--deep", "--strict", str(new)], capture_output=True, text=True)
        if checked.returncode != 0:
            raise UpdateError(f"The new app's code signature isn't valid ({checked.stderr.strip()}), so it wasn't installed.")
        if team and _team_id(new) != team:
            raise UpdateError("The new app is signed by someone else, so it wasn't installed.")
        report(progress, 2, 3, "Replacing the app")
        old = app.with_name(f".{app.stem}-old.app")
        shutil.rmtree(old, ignore_errors=True)
        os.replace(app, old)
        try:
            os.replace(new, app)
        except OSError:
            os.replace(old, app)  # (put the old one back)
            raise
        shutil.rmtree(old, ignore_errors=True)
        report(progress, 3, 3, "Replacing the app")
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return release.version


def _apply_appimage(image: Path, new: Path, release: Release, progress=None) -> str:
    """Linux AppImage: the new one takes the old one's place (same name, so shortcuts keep
    working); the running copy keeps the old file open until it ends."""
    report(progress, 0, 1, "Replacing the AppImage")
    staging = image.with_name(f".{image.name}.update")
    shutil.copyfile(new, staging)
    staging.chmod(0o755)
    os.replace(staging, image)
    report(progress, 1, 1, "Replacing the AppImage")
    return release.version


PACKAGE_COMMANDS = {"deb": ["dpkg", "-i"], "rpm": ["rpm", "-U", "--replacepkgs"]}
# The installing step runs as root or administrator: the system's tools are started from the
# system's own folders, never from wherever a search path leads (security list 2026-11-26, item 10)
SYSTEM_FOLDERS = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
DITTO, CODESIGN = "/usr/bin/ditto", "/usr/bin/codesign"  # (macOS' own)


def system_tool(name: str) -> str:
    """The full path of one of the system's own tools. ``UpdateError`` when it has none."""
    for folder in SYSTEM_FOLDERS:
        candidate = Path(folder) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise UpdateError(f"This computer has no {name} to install the package with.")


def _apply_package(kind: str, package: Path, release: Release, progress=None) -> str:
    """Linux .deb / .rpm: installed by the system's package tool (the installing step runs as root)."""
    import subprocess

    report(progress, 0, 1, "Installing the package")
    tool, *options = PACKAGE_COMMANDS[kind]
    command = [system_tool(tool), *options, str(package)]
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip().splitlines()
        raise UpdateError(f"{tool} couldn't install it ({detail[-1] if detail else done.returncode}).")
    report(progress, 1, 1, "Installing the package")
    return release.version


def _team_id(app: Path) -> str | None:
    """The Apple Developer Team ID that signed the app (None: ad-hoc or unsigned)."""
    import subprocess

    info = subprocess.run([CODESIGN, "-dv", str(app)], capture_output=True, text=True)
    match = re.search(r"^TeamIdentifier=(\S+)$", info.stderr, re.MULTILINE)
    return match.group(1) if match and match.group(1) != "not" else None
