"""CLI.

Usage (run locally, not in a sandbox — needs NSE/Yahoo network access):

    python -m screener.cli backfill          # one-time 5y history download
    python -m screener.cli update            # nightly incremental refresh
    python -m screener.cli screen "stocks taking support at 50 EMA and in uptrend"
    python -m screener.cli screen --json '{"logic":"AND","conditions":[...]}'
    python -m screener.cli screen --dry-run "..."   # show interpretation only
"""
from __future__ import annotations

import sys

if sys.version_info < (3, 11):  # must run before any third-party import
    sys.exit(
        f"This project needs Python 3.11+ (you are on "
        f"{sys.version_info.major}.{sys.version_info.minor} at "
        f"{sys.executable}).\n"
        "On macOS this usually means the Command Line Tools Python was "
        "picked up.\nFix:\n"
        "    brew install python@3.12\n"
        "    python3.12 -m venv .venv && source .venv/bin/activate\n"
        "    pip install -r requirements.txt"
    )

import argparse
import json
import sys

import pandas as pd

from . import config, data_ingest, dsl, evaluator, panel_store, universe, universes
from . import storage


def _load_prices(universe_id: str = universes.DEFAULT_UNIVERSE
                 ) -> pd.DataFrame:
    store = config.price_store(universe_id)
    if not store.exists():
        sys.exit(f"No price store found for universe {universe_id!r}. "
                 "Run `python -m screener.cli backfill` first.")
    return storage.read_parquet(store)


def _panels(universe_id: str = universes.DEFAULT_UNIVERSE,
           prices: pd.DataFrame | None = None,
           members_only: bool = False,
           point_in_time: bool = False) -> dict[str, pd.DataFrame]:
    """Cached indicator panels for a universe (ROADMAP Item 20 P1) — the
    one path every CLI command uses instead of loading prices and
    calling indicators.build_panels() directly. On a cache hit this
    never touches prices.parquet at all; pass an already-loaded
    `prices` (e.g. `cmd_verify`, which needs the raw frame for its own
    checks regardless) so a cache miss doesn't read it twice."""
    from . import panel_store
    try:
        panels = panel_store.load_or_build(universe_id, prices=prices)
    except FileNotFoundError as exc:
        sys.exit(str(exc))
    if point_in_time:  # screens, backtests: members as of each date
        panels = panel_store.point_in_time(
            panels, universe.fetch_universe(universe_id=universe_id))
    elif members_only:  # pairs, sizing: today's index members
        panels = panel_store.current_members(
            panels, universe.fetch_universe(universe_id=universe_id))
    return panels


def _write_through_panel_cache(universe_id: str, prices: pd.DataFrame) -> None:
    """ROADMAP Item 20 P1's write-through design (the nightly/manual
    `update`/`backfill` pays the `build_panels` cost once, so every
    interactive command after it only ever loads) — shared with the
    webapp's `POST /api/data/update` (ROADMAP Item 30) via
    `panel_store.write_through`, not reimplemented here."""
    from . import panel_store
    panel_store.write_through(universe_id, prices)


def cmd_backfill(args) -> None:
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    uni = universe.fetch_universe(force_refresh=True, universe_id=universe_id)
    prices = data_ingest.full_backfill(uni, universe_id=universe_id)
    data_ingest.fetch_benchmark(universe_id=universe_id)
    _write_through_panel_cache(universe_id, prices)
    print(f"Backfilled {prices['symbol'].nunique()} symbols, "
          f"{len(prices):,} rows, "
          f"{prices['date'].min().date()} → {prices['date'].max().date()}")


def cmd_update(args) -> None:
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    uni = universe.fetch_universe(universe_id=universe_id, max_age_days=1)
    prices, report = data_ingest.update_all(uni, universe_id=universe_id)
    _write_through_panel_cache(universe_id, prices)
    print(f"Updated: {data_ingest.describe_update(report)}")


def cmd_verify(args) -> None:
    import sys as _sys
    from . import verify
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    uni = universe.fetch_universe(universe_id=universe_id)
    from . import repairs
    raw_prices = _load_prices(universe_id)
    active = repairs.load(universe_id)
    prices = repairs.apply(raw_prices, active)   # judge the repaired series
    bhav_prices = (storage.read_parquet(config.BHAVCOPY_STORE)
                   if config.BHAVCOPY_STORE.exists() else None)
    # split/bonus history on record, only for symbols with a split-like
    # drop (price alone can't tell a 5:4 bonus from a 20% lower circuit)
    cand = verify.list_jumps(prices, show_all=True)
    cand_syms = sorted(cand.loc[cand["ratio_hint"] != "", "symbol"].unique())
    splits = (data_ingest.fetch_split_actions(pd.DataFrame({
        "symbol": cand_syms,
        "yf_ticker": [s + config.YF_SUFFIX for s in cand_syms]}))
        if cand_syms else {})
    if getattr(args, "jumps", False):
        j = verify.list_jumps(prices, splits=splits, bhav=bhav_prices,
                              show_all=getattr(args, "all", False))
        print(f"{len(active)} price repair(s) active"
              + ("" if splits is not None else
                 "; split history UNAVAILABLE (offline?) — splits can't be "
                 "confirmed this run"))
        if j.empty:
            print("Nothing to act on." + ("" if getattr(args, "all", False)
                  else " (--all lists every large move)"))
            return
        with pd.option_context("display.width", 220,
                               "display.max_colwidth", 80):
            print(j.drop(columns=["repair"]).to_string(index=False))
        cmds = list(dict.fromkeys(c for c in j.loc[
            j["action"].isin([verify.REPAIR, verify.DROP]), "repair"] if c))
        checks = list(dict.fromkeys(c for c in j.loc[
            j["action"] == verify.CHECK, "repair"] if c))
        if cmds:
            print("\nConfirmed — apply with:")
            for c in cmds:
                print(f"  python -m screener.cli {c}")
        if checks:
            print("\nUnconfirmed — confirm the corporate action first, then:")
            for c in checks:
                print(f"  python -m screener.cli {c}")
        return
    panels = _panels(universe_id, prices=raw_prices)
    from .webapp import LOG_FILE, ROTATED_LOG_FILE
    log_lines = (LOG_FILE.read_text().strip().splitlines()
                if LOG_FILE.exists() else None)
    rotated_lines = (ROTATED_LOG_FILE.read_text().strip().splitlines()
                     if ROTATED_LOG_FILE.exists() else None)
    from . import backup as backup_mod
    backup_info = backup_mod.verify_latest_backup()
    results = verify.verify_store(
        prices, uni, data_ingest.load_benchmark(universe_id), panels,
        bhav_prices, log_lines, rotated_lines, backup_info, splits=splits)
    _sys.exit(verify.print_report(results))


def cmd_backup(_args) -> None:
    """Versioned local snapshot of irreplaceable evidence — cohort
    records, screen/allocation/backtest logs, watchlist, saved presets
    (ROADMAP Item 18 v1.0 hardening). Meant to run nightly alongside
    `update && verify`; does NOT touch prices/universe/benchmark
    (re-downloadable via `backfill`, not evidence). Rotates to the 30
    most recent snapshots. See README's Operations section for the
    off-machine copy step this doesn't automate."""
    from . import backup
    dest = backup.create_backup()
    removed = backup.rotate_backups()
    print(f"Backed up to {dest}")
    if removed:
        print(f"Rotated out {len(removed)} snapshot(s) beyond the "
             f"{backup.KEEP}-backup retention window")


def cmd_bhavcopy_update(_args) -> None:
    """Fetch/append NSE bhavcopy days (data layer v2, side-by-side with
    yfinance — see ROADMAP Item 3). Does not touch the live price store
    that screens read from."""
    from . import bhavcopy
    store = bhavcopy.update_bhavcopy_store()
    if store.empty:
        print("No bhavcopy data yet.")
        return
    print(f"Bhavcopy store now covers {store['symbol'].nunique()} symbols, "
          f"{len(store):,} rows, "
          f"{store['date'].min().date()} → {store['date'].max().date()}")


def cmd_refetch(args) -> None:
    """Re-download full history for one symbol and replace its rows
    (unadjusted-data remedy). Downloads before touching the store."""
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    uni = universe.fetch_universe(universe_id=universe_id)
    sym = args.symbol.upper()
    row = uni[uni["symbol"] == sym]
    if row.empty:
        sys.exit(f"{sym} not in the {universe_id} universe file")
    before = int((_load_prices(universe_id)["symbol"] == sym).sum())
    try:
        fresh = data_ingest.refetch_symbols(row, universe_id=universe_id)
    except RuntimeError as exc:
        sys.exit(str(exc))
    _write_through_panel_cache(universe_id, _load_prices(universe_id))
    print(f"{sym}: {before} rows replaced with {len(fresh)} re-fetched rows")


def cmd_repair(args) -> None:
    """Record, list or remove corrections for breaks in Yahoo's history
    (see screener/repairs.py). Applied when panels are built; the raw
    price store is never modified."""
    from . import repairs
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    action = args.repair_action
    if action == "list":
        rs = repairs.load(universe_id)
        if not rs:
            print("No price repairs.")
        for r in rs:
            what = (f"divide bars before {r['before']} by {r['ratio']:g}"
                    if r["kind"] == "rescale" else
                    f"drop {', '.join(r['dates'])}")
            print(f"{r['id']}  {r['symbol']:<12} {what}  {r.get('note', '')}")
        return
    if action == "remove":
        if not repairs.remove(args.id, universe_id):
            sys.exit(f"no repair with id {args.id}")
    else:
        sym = args.symbol.upper()
        prices = _load_prices(universe_id)
        if sym not in set(prices["symbol"]):
            sys.exit(f"{sym} is not in the {universe_id} price store")
        try:
            rec = (repairs.add_rescale(sym, args.before, args.ratio,
                                       args.note, universe_id)
                   if action == "rescale" else
                   repairs.add_drop(sym, args.dates.split(","), args.note,
                                    universe_id))
        except ValueError as exc:
            sys.exit(str(exc))
        print(f"added repair {rec['id']} for {sym}")
    _write_through_panel_cache(universe_id, _load_prices(universe_id))
    print("indicator panels rebuilt with repairs applied")


def cmd_bhavcopy_backfill(args) -> None:
    """Phase 1: NSE daily files for the last N years (resumable)."""
    import datetime as dt
    from . import bhavcopy
    if args.probe:
        for day, src in bhavcopy.probe(args.years):
            print(f"{day}  {src}")
        print("full = current daily file; legacy = pre-Jul-2024 archive; "
              "none = neither served (a gap the backfill can't fill)")
        return
    start = dt.date.today() - dt.timedelta(days=int(365.25 * args.years))
    print(f"Backfilling NSE daily files from {start} — resumable, safe to "
          "stop with Ctrl+C and re-run")
    try:
        rep = bhavcopy.backfill_bhavcopy(start)
    except KeyboardInterrupt:
        print("\nStopped — everything fetched so far is saved; run the same "
              "command again to continue.")
        return
    print(f"done: {rep['fetched']} days saved ({rep['legacy']} from the "
          f"pre-Jul-2024 archive, no delivery %), {len(rep['no_file'])} "
          f"weekdays with no file (holidays, or gaps), "
          f"{len(rep['failed'])} failed")
    if rep["failed"]:
        print("failed (re-run to retry): " + ", ".join(rep["failed"][:20]))
    if rep.get("stopped_early"):
        print("Stopped early because NSE kept refusing — wait 10-15 minutes "
              "and run `bhavcopy-backfill` again; it continues from here.")


def cmd_corporate_actions(args) -> None:
    """Phase 1: NSE corporate actions for the last N years, then price
    factors for demergers/rights issues implied from ex-day closes."""
    import datetime as dt
    from . import bhavcopy, repairs
    if not args.no_fetch:
        start = dt.date.today() - dt.timedelta(days=int(365.25 * args.years))
        bhavcopy.update_corporate_actions(start)
    store = bhavcopy.load_corporate_actions(with_implied=False)
    if store.empty:
        sys.exit("No corporate-actions store yet — run without --no-fetch.")
    n_adj = int(store["factor"].notna().sum())
    print(f"{len(store)} corporate actions stored, {n_adj} split/bonus "
          f"adjustments recognised")
    if config.BHAVCOPY_STORE.exists():
        universe_id = universes.DEFAULT_UNIVERSE
        yahoo = repairs.apply(_load_prices(universe_id), universe_id=universe_id)
        imp = bhavcopy.refresh_implied_factors(yahoo)
        if not imp.empty:
            applied = imp[imp["status"] == "applied"]
            print(f"\nDemergers / rights issues: {len(applied)} price factor(s) "
                  f"set (of {len(imp)} examined). Demergers use NSE's ex-date "
                  "opening price; rights issues the NSE-vs-Yahoo ex-day return")
            with pd.option_context("display.width", 200,
                                   "display.max_colwidth", 45):
                shown = imp[imp["status"] != "no prices on ex-date"]
                print(shown.drop(columns="subject").to_string(index=False))
    review = bhavcopy.needs_review(bhavcopy.load_corporate_actions())
    review = review[review["symbol"].isin(_known_symbols())]
    if not review.empty:
        print(f"\n{len(review)} split/bonus/demerger-like action(s) for "
              "Nifty 500 names still with no factor — decide these by hand:")
        with pd.option_context("display.width", 200, "display.max_colwidth", 100):
            print(review.to_string(index=False))


def cmd_corp_factor(args) -> None:
    """Hand-set price factors for demergers NSE gives no ratio for."""
    from . import bhavcopy
    if args.action == "set":
        if not (args.symbol and args.date and args.factor is not None):
            sys.exit("usage: corp-factor set SYMBOL YYYY-MM-DD FACTOR [--note ...]")
        bhavcopy.set_manual_factor(args.symbol.upper(), args.date,
                                   args.factor, args.note or "")
        print(f"{args.symbol.upper()} {args.date}: prices before this date "
              f"x {args.factor}. Panels rebuild on the next screen.")
        return
    if args.action == "remove":
        if not (args.symbol and args.date):
            sys.exit("usage: corp-factor remove SYMBOL YYYY-MM-DD")
        ok = bhavcopy.remove_manual_factor(args.symbol.upper(), args.date)
        print("removed" if ok else "no manual factor for that symbol/date")
        return
    man = bhavcopy.load_manual_factors()
    print("Manual factors:" if not man.empty else "No manual factors yet.")
    if not man.empty:
        print(man.assign(ex_date=man["ex_date"].dt.date).to_string(index=False))
    acts = bhavcopy.load_corporate_actions()
    review = bhavcopy.needs_review(acts)
    review = review[review["symbol"].isin(_known_symbols())]
    if review.empty:
        print("\nNothing pending.")
        return
    moves = _ex_day_moves(review)
    print(f"\nStill to decide ({len(review)}). nse_move = the NSE close-to-close "
          "move on the ex-date (market move included) - the published "
          "cost-of-acquisition split is the right factor:")
    with pd.option_context("display.width", 200, "display.max_colwidth", 50):
        print(review.assign(ex_date=review["ex_date"].dt.date,
                            nse_move_pct=moves).to_string(index=False))
    print("\nSet one with: corp-factor set SYMBOL YYYY-MM-DD FACTOR --note \"source\"")


def _ex_day_moves(review: pd.DataFrame) -> list:
    if not config.BHAVCOPY_STORE.exists():
        return [None] * len(review)
    b = storage.read_parquet(config.BHAVCOPY_STORE, columns=["symbol", "date",
                                                       "close"])
    b = b[b["symbol"].isin(review["symbol"])].sort_values(["symbol", "date"])
    b["ret"] = (100 * b.groupby("symbol")["close"].pct_change(fill_method=None)).round(2)
    look = b.set_index(["symbol", "date"])["ret"]
    return [look.get((s, d)) for s, d in zip(review["symbol"],
                                             review["ex_date"])]


def cmd_symbol_changes(args) -> None:
    """Download NSE's symbol-rename list (also refreshed weekly by update)."""
    from . import symbol_changes
    ch = symbol_changes.fetch(force=True)
    print(f"{len(ch)} NSE symbol changes on file "
          f"({ch['date'].min().date()} → {ch['date'].max().date()})"
          if not ch.empty else "No symbol-change list available.")
    if args.symbol:
        names = symbol_changes.history(args.symbol.upper(), ch)
        print(f"{args.symbol.upper()}: " + (" ← ".join(
            f"{o} (until {d})" for o, d in names) if names else "never renamed"))


def cmd_events_refresh(args) -> None:
    """NSE filings, board meetings, bulk/block deals, insider trades and
    F&O bans for the last N days (update does the last week each run)."""
    from . import events
    sources = tuple(args.sources.split(",")) if args.sources else events.SOURCES
    print(f"[events] fetching {', '.join(sources)} for the last "
          f"{args.days_back} days (NSE, chunked by {events.WINDOW_DAYS} days)...")
    report = events.refresh(days_back=args.days_back, sources=sources)
    for src, res in report.items():
        print(f"  {src:<13} {res if isinstance(res, str) else f'{res} new'}")
    df = events.load()
    if not df.empty:
        print(f"{len(df)} events on file, {df['symbol'].nunique()} symbols, "
              f"{df['date'].min().date()} → {df['date'].max().date()}")


def cmd_bot_setup(args) -> None:
    """Save the Telegram bot token (to the git-ignored .env) and print a
    one-time code to link your chat: send `/start <code>` to the bot."""
    import getpass
    from . import notify, telegram_api
    token = args.token or notify.bot_token()
    if not token or args.new_token:
        print("Create a bot: open Telegram, message @BotFather, send /newbot,\n"
              "pick a name, and paste the token it gives you here.")
        token = getpass.getpass("Bot token (hidden): ").strip()
    me = telegram_api.Telegram(token).get_me()        # fails loudly on a bad token
    if token != notify.bot_token():
        path = notify.save_token(token)
        print(f"Saved token to {path} (git-ignored, readable only by you)")
    code = notify.new_link_code()
    linked = notify.chat_ids(notify.load_settings())
    print(f"Bot: @{me.get('username')}  ·  linked chats: {len(linked)}")
    print(f"\nIn Telegram, open https://t.me/{me.get('username')} and send:\n\n"
          f"    /start {code}\n\n(valid {notify.LINK_CODE_MINUTES} minutes). "
          "If the bot isn't running yet, start it in another terminal:\n"
          "    python3.12 -m screener.bot")


def cmd_bot_test(args) -> None:
    """Send a test message to every linked chat."""
    from . import notify, telegram_api
    token = notify.bot_token()
    if not token:
        raise SystemExit("No token yet: run bot-setup first.")
    chats = notify.chat_ids(notify.load_settings())
    if not chats:
        raise SystemExit("No chat linked yet: run bot-setup and send the /start code.")
    tg = telegram_api.Telegram(token)
    for c in chats:
        tg.send_text(c, "✅ Test from nse_screener. Alerts will arrive here.")
    print(f"Sent to {len(chats)} chat(s).")


def cmd_notify(args) -> None:
    """Build the evening digest now. --dry-run prints it (and the alerts)
    without sending or recording anything."""
    from . import bot as bot_mod, notify, telegram_api
    s = notify.load_settings()
    if args.dry_run:
        snap = notify.snapshot(s)
        text, alerts, _ = notify.evening(snap, notify.load_state(), s)
        import html as _h
        import re as _re
        plain = lambda t: _h.unescape(_re.sub(r"<[^>]+>", "", t))  # noqa: E731
        print(plain(text))
        for a in alerts:
            print(f"\n--- alert [{a.kind}] {a.key}\n{plain(a.text)}")
        return
    token = notify.bot_token()
    if not token or not notify.chat_ids(s):
        raise SystemExit("Bot not set up: run bot-setup first.")
    b = bot_mod.Bot(telegram_api.Telegram(token))
    if not args.update:
        s["run_update"] = False
        b.settings = lambda: s                         # this run only
    b.evening_job()
    print("Digest sent.")


def cmd_intraday_sync(args) -> None:
    """Refresh cached intraday bars (provider: config.INTRADAY_PROVIDER)."""
    from . import intraday, universe as universe_mod
    symbols = ([s.strip().upper() for s in args.symbols.split(",")]
               if args.symbols else
               universe_mod.fetch_universe(universe_id=args.universe)["symbol"].tolist())
    print(f"[intraday] {len(symbols)} symbols, {args.interval} bars, "
          f"{args.days or intraday.DEFAULT_DAYS.get(args.interval)} days "
          f"({config.INTRADAY_PROVIDER})")
    rep = intraday.sync(symbols, args.interval, args.days)
    print(f"done: {rep['ok']} ok, {len(rep['failed'])} failed")
    for line in rep["failed"][:10]:
        print("  " + line)


def cmd_membership_fetch(args) -> None:
    """Phase 1: download NSE Indices press releases that can change
    Nifty 500 membership (resumable)."""
    import datetime as dt
    from . import membership
    start = dt.date.today() - dt.timedelta(days=int(365.25 * args.years) + 60)
    allrel = membership.fetch_press_list()
    rel = membership.relevant(allrel, start)
    print(f"{len(allrel)} press releases on the NSE Indices media page "
          f"({allrel['date'].min()} → {allrel['date'].max()}); "
          f"{len(rel)} since {start} can change index membership")
    rep = membership.download_releases(rel)
    print(f"downloaded {rep['downloaded']}, already had {rep['had']}, "
          f"failed {len(rep['failed'])}"
          + (f": {', '.join(rep['failed'][:10])}" if rep["failed"] else ""))
    print(f"saved under {membership.membership_dir()}/\n")
    cmd_membership_build(args)


def cmd_membership_build(args) -> None:
    """Phase 1: parse the downloaded releases and rebuild point-in-time
    Nifty 500 membership, checking it holds 500 stocks throughout."""
    from . import membership
    universe_id = "nifty500"
    ev = membership.parse_all()
    if ev.empty:
        sys.exit("No press releases downloaded — run `membership-fetch` first.")
    current = set(universe.fetch_universe(universe_id=universe_id)["symbol"])
    m, check = membership.build_membership(ev, current)
    past = check[check["members_after"].notna()]
    bad = past[(past["members_before"] != len(current))
               | (past["problems"].fillna("") != "")]
    print(f"{len(ev)} Nifty 500 changes on {len(past)} dates "
          f"({past['date'].min()} → {past['date'].max()}); "
          f"{m['symbol'].nunique()} stocks were members at some point, "
          f"{m['symbol'].nunique() - len(current)} have since left")
    if bad.empty:
        print(f"Consistency: the index holds exactly {len(current)} stocks "
              "before and after every change ✓")
    else:
        print("Consistency problems (a release missed or misread):")
        print(bad.to_string(index=False))
    pending = check[check["members_after"].isna()]
    for _, r in pending.iterrows():
        print(f"Announced for {r['date']}: +{r['in']} / -{r['out']} "
              "(applied once effective — run `membership-build` again then)")
    path = membership.save(m, universe_id)
    print(f"saved {path}")
    if config.PRIMARY_SOURCE != "bhavcopy":
        print("\nNote: Yahoo has prices for few former members (most are "
              "delisted or renamed there). Point-in-time screens and "
              "backtests are complete only with NSE prices: add "
              "PRIMARY_SOURCE = \"bhavcopy\" to data/config_local.toml.")


def cmd_index_backfill(args) -> None:
    """Phase 1: NSE daily index files for every stored trading day."""
    from . import index_history
    print("Backfilling NSE daily index files — resumable, Ctrl+C safe")
    try:
        rep = index_history.backfill()
    except KeyboardInterrupt:
        print("\nStopped — saved so far is kept; run again to continue.")
        return
    print(f"done: {rep['fetched']} days saved, {len(rep['no_file'])} with no "
          f"file, {len(rep['failed'])} failed")
    if rep["stopped_early"]:
        print("Stopped early — wait 10-15 minutes and run again.")
    s = index_history.benchmark_series(total=False)
    t = index_history.benchmark_series(total=True)
    if s is not None and len(s) > 1:
        yrs = (s.index[-1] - s.index[0]).days / 365.25
        cagr = lambda x: 100 * ((x.iloc[-1] / x.iloc[0]) ** (1 / yrs) - 1)  # noqa: E731
        print(f"NIFTY 500 {s.index[0].date()} → {s.index[-1].date()}: price "
              f"{cagr(s):.2f}%/yr, with dividends {cagr(t):.2f}%/yr")


def _known_symbols() -> set[str]:
    try:
        return set(_load_prices(universes.DEFAULT_UNIVERSE)["symbol"])
    except Exception:  # noqa: BLE001
        return set()


def cmd_source_compare(args) -> None:
    """Phase 1 gate: NSE (adjusted) vs Yahoo, daily returns, per symbol."""
    from . import repairs, verify
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    uni = universe.fetch_universe(universe_id=universe_id)
    yahoo = repairs.apply(_load_prices(universe_id), universe_id=universe_id)
    nse = data_ingest.bhavcopy_adjusted(set(uni["symbol"]))
    if nse.empty:
        sys.exit("No NSE bhavcopy store yet — run `bhavcopy-backfill` first.")
    from . import bhavcopy
    actions = bhavcopy.load_corporate_actions()
    summary, bad = verify.compare_sources(yahoo, nse, set(uni["symbol"]),
                                          actions=actions)
    clean = int((summary["unexplained_days"] == 0).sum())
    n_unexp = int((bad["explained"] == "unexplained").sum())
    print(f"NSE vs Yahoo, {len(summary)} current members, "
          f"{summary['shared_days'].sum():,} shared days "
          f"({nse['date'].min().date()} → {nse['date'].max().date()})")
    if actions.empty:
        print("(no corporate-actions store — run `corporate-actions` so "
              "dividend days can be told apart from real disagreements)")
    print(f"{len(bad)} day(s) where daily returns differ by more than "
          f"{verify.RET_DIFF_PCT}%: "
          + ", ".join(f"{k} {v}" for k, v in
                      bad["explained"].value_counts().items()))
    print(f"{clean} of {len(summary)} symbols have no unexplained "
          f"disagreement; {n_unexp} unexplained day(s) to look at")
    if n_unexp:
        with pd.option_context("display.width", 160):
            print("\nSymbols with unexplained days:")
            print(summary[summary["unexplained_days"] > 0].head(args.top)
                  .to_string(index=False))
        if args.out:
            bad.to_csv(args.out, index=False)
            print(f"\nEvery disagreeing day saved to {args.out}")
    print(f"\nPRIMARY_SOURCE is currently {config.PRIMARY_SOURCE!r}. To switch, "
          "add `PRIMARY_SOURCE = \"bhavcopy\"` to data/config_local.toml.")


def cmd_presets(_args) -> None:
    from . import dsl as _dsl, presets
    for p in presets.active_presets():
        print(f"{p['id']:<28} [{p['group']}] {p['name']}")
        print(f"{'':28} {_dsl.describe(p['spec'])}\n")


def cmd_log(args) -> None:
    import json as _json
    from .webapp import LOG_FILE
    if not LOG_FILE.exists():
        print("No screens logged yet.")
        return
    lines = LOG_FILE.read_text().strip().splitlines()[-args.tail:]
    for ln in reversed(lines):
        e = _json.loads(ln)
        print(f"{e['ts']}  as_of={e['as_of']}  "
              f"matched {e['stats']['matched']}/{e['stats']['evaluated']}: "
              f"{', '.join(e['matched'][:10])}"
              + (" …" if len(e['matched']) > 10 else ""))
        print(f"    {dsl.describe(e['spec'])}")


def cmd_screen(args) -> None:
    if getattr(args, "preset", None):
        from . import presets
        spec = presets.get(args.preset)["spec"]
        spec = dsl.validate(spec)
    elif args.json:
        spec = dsl.validate(json.loads(args.query))
    else:
        from . import parser
        spec = parser.parse(args.query)

    if getattr(args, "as_of", None):
        spec["as_of"] = args.as_of

    print(dsl.describe(spec))
    if args.dry_run:
        print(json.dumps(spec, indent=2))
        return

    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    uni = universe.fetch_universe(universe_id=universe_id)
    warning = evaluator.sector_data_gap_warning(spec, uni)
    if warning:
        print(f"WARNING: {warning}")
    cap_tier_warning = evaluator.cap_tier_data_gap_warning(spec, uni)
    if cap_tier_warning:
        print(f"WARNING: {cap_tier_warning}")
    panels = _panels(universe_id, point_in_time=True)
    latest = data_ingest.assert_fresh_panels(
        panel_store.members_at(panels, "latest"))
    panels = panel_store.members_at(panels, spec.get("as_of", "latest"))
    result = evaluator.run_screen(
        panels, spec, universe=uni,
        min_turnover_cr=config.liquidity_gate_cr(universe_id),
        benchmark=data_ingest.load_benchmark(universe_id))

    as_of = spec.get("as_of", "latest")
    shown_date = as_of if as_of != "latest" else latest.date()
    print(f"As of {shown_date} — {len(result)} matches\n")
    if result.empty:
        print("No stocks matched.")
    else:
        with pd.option_context("display.max_rows", 100,
                               "display.width", 160):
            print(result.to_string(index=False))
        if args.out:
            result.to_csv(args.out, index=False)
            print(f"\nSaved to {args.out}")

    # Shared history with the web UI's /api/screen (same LOG_FILE, same
    # entry shape) — this is what makes `cohort create --from-last-screen`
    # work regardless of which surface ran the screen.
    from .webapp import _log_run
    matches = [{"symbol": s} for s in result["symbol"]] if not result.empty else []
    _log_run(spec, str(shown_date),
             {"matched": len(result), "evaluated": len(panels)}, matches,
             dsl.spec_hash(spec), universe_id)


def cmd_backtest(args) -> None:
    """Event-study backtest for a DSL spec (ROADMAP Item 14) — readable
    text report, same engine as the API/UI (`screener/backtest.py`)."""
    from . import backtest as bt

    if getattr(args, "preset", None):
        from . import presets
        spec = dsl.validate(presets.get(args.preset)["spec"])
    elif args.json:
        spec = dsl.validate(json.loads(args.query))
    else:
        from . import parser
        spec = parser.parse(args.query)

    print(dsl.describe(spec))
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    uni = universe.fetch_universe(universe_id=universe_id)
    warning = evaluator.sector_data_gap_warning(spec, uni)
    if warning:
        print(f"WARNING: {warning}")
    cap_tier_warning = evaluator.cap_tier_data_gap_warning(spec, uni)
    if cap_tier_warning:
        print(f"WARNING: {cap_tier_warning}")
    panels = _panels(universe_id, point_in_time=True)
    data_ingest.assert_fresh_panels(panel_store.members_at(panels, "latest"))
    result = bt.backtest_spec(
        panels, uni, spec, horizons=tuple(args.horizons),
        cooldown=args.cooldown, cost_pct=args.cost_pct,
        min_turnover_cr=config.liquidity_gate_cr(universe_id), stride=args.stride,
        min_events=args.min_events, hypothesis=args.hypothesis,
        benchmark=data_ingest.load_benchmark(universe_id),
        sensitivity=not args.no_sensitivity,
        survivorship_note=universes.get(universe_id).survivorship_note)

    print(f"\n{result['n_symbols']} symbols, {result['n_events_total']} "
         f"events total ({result['elapsed_sec']}s)")
    if args.hypothesis:
        print(f"Hypothesis: {args.hypothesis}")
    for h in args.horizons:
        stats = result["horizons"][h]
        print(f"\n--- {h}-bar horizon ---")
        if stats["insufficient"]:
            print(f"  insufficient events ({stats['count']} < min "
                 f"{args.min_events}) — no stats shown")
            continue
        raw, eg, en = stats["raw"], stats["excess_gross"], stats["excess_net"]
        ci = stats["bootstrap_ci_excess_net_mean"]
        print(f"  events: {stats['count']} across {stats['event_dates']} "
             f"dates")
        print(f"  raw:    event {raw['event_gross_mean']*100:+.2f}% gross / "
             f"{raw['event_net_mean']*100:+.2f}% net  vs. baseline "
             f"{raw['baseline_mean']*100:+.2f}%")
        print(f"  excess (gross): mean {eg['mean']*100:+.2f}%  "
             f"median {eg['median']*100:+.2f}%  hit-rate "
             f"{eg['hit_rate']*100:.0f}%  p5/p95 "
             f"{eg['p5']*100:+.2f}%/{eg['p95']*100:+.2f}%")
        print(f"  excess (net):   mean {en['mean']*100:+.2f}%  "
             f"median {en['median']*100:+.2f}%  hit-rate "
             f"{en['hit_rate']*100:.0f}%  p5/p95 "
             f"{en['p5']*100:+.2f}%/{en['p95']*100:+.2f}%")
        print(f"  bootstrap 90% CI on mean excess (net): "
             f"[{ci['lo5']*100:+.2f}%, {ci['hi95']*100:+.2f}%]")

    if result.get("sensitivity"):
        print("\n--- sensitivity (one-at-a-time, 20-bar excess net) ---")
        for row in result["sensitivity"]:
            print(f"  condition[{row['condition_index']}].{row['param']} "
                 f"(base {row['base_value']}): {row['verdict']}")

    print(f"\n{result['survivorship_note']}")


def cmd_cohort_create(args) -> None:
    """Freeze a cohort for walk-forward out-of-sample tracking
    (ROADMAP Item 16) — either the matches from the most recent logged
    screen for this universe, or an explicit spec + symbol list. `--as-of`
    (ROADMAP Item 17) freezes a REPLAY cohort instead — as of any
    historical date already in the store — which is in-sample by
    construction and excluded from the OOS scorecard."""
    from . import cohorts as cohorts_mod
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)

    if args.symbols:
        if args.preset:
            from . import presets
            spec = dsl.validate(presets.get(args.preset)["spec"])
        elif args.json:
            spec = dsl.validate(json.loads(args.query))
        else:
            sys.exit("--symbols needs --preset or --json to supply the spec")
        symbols = args.symbols
    else:
        from .webapp import LOG_FILE, migrate_screen_log_entry
        if not LOG_FILE.exists():
            sys.exit("No screens logged yet. Run `screen` first, or pass "
                     "--symbols with --preset/--json.")
        entries = [migrate_screen_log_entry(json.loads(l)) for l in
                  LOG_FILE.read_text().strip().splitlines() if l]
        matches = [e for e in entries if e["universe"] == universe_id]
        if not matches:
            sys.exit(f"No logged screens for universe {universe_id!r}. Run "
                     f"`screen --universe {universe_id}` first.")
        entry = matches[-1]
        spec, symbols = entry["spec"], entry["matched"]
        if not symbols:
            sys.exit("The last screen for this universe matched 0 symbols "
                     "— nothing to track.")

    weights = cohorts_mod.weights_from_symbols(symbols)
    panels = None
    if getattr(args, "as_of", None):
        panels = _panels(universe_id)
    try:
        cohort = cohorts_mod.create_cohort(
            universe_id=universe_id, spec=spec, symbols=symbols,
            weights=weights, notes=args.notes or "",
            name=getattr(args, "name", None) or "",
            as_of=getattr(args, "as_of", None), panels=panels)
    except ValueError as exc:
        sys.exit(str(exc))
    print(dsl.describe(spec))
    mode_note = f", mode={cohort['mode']}" if cohort["mode"] == "replay" else ""
    name_note = f" {cohort['name']!r}" if cohort["name"] else ""
    print(f"Created cohort {cohort['cohort_id']}{name_note} — "
         f"{len(symbols)} symbols, universe={universe_id}, "
         f"status={cohort['status']}{mode_note}")


def cmd_cohort_rename(args) -> None:
    from . import cohorts as cohorts_mod
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    cohort = cohorts_mod.rename_cohort(universe_id, args.cohort_id, args.name)
    if cohort is None:
        sys.exit(f"No cohort {args.cohort_id!r} in universe {universe_id!r}")
    print(f"Cohort {cohort['cohort_id']} renamed to {cohort['name']!r}"
         if cohort["name"] else
         f"Cohort {cohort['cohort_id']} name cleared")


def cmd_cohort_list(args) -> None:
    from . import cohorts as cohorts_mod
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    panels = _panels(universe_id)
    lst = cohorts_mod.list_cohorts(universe_id, panels,
                                   config.liquidity_gate_cr(universe_id))
    if not lst:
        print("No cohorts yet.")
        return
    for c in lst:
        label = f"{c['cohort_id']} ({c['name']})" if c.get("name") \
            else c["cohort_id"]
        print(f"{label}  {c['status']:<10} "
             f"entry={c['entry_date'] or '—':<12} {len(c['symbols']):>3} "
             f"symbols  {dsl.describe(c['spec'])}")


def cmd_cohort_show(args) -> None:
    from . import cohorts as cohorts_mod
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    panels = _panels(universe_id)
    c = cohorts_mod.get_cohort(universe_id, args.cohort_id, panels,
                               config.liquidity_gate_cr(universe_id))
    if c is None:
        sys.exit(f"No cohort {args.cohort_id!r} in universe {universe_id!r}")

    mode_line = f"  [REPLAY — as of {c['as_of']}]" if c["mode"] == "replay" else ""
    name_line = f" ({c['name']})" if c.get("name") else ""
    print(f"Cohort {c['cohort_id']}{name_line}  status={c['status']}  "
         f"entry={c['entry_date'] or 'pending'}{mode_line}")
    if c["mode"] == "replay":
        print(cohorts_mod.REPLAY_SURVIVORSHIP_NOTE)
    print(dsl.describe(c["spec"]))
    print(f"Symbols ({c['weights']['method']} weighted): "
         f"{', '.join(c['symbols'])}")
    for h in cohorts_mod.HORIZONS:
        m = c["milestones"][str(h)]
        if m is None:
            print(f"  {h}-bar: not reached yet")
            continue
        print(f"  {h}-bar: gross {m['gross']*100:+.2f}%  net "
             f"{m['net']*100:+.2f}%  vs. baseline {m['baseline']*100:+.2f}% "
             f"-> excess net {m['excess_net']*100:+.2f}%  "
             f"({m['n_stale']} of {m['n_symbols']} stale)")
    current = cohorts_mod.current_snapshot(c, panels)
    if current and current["gross"] is not None:
        print(f"  current (live, unfrozen): gross {current['gross']*100:+.2f}%"
             f"  net {current['net']*100:+.2f}%")


def cmd_cohort_delete(args) -> None:
    """Two-tier removal: replay/pending cohorts hard-delete; forward
    cohorts past entry need --reason and are tombstoned (hidden but
    counted by the scorecard — the OOS survivorship guard). Still
    unconfirmed at the CLI layer, like the other delete commands."""
    from . import cohorts as cohorts_mod
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    result = cohorts_mod.delete_cohort(universe_id, args.cohort_id,
                                       reason=getattr(args, "reason", None))
    if result["error"]:
        print(f"not deleted: {result['error']}")
        raise SystemExit(1)
    print("tombstoned (hidden, counted in scorecard)"
          if result["tombstoned"] else
          ("removed" if result["removed"] else "not found"))
    removed = result["removed"]
    if not removed:
        sys.exit(f"No cohort {args.cohort_id!r} in universe {universe_id!r}")
    print(f"Deleted cohort {args.cohort_id}")


def cmd_cohort_perf(args) -> None:
    """The ROADMAP Item 17 performance panel for one cohort's window
    (entry_date -> --end, default latest bar) — same engine for forward
    and replay cohorts."""
    from . import cohort_perf, cohorts as cohorts_mod, data_ingest
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    panels = _panels(universe_id)
    c = cohorts_mod.get_cohort(universe_id, args.cohort_id, panels,
                               config.liquidity_gate_cr(universe_id))
    if c is None:
        sys.exit(f"No cohort {args.cohort_id!r} in universe {universe_id!r}")

    perf = cohort_perf.evaluate_performance(
        c, panels, list(panels.keys()),
        config.liquidity_gate_cr(universe_id), end_date=args.end,
        benchmark=data_ingest.load_benchmark(universe_id))
    if perf is None:
        sys.exit("No evaluable window yet — cohort is pending, or --end "
                 "resolves before entry+1.")

    print(f"Cohort {c['cohort_id']}  window {perf['entry_date']} -> "
         f"{perf['end_date']}  ({perf['n_bars']} bars)\n")
    print(f"  cumulative: gross {perf['gross']*100:+.2f}%  net "
         f"{perf['net']*100:+.2f}%")
    print(f"  excess vs. baseline: gross {perf['excess_gross_baseline']*100:+.2f}%"
         f"  net {perf['excess_net_baseline']*100:+.2f}%")
    if perf["excess_net_nifty"] is not None:
        print(f"  excess vs. Nifty:    gross {perf['excess_gross_nifty']*100:+.2f}%"
             f"  net {perf['excess_net_nifty']*100:+.2f}%")
    print(f"  annualised vol: {perf['annualized_vol']*100:.2f}%" if
         perf["annualized_vol"] is not None else "  annualised vol: —")
    dd = perf["max_drawdown"]
    print(f"  max drawdown: {dd['pct']*100:.2f}%  "
         f"(peak {dd['peak_date']} -> trough {dd['trough_date']})")
    if perf["sharpe"] is not None:
        print(f"  sharpe: {perf['sharpe']:.2f}")
    else:
        print(f"  sharpe: — ({perf['sharpe_note']})")
    print(f"  hit rate positive: {perf['hit_rate_positive']*100:.0f}%  "
         f"vs. baseline: {perf['hit_rate_vs_baseline']*100:.0f}%")
    print("\n  contributors (weighted, best to worst):")
    for ctr in perf["contributors"]:
        print(f"    {ctr['symbol']:<12} weight {ctr['weight']*100:5.1f}%  "
             f"return {ctr['return_gross']*100:+7.2f}%  "
             f"contribution {ctr['contribution_gross']*100:+6.2f}%  "
             f"own max DD {ctr['max_drawdown_pct']*100:+.2f}%")


def cmd_scorecard(args) -> None:
    """Per-spec IS-vs-OOS scorecard (ROADMAP Item 16) — accepts either
    a raw spec_hash or a preset id (resolved to its spec_hash)."""
    from . import cohorts as cohorts_mod
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    spec_hash = args.spec_hash_or_preset
    try:
        from . import presets
        spec_hash = dsl.spec_hash(dsl.validate(presets.get(spec_hash)["spec"]))
    except KeyError:
        pass  # not a known preset id — treat the argument as a raw spec_hash

    panels = _panels(universe_id)
    from .webapp import BACKTEST_LOG_FILE, migrate_backtest_log_entry
    log_entries = []
    if BACKTEST_LOG_FILE.exists():
        log_entries = [migrate_backtest_log_entry(json.loads(l)) for l in
                       BACKTEST_LOG_FILE.read_text().strip().splitlines()
                       if l]
    sc = cohorts_mod.scorecard(
        universe_id, spec_hash, panels, config.liquidity_gate_cr(universe_id),
        backtest_log_entries=log_entries)

    print(f"Scorecard — spec_hash={spec_hash}  universe={universe_id}  "
         f"({sc['n_cohorts_total']} cohorts)\n")
    for h in ("5", "20", "60"):
        hs = sc["horizons"][h]
        if hs["insufficient"]:
            print(f"  {h}-bar OOS: insufficient sample "
                 f"({hs['n_names']} names, {hs['n_cohorts']} cohorts)")
        else:
            print(f"  {h}-bar OOS: mean excess net {hs['mean_excess_net']*100:+.2f}%"
                 f"  hit-rate {hs['hit_rate']*100:.0f}%  "
                 f"({hs['n_cohorts']} cohorts, {hs['n_names']} names)")
        is_h = (sc["in_sample"] or {}).get(h)
        if is_h and not is_h.get("insufficient", True):
            print(f"  {h}-bar IS:  mean excess net "
                 f"{is_h['excess_net']['mean']*100:+.2f}%")
    cur = sc["current"]
    if cur["insufficient"]:
        print(f"  current (to date) OOS: insufficient sample "
             f"({cur['n_names']} names, {cur['n_cohorts']} cohorts)")
    else:
        print(f"  current (to date) OOS: mean excess net "
             f"{cur['mean_excess_net']*100:+.2f}%  hit-rate "
             f"{cur['hit_rate']*100:.0f}%  ({cur['n_cohorts']} cohorts, "
             f"{cur['n_names']} names) — not bar-count-gated, no IS equivalent")
    if sc["replay"]["n_cohorts"]:
        print(f"\n{sc['replay']['label']} ({sc['replay']['n_cohorts']} cohorts):")
        for h in ("5", "20", "60"):
            rh = sc["replay"]["horizons"][h]
            if rh["insufficient"]:
                print(f"  {h}-bar: insufficient sample "
                     f"({rh['n_names']} names, {rh['n_cohorts']} cohorts)")
            else:
                print(f"  {h}-bar: mean excess net {rh['mean_excess_net']*100:+.2f}%"
                     f"  hit-rate {rh['hit_rate']*100:.0f}%  "
                     f"({rh['n_cohorts']} cohorts, {rh['n_names']} names)")
    ret = sc["retirement"]
    if ret["verdict"] == "insufficient_evidence":
        print(f"\nT1 retirement check: insufficient evidence "
             f"({ret['n_cohorts']}/{ret['min_cohorts']} cohorts, "
             f"{ret['days_elapsed'] if ret['days_elapsed'] is not None else 0}"
             f"/{ret['min_days']} days)")
    else:
        print(f"\nT1 retirement check ({ret['horizon']}-bar, "
             f"{ret['n_cohorts']} cohorts, {ret['days_elapsed']} days): "
             f"{ret['verdict'].upper()} — mean excess net "
             f"{ret['mean_excess_net']*100:+.2f}%, hit-rate "
             f"{ret['hit_rate']*100:.0f}% (floor "
             f"{ret['hit_rate_floor']*100:.0f}%)")
    print(f"\n{sc['footnote']}")
    print(sc["survivorship_free_note"])


def _pairs_inputs(universe_id: str):
    """Shared setup for every `pairs` subcommand: universe metadata,
    cached indicator panels, and the F&O-eligible list — refuses
    cleanly (not a stack trace) if the universe has no sector data,
    the one thing pairs formation structurally needs that not every
    universe has (ROADMAP Item 21)."""
    from . import pairs as pairs_mod, universe as universe_mod
    uni = universe_mod.fetch_universe(universe_id=universe_id)
    if universe_id not in pairs_mod.SUPPORTED_UNIVERSES:
        sys.exit(f"pairs discovery needs sector/industry data, only "
                 f"present on {pairs_mod.SUPPORTED_UNIVERSES!r} today "
                 f"— got {universe_id!r}")
    panels = _panels(universe_id, members_only=True)
    fno = universe_mod.fetch_fno_eligible()
    return uni, panels, fno


def cmd_pairs_form(args) -> None:
    """Form/refresh candidate pairs for a universe (ROADMAP Item 21) —
    cached like the indicator panel store (`--refresh` forces a
    rebuild even on a cache hit)."""
    from . import pairs as pairs_mod
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    uni, panels, fno = _pairs_inputs(universe_id)
    min_turnover_cr = config.liquidity_gate_cr(universe_id)
    require_fno = not getattr(args, "no_fno_constraint", False)
    max_workers = getattr(args, "workers", None)
    if getattr(args, "refresh", False):
        formed = pairs_mod.form_pairs(universe_id, panels, uni,
                                      min_turnover_cr, fno,
                                      require_fno=require_fno,
                                      max_workers=max_workers)
        pairs_mod.save(universe_id, formed)
    else:
        formed = pairs_mod.load_or_form(universe_id, panels, uni,
                                        min_turnover_cr, fno,
                                        require_fno=require_fno,
                                        max_workers=max_workers)
    n_sectors = formed["sector"].nunique() if len(formed) else 0
    print(f"Formed {len(formed)} candidate pair(s) across {n_sectors} "
         f"sector(s) (universe={universe_id}).")
    if len(formed):
        coint_n = int((formed["adf_p"] < pairs_mod.ADF_P_GATE).sum())
        hl_n = int(formed["half_life_tradable"].sum())
        print(f"  {coint_n} pass the cointegration ADF gate "
             f"(p<{pairs_mod.ADF_P_GATE}); {hl_n} have a tradable "
             f"half-life ({pairs_mod.HALF_LIFE_BAND[0]}-"
             f"{pairs_mod.HALF_LIFE_BAND[1]} bars).")


def cmd_pairs_screen(args) -> None:
    """Live pairs signal screen: formed pairs currently at or beyond
    the entry z-score threshold, direction resolved against the
    short-leg-in-F&O constraint."""
    from . import pairs as pairs_mod
    from .webapp import _log_pairs_run
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    uni, panels, fno = _pairs_inputs(universe_id)
    formed = pairs_mod.load_or_form(
        universe_id, panels, uni, config.liquidity_gate_cr(universe_id), fno)
    ranked = pairs_mod.rank_pairs(formed, method=args.method)
    screened = pairs_mod.screen_pairs(ranked, panels, entry_z=args.entry_z)
    # as_of for the log entry only — deliberately not `assert_fresh_panels`
    # (which raises on staleness): `pairs screen`, like `pairs form` and
    # `pairs export`, has never gated on freshness, and the log entry
    # should record whatever date the screen actually ran against.
    as_of = str(max(p.index[-1] for p in panels.values()).date())
    _log_pairs_run(universe_id, args.method, args.entry_z, as_of, screened)
    if screened.empty:
        print(f"No pairs currently at |z| >= {args.entry_z} "
             f"(universe={universe_id}, method={args.method}, "
             f"{len(formed)} formed pairs checked).")
        return
    print(f"{len(screened)} pair(s) at |z| >= {args.entry_z} "
         f"(universe={universe_id}, method={args.method}):\n")
    for _, row in screened.iterrows():
        ev = pairs_mod.pair_evidence(row.to_dict())
        flag = "" if ev["tradeable"] else "  [UNTRADEABLE-THIS-SIDE]"
        print(f"{ev['pair']:<24} z={ev['z_now']:+.2f}  "
             f"{ev['days_in_signal']}d in signal  half-life="
             f"{ev['half_life']}  convergence={ev['convergence_rate']}"
             f"{flag}")
        print(f"  {ev['direction']}")


def cmd_pairs_export(args) -> None:
    """Export the current pairs signal screen as a CSV for the
    pairstrader repo to ingest (ROADMAP Item 21's division-of-labour
    hand-off — see pairs.export_pairstrader_csv's own docstring: this
    column schema is a proposal, not yet agreed with that repo)."""
    from . import pairs as pairs_mod
    if args.format != "pairstrader":
        sys.exit(f"unknown export format {args.format!r}; only "
                 "'pairstrader' is supported today")
    universe_id = getattr(args, "universe", universes.DEFAULT_UNIVERSE)
    uni, panels, fno = _pairs_inputs(universe_id)
    formed = pairs_mod.load_or_form(
        universe_id, panels, uni, config.liquidity_gate_cr(universe_id), fno)
    ranked = pairs_mod.rank_pairs(formed, method=args.method)
    screened = pairs_mod.screen_pairs(ranked, panels, entry_z=args.entry_z)
    pairs_mod.export_pairstrader_csv(screened, args.out)
    print(f"Exported {len(screened)} pair signal(s) to {args.out}")


def _add_universe_arg(p) -> None:
    """`--universe` (ROADMAP Item 15 Phase A) — only `nifty500` is
    registered today, but every command that reads/writes a price store
    already threads the id through, so a second universe (`nse_full`,
    `nse_etf`) is a pure `universes.py` addition, not a plumbing change."""
    p.add_argument("--universe", default=universes.DEFAULT_UNIVERSE,
                   choices=sorted(universes.UNIVERSES),
                   help=f"screen universe (default {universes.DEFAULT_UNIVERSE})")


def main() -> None:
    ap = argparse.ArgumentParser(prog="screener")
    sub = ap.add_subparsers(dest="cmd", required=True)

    bf = sub.add_parser("backfill")
    _add_universe_arg(bf)
    bf.set_defaults(func=cmd_backfill)
    up = sub.add_parser("update")
    _add_universe_arg(up)
    up.set_defaults(func=cmd_update)
    sub.add_parser("bhavcopy-update",
                   help="fetch NSE bhavcopy days (data layer v2, "
                        "side-by-side with yfinance — ROADMAP Item 3)"
                   ).set_defaults(func=cmd_bhavcopy_update)
    vf = sub.add_parser("verify",
                        help="post-backfill data health report")
    vf.add_argument("--jumps", action="store_true",
                    help="classify large single-day moves and print the "
                         "repair command for each confirmed break")
    vf.add_argument("--all", action="store_true",
                    help="with --jumps: also list market events and "
                         "ordinary large moves")
    _add_universe_arg(vf)
    vf.set_defaults(func=cmd_verify)

    sub.add_parser("backup", help="versioned local snapshot of cohort/"
                   "screen/allocation/backtest logs and saved presets "
                   "— irreplaceable evidence (ROADMAP Item 18)"
                   ).set_defaults(func=cmd_backup)

    lg = sub.add_parser("log", help="recent screen runs (replay trail)")
    lg.add_argument("--tail", type=int, default=10)
    lg.set_defaults(func=cmd_log)

    bb = sub.add_parser("bhavcopy-backfill",
                        help="Phase 1: download N years of NSE daily files")
    bb.add_argument("--years", type=int, default=5)
    bb.add_argument("--probe", action="store_true",
                    help="only check which NSE source serves each year")
    bb.set_defaults(func=cmd_bhavcopy_backfill)
    ca = sub.add_parser("corporate-actions",
                        help="Phase 1: download N years of NSE corporate actions")
    ca.add_argument("--years", type=int, default=5)
    ca.add_argument("--no-fetch", action="store_true",
                    help="skip the NSE download; only re-parse and recompute "
                         "demerger/rights factors")
    ca.set_defaults(func=cmd_corporate_actions)
    ib = sub.add_parser("index-backfill",
                        help="Phase 1: NSE daily index closes (benchmark)")
    ib.set_defaults(func=cmd_index_backfill)
    mf = sub.add_parser("membership-fetch",
                        help="Phase 1: download NSE index-change press releases")
    mf.add_argument("--years", type=int, default=5)
    mf.set_defaults(func=cmd_membership_fetch)
    mb = sub.add_parser("membership-build",
                        help="Phase 1: rebuild point-in-time Nifty 500 membership")
    mb.set_defaults(func=cmd_membership_build)
    sy = sub.add_parser("symbol-changes",
                        help="Phase 1: download NSE's symbol-rename list")
    sy.add_argument("symbol", nargs="?", help="show one symbol's earlier names")
    sy.set_defaults(func=cmd_symbol_changes)
    ev = sub.add_parser("events-refresh",
                        help="NSE filings, results dates, deals, insider "
                             "trades, F&O bans (update does the last week)")
    ev.add_argument("--days-back", type=int, default=30,
                    help="how far back to fetch (e.g. 365 for a first backfill)")
    ev.add_argument("--sources", help="comma list: announcement,calendar,"
                    "bulk_deal,block_deal,insider,fno_ban (default all)")
    ev.set_defaults(func=cmd_events_refresh)
    it = sub.add_parser("intraday-sync",
                        help="cache intraday bars for many symbols")
    it.add_argument("--interval", default="5m",
                    choices=["1m", "2m", "5m", "15m", "30m", "60m", "90m"])
    it.add_argument("--days", type=int)
    it.add_argument("--symbols", help="comma list (default: the universe)")
    it.add_argument("--universe", default="nifty500")
    it.set_defaults(func=cmd_intraday_sync)
    bs = sub.add_parser("bot-setup", help="Telegram bot: save the token, print a link code")
    bs.add_argument("--token", help="bot token (else prompted, hidden)")
    bs.add_argument("--new-token", action="store_true", help="replace the saved token")
    bs.set_defaults(func=cmd_bot_setup)
    bt = sub.add_parser("bot-test", help="Telegram bot: send a test message")
    bt.set_defaults(func=cmd_bot_test)
    nt = sub.add_parser("notify", help="evening digest + alerts now (Telegram)")
    nt.add_argument("--dry-run", action="store_true", help="print, don't send or record")
    nt.add_argument("--update", action="store_true", help="run the data update first")
    nt.set_defaults(func=cmd_notify)
    cf = sub.add_parser("corp-factor",
                        help="Phase 1: set price factors for demergers by hand")
    cf.add_argument("action", choices=["list", "set", "remove"], nargs="?",
                    default="list")
    cf.add_argument("symbol", nargs="?")
    cf.add_argument("date", nargs="?", help="ex-date, YYYY-MM-DD")
    cf.add_argument("factor", nargs="?", type=float,
                    help="multiplier for prices before the ex-date, "
                         "e.g. 0.351 = parent keeps 35.1%% of the value")
    cf.add_argument("--note", help="where the number came from")
    cf.set_defaults(func=cmd_corp_factor)
    sc = sub.add_parser("source-compare",
                        help="Phase 1: compare NSE (adjusted) with Yahoo, per symbol")
    sc.add_argument("--top", type=int, default=25)
    sc.add_argument("--out", help="CSV path for every disagreeing day")
    _add_universe_arg(sc)
    sc.set_defaults(func=cmd_source_compare)

    rp = sub.add_parser("repair",
                        help="record a correction for a break in Yahoo's "
                             "price history (see `verify --jumps`)")
    rps = rp.add_subparsers(dest="repair_action", required=True)
    r1 = rps.add_parser("rescale", help="divide every bar before a date by a ratio")
    r1.add_argument("symbol")
    r1.add_argument("--before", required=True, help="first bar on the new basis (YYYY-MM-DD)")
    r1.add_argument("--ratio", required=True, type=float, help="e.g. 2 for a 2:1 split")
    r1.add_argument("--note", default="")
    r2 = rps.add_parser("drop", help="remove bad bars")
    r2.add_argument("symbol")
    r2.add_argument("--dates", required=True, help="comma-separated YYYY-MM-DD")
    r2.add_argument("--note", default="")
    rps.add_parser("list", help="show active repairs")
    r4 = rps.add_parser("remove", help="delete a repair by id")
    r4.add_argument("id")
    for p_ in (r1, r2, rps.choices["list"], r4):
        _add_universe_arg(p_)
    rp.set_defaults(func=cmd_repair)

    rf = sub.add_parser("refetch",
                        help="drop and re-download one symbol")
    rf.add_argument("symbol")
    _add_universe_arg(rf)
    rf.set_defaults(func=cmd_refetch)

    sub.add_parser("presets",
                   help="list pre-configured screens"
                   ).set_defaults(func=cmd_presets)

    sc = sub.add_parser("screen")
    sc.add_argument("query", nargs="?", default="",
                    help="natural-language filter or JSON spec")
    sc.add_argument("--preset", help="run a pre-configured screen by id "
                                     "(see `presets` command)")
    sc.add_argument("--json", action="store_true",
                    help="query is a raw DSL JSON spec (skips the LLM)")
    sc.add_argument("--dry-run", action="store_true",
                    help="show compiled interpretation without screening")
    sc.add_argument("--as-of", dest="as_of",
                    help="screen as of this date (YYYY-MM-DD) instead of "
                         "latest — parity with the web UI's date picker")
    sc.add_argument("--out", help="save results CSV to this path")
    _add_universe_arg(sc)
    sc.set_defaults(func=cmd_screen)

    bt = sub.add_parser("backtest",
                        help="event-study backtest for a screen (ROADMAP "
                             "Item 14) — historical signal dates vs. "
                             "same-date universe baseline")
    bt.add_argument("query", nargs="?", default="",
                    help="natural-language filter or JSON spec")
    bt.add_argument("--preset", help="run a pre-configured screen by id")
    bt.add_argument("--json", action="store_true",
                    help="query is a raw DSL JSON spec (skips the LLM)")
    bt.add_argument("--horizons", type=int, nargs="+", default=[5, 20, 60])
    bt.add_argument("--cooldown", type=int, default=20,
                    help="bars between de-duplicated events (default 20)")
    bt.add_argument("--cost-pct", dest="cost_pct", type=float, default=0.30,
                    help="round-trip cost %% applied to net figures "
                         "(default 0.30)")
    bt.add_argument("--stride", type=int, default=20,
                    help="date-grid stride for the expensive condition "
                         "types (near_support/breakout_resistance/"
                         "bb_squeeze/rs_percentile/sector_rank/"
                         "atr_pct_percentile), default 20 — measured "
                         "against the real 500-symbol store to keep "
                         "these under the perf gate; a smaller stride "
                         "is more precise but much slower")
    bt.add_argument("--min-events", dest="min_events", type=int, default=30)
    bt.add_argument("--hypothesis",
                    help="free-text pre-registered expectation, logged "
                         "with the result")
    bt.add_argument("--no-sensitivity", action="store_true",
                    help="skip the one-at-a-time sensitivity grid "
                         "(faster)")
    _add_universe_arg(bt)
    bt.set_defaults(func=cmd_backtest)

    ch = sub.add_parser("cohort", help="walk-forward out-of-sample "
                        "tracking for a screen's matches (ROADMAP Item 16)")
    ch_sub = ch.add_subparsers(dest="cohort_cmd", required=True)

    chc = ch_sub.add_parser("create",
                            help="freeze a cohort from the last logged "
                                 "screen, or an explicit spec + symbols")
    chc.add_argument("--from-last-screen", action="store_true",
                     help="use the most recent logged screen's spec + "
                          "matches for this universe (default if "
                          "--symbols is omitted)")
    chc.add_argument("--symbols", nargs="+",
                     help="explicit symbol list (needs --preset or --json "
                          "to supply the spec)")
    chc.add_argument("--preset", help="preset id supplying the spec")
    chc.add_argument("--json", action="store_true",
                     help="query is a raw DSL JSON spec")
    chc.add_argument("query", nargs="?", default="",
                     help="JSON spec (with --json)")
    chc.add_argument("--notes", default="")
    chc.add_argument("--name", default=None,
                     help="short label to track this cohort by (the "
                          "generated cohort_id isn't memorable) — "
                          "renameable later via `cohort rename`")
    chc.add_argument("--as-of", dest="as_of", default=None,
                     help="freeze a REPLAY cohort as of this historical "
                          "date (ROADMAP Item 17) instead of a forward "
                          "one — in-sample by construction, excluded "
                          "from the OOS scorecard")
    _add_universe_arg(chc)
    chc.set_defaults(func=cmd_cohort_create)

    chl = ch_sub.add_parser("list", help="list this universe's cohorts")
    _add_universe_arg(chl)
    chl.set_defaults(func=cmd_cohort_list)

    chs = ch_sub.add_parser("show", help="one cohort's full detail")
    chs.add_argument("cohort_id")
    _add_universe_arg(chs)
    chs.set_defaults(func=cmd_cohort_show)

    chrn = ch_sub.add_parser("rename", help="set or clear a cohort's "
                             "display name")
    chrn.add_argument("cohort_id")
    chrn.add_argument("name", help="new name (pass an empty string to clear)")
    _add_universe_arg(chrn)
    chrn.set_defaults(func=cmd_cohort_rename)

    chd = ch_sub.add_parser("delete", help="permanently remove one cohort")
    chd.add_argument("cohort_id")
    _add_universe_arg(chd)
    chd.add_argument("--reason", help="required to delete a forward cohort past its entry bar (tombstoned, not erased)")
    chd.set_defaults(func=cmd_cohort_delete)

    chp = ch_sub.add_parser("perf", help="performance panel for one "
                            "cohort's window (ROADMAP Item 17)")
    chp.add_argument("cohort_id")
    chp.add_argument("--end", default=None,
                     help="evaluate to this date instead of the latest "
                          "bar (default: latest bar)")
    _add_universe_arg(chp)
    chp.set_defaults(func=cmd_cohort_perf)

    scc = sub.add_parser("scorecard",
                         help="per-spec IS-vs-OOS scorecard (ROADMAP "
                              "Item 16) — backtest vs. tracked cohorts")
    scc.add_argument("spec_hash_or_preset",
                     help="a raw spec_hash, or a preset id (resolved "
                          "automatically)")
    _add_universe_arg(scc)
    scc.set_defaults(func=cmd_scorecard)

    pr = sub.add_parser("pairs", help="sector-restricted pairs "
                        "discovery/monitoring engine (ROADMAP Item 21)")
    pr_sub = pr.add_subparsers(dest="pairs_cmd", required=True)

    prf = pr_sub.add_parser("form", help="form/refresh candidate pairs "
                            "for a universe, cached like the panel store")
    prf.add_argument("--refresh", action="store_true",
                     help="force a rebuild even on a cache hit")
    prf.add_argument("--no-fno-constraint", action="store_true",
                     help="drop the short-leg-in-F&O requirement (on by "
                          "default) — surfaces the full statistically-"
                          "ranked universe regardless of current "
                          "tradability; requires --refresh to take "
                          "effect on an existing cache")
    prf.add_argument("--workers", type=int, default=None,
                     help="worker processes for formation above "
                          "~200 candidate pairs (default: cpu count, "
                          "capped at 8); no effect on small formations, "
                          "which always run serially")
    _add_universe_arg(prf)
    prf.set_defaults(func=cmd_pairs_form)

    prs = pr_sub.add_parser("screen", help="live pairs signal screen: "
                            "formed pairs at or beyond the entry z-score")
    prs.add_argument("--method", choices=("distance", "cointegration"),
                     default="distance",
                     help="ranking method (default distance)")
    prs.add_argument("--entry-z", dest="entry_z", type=float, default=2.0,
                     help="|z| threshold to signal (default 2.0)")
    _add_universe_arg(prs)
    prs.set_defaults(func=cmd_pairs_screen)

    pre = pr_sub.add_parser("export", help="export the current pairs "
                            "signal screen as a CSV for pairstrader")
    pre.add_argument("--format", default="pairstrader",
                     help="export format (only 'pairstrader' today)")
    pre.add_argument("--out", required=True, help="output CSV path")
    pre.add_argument("--method", choices=("distance", "cointegration"),
                     default="distance",
                     help="ranking method (default distance)")
    pre.add_argument("--entry-z", dest="entry_z", type=float, default=2.0,
                     help="|z| threshold to include (default 2.0)")
    _add_universe_arg(pre)
    pre.set_defaults(func=cmd_pairs_export)

    args = ap.parse_args()
    _dispatch(args)


def _dispatch(args) -> None:
    if args.func in _STORE_WRITERS:
        # one data writer at a time across processes: the daily job, the
        # UI's Update button and a manual CLI run would otherwise
        # interleave writes to the same stores. Wait up to 30 minutes
        # for a running update rather than failing a scheduled run.
        from . import storage
        try:
            with storage.file_lock("data-update", wait=_LOCK_WAIT):
                args.func(args)
        except storage.Busy as exc:
            raise SystemExit(f"Not started: {exc}. Try again when it finishes.")
    else:
        args.func(args)


_LOCK_WAIT = 30 * 60
_STORE_WRITERS = {
    cmd_backfill, cmd_update, cmd_bhavcopy_update, cmd_bhavcopy_backfill,
    cmd_corporate_actions, cmd_index_backfill, cmd_membership_build,
    cmd_symbol_changes, cmd_corp_factor, cmd_repair, cmd_refetch,
    cmd_events_refresh,
}


if __name__ == "__main__":
    main()
