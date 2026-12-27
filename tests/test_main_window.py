"""The real main window against a stand-in for the server.

The stand-in refuses calls on the GUI thread: while the window waits for a slow
server, the screen reader is silent and no key works.
"""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests

wx = pytest.importorskip("wx")

from plex_client.auth import AuthError
from plex_client.config import ConfigStore
from plex_client.plex_service import PlayableMedia
from plex_client.ui import main_frame


def _server(name):
    return SimpleNamespace(machineIdentifier=name, friendlyName=name, fetchItem=lambda key: None)


def _media(key, server, *, duration=100_000, kind="episode", offset=0):
    item = SimpleNamespace(
        ratingKey=key, type=kind, title=f"Item {key}", duration=duration, summary="", viewOffset=offset, _server=server
    )
    return PlayableMedia(f"Item {key}", kind, f"/library/metadata/{key}", "http://s/a", None, offset, item)


class Service:
    """Answers like PlexService, off the GUI thread only."""

    def __init__(self, server):
        self.server = server
        self.sent = []
        self.next_media = None
        self.release = threading.Event()
        self.release.set()
        self._last_connect_fallback = False

    def _remote(self, result=None):
        assert threading.current_thread() is not threading.main_thread(), "server call on the GUI thread"
        self.release.wait(5)
        return result

    def current_resource_id(self):
        return self.server.machineIdentifier

    def ensure_server(self):
        return self._remote(self.server)

    def libraries(self, *, refresh=False):
        return self._remote([])

    def watch_queues(self):
        return self._remote(([], []))

    def update_timeline(self, media, state, position, duration):
        self._remote()
        self.sent.append((media.item._server.machineIdentifier, media.item.ratingKey, state, position))
        return "paused", position

    def update_progress_by_key(self, key, position, duration, state, *, server):
        self._remote()
        self.sent.append((server.machineIdentifier, key, state, position))
        return state, position

    def next_in_series(self, item):
        return self._remote(self.next_media)

    def next_radio_track(self, session):
        return self._remote((self.next_media, session.current_index + 1))

    def start_playlist(self, playlist):
        return self._remote((self.next_media, _session(self.next_media)))

    def resolve_playable(self, item):
        return self._remote(self.next_media)

    def _ensure_queue_item_loaded(self, item):
        return self._remote(item)

    def to_playable(self, item):
        return self.next_media

    def is_music_context(self, item):
        return False

    def radio_options_for(self, item):
        return self._remote([])


def _session(media):
    queue = SimpleNamespace(items=[media.item, media.item, media.item], refresh=lambda: None)
    return SimpleNamespace(
        queue=queue, current_index=0, metadata=None, kind="playlist", description="Playlist", play_queue_id=1
    )


class Panel:
    """Records what the main window asks the player to do."""

    def __init__(self, frame):
        self.frame, self.played, self.current = frame, [], None

    def play(self, media):
        self.played.append(media.item.ratingKey)
        self.current = media
        return "libvlc"


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("PLEXIBLE_CONFIG_DIR", str(tmp_path))
    boxes, spoken = [], []
    monkeypatch.setattr(main_frame.wx, "MessageBox", lambda message, *a, **k: boxes.append(message))
    monkeypatch.setattr(main_frame.screen_reader, "speak", lambda text, interrupt=False: spoken.append(text))
    monkeypatch.setattr(main_frame.UpdateManager, "schedule_auto_check", lambda self, delay_ms=0: None)
    app = wx.App(False)
    # wx.Yield() alone never delivers timers, so wx.CallLater() would not run.
    loop = wx.GUIEventLoop()
    activator = wx.EventLoopActivator(loop)
    auth = SimpleNamespace(
        load_saved_account=lambda: None, has_saved_token=lambda: True, sign_out=MagicMock()
    )
    config = ConfigStore()
    frames = []

    def pump(condition, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            while loop.Pending():
                loop.Dispatch()
            app.ProcessPendingEvents()
            wx.Yield()
            if condition():
                return True
            time.sleep(0.005)
        return False

    def open_window():
        frame = main_frame.MainFrame(config, auth)
        frames.append(frame)
        assert pump(lambda: not frame._account_loading)
        return frame

    def connected(name="A"):
        frame = open_window()
        frame._account = SimpleNamespace(username="u")
        frame._service = Service(_server(name))
        panel = Panel(frame)
        monkeypatch.setattr(frame._playback_panel, "play", panel.play)
        return frame, frame._service, panel

    yield SimpleNamespace(
        app=app, auth=auth, config=config, boxes=boxes, spoken=spoken, pump=pump, open=open_window, connected=connected
    )
    for frame in frames:
        frame._closing = True
        for timer in (frame._queue_refresh_timer, frame._progress_flush_timer, frame._autoplay_timer, frame._account_retry_timer):
            if timer:
                timer.Stop()
        frame._playback_panel._cancel_pending_timers()
        frame.Destroy()
    pump(lambda: False, timeout=0.02)
    del activator
    app.Destroy()


# --------------------------------------------------------------- Signing in and out


def test_starting_offline_keeps_the_sign_in_and_can_be_retried(window, monkeypatch):
    """Plexible did not start at all without a connection."""
    answers = [requests.ConnectionError("offline"), SimpleNamespace(username="u")]

    def load():
        assert threading.current_thread() is not threading.main_thread()
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    window.auth.load_saved_account = load
    frame = window.open()
    accounts = []
    monkeypatch.setattr(frame, "_set_account", accounts.append)
    window.auth.sign_out.assert_not_called()
    assert frame._account is None and frame._refresh_item.IsEnabled()
    assert any("F5" in text for text in window.spoken)

    frame._handle_refresh(None)
    assert window.pump(lambda: accounts)


def test_a_rejected_sign_in_asks_to_sign_in_again(window):
    def load():
        raise AuthError("Saved Plex token is no longer valid.")

    window.auth.load_saved_account = load
    window.auth.has_saved_token = lambda: False
    frame = window.open()
    assert "Saved Plex token is no longer valid." in window.spoken
    assert frame._account_retry_timer is None


def test_signing_out_still_sends_the_last_position(window, monkeypatch):
    frame, service, _panel = window.connected()
    media = _media("1", service.server)
    monkeypatch.setattr(
        frame._playback_panel, "stop", lambda: frame._handle_timeline_update(media, "stopped", 50_000, 100_000, True)
    )
    frame._handle_sign_out(None)
    assert window.pump(lambda: service.sent)
    assert service.sent[0] == ("A", "1", "stopped", 50_000)


def test_libraries_that_arrive_after_signing_out_are_dropped(window):
    frame, service, _panel = window.connected()
    service.release.clear()
    service.libraries = lambda *, refresh=False: service._remote([SimpleNamespace(title="Movies", key="/m")])
    frame._load_libraries_async()
    frame._handle_sign_out(None)
    service.release.set()
    window.pump(lambda: False, timeout=0.3)
    assert frame._nav_tree.GetChildrenCount(frame._nav_tree.GetRootItem()) == 0


def test_refresh_reloads_the_library_list(window):
    frame, service, _panel = window.connected()
    asked = []
    service.libraries = lambda *, refresh=False: asked.append(refresh) or []
    frame._handle_refresh(None)
    assert window.pump(lambda: asked == [True])


# --------------------------------------------------------------- Positions


def test_a_saved_position_only_goes_to_its_own_server(window):
    """Rating key 555 is a different film on another server."""
    frame, service, _panel = window.connected("B")
    window.config.upsert_pending_progress("A", "555", 50_000, 100_000, "paused")
    frame._flush_pending_progress()
    window.pump(lambda: False, timeout=0.2)
    assert service.sent == []
    service.server = _server("A")
    frame._flush_pending_progress()
    assert window.pump(lambda: service.sent == [("A", "555", "paused", 50_000)])


def test_a_position_reported_during_a_server_change_is_filed_under_the_old_server(window):
    frame, service, _panel = window.connected("B")
    service.update_timeline = MagicMock(side_effect=requests.ConnectionError("gone"))
    frame._handle_timeline_update(_media("555", _server("A")), "stopped", 50_000, 100_000, True)
    assert window.pump(lambda: window.config.get_pending_progress("A"))
    assert window.config.get_pending_progress("B") == {}


# --------------------------------------------------------------- Autoplay


def _finish(frame, media):
    frame._handle_timeline_update(media, "stopped", 98_000, 100_000, True)


def test_the_next_episode_starts_when_one_ends(window):
    frame, service, panel = window.connected()
    service.next_media = _media("2", service.server)
    _finish(frame, _media("1", service.server))
    assert window.pump(lambda: panel.played == ["2"])


def test_repeat_one_restarts_current_movie_without_advancing(window):
    frame, service, panel = window.connected()
    frame._change_repeat()
    service.next_media = _media("2", service.server)
    _finish(frame, _media("1", service.server, offset=35000))
    assert window.pump(lambda: panel.played == ["1"])
    assert panel.current.resume_offset == 0


def test_live_channel_never_reports_progress_to_the_library(window):
    frame, service, panel = window.connected()
    live = _media("3", service.server, kind="live")
    frame._handle_timeline_update(live, "stopped", 100000, 100000)
    assert not frame._autoplay_flagged and not service.sent
    assert not window.config.get_pending_progress("A")


def test_restart_does_not_reuse_saved_offset(window):
    frame, service, panel = window.connected()
    media = _media("1", service.server, offset=25000)
    frame._selected_object = media.item
    frame._selected_playable = media
    frame._play_selection(restart=True)
    assert panel.current.resume_offset == 0
    assert not frame._last_positions


def test_channel_guide_shortcut_uses_highlighted_channel(window):
    from plex_client.ui.online import choose

    frame = window.open()

    def guide():
        dialog = next(w for w in wx.GetTopLevelWindows() if isinstance(w, wx.Dialog) and w.IsModal())
        choices = next(w for w in dialog.GetChildren() if isinstance(w, wx.ListBox))
        choices.SetSelection(1)
        button = next(w for w in dialog.GetChildren() if isinstance(w, wx.Button) and w.GetLabel() == "Guide")
        dialog.ProcessEvent(wx.CommandEvent(wx.EVT_MENU.typeId, button.GetId()))

    wx.CallAfter(guide)
    assert choose(frame, "Channels", ["One", "Two"], channels=True) == (1, "guide")


def test_free_catalog_episode_opens_inside_app_and_back_restores_selection(window):
    from plex_client.ui.vod import CatalogDialog

    frame = window.open()
    played = []
    with CatalogDialog(frame, lambda parent, title, url: played.append((title, url))) as dialog:
        dialog.api.categories = lambda: [{"title": "Featured", "key": "/hubs/featured"}]
        pages = {
            "/hubs/featured": [{"title": "Series", "key": "/show/children", "type": "show"}],
            "/show/children": [{"title": "Season", "key": "/season/children", "type": "season"}],
            "/season/children": [{"title": "Pilot", "type": "episode",
                                  "publicPagesURL": "https://watch.plex.tv/show/test/season/1/episode/1"}],
        }

        def titles(row, start):
            assert threading.current_thread() is not threading.main_thread()
            return pages[row["key"]], None

        dialog.api.titles = titles
        dialog.list.SetSelection(2)
        selections = []

        def step():
            if not dialog or not dialog.IsModal():
                return
            if dialog.open.IsEnabled():
                if played:
                    dialog.go_back(None)
                    selections.append(dialog.list.GetStringSelection())
                    dialog.EndModal(wx.ID_OK)
                    return
                dialog.activate(None)
            wx.CallLater(10, step)

        wx.CallAfter(step)
        timeout = wx.CallLater(3000, dialog.EndModal, wx.ID_CANCEL)
        assert dialog.ShowModal() == wx.ID_OK
        timeout.Stop()
        assert played == [("Pilot", "https://watch.plex.tv/show/test/season/1/episode/1")]
        assert selections == ["Season"]


@pytest.mark.parametrize("slow", [False, True])
def test_pressing_stop_during_the_credits_starts_nothing(window, slow):
    frame, service, panel = window.connected()
    service.next_media = _media("2", service.server)
    if slow:
        service.release.clear()
    media = _media("1", service.server)
    frame._handle_timeline_update(media, "playing", 97_500, 100_000, False)
    if not slow:
        assert window.pump(lambda: frame._autoplay_sources)
    _finish(frame, media)
    frame._playback_panel.stop_playback()
    service.release.set()
    window.pump(lambda: False, timeout=1.2)
    assert panel.played == []


# --------------------------------------------------------------- Nothing waits on the GUI thread


def test_saved_positions_do_not_delay_playback(window):
    frame, service, panel = window.connected()
    service.release.clear()
    window.config.upsert_pending_progress("A", "1", 50_000, 100_000, "paused")
    frame._start_playback(_media("1", service.server))
    assert panel.played == ["1"]


def _playlist(frame):
    frame._start_playlist_session(SimpleNamespace(title="P", ratingKey=9))


def _selected(frame):
    frame._play_selected_object(SimpleNamespace(title="Show", type="show"))


def _collection(frame):
    frame._play_collection_item(_media("2", frame._service.server).item)


def _queue_item(frame):
    frame._active_queue_session = _session(_media("1", frame._service.server))
    frame._handle_queue_activate(1)


def _next_track(frame):
    frame._active_queue_session = _session(_media("1", frame._service.server))
    frame._handle_skip(1)


@pytest.mark.parametrize("action", [_playlist, _selected, _collection, _queue_item, _next_track])
def test_looking_up_what_to_play_happens_in_the_background(window, action):
    frame, service, panel = window.connected()
    service.next_media = _media("2", service.server)
    service.release.clear()
    action(frame)
    assert panel.played == []
    service.release.set()
    assert window.pump(lambda: panel.played == ["2"])


@pytest.mark.parametrize("action", [_playlist, _selected, _collection, _queue_item, _next_track])
def test_stop_cancels_a_lookup_that_is_still_running(window, action):
    frame, service, panel = window.connected()
    service.next_media = _media("2", service.server)
    service.release.clear()
    action(frame)
    frame._playback_panel.stop_playback()
    service.release.set()
    window.pump(lambda: False, timeout=0.3)
    assert panel.played == []


def test_autoplay_does_not_replace_what_the_user_just_chose(window):
    frame, service, panel = window.connected()
    service.next_media = _media("2", service.server)
    _finish(frame, _media("1", service.server))
    assert window.pump(lambda: frame._autoplay_timer)
    service.release.clear()
    service.next_media = _media("3", service.server)
    _selected(frame)
    window.pump(lambda: False, timeout=1.2)
    service.release.set()
    assert window.pump(lambda: panel.played)
    assert panel.played == ["3"]


def test_stop_cancels_a_radio_station_that_is_still_starting(window):
    frame, service, panel = window.connected()
    media = _media("2", service.server)
    service.start_radio_option = lambda option: service._remote((media, _session(media)))
    finished = []
    finish = frame._finish_radio_start
    frame._finish_radio_start = lambda *args: (finish(*args), finished.append(1))
    service.release.clear()
    frame._start_radio_option(SimpleNamespace(label="Artist radio"))
    frame._playback_panel.stop_playback()
    service.release.set()
    assert window.pump(lambda: finished)
    assert panel.played == []


def test_a_server_change_that_finishes_after_signing_out_is_dropped(window):
    frame, service, _panel = window.connected()
    frame._handle_sign_out(None)
    frame._apply_server_change(service, service.server, [SimpleNamespace(title="Movies", key="/m")])
    frame._handle_server_change_error(service, RuntimeError("late"))
    assert frame._nav_tree.GetChildrenCount(frame._nav_tree.GetRootItem()) == 0
    assert window.boxes == []


def test_a_lookup_that_fails_says_so(window):
    frame, service, _panel = window.connected()
    service.start_playlist = MagicMock(side_effect=RuntimeError("server down"))
    _playlist(frame)
    assert window.pump(lambda: window.boxes)
    assert "server down" in window.boxes[0]


# --------------------------------------------------------------- Details panel and colours


def test_a_background_queue_refresh_leaves_the_details_alone(window):
    """Play then started the first Continue Watching item instead of what the user had chosen."""
    frame, service, _panel = window.connected()
    chosen = _media("1", service.server)
    frame._metadata_panel.update_content(chosen.item, chosen)
    service.watch_queues = lambda: service._remote(([_media("7", service.server)], []))
    frame._refresh_watch_queues()
    assert window.pump(lambda: frame._queues_panel._continue_items)
    assert frame._metadata_panel._current_media is chosen


def test_the_first_queue_item_is_shown_when_the_details_are_empty(window):
    frame, service, _panel = window.connected()
    service.watch_queues = lambda: service._remote(([_media("7", service.server)], []))
    frame._refresh_watch_queues()
    assert window.pump(lambda: frame._metadata_panel._current_media)


def test_turning_dark_mode_off_restores_every_colour(window):
    frame = window.open()

    def colours():
        found, todo = {}, [frame]
        while todo:
            win = todo.pop()
            todo.extend(win.GetChildren())
            found[win.GetId()] = (win.GetForegroundColour().Get(), type(win).__name__)
        return found

    before = colours()
    frame._apply_theme(True)
    assert colours() != before
    frame._apply_theme(False)
    assert colours() == before
