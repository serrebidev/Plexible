"""Starting without a connection must not cost the user their sign-in."""
from __future__ import annotations

import pytest
import requests
from plexapi.exceptions import Unauthorized

from plex_client import auth
from plex_client.config import ConfigStore


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setenv("PLEXIBLE_CONFIG_DIR", str(tmp_path))
    config = ConfigStore()
    config.set_auth_token("saved")
    return auth.AuthManager(config)


def _account_raises(monkeypatch, error, before=lambda: None):
    def account(token):
        before()
        raise error

    monkeypatch.setattr(auth, "MyPlexAccount", account)


def test_a_rejected_token_is_forgotten(manager, monkeypatch):
    _account_raises(monkeypatch, Unauthorized("401"))
    with pytest.raises(auth.AuthError):
        manager.load_saved_account()
    assert manager.has_saved_token() is False


def test_a_connection_failure_keeps_the_token(manager, monkeypatch):
    _account_raises(monkeypatch, requests.ConnectionError("offline"))
    with pytest.raises(requests.ConnectionError):
        manager.load_saved_account()
    assert manager.has_saved_token() is True


def test_a_late_rejection_does_not_remove_a_newer_sign_in(manager, monkeypatch):
    """The start-up check runs in the background while the user may sign in again."""
    _account_raises(monkeypatch, Unauthorized("401"), lambda: manager._config.set_auth_token("new"))
    with pytest.raises(auth.AuthError):
        manager.load_saved_account()
    assert manager._config.get_auth_token() == "new"


def test_short_link_code_is_separate_from_browser_oauth(manager, monkeypatch):
    from threading import Event
    from unittest.mock import MagicMock

    login = MagicMock(pin="ABCD", token="new")
    factory = MagicMock(return_value=login)
    monkeypatch.setattr("plexapi.myplex.MyPlexPinLogin", factory)
    opened = MagicMock(return_value=True)
    monkeypatch.setattr(auth.webbrowser, "open", opened)
    monkeypatch.setattr(auth, "MyPlexAccount", MagicMock())
    ready = MagicMock()
    done = Event()
    manager.authenticate_with_browser(lambda *args: done.set(), on_pin_ready=ready, link_code=True)
    assert done.wait(3)
    assert factory.call_args.kwargs["oauth"] is False
    opened.assert_called_once_with("https://plex.tv/link")
    ready.assert_called_once_with("ABCD", "https://plex.tv/link")
    assert manager._config.get_auth_token() == "new"
