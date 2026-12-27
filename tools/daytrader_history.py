"""Teach the day trader from about two years of real hourly prices, using the real bot code.

    python tools/daytrader_history.py us|asx|crypto          replay and print how it would have gone
    python tools/daytrader_history.py save                   join the three results into bot/daytrader_start.json

Prices and results are kept in _export/ (not in git). Delete hourly-<market>.json there to download prices again.
The trader starts blank and only ever knows what came before, so the printed result is a fair rehearsal of the learning.
Limits: today's watchlist flatters the past, and the opening price of the hour stands in for the price at the session.
"""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

R = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, R)
from bot import daytrader, engine, styles  # noqa: E402
from bot.http import get_json  # noqa: E402
from bot.markets import MARKETS, universe  # noqa: E402

OUT = os.path.join(R, "_export")


def hourly(t):
    for _ in range(3):
        try:
            r = get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{t}?interval=1h&range=730d")["chart"]["result"][0]
            q = r["indicators"]["quote"][0]
            return t, [[a, o, c] for a, o, c in zip(r["timestamp"], q["open"], q["close"]) if o and c]
        except Exception as e:  # noqa: BLE001
            err = e
    print("no prices for", t, type(err).__name__)
    return t, []


def sessions(cfg, names):
    path = os.path.join(OUT, f"hourly-{cfg['key']}.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    else:
        with ThreadPoolExecutor(6) as p:
            raw = dict(p.map(hourly, names))
        os.makedirs(OUT, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(raw, f)
    found, tz = {}, ZoneInfo(cfg["tz"])
    for t in names:
        closes, day_before, close = [], None, None
        for ts, o, c in raw.get(t) or []:
            d = datetime.fromtimestamp(ts, tz)
            day = d.strftime("%Y-%m-%d")
            if day != day_before:
                closes += [close] if close else []
                day_before = day
            opening_bar = d.hour == 9 and d.minute == 30  # New York's first bar starts before the first session
            if d.hour in cfg["slots"] and not opening_bar and len(closes) >= 5:
                found.setdefault((day, d.hour), {})[t] = {"ok": True, "price": o, "chg": (o / closes[-1] - 1) * 100, "chg5": (o / closes[-5] - 1) * 100, "splits": []}
            close = c
    return [(k, found[k]) for k in sorted(found) if cfg["benchmark"] in found[k] and len(found[k]) > 0.6 * len(names)]


def replay(key):
    cfg = MARKETS[key]
    names = list(dict.fromkeys(universe(cfg) + [cfg["benchmark"]]))
    aud = 0.7025 if cfg["currency"] == "$" else 1.0
    money, goal = 3000 * aud, 10000 * aud
    st = {"cash": money, "startingCash": money, "positions": {}, "brain": daytrader.new_brain(key, path="none")}
    taught = daytrader.new_brain(key, path="none")  # learns the same way, but always as if it had its opening money: this one is saved
    trades, days, best, half = 0, set(), money, None
    for (day, hour), prices in sessions(cfg, names):
        engine.mark_to_market(st, prices)
        trades += len(styles.daytrade(st, cfg, prices, f"{day}T{hour:02d}", day, hour == cfg["last_slot"], goal))
        daytrader.think(taught, cfg, prices, day, hour == cfg["last_slot"], money)
        days.add(day)
        assert st["cash"] >= -0.01
        nav = engine.nav_of(st)
        best = max(best, nav)
        half = half or (day if nav < money / 2 else None)
    b = taught
    say = f"== {key}: {min(days)} to {max(days)} | value now {100 * nav / money:.0f}% of the start, best {100 * best / money:.0f}%, half gone {half}, empty {st.get('wipedOut')}, goals {len(st.get('banked', []))}, {trades / len(days):.1f} trades a day, learned from {b['learnedFrom']:,}\n"
    s = daytrader.summary(b)
    say += f"   now: {s['now']} ({s['nowPct']:+.2f}% a day)\n" + "".join(f"   {i['pct']:+.2f}%  {i['idea']}\n" for i in s["ideas"])
    print(say, end="")
    with open(os.path.join(OUT, f"learned-{key}.json"), "w", encoding="utf-8") as f:
        json.dump({"through": max(days), "days": b["days"], "learnedFrom": b["learnedFrom"], "scores": {k: round(v, 7) for k, v in b["scores"].items()}}, f)


if __name__ == "__main__":
    if sys.argv[1] == "save":
        with open(daytrader.START_PATH, "w", encoding="utf-8") as out:
            json.dump({k: json.load(open(os.path.join(OUT, f"learned-{k}.json"), encoding="utf-8")) for k in MARKETS}, out, indent=1)
    else:
        replay(sys.argv[1])
