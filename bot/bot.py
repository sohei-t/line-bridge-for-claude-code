#!/usr/bin/env python3
"""
LINE -> Claude Code Bridge Bot (Multi-session Support)

Receives messages via LINE DM and forwards them to Claude Code
running inside development sessions.

Usage (LINE DM):
    Run tests                  -> Auto-send if 1 session, picker if multiple
    @worker1 Run tests         -> Send directly to worker1 session
    status                     -> Check status of all sessions
    status claude              -> Check status of specific session
    sessions / ls              -> List all sessions

Environment variables (~/.config/ai-agents/profiles/default.env):
    LINE_CHANNEL_ACCESS_TOKEN=...  # LINE Messaging API channel access token
    LINE_CHANNEL_SECRET=...        # LINE Messaging API channel secret
    LINE_USER_ID=U...              # Allowed LINE user ID (self only)
    SESSION_NAME=claude            # Default session name (default: claude)
    LINE_BRIDGE_PORT=8443          # Webhook server port (default: 8443)
    LINE_MONTHLY_LIMIT=500         # Monthly push message limit (default: 500)

Architecture:
    Config          - Environment variable loading and validation
    SessionManager  - Development session operations (list, send, capture)
    MessageRouter   - Message parsing and command routing
    LineBridgeBot   - Main orchestrator with LINE webhook/event handlers
"""

from __future__ import annotations

import json
import os
import signal
import sys
import re
import subprocess
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from flask import Flask, request, abort
from linebot.v3 import WebhookHandler
from linebot.v3.messaging import (
    ApiClient,
    Configuration,
    MessagingApi,
    FlexMessage,
    FlexContainer,
    PushMessageRequest,
    ReplyMessageRequest,
    TextMessage,
    QuickReply,
    QuickReplyItem,
)
from linebot.v3.webhooks import (
    MessageEvent,
    PostbackEvent,
    TextMessageContent,
)
from linebot.v3.exceptions import InvalidSignatureError


# ===================================================================
# Config
# ===================================================================


class Config:
    """Application configuration loaded from an environment file.

    Reads key-value pairs from the env file, validates that all required
    LINE credentials are present, and configures the logging subsystem.

    Attributes:
        ENV_FILE: Path to the environment variable file.
        LINE_CHANNEL_ACCESS_TOKEN: LINE Messaging API channel access token.
        LINE_CHANNEL_SECRET: LINE Messaging API channel secret.
        LINE_USER_ID: LINE user ID allowed to interact with the bot.
        DEFAULT_SESSION: Default development session name.
        PORT: Webhook server port number.
        MONTHLY_LIMIT: Monthly push message limit (LINE free plan: 500).
        LOG_DIR: Directory for log files.
        PID_FILE: Path to the PID file for duplicate-process prevention.
        LOG_FORMAT: Format string for log messages.
        PANE_CAPTURE_LIMIT: Maximum number of lines to capture from session.
        MESSAGE_MAX_LENGTH: Maximum character length for LINE messages.
        STATUS_PANE_MAX_LENGTH: Maximum character length for status pane output.
        STATUS_LINE_MAX_LENGTH: Maximum character length for a single status line.
    """

    ENV_FILE: Path = Path.home() / ".config/ai-agents/profiles/default.env"
    LOG_FORMAT: str = "%(asctime)s [%(levelname)s] %(message)s"
    PANE_CAPTURE_LIMIT: int = 50
    MESSAGE_MAX_LENGTH: int = 5000
    STATUS_PANE_MAX_LENGTH: int = 2500
    STATUS_LINE_MAX_LENGTH: int = 80

    def __init__(self, env_file: Path | None = None) -> None:
        """Initialize configuration by loading and validating environment variables.

        Args:
            env_file: Optional override for the environment file path.
                      Defaults to ``~/.config/ai-agents/profiles/default.env``.

        Raises:
            FileNotFoundError: If the env file does not exist.
            ValueError: If any required environment variable is missing.
        """
        if env_file is not None:
            self.ENV_FILE = env_file

        env = self._load_env()

        self.LINE_CHANNEL_ACCESS_TOKEN: str = env.get("LINE_CHANNEL_ACCESS_TOKEN", "")
        self.LINE_CHANNEL_SECRET: str = env.get("LINE_CHANNEL_SECRET", "")
        self.LINE_USER_ID: str = env.get("LINE_USER_ID", "")
        self.DEFAULT_SESSION: str = env.get("SESSION_NAME", "claude")
        self.PORT: int = int(env.get("LINE_BRIDGE_PORT", "8443"))
        self.MONTHLY_LIMIT: int = int(env.get("LINE_MONTHLY_LIMIT", "500"))

        self._validate()

        self.LOG_DIR: Path = Path.home() / ".claude/line-bot"
        self.LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.PID_FILE: Path = self.LOG_DIR / "bot.pid"
        self.RATE_FILE: Path = self.LOG_DIR / "rate_limit.json"

        self._configure_logging()

    def _load_env(self) -> dict[str, str]:
        """Read the environment file and return a key-value dictionary.

        Returns:
            A dictionary mapping variable names to their string values.

        Raises:
            FileNotFoundError: If ``self.ENV_FILE`` does not exist.
        """
        if not self.ENV_FILE.exists():
            raise FileNotFoundError(f"{self.ENV_FILE} not found")
        env: dict[str, str] = {}
        for line in self.ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                env[key.strip()] = value.strip()
        return env

    def _validate(self) -> None:
        """Validate that all required environment variables are set.

        Raises:
            ValueError: If any required variable is empty or missing.
        """
        if not self.LINE_CHANNEL_ACCESS_TOKEN:
            raise ValueError("LINE_CHANNEL_ACCESS_TOKEN is not set")
        if not self.LINE_CHANNEL_SECRET:
            raise ValueError("LINE_CHANNEL_SECRET is not set")
        if not self.LINE_USER_ID:
            raise ValueError(
                "LINE_USER_ID is not set (required for security)"
            )

    def _configure_logging(self) -> None:
        """Set up file and console logging handlers."""
        logging.basicConfig(
            level=logging.INFO,
            format=self.LOG_FORMAT,
            handlers=[
                logging.FileHandler(self.LOG_DIR / "bot.log"),
                logging.StreamHandler(),
            ],
        )


# ===================================================================
# SessionManager
# ===================================================================


class SessionManager:
    """Manages interactions with development sessions.

    Provides methods to list, verify, send text to, and capture output
    from active development sessions via subprocess calls.

    Attributes:
        capture_lines: Number of lines to capture from the session pane.
    """

    def __init__(self, capture_lines: int = 50) -> None:
        """Initialize the SessionManager.

        Args:
            capture_lines: Number of lines to capture from the pane
                           (default: 50).
        """
        self.capture_lines: int = capture_lines

    def list_sessions(self) -> list[str]:
        """Return a list of active development session names.

        Returns:
            A list of session name strings. Returns an empty list if
            no sessions are running.
        """
        result = subprocess.run(
            ["tmux", "list-sessions", "-F", "#{session_name}"],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            return []
        return [s.strip() for s in result.stdout.splitlines() if s.strip()]

    def session_exists(self, name: str) -> bool:
        """Check whether a session with the given name exists.

        Args:
            name: The session name to check.

        Returns:
            True if the session exists, False otherwise.
        """
        result = subprocess.run(
            ["tmux", "has-session", "-t", name],
            capture_output=True,
        )
        return result.returncode == 0

    def send(self, session: str, text: str) -> bool:
        """Send text to a session followed by an Enter keystroke.

        Args:
            session: The target session name.
            text: The text to send.

        Returns:
            True if the text was sent successfully, False if the
            session does not exist.
        """
        if not self.session_exists(session):
            return False
        subprocess.run(
            ["tmux", "send-keys", "-t", session, "-l", text],
        )
        subprocess.run(
            ["tmux", "send-keys", "-t", session, "Enter"],
        )
        return True

    def capture(self, session: str, lines: int | None = None) -> str:
        """Capture the current pane content of a session.

        Args:
            session: The session name to capture.
            lines: Number of lines to capture. Defaults to
                   ``self.capture_lines``.

        Returns:
            The captured pane text. Returns ``"(no session)"`` if
            the session does not exist, or ``"(empty)"`` if the pane
            is empty.
        """
        if not self.session_exists(session):
            return "(no session)"
        capture_count = lines if lines is not None else self.capture_lines
        result = subprocess.run(
            [
                "tmux",
                "capture-pane",
                "-t",
                session,
                "-p",
                "-l",
                str(capture_count),
            ],
            capture_output=True,
            text=True,
        )
        return result.stdout.strip() or "(empty)"


# ===================================================================
# RateLimiter
# ===================================================================


class RateLimiter:
    """Tracks monthly push message usage against the LINE free plan limit.

    Persists counts to a JSON file so they survive bot restarts.

    Attributes:
        limit: Maximum messages per month.
        rate_file: Path to the JSON persistence file.
    """

    def __init__(self, limit: int, rate_file: Path) -> None:
        """Initialize the RateLimiter.

        Args:
            limit: Maximum push messages allowed per month.
            rate_file: Path to the JSON file for persisting counts.
        """
        self.limit: int = limit
        self.rate_file: Path = rate_file
        self._lock: threading.Lock = threading.Lock()

    def _load(self) -> dict[str, Any]:
        """Load rate limit data from the persistence file.

        Returns:
            A dictionary with 'month' (str) and 'count' (int) keys.
        """
        if not self.rate_file.exists():
            return {"month": "", "count": 0}
        try:
            data = json.loads(self.rate_file.read_text())
            return {"month": data.get("month", ""), "count": data.get("count", 0)}
        except (json.JSONDecodeError, OSError):
            return {"month": "", "count": 0}

    def _save(self, data: dict[str, Any]) -> None:
        """Save rate limit data to the persistence file.

        Args:
            data: Dictionary with 'month' and 'count' keys.
        """
        try:
            self.rate_file.write_text(json.dumps(data))
        except OSError:
            pass

    def _current_month(self) -> str:
        """Return the current month as a YYYY-MM string.

        Returns:
            The current month string.
        """
        return datetime.now(timezone.utc).strftime("%Y-%m")

    def check_and_increment(self) -> tuple[bool, int, int]:
        """Check if a push message is allowed and increment the counter.

        Returns:
            A tuple of (allowed, current_count, limit). If the current
            month differs from the stored month, the counter resets.
        """
        with self._lock:
            data = self._load()
            current_month = self._current_month()

            if data["month"] != current_month:
                data = {"month": current_month, "count": 0}

            if data["count"] >= self.limit:
                return False, data["count"], self.limit

            data["count"] += 1
            self._save(data)
            return True, data["count"], self.limit

    def get_usage(self) -> tuple[int, int]:
        """Return current usage without incrementing.

        Returns:
            A tuple of (current_count, limit).
        """
        with self._lock:
            data = self._load()
            current_month = self._current_month()
            if data["month"] != current_month:
                return 0, self.limit
            return data["count"], self.limit


# ===================================================================
# MessageRouter
# ===================================================================


class MessageRouter:
    """Parses and classifies incoming LINE messages.

    Determines whether a message is a special command (status, sessions/ls),
    a mention-targeted message, or a regular prompt, and provides the
    parsed result.

    Attributes:
        COMMAND_SESSIONS: Set of command strings that trigger session listing.
        COMMAND_STATUS: The command prefix for status queries.
        CC_PREFIX: Optional prefix that is stripped from messages.
    """

    COMMAND_SESSIONS: frozenset[str] = frozenset({"sessions", "ls"})
    COMMAND_STATUS: str = "status"
    CC_PREFIX: str = "cc:"

    _MENTION_RE: re.Pattern[str] = re.compile(r"^@(\S+)\s+(.*)", re.DOTALL)

    def parse_mention(self, text: str) -> tuple[str | None, str]:
        """Extract a leading ``@session`` mention from the text.

        Parses inputs like ``'@worker1 run tests'`` into a session name
        and the remaining message body.

        Args:
            text: The raw message text.

        Returns:
            A tuple of ``(session_name, message_body)``. If no mention
            is found, returns ``(None, original_text)``.
        """
        m = self._MENTION_RE.match(text)
        if m:
            return m.group(1), m.group(2).strip()
        return None, text

    def strip_cc_prefix(self, text: str) -> str:
        """Remove the optional ``cc:`` prefix from a message.

        Args:
            text: The raw message text.

        Returns:
            The text with the ``cc:`` prefix removed and stripped, or the
            original text if the prefix is not present.
        """
        if text.lower().startswith(self.CC_PREFIX):
            return text[len(self.CC_PREFIX):].strip()
        return text

    def is_status_command(self, text: str) -> bool:
        """Check whether the text is a status command.

        Args:
            text: The lowercased, stripped message text.

        Returns:
            True if the text starts with ``'status'``.
        """
        return text.lower().strip().startswith(self.COMMAND_STATUS)

    def is_sessions_command(self, text: str) -> bool:
        """Check whether the text is a session-listing command.

        Args:
            text: The lowercased, stripped message text.

        Returns:
            True if the text matches ``'sessions'`` or ``'ls'``.
        """
        return text.lower().strip() in self.COMMAND_SESSIONS

    def is_valid_command(self, text: str) -> bool:
        """Check whether the text is any recognized special command.

        Args:
            text: The message text to check.

        Returns:
            True if the text is a status or sessions command.
        """
        return self.is_status_command(text) or self.is_sessions_command(text)


# ===================================================================
# LineBridgeBot
# ===================================================================


class LineBridgeBot:
    """Main LINE Bot orchestrator.

    Initializes the Flask application and LINE webhook handler, registers
    event handlers, and manages the bot lifecycle (PID file, signal
    handling, webhook server startup).

    Attributes:
        config: The application configuration.
        sessions: The session manager.
        router: The message parser and router.
        flask_app: The Flask application instance.
        handler: The LINE webhook handler.
        line_api: The LINE Messaging API client.
        rate_limiter: The push message rate limiter.
        log: The logger for this bot instance.
    """

    def __init__(self, config: Config) -> None:
        """Initialize the LineBridgeBot with the given configuration.

        Args:
            config: A ``Config`` instance with validated settings.
        """
        self.config: Config = config
        self.sessions: SessionManager = SessionManager(
            capture_lines=config.PANE_CAPTURE_LIMIT,
        )
        self.router: MessageRouter = MessageRouter()
        self.rate_limiter: RateLimiter = RateLimiter(
            limit=config.MONTHLY_LIMIT,
            rate_file=config.RATE_FILE,
        )
        self.log: logging.Logger = logging.getLogger(__name__)

        # LINE API setup
        configuration = Configuration(
            access_token=config.LINE_CHANNEL_ACCESS_TOKEN,
        )
        self.api_client: ApiClient = ApiClient(configuration)
        self.line_api: MessagingApi = MessagingApi(self.api_client)
        self.handler: WebhookHandler = WebhookHandler(config.LINE_CHANNEL_SECRET)

        # Flask setup
        self.flask_app: Flask = Flask(__name__)
        self._register_routes()
        self._register_handlers()

    def _register_routes(self) -> None:
        """Register Flask webhook route."""

        @self.flask_app.route("/callback", methods=["POST"])
        def callback() -> str:
            signature = request.headers.get("X-Line-Signature", "")
            body = request.get_data(as_text=True)
            self.log.info(f"Webhook received: {len(body)} bytes")
            try:
                self.handler.handle(body, signature)
            except InvalidSignatureError:
                self.log.warning("Invalid signature")
                abort(400)
            return "OK"

        @self.flask_app.route("/health", methods=["GET"])
        def health() -> str:
            usage, limit = self.rate_limiter.get_usage()
            return json.dumps(
                {
                    "status": "ok",
                    "push_messages": {"used": usage, "limit": limit},
                }
            )

    def _register_handlers(self) -> None:
        """Register all LINE event handlers."""
        self.handler.add(MessageEvent, message=TextMessageContent)(
            self._handle_message
        )
        self.handler.add(PostbackEvent)(self._handle_postback)

    # --- Authorization ---

    def is_allowed(self, user_id: str) -> bool:
        """Check whether the given user ID is authorized.

        Args:
            user_id: The LINE user ID to check.

        Returns:
            True if the user is the allowed user, False otherwise.
        """
        return user_id == self.config.LINE_USER_ID

    # --- Push Message with Rate Limiting ---

    def _push_message(
        self, user_id: str, messages: list[Any]
    ) -> bool:
        """Send a push message with rate limit checking.

        Args:
            user_id: The target LINE user ID.
            messages: List of LINE message objects to send.

        Returns:
            True if the message was sent, False if rate limited.
        """
        allowed, count, limit = self.rate_limiter.check_and_increment()
        if not allowed:
            self.log.warning(
                f"Rate limit reached: {count}/{limit} messages this month"
            )
            return False

        if count >= int(limit * 0.9):
            self.log.warning(
                f"Approaching rate limit: {count}/{limit} messages this month"
            )

        try:
            self.line_api.push_message(
                PushMessageRequest(to=user_id, messages=messages)
            )
            return True
        except Exception as e:
            self.log.error(f"Failed to push message: {e}")
            return False

    # --- Reply helpers ---

    def _reply_text(self, reply_token: str, text: str) -> None:
        """Reply with a plain text message, truncating if necessary.

        Args:
            reply_token: The LINE reply token from the event.
            text: The text to send.
        """
        if len(text) > self.config.MESSAGE_MAX_LENGTH:
            text = text[: self.config.MESSAGE_MAX_LENGTH - 3] + "..."
        try:
            self.line_api.reply_message(
                ReplyMessageRequest(
                    reply_token=reply_token,
                    messages=[TextMessage(text=text)],
                )
            )
        except Exception as e:
            self.log.error(f"Failed to reply: {e}")

    def _reply_with_quick_reply(
        self, reply_token: str, text: str, items: list[QuickReplyItem]
    ) -> None:
        """Reply with a text message that includes quick reply buttons.

        Args:
            reply_token: The LINE reply token from the event.
            text: The text to display.
            items: List of QuickReplyItem objects.
        """
        if len(text) > self.config.MESSAGE_MAX_LENGTH:
            text = text[: self.config.MESSAGE_MAX_LENGTH - 3] + "..."
        try:
            self.line_api.reply_message(
                ReplyMessageRequest(
                    reply_token=reply_token,
                    messages=[
                        TextMessage(
                            text=text,
                            quick_reply=QuickReply(items=items),
                        )
                    ],
                )
            )
        except Exception as e:
            self.log.error(f"Failed to reply with quick reply: {e}")

    def _reply_flex(self, reply_token: str, alt_text: str, flex_dict: dict) -> None:
        """Reply with a Flex Message.

        Args:
            reply_token: The LINE reply token from the event.
            alt_text: Fallback text for notifications.
            flex_dict: The Flex Message container dictionary.
        """
        try:
            self.line_api.reply_message(
                ReplyMessageRequest(
                    reply_token=reply_token,
                    messages=[
                        FlexMessage(
                            alt_text=alt_text,
                            contents=FlexContainer.from_dict(flex_dict),
                        )
                    ],
                )
            )
        except Exception as e:
            self.log.error(f"Failed to reply flex: {e}")

    def _push_flex(self, user_id: str, alt_text: str, flex_dict: dict) -> bool:
        """Push a Flex Message with rate limiting.

        Args:
            user_id: The target LINE user ID.
            alt_text: Fallback text for notifications.
            flex_dict: The Flex Message container dictionary.

        Returns:
            True if the message was sent, False otherwise.
        """
        return self._push_message(
            user_id,
            [
                FlexMessage(
                    alt_text=alt_text,
                    contents=FlexContainer.from_dict(flex_dict),
                )
            ],
        )

    def _push_text(self, user_id: str, text: str) -> bool:
        """Push a plain text message with rate limiting.

        Args:
            user_id: The target LINE user ID.
            text: The text to send.

        Returns:
            True if the message was sent, False otherwise.
        """
        if len(text) > self.config.MESSAGE_MAX_LENGTH:
            text = text[: self.config.MESSAGE_MAX_LENGTH - 3] + "..."
        return self._push_message(user_id, [TextMessage(text=text)])

    # --- Flex Message Builders ---

    @staticmethod
    def _build_session_picker_flex(
        sessions: list[str], prompt: str
    ) -> dict:
        """Build a Flex Message for session selection.

        Args:
            sessions: List of available session names.
            prompt: The message to embed in postback data.

        Returns:
            A Flex Message container dictionary.
        """
        prompt_truncated = prompt[:300]

        buttons = []
        for name in sessions:
            postback_data = json.dumps(
                {"action": "send", "session": name, "prompt": prompt_truncated}
            )
            buttons.append(
                {
                    "type": "button",
                    "action": {
                        "type": "postback",
                        "label": f">> {name}",
                        "data": postback_data,
                        "displayText": f"Send to {name}",
                    },
                    "style": "primary",
                    "margin": "sm",
                }
            )

        return {
            "type": "bubble",
            "header": {
                "type": "box",
                "layout": "vertical",
                "contents": [
                    {
                        "type": "text",
                        "text": "Select Session",
                        "weight": "bold",
                        "size": "lg",
                    }
                ],
            },
            "body": {
                "type": "box",
                "layout": "vertical",
                "contents": [
                    {
                        "type": "text",
                        "text": prompt_truncated,
                        "wrap": True,
                        "size": "sm",
                        "color": "#666666",
                    }
                ],
            },
            "footer": {
                "type": "box",
                "layout": "vertical",
                "contents": buttons,
                "spacing": "sm",
            },
        }

    @staticmethod
    def _build_approve_deny_flex(
        session: str, message: str, pane_content: str
    ) -> dict:
        """Build a Flex Message with Approve/Deny buttons for permission prompts.

        Args:
            session: The session name waiting for input.
            message: The permission prompt message.
            pane_content: Captured session output for context.

        Returns:
            A Flex Message container dictionary.
        """
        if len(pane_content) > 1500:
            pane_content = "...\n" + pane_content[-1500:]
        if len(message) > 500:
            message = message[:500] + "..."

        body_contents: list[dict] = [
            {
                "type": "text",
                "text": message,
                "wrap": True,
                "size": "sm",
            },
        ]

        if pane_content and pane_content not in ("(empty)", "(no session)"):
            body_contents.append(
                {
                    "type": "text",
                    "text": pane_content,
                    "wrap": True,
                    "size": "xxs",
                    "color": "#999999",
                    "margin": "md",
                }
            )

        approve_data = json.dumps({"action": "approve", "session": session})
        deny_data = json.dumps({"action": "deny", "session": session})

        return {
            "type": "bubble",
            "header": {
                "type": "box",
                "layout": "vertical",
                "contents": [
                    {
                        "type": "text",
                        "text": f"Permission Request: {session}",
                        "weight": "bold",
                        "size": "md",
                        "color": "#FF6B00",
                    },
                    {
                        "type": "text",
                        "text": datetime.now().strftime("%H:%M:%S"),
                        "size": "xs",
                        "color": "#999999",
                    },
                ],
            },
            "body": {
                "type": "box",
                "layout": "vertical",
                "contents": body_contents,
            },
            "footer": {
                "type": "box",
                "layout": "horizontal",
                "contents": [
                    {
                        "type": "button",
                        "action": {
                            "type": "postback",
                            "label": "Approve (y)",
                            "data": approve_data,
                            "displayText": "Approved",
                        },
                        "style": "primary",
                        "color": "#28a745",
                    },
                    {
                        "type": "button",
                        "action": {
                            "type": "postback",
                            "label": "Deny (n)",
                            "data": deny_data,
                            "displayText": "Denied",
                        },
                        "style": "primary",
                        "color": "#dc3545",
                        "margin": "sm",
                    },
                ],
                "spacing": "sm",
            },
        }

    @staticmethod
    def _build_completion_flex(
        dir_name: str, summary: str, pane_content: str
    ) -> dict:
        """Build a Flex Message for task completion notification.

        Args:
            dir_name: The working directory name.
            summary: Summary of the assistant's response.
            pane_content: Captured session output.

        Returns:
            A Flex Message container dictionary.
        """
        if len(summary) > 2000:
            summary = summary[:2000] + "..."
        if len(pane_content) > 1500:
            pane_content = "...\n" + pane_content[-1500:]

        body_contents: list[dict] = []
        if summary:
            body_contents.append(
                {
                    "type": "text",
                    "text": summary,
                    "wrap": True,
                    "size": "sm",
                }
            )
        if pane_content and pane_content not in ("(empty)", "(no session)"):
            body_contents.append(
                {
                    "type": "text",
                    "text": pane_content,
                    "wrap": True,
                    "size": "xxs",
                    "color": "#999999",
                    "margin": "md",
                }
            )

        if not body_contents:
            body_contents.append(
                {"type": "text", "text": "Task completed.", "size": "sm"}
            )

        return {
            "type": "bubble",
            "header": {
                "type": "box",
                "layout": "vertical",
                "contents": [
                    {
                        "type": "text",
                        "text": "Claude Code Complete",
                        "weight": "bold",
                        "size": "md",
                        "color": "#28a745",
                    },
                    {
                        "type": "text",
                        "text": f"{dir_name}  {datetime.now().strftime('%H:%M:%S')}",
                        "size": "xs",
                        "color": "#999999",
                    },
                ],
            },
            "body": {
                "type": "box",
                "layout": "vertical",
                "contents": body_contents,
            },
        }

    # --- Event Handlers ---

    def _handle_message(self, event: MessageEvent) -> None:
        """Handle incoming LINE text messages and route them appropriately.

        Ignores messages from unauthorized users. Routes special commands
        (status, sessions/ls) to their handlers, and forwards regular
        messages to development sessions.

        Args:
            event: The LINE MessageEvent payload.
        """
        user_id: str = event.source.user_id
        text: str = event.message.text.strip()
        reply_token: str = event.reply_token

        self.log.info(f"Message from user: {user_id}, text: {text[:50]}")

        if not self.is_allowed(user_id):
            self.log.warning(f"Unauthorized user: {user_id}")
            return

        # Strip optional cc: prefix
        prompt: str = self.router.strip_cc_prefix(text)

        if not prompt:
            self._reply_text(reply_token, "Message is empty. Please enter a command.")
            return

        # --- Special commands ---
        if self.router.is_status_command(prompt):
            self._handle_status(prompt, reply_token)
            return

        if self.router.is_sessions_command(prompt):
            self._handle_sessions_list(reply_token)
            return

        # --- @mention parsing ---
        target_session, prompt = self.router.parse_mention(prompt)

        if target_session:
            self._send_to_session(target_session, prompt, reply_token)
            return

        # --- Auto-detect session ---
        sessions: list[str] = self.sessions.list_sessions()

        if len(sessions) == 0:
            self._reply_text(
                reply_token,
                "No development sessions found. Start a session first.",
            )
            return

        if len(sessions) == 1:
            self._send_to_session(sessions[0], prompt, reply_token)
            return

        # Multiple sessions -> show Flex Message session picker
        self._show_session_picker(sessions, prompt, reply_token)

    def _handle_postback(self, event: PostbackEvent) -> None:
        """Handle postback events from Flex Message buttons.

        Routes approve/deny actions and session selection actions.

        Args:
            event: The LINE PostbackEvent payload.
        """
        user_id: str = event.source.user_id
        reply_token: str = event.reply_token

        if not self.is_allowed(user_id):
            self.log.warning(f"Unauthorized postback from: {user_id}")
            return

        try:
            data: dict[str, str] = json.loads(event.postback.data)
        except (json.JSONDecodeError, AttributeError):
            self._reply_text(reply_token, "Error processing action.")
            return

        action: str = data.get("action", "")
        session: str = data.get("session", "") or self.config.DEFAULT_SESSION

        if action == "approve":
            if self.sessions.send(session, "y"):
                self._reply_text(reply_token, f"Approved: {session}")
            else:
                self._reply_text(reply_token, f"Failed to send to {session}")

        elif action == "deny":
            if self.sessions.send(session, "n"):
                self._reply_text(reply_token, f"Denied: {session}")
            else:
                self._reply_text(reply_token, f"Failed to send to {session}")

        elif action == "send":
            prompt: str = data.get("prompt", "")
            if not prompt:
                self._reply_text(reply_token, "Empty message. Try again.")
                return
            self._send_to_session(session, prompt, reply_token)

        else:
            self._reply_text(reply_token, f"Unknown action: {action}")

    def _handle_status(self, prompt: str, reply_token: str) -> None:
        """Process the ``status`` command and display session state.

        Args:
            prompt: The user's command string.
            reply_token: The LINE reply token.
        """
        parts: list[str] = prompt.split(maxsplit=1)
        sessions: list[str] = self.sessions.list_sessions()

        if len(parts) >= 2:
            target: str = parts[1].strip()
            if self.sessions.session_exists(target):
                pane: str = self.sessions.capture(target)
                if len(pane) > self.config.STATUS_PANE_MAX_LENGTH:
                    pane = "...\n" + pane[-self.config.STATUS_PANE_MAX_LENGTH:]
                self._reply_text(reply_token, f"[{target}] Running\n\n{pane}")
            else:
                self._reply_text(reply_token, f"[{target}] Not found")
            return

        if not sessions:
            self._reply_text(
                reply_token,
                "No development sessions found. Start a session first.",
            )
            return

        # Show usage info
        usage, limit = self.rate_limiter.get_usage()

        lines: list[str] = [f"Sessions ({len(sessions)}) | Push: {usage}/{limit}"]
        for s in sessions:
            pane = self.sessions.capture(s)
            last_lines: list[str] = [
                line for line in pane.splitlines() if line.strip()
            ]
            last_line: str = last_lines[-1] if last_lines else "(empty)"
            if len(last_line) > self.config.STATUS_LINE_MAX_LENGTH:
                last_line = (
                    last_line[: self.config.STATUS_LINE_MAX_LENGTH] + "..."
                )
            lines.append(f"  [{s}] {last_line}")

        self._reply_text(reply_token, "\n".join(lines))

    def _handle_sessions_list(self, reply_token: str) -> None:
        """List all running sessions.

        Args:
            reply_token: The LINE reply token.
        """
        sessions: list[str] = self.sessions.list_sessions()
        if not sessions:
            self._reply_text(
                reply_token,
                "No development sessions found. Start a session first.",
            )
            return
        lines: list[str] = [f"Sessions ({len(sessions)}):"]
        for s in sessions:
            lines.append(f"  - {s}")
        self._reply_text(reply_token, "\n".join(lines))

    def _send_to_session(
        self, session: str, prompt: str, reply_token: str
    ) -> None:
        """Send a message to the specified session and notify LINE.

        Args:
            session: The target session name.
            prompt: The message to send.
            reply_token: The LINE reply token.
        """
        if not self.sessions.session_exists(session):
            self._reply_text(reply_token, f"[{session}] Not found")
            return

        if self.sessions.send(session, prompt):
            self.log.info(f"Sent to session:{session}: {prompt[:80]}")
            display_prompt = prompt if len(prompt) <= 100 else prompt[:100] + "..."
            self._reply_text(
                reply_token, f">> {session}\n{display_prompt}"
            )
        else:
            self._reply_text(reply_token, f"Failed to send to {session}")

    def _show_session_picker(
        self, sessions: list[str], prompt: str, reply_token: str
    ) -> None:
        """Display a Flex Message for selecting a target session.

        Args:
            sessions: List of available session names.
            prompt: The message to embed in postback data.
            reply_token: The LINE reply token.
        """
        flex_dict = self._build_session_picker_flex(sessions, prompt)
        self._reply_flex(reply_token, "Select session", flex_dict)

    # --- Lifecycle ---

    def _kill_existing(self) -> None:
        """Terminate an existing bot process identified by the PID file."""
        if not self.config.PID_FILE.exists():
            return
        try:
            old_pid: int = int(self.config.PID_FILE.read_text().strip())
            os.kill(old_pid, signal.SIGTERM)
            self.log.info(f"Killed existing process (PID {old_pid})")
        except (ValueError, ProcessLookupError, PermissionError):
            pass
        self.config.PID_FILE.unlink(missing_ok=True)

    def _cleanup(self, _sig: int = 0, _frame: Any = None) -> None:
        """Remove the PID file and exit on termination signals."""
        self.config.PID_FILE.unlink(missing_ok=True)
        sys.exit(0)

    def start(self) -> None:
        """Start the LINE Bot webhook server.

        Kills any existing bot process, writes the current PID file,
        registers signal handlers, and starts the Flask server.
        """
        self._kill_existing()
        self.config.PID_FILE.write_text(str(os.getpid()))
        signal.signal(signal.SIGTERM, self._cleanup)
        signal.signal(signal.SIGINT, self._cleanup)

        self.log.info(
            f"LINE Bridge Bot starting... (PID {os.getpid()}, "
            f"port: {self.config.PORT}, "
            f"default session: {self.config.DEFAULT_SESSION})"
        )
        try:
            self.flask_app.run(
                host="0.0.0.0",
                port=self.config.PORT,
                debug=False,
            )
        finally:
            self.config.PID_FILE.unlink(missing_ok=True)


# ===================================================================
# Module-level entry point
# ===================================================================


def main() -> None:
    """Start the LINE Bridge Bot."""
    config = Config()
    bot = LineBridgeBot(config)
    bot.start()


if __name__ == "__main__":
    main()
