"""Tests for the line-bridge-for-claude-code bot module.

Tests cover the class-based architecture: Config, SessionManager,
MessageRouter, RateLimiter, and LineBridgeBot. Uses mocked subprocess
and LINE API calls.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch, PropertyMock

import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_FAKE_ENV = {
    "LINE_CHANNEL_ACCESS_TOKEN": "fake-channel-access-token",
    "LINE_CHANNEL_SECRET": "fake-channel-secret",
    "LINE_USER_ID": "U_ALLOWED",
    "SESSION_NAME": "claude",
    "LINE_BRIDGE_PORT": "8443",
    "LINE_MONTHLY_LIMIT": "500",
}

_ENV_FILE_CONTENT = "\n".join(f"{k}={v}" for k, v in _FAKE_ENV.items())


def _make_completed(
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    """Helper to build a CompletedProcess for mocking subprocess.run."""
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr,
    )


# ---------------------------------------------------------------------------
# Import bot module with patched env and LINE SDK
# ---------------------------------------------------------------------------

# We don't import bot.bot at module level since it doesn't create
# singletons. Instead, we create instances in fixtures.

from bot.bot import (
    Config,
    SessionManager,
    MessageRouter,
    RateLimiter,
    LineBridgeBot,
)


# ===================================================================
# Config
# ===================================================================


class TestConfig:
    """Tests for the Config class."""

    def test_loads_env_variables(self, tmp_path: Path) -> None:
        """Should correctly load all environment variables."""
        env_file = tmp_path / "test.env"
        env_file.write_text(_ENV_FILE_CONTENT)
        config = Config(env_file=env_file)
        assert config.LINE_CHANNEL_ACCESS_TOKEN == "fake-channel-access-token"
        assert config.LINE_CHANNEL_SECRET == "fake-channel-secret"
        assert config.LINE_USER_ID == "U_ALLOWED"
        assert config.DEFAULT_SESSION == "claude"
        assert config.PORT == 8443
        assert config.MONTHLY_LIMIT == 500

    def test_raises_on_missing_file(self, tmp_path: Path) -> None:
        """Should raise FileNotFoundError when env file doesn't exist."""
        env_file = tmp_path / "nonexistent.env"
        with pytest.raises(FileNotFoundError):
            Config(env_file=env_file)

    def test_raises_on_missing_token(self, tmp_path: Path) -> None:
        """Should raise ValueError when LINE_CHANNEL_ACCESS_TOKEN is missing."""
        env_file = tmp_path / "test.env"
        env_file.write_text(
            "LINE_CHANNEL_SECRET=secret\nLINE_USER_ID=U123\n"
        )
        with pytest.raises(ValueError, match="LINE_CHANNEL_ACCESS_TOKEN"):
            Config(env_file=env_file)

    def test_raises_on_missing_secret(self, tmp_path: Path) -> None:
        """Should raise ValueError when LINE_CHANNEL_SECRET is missing."""
        env_file = tmp_path / "test.env"
        env_file.write_text(
            "LINE_CHANNEL_ACCESS_TOKEN=token\nLINE_USER_ID=U123\n"
        )
        with pytest.raises(ValueError, match="LINE_CHANNEL_SECRET"):
            Config(env_file=env_file)

    def test_raises_on_missing_user_id(self, tmp_path: Path) -> None:
        """Should raise ValueError when LINE_USER_ID is missing."""
        env_file = tmp_path / "test.env"
        env_file.write_text(
            "LINE_CHANNEL_ACCESS_TOKEN=token\nLINE_CHANNEL_SECRET=secret\n"
        )
        with pytest.raises(ValueError, match="LINE_USER_ID"):
            Config(env_file=env_file)

    def test_default_values(self, tmp_path: Path) -> None:
        """Should use default values when optional vars are not set."""
        env_file = tmp_path / "test.env"
        env_file.write_text(
            "LINE_CHANNEL_ACCESS_TOKEN=token\n"
            "LINE_CHANNEL_SECRET=secret\n"
            "LINE_USER_ID=U123\n"
        )
        config = Config(env_file=env_file)
        assert config.DEFAULT_SESSION == "claude"
        assert config.PORT == 8443
        assert config.MONTHLY_LIMIT == 500

    def test_skips_comments_and_blank_lines(self, tmp_path: Path) -> None:
        """Should skip comments and blank lines in env file."""
        env_file = tmp_path / "test.env"
        env_file.write_text(
            "# Comment\n"
            "\n"
            "LINE_CHANNEL_ACCESS_TOKEN=token\n"
            "# Another comment\n"
            "LINE_CHANNEL_SECRET=secret\n"
            "\n"
            "LINE_USER_ID=U123\n"
        )
        config = Config(env_file=env_file)
        assert config.LINE_CHANNEL_ACCESS_TOKEN == "token"

    def test_handles_value_with_equals(self, tmp_path: Path) -> None:
        """Should handle values containing '=' characters."""
        env_file = tmp_path / "test.env"
        env_file.write_text(
            "LINE_CHANNEL_ACCESS_TOKEN=tok=en=123\n"
            "LINE_CHANNEL_SECRET=secret\n"
            "LINE_USER_ID=U123\n"
        )
        config = Config(env_file=env_file)
        assert config.LINE_CHANNEL_ACCESS_TOKEN == "tok=en=123"

    def test_config_constants(self) -> None:
        """Should have sensible default constants."""
        assert Config.PANE_CAPTURE_LIMIT == 50
        assert Config.MESSAGE_MAX_LENGTH == 5000
        assert Config.STATUS_PANE_MAX_LENGTH == 2500
        assert Config.STATUS_LINE_MAX_LENGTH == 80


# ===================================================================
# SessionManager
# ===================================================================


class TestSessionManagerListSessions:
    """Tests for SessionManager.list_sessions()."""

    def setup_method(self) -> None:
        self.mgr = SessionManager(capture_lines=30)

    @patch("bot.bot.subprocess.run")
    def test_returns_session_names(self, mock_run: MagicMock) -> None:
        """Should return a list of session names."""
        mock_run.return_value = _make_completed(stdout="claude\nworker1\nworker2\n")
        result = self.mgr.list_sessions()
        assert result == ["claude", "worker1", "worker2"]

    @patch("bot.bot.subprocess.run")
    def test_returns_empty_on_failure(self, mock_run: MagicMock) -> None:
        """Should return empty list when no sessions are running."""
        mock_run.return_value = _make_completed(returncode=1)
        result = self.mgr.list_sessions()
        assert result == []

    @patch("bot.bot.subprocess.run")
    def test_strips_whitespace(self, mock_run: MagicMock) -> None:
        """Should strip whitespace from session names."""
        mock_run.return_value = _make_completed(stdout="  claude  \n  worker1  \n")
        result = self.mgr.list_sessions()
        assert result == ["claude", "worker1"]

    @patch("bot.bot.subprocess.run")
    def test_skips_blank_lines(self, mock_run: MagicMock) -> None:
        """Should skip blank lines."""
        mock_run.return_value = _make_completed(stdout="claude\n\n\nworker1\n")
        result = self.mgr.list_sessions()
        assert result == ["claude", "worker1"]


class TestSessionManagerSessionExists:
    """Tests for SessionManager.session_exists()."""

    def setup_method(self) -> None:
        self.mgr = SessionManager()

    @patch("bot.bot.subprocess.run")
    def test_returns_true_when_exists(self, mock_run: MagicMock) -> None:
        mock_run.return_value = _make_completed(returncode=0)
        assert self.mgr.session_exists("claude") is True

    @patch("bot.bot.subprocess.run")
    def test_returns_false_when_missing(self, mock_run: MagicMock) -> None:
        mock_run.return_value = _make_completed(returncode=1)
        assert self.mgr.session_exists("nonexistent") is False


class TestSessionManagerSend:
    """Tests for SessionManager.send()."""

    def setup_method(self) -> None:
        self.mgr = SessionManager()

    @patch("bot.bot.subprocess.run")
    def test_sends_text_and_enter(self, mock_run: MagicMock) -> None:
        """Should call send-keys twice (text + Enter) and return True."""
        mock_run.return_value = _make_completed(returncode=0)
        result = self.mgr.send("claude", "hello")
        assert result is True
        # has-session + send-keys (text) + send-keys (Enter)
        assert mock_run.call_count == 3

    @patch("bot.bot.subprocess.run")
    def test_returns_false_when_session_missing(self, mock_run: MagicMock) -> None:
        mock_run.return_value = _make_completed(returncode=1)
        result = self.mgr.send("nonexistent", "hello")
        assert result is False


class TestSessionManagerCapture:
    """Tests for SessionManager.capture()."""

    def setup_method(self) -> None:
        self.mgr = SessionManager(capture_lines=30)

    @patch("bot.bot.subprocess.run")
    def test_captures_pane_content(self, mock_run: MagicMock) -> None:
        def side_effect(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
            cmd = args[0]
            if "has-session" in cmd:
                return _make_completed(returncode=0)
            return _make_completed(stdout="line1\nline2\nline3\n")
        mock_run.side_effect = side_effect
        result = self.mgr.capture("claude")
        assert "line1" in result

    @patch("bot.bot.subprocess.run")
    def test_returns_placeholder_when_missing(self, mock_run: MagicMock) -> None:
        mock_run.return_value = _make_completed(returncode=1)
        result = self.mgr.capture("nonexistent")
        assert result == "(no session)"

    @patch("bot.bot.subprocess.run")
    def test_returns_empty_placeholder(self, mock_run: MagicMock) -> None:
        def side_effect(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
            cmd = args[0]
            if "has-session" in cmd:
                return _make_completed(returncode=0)
            return _make_completed(stdout="")
        mock_run.side_effect = side_effect
        result = self.mgr.capture("claude")
        assert result == "(empty)"

    @patch("bot.bot.subprocess.run")
    def test_capture_with_custom_lines(self, mock_run: MagicMock) -> None:
        def side_effect(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
            cmd = args[0]
            if "has-session" in cmd:
                return _make_completed(returncode=0)
            assert "30" in cmd
            return _make_completed(stdout="content\n")
        mock_run.side_effect = side_effect
        result = self.mgr.capture("s1")
        assert result == "content"


# ===================================================================
# MessageRouter
# ===================================================================


class TestMessageRouter:
    """Tests for the MessageRouter class."""

    def setup_method(self) -> None:
        self.router = MessageRouter()

    def test_parse_mention_extracts(self) -> None:
        session, msg = self.router.parse_mention("@worker1 run tests")
        assert session == "worker1"
        assert msg == "run tests"

    def test_parse_mention_no_mention(self) -> None:
        session, msg = self.router.parse_mention("run tests")
        assert session is None
        assert msg == "run tests"

    def test_parse_mention_multiline(self) -> None:
        session, msg = self.router.parse_mention("@worker1 line1\nline2")
        assert session == "worker1"
        assert "line1" in msg

    def test_parse_mention_at_only(self) -> None:
        session, msg = self.router.parse_mention("@worker1")
        assert session is None
        assert msg == "@worker1"

    def test_strip_cc_prefix(self) -> None:
        assert self.router.strip_cc_prefix("cc: hello") == "hello"
        assert self.router.strip_cc_prefix("CC: hello") == "hello"
        assert self.router.strip_cc_prefix("hello") == "hello"

    def test_is_status_command(self) -> None:
        assert self.router.is_status_command("status") is True
        assert self.router.is_status_command("status claude") is True
        assert self.router.is_status_command("STATUS") is True
        assert self.router.is_status_command("hello") is False

    def test_is_sessions_command(self) -> None:
        assert self.router.is_sessions_command("sessions") is True
        assert self.router.is_sessions_command("ls") is True
        assert self.router.is_sessions_command("LS") is True
        assert self.router.is_sessions_command("list") is False

    def test_is_valid_command(self) -> None:
        assert self.router.is_valid_command("status") is True
        assert self.router.is_valid_command("sessions") is True
        assert self.router.is_valid_command("ls") is True
        assert self.router.is_valid_command("hello") is False


# ===================================================================
# RateLimiter
# ===================================================================


class TestRateLimiter:
    """Tests for the RateLimiter class."""

    def test_allows_under_limit(self, tmp_path: Path) -> None:
        rate_file = tmp_path / "rate.json"
        limiter = RateLimiter(limit=500, rate_file=rate_file)
        allowed, count, limit = limiter.check_and_increment()
        assert allowed is True
        assert count == 1
        assert limit == 500

    def test_blocks_at_limit(self, tmp_path: Path) -> None:
        rate_file = tmp_path / "rate.json"
        limiter = RateLimiter(limit=2, rate_file=rate_file)

        limiter.check_and_increment()  # count=1
        limiter.check_and_increment()  # count=2
        allowed, count, limit = limiter.check_and_increment()  # count=2 (blocked)
        assert allowed is False
        assert count == 2

    def test_resets_on_new_month(self, tmp_path: Path) -> None:
        rate_file = tmp_path / "rate.json"
        rate_file.write_text(json.dumps({"month": "1999-01", "count": 500}))
        limiter = RateLimiter(limit=500, rate_file=rate_file)
        allowed, count, limit = limiter.check_and_increment()
        assert allowed is True
        assert count == 1  # Reset for new month

    def test_get_usage(self, tmp_path: Path) -> None:
        rate_file = tmp_path / "rate.json"
        limiter = RateLimiter(limit=500, rate_file=rate_file)
        limiter.check_and_increment()
        limiter.check_and_increment()
        usage, limit = limiter.get_usage()
        assert usage == 2
        assert limit == 500

    def test_get_usage_resets_on_new_month(self, tmp_path: Path) -> None:
        rate_file = tmp_path / "rate.json"
        rate_file.write_text(json.dumps({"month": "1999-01", "count": 100}))
        limiter = RateLimiter(limit=500, rate_file=rate_file)
        usage, limit = limiter.get_usage()
        assert usage == 0

    def test_handles_missing_file(self, tmp_path: Path) -> None:
        rate_file = tmp_path / "nonexistent" / "rate.json"
        limiter = RateLimiter(limit=500, rate_file=rate_file)
        usage, limit = limiter.get_usage()
        assert usage == 0

    def test_handles_corrupt_file(self, tmp_path: Path) -> None:
        rate_file = tmp_path / "rate.json"
        rate_file.write_text("not json")
        limiter = RateLimiter(limit=500, rate_file=rate_file)
        usage, limit = limiter.get_usage()
        assert usage == 0


# ===================================================================
# LineBridgeBot - Authorization
# ===================================================================


@pytest.fixture
def bot_instance(tmp_path: Path) -> LineBridgeBot:
    """Create a LineBridgeBot instance with mocked LINE API."""
    env_file = tmp_path / "test.env"
    env_file.write_text(_ENV_FILE_CONTENT)

    with patch("bot.bot.ApiClient"), \
         patch("bot.bot.MessagingApi"), \
         patch("bot.bot.WebhookHandler"):
        config = Config(env_file=env_file)
        bot = LineBridgeBot(config)
        bot.line_api = MagicMock()
        return bot


class TestLineBridgeBotAuth:
    """Tests for LineBridgeBot authorization."""

    def test_allowed_user(self, bot_instance: LineBridgeBot) -> None:
        assert bot_instance.is_allowed("U_ALLOWED") is True

    def test_disallowed_user(self, bot_instance: LineBridgeBot) -> None:
        assert bot_instance.is_allowed("U_OTHER") is False

    def test_empty_user(self, bot_instance: LineBridgeBot) -> None:
        assert bot_instance.is_allowed("") is False


# ===================================================================
# LineBridgeBot - Message Handling
# ===================================================================


class TestLineBridgeBotMessageHandling:
    """Tests for LineBridgeBot message event handling."""

    def _make_message_event(
        self, user_id: str, text: str, reply_token: str = "fake-token"
    ) -> MagicMock:
        """Create a mock MessageEvent."""
        event = MagicMock()
        event.source.user_id = user_id
        event.message.text = text
        event.reply_token = reply_token
        return event

    def test_ignores_unauthorized_user(self, bot_instance: LineBridgeBot) -> None:
        event = self._make_message_event("U_UNAUTHORIZED", "hello")
        bot_instance._handle_message(event)
        bot_instance.line_api.reply_message.assert_not_called()

    def test_empty_message_after_prefix(self, bot_instance: LineBridgeBot) -> None:
        event = self._make_message_event("U_ALLOWED", "cc:")
        bot_instance._handle_message(event)
        bot_instance.line_api.reply_message.assert_called_once()

    def test_status_command(self, bot_instance: LineBridgeBot) -> None:
        event = self._make_message_event("U_ALLOWED", "status")
        with patch.object(bot_instance.sessions, "list_sessions", return_value=[]):
            bot_instance._handle_message(event)
        bot_instance.line_api.reply_message.assert_called_once()

    def test_sessions_command(self, bot_instance: LineBridgeBot) -> None:
        event = self._make_message_event("U_ALLOWED", "sessions")
        with patch.object(
            bot_instance.sessions, "list_sessions", return_value=["s1"]
        ):
            bot_instance._handle_message(event)
        bot_instance.line_api.reply_message.assert_called_once()

    def test_ls_command(self, bot_instance: LineBridgeBot) -> None:
        event = self._make_message_event("U_ALLOWED", "ls")
        with patch.object(
            bot_instance.sessions, "list_sessions", return_value=["s1", "s2"]
        ):
            bot_instance._handle_message(event)
        bot_instance.line_api.reply_message.assert_called_once()

    def test_sends_to_single_session(self, bot_instance: LineBridgeBot) -> None:
        event = self._make_message_event("U_ALLOWED", "run tests")
        with patch.object(
            bot_instance.sessions, "list_sessions", return_value=["claude"]
        ), patch.object(
            bot_instance.sessions, "session_exists", return_value=True
        ), patch.object(
            bot_instance.sessions, "send", return_value=True
        ) as mock_send:
            bot_instance._handle_message(event)
            mock_send.assert_called_once_with("claude", "run tests")

    def test_shows_picker_for_multiple_sessions(
        self, bot_instance: LineBridgeBot
    ) -> None:
        event = self._make_message_event("U_ALLOWED", "run tests")
        with patch.object(
            bot_instance.sessions,
            "list_sessions",
            return_value=["claude", "worker1"],
        ):
            bot_instance._handle_message(event)
        bot_instance.line_api.reply_message.assert_called_once()

    def test_mention_sends_to_target(self, bot_instance: LineBridgeBot) -> None:
        event = self._make_message_event("U_ALLOWED", "@worker1 run tests")
        with patch.object(
            bot_instance.sessions, "session_exists", return_value=True
        ), patch.object(
            bot_instance.sessions, "send", return_value=True
        ) as mock_send:
            bot_instance._handle_message(event)
            mock_send.assert_called_once_with("worker1", "run tests")

    def test_no_sessions_found(self, bot_instance: LineBridgeBot) -> None:
        event = self._make_message_event("U_ALLOWED", "hello")
        with patch.object(
            bot_instance.sessions, "list_sessions", return_value=[]
        ):
            bot_instance._handle_message(event)
        bot_instance.line_api.reply_message.assert_called_once()


# ===================================================================
# LineBridgeBot - Postback Handling
# ===================================================================


class TestLineBridgeBotPostback:
    """Tests for LineBridgeBot postback event handling."""

    def _make_postback_event(
        self,
        user_id: str,
        data: dict,
        reply_token: str = "fake-token",
    ) -> MagicMock:
        event = MagicMock()
        event.source.user_id = user_id
        event.postback.data = json.dumps(data)
        event.reply_token = reply_token
        return event

    def test_approve_action(self, bot_instance: LineBridgeBot) -> None:
        event = self._make_postback_event(
            "U_ALLOWED", {"action": "approve", "session": "claude"}
        )
        with patch.object(
            bot_instance.sessions, "send", return_value=True
        ) as mock_send:
            bot_instance._handle_postback(event)
            mock_send.assert_called_once_with("claude", "y")

    def test_deny_action(self, bot_instance: LineBridgeBot) -> None:
        event = self._make_postback_event(
            "U_ALLOWED", {"action": "deny", "session": "claude"}
        )
        with patch.object(
            bot_instance.sessions, "send", return_value=True
        ) as mock_send:
            bot_instance._handle_postback(event)
            mock_send.assert_called_once_with("claude", "n")

    def test_send_action(self, bot_instance: LineBridgeBot) -> None:
        event = self._make_postback_event(
            "U_ALLOWED",
            {"action": "send", "session": "worker1", "prompt": "run tests"},
        )
        with patch.object(
            bot_instance.sessions, "session_exists", return_value=True
        ), patch.object(
            bot_instance.sessions, "send", return_value=True
        ) as mock_send:
            bot_instance._handle_postback(event)
            mock_send.assert_called_once_with("worker1", "run tests")

    def test_unauthorized_postback(self, bot_instance: LineBridgeBot) -> None:
        event = self._make_postback_event(
            "U_UNAUTHORIZED", {"action": "approve", "session": "claude"}
        )
        bot_instance._handle_postback(event)
        bot_instance.line_api.reply_message.assert_not_called()

    def test_unknown_action(self, bot_instance: LineBridgeBot) -> None:
        event = self._make_postback_event(
            "U_ALLOWED", {"action": "unknown", "session": "claude"}
        )
        bot_instance._handle_postback(event)
        bot_instance.line_api.reply_message.assert_called_once()

    def test_invalid_json_postback(self, bot_instance: LineBridgeBot) -> None:
        event = MagicMock()
        event.source.user_id = "U_ALLOWED"
        event.postback.data = "not-json"
        event.reply_token = "fake-token"
        bot_instance._handle_postback(event)
        bot_instance.line_api.reply_message.assert_called_once()


# ===================================================================
# LineBridgeBot - Rate Limiting
# ===================================================================


class TestLineBridgeBotRateLimiting:
    """Tests for LineBridgeBot push message rate limiting."""

    def test_push_allowed_under_limit(self, bot_instance: LineBridgeBot) -> None:
        result = bot_instance._push_text("U_ALLOWED", "hello")
        assert result is True
        bot_instance.line_api.push_message.assert_called_once()

    def test_push_blocked_at_limit(self, bot_instance: LineBridgeBot) -> None:
        bot_instance.rate_limiter = RateLimiter(
            limit=0, rate_file=bot_instance.config.RATE_FILE
        )
        result = bot_instance._push_text("U_ALLOWED", "hello")
        assert result is False
        bot_instance.line_api.push_message.assert_not_called()


# ===================================================================
# LineBridgeBot - Flex Message Builders
# ===================================================================


class TestFlexMessageBuilders:
    """Tests for static Flex Message builder methods."""

    def test_session_picker_flex(self) -> None:
        flex = LineBridgeBot._build_session_picker_flex(
            ["claude", "worker1"], "run tests"
        )
        assert flex["type"] == "bubble"
        assert len(flex["footer"]["contents"]) == 2
        for btn in flex["footer"]["contents"]:
            data = json.loads(btn["action"]["data"])
            assert data["prompt"] == "run tests"
            assert data["action"] == "send"

    def test_approve_deny_flex(self) -> None:
        flex = LineBridgeBot._build_approve_deny_flex(
            "claude", "Allow file write?", "some output"
        )
        assert flex["type"] == "bubble"
        buttons = flex["footer"]["contents"]
        assert len(buttons) == 2
        approve_data = json.loads(buttons[0]["action"]["data"])
        deny_data = json.loads(buttons[1]["action"]["data"])
        assert approve_data["action"] == "approve"
        assert deny_data["action"] == "deny"

    def test_completion_flex(self) -> None:
        flex = LineBridgeBot._build_completion_flex(
            "my-project", "All tests passed", "$ npm test\nPASSED"
        )
        assert flex["type"] == "bubble"
        assert "Complete" in flex["header"]["contents"][0]["text"]

    def test_session_picker_truncates_long_prompt(self) -> None:
        long_prompt = "x" * 500
        flex = LineBridgeBot._build_session_picker_flex(["s1"], long_prompt)
        data = json.loads(flex["footer"]["contents"][0]["action"]["data"])
        assert len(data["prompt"]) <= 300

    def test_approve_deny_truncates_long_content(self) -> None:
        long_content = "x" * 3000
        flex = LineBridgeBot._build_approve_deny_flex(
            "claude", "msg", long_content
        )
        body_text = flex["body"]["contents"][1]["text"]
        assert len(body_text) <= 1504  # "...\n" (4 chars) + 1500

    def test_completion_flex_empty_summary(self) -> None:
        flex = LineBridgeBot._build_completion_flex("proj", "", "")
        body_contents = flex["body"]["contents"]
        assert len(body_contents) >= 1
        assert body_contents[0]["text"] == "Task completed."


# ===================================================================
# LineBridgeBot - Health Endpoint
# ===================================================================


class TestHealthEndpoint:
    """Tests for the /health endpoint."""

    def test_health_returns_ok(self, bot_instance: LineBridgeBot) -> None:
        with bot_instance.flask_app.test_client() as client:
            resp = client.get("/health")
            assert resp.status_code == 200
            data = json.loads(resp.data)
            assert data["status"] == "ok"
            assert "push_messages" in data
