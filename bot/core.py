"""Session lifecycle shared by every way of running a bot.

begin()   - gates + prices; returns a session dict, or raises Skip
finish()  - apply a decision, do the accounting, save, post to Discord
run_practice() - afterwards, update the practice versions and the two extra styles; whatever goes wrong there stops there
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import edge, engine, learning, notify, prices as pricing, signals, splits, store, strength
from .markets import MARKETS, universe

DUPLICATE_MINUTES = 45


class Skip(Exception):
    """Not a real session right now (wrong hour, weekend, closed market, duplicate)."""


def begin(key, force=False, now_utc=None):
    cfg = strength.configure(MARKETS[key])  # unchanged until the 25 Dec 2026 review is saved
    now_utc = now_utc or datetime.now(timezone.utc)
    now_local = now_utc.astimezone(ZoneInfo(cfg["tz"]))
    data = learning.ensure(store.load(key))
    state = data["state"]

    if not force:
        if cfg["weekdays_only"] and now_local.weekday() >= 5:
            raise Skip(f"weekend in {cfg['tz']}")
        if now_local.hour not in cfg["slots"]:
            raise Skip(f"local hour {now_local.hour} is not a session slot {cfg['slots']}")
        last = state.get("lastUpdated")
        if last:
            age = now_utc - datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            if age < timedelta(minutes=DUPLICATE_MINUTES):
                raise Skip(f"last run was only {age.seconds // 60} minutes ago (duplicate guard)")

    tickers = list(dict.fromkeys(universe(cfg) + [cfg["benchmark"]]))
    prices = pricing.fetch_all(tickers)
    failed = [t for t, r in prices.items() if not r["ok"]]
    bench = prices[cfg["benchmark"]] if prices[cfg["benchmark"]]["ok"] else None
    if cfg["stock_hours"] and not force:
        qt = bench.get("quote_time") if bench else None
        if not qt or now_utc.timestamp() - qt > 45 * 60:
            raise Skip("benchmark quote is stale - market closed or holiday")

    feed_failed = len(failed) / len(prices) > 0.5
    archive = None
    if cfg.get("strength") and not feed_failed and not state.get("freshStart"):
        rate = strength.start_rate(pricing.fetch_one("AUDUSD=X") if cfg["currency"] == "$" else None, store.load("fund")["startAudUsd"])
        archive = strength.fresh_start(data, cfg, prices, now_local.strftime("%Y-%m-%d"), rate)
    split_notes = splits.rescale(data["state"], cfg, prices, data["state"].get("freshStart"))

    return {
        "archive": archive,  # the old rules' records, saved once when the new rules take over
        "cfg": cfg,
        "data": data,
        "prices": prices,
        "failed": failed,
        "feed_failed": feed_failed,
        "bench": bench,
        "split_notes": split_notes,
        "now_utc": now_utc,
        "now_local": now_local,
        "date_local": now_local.strftime("%Y-%m-%d"),
        "now_iso": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "slot": now_local.hour,
        "is_last": now_local.hour == cfg["last_slot"],
    }


def finish(s, decision, dry=False):
    """Apply `decision` ({"notes": str, "trades": [...]}) and persist. Returns a summary string."""
    cfg, data, prices = s["cfg"], s["data"], s["prices"]
    state, nav_history, trades = data["state"], data["nav_history"], data["trades"]
    engine.mark_to_market(state, prices)

    executed, notes = [], list(s.get("split_notes") or [])
    flat, fnotes = engine.forced_flatten(state, cfg, prices, s["now_iso"], s["date_local"], s["is_last"])
    executed += flat
    notes += fnotes

    if s["feed_failed"]:
        decision_notes = "Price feed unhealthy this session (more than half of price fetches failed) - no new trades, holdings marked at last-known prices."
    elif cfg.get("strength"):
        decision_notes = str(decision.get("notes") or "")[:1000]
        done, snotes = strength.run(state, cfg, prices, decision, s["now_iso"], s["date_local"])
        executed += done
        notes += snotes
    else:
        decision_notes = decision.get("notes", "")
        # the plan's stop is binding: exit first, before any new decisions
        stopped, _ = edge.stop_exits(state, cfg, prices, s["now_iso"], s["date_local"], engine._sell)
        executed += stopped
        if stopped:
            notes.append("Stop-loss exits: " + ", ".join(t["ticker"] for t in stopped) + ".")
        # core-satellite: keep 60% in the index before the active decisions use what cash is left
        rebal, rnotes = engine.rebalance_anchor(state, cfg, prices, s["now_iso"], s["date_local"])
        executed += rebal
        notes += rnotes
        freed, fnotes = engine.free_cash_once(state, cfg, prices, s["now_iso"], s["date_local"])
        executed += freed
        notes += fnotes
        decisions = [d for d in decision.get("trades", []) if not any(d.get("ticker") == t["ticker"] for t in stopped)]
        notes += edge.set_plans(state, cfg, prices, decision.get("plans"))
        done, rejected = engine.apply_decisions(state, cfg, prices, decisions, s["now_iso"], s["date_local"], s["is_last"], history=data["trades"])
        executed += done
        if rejected:
            notes.append("Referee adjusted/rejected: " + "; ".join(rejected))

    nav = engine.nav_of(state)
    bv = engine.bucket_values(state)
    swing_total = bv["growth"] + bv["core"]
    growth_pct = bv["growth"] / swing_total * 100 if swing_total > 0 else None

    hist = sorted(nav_history, key=lambda h: h["date"])
    last_h = hist[-1] if hist else None
    bench = s["bench"]
    if bench and last_h and last_h.get("benchmarkClose"):
        bench_nav = last_h["benchmarkNav"] * bench["price"] * splits.ratio_since(bench, cfg, last_h["date"])[0] / last_h["benchmarkClose"]
    elif last_h:
        bench_nav = last_h["benchmarkNav"]
    else:
        bench_nav = state["startingCash"]
    bench_close = bench["price"] if bench else (last_h or {}).get("benchmarkClose")

    entry = {
        "date": s["date_local"],
        "nav": round(nav, 2),
        "cash": round(state["cash"], 2),
        "positionsValue": round(nav - state["cash"], 2),
        "benchmarkNav": round(bench_nav, 2),
        "benchmarkClose": bench_close,
        "growthValue": round(bv["growth"], 2),
        "coreValue": round(bv["core"], 2),
        "daytradeValue": round(bv["daytrade"], 2),
    }
    nav_history[:] = [h for h in nav_history if h["date"] != s["date_local"]] + [entry]

    failures = state.get("dataFeedFailures", 0) + 1 if s["feed_failed"] else 0
    state["dataFeedFailures"] = failures
    state["dataFeedAlert"] = f"{failures} consecutive sessions with a failing price feed - trading paused until it recovers." if failures >= 3 else None
    state["lastUpdated"] = s["now_iso"]
    state["lastRunNotes"] = " ".join(x for x in [decision_notes] + notes if x).strip()
    trades.extend(executed)
    learning.record_sells(data, executed)
    if cfg["key"] == "crypto" and not dry:  # slow-moving crypto signals, cached once a day
        signals.record_rank(data)
        signals.refresh_dev(data)
    learning.apply_reflection(data, decision)

    now_local = s["now_local"]
    local_time = f"{now_local:%I:%M%p}".lstrip("0") + f" {now_local:%Z}"
    summary = f"[{cfg['key']}] NAV {nav:,.2f} | cash {state['cash']:,.2f} | trades {len(executed)} | {state['lastRunNotes'][:240]}"
    if dry:
        return summary + "\n--dry: not saved, not posted"

    if s.get("archive"):
        store.save_archive(cfg["key"], s["archive"])
    store.save(cfg["key"], data)
    # Discord only when something happened: a trade (incl. stops and index rebalances) or a data-feed alert.
    # Quiet holds are still saved and shown on the dashboard.
    if not executed and not state["dataFeedAlert"]:
        print("No trades this session - Discord post skipped (holds are not notified).")
        return summary
    embeds = notify.build_embeds(
        cfg, nav=nav, bench_nav=bench_nav, growth_pct=growth_pct, feed_alert=state["dataFeedAlert"],
        feed_failed_now=s["feed_failed"], executed=executed, notes=state["lastRunNotes"],
        now_utc=s["now_utc"], local_time=local_time, start_cash=state["startingCash"],
        anchor_pct=bv["anchor"] / nav * 100 if nav else None,
    )
    notify.post(cfg, embeds)
    return summary


def run_practice(s):
    """Update the practice versions (bot/practice.py) after finish() has saved the main bot's results.
    Nothing here can stop or change a main session, not even a practice module that does not import."""
    try:
        from . import practice

        practice.after_session(s)
    except Exception as e:  # noqa: BLE001
        print(f"Practice versions: skipped this session ({type(e).__name__}). The main bot is not affected; nothing to do.")
    try:
        from . import styles

        styles.after_session(s)
    except Exception as e:  # noqa: BLE001
        print(f"Extra styles: skipped this session ({type(e).__name__}). The main bot is not affected; nothing to do.")
