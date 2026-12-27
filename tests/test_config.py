"""Tests for configuration management."""
from __future__ import annotations

import os

import pytest
import json
from pathlib import Path


class TestConfigStore:
    """Test ConfigStore functionality."""

    @pytest.fixture
    def mock_config_data(self):
        """Sample configuration data."""
        return {
            "client_id": "test-client-123",
            "auth_token": "test-token-abc",
            "selected_server": "server-id-456",
            "selected_server_name": "My Plex Server",
            "preferred_servers": ["server-id-456", "server-id-789"],
            "vlc_path": "C:\\Program Files\\VLC\\vlc.exe",
            "pending_progress": {},
            "auto_check_updates": True,
        }

    def test_config_store_import(self):
        """Test that ConfigStore can be imported."""
        from plex_client.config import ConfigStore
        assert ConfigStore is not None

    def test_get_client_id(self, tmp_path, monkeypatch, mock_config_data):
        """Test getting client ID."""
        from plex_client.config import ConfigStore

        monkeypatch.setenv("PLEXIBLE_CONFIG_DIR", str(tmp_path))
        monkeypatch.setattr(ConfigStore, "LEGACY_DIR", tmp_path / "legacy")
        (tmp_path / "config.json").write_text(json.dumps(mock_config_data), encoding="utf-8")

        store = ConfigStore()
        assert store.get_client_id() == "test-client-123"
        # The stored ID is stable: a fresh store over the same file agrees.
        assert ConfigStore().get_client_id() == "test-client-123"

    def test_get_client_id_generates_one_when_missing(self, tmp_path, monkeypatch):
        """A store whose client ID was cleared generates one and saves it."""
        from plex_client.config import ConfigStore

        monkeypatch.setenv("PLEXIBLE_CONFIG_DIR", str(tmp_path))
        monkeypatch.setattr(ConfigStore, "LEGACY_DIR", tmp_path / "legacy")

        store = ConfigStore()
        store.clear("client_id")
        client_id = store.get_client_id()
        assert isinstance(client_id, str) and client_id
        assert ConfigStore().get_client_id() == client_id

    def test_default_values(self, tmp_path, monkeypatch):
        """Test that default values are used when config doesn't exist."""
        from plex_client.config import ConfigStore

        monkeypatch.setenv("PLEXIBLE_CONFIG_DIR", str(tmp_path))
        monkeypatch.setattr(ConfigStore, "LEGACY_DIR", tmp_path / "legacy")

        store = ConfigStore()
        client_id = store.get_client_id()
        assert isinstance(client_id, str) and len(client_id) == 32  # uuid4 hex
        assert store.get_auth_token() is None
        assert store.get_selected_server() is None
        assert store.get_selected_server_name() is None
        assert store.get_preferred_servers() == []
        assert store.get_vlc_path() is None
        assert store.get_pending_progress("any-server") == {}
        assert store.get_auto_check_updates() is True
        assert store.get_language() == "auto"


class TestAuthManager:
    """Test AuthManager functionality."""

    def test_auth_manager_import(self):
        """Test that AuthManager can be imported."""
        from plex_client.auth import AuthManager
        assert AuthManager is not None

    def test_auth_manager_has_required_methods(self):
        """Test that AuthManager has required methods."""
        from plex_client.auth import AuthManager
        assert hasattr(AuthManager, 'authenticate_with_browser')
        assert hasattr(AuthManager, 'load_saved_account')
        assert hasattr(AuthManager, 'sign_out')


def test_config_override_takes_priority_over_existing_config(tmp_path, monkeypatch):
    from plex_client.config import ConfigStore

    old_dir = tmp_path / "old"
    old_dir.mkdir()
    (old_dir / "config.json").write_text('{"auth_token": "old-account"}', encoding="utf-8")
    override = tmp_path / "new"
    monkeypatch.setenv("PLEXIBLE_CONFIG_DIR", str(override))
    monkeypatch.setattr(ConfigStore, "_script_directory", lambda self: old_dir)
    monkeypatch.setattr(ConfigStore, "LEGACY_DIR", tmp_path / "legacy")

    config = ConfigStore()
    assert config.get_auth_token() is None
    config.set_auth_token("new-account")
    assert ConfigStore().get_auth_token() == "new-account"
    if os.name == "nt":
        assert "new-account" not in (override / "config.json").read_text(encoding="utf-8")
    assert json.loads((old_dir / "config.json").read_text(encoding="utf-8"))["auth_token"] == "old-account"


def test_invalid_utf8_config_recovers_with_defaults(tmp_path, monkeypatch):
    from plex_client.config import ConfigStore

    monkeypatch.setenv("PLEXIBLE_CONFIG_DIR", str(tmp_path))
    (tmp_path / "config.json").write_bytes(b"\xff\xfe")
    config = ConfigStore()
    assert config.get_auth_token() is None
    assert config.get_client_id()
    config.set_auto_check_updates(False)
    assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["auto_check_updates"] is False


def test_explicit_profile_does_not_import_legacy_account(tmp_path, monkeypatch):
    from plex_client.config import ConfigStore

    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "config.json").write_text('{"auth_token":"legacy-account"}', encoding="utf-8")
    monkeypatch.setattr(ConfigStore, "LEGACY_DIR", legacy)
    monkeypatch.setenv("PLEXIBLE_CONFIG_DIR", str(tmp_path / "new-profile"))
    assert ConfigStore().get_auth_token() is None


def test_language_defaults_to_system_and_persists(tmp_path, monkeypatch):
    from plex_client.config import ConfigStore

    monkeypatch.setenv("PLEXIBLE_CONFIG_DIR", str(tmp_path))
    store = ConfigStore()
    assert store.get_language() == "auto"

    store.set_language("fr")
    assert ConfigStore().get_language() == "fr"


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("PLEXIBLE_CONFIG_DIR", str(tmp_path))
    return tmp_path


def test_a_damaged_config_is_kept_aside(profile):
    """One bad byte replaced the whole file, sign-in included, at the next save."""
    from plex_client.config import ConfigStore

    damaged = b'{"auth_token": "secret", "vlc_path": '
    (profile / "config.json").write_bytes(damaged)
    ConfigStore().set_auto_check_updates(False)
    assert (profile / "config.json.bad").read_bytes() == damaged


def _lock_reads(monkeypatch, failures):
    real = Path.read_text
    left = [failures]

    def read_text(self, *args, **kwargs):
        if self.name == "config.json" and left[0] > 0:
            left[0] -= 1
            raise PermissionError(13, "in use by another program")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr("plex_client.config.time.sleep", lambda _seconds: None)


def test_a_briefly_locked_config_is_read_again(profile, monkeypatch):
    from plex_client.config import ConfigStore

    (profile / "config.json").write_text('{"auth_token": "secret"}', encoding="utf-8")
    _lock_reads(monkeypatch, 2)
    assert ConfigStore().get_auth_token() == "secret"


def test_a_config_that_could_not_be_read_is_never_overwritten(profile, monkeypatch):
    from plex_client.config import ConfigStore

    (profile / "config.json").write_text('{"auth_token": "secret"}', encoding="utf-8")
    _lock_reads(monkeypatch, 10_000)
    ConfigStore().set_auto_check_updates(False)
    assert "secret" in (profile / "config.json").read_bytes().decode()


def test_saving_survives_a_file_briefly_held_by_another_program(profile, monkeypatch):
    from plex_client.config import ConfigStore

    real = Path.replace
    left = [2]

    def replace(self, target):
        if left[0]:
            left[0] -= 1
            raise PermissionError(5, "Access is denied")
        return real(self, target)

    monkeypatch.setattr(Path, "replace", replace)
    monkeypatch.setattr("plex_client.config.time.sleep", lambda _seconds: None)
    ConfigStore().set_auth_token("secret")
    assert ConfigStore().get_auth_token() == "secret"


def test_settings_move_to_the_user_folder_when_the_app_folder_is_read_only(tmp_path, monkeypatch):
    """Under Program Files mkdir succeeds on the existing folder, then every save fails."""
    from plex_client.config import ConfigStore

    app, user = tmp_path / "Program Files", tmp_path / "AppData"
    app.mkdir()
    real = ConfigStore._is_writable
    (app / "config.json").write_text('{"auth_token": "secret"}', encoding="utf-8")
    monkeypatch.delenv("PLEXIBLE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(ConfigStore, "LEGACY_DIR", tmp_path / "legacy")
    monkeypatch.setattr(ConfigStore, "_iter_candidate_dirs", lambda self: [app])
    monkeypatch.setattr(ConfigStore, "_user_dir", staticmethod(lambda: user), raising=False)
    monkeypatch.setattr(ConfigStore, "_is_writable", staticmethod(lambda folder: folder != app and real(folder)))

    store = ConfigStore()
    assert store.get_auth_token() == "secret", "an existing sign-in is carried over"
    store.set_auto_check_updates(False)
    assert json.loads((user / "config.json").read_text(encoding="utf-8"))["auto_check_updates"] is False


def test_writable_check_is_real(tmp_path):
    from plex_client.config import ConfigStore

    assert ConfigStore._is_writable(tmp_path / "new") is True
    assert list((tmp_path / "new").iterdir()) == []
    (tmp_path / "file").write_text("x")
    assert ConfigStore._is_writable(tmp_path / "file") is False


def test_pending_progress_is_kept_per_server(profile):
    """Rating keys repeat between servers: 555 on A is another film on B."""
    from plex_client.config import ConfigStore

    store = ConfigStore()
    store.upsert_pending_progress("A", "555", 1000, 9000)
    store.upsert_pending_progress("B", "555", 4000, 8000)
    assert store.get_pending_progress("A")["555"]["position"] == 1000
    store.remove_pending_progress("A", "555")
    assert store.get_pending_progress("A") == {}
    assert store.get_pending_entry("B", "555")["position"] == 4000


def test_pending_progress_without_a_server_is_never_sent(profile):
    """Entries written by older versions do not say which server they belong to."""
    from plex_client.config import ConfigStore

    old = {"pending_progress": {"555": {"position": 1000, "duration": 9000, "state": "paused"}}}
    (profile / "config.json").write_text(json.dumps(old), encoding="utf-8")
    assert ConfigStore().get_pending_progress("A") == {}


def test_frozen_profile_keeps_sign_in_and_description_cache_beside_exe(tmp_path, monkeypatch):
    import sys
    from plex_client.config import ConfigStore

    monkeypatch.delenv("PLEXIBLE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Plexible.exe"))
    monkeypatch.setattr(ConfigStore, "LEGACY_DIR", tmp_path / "legacy")
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    config = ConfigStore()
    config.set_auth_token("saved")
    assert ConfigStore().get_auth_token() == "saved"
    cache = config.description_cache("server", 7)
    assert cache.parent == tmp_path
    assert cache != config.description_cache("server", 8)
    assert cache != config.description_cache("other", 7)
