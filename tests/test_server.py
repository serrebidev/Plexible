"""Tests for PlexService server administration features."""
from __future__ import annotations

from unittest.mock import MagicMock


class TestClients:
    """Test client management."""

    def test_clients(self, plex_service, mock_server):
        """Test getting connected clients."""
        client = MagicMock()
        client.title = "Plex for Windows"
        mock_server.clients.return_value = [client]
        
        clients = plex_service.clients()
        
        assert len(clients) == 1
        mock_server.clients.assert_called_once()

    def test_client_by_name(self, plex_service, mock_server):
        """Test getting a specific client."""
        client = MagicMock()
        mock_server.client.return_value = client
        
        result = plex_service.client("Plex for Windows")
        
        assert result == client
        mock_server.client.assert_called_once_with("Plex for Windows")
