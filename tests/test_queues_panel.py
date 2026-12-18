"""Background refreshes of Continue Watching must not disturb what the user is doing."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

wx = pytest.importorskip("wx")

from plex_client.plex_service import PlayableMedia


def _media(title, key):
    item = SimpleNamespace(type="movie", title=title, viewOffset=0, duration=0, ratingKey=key)
    return PlayableMedia(title, "movie", f"/library/metadata/{key}", "", None, 0, item)


@pytest.fixture
def queues():
    from plex_client.ui.content_panel import QueuesPanel

    app = wx.App(False)
    frame = wx.Frame(None)
    selected = []
    panel = QueuesPanel(frame, on_play=lambda media: None, on_select=selected.append, on_refresh=lambda: None)
    yield SimpleNamespace(panel=panel, selected=selected, list=panel.continue_control())
    frame.Destroy()
    app.Destroy()


def test_loading_keeps_the_list_that_is_already_shown(queues):
    queues.panel.show_message_if_empty("Loading...")
    queues.panel.update_lists([_media("A", "1"), _media("B", "2")], [])
    queues.panel.show_message_if_empty("Loading...")
    assert list(queues.list.GetStrings()) == ["A", "B"]


def test_an_update_keeps_the_selection_and_leaves_the_details_alone(queues):
    """The details panel was wiped and Play then started another show."""
    queues.panel.update_lists([_media("A", "1"), _media("B", "2")], [])
    queues.list.SetSelection(1)
    event = wx.CommandEvent(wx.EVT_LISTBOX.typeId, queues.list.GetId())
    event.SetInt(1)
    queues.panel._on_continue_selected(event)
    queues.selected.clear()

    queues.panel.update_lists([_media("C", "3"), _media("A", "1"), _media("B", "2")], [])

    assert queues.list.GetStringSelection() == "B"
    assert queues.selected == []


def test_the_first_item_is_offered_when_nothing_was_selected(queues):
    first = _media("A", "1")
    assert queues.panel.update_lists([first], []) is first
    assert queues.list.GetSelection() == 0
    assert queues.panel.update_lists([first], []) is None
