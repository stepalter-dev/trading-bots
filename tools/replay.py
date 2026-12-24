"""Replay the real strength.run() day by day on up to 10 years of daily closes.

    python tools/replay.py us|asx|crypto [--refresh]

Shares also replay every practice version (bot/practice.py) in both halves of the period, each half from fresh money.
Prices are kept in _export/ (not in git) and reused; --refresh downloads them again.

Limits: the watchlist is today's, so companies that failed or shrank are missing and the past looks better than it was.
News hold-backs cannot be replayed, so "control" stands in for the main bot. Prices leave out dividends, which flatters
everything that holds less of the index than the index does. One session a day at the closing price, not four.
"""
import sys, os, math, json
from datetime import date
from concurrent.futures import ThreadPoolExecutor
R = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, R); sys.dont_write_bytecode = True
from tools.backtest import history
from bot import engine, practice, strength
from bot.markets import MARKETS, universe
key = sys.argv[1]; base = MARKETS[key]; bench = base["benchmark"]; names = list(dict.fromkeys(universe(base) + [bench]))
cache = os.path.join(R, "_export", f"prices-{key}.json")
if os.path.exists(cache) and "--refresh" not in sys.argv:
    with open(cache, encoding="utf-8") as f: raw = {t: {int(d): c for d, c in h.items()} for t, h in json.load(f).items()}
else:
    with ThreadPoolExecutor(6) as p: raw = dict(p.map(history, names))
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    with open(cache, "w", encoding="utf-8") as f: json.dump(raw, f)
empty = [t for t in names if not raw.get(t)]
if empty: print("WARNING: no prices for", ", ".join(empty))
days = sorted(raw[bench]); n = len(days); YR = 365 if key == "crypto" else 252
D = [date.fromordinal(719163 + d).isoformat() for d in days]
Q = [dict() for _ in days]
for t in names:
    ks = sorted(raw[t]); vs = [raw[t][k] for k in ks]; pos = {k: i for i, k in enumerate(ks)}; pre = [0]
    for v in vs: pre.append(pre[-1] + v)
    import bisect
    for i, d in enumerate(days):
        j = pos.get(d)
        if j is None: Q[i][t] = {"ok": False}; continue
        m = (pre[j+1] - pre[j-199]) / 200 if j >= 199 else None
        a, b = bisect.bisect_right(ks, d-30) - 1, bisect.bisect_right(ks, d-365) - 1
        Q[i][t] = {"ok": True, "price": vs[j], "ma200": m, "above_ma200": vs[j] > m if m else None, "mom12_1": (vs[a]/vs[b]-1)*100 if b >= 0 else None}
start = YR + 5; mid = (start + n) // 2; START = strength.START_AUD * (0.7025 if base["currency"] == "$" else 1)  # the fund's first AUD/USD rate
def stats(c):
    r = [c[i]/c[i-1]-1 for i in range(1, len(c))]; m = sum(r)/len(r); sd = math.sqrt(sum((x-m)**2 for x in r)/len(r)); pk = dd = 0
    for x in c: pk = max(pk, x); dd = min(dd, x/pk-1)
    return ((c[-1]/c[0])**(YR/len(c))-1)*100, dd*100, m/sd*math.sqrt(YR) if sd else 0
def go(cfg, a, b):
    s = {"cash": START, "startingCash": START, "positions": {}}; c = []; T = []; worst = 0
    for i in range(a, b):
        engine.mark_to_market(s, Q[i])
        if Q[i][bench]["ok"]: tr, _ = strength.run(s, cfg, Q[i], {}, D[i] + "T01:00:00Z", D[i]); T += tr
        nav = engine.nav_of(s); assert s["cash"] >= -1e-6; c.append(nav)
    return c, T
def row(name, cfg):
    o = []; T = []
    for a, b in ((start, mid), (mid, n)):
        c, t = go(cfg, a, b); T += t; o.append("%+6.1f %6.1f %5.2f" % stats(c))
    act = [t for t in T if t["bucket"] != "anchor"]; sells = [t for t in act if t["action"] == "sell"]; yrs = (n-start)/YR
    print(f"{name:42} | {o[0]} | {o[1]} | buys+sells/yr {len(act)/yrs:4.0f} fees/yr {sum(t['fee'] for t in T)/yrs:5.0f} win {100*sum(t['realizedPnL']>0 for t in sells)/max(1,len(sells)):3.0f}% stops {sum(t.get('exitReason')=='stop' for t in sells)}")
S = {**base, "strength": True, "anchor_normal": .6, "active_max": .35}
print(f"== {key} from {D[start]} | early: yr% worst sharpe | late (from {D[mid]})")
for nm, a, b in (("index, buy and hold", 1, 0),):
    print(f"{nm:42} | " + " | ".join("%+6.1f %6.1f %5.2f" % stats([Q[i][bench]['price'] for i in range(x, y) if Q[i][bench]['ok']]) for x, y in ((start, mid), (mid, n))))
row("60% index, rest cash", {**S, "active_max": 0.0})
if key == "crypto": sys.exit()
row("80% index, rest cash", {**S, "anchor_normal": .8, "active_max": 0.0})
row("NEW RULES 60/35", S); row("NEW RULES 80/15", {**S, "anchor_normal": .8, "active_max": .15})
row("60/35, no emergency stop", {**S, "stop_pct": 99})
print(f"-- practice versions: {len(practice.VERSIONS) - 1} compared with the control; with that many tries one can win by luck")
for v in practice.VERSIONS: row(v + ": " + practice.VERSIONS[v]["label"], practice.version_cfg(S, v))
