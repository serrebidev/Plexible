"""What happens when a stream does not play: next address, then exactly one message."""
from __future__ import annotations

import enum
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

wx = pytest.importorskip("wx")

from plex_client.plex_service import PlayableMedia
from plex_client.ui import playback


class _State(enum.Enum):
    NothingSpecial = 0
    Opening = 1
    Buffering = 2
    Playing = 3
    Paused = 4
    Stopped = 5
    Ended = 6
    Error = 7


@pytest.fixture
def player(monkeypatch):
    """A real playback panel on a fake VLC."""
    app = wx.App(False)
    frame = wx.Frame(None)
    started, boxes, stopped_by_user = [], [], []

    class FakePlayer(MagicMock):
        state = _State.Opening

        def get_state(self):
            return self.state

        def set_media(self, media):
            started.append(media)

        def get_time(self):
            return 0

        def get_length(self):
            return 0

        def play(self):
            return 0

    instance = MagicMock()
    instance.media_player_new.side_effect = lambda: FakePlayer()
    instance.media_new.side_effect = lambda url: MagicMock(url=url)
    monkeypatch.setattr(playback, "vlc", SimpleNamespace(State=_State, EventType=MagicMock(), Instance=lambda *a: instance))
    monkeypatch.setattr(playback.PlaybackPanel, "_prepare_libvlc_environment", lambda self, force=False: None)
    monkeypatch.setattr(playback.PlaybackPanel, "_update_vlc_drawable", lambda self, window: None)
    monkeypatch.setattr(playback.screen_reader, "speak", lambda *a, **k: None)
    monkeypatch.setattr(playback.wx, "MessageBox", lambda message, *a, **k: boxes.append(message))
    monkeypatch.setattr(playback.requests, "get", MagicMock(side_effect=AssertionError("no network on the GUI thread")))
    config = SimpleNamespace(get_vlc_path=lambda: None)
    panel = playback.PlaybackPanel(frame, config, on_user_stop=lambda: stopped_by_user.append(True))
    yield SimpleNamespace(
        panel=panel, app=app, started=started, boxes=boxes, stopped_by_user=stopped_by_user,
        urls=lambda: [media.url for media in started],
    )
    panel._cancel_pending_timers()
    frame.Destroy()
    app.Destroy()


def _movie(duration=600_000, offset=0):
    item = SimpleNamespace(duration=duration, type="movie", ratingKey=1)
    return PlayableMedia("Film", "movie", "/library/metadata/1", "http://s/direct?X-Plex-Token=SECRET", "http://s/hls.m3u8?X-Plex-Token=SECRET", offset, item)


def test_playing_never_waits_for_the_network(player):
    assert player.panel.play(_movie()) == "libvlc"


def test_a_failed_stream_is_followed_by_the_other_one(player):
    player.panel.play(_movie())
    player.panel._handle_libvlc_failure("error", player.panel._vlc_player)
    assert [url.split("?")[0] for url in player.urls()] == ["http://s/direct", "http://s/hls.m3u8"]
    assert player.boxes == []
    assert player.panel.get_state()["mode"] == "libvlc"


def test_one_message_once_every_stream_has_failed(player):
    player.panel.play(_movie())
    player.panel._handle_libvlc_failure("error", player.panel._vlc_player)
    last = player.panel._vlc_player
    player.panel._handle_libvlc_failure("error", last)
    player.panel._handle_libvlc_failure("error again", last)  # event and timer both report it
    assert len(player.boxes) == 1
    assert player.panel.get_state()["has_media"] is False


def test_an_error_from_the_previous_item_does_not_stop_the_new_one(player):
    player.panel.play(_movie())
    old = player.panel._vlc_player
    player.panel.play(_movie())
    player.panel._handle_libvlc_failure("late error", old)
    assert len(player.started) == 2
    assert player.panel.get_state()["has_media"] is True


def test_the_other_stream_continues_where_the_first_one_broke(player):
    player.panel.play(_movie())
    player.panel._last_timeline_position = 300_000
    player.panel._handle_libvlc_failure("connection lost", player.panel._vlc_player)
    player.started[-1].add_option.assert_any_call(":start-time=300.000")


@pytest.mark.parametrize("duration, boxes_or_streams", [(2000, 1), (600_000, 2)])
def test_ending_within_seconds_is_a_failure_only_for_long_items(player, duration, boxes_or_streams):
    player.panel.play(_movie(duration))
    player.panel._vlc_player.state = _State.Ended
    player.panel._verify_libvlc_start()
    assert len(player.started) == boxes_or_streams


def test_error_events_are_detached_from_a_finished_player(player):
    """python-vlc's event_detach() takes only the event type; the extra argument raised and was ignored."""
    player.panel.play(_movie())
    manager = player.panel._vlc_event_manager
    player.panel.stop()
    manager.event_detach.assert_any_call(playback.vlc.EventType.MediaPlayerEncounteredError)
    manager.event_detach.assert_any_call(playback.vlc.EventType.MediaPlayerEndReached)


def test_the_token_is_never_printed(player, capsys):
    player.panel.play(_movie())
    out = capsys.readouterr().out
    assert "http://s/direct" in out and "SECRET" not in out


def test_only_the_user_stopping_is_reported_as_such(player):
    player.panel.play(_movie())
    player.panel.stop()
    assert player.stopped_by_user == []
    player.panel.play(_movie())
    player.panel.stop_playback()
    assert player.stopped_by_user == [True]


def test_seeking_while_paused_still_reports_paused(player):
    states = []
    player.panel.play(_movie())
    player.panel.set_timeline_callback(lambda media, state, *rest: states.append(state))
    player.panel.pause()
    player.panel.seek_to(5000)
    assert states[-1] == "paused"


def test_marker_skip_and_description_use_vlc_track_ids(player, monkeypatch):
    from plex_client.video import VideoDetails

    movie = _movie()
    movie.video = VideoDetails(("Main", "AD"), (), 1, ((0, 3000, "intro"),), (0, 8000), "")
    panel = player.panel
    panel._config.get = {"skip_intros": True, "prefer_ad": True}.get
    panel.play(movie)
    vlc_player = panel._vlc_player
    vlc_player.audio_get_track_description.return_value = [(-1, b"Off"), (9, b"One"), (14, b"Two")]
    vlc_player.audio_set_track.return_value = 0
    panel.apply_audio_preference(movie)
    vlc_player.audio_set_track.assert_called_once_with(14)
    seek = MagicMock(return_value=True)
    monkeypatch.setattr(panel, "seek_to", seek)
    panel._check_marker(100)
    panel._check_marker(200)
    seek.assert_called_once_with(3000)
    panel.jump("chapter")
    seek.assert_called_with(8000)
