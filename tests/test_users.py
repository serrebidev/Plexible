"""Tests for PlexService user/sharing management features."""
from __future__ import annotations

from unittest.mock import MagicMock


class TestUserManagement:
    """Test user and sharing management functionality."""

    def test_users(self, plex_service, mock_account):
        """Test getting list of users."""
        user = MagicMock()
        user.username = "friend1"
        mock_account.users.return_value = [user]
        
        users = plex_service.users()
        
        assert len(users) == 1
        mock_account.users.assert_called_once()

    def test_user_by_username(self, plex_service, mock_account):
        """Test getting a specific user."""
        user = MagicMock()
        user.username = "friend1"
        mock_account.user.return_value = user
        
        result = plex_service.user("friend1")
        
        assert result == user
        mock_account.user.assert_called_once_with("friend1")
