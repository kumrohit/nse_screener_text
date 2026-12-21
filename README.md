# NSE Text Screener

**Screen Nifty 500 stocks in plain English.**

```
$ python -m screener.cli screen "stocks taking support at 50 EMA and in an uptrend"

Screening for: took support at EMA 50 within last 3 bars (low touched within 1.5%,
close held above) AND uptrend (close > EMA50 > EMA200, EMA50 rising)

As of 2026-07-03 — 14 matches

symbol   close  pct_vs_ema50   rsi  vol_ratio  ret_1m_pct  ret_3m_pct  ...
...
```

You describe the setup the way you'd say it to another trader; the tool compiles it into a strict, deterministic filter, echoes its interpretation back so you can verify it understood you, and screens five years of daily NSE data. Price and volume technicals only — it will refuse fundamentals rather than guess.

Use it from the **web UI** (recommended — every match comes with a per-condition evidence trail showing the exact values behind the decision) or the CLI shown above.

## How it works

```
your text ──► LLM parser ──► JSON filter spec ──► validator ──► evaluator ──► results
              (canonical        (the "DSL")        fails loud     pure pandas,
               vocabulary)                         on anything    fully unit-tested
                                                   ambiguous
```

The one rule that makes this trustworthy: **natural language never touches the computation.** The LLM only translates text into a validated spec. Every screen is reproducible from that spec plus the data date, "support" and "uptrend" have exact documented definitions, and you can bypass the LLM entirely with `--json`. Full rationale, formulas, and semantics: [TECHNICAL_DESIGN.md](TECHNICAL_DESIGN.md).

## Setup

Runs on your local machine (NSE and Yahoo block datacenter IPs). Python 3.11+
(3.12 recommended). Keep the project outside ~/Downloads, ~/Desktop and
~/Documents: macOS blocks scheduled jobs from reading those folders.

```bash
git clone <your-repo-url> && cd nse-text-screener
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.lock           # the exact versions CI tests
                                           # (requirements.txt: lower bounds only)
export ANTHROPIC_API_KEY=sk-ant-...        # only needed for plain-English queries

python -m screener.cli backfill            # one-time: Nifty 500 list + 5y history (~10-15 min)
```

No data yet? `python -m screener.webapp` works immediately — it boots into a
labelled 11-stock demo universe so you can explore the interface first.

Keep it fresh with a nightly job (after 18:30 IST, once NSE close data settles):

```bash
python -m screener.cli update && python -m screener.cli verify && python -m screener.cli backup
```

The web UI also has a **"⟳ update data"** button in the header (hidden in demo mode) that runs the same
incremental `update` step in the background and reports the new as-of date when it finishes — handy for an
ad hoc refresh without a terminal, though it doesn't replace the nightly `bhavcopy-update && verify && backup`
pass above.

`update` now also pulls NSE's daily bhavcopy first (so a separate
`bhavcopy-update` is no longer needed), and if Yahoo returns the latest
trading day without prices for some stocks, it retries them and then
fills any still-missing day from NSE's own file — the update report says
how many. `update` also refreshes the indicator-panel cache (`data/{universe}/indicators.parquet`) it
writes through to, so every interactive `screen`/`backtest`/`cohort` command afterward only
ever loads it — never rebuilds from raw prices. `verify` still reads the raw price store
itself for its own integrity checks, independent of the cache. `bhavcopy-update` collects the
side-by-side NSE bhavcopy evidence used for the eventual data-layer-v2 cutover (see
[TECHNICAL_DESIGN.md §4a](TECHNICAL_DESIGN.md)) — it's a manual command today, so if you're
not running it nightly, that evidence collection silently stalls (it did once already).

`backup` snapshots the irreplaceable evidence — cohort records, screen/allocation/backtest
logs, watchlist, saved presets — into a timestamped `data/backups/<ts>/` directory (prices and
the universe list are excluded; `backfill` regenerates those, so they aren't evidence). It
rotates to the 30 most recent snapshots automatically. This is a *local* copy on the same disk
as the data it's backing up — periodically sync `data/backups/` off-machine too (`rclone`,
`rsync` to another host, or a cloud-synced folder), since a local-only backup doesn't survive
a disk failure.

## NSE as the price source (Phase 1)

Prices can come from NSE's own daily files (bhavcopy) instead of Yahoo,
adjusted for splits and bonuses from NSE's corporate-action records —
dividends never adjust prices. Yahoo stays as the fallback for any
history the NSE files don't cover. Run once, in this order:

```bash
python -m screener.cli bhavcopy-backfill --probe   # which NSE source serves each year
python -m screener.cli bhavcopy-backfill           # ~5 years; resumable, Ctrl+C safe
python -m screener.cli corporate-actions           # 5 years of splits/bonuses/dividends
python -m screener.cli source-compare --out disagreements.csv
```

`source-compare` checks daily returns of the two sources over the same
dates and labels each day they differ by more than 1%: `dividend` (Yahoo
folds dividends in), `dividend (Yahoo early)`, `split/bonus`,
`demerger/rights`, `timing` (one source booked the move a day late — in
the first 5-year run this was always Yahoo), `Yahoo seam` (Yahoo's
back-adjustment stops at the wrong date) or `unexplained`.

Demergers and rights issues carry no ratio in NSE's records.
`corporate-actions` implies a price factor from the ex-day closes where
Yahoo adjusted (saved to `data/implied_factors.parquet`;
`corporate-actions --no-fetch` recomputes without downloading). Where
neither source adjusted, set the factor by hand from the published
cost-of-acquisition split:

```bash
python -m screener.cli corp-factor                       # what's set, what's pending
python -m screener.cli corp-factor set VEDL 2026-04-30 0.351 --note "VEDL CoA split"
python -m screener.cli corp-factor remove VEDL 2026-04-30
```

Manual factors (`data/manual_factors.json`) override every other source,
adjust prices only (not volume), and are included in backups.

Demergers get their factor from NSE's ex-date opening price (set in a
special pre-open session for exactly this); a company's published
cost-of-acquisition split is a tax apportionment on book values, not a
price ratio, so it is not used. Bars and actions filed under a stock's
old symbol (TATAMOTORS before TMPV) are moved to today's symbol using
NSE's rename list (`symbol-changes`, refreshed weekly by `update`).

### Point-in-time Nifty 500 membership

Screens on past dates and backtests use the stocks that were in the
index on each date, not today's list (which would keep only the
survivors). The history is rebuilt from NSE Indices' press releases:

```bash
pip install -r requirements.txt                  # adds pdfplumber
python -m screener.cli membership-fetch          # downloads ~130 releases, then builds
python -m screener.cli membership-build          # rebuild from what's downloaded
```

`membership-build` walks back from today's list undoing each change and
checks the index holds exactly 500 stocks before and after every one.
`update` fetches new releases weekly. Former members mostly have no
Yahoo prices (delisted/renamed), so point-in-time results are complete
with NSE prices (`PRIMARY_SOURCE = "bhavcopy"`).

### Benchmark

```bash
python -m screener.cli index-backfill            # NSE daily index closes, ~25 min
```

Relative strength, cohorts and backtests then use Nifty 500
(`BENCHMARK_INDEX`): with dividends reinvested while prices come from
Yahoo (which folds dividends in), the price index with NSE prices — so
stock and benchmark returns are measured the same way. The
total-return series is built from NSE's daily dividend yield (an
approximation of the official TRI). `update` adds each new day.

### Daily update on a schedule (macOS)

```bash
zsh scripts/install_daily_update.sh          # weekdays 19:30 IST
zsh scripts/install_daily_update.sh --now    # run once now
zsh scripts/install_daily_update.sh --remove
```

Log: `data/logs/daily_update.log`. Each run updates the data, then takes
a `backup` (last 30 kept). If `data/logs/launchd.err` shows "can't open
input file" or "Operation not permitted", macOS is blocking background
access to the folder the project is in (Downloads, Desktop, Documents):
move the project (see "Moving the project" below), or give `/bin/zsh`
Full Disk Access in System Settings → Privacy & Security.

Only one data writer runs at a time: `update`, `backfill` and the other
store-writing commands, the daily job and the dashboard's Update button
share a lock (`data/.locks/data-update.lock`). A second one waits up to
30 minutes (the UI says it's busy), so a scheduled run and a manual one
can't interleave their writes.

### Moving the project

```bash
mkdir -p ~/Projects && mv ~/Downloads/Trading_Strategy_Dev/nse_screener ~/Projects/
cd ~/Projects/nse_screener
rm -rf .venv && python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.lock
zsh scripts/install_daily_update.sh --remove   # its plist points at the old path
zsh scripts/install_bot.sh                     # the bot runs the update itself
```

(Or reinstall the daily job with `zsh scripts/install_daily_update.sh` if
you don't use the bot.)

The venv has to be recreated because it records its own path.

### Stock events and intraday bars

The chart drawer has an **Events** section, and Today has two panels:
"Stock-specific moves" (the day's moves that the sector or index doesn't
explain) and your watchlist's upcoming and recent events.

- **Filed events** come from NSE for the whole market: corporate
  announcements (classified as results, rating, order, M&A, fund raising,
  management, regulatory, pledge, ... with an importance), board meetings
  and results dates (including upcoming ones), bulk and block deals,
  insider (PIT) trades and F&O ban days, plus ex-dates from the
  corporate-actions store. `update` fetches the last week each run; for
  history run once:

  ```bash
  python -m screener.cli events-refresh --days-back 365
  ```

  NSE's deals API returns at most 70 rows a request, so bulk and block
  deals are fetched one trading day at a time (a year is about 500
  requests, a few minutes); a day that still hits 70 rows is reported as
  possibly incomplete. Deals of ₹100 crore or more are high importance.

  Each source's last fetch is in `data/events/status.json`; one failing
  never stops the others or the update.
- **Unusual moves** are computed from the panels: the day's return minus
  the sector's median return (or beta x the index for sectors with fewer
  than 5 stocks), flagged when it is at least 2% and either 3 of its own
  60-day standard deviations or on 6x its 50-day median volume (tuned on
  2026 data: about 13 stocks a day, a third with a filing that day or the
  day before, against 17% on calm days). Each is linked to anything filed
  that day or the trading day before (amber arrows on the daily chart).

The drawer's **1D / 5D / 1M / 1Y** tabs show intraday candles with volume
(5-minute, 15-minute and hourly) and session VWAP, from Yahoo by default:
free, delayed, 1-minute bars for 7 days, up to 90-minute for 60 days,
hourly for 730 days. Every fetch is merged into `data/intraday/`, so
history grows beyond Yahoo's window for stocks you look at;
`python -m screener.cli intraday-sync --interval 5m` fills it for the
whole universe. For long intraday backtests a broker feed is the upgrade
(`INTRADAY_PROVIDER`, not implemented yet): Zerodha Kite Connect has
1-minute bars from 2015 for ₹500/month; Upstox has 1-minute from 2022,
free with an account.

### Cohorts: ATR stops and pyramiding

The dashboard's **Cohorts** page replays each cohort's names (same entry,
next open after the cohort was made; same window) under five fixed rule
sets next to plain holding, all net of Zerodha costs and turnover-tiered
slippage:

| Rules | What it does |
|---|---|
| Hold | the cohort's own return |
| Fixed 2 ATR stop | stop 2 × ATR(20) below entry, never moved |
| Chandelier 3 ATR | LeBeau: trail 3 × ATR(22) below the highest high since entry |
| Turtle | Faith's rules: 2N stop, +1 unit every ½N up to 4, every unit's stop raised to 2N below the latest add, exit on a 20-day low |
| Chandelier + pyramid | chandelier exit, adds every 1N, each add half the last, max 3 units |

Plus "Your rules" from the editor. Results are per rupee of the first unit
and in R (1R = 2 × ATR(20) at entry, the same unit for every rule set),
with win rate, share stopped out, days held and peak capital (how much
more money a pyramid put to work). The screen-level table pools every
forward cohort of a screen, since one cohort proves nothing.

Fills are conservative: a gap through a stop fills at the open; if one bar
reaches an add level and the stop, the add is assumed to fill first;
trailing levels use data up to the previous close. A test checks that on
random walks no rule beats holding, which is what theory says and what a
look-ahead bug would break.

What the research says, and why the grid is small and wide:
Kaminski & Lo, "When do stop-loss rules stop losses?" (J. Financial
Markets 2014): stops can't add expected return under a random walk, and
can when returns persist. Lo & Remorov, "Stop-loss strategies with serial
correlation, regime switching, and transaction costs" (J. Financial
Markets 2017): on individual US stocks, tight stops lag buy-and-hold
mostly because of costs. Han, Zhou & Zhu, "Taming momentum crashes"
(2016): stops cut momentum's worst months sharply (gross of costs). Clare,
Seaton, Smith & Thomas, "Breaking into the blackbox" (J. Asset Management
2013): popular stop rules added nothing to an S&P 500 trend rule. Faith,
"Way of the Turtle" (2007) for the Turtle rules; LeBeau for the chandelier
exit. So a rule only earns its place if it beats Hold across many forward
cohorts, net of costs.

### Telegram bot

Alerts and quick lookups on your phone. The bot runs on your computer and
only makes outgoing connections to Telegram (long polling): no webhook, no
open port. It answers linked chats only, never places orders and holds no
broker credentials. Messages pass through Telegram's servers, so
`/settings privacy on` hides rupee amounts.

One-time setup:

```bash
python3.12 -m pip install -r requirements.txt    # adds matplotlib for charts
python3.12 -m screener.cli bot-setup             # paste the token from @BotFather
python3.12 -m screener.bot                       # leave running
# in Telegram, send the bot:  /start <code printed by bot-setup>
python3.12 -m screener.cli bot-test              # checks delivery
```

The token is saved to `.env` (git-ignored, readable only by you);
`TELEGRAM_BOT_TOKEN` in the environment overrides it. Linked chats, alert
state and the sent log live in `data/notify/` (git-ignored).

What it sends (weekdays, IST, all on end-of-day data):

- **19:40, evening**: runs the data update (as `screener.cli update`, then
  `backup`), then the digest: index move and breadth, each followed
  screen's match count with what's new and dropped, watchlist (stops hit,
  names within 1 ATR of their stop, names that no longer meet their screen),
  pairs beyond ±2, filings on watched names, the day's stock-specific
  moves. Separate alerts for new screen matches, stop hit / near stop /
  screen broken, new pair signals and exits, and high-importance filings
  on watched names. Pair alerts only for F&O-tradeable pairs that reverted
  at least half the time out of sample (`/settings pair_oos 30` to loosen).
  A failed update or stale data is a system alert.
- **After the digest**: updates NSE ETFs and NSE Full too, if they've been
  backfilled (`/settings` shows it; set `also_update` in
  `data/notify/settings.json` to change the list).
- **Fridays, after the digest, weekly tracking**: each followed screen's
  matches become a forward cohort (entering Monday's open), so the screens
  you use reach the protocol's 6 cohorts / 90 days; `/settings autotrack
  off` to stop. Weekly cohorts of one screen share names, so they aren't
  independent; the review says so.
- **Saturdays 10:00, weekly review** (also `/review`): which tracked
  screens are eligible for a verdict under EVIDENCE_PROTOCOL.md, any to
  retire, watch or promote, and which are closest to a verdict. The same
  table is on the dashboard's Cohorts page, and each screen's verdict is in
  its Evidence tab.
- **08:45, pre-market brief**: overnight US close, oil, the dollar and
  Asia's open (also `/global` any time), then the watchlist sorted by
  distance to the stop,
  and board meetings / results / ex-dates on your names today and ahead.

Each alert is sent once (dedupe log). Alerts that fall in quiet hours
(22:00–07:00) wait until they end; system alerts don't. If the computer
was off at 19:40, the digest goes out when the bot next starts, marked
late. Followed screens default to your three most-run; `/follow` and
`/unfollow` pin your own.

Commands: `/today`, `/brief`, `/screens`, `/run 1`, `/ask <plain English>`
(shows how it read the query, then a Run button; needs `ANTHROPIC_API_KEY`),
`/chart SYMBOL`, `/why SYMBOL 1`, `/watch SYMBOL [stop]`, `/unwatch`,
`/watchlist`, `/size SYMBOL [capital]` (1% risk, Zerodha costs; `5L` and
`2cr` work), `/pairs`, `/follow`, `/unfollow`, `/mute RELIANCE 3d` ·
`/mute screen 2 1w` · `/mute pairs 1d` · `... off`, `/settings` (privacy,
quiet hours, digest/brief times, capital, update on/off, each alert type
on/off), `/status`, `/update`. Alerts carry Chart, Watch, Size and Mute
buttons.

`python3.12 -m screener.cli notify --dry-run` prints tonight's digest and
alerts without sending anything.

To keep it running in the background (starts at login, restarts if it
stops): `zsh scripts/install_bot.sh`. Like the daily-update job, this
needs the project outside Downloads, Desktop and Documents, which macOS
doesn't let background services read; until then, run the bot in a
terminal. Because the bot runs the update itself, the separate daily-update
job becomes optional (both together are safe: the data lock makes the
second wait).

### Development checks

`pytest` (the same suite CI runs on the locked versions, the newest
releases and the oldest supported pandas), `ruff check .`, and for the
dashboard `npm run typecheck && npm run build` in `frontend/` (commit
`web/app`). After changing an API v2 model: `python scripts/export_openapi.py
&& (cd frontend && npm run gen:api)`. CI fails if the committed build or
the generated API types don't match their sources. Stores are read and
written through `screener/storage.py` (one datetime unit, atomic
writes); new code should do the same.

When you're satisfied, switch by adding this line to `data/config_local.toml`
(create it if it doesn't exist; it is git-ignored and backed up). Other keys it
accepts include `BENCHMARK_INDEX`, `MIN_MEDIAN_TURNOVER_CR`, `MAX_MATCHES` and
`ANTHROPIC_MODEL` (the parser's model, default `claude-sonnet-4-6`; run
`python -m tests.golden_harness` after changing it):

```toml
PRIMARY_SOURCE = "bhavcopy"
```

The indicator panels rebuild automatically on the next load; remove the
line to switch back.

## New dashboard (Phase 3)

Open **http://127.0.0.1:8601/app** with the usual `python -m screener.webapp`,
or keep it running in the background (starts at login, restarts if it
stops; not needed to pick up new data, which it reloads by itself):
`zsh scripts/install_webapp.sh` (`--restart` after a code update,
`--remove` to uninstall; log in `data/logs/webapp.log`). Background
services don't see your shell's exports, so put `ANTHROPIC_API_KEY=...` in
the project's git-ignored `.env` for the plain-English box; the web server
and the bot both read it.
Today (your most-run or pinned screens), Screens, Watchlist, Sizing, Pairs,
Cohorts and Data are all built.
Screens: pick from the library, describe a screen in plain English ("Read
it" shows how it was understood and what defaults it filled in; needs
`ANTHROPIC_API_KEY`), or build it condition by condition (no API key; every
field comes from the engine's own schema, so new condition types appear
automatically). The JSON tab edits the same screen. Results can be tracked
as a forward cohort ("Track these matches"). The Evidence tab shows the
screen's backtest (net of costs against the same-date index average, per
holding period, with a 5–95% range, a verdict, events per month and
parameter sensitivity), its forward cohorts and how trade management did
across them, and the research note behind a preset. Today also has a **Global markets** panel: US, European and Asian indices,
Brent, gold, the dollar, USD/INR, the US 10-year yield, VIX and India VIX,
with their day, week and month moves and how strongly each has moved with
Nifty 50 over the last year (correlation and beta), measured against
Nifty both on the same day and on its next session, with the stronger shown
(the US links to the next session; Asia, Europe, the rupee, oil and gold to
the same day). Yahoo Finance, cached in `data/global/` for three hours. Hover
any underlined column name in the dashboard for a one-line meaning.

**Follow screens.** “☆ Follow” on the Screens page (or “Follow screens” on
Today) adds a screen to the list the dashboard and the bot share
(`data/notify/settings.json`): followed screens are the cards on Today, the
bot alerts on their new matches and tracks them weekly, and they feed the
shortlist. With none followed, your most-run screens are used.

**Shortlist.** Today opens with the top 5 stocks by **relative volume**
(volume against its own 20-session average) or by **value traded**, taken
from the latest close's matches of every followed screen plus your three
most-run screens, above a liquidity floor (default ₹5 cr a day, median of
20 sessions). Each row shows which screens it came from and a 2-ATR stop.
The bot puts the same list in the 08:45 brief and answers `/picks`. It's a
ranking, not a backtested signal: volume marks interest, not direction.

The Near misses tab
lists stocks that fail exactly one condition of an all-of screen, with the
value that missed, and counts which condition stops the most.
Pairs: same-sector pairs (short leg F&O-eligible) ranked by distance or by
cointegration after false-discovery control, each with today's z against
its frozen formation stats, and an out-of-sample record. The record
re-forms the pair on up to 8 earlier 252-bar windows and checks the 63 bars
after each: did excursions revert, did cointegration, the hedge ratio and
the half-life hold. Formation uses log prices and the Engle-Granger test
(statsmodels `coint`); q-values are Benjamini-Hochberg across every pair
tested. Click a pair for the spread z chart (formation window shaded),
both legs rebased, the short-leg lot and the long shares needed to hedge
it. "pairstrader CSV" downloads today's signals in the hand-off format
(now with `price_space=log`, `hedge_units`, `short_lot`). The F&O
market-lot file refreshes weekly with `update`.
Sizing: pick a screen, your watchlist or a list of symbols (or press **s**
in a chart drawer), set capital, method, risk per trade and the caps. With
"Zerodha costs and gap risk" on (the default), delivery charges
(`screener/costs.py`, rates dated in the file) and a turnover-tiered
slippage estimate come out before shares are bought, each stock's stop
distance adds its 95th-percentile overnight gap-down, and total risk to
stops is held under a portfolio heat cap (6% by default). Results show
heat, round-trip costs, sector exposure against the cap, an equal-weight
comparison, everything left out with its reason, and a CSV export.
Watchlist: press **w** (or Watch) in any chart drawer; the entry keeps
the screen you opened it from and re-checks each condition daily, with
return since tag vs the index, worst/best since, and an optional stop
and note. It's stored in data/watchlist.jsonl. A global
"As of" date replays every page on a past day, among that day's index
members. Click any stock (or j/k + Enter) for its chart drawer.

The server has no login because it only listens on 127.0.0.1. It also
refuses requests whose Host isn't 127.0.0.1, localhost or ::1 (DNS
rebinding; extend with `ALLOWED_HOSTS` in `data/config_local.toml`) and any
browser write (POST/PUT/PATCH/DELETE) coming from another site.

The built app is committed in `web/app/`, so running it needs no Node.
To change the frontend (`frontend/`, React + TypeScript + Vite):

```bash
python scripts/export_openapi.py     # after changing an /api/v2 model
cd frontend && npm install && npm run gen:api && npm run build
npm run dev                          # live reload on :5173, API proxied to :8601
```

## API v2 (Phase 2, for the new dashboard)

Typed endpoints under `/api/v2`, running beside the current UI's routes
(browse them at http://127.0.0.1:8601/docs):

| Endpoint | What it gives |
|---|---|
| `GET /api/v2/status` | data version, freshness, price source, benchmark, membership mode |
| `GET /api/v2/catalog` | every condition type with its schema, fields, sectors, defaults |
| `GET /api/v2/schema/screen` | JSON Schema of a screen spec |
| `GET /api/v2/presets` | presets with English description and spec hash |
| `POST /api/v2/screens/validate` | `{spec}` → ok / readable errors |
| `POST /api/v2/screens/run` | `{spec, as_of?}` → matches among that day's index members |

Screen specs are typed models (`screener/spec.py`, one per condition
type); a test keeps them in agreement with `dsl.validate` on every preset
and logged screen. Every result carries a **data version**
(`<latest bar>.<fingerprint>`, `screener/data_version.py`) naming the
exact data it came from, next to the config hash.

## First live run (checklist)

```bash
python3.12 -m venv .venv && source .venv/bin/activate   # once
pip install -r requirements.txt
python -m screener.cli backfill     # ~10-15 min
python -m screener.cli verify       # automated data health report
python -m screener.webapp           # then open http://127.0.0.1:8601/app/
```

`verify` runs 15 checks — symbol coverage vs the index list, freshness,
history depth, bar integrity, duplicates, a corporate-action "smell test",
benchmark presence, indicator spot checks, **date continuity** (the store's
date index against the real NSE trading calendar, scoped to each symbol's
own listed window — catches a silent mid-series gap from a long `update`
lapse, the exact failure class a 2026-08 incident showed every other check
misses), the bhavcopy cross-source check, screen-log JSONL integrity, and
evidence-backup existence/parseability — and exits non-zero on any FAIL so
it can gate a cron pipeline (`... update && ... verify && ...`).

## Web UI

```bash
python -m screener.webapp        # http://127.0.0.1:8601/app/
python -m screener.webapp --port 8701   # or SCREENER_PORT=8701 — any free port
```

The dashboard is described under [New dashboard](#new-dashboard-phase-3).
The original single-page interface (web/index.html, app.js) was retired
on 2026-12-19; its old URLs redirect to the matching dashboard page.
Every screen run is still logged to `data/screen_log.jsonl` (browse it with
`python -m screener.cli log`), and the methodology behind the backtest,
cohorts and sizing is in [TECHNICAL_DESIGN.md](TECHNICAL_DESIGN.md).

**Universes.** The selector at the top left switches every page between
**Nifty 500** (₹0.5cr liquidity gate, point-in-time membership, sectors,
pairs), **NSE Full** (all ~2,000 NSE EQ-series symbols, ₹2cr gate) and
**NSE Equity ETFs** (36 curated broad equity-index ETFs). NSE's raw
listings carry no sector or market-cap classification, so in the other two
the sector and cap-tier presets are hidden, Pairs explains why it's off, and
for ETFs the stock-specific-moves panel is hidden. A universe needs a
one-time `python -m screener.cli backfill --universe nse_full` (or
`nse_etf`) before it can be picked; after that the Telegram bot's evening
run updates it too, after the digest. With `PRIMARY_SOURCE = "bhavcopy"`
those two update from NSE's daily files (already downloaded for the whole
market by the Nifty 500 update) instead of Yahoo, so the update takes
seconds and new listings join with their NSE history. The first switch to NSE Full in a
server run takes a few minutes (it loads indicators for every symbol);
switching unloads the other universes to keep memory down. The selection
is for the whole server and resets to Nifty 500 when it restarts.
Watchlist entries remember the universe they were tagged in, and show
which one when they can't be priced in the current universe.

## CLI usage

```bash
# plain English
python -m screener.cli screen "oversold stocks near their 52 week low"
python -m screener.cli screen "golden cross with a volume spike"
python -m screener.cli screen "uptrend on the weekly chart but oversold on the daily"
python -m screener.cli screen "breaking out above resistance and outperforming the Nifty"
python -m screener.cli screen "IT stocks with RS above 80 near their 52 week high"

# see how a query was interpreted without running it
python -m screener.cli screen --dry-run "strong trend stocks pulling back to the 20 EMA"

# save results
python -m screener.cli presets                  # list pre-configured screens
python -m screener.cli screen --preset flat_base_52w
python -m screener.cli screen --out hits.csv "near support with huge volume"
python -m screener.cli screen --as-of 2026-06-01 "gapped up on volume"
python -m screener.cli log                      # recent runs (replay trail)

# power users: raw spec, no LLM, no API key
python -m screener.cli screen --json '{"logic":"AND","conditions":[
  {"type":"trend","direction":"up"},
  {"type":"range","field":"rsi","max":40}]}'

# Link (2003) practitioner screens — see LITERATURE.md §10
python -m screener.cli screen --preset link_high_probability_pullback
python -m screener.cli screen "bullish divergence near support"

# backtest: what happened after this signal fired historically?
python -m screener.cli backtest "taking support at 50 EMA and in an uptrend" \
  --hypothesis "expect modest positive 20-bar excess, pullback-continuation setup"
python -m screener.cli backtest --preset flat_base_52w --horizons 5 20 60 --no-sensitivity

# cohort tracker: freeze today's matches and follow them forward, out of
# sample — the walk-forward complement to backtest above
python -m screener.cli screen --preset flat_base_52w   # run it once so it's logged
python -m screener.cli cohort create --from-last-screen --notes "flat base seed"
python -m screener.cli cohort list                      # every tracked cohort, age + status
python -m screener.cli cohort show <cohort_id>           # per-symbol table, frozen milestones
python -m screener.cli scorecard flat_base_52w            # IS (backtest) vs OOS (cohorts), by horizon

# replay cohort: freeze it as of a historical date instead — in-sample
# by construction, so it's excluded from the OOS scorecard above
python -m screener.cli cohort create --preset flat_base_52w --symbols RELIANCE TCS \
  --as-of 2026-01-15
python -m screener.cli cohort perf <cohort_id>            # full performance panel
python -m screener.cli cohort perf <cohort_id> --end 2026-04-01  # evaluate to an earlier date
python -m screener.cli cohort delete <cohort_id>          # replay/pending: hard delete
python -m screener.cli cohort delete <cohort_id> --reason "mis-tracked screen"  # forward past entry: tombstoned, not erased

# other universes: backfill once, then screen/backtest like any other
python -m screener.cli backfill --universe nse_full     # ~15 min, 2,047 symbols
python -m screener.cli backfill --universe nse_etf      # <1 min, 36 curated ETFs
python -m screener.cli screen --universe nse_full "oversold stocks near their 52 week low"

# evidence backup: snapshot cohorts/logs/watchlist/presets, rotated to 30
python -m screener.cli backup
python -m screener.cli verify --universe nifty500       # includes an evidence-backup check

# pairs discovery: sector-restricted statistical arbitrage screening —
# a separate engine from the DSL above (see TECHNICAL_DESIGN.md §12o,
# LITERATURE.md §11). Discovers/monitors only; execution and P&L are
# out of scope by design (the pairstrader repo owns that).
python -m screener.cli pairs form --universe nifty500          # formation (cached like the indicator panel)
python -m screener.cli pairs form --refresh --no-fno-constraint  # drop the short-leg-in-F&O requirement
python -m screener.cli pairs form --refresh --workers 8         # parallel formation above ~200 candidate pairs
python -m screener.cli pairs screen --method cointegration --entry-z 2.0  # live divergence signals
python -m screener.cli pairs screen --method distance           # GGR (2006) SSD ranking instead
python -m screener.cli pairs export --method cointegration --out pairs_signals.csv --format pairstrader
```

## What it understands

| You say | It screens for |
|---|---|
| "taking support at 50 EMA" | low touched EMA50 (±1.5%) in last 3 bars, close held above, latest close above |
| "uptrend" | close > EMA50 > EMA200 with EMA50 rising |
| "golden cross" / "death cross" | EMA50/EMA200 cross within 5 bars |
| "oversold" / "overbought" | RSI ≤ 30 / ≥ 70 |
| "volume spike" / "huge volume" | volume ≥ 1.5× / 2.5× its 20-day average |
| "near 52-week high" | within 5% of the 52-week high |
| "strong trend" | ADX ≥ 25 |
| "near support" / "near resistance" | close within 2% of the nearest swing-pivot level |
| "breaking out above resistance" | close crossed a prior multi-touch resistance level |
| "outperforming the Nifty" | 3-month return above the Nifty 50's |
| "on the weekly chart" | condition evaluated on weekly bars |
| "inside bar", "NR7", "hammer", "bullish engulfing"… | exact candlestick formulas (see design doc §9a) |
| "consolidating" / "tight range" | 10-bar range ≤ 8% |
| "volatility squeeze" / "coiling" | Bollinger bandwidth in bottom 20% of its year |
| "flat base" | 20-bar range ≤ 12% within 15% of the 52-week high |
| "gapped up" / "gapped down" | open ≥2% away from the prior close, within last 3 bars |
| "IT stocks" / "in the Healthcare sector" | exact Nifty 500 industry classification match |
| "large cap stocks" / "mid cap stocks" / "small cap stocks" | SEBI-circular market-cap tier (Nifty 100 / Midcap 150 / Smallcap 250 constituent lists) — nifty500 only, see [LITERATURE.md §13](LITERATURE.md) |
| "RS above 80" | stock's 3-month return ranks in the 80th percentile of the universe |
| "market leaders" / "top sector" | stock's sector is in the top 3 by 3-month equal-weight momentum |
| "lagging sector" | stock's sector is in the bottom 3 by 3-month equal-weight momentum |
| "12-1 momentum" / "momentum leaders" | 12-month return with the most recent month excluded, ranked as a percentile (Jegadeesh-Titman skip-month construction) |
| "steady gainers" / "continuous momentum" / "gradual uptrend without jumps" | 12-1 momentum leaders further filtered to momentum built from many small daily gains rather than a few large jumps (information discreteness ≤ −0.05, Da-Gurun-Warachka 2014 — see [LITERATURE.md §12](LITERATURE.md)) |
| "low volatility stocks" / "high volatility stocks" | ATR% ranked as a percentile across the universe, bottom/top tercile |
| "stage 2" / "Minervini template" | the full practitioner trend template — see [LITERATURE.md §7](LITERATURE.md) |
| "positive market breadth" / "broad market strength" | ≥50% of the universe closed above its own 200-day SMA — a regime gate, same value for every stock (see [LITERATURE.md §9](LITERATURE.md)) |
| "RSI crossing above 40" / "stochastics turning up" | the field crossed a level within a lookback window — catches the turn, not just "past the level" (see [LITERATURE.md §10](LITERATURE.md)) |
| "RSI holding above 60" / "staying overbought" | every bar in a window satisfies the comparison — a pinned extreme read as trend confirmation, not a reversal cue |
| "bullish divergence" / "bearish divergence" | price and oscillator disagree at the two most recent confirmed swing pivots; bare "divergence" with no direction stated is refused, never guessed |
| "high delivery" / "delivery above 60%" | NSE delivery % (from bhavcopy) ≥ the stated threshold, default 60 |
| "delivery spike" | today's delivery % ≥ 1.5× its own 20-day average — the same ratio-to-average construction as "volume spike", not a flat threshold |
| "up 10% in a month", "between 40 and 60" | explicit numbers pass straight through |

Anything it can't map to the documented vocabulary — P/E ratios, news, "good management" — returns an explicit error instead of a silently wrong screen.

## Data

Nifty 500 constituents from NSE's official index CSV; daily OHLCV from Yahoo Finance (`.NS`), split/bonus-adjusted; Nifty 50 index for relative strength. Before any screen runs the tool checks the store isn't stale and applies a liquidity gate. Known caveats (yfinance reliability, a few NSE↔Yahoo ticker mismatches, survivorship in historical screens) are documented in [TECHNICAL_DESIGN.md §4](TECHNICAL_DESIGN.md). Each universe (Nifty 500, NSE Full, NSE Equity ETFs) keeps its own store under `data/{universe_id}/` — see [TECHNICAL_DESIGN.md §12g](TECHNICAL_DESIGN.md) for the registry that manages this.

An NSE bhavcopy-based data layer (official OHLCV + delivery %, our own corporate-action adjustment) is being built and validated **side by side** with the store above via `python -m screener.cli bhavcopy-update` — its OHLCV isn't the primary source for any screen yet (that cutover is still evidence-gated, see [TECHNICAL_DESIGN.md §4a](TECHNICAL_DESIGN.md)), but its `delivery_pct` field is already live and screenable independently of that cutover (`delivery_pct`/`delivery_pct_avg_20`/`delivery_ratio` — see "What it understands" above) since it doesn't need the primary-source flip, only `bhavcopy-update` having run.

Pairs discovery has its own per-universe cache (`data/{universe_id}/pairs.parquet`) and a single exchange-wide F&O-eligible-underlyings list (`data/fno_eligible.csv`, refetched from NSE like the universe file). See [TECHNICAL_DESIGN.md §12o](TECHNICAL_DESIGN.md).

## Configuration

Every tunable (liquidity gate, staleness window, support/resistance pivot and clustering parameters, spark-chart bar count, match-display cap) lives in `screener/config.py` and can be overridden without code edits by dropping a `data/config_local.toml`:

```toml
MIN_MEDIAN_TURNOVER_CR = 1.0   # stricter liquidity gate
SR_CLUSTER_TOL_PCT = 1.5       # wider support/resistance clustering
```

Unknown keys are flagged and ignored rather than silently doing nothing. The effective config is hashed and recorded with every screen (log entry + methodology footer), so a result is only ever reproducible together with the config that produced it.

## Tests

```bash
python -m pytest tests/                    # 460 tests: synthetic series with known answers,
                                           # evidence-layer agreement, web API contract,
                                           # allocation-engine invariants, backtester
                                           # methodology (event dedup, entry convention,
                                           # baseline, costs, bootstrap, vectorizer
                                           # consistency), universe registry, cohort
                                           # tracker (adjustment invariance, milestone
                                           # freezing, baseline parity, scorecard),
                                           # cohort replay & performance engine (mode
                                           # wall, hand-computed metrics, Sharpe gate),
                                           # market breadth (hand-computed regime
                                           # gate, exact vectorizer consistency), evidence
                                           # backup (rotation, corruption detection),
                                           # schema versioning (migrate-and-persist),
                                           # Link (2003) practitioner screens (stochastic
                                           # hand-check, threshold-cross/persistence edge
                                           # cases, divergence pivot detection), indicator-
                                           # panel cache (equivalence, invalidation), evidence
                                           # protocol retirement rule (see EVIDENCE_PROTOCOL.md),
                                           # pairs discovery engine (Engle-Granger cointegration
                                           # hand-check, EG false-positive rate, BH q-values,
                                           # out-of-sample stability, F&O short-leg
                                           # constraint, half-life, convergence diagnostic,
                                           # screen-log replay trail — see LITERATURE.md §11),
                                           # incremental-update gap window (a lapse longer than
                                           # 10 days must not leave a silent hole — see v0.20.3),
                                           # NSE delivery % fields (bhavcopy join, NaN-safety,
                                           # accumulation_delivery preset — ROADMAP Item 22),
                                           # verify's date-continuity check (store-wide gap vs.
                                           # isolated per-symbol staleness, recent-listing
                                           # false-positive guard — ROADMAP Item 24), information
                                           # discreteness / continuous-momentum preset (hand-
                                           # computed steady-vs-jump paths — ROADMAP Item 23)
pytest -m perf tests/perf_bench.py         # performance-regression harness (excluded from
                                           # the default run above) — run before version tags
pytest -m perf tests/test_pairs.py         # + pairs formation parallel/serial equivalence
                                           # (excluded: pool startup is slow, not a benchmark)
                                           # against a live demo-mode server (see below)
python -m tests.golden_harness             # live parser scoring vs 33 hand-verified queries
```

CI runs the offline suite on every push. The live harness gates any change to the parser prompt: N/N or it doesn't ship (also runnable as a manual GitHub Actions job — `.github/workflows/golden-harness.yml`).

## Roadmap

See [ROADMAP.md](ROADMAP.md) for the current execution checklist; design rationale for upcoming work lives in [TECHNICAL_DESIGN.md](TECHNICAL_DESIGN.md).

## Troubleshooting

**`ModuleNotFoundError: No module named 'fastapi'` or a traceback showing Python 3.9**
You're running macOS's Command Line Tools Python; this project needs 3.11+
(the entry points now detect this and print the fix). Create a venv with a
modern interpreter: `brew install python@3.12`, then
`python3.12 -m venv .venv && source .venv/bin/activate && pip install -r requirements.lock`.
Remember to activate the venv in every new terminal session.

**`Price store stale` error** — run `python -m screener.cli update`.

**`verify` warns about single-day moves >40%** — run
`python -m screener.cli verify --jumps` to see the exact bars. Rows hinted
"split-like ratio" are unadjusted corporate actions: fix with
`python -m screener.cli refetch SYMBOL` (a fresh fetch usually comes back
adjusted). Rows with no clean ratio are usually genuine events — verify
against the news and leave them.

**Backfill finished but far fewer than 500 symbols** — run
`python -m screener.cli verify`; the coverage check names the missing
symbols (usually NSE↔Yahoo ticker mismatches — see TECHNICAL_DESIGN.md §4).

## Disclaimer

This is a research and screening tool, not investment advice. Free data sources carry no guarantees; verify anything before trading on it.

## License

MIT
