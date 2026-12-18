"""Tests for lazy expansion in the navigation tree."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

wx = pytest.importorskip("wx")


@pytest.fixture
def tree_setup():
    from plex_client.ui.navigation import NavigationTree

    app = wx.App(False)
    frame = wx.Frame(None)
    release = threading.Event()
    calls = []

    def loader(plex_object):
        calls.append(plex_object)
        release.wait(5)
        return [SimpleNamespace(title=f"Item {i}", type="movie", ratingKey=str(i)) for i in range(3)]

    tree = NavigationTree(frame, loader, lambda _obj: None)
    tree.populate([SimpleNamespace(title="Recently Added", key="/hubs/recent", type="")])
    node, _ = tree.GetFirstChild(tree.GetRootItem())
    yield SimpleNamespace(app=app, tree=tree, node=node, release=release, calls=calls)
    release.set()
    frame.Destroy()
    app.Destroy()


def _labels(tree, item):
    labels = []
    child, cookie = tree.GetFirstChild(item)
    while child and child.IsOk():
        labels.append(tree.GetItemText(child))
        child, cookie = tree.GetNextChild(item, cookie)
    return labels


def _pump_until(app, condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.ProcessPendingEvents()
        wx.Yield()
        if condition():
            return True
        time.sleep(0.01)
    return False


def test_node_stays_open_on_loading_then_shows_children(tree_setup):
    """One Right arrow is enough even when the server is slow."""
    s = tree_setup
    s.tree.Expand(s.node)
    assert s.tree.IsExpanded(s.node)
    assert _labels(s.tree, s.node) == ["Loading..."]
    s.release.set()
    assert _pump_until(s.app, lambda: _labels(s.tree, s.node) == ["Item 0", "Item 1", "Item 2"])
    assert s.tree.IsExpanded(s.node)


def test_expanding_again_while_loading_does_not_load_twice(tree_setup):
    s = tree_setup
    s.tree.Expand(s.node)
    s.tree.Collapse(s.node)
    s.tree.Expand(s.node)
    s.release.set()
    assert _pump_until(s.app, lambda: len(_labels(s.tree, s.node)) == 3)
    assert len(s.calls) == 1


def test_node_collapsed_during_loading_stays_collapsed(tree_setup):
    """If the user moved on, the tree must not reopen behind their back."""
    s = tree_setup
    s.tree.Expand(s.node)
    s.tree.Collapse(s.node)
    s.release.set()
    assert _pump_until(s.app, lambda: len(_labels(s.tree, s.node)) == 3)
    assert not s.tree.IsExpanded(s.node)


def _section(title, key):
    return SimpleNamespace(title=title, key=key, type="")


def test_children_that_arrive_after_a_refresh_are_dropped(tree_setup, monkeypatch):
    """They landed under whichever library had taken over the old tree item."""
    s = tree_setup
    # Windows reuses item handles only sometimes, so look at the attempt as well.
    applied = []
    real = s.tree._replace_children
    monkeypatch.setattr(s.tree, "_replace_children", lambda *a, **k: (applied.append(a), real(*a, **k)))
    s.tree.Expand(s.node)
    s.tree.populate([_section("Movies", "/m"), _section("Music", "/a")])
    s.release.set()
    _pump_until(s.app, lambda: False, timeout=0.5)
    assert applied == []
    root = s.tree.GetRootItem()
    assert _labels(s.tree, root) == ["Movies", "Music"]
    child, cookie = s.tree.GetFirstChild(root)
    while child.IsOk():
        assert _labels(s.tree, child) == ["Loading..."]
        child, cookie = s.tree.GetNextChild(root, cookie)


def test_a_library_can_be_opened_right_after_a_refresh(tree_setup):
    """The load still running for the old item must not block the new one."""
    s = tree_setup
    s.tree.Expand(s.node)
    s.tree.populate([_section("Recently Added", "/hubs/recent")])
    node, _cookie = s.tree.GetFirstChild(s.tree.GetRootItem())
    s.tree.Expand(node)
    assert _pump_until(s.app, lambda: len(s.calls) == 2), "the new item is loaded as well"
    s.release.set()
    assert _pump_until(s.app, lambda: _labels(s.tree, node) == ["Item 0", "Item 1", "Item 2"])


def test_now_playing_stays_after_a_refresh(tree_setup):
    s = tree_setup
    tracks = [SimpleNamespace(title=f"Track {i}", type="track", ratingKey=str(100 + i)) for i in range(3)]
    s.tree.set_queue_items(tracks)
    s.tree.populate([_section("Music", "/a")])
    root = s.tree.GetRootItem()
    assert _labels(s.tree, root) == ["Now Playing", "Music"]
    queue, _cookie = s.tree.GetFirstChild(root)
    assert len(_labels(s.tree, queue)) == 3
    assert s.tree.highlight_queue_index(1)


def test_a_refresh_keeps_the_selected_library(tree_setup):
    s = tree_setup
    s.tree.populate([_section("Movies", "/m"), _section("Music", "/a")])
    s.tree.SelectItem(s.tree.GetLastChild(s.tree.GetRootItem()))
    s.tree.populate([_section("Movies", "/m"), _section("Music", "/a")])
    selected = s.tree.GetSelection()
    assert selected.IsOk() and s.tree.GetItemText(selected) == "Music"


def test_nothing_selected_is_not_an_error(tree_setup):
    """Right after the libraries load nothing is selected; asking raised wxAssertionError."""
    s = tree_setup
    s.tree.UnselectAll()
    assert s.tree.selection_is_queue() is False
