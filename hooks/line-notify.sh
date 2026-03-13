#!/bin/bash
set -euo pipefail
# LINE task completion notification script
# Called from Claude Code's Stop hook to send completion notifications
# via LINE push message, including session screen capture.

ENV_FILE="$HOME/.config/ai-agents/profiles/default.env"

# Load environment variables
if [ -f "$ENV_FILE" ]; then
  LINE_NOTIFY_ENABLED=$(grep '^LINE_NOTIFY_ENABLED=' "$ENV_FILE" | cut -d'=' -f2)
  LINE_CHANNEL_ACCESS_TOKEN=$(grep '^LINE_CHANNEL_ACCESS_TOKEN=' "$ENV_FILE" | cut -d'=' -f2)
  LINE_USER_ID=$(grep '^LINE_USER_ID=' "$ENV_FILE" | cut -d'=' -f2)
  SESSION_NAME=$(grep '^SESSION_NAME=' "$ENV_FILE" | cut -d'=' -f2)
fi

SESSION_NAME="${SESSION_NAME:-claude}"

# Exit early if disabled
[ "$LINE_NOTIFY_ENABLED" = "true" ] || exit 0
[ -n "$LINE_CHANNEL_ACCESS_TOKEN" ] || exit 0
[ -n "$LINE_USER_ID" ] || exit 0

# Read JSON from stdin
INPUT=$(cat)

# Export for background Python process
export HOOK_INPUT="$INPUT"
export SESSION_NAME
export ACCESS_TOKEN="$LINE_CHANNEL_ACCESS_TOKEN"
export TARGET_USER="$LINE_USER_ID"

(
python3 << 'PYEOF'
import json, subprocess, sys, os, urllib.request
from datetime import datetime

# Parse input
try:
    data = json.loads(os.environ.get("HOOK_INPUT", "{}"))
except Exception:
    data = {}

cwd = data.get("cwd", "")
last_message = data.get("last_assistant_message", "")
dir_name = os.path.basename(cwd) if cwd else ""
time_str = datetime.now().strftime("%H:%M:%S")
session_name = os.environ.get("SESSION_NAME", "claude")
access_token = os.environ.get("ACCESS_TOKEN", "")
target_user = os.environ.get("TARGET_USER", "")

if not access_token or not target_user:
    sys.exit(0)

# Detect active session name
try:
    detect = subprocess.run(
        ["tmux", "display-message", "-p", "#{session_name}"],
        capture_output=True, text=True, timeout=3
    )
    if detect.returncode == 0 and detect.stdout.strip():
        session_name = detect.stdout.strip()
except Exception:
    pass

# Capture session screen (last 20 lines)
pane_content = ""
try:
    result = subprocess.run(
        ["tmux", "capture-pane", "-t", session_name, "-p", "-l", "30"],
        capture_output=True, text=True, timeout=5
    )
    if result.returncode == 0:
        lines = [l for l in result.stdout.splitlines() if l.strip()]
        pane_content = "\n".join(lines[-20:])
except Exception:
    pass

# Summarize last_assistant_message (first 500 chars)
summary = ""
if last_message:
    msg_lines = [l for l in last_message.strip().splitlines() if l.strip()]
    buf = []
    total = 0
    for line in msg_lines:
        if total + len(line) > 500:
            buf.append("...")
            break
        buf.append(line)
        total += len(line)
    summary = "\n".join(buf) if buf else last_message[:500]

# Build Flex Message
body_contents = []

if summary:
    if len(summary) > 2000:
        summary = summary[:2000] + "..."
    body_contents.append({
        "type": "text",
        "text": summary,
        "wrap": True,
        "size": "sm",
    })

if pane_content:
    if len(pane_content) > 1500:
        pane_content = "...\n" + pane_content[-1500:]
    body_contents.append({
        "type": "text",
        "text": pane_content,
        "wrap": True,
        "size": "xxs",
        "color": "#999999",
        "margin": "md",
    })

if not body_contents:
    body_contents.append({
        "type": "text",
        "text": "Task completed.",
        "size": "sm",
    })

flex_message = {
    "type": "flex",
    "altText": f"Claude Code Complete - {dir_name} ({time_str})",
    "contents": {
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
                    "text": f"{dir_name}  {time_str}",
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
    },
}

# Send LINE push message
headers = {
    "Authorization": f"Bearer {access_token}",
    "Content-Type": "application/json",
}

payload = {
    "to": target_user,
    "messages": [flex_message],
}

req = urllib.request.Request(
    "https://api.line.me/v2/bot/message/push",
    data=json.dumps(payload).encode("utf-8"),
    headers=headers,
    method="POST",
)

try:
    urllib.request.urlopen(req, timeout=10)
except Exception as e:
    print(f"LINE push failed: {e}", file=sys.stderr)

PYEOF
) &

exit 0
