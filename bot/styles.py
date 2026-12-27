"""Three styles side by side: the main bot, a day trader and an extremely cautious bot. Pretend money only.

- The day trader takes the most risk it can without borrowing. Every session it puts all its money into the PICKS names
  that have risen most today, selling whatever is no longer on that list. Shares are all sold at the last session of
  the day. Crypto never closes, so there it just keeps swapping. No stops, no index fund, no cash kept back.
- The cautious bot holds no single shares or small coins. It keeps a small part in the market's own index fund (Bitcoin
  for crypto), less while that is below its 200-day average, and the rest in cash.
- Both are plain code that runs after the main bot has saved, on the prices it already fetched, with the same fees and
  slippage. No model call, no download, nothing posted. The main bot never reads anything written here.

They were asked for by a person as a comparison, not picked because they tested well. File: docs/data/styles-<market>.json.
"""
import copy
import os
import random

from . import engine, splits, store
from .markets import bucket_of, universe

PICKS = 5             # names the day trader holds at once
WIPED_OUT = 0.05      # it stops for good below this share of its opening money
KEEP_TRADES = 60      # the page shows recent trades; totals are counted separately, so the file stays small
MAX_ERRORS = 50

# share of the money in the index fund: normally, and while the fund is below its 200-day average
CAUTIOUS = {"us": (0.40, 0.10), "asx": (0.40, 0.10), "crypto": (0.15, 0.0)}

# "money" is each style's opening money as a part of the main bot's A$10,000: the day trader gets A$3,000 (its owner's choice)
STYLES = {
    "daytrader": {"label": "Aggressive day trader", "money": 0.3, "about": "All in on today's five biggest risers, swapped every session."},
    "cautious": {"label": "Extremely cautious", "money": 1.0, "about": "A little in the index fund, less when it is falling. The rest stays in cash."},
}


def styles_key(key):
    return f"styles-{key}"


def _ok(prices, ticker):
    r = prices.get(ticker) or {}
    return r["price"] if r.get("ok") else None


def risers(cfg, prices):
    """Everything with a price and a move for today, biggest riser first. The index fund itself is not a pick for shares."""
    names = [t for t in universe(cfg) if (t != cfg["benchmark"] or cfg["key"] == "crypto") and _ok(prices, t) and prices[t].get("chg") is not None]
    return sorted(names, key=lambda t: (-prices[t]["chg"], t))


def _units(cfg, budget, fill):
    units = engine.round_units(cfg, budget / fill)
    while units > 0 and units * fill + engine.fee_of(cfg, units, fill) > budget:
        units = units - 1 if cfg["whole_units"] else engine.round_units(cfg, units * 0.999)
    return max(units, 0)


def _buy(state, cfg, ticker, price, budget, now_iso, today):
    fill = engine.fill_price(cfg, price, "buy")
    units = _units(cfg, budget, fill)
    if units <= 0:
        return None
    fee = engine.fee_of(cfg, units, fill)
    cost = units * fill + fee
    state["cash"] -= cost
    bucket = bucket_of(cfg, ticker)
    state["positions"][ticker] = {"shares": units, "avgCost": cost / units, "lastPrice": price, "bucket": bucket, "openedDate": today}
    return {"ticker": ticker, "action": "buy", "shares": units, "price": round(fill, 6), "refPrice": price, "fee": fee, "date": now_iso, "bucket": bucket}


def daytrade(state, cfg, prices, now_iso, today, is_last):
    """One session: sell what is not among today's top risers (everything at a share market's last session), then go all in."""
    trades = []
    closing = is_last and cfg["stock_hours"]
    order = [] if closing or state.get("wipedOut") else risers(cfg, prices)
    if engine.nav_of(state) < WIPED_OUT * state["startingCash"]:
        state["wipedOut"], order = state.get("wipedOut") or today, []
    # a share too dear for one part of the money is passed over for the next riser
    part = engine.nav_of(state) / PICKS
    affordable = [t for t in order if t in state["positions"] or _units(cfg, part, engine.fill_price(cfg, prices[t]["price"], "buy")) > 0]
    want = affordable[:PICKS]
    for t in list(state["positions"]):
        price = _ok(prices, t)
        if t not in want and price:  # no price today: it waits for the next session
            tr = engine._sell(state, cfg, t, state["positions"][t]["shares"], price, now_iso, today, "", None)
            if tr:
                trades.append(tr)
    new = [t for t in want if t not in state["positions"]][:max(0, PICKS - len(state["positions"]))]
    for i, t in enumerate(new):
        tr = _buy(state, cfg, t, prices[t]["price"], state["cash"] / (len(new) - i), now_iso, today)
        if tr:
            trades.append(tr)
    return trades


def cautious(state, cfg, prices, now_iso, today, is_last):
    normal, falling = CAUTIOUS[cfg["key"]]
    return engine.rebalance_anchor(state, {**cfg, "anchor_normal": normal, "anchor_downtrend": falling}, prices, now_iso, today)[0]


RULES = {"daytrader": daytrade, "cautious": cautious}


def _cost_of(t):
    """Fee plus slippage of one trade."""
    return t["fee"] + abs(t["price"] - t["refPrice"]) * t["shares"]


def _new(s, prices):
    cfg, state, today = s["cfg"], s["data"]["state"], s["date_local"]
    index = _ok(prices, cfg["benchmark"])
    if s["feed_failed"] or index is None:
        return None
    cash = state["startingCash"]
    earlier = [h for h in s["data"]["nav_history"] if h["date"] < today]
    late = state["freshStart"] != today and earlier
    return {
        "about": "Pretend money. Two extra bots that run beside the main one. See bot/styles.py.",
        "start": today, "startingCash": cash, "mainStart": max(earlier, key=lambda h: h["date"])["nav"] if late else cash, "indexStart": index,
        "styles": {n: {**v, "state": {"cash": round(cash * v["money"], 2), "startingCash": round(cash * v["money"], 2), "positions": {}},
                       "totals": {"trades": 0, "sells": 0, "wins": 0, "costs": 0.0}, "trades": []} for n, v in STYLES.items()},
        "history": [], "errors": [],
    }


def update(s):
    """Run both styles for this session. Saved only if both finish."""
    cfg, today, now_iso = s["cfg"], s["date_local"], s["now_iso"]
    prices, name = copy.deepcopy(s["prices"]), styles_key(cfg["key"])
    data = store.load(name) if os.path.exists(store.path(name)) else _new(s, prices)
    if data is None or data.get("lastUpdated", "") >= now_iso:
        return
    bench = cfg["benchmark"]
    if data["history"]:  # the index prices noted so far, if the index fund itself has split since
        ratio, _ = splits.ratio_since(prices.get(bench), cfg, data["history"][-1]["date"])
        if ratio != 1:
            data["indexStart"] /= ratio
            for h in data["history"]:
                h["index"] /= ratio
    row = {"date": today, "index": _ok(prices, bench) or (data["history"][-1]["index"] if data["history"] else data["indexStart"]),
           "main": round(engine.nav_of(s["data"]["state"]), 2)}
    for n, style in data["styles"].items():
        state = style["state"]
        splits.rescale(state, cfg, prices, data["start"])
        engine.mark_to_market(state, prices)
        done = [] if s["feed_failed"] else RULES[n](state, cfg, prices, now_iso, today, s["is_last"])
        if state["cash"] < -0.01:
            raise ValueError("a style spent more than it had")
        tot = style["totals"]
        tot["trades"] += len(done)
        tot["costs"] = round(tot["costs"] + sum(_cost_of(t) for t in done), 2)
        sells = [t for t in done if t["action"] == "sell"]
        tot["sells"] += len(sells)
        tot["wins"] += sum(t["realizedPnL"] > 0 for t in sells)
        keep = ("date", "ticker", "action", "shares", "price", "fee", "realizedPnL")
        style["trades"] = (style["trades"] + [{k: t[k] for k in keep if k in t} for t in done])[-KEEP_TRADES:]
        row[n] = round(engine.nav_of(state), 2)
    data["history"] = [h for h in data["history"] if h["date"] != today] + [row]
    data["lastUpdated"] = now_iso
    store.save(name, data)


def after_session(s):
    """Called by core.run_practice once the main bot's results are saved. `s` is only read, never changed."""
    if s["cfg"]["key"] not in CAUTIOUS or not s["cfg"].get("strength") or not s["data"]["state"].get("freshStart"):
        return
    dice = random.getstate()  # trade ids use random numbers; leave the main bot's sequence as it was
    try:
        update(s)
    except Exception as e:  # noqa: BLE001 - these must never disturb the main bot
        print(f"Extra styles: skipped this session ({type(e).__name__}). The main bot is not affected; nothing to do.")
        try:
            name = styles_key(s["cfg"]["key"])
            if os.path.exists(store.path(name)):
                data = store.load(name)
                data["errors"] = (data["errors"] + [{"date": s["date_local"], "error": type(e).__name__}])[-MAX_ERRORS:]
                store.save(name, data)
        except Exception:  # noqa: BLE001 - the file itself is damaged; leave it for a person
            pass
    finally:
        random.setstate(dice)
