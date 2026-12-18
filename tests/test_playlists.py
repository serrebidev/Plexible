"""Tests for PlexService playlist management features."""
from __future__ import annotations

from types import SimpleNamespace


class TestPlaylistFeatures:
    """Test playlist-related functionality."""

    def test_playlists_returns_list(self, plex_service, mock_server, mock_playlist):
        """Test getting all playlists."""
        mock_server.playlists.return_value = [mock_playlist]
        
        playlists = plex_service.playlists()
        
        assert len(playlists) == 1
        assert playlists[0] == mock_playlist

    def test_playlists_with_filters(self, plex_service, mock_server):
        """Test getting playlists with filters."""
        plex_service.playlists(
            playlist_type="audio",
            section_id=1,
            title="Test",
            sort="lastViewedAt",
        )

        mock_server.playlists.assert_called_once_with(
            playlistType="audio",
            sectionId=1,
            title="Test",
            sort="lastViewedAt",
        )

    def test_playlists_supports_section_id_alias_and_filters_unknown_kwargs(self, plex_service, mock_server, mock_playlist):
        """Map sectionId to sectionID and drop unsupported kwargs for older signatures."""
        captured = {}

        def playlists(*, playlistType=None, sectionID=None, title=None):
            captured["playlistType"] = playlistType
            captured["sectionID"] = sectionID
            captured["title"] = title
            return [mock_playlist]

        mock_server.playlists = playlists

        result = plex_service.playlists(
            playlist_type="audio",
            section_id=5,
            title="Road Trip",
            sort="lastViewedAt",
        )

        assert len(result) == 1
        assert captured == {
            "playlistType": "audio",
            "sectionID": 5,
            "title": "Road Trip",
        }

    def test_get_playlist_by_title(self, plex_service, mock_server, mock_playlist):
        """Test getting a specific playlist by title."""
        mock_server.playlist.return_value = mock_playlist
        
        playlist = plex_service.playlist("Test Playlist")
        
        assert playlist == mock_playlist
        mock_server.playlist.assert_called_once_with("Test Playlist")


def test_playlist_load_retries_after_temporary_failure(plex_service, mock_playlist, mock_server):
    item = SimpleNamespace(title="Track", type="track", isFullObject=lambda: True)
    mock_playlist.items.side_effect = [RuntimeError("offline"), [item]]
    mock_server.fetchItems.side_effect = RuntimeError("offline")
    assert plex_service._playlist_items(mock_playlist) == []
    assert plex_service._playlist_items(mock_playlist) == [item]
