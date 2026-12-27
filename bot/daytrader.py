"""How the aggressive day trader learns. Plain code: no model call, no download.

It knows 36 ways to trade ("books"): six ideas about what to buy, each with 1, 3 or 5 bets at once, each either swapped
every session or held to the end of the day. After every session ALL of them are scored on what they would have made,
trading costs included, so it learns from the trades it did not make as well as the ones it did.

Each day's result is mixed into a running score that slowly forgets (half of it after MEMORY_DAYS). At the first session
of a day the trader takes the book with the best score, and it always trades: it was asked to take the most risk, so it
does not sit out. The opening scores come from about two years of past hourly prices (tools/daytrader_history.py).
"""
import json
import os

from . import engine, splits
from .markets import universe

IDEAS = {
    "up-today": "today's biggest risers",
    "down-today": "today's biggest fallers",
    "up-hours": "whatever jumped most in the last few hours",
    "down-hours": "whatever dropped most in the last few hours",
    "up-week": "this week's biggest risers",
    "down-week": "this week's biggest fallers",
}
BETS = (1, 3, 5)
PACES = ("swap", "hold")
BOOKS = [f"{i}/{n}/{p}" for i in IDEAS for n in BETS for p in PACES]
MEMORY_DAYS = 60
KEEP = 0.5 ** (1 / MEMORY_DAYS)
LEAST = 0.4            # ideas are judged as if at least this much of the opening money were left: with less, hardly any
                       # share is affordable, and buying nothing would look like the best idea of all
ROOM = 0.97            # a name must fit in its part of the money, with a little left for costs
KEEP_DIARY = 40
START_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "daytrader_start.json")


def parts(book):
    idea, bets, pace = book.split("/")
    return idea, int(bets), pace


def describe(book):
    idea, bets, pace = parts(book)
    how = "everything on one" if bets == 1 else f"split over {bets}"
    return f"{IDEAS[idea]}, {how}, " + ("swapped every session" if pace == "swap" else "held to the end of the day")


def new_brain(key, path=None):
    """A fresh brain with the scores learned from past prices, or a blank one if there are none."""
    try:
        with open(path or START_PATH, encoding="utf-8") as f:
            start = json.load(f)[key]
        scores = {b: float(start["scores"][b]) for b in BOOKS}
        days, learned = int(start["days"]), int(start["learnedFrom"])
    except (OSError, ValueError, KeyError, TypeError):
        scores, days, learned = {b: 0.0 for b in BOOKS}, 0, 0
    return {"scores": scores, "days": days, "learnedFrom": learned, "pastDays": days, "using": None, "today": {}, "held": {}, "last": {},
            "day": None, "diary": []}


def _ok(prices, t):
    r = prices.get(t) or {}
    return r["price"] if r.get("ok") else None


def _side_cost(cfg, part, price):
    """Cost of one buy or one sell of `part` money, as a share of it."""
    return engine.costs_of(cfg)["slip_bps"] / 10000 + engine.fee_of(cfg, part / price, price) / part


def _rankings(cfg, prices, last):
    names = [t for t in universe(cfg) if (t != cfg["benchmark"] or cfg["key"] == "crypto") and _ok(prices, t)]
    move = {
        "today": {t: prices[t]["chg"] for t in names if prices[t].get("chg") is not None},
        "hours": {t: prices[t]["price"] / last[t] - 1 for t in names if last.get(t)},
        "week": {t: prices[t]["chg5"] for t in names if prices[t].get("chg5") is not None},
    }
    out = {}
    for idea in IDEAS:
        way, span = idea.split("-")
        out[idea] = sorted(move[span], key=lambda t: ((-1 if way == "up" else 1) * move[span][t], t))
    return out


def think(brain, cfg, prices, today, is_last, money):
    """Score every book on what happened since last session, choose today's book if the day is new, and return the names
    the trader should now hold (none at a share market's last session)."""
    if brain["day"]:  # prices noted before a share split are put on today's footing
        for t in list(brain["last"]):
            ratio, _ = splits.ratio_since(prices.get(t), cfg, brain["day"])
            if ratio != 1:
                for noted in [brain["last"], *brain["held"].values()]:
                    if t in noted:
                        noted[t] /= ratio
    for b in BOOKS:
        held = brain["held"].get(b) or {}
        moved = sum((_ok(prices, t) or p) / p - 1 for t, p in held.items()) / max(1, len(held))
        brain["today"][b] = brain["today"].get(b, 0.0) + moved
    new_day = brain["day"] != today
    if new_day:
        if brain["day"]:
            _close_day(brain)
        brain["today"] = {b: 0.0 for b in BOOKS}
        best = max(BOOKS, key=lambda b: brain["scores"][b])
        if best != brain["using"]:
            if brain["using"]:
                brain["diary"].append({"date": today, "kind": "switch", "from": brain["using"], "to": best})
            brain["using"] = best
    ranks, closing = _rankings(cfg, prices, brain["last"]), is_last and cfg["stock_hours"]
    for b in BOOKS:
        idea, bets, pace = parts(b)
        held = brain["held"].get(b) or {}
        if closing:
            want = []
        elif pace == "hold" and held and not new_day:
            want = list(held)
        else:
            want = [t for t in ranks[idea] if not cfg["whole_units"] or prices[t]["price"] <= money / bets * ROOM][:bets]
        for before, after in ((held, want), (want, held)):  # sells, then buys; all the money is in play, however many names
            n = max(1, len(before))
            brain["today"][b] -= sum(_side_cost(cfg, money / n, _ok(prices, t) or held.get(t)) for t in before if t not in after) / n
        brain["learnedFrom"] += len(set(held) - set(want))
        brain["held"][b] = {t: _ok(prices, t) or held[t] for t in want}
    brain["last"].update({t: _ok(prices, t) for t in universe(cfg) if _ok(prices, t)})
    brain["day"], brain["diary"] = today, brain["diary"][-KEEP_DIARY:]
    return list(brain["held"][brain["using"]])


def _close_day(brain):
    """Mix a finished day into the scores and write down what it taught."""
    done, used = brain["today"], brain["using"]
    for b in BOOKS:
        brain["scores"][b] = KEEP * brain["scores"][b] + (1 - KEEP) * done[b]
    brain["days"] += 1
    best = max(BOOKS, key=lambda b: done[b])
    brain["diary"].append({"date": brain["day"], "kind": "day", "used": used, "usedPct": round(done[used] * 100, 2),
                           "best": best, "bestPct": round(done[best] * 100, 2)})


def summary(brain):
    """What the dashboard shows, in words, so the page needs no copy of the books."""
    order = sorted(BOOKS, key=lambda b: -brain["scores"][b])
    pct = lambda b: round(brain["scores"][b] * 100, 2)  # noqa: E731
    say = lambda e: ({"date": e["date"], "kind": "switch", "text": f"Changed its mind. Now buying {describe(e['to'])}."} if e["kind"] == "switch" else  # noqa: E731
                     {"date": e["date"], "kind": "day", "usedPct": e["usedPct"], "bestPct": e["bestPct"], "text": f"Best idea that day: {describe(e['best'])}."})
    ideas = []
    for i, words in IDEAS.items():
        top = max((b for b in BOOKS if b.startswith(i + "/")), key=lambda b: brain["scores"][b])
        ideas.append({"idea": words, "pct": pct(top), "using": brain["using"] is not None and parts(brain["using"])[0] == i})
    return {"now": describe(brain["using"]) if brain["using"] else None, "nowPct": pct(brain["using"]) if brain["using"] else None,
            "worst": describe(order[-1]), "worstPct": pct(order[-1]), "ideas": sorted(ideas, key=lambda x: (-x["pct"], not x["using"])),
            "days": brain["days"], "pastDays": brain["pastDays"], "learnedFrom": brain["learnedFrom"], "diary": [say(e) for e in brain["diary"][-12:]]}
