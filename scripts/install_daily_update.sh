#!/bin/zsh
# Install (or remove with --remove) the weekday 19:30 data update.
#   zsh scripts/install_daily_update.sh            install / reinstall
#   zsh scripts/install_daily_update.sh --remove   uninstall
#   zsh scripts/install_daily_update.sh --now      run it once right away
# NSE publishes the day's files by ~19:00 IST; if the Mac is asleep at
# 19:30, macOS runs the job when it wakes. Log: data/logs/daily_update.log
set -eu
REPO="${0:A:h:h}"
LABEL="com.nse-screener.daily-update"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

if [[ "${1:-}" == "--remove" ]]; then
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "Removed the daily update."
  exit 0
fi
if [[ "${1:-}" == "--now" ]]; then
  launchctl kickstart -k "$DOMAIN/$LABEL" && echo "Started; see $REPO/data/logs/daily_update.log"
  exit 0
fi

mkdir -p "$HOME/Library/LaunchAgents" "$REPO/data/logs"
chmod +x "$REPO/scripts/daily_update.sh"
DAYS=""
for wd in 1 2 3 4 5; do
  DAYS+="    <dict><key>Weekday</key><integer>$wd</integer><key>Hour</key><integer>19</integer><key>Minute</key><integer>30</integer></dict>
"
done
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/zsh</string><string>$REPO/scripts/daily_update.sh</string></array>
  <key>StartCalendarInterval</key>
  <array>
$DAYS  </array>
  <key>StandardOutPath</key><string>$REPO/data/logs/launchd.out</string>
  <key>StandardErrorPath</key><string>$REPO/data/logs/launchd.err</string>
</dict>
</plist>
PL
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
launchctl bootstrap "$DOMAIN" "$PLIST"
echo "Installed: weekdays at 19:30 ($PLIST)"
echo "Run once now with: zsh scripts/install_daily_update.sh --now"
