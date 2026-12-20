from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Optional, Tuple

import requests
import wx

from .config import ConfigStore
from .i18n import _
from .version import APP_NAME, APP_USER_AGENT, APP_VERSION


FORGEJO_HOST = "git.serrebiradio.com"
FORGEJO_OWNER = "serrebi"
FORGEJO_REPO = "Plexible"
APP_EXE_NAME = "Plexible.exe"
UPDATE_MANIFEST_NAME = "Plexible-update.json"
TRUSTED_SIGNING_THUMBPRINTS = {
    "FB99DDCECA07B170E0A950F0C780AD899D28D770",
}

_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)(?:\.(\d+))?$")


class UpdateError(RuntimeError):
    pass


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    asset_name: str
    download_url: str
    sha256: str
    published_at: str
    notes: str = ""
    signing_thumbprints: Tuple[str, ...] = ()


def _parse_version(version: str) -> Tuple[int, int, int]:
    match = _VERSION_RE.match(version.strip())
    if not match:
        raise ValueError(_("Unsupported version format: {version}", version=version))
    major = int(match.group(1))
    minor = int(match.group(2))
    patch = int(match.group(3) or 0)
    return major, minor, patch


def _normalize_version(version: str) -> str:
    major, minor, patch = _parse_version(version)
    return f"{major}.{minor}.{patch}"


def _is_newer(candidate: str, current: str) -> bool:
    return _parse_version(candidate) > _parse_version(current)


def _get_update_root() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / "AppData" / "Local"
    return root / APP_NAME / "updates"


def _safe_extract(archive: zipfile.ZipFile, target_dir: Path) -> None:
    target_dir = target_dir.resolve()
    for member in archive.infolist():
        member_path = (target_dir / member.filename).resolve()
        if member_path != target_dir and target_dir not in member_path.parents:
            raise UpdateError(_("Update archive contains an unsafe path."))
    archive.extractall(target_dir)


def _find_app_dir(staging_dir: Path) -> Path:
    if (staging_dir / APP_EXE_NAME).exists():
        return staging_dir
    subdirs = [p for p in staging_dir.iterdir() if p.is_dir()]
    for candidate in subdirs:
        if (candidate / APP_EXE_NAME).exists():
            return candidate
    raise UpdateError(_("Updated {exe_name} not found in extracted files.", exe_name=APP_EXE_NAME))


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _normalize_thumbprint(value: Optional[str]) -> str:
    if not value:
        return ""
    return value.replace(" ", "").strip().upper()


def _normalize_thumbprints(values: Iterable[str]) -> Tuple[str, ...]:
    normalized = {_normalize_thumbprint(value) for value in values if value}
    normalized.discard("")
    return tuple(sorted(normalized))


def _env_thumbprints() -> Tuple[str, ...]:
    raw = os.environ.get("PLEXIBLE_TRUSTED_SIGNING_THUMBPRINTS", "")
    if not raw:
        return ()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _win_verify_trust(exe_path: Path) -> int:
    """Get the native verification error, without UI or online revocation checks.

    PowerShell collapses untrusted roots and invalid signatures to UnknownError.
    Only CERT_E_UNTRUSTEDROOT may be ignored for an explicitly pinned publisher.
    """
    class GUID(ctypes.Structure):
        _fields_ = [("data", ctypes.c_ubyte * 16)]

    class FileInfo(ctypes.Structure):
        _fields_ = [("cbStruct", wintypes.DWORD), ("pcwszFilePath", wintypes.LPCWSTR),
                    ("hFile", wintypes.HANDLE), ("pgKnownSubject", ctypes.POINTER(GUID))]

    class TrustData(ctypes.Structure):
        _fields_ = [("cbStruct", wintypes.DWORD), ("pPolicyCallbackData", ctypes.c_void_p),
                    ("pSIPClientData", ctypes.c_void_p), ("dwUIChoice", wintypes.DWORD),
                    ("fdwRevocationChecks", wintypes.DWORD), ("dwUnionChoice", wintypes.DWORD),
                    ("pFile", ctypes.POINTER(FileInfo)), ("dwStateAction", wintypes.DWORD),
                    ("hWVTStateData", wintypes.HANDLE), ("pwszURLReference", wintypes.LPCWSTR),
                    ("dwProvFlags", wintypes.DWORD), ("dwUIContext", wintypes.DWORD),
                    ("pSignatureSettings", ctypes.c_void_p)]

    action = GUID.from_buffer_copy(uuid.UUID("00aac56b-cd44-11d0-8cc2-00c04fc295ee").bytes_le)
    file_info = FileInfo(cbStruct=ctypes.sizeof(FileInfo), pcwszFilePath=str(exe_path.resolve()))
    data = TrustData(cbStruct=ctypes.sizeof(TrustData), dwUIChoice=2, dwUnionChoice=1,
                     pFile=ctypes.pointer(file_info), dwStateAction=1, dwProvFlags=0x1010)
    verify = ctypes.WinDLL("wintrust").WinVerifyTrust
    verify.argtypes = [wintypes.HWND, ctypes.POINTER(GUID), ctypes.POINTER(TrustData)]
    verify.restype = wintypes.LONG
    try:
        return int(verify(None, ctypes.byref(action), ctypes.byref(data))) & 0xFFFFFFFF
    finally:
        data.dwStateAction = 2  # WTD_STATEACTION_CLOSE releases provider state.
        verify(None, ctypes.byref(action), ctypes.byref(data))


def _verify_authenticode(exe_path: Path, allowed_thumbprints: Iterable[str]) -> None:
    allowed = set(_normalize_thumbprints(allowed_thumbprints))
    literal_path = str(exe_path).replace("'", "''")
    command = (
        "$sig = Get-AuthenticodeSignature -LiteralPath "
        f"'{literal_path}'; "
        "$thumb = $null; "
        "if ($sig.SignerCertificate) { $thumb = $sig.SignerCertificate.Thumbprint }; "
        "$obj = [pscustomobject]@{ Status = $sig.Status.ToString(); StatusMessage = $sig.StatusMessage; Thumbprint = $thumb }; "
        "$obj | ConvertTo-Json -Compress"
    )
    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        check=False,
        # PowerShell 7 sets PSModulePath to its own module folders; Windows
        # PowerShell 5.1 inheriting it cannot load Microsoft.PowerShell.Security,
        # so Get-AuthenticodeSignature fails and every update looks unsigned.
        env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"},
    )
    if result.returncode != 0:
        raise UpdateError(
            _(
                "Authenticode verification failed: {details}",
                details=result.stderr.strip() or result.stdout.strip(),
            )
        )
    payload = (result.stdout or "").strip()
    try:
        data = json.loads(payload) if payload else {}
    except json.JSONDecodeError as exc:
        raise UpdateError(
            _(
                "Authenticode verification failed: {details}",
                details=payload or _("Invalid signature output."),
            )
        ) from exc
    status = str(data.get("Status") or "").strip()
    status_message = str(data.get("StatusMessage") or "").strip()
    thumbprint = _normalize_thumbprint(data.get("Thumbprint"))
    if thumbprint and thumbprint in allowed:
        if status.lower() in {"valid", "nottrusted"}:
            return
        if status.lower() == "unknownerror":
            try:
                if _win_verify_trust(exe_path) == 0x800B0109:  # CERT_E_UNTRUSTEDROOT
                    return
            except (OSError, AttributeError) as exc:
                raise UpdateError(_("Unable to verify the update signature: {error}", error=exc)) from exc
    message = _("Authenticode status was {status}.", status=status or _("Unknown"))
    if status_message:
        message = f"{message} {status_message}"
    if thumbprint:
        message = _("{message} (thumbprint {thumbprint})", message=message, thumbprint=thumbprint)
    raise UpdateError(message)


def _launch_helper(
    helper: Path, install_dir: Path, staging_dir: Path, backup_dir: Path, exe_name: str, pid: int
) -> subprocess.Popen:
    """Start the batch file that replaces the app once process ``pid`` has ended."""
    arguments = " ".join(f'"{value}"' for value in (helper, install_dir, staging_dir, backup_dir, exe_name, pid))
    # One string, not a list: cmd removes the outer quotes of what follows /c, so
    # a list lost the quotes around a path containing a space.
    # shortcut: "%NAME%" in a folder name is still expanded by cmd; drop the batch file if that ever matters.
    return subprocess.Popen(f'cmd /d /s /c "{arguments}"', creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def remove_old_update_files() -> None:
    """Delete downloads, unpacked copies and backups left by earlier updates (about 280 MB each)."""
    # Another Plexible window may be downloading an update right now.
    cutoff = time.time() - 3600
    root = _get_update_root()
    for path in [*root.glob("downloads/*"), *root.glob("staging/*"), *root.glob("backup/*")]:
        try:
            if path.stat().st_mtime > cutoff:
                continue
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
        except OSError as exc:
            print(f"[Updater] Unable to remove {path}: {exc}")


STORE_UPDATES_URL = "ms-windows-store://downloadsandupdates"


def store_app_id() -> str:
    """This copy's Windows app id when the Microsoft Store installed it, else "".

    The Store installs apps as MSIX packages. Such a copy cannot replace its own files, and
    Windows ignores the file associations it writes: the Store updates it, and its package
    manifest lists what it opens.
    """
    if sys.platform != "win32":
        return ""
    import ctypes

    length = ctypes.c_uint32(256)
    name = ctypes.create_unicode_buffer(length.value)
    failed = ctypes.windll.kernel32.GetCurrentApplicationUserModelId(ctypes.byref(length), name)
    return "" if failed else name.value


class UpdateManager:
    def __init__(
        self,
        parent: wx.Window,
        config: ConfigStore,
        *,
        status_callback: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._parent = parent
        self._config = config
        self._status_callback = status_callback
        self._check_thread: Optional[threading.Thread] = None
        self._update_thread: Optional[threading.Thread] = None
        self._busy_info: Optional[wx.BusyInfo] = None
        self._auto_check_scheduled = False

    def is_auto_check_enabled(self) -> bool:
        return not store_app_id() and self._config.get_auto_check_updates()

    def set_auto_check_enabled(self, enabled: bool) -> None:
        self._config.set_auto_check_updates(enabled)

    def clean_up_in_background(self) -> None:
        if self._is_frozen() and sys.platform == "win32":
            threading.Thread(target=remove_old_update_files, name="PlexibleUpdateCleanup", daemon=True).start()

    def schedule_auto_check(self, delay_ms: int = 2500) -> None:
        if self._auto_check_scheduled or not self.is_auto_check_enabled():
            return
        self._auto_check_scheduled = True
        wx.CallLater(delay_ms, self.check_for_updates, False)

    def check_for_updates(self, interactive: bool = True) -> None:
        if store_app_id():
            if interactive:
                os.startfile(STORE_UPDATES_URL)
            return
        if self._check_thread and self._check_thread.is_alive():
            if interactive:
                self._show_message(_("An update check is already running."))
            return

        def worker() -> None:
            try:
                info = self._fetch_latest_update()
            except Exception as exc:  # noqa: BLE001
                wx.CallAfter(self._handle_check_error, exc, interactive)
                return
            wx.CallAfter(self._handle_check_result, info, interactive)

        self._check_thread = threading.Thread(target=worker, name="PlexibleUpdateCheck", daemon=True)
        self._check_thread.start()
        if interactive:
            self._set_status(_("Checking for updates..."))

    def _handle_check_error(self, exc: Exception, interactive: bool) -> None:
        self._set_status("")
        if interactive:
            self._show_message(_("Unable to check for updates:\n{error}", error=exc), icon=wx.ICON_ERROR)

    def _handle_check_result(self, info: UpdateInfo, interactive: bool) -> None:
        self._set_status("")
        current_version = _normalize_version(APP_VERSION)
        if _is_newer(info.version, current_version):
            self._prompt_for_update(info)
            return
        if interactive:
            self._show_message(_("Plexible is up to date (v{version}).", version=current_version))

    def _prompt_for_update(self, info: UpdateInfo) -> None:
        current_version = _normalize_version(APP_VERSION)
        notes = (info.notes or "").strip()
        if notes and len(notes) > 500:
            notes = notes[:497] + "..."
        detail = _(
            "Update available: v{version} (current v{current_version}).",
            version=info.version,
            current_version=current_version,
        )
        if notes:
            detail = detail + "\n\n" + _("Release notes:\n{notes}", notes=notes)
        if not self._is_frozen() or sys.platform != "win32":
            detail = detail + "\n\n" + _(
                "Automatic updates are available only in the packaged Windows app."
                "\nDownload the package for your operating system: {url}",
                url=f"https://{FORGEJO_HOST}/{FORGEJO_OWNER}/{FORGEJO_REPO}/releases/latest",
            )
            self._show_message(detail)
            return
        detail = detail + "\n\n" + _("Download and install now? Plexible will restart.")
        result = wx.MessageBox(
            detail,
            _("Plexible Update Available"),
            wx.YES_NO | wx.ICON_INFORMATION,
            parent=self._parent,
        )
        if result == wx.YES:
            self._start_update(info)

    def _start_update(self, info: UpdateInfo) -> None:
        if self._update_thread and self._update_thread.is_alive():
            self._show_message(_("An update is already in progress."))
            return

        self._busy_info = wx.BusyInfo(_("Downloading update..."), parent=self._parent)

        def worker() -> None:
            try:
                staging_dir, backup_dir = self._download_and_stage(info)
            except Exception as exc:  # noqa: BLE001
                wx.CallAfter(self._handle_update_error, exc)
                return
            wx.CallAfter(self._finalize_update, staging_dir, backup_dir)

        self._update_thread = threading.Thread(target=worker, name="PlexibleUpdateApply", daemon=True)
        self._update_thread.start()

    def _handle_update_error(self, exc: Exception) -> None:
        self._clear_busy()
        self._show_message(_("Update failed:\n{error}", error=exc), icon=wx.ICON_ERROR)

    def _finalize_update(self, staging_dir: Path, backup_dir: Path) -> None:
        self._clear_busy()
        try:
            helper_path = self._prepare_helper(staging_dir)
            install_dir = Path(sys.executable).resolve().parent
            _launch_helper(helper_path, install_dir, staging_dir, backup_dir, APP_EXE_NAME, os.getpid())
        except Exception as exc:  # noqa: BLE001
            self._show_message(_("Failed to launch updater:\n{error}", error=exc))
            return
        self._show_message(_("Update prepared. Plexible will close and restart."))
        self._parent.Close(True)

    def _download_and_stage(self, info: UpdateInfo) -> tuple[Path, Path]:
        if not self._is_frozen() or sys.platform != "win32":
            raise UpdateError(_("Updates can only be installed from the packaged Windows app."))

        update_root = _get_update_root()
        download_dir = update_root / "downloads"
        staging_root = update_root / "staging" / info.version
        backup_root = update_root / "backup" / info.version
        download_dir.mkdir(parents=True, exist_ok=True)
        if staging_root.exists():
            shutil.rmtree(staging_root, ignore_errors=True)
        staging_root.mkdir(parents=True, exist_ok=True)
        backup_root.mkdir(parents=True, exist_ok=True)

        archive_path = download_dir / info.asset_name
        self._set_status(_("Downloading update package..."))
        with requests.get(info.download_url, stream=True, timeout=60, headers={"User-Agent": APP_USER_AGENT}) as resp:
            resp.raise_for_status()
            with archive_path.open("wb") as handle:
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        handle.write(chunk)

        self._set_status(_("Verifying update package..."))
        actual_hash = _sha256_file(archive_path)
        if actual_hash.lower() != info.sha256.lower():
            raise UpdateError(_("Downloaded update failed SHA-256 verification."))

        self._set_status(_("Extracting update package..."))
        with zipfile.ZipFile(archive_path) as archive:
            _safe_extract(archive, staging_root)

        app_dir = _find_app_dir(staging_root)
        exe_path = app_dir / APP_EXE_NAME
        self._set_status(_("Verifying update signature..."))
        _verify_authenticode(exe_path, info.signing_thumbprints)

        return app_dir, backup_root

    def _fetch_latest_update(self) -> UpdateInfo:
        api_url = f"https://{FORGEJO_HOST}/api/v1/repos/{FORGEJO_OWNER}/{FORGEJO_REPO}/releases/latest"
        headers = {"Accept": "application/json", "User-Agent": APP_USER_AGENT}
        response = requests.get(api_url, headers=headers, timeout=15)
        if response.status_code == 403 and response.headers.get("X-RateLimit-Remaining") == "0":
            reset = response.headers.get("X-RateLimit-Reset")
            if reset and reset.isdigit():
                when = datetime.fromtimestamp(int(reset)).strftime("%Y-%m-%d %H:%M")
                raise UpdateError(_("Forgejo API rate limit exceeded (resets {time}).", time=when))
            raise UpdateError(_("Forgejo API rate limit exceeded."))
        response.raise_for_status()
        release = response.json()
        tag_name = str(release.get("tag_name") or "").strip()
        if not tag_name:
            raise UpdateError(_("Latest release does not include a tag name."))
        assets = release.get("assets") or []
        manifest_asset = None
        for asset in assets:
            if asset.get("name") == UPDATE_MANIFEST_NAME:
                manifest_asset = asset
                break
        if not manifest_asset:
            raise UpdateError(_("{manifest_name} not found in the latest release assets.", manifest_name=UPDATE_MANIFEST_NAME))
        manifest_url = manifest_asset.get("browser_download_url")
        if not manifest_url:
            raise UpdateError(_("Update manifest download URL missing from release assets."))
        manifest_resp = requests.get(manifest_url, headers=headers, timeout=15)
        manifest_resp.raise_for_status()
        manifest = manifest_resp.json()

        version = str(manifest.get("version") or "").strip()
        asset_name = str(manifest.get("asset") or manifest.get("asset_name") or "").strip()
        download_url = str(manifest.get("download_url") or "").strip()
        sha256 = str(manifest.get("sha256") or "").strip()
        published_at = str(manifest.get("published_at") or release.get("published_at") or "").strip()
        notes = str(manifest.get("notes") or "").strip()
        allowed_thumbprints = _normalize_thumbprints(
            list(TRUSTED_SIGNING_THUMBPRINTS) + list(_env_thumbprints())
        )

        tag_version = _normalize_version(tag_name)
        if version and _normalize_version(version) != tag_version:
            raise UpdateError(_("Update manifest version does not match the release tag."))
        version = version or tag_version

        if not download_url and asset_name:
            for asset in assets:
                if asset.get("name") == asset_name:
                    download_url = str(asset.get("browser_download_url") or "").strip()
                    break

        # The name becomes a file name on this computer, so it must not hold a path.
        if not asset_name or Path(asset_name).name != asset_name or not download_url or not sha256:
            raise UpdateError(_("Update manifest is missing required fields."))

        return UpdateInfo(
            version=_normalize_version(version),
            asset_name=asset_name,
            download_url=download_url,
            sha256=sha256,
            published_at=published_at,
            notes=notes,
            signing_thumbprints=allowed_thumbprints,
        )

    def _prepare_helper(self, staging_dir: Path) -> Path:
        update_root = _get_update_root()
        update_root.mkdir(parents=True, exist_ok=True)
        helper_target = update_root / "update_helper.bat"
        helper_source = self._helper_template_path(staging_dir)
        helper_target.write_text(helper_source.read_text(encoding="utf-8"), encoding="utf-8")
        return helper_target

    def _helper_template_path(self, staging_dir: Path) -> Path:
        # First try the staged update root (for users updating from older versions)
        staged_helper = staging_dir / "update_helper.bat"
        if staged_helper.exists():
            return staged_helper
        # Try _internal folder (PyInstaller onedir mode)
        staged_internal = staging_dir / "_internal" / "update_helper.bat"
        if staged_internal.exists():
            return staged_internal
        # Fallback to current install location
        if self._is_frozen():
            install_dir = Path(sys.executable).resolve().parent
            # Check root first, then _internal
            if (install_dir / "update_helper.bat").exists():
                return install_dir / "update_helper.bat"
            return install_dir / "_internal" / "update_helper.bat"
        return Path(__file__).resolve().with_name("update_helper.bat")

    def _set_status(self, message: str) -> None:
        if self._status_callback:
            wx.CallAfter(self._status_callback, message)

    def _clear_busy(self) -> None:
        self._busy_info = None

    def _show_message(self, message: str, *, icon: int = wx.ICON_INFORMATION, title: str = "Plexible") -> None:
        wx.MessageBox(message, title, wx.OK | icon, parent=self._parent)

    @staticmethod
    def _is_frozen() -> bool:
        return bool(getattr(sys, "frozen", False))
