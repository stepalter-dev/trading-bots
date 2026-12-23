"""Replay the real strength.run() day by day on up to 10 years of daily closes."""
import sys, os, math
from datetime import date
from concurrent.futures import ThreadPoolExecutor
R = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, R); sys.dont_write_bytecode = True
from tools.backtest import history
from bot import engine, strength
from bot.markets import MARKETS, universe
key = sys.argv[1]; base = MARKETS[key]; bench = base["benchmark"]; names = list(dict.fromkeys(universe(base) + [bench]))
with ThreadPoolExecutor(6) as p: raw = dict(p.map(history, names))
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
start = YR + 5; mid = (start + n) // 2; START = {"us": 6577.0, "asx": 10271.0, "crypto": 5139.0}[key]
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
    print(f"{name:34} | {o[0]} | {o[1]} | buys+sells/yr {len(act)/yrs:4.0f} fees/yr {sum(t['fee'] for t in T)/yrs:5.0f} win {100*sum(t['realizedPnL']>0 for t in sells)/max(1,len(sells)):3.0f}% stops {sum(t.get('exitReason')=='stop' for t in sells)}")
S = {**base, "strength": True, "anchor_normal": .6, "active_max": .35}
print(f"== {key} from {D[start]} | early: yr% worst sharpe | late (from {D[mid]})")
for nm, a, b in (("index, buy and hold", 1, 0),):
    print(f"{nm:34} | " + " | ".join("%+6.1f %6.1f %5.2f" % stats([Q[i][bench]['price'] for i in range(x, y) if Q[i][bench]['ok']]) for x, y in ((start, mid), (mid, n))))
row("60% index, rest cash", {**S, "active_max": 0.0})
if key == "crypto": sys.exit()
row("80% index, rest cash", {**S, "anchor_normal": .8, "active_max": 0.0})
row("NEW RULES 60/35", S); row("NEW RULES 80/15", {**S, "anchor_normal": .8, "active_max": .15})
strength.KEEP = 5; row("60/35, sell outside top 5", S); strength.KEEP = 10
strength.STOP_PCT = 99; row("60/35, no emergency stop", S)
