"""Shared fixtures for the line-bridge-for-claude-code test suite."""

from __future__ import annotations

import pytest
from unittest.mock import MagicMock


@pytest.fixture
def mock_reply_token() -> str:
    """Provide a fake LINE reply token for testing."""
    return "fake-reply-token-12345"


@pytest.fixture
def mock_line_api() -> MagicMock:
    """Create a mock LINE Messaging API client."""
    return MagicMock()
