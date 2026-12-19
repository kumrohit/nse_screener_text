#!/bin/zsh
# Keep the dashboard running in the background (launchd: starts at login,
# restarts if it stops), so http://127.0.0.1:8601/app is always there.
#   zsh scripts/install_webapp.sh              install / reinstall
#   zsh scripts/install_webapp.sh --remove     uninstall
#   zsh scripts/install_webapp.sh --restart    restart after a code update
# New data needs no restart: the server reloads it on the next request
# after an update. Still only reachable from this Mac (127.0.0.1).
# Port: SCREENER_PORT=8602 zsh scripts/install_webapp.sh (default 8601).
# For the plain-English box, put ANTHROPIC_API_KEY=... in the project's
# .env (git-ignored): background services don't see your shell exports.
# Log: data/logs/webapp.log
set -eu
REPO="${0:A:h:h}"
LABEL="com.nse-screener.webapp"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
PY="${PYTHON:-$(command -v python3.12 || command -v python3)}"
PORT="${SCREENER_PORT:-8601}"

case "${1:-}" in
  --remove)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "Removed the dashboard service."
    exit 0 ;;
  --restart)
    launchctl kickstart -k "$DOMAIN/$LABEL" && echo "Restarted: http://127.0.0.1:$PORT/app/"
    exit 0 ;;
esac

case "$REPO" in
  "$HOME/Downloads"*|"$HOME/Desktop"*|"$HOME/Documents"*)
    echo "⚠️  The project is in $(basename "${REPO:h}")/, which macOS doesn't let background"
    echo "   services read. Move it (e.g. to ~/Projects) and run this again from there."
    exit 1 ;;
esac
(cd "$REPO" && "$PY" -c "import screener.webapp" >/dev/null 2>&1) \
  || { echo "Can't import the web app with $PY"; exit 1; }

launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
sleep 1
if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Port $PORT is in use, probably a screener.webapp you started in a terminal."
  echo "Stop that one (Ctrl-C in its window) and run this again."
  exit 1
fi
if ! grep -q '^ANTHROPIC_API_KEY=' "$REPO/.env" 2>/dev/null; then
  echo "Note: no ANTHROPIC_API_KEY in .env, so the plain-English box will say it's off."
  echo "      Everything else works. Add it with:  echo 'ANTHROPIC_API_KEY=sk-...' >> .env"
fi

mkdir -p "$HOME/Library/LaunchAgents" "$REPO/data/logs"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$PY</string><string>-m</string><string>screener.webapp</string><string>--port</string><string>$PORT</string></array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$REPO/data/logs/webapp.log</string>
  <key>StandardErrorPath</key><string>$REPO/data/logs/webapp.log</string>
</dict>
</plist>
PL
launchctl bootstrap "$DOMAIN" "$PLIST"
for i in {1..30}; do
  curl -s -o /dev/null "http://127.0.0.1:$PORT/api/v2/status" && break
  sleep 2
done
if curl -s -o /dev/null "http://127.0.0.1:$PORT/api/v2/status"; then
  echo "Dashboard running: http://127.0.0.1:$PORT/app/  (starts at login, restarts if it stops)"
else
  echo "Installed, but it isn't answering yet; check: tail -n 30 $REPO/data/logs/webapp.log"
fi
