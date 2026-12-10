#!/bin/bash
INPUT=$(cat)
OS="$(uname -s)"

# JSON 파싱
if command -v jq &>/dev/null; then
  MESSAGE=$(echo "$INPUT" | jq -r '.message // (if .tool_name == "AskUserQuestion" then "선택 필요: " + (.tool_input.questions[0].question // "") else null end) // "Needs your attention"')
  PROJECT_DIR=$(echo "$INPUT" | jq -r '.cwd // ""')
elif command -v python3 &>/dev/null; then
  MESSAGE=$(echo "$INPUT" | python3 -c "import sys,json; d=json.load(sys.stdin); q=(d.get('tool_input') or {}).get('questions') or [{}]; print(d.get('message') or ('선택 필요: ' + (q[0].get('question') or '') if d.get('tool_name') == 'AskUserQuestion' else 'Needs your attention'))")
  PROJECT_DIR=$(echo "$INPUT" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('cwd',''))")
else
  MESSAGE="Needs your attention"
  PROJECT_DIR=""
fi

PROJECT_NAME=$(basename "$PROJECT_DIR" 2>/dev/null || echo "unknown")
TITLE="Claude Code — $PROJECT_NAME"

json_escape() {
  if command -v jq &>/dev/null; then
    jq -Rn --arg value "$1" '$value'
  elif command -v python3 &>/dev/null; then
    VALUE="$1" python3 -c 'import json, os; print(json.dumps(os.environ["VALUE"]))'
  else
    printf '"%s"' "$(printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g')"
  fi
}

# OS별 데스크탑 알림
case "$OS" in
  Linux)
    if grep -qi microsoft /proc/version 2>/dev/null; then
      # WSL — Windows 토스트
      CLAUDE_NOTIFY_TITLE="$TITLE" CLAUDE_NOTIFY_MESSAGE="$MESSAGE" powershell.exe -NoProfile -Command "
        [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > \$null
        \$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
        \$textNodes = \$template.GetElementsByTagName('text')
        \$textNodes.Item(0).AppendChild(\$template.CreateTextNode(\$env:CLAUDE_NOTIFY_TITLE)) > \$null
        \$textNodes.Item(1).AppendChild(\$template.CreateTextNode(\$env:CLAUDE_NOTIFY_MESSAGE)) > \$null
        \$toast = [Windows.UI.Notifications.ToastNotification]::new(\$template)
        [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Claude Code').Show(\$toast)
      " >/dev/null 2>&1 &
    elif command -v notify-send &>/dev/null; then
      notify-send "$TITLE" "$MESSAGE" >/dev/null 2>&1 &
    fi
    ;;
  Darwin)
    osascript - "$TITLE" "$MESSAGE" >/dev/null 2>&1 <<'APPLESCRIPT' &
on run argv
  display notification (item 2 of argv) with title (item 1 of argv)
end run
APPLESCRIPT
    ;;
esac

# Slack 알림 (CLAUDE_SLACK_WEBHOOK_URL 또는 SLACK_WEBHOOK_URL 필요)
# Claude Code를 터미널 밖(데스크톱 앱, IDE, daemon)에서 띄우면 ~/.zshrc.local이
# 로드되지 않으므로, 변수가 없으면 그 파일의 export 줄에서 값만 읽는다.
CLAUDE_SLACK_WEBHOOK_URL="${CLAUDE_SLACK_WEBHOOK_URL:-$SLACK_WEBHOOK_URL}"
if [ -z "$CLAUDE_SLACK_WEBHOOK_URL" ] && [ -r "$HOME/.zshrc.local" ]; then
  CLAUDE_SLACK_WEBHOOK_URL=$(sed -nE \
    "s/^[[:space:]]*(export[[:space:]]+)?(CLAUDE_)?SLACK_WEBHOOK_URL=[\"']?([^\"'[:space:]]+)[\"']?.*/\3/p" \
    "$HOME/.zshrc.local" | tail -n 1)
fi
if [ -n "$CLAUDE_SLACK_WEBHOOK_URL" ]; then
  SLACK_TEXT=":robot_face:  *${PROJECT_NAME}*
${MESSAGE}"
  PAYLOAD='{"blocks":[{"type":"section","text":{"type":"mrkdwn","text":'"$(json_escape "$SLACK_TEXT")"'}}]}'
  curl -s -X POST "$CLAUDE_SLACK_WEBHOOK_URL" \
    -H 'Content-Type: application/json' \
    -d "$PAYLOAD" > /dev/null 2>&1 &
fi

# 터미널 벨: hook 출력의 terminalSequence로 Claude Code가 터미널에 BEL을 보낸다.
# (hook은 터미널이 없는 세션에서 실행되므로 /dev/tty에 직접 쓸 수 없다)
printf '%s\n' '{"terminalSequence":"\u0007"}'
