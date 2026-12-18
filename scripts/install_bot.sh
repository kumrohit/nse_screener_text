#!/bin/zsh
# Keep the Telegram bot running in the background (launchd, restarts it
# if it stops, starts it at login).
#   zsh scripts/install_bot.sh                 install / reinstall
#   zsh scripts/install_bot.sh --remove        uninstall
#   zsh scripts/install_bot.sh --restart       restart after a code update
# Uses the same Python you'd run it with by hand (python3.12 by default;
# override with PYTHON=/path/to/python zsh scripts/install_bot.sh).
# Log: data/logs/bot.log. Set it up first: python3.12 -m screener.cli bot-setup
set -eu
REPO="${0:A:h:h}"
LABEL="com.nse-screener.bot"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
PY="${PYTHON:-$(command -v python3.12 || command -v python3)}"

case "${1:-}" in
  --remove)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "Removed the bot service."
    exit 0 ;;
  --restart)
    launchctl kickstart -k "$DOMAIN/$LABEL" && echo "Restarted; log: $REPO/data/logs/bot.log"
    exit 0 ;;
esac

case "$REPO" in
  "$HOME/Downloads"*|"$HOME/Desktop"*|"$HOME/Documents"*)
    echo "⚠️  The project is in $(basename "${REPO:h}")/, which macOS doesn't let background"
    echo "   services read (that's why the daily-update job fails). Either move the project,"
    echo "   e.g. to ~/Projects, and run this again from there, or keep running the bot in a"
    echo "   terminal: python3.12 -m screener.bot"
    exit 1 ;;
esac
if ! "$PY" -c "import screener.bot" 2>/dev/null; then
  (cd "$REPO" && "$PY" -c "import screener.bot") || { echo "Can't import the bot with $PY"; exit 1; }
fi
if [[ ! -f "$REPO/.env" ]] || ! grep -q '^TELEGRAM_BOT_TOKEN=' "$REPO/.env"; then
  echo "No bot token yet: run  $PY -m screener.cli bot-setup  first."
  exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents" "$REPO/data/logs"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$PY</string><string>-m</string><string>screener.bot</string></array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$REPO/data/logs/bot.log</string>
  <key>StandardErrorPath</key><string>$REPO/data/logs/bot.log</string>
</dict>
</plist>
PL
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
launchctl bootstrap "$DOMAIN" "$PLIST"
echo "Installed: the bot starts at login and restarts if it stops ($PLIST)"
echo "It also runs the weekday data update before the evening digest, so the separate"
echo "daily-update job is optional: zsh scripts/install_daily_update.sh --remove"
echo "Log: tail -f $REPO/data/logs/bot.log"
