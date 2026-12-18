"""Tests for PlexService collection management features."""
from __future__ import annotations

from types import SimpleNamespace


class TestCollectionFeatures:
    """Test collection-related functionality."""

    def test_get_collection_by_title(self, plex_service, mock_library_section, mock_collection):
        """Test getting a specific collection by title."""
        mock_library_section.collection.return_value = mock_collection
        
        collection = plex_service.collection(mock_library_section, "Test Collection")
        
        assert collection == mock_collection
        mock_library_section.collection.assert_called_once_with("Test Collection")


def test_collection_load_retries_after_temporary_failure(plex_service, mock_collection, mock_server):
    item = SimpleNamespace(title="Movie", type="movie", isFullObject=lambda: True)
    mock_collection.items.side_effect = [RuntimeError("offline"), [item]]
    mock_collection.children.return_value = []
    mock_server.fetchItems.side_effect = RuntimeError("offline")
    assert plex_service.collection_items(mock_collection) == []
    assert plex_service.collection_items(mock_collection) == [item]
