"""Three styles side by side: the main bot, a day trader and an extremely cautious bot. Pretend money only.

- The day trader takes the most risk it can without borrowing: always all in, no stops, no index fund, no cash kept back.
  What it buys, how many bets it makes and how often it swaps is learned (bot/daytrader.py). Shares are all sold at the
  last session of the day. Crypto never closes, so there it carries on through the night.
- When the day trader reaches A$10,000, everything above its A$3,000 opening money goes into its winnings fund, which is
  never traded, and it starts again with A$3,000.
- The cautious bot holds no single shares or small coins. It keeps a small part in the market's own index fund (Bitcoin
  for crypto), less while that is below its 200-day average, and the rest in cash.
- Both are plain code that runs after the main bot has saved, on the prices it already fetched, with the same fees and
  slippage. No model call, no download, nothing posted. The main bot never reads anything written here.

They were asked for by a person as a comparison, not picked because they tested well. File: docs/data/styles-<market>.json.
"""
import copy
import os
import random

from . import daytrader, engine, splits, store
from .markets import bucket_of

WIPED_OUT = 0.05      # it stops for good below this share of its opening money
KEEP_TRADES = 60      # the page shows recent trades; totals are counted separately, so the file stays small
MAX_ERRORS = 50

# share of the money in the index fund: normally, and while the fund is below its 200-day average
CAUTIOUS = {"us": (0.40, 0.10), "asx": (0.40, 0.10), "crypto": (0.15, 0.0)}

# "money" is each style's opening money as a part of the main bot's A$10,000: the day trader gets A$3,000 (its owner's choice)
STYLES = {
    "daytrader": {"label": "Aggressive day trader", "money": 0.3, "about": "All in every session, on whichever of its ideas has been working best."},
    "cautious": {"label": "Extremely cautious", "money": 1.0, "about": "A little in the index fund, less when it is falling. The rest stays in cash."},
}


def styles_key(key):
    return f"styles-{key}"


def _ok(prices, ticker):
    r = prices.get(ticker) or {}
    return r["price"] if r.get("ok") else None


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


def bank_winnings(state, cfg, prices, goal, now_iso, today):
    """At the goal: sell everything, put all but the opening money in the winnings fund, and start again."""
    if engine.nav_of(state) < goal or any(not _ok(prices, t) for t in state["positions"]):
        return []
    sold = [engine._sell(state, cfg, t, p["shares"], _ok(prices, t), now_iso, today, "", None) for t, p in list(state["positions"].items())]
    amount = round(state["cash"] - state["startingCash"], 2)
    state["cash"] -= amount
    state["fund"] = round(state.get("fund", 0.0) + amount, 2)
    state["banked"] = state.get("banked", []) + [{"date": today, "amount": amount}]
    return sold


def daytrade(state, cfg, prices, now_iso, today, is_last, goal=float("inf")):
    """One session: learn from what happened, then hold exactly what the chosen idea says, with all the money."""
    brain = state.setdefault("brain", daytrader.new_brain(cfg["key"]))
    trades = bank_winnings(state, cfg, prices, goal, now_iso, today)
    if engine.nav_of(state) < WIPED_OUT * state["startingCash"]:
        state["wipedOut"] = state.get("wipedOut") or today
    want = daytrader.think(brain, cfg, prices, today, is_last,
                           state["startingCash"] if state.get("wipedOut") else max(engine.nav_of(state), daytrader.LEAST * state["startingCash"]))
    if state.get("wipedOut"):  # it keeps learning on paper, but has no money left to trade
        want = []
    bets = daytrader.parts(brain["using"])[1]
    for t in list(state["positions"]):
        price = _ok(prices, t)
        if t not in want and price:  # no price today: it waits for the next session
            tr = engine._sell(state, cfg, t, state["positions"][t]["shares"], price, now_iso, today, "", None)
            if tr:
                trades.append(tr)
    new = [t for t in want if t not in state["positions"] and _ok(prices, t)][:max(0, bets - len(state["positions"]))]
    for i, t in enumerate(new):
        tr = _buy(state, cfg, t, prices[t]["price"], state["cash"] / (len(new) - i), now_iso, today)
        if tr:
            trades.append(tr)
    return trades


def cautious(state, cfg, prices, now_iso, today, is_last, goal=None):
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
        done = [] if s["feed_failed"] else RULES[n](state, cfg, prices, now_iso, today, s["is_last"], data["startingCash"])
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
        row[n] = round(engine.nav_of(state) + state.get("fund", 0.0), 2)
        if "brain" in state:
            style["learned"] = daytrader.summary(state["brain"])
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
