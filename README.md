# LINE Bridge for Claude Code

[![CI](https://github.com/sohei-t/line-bridge-for-claude-code/actions/workflows/ci.yml/badge.svg)](https://github.com/sohei-t/line-bridge-for-claude-code/actions/workflows/ci.yml)

> Bidirectional LINE integration for Claude Code - control AI coding sessions from your phone via LINE Bot with real-time notifications.

Inspired by [slack-bridge-for-claude-code](https://github.com/sohei-t/slack-bridge-for-claude-code).

---

## The Problem

Claude Code runs in terminal sessions on your development machine. When you step away from your desk, you lose the ability to:

- Send new instructions to Claude Code
- Approve or deny permission prompts
- Know when a task finishes

## The Solution

This bridge connects LINE to your Claude Code sessions, giving you full remote control from your phone.

```
Phone (LINE)  <-->  LINE Messaging API  <-->  Bridge Bot  <-->  Claude Code Sessions
```

**Two independent components work together:**

| Component | Direction | Mechanism |
|-----------|-----------|-----------|
| `bot/bot.py` | LINE -> Claude Code | Webhook server receives LINE messages and forwards them to sessions |
| `hooks/line-notify*.sh` | Claude Code -> LINE | Hook scripts push notifications to LINE on events |

---

## Features

### Bidirectional Communication
- **LINE -> Sessions**: Send any text to Claude Code from LINE
- **Sessions -> LINE**: Receive task completion and permission prompt notifications
- **Multi-session**: Route messages to specific sessions with `@session_name`

### Smart Notifications
- **Task Completion**: Flex Message with response summary and session capture
- **Permission Prompts**: Flex Message with Approve/Deny buttons - tap to respond

### Rate Limit Awareness
- Tracks monthly push message usage (LINE free plan: 500/month)
- Warns when approaching the limit
- Configurable via `LINE_MONTHLY_LIMIT`

### Security
- User ID whitelist - only your LINE account can interact
- Unauthorized messages are silently ignored
- PID-based duplicate process prevention

---

## Quick Start

### 1. Create a LINE Bot

1. Go to [LINE Developers Console](https://developers.line.biz/)
2. Create a new **Messaging API channel**
3. In the **Messaging API** tab:
   - Issue a **Channel access token** (long-lived)
   - Note the **Channel secret** from Basic settings
4. In the **Basic settings** tab:
   - Find your **User ID** (starts with `U`)
5. Disable **Auto-reply messages** in the LINE Official Account settings

### 2. Install Dependencies

```bash
pip install line-bot-sdk flask
```

### 3. Configure Environment

```bash
# Create the config directory
mkdir -p ~/.config/ai-agents/profiles

# Create or edit the env file
cat >> ~/.config/ai-agents/profiles/default.env << 'EOF'
LINE_CHANNEL_ACCESS_TOKEN=your-channel-access-token
LINE_CHANNEL_SECRET=your-channel-secret
LINE_USER_ID=your-user-id
LINE_BRIDGE_PORT=8443
SESSION_NAME=claude
LINE_MONTHLY_LIMIT=500
LINE_NOTIFY_ENABLED=true
EOF
```

### 4. Set Up Webhook URL

The bot needs a public URL for LINE to send webhook events to.

**For development (ngrok):**

```bash
# Start the bot
python -m bot.bot

# In another terminal, expose the port
ngrok http 8443
```

Copy the ngrok HTTPS URL (e.g., `https://xxxx.ngrok.io`) and set it in the LINE Developers Console:

1. Go to **Messaging API** tab
2. Set **Webhook URL** to: `https://xxxx.ngrok.io/callback`
3. Enable **Use webhook**
4. Click **Verify** to test

**For production:**

Deploy to a cloud server (AWS, GCP, etc.) with a proper domain and SSL certificate. Set the webhook URL to `https://your-domain.com/callback`.

### 5. Install Hook Scripts

```bash
# Copy hook scripts
mkdir -p ~/.claude/hooks
cp hooks/line-notify.sh ~/.claude/hooks/
cp hooks/line-notify-waiting.sh ~/.claude/hooks/
chmod +x ~/.claude/hooks/line-notify*.sh
```

### 6. Register Hooks in Claude Code

Add to `~/.claude/settings.json`:

```json
{
  "hooks": {
    "Stop": [
      {
        "matcher": "",
        "hooks": [
          {
            "type": "command",
            "command": "bash ~/.claude/hooks/line-notify.sh"
          }
        ]
      }
    ],
    "Notification": [
      {
        "matcher": "permission_prompt",
        "hooks": [
          {
            "type": "command",
            "command": "bash ~/.claude/hooks/line-notify-waiting.sh"
          }
        ]
      }
    ]
  }
}
```

### 7. Start the Bot

```bash
python -m bot.bot
```

---

## Commands Reference

### Text Commands (send via LINE DM)

| Command | Description |
|---------|-------------|
| Any text | Send as instruction to Claude Code |
| `@session_name text` | Send to a specific session |
| `status` | Show all sessions with last output line |
| `status session_name` | Show detailed output of a specific session |
| `sessions` or `ls` | List all active sessions |
| `y` | Approve (shortcut) |
| `n` | Deny (shortcut) |

### Interactive (Flex Messages)

| UI Element | Trigger | Action |
|------------|---------|--------|
| Session picker | Multiple sessions detected | Tap a session button to route your message |
| Approve button | Permission prompt notification | Sends `y` to the session |
| Deny button | Permission prompt notification | Sends `n` to the session |

---

## Configuration

All configuration is loaded from `~/.config/ai-agents/profiles/default.env`:

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `LINE_CHANNEL_ACCESS_TOKEN` | Yes | - | LINE Messaging API channel access token |
| `LINE_CHANNEL_SECRET` | Yes | - | LINE Messaging API channel secret |
| `LINE_USER_ID` | Yes | - | Your LINE user ID (whitelist) |
| `LINE_BRIDGE_PORT` | No | `8443` | Webhook server port |
| `SESSION_NAME` | No | `claude` | Default session name |
| `LINE_MONTHLY_LIMIT` | No | `500` | Monthly push message limit |
| `LINE_NOTIFY_ENABLED` | No | `true` | Enable/disable hook notifications |

---

## Health Check

The bot exposes a health endpoint:

```bash
curl http://localhost:8443/health
# {"status": "ok", "push_messages": {"used": 42, "limit": 500}}
```

---

## Multi-Session Usage

When multiple development sessions are running:

**Automatic session picker:**
```
You: "Run the tests"
Bot: [Flex Message with session buttons]
     >> claude
     >> worker1
```

**Direct mention:**
```
You: "@worker1 Run the tests"
Bot: >> worker1
     Run the tests
```

---

## Architecture

```
+------------------+     +-------------------+     +------------------+
|                  |     |                   |     |                  |
|   LINE App       | <-> |  LINE Platform    | <-> |  Bridge Bot      |
|   (Phone)        |     |  (Webhook/API)    |     |  (Flask Server)  |
|                  |     |                   |     |                  |
+------------------+     +-------------------+     +--------+---------+
                                                            |
                                                   +--------+---------+
                                                   |                  |
                                                   | Session Manager  |
                                                   |  (IPC Bridge)    |
                                                   |                  |
                                                   +--------+---------+
                                                            |
                                                   +--------+---------+
                                                   |                  |
                                                   | Claude Code      |
                                                   | Sessions         |
                                                   |                  |
                                                   +------------------+
```

### Class Structure

| Class | Responsibility |
|-------|---------------|
| `Config` | Load and validate environment configuration |
| `SessionManager` | Interface with development sessions (list, send, capture) |
| `MessageRouter` | Parse messages, detect commands and @mentions |
| `RateLimiter` | Track monthly push message usage |
| `LineBridgeBot` | Orchestrate LINE webhook handling, Flask routes, and session routing |

---

## LINE-Specific Notes

### Rate Limits

LINE's free plan allows **500 push messages per month**. The bot tracks usage and warns when you're approaching the limit. Reply messages (responses to user messages) are **unlimited** and don't count against this quota.

### Message Size

LINE messages are limited to **5000 characters**. The bot automatically truncates long messages.

### Flex Messages

The bot uses LINE [Flex Messages](https://developers.line.biz/en/docs/messaging-api/using-flex-messages/) for rich formatting:
- **Session picker**: Bubble with session buttons
- **Permission prompts**: Bubble with Approve/Deny buttons and session context
- **Completion notifications**: Bubble with summary and session capture

---

## Development

### Run Tests

```bash
pip install pytest flake8
pytest tests/ -v
```

### Lint

```bash
flake8 bot/ --max-line-length=120
```

---

## License

MIT

---

# LINE Bridge for Claude Code (Japanese / 日本語)

LINE と Claude Code を双方向に接続するブリッジボットです。スマートフォンの LINE から Claude Code の操作・通知受信が可能になります。

## 特徴

- **LINE -> セッション**: LINE からテキストを送信して Claude Code を操作
- **セッション -> LINE**: タスク完了・許可プロンプトを LINE に自動通知
- **マルチセッション**: `@session_name` でセッションを指定してメッセージをルーティング
- **レート制限管理**: LINE 無料プランの月500件制限を自動追跡・警告
- **Flex Message**: リッチなカード形式で許可/拒否ボタン、セッション選択を表示

## セットアップ

1. [LINE Developers Console](https://developers.line.biz/) で Messaging API チャンネルを作成
2. `pip install line-bot-sdk flask` で依存関係をインストール
3. `~/.config/ai-agents/profiles/default.env` に認証情報を設定
4. Webhook URL を設定（開発時は ngrok、本番はクラウドサーバー）
5. フックスクリプトを `~/.claude/hooks/` にコピー
6. `~/.claude/settings.json` にフック設定を追加
7. `python -m bot.bot` でボットを起動

## コマンド一覧

| コマンド | 説明 |
|---------|------|
| テキスト | Claude Code に指示として送信 |
| `@session_name テキスト` | 特定のセッションに送信 |
| `status` | 全セッションの状態を表示 |
| `sessions` / `ls` | アクティブなセッション一覧 |
| `y` / `n` | 許可/拒否のショートカット |

## ライセンス

MIT
