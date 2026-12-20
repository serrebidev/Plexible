"""Tests for Plexible updater release targeting."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plex_client import updater


@pytest.mark.parametrize("status", ["HashMismatch", "UnknownError", "NotSigned", "Incompatible"])
def test_pinned_certificate_does_not_override_invalid_signature(status, monkeypatch):
    result = SimpleNamespace(returncode=0, stdout=json.dumps({"Status": status, "Thumbprint": "ABCD"}), stderr="")
    monkeypatch.setattr(updater.subprocess, "run", lambda *args, **kwargs: result)
    monkeypatch.setattr(updater, "_win_verify_trust", lambda path: 0x80096010, raising=False)
    with pytest.raises(updater.UpdateError):
        updater._verify_authenticode(Path("Plexible.exe"), ["ABCD"])


def test_valid_signature_requires_pinned_publisher(monkeypatch):
    result = SimpleNamespace(returncode=0, stdout=json.dumps({"Status": "Valid", "Thumbprint": "OTHER"}), stderr="")
    monkeypatch.setattr(updater.subprocess, "run", lambda *args, **kwargs: result)
    with pytest.raises(updater.UpdateError):
        updater._verify_authenticode(Path("Plexible.exe"), ["ABCD"])


@pytest.mark.parametrize("status", ["Valid", "NotTrusted"])
def test_pinned_signature_accepts_valid_or_untrusted_chain(status, monkeypatch):
    result = SimpleNamespace(returncode=0, stdout=json.dumps({"Status": status, "Thumbprint": "ab cd"}), stderr="")
    monkeypatch.setattr(updater.subprocess, "run", lambda *args, **kwargs: result)
    updater._verify_authenticode(Path("Plexible.exe"), ["ABCD"])


@pytest.mark.parametrize("native_status, accepted", [(0x800B0109, True), (0x80096010, False), (0x800B0101, False)])
def test_unknown_signature_error_requires_verified_untrusted_root(native_status, accepted, monkeypatch):
    result = SimpleNamespace(returncode=0, stdout='{"Status":"UnknownError","Thumbprint":"ABCD"}', stderr="")
    monkeypatch.setattr(updater.subprocess, "run", lambda *args, **kwargs: result)
    monkeypatch.setattr(updater, "_win_verify_trust", lambda path: native_status, raising=False)
    if accepted:
        updater._verify_authenticode(Path("Plexible.exe"), ["ABCD"])
    else:
        with pytest.raises(updater.UpdateError):
            updater._verify_authenticode(Path("Plexible.exe"), ["ABCD"])


def test_signature_path_with_apostrophe_is_escaped(monkeypatch):
    captured = []

    def run(args, **kwargs):
        captured.extend(args)
        return SimpleNamespace(returncode=0, stdout='{"Status":"Valid","Thumbprint":"ABCD"}', stderr="")

    monkeypatch.setattr(updater.subprocess, "run", run)
    updater._verify_authenticode(Path("O'Brien/Plexible.exe"), ["ABCD"])
    assert "'O''Brien/Plexible.exe'" in captured[-1].replace("\\", "/")


def test_downloaded_manifest_cannot_add_a_trusted_publisher(monkeypatch):
    release = {"tag_name": "v2.0.0", "assets": [{"name": "Plexible-update.json", "browser_download_url": "https://example.com/manifest"}]}
    manifest = {"version": "2.0.0", "asset": "Plexible-v2.0.0.zip", "download_url": "https://example.com/app.zip", "sha256": "a" * 64, "signing_thumbprint": "UNTRUSTED"}
    responses = iter([SimpleNamespace(status_code=200, headers={}, raise_for_status=lambda: None, json=lambda: release),
                      SimpleNamespace(raise_for_status=lambda: None, json=lambda: manifest)])
    monkeypatch.setattr(updater.requests, "get", lambda *args, **kwargs: next(responses))
    monkeypatch.delenv("PLEXIBLE_TRUSTED_SIGNING_THUMBPRINTS", raising=False)
    manager = updater.UpdateManager(None, Mock())
    info = manager._fetch_latest_update()
    assert "UNTRUSTED" not in info.signing_thumbprints
    assert "FB99DDCECA07B170E0A950F0C780AD899D28D770" in info.signing_thumbprints


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_unix_packaged_app_offers_manual_download(platform, monkeypatch):
    monkeypatch.setattr(updater.sys, "platform", platform)
    monkeypatch.setattr(updater.sys, "frozen", True, raising=False)
    manager = updater.UpdateManager(None, Mock())
    messages = []
    monkeypatch.setattr(manager, "_show_message", messages.append)
    prompt = Mock(return_value=updater.wx.NO)
    monkeypatch.setattr(updater.wx, "MessageBox", prompt)
    manager._prompt_for_update(updater.UpdateInfo("2.0.0", "windows.zip", "https://example.com/windows.zip", "a" * 64, ""))
    assert len(messages) == 1
    assert "https://git.serrebiradio.com/serrebi/Plexible/releases/latest" in messages[0]
    prompt.assert_not_called()


def test_updater_targets_forgejo_repo():
    from plex_client import updater

    assert updater.FORGEJO_HOST == "git.serrebiradio.com"
    assert updater.FORGEJO_OWNER == "serrebi"
    assert updater.FORGEJO_REPO == "Plexible"


windows_only = pytest.mark.skipif(sys.platform != "win32", reason="the update helper is a Windows batch file")


def _install(root, home="admin", install="Plexible"):
    updates, app = root / home / "updates", root / install
    staging, backup = updates / "staging", updates / "backup"
    helper = updates / "update_helper.bat"
    for folder in (staging / "_internal", backup, app / "_internal"):
        folder.mkdir(parents=True)
    helper.write_text(Path(updater.__file__).with_name("update_helper.bat").read_text(encoding="utf-8"), encoding="utf-8")
    for folder, version in ((app, "old"), (staging, "new")):
        (folder / "_internal" / "version.txt").write_text(version)
        (folder / f"{version}.marker").write_text("")
        # Stands in for Plexible.exe: the helper starts it at the end.
        shutil.copy(Path(os.environ["SystemRoot"], "System32", "hostname.exe"), folder / "Dummy.exe")
    (app / "_internal" / "removed-in-new.txt").write_text("")
    (app / "config.json").write_text("{}")
    (app / "my notes.txt").write_text("mine")
    (app / "My folder").mkdir()
    (app / "My folder" / "film.txt").write_text("mine")
    return helper, app, staging, backup


@windows_only
@pytest.mark.parametrize(
    "home, install",
    [("admin", "Plexible"), ("John Smith", "Plexible"), ("admin", "My!Apps!Plexible"), ("R&D", "Program Files (x86)")],
)
def test_the_helper_installs_from_any_folder_name(tmp_path, home, install):
    """A space in the user name made cmd drop the quotes: the app closed and nothing was installed."""
    helper, app, staging, backup = _install(tmp_path, home, install)
    process = updater._launch_helper(helper, app, staging, backup, "Dummy.exe", 999999)
    assert process.wait(60) == 0
    assert (app / "_internal" / "version.txt").read_text() == "new"
    assert not (app / "_internal" / "removed-in-new.txt").exists()


@windows_only
def test_an_update_leaves_the_users_own_files_alone(tmp_path):
    helper, app, staging, backup = _install(tmp_path)
    assert updater._launch_helper(helper, app, staging, backup, "Dummy.exe", 999999).wait(60) == 0
    assert (app / "my notes.txt").read_text() == "mine"
    assert (app / "My folder" / "film.txt").read_text() == "mine"
    assert (app / "config.json").read_text() == "{}"


@windows_only
def test_the_helper_waits_until_the_app_has_closed(tmp_path):
    """Git's own find.exe, when first on PATH, broke the wait."""
    helper, app, staging, backup = _install(tmp_path)
    app_process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(3)"])
    process = updater._launch_helper(helper, app, staging, backup, "Dummy.exe", app_process.pid)
    while app_process.poll() is None:
        assert (app / "_internal" / "version.txt").read_text() == "old", "files replaced while the app still runs"
        time.sleep(0.2)
    assert process.wait(60) == 0
    assert (app / "_internal" / "version.txt").read_text() == "new"


def test_old_update_files_are_removed_but_not_an_update_in_progress(tmp_path, monkeypatch):
    """Every update left its download, its unpacked copy and a full backup behind."""
    monkeypatch.setattr(updater, "_get_update_root", lambda: tmp_path)
    two_hours_ago = time.time() - 7200
    for version, age in (("1.0.0", two_hours_ago), ("2.0.0", time.time())):
        for folder in ("staging", "backup"):
            path = tmp_path / folder / version
            path.mkdir(parents=True)
            (path / "file.bin").write_bytes(b"x")
            os.utime(path, (age, age))
        archive = tmp_path / "downloads" / f"Plexible-v{version}.zip"
        archive.parent.mkdir(exist_ok=True)
        archive.write_bytes(b"x")
        os.utime(archive, (age, age))
    (tmp_path / "update_helper.bat").write_text("")

    updater.remove_old_update_files()

    left = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.glob("*/*"))
    assert left == ["backup/2.0.0", "downloads/Plexible-v2.0.0.zip", "staging/2.0.0"]


def test_the_manifest_cannot_choose_where_the_download_is_saved(monkeypatch):
    release = {"tag_name": "v2.0.0", "assets": [{"name": "Plexible-update.json", "browser_download_url": "https://example.com/manifest"}]}
    manifest = {"version": "2.0.0", "asset": "../../Startup/evil.zip", "download_url": "https://example.com/app.zip", "sha256": "a" * 64}
    responses = iter([SimpleNamespace(status_code=200, headers={}, raise_for_status=lambda: None, json=lambda: release),
                      SimpleNamespace(raise_for_status=lambda: None, json=lambda: manifest)])
    monkeypatch.setattr(updater.requests, "get", lambda *args, **kwargs: next(responses))
    with pytest.raises(updater.UpdateError, match="required fields"):
        updater.UpdateManager(None, Mock())._fetch_latest_update()


@windows_only
def test_a_failed_copy_puts_the_old_version_back(tmp_path):
    import _winapi

    helper, app, staging, backup = _install(tmp_path)
    (staging / "_internal" / "in use.dll").write_text("new")
    in_use = app / "_internal" / "in use.dll"
    in_use.write_text("old")
    # Others may read the file but not replace it, like a DLL that is still loaded.
    share_read, open_existing = 1, 3
    handle = _winapi.CreateFile(str(in_use), _winapi.GENERIC_READ, share_read, 0, open_existing, 0, 0)
    try:
        assert updater._launch_helper(helper, app, staging, backup, "Dummy.exe", 999999).wait(90) == 5
    finally:
        _winapi.CloseHandle(handle)
    assert (app / "_internal" / "version.txt").read_text() == "old"
    assert (app / "my notes.txt").read_text() == "mine"


def test_store_copy_leaves_updates_to_the_store(monkeypatch):
    opened = []
    monkeypatch.setattr(updater, "store_app_id", lambda: "SerrebiDev.Plexible_x!App")
    monkeypatch.setattr(updater.os, "startfile", opened.append, raising=False)
    config = Mock()
    config.get_auto_check_updates.return_value = True
    manager = updater.UpdateManager(None, config)

    assert not manager.is_auto_check_enabled()
    manager.check_for_updates(interactive=False)
    assert opened == []
    manager.check_for_updates(interactive=True)
    assert opened == [updater.STORE_UPDATES_URL]
    assert manager._check_thread is None


def test_a_source_run_is_not_a_store_copy():
    assert updater.store_app_id() == ""
