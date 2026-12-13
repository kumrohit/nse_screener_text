#!/bin/zsh
# Daily data update (run by launchd, see scripts/install_daily_update.sh).
# Prices, NSE daily files, corporate actions, renames, index closes and
# (weekly) index membership — the same as `python -m screener.cli update`.
set -u
cd "${0:A:h}/.." || exit 1
LOG=data/logs/daily_update.log
mkdir -p data/logs
{
  echo "=== $(date '+%Y-%m-%d %H:%M:%S %Z')"
  .venv/bin/python -m screener.cli update
  echo "exit $?"
} >> "$LOG" 2>&1
# keep the log short
tail -n 2000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
