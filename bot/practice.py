"""Practice versions: pretend copies of the share rules that run beside the main bot, to learn which settings work.

- Each version changes exactly ONE setting of the main rules (VERSIONS below). They were chosen, with the reason
  written next to each, before any of them had been scored, and must not be changed while a test is running.
- They run as plain code after the main bot has finished and saved, on the prices it already fetched. No model call,
  no download, nothing posted. Same fees, slippage, index anchor and opening money, from the market's fresh start.
- They do not see the main bot's news hold-backs. That is a second difference from the main bot, so every version is
  compared first with "control": the main rules, unchanged, also without hold-backs.
- Shares only. Crypto holds Bitcoin only, so there is no setting to try.

It also logs every share the main bot held back on news, and how that share did afterwards.

The main bot never reads anything written here. Files: docs/data/practice-<market>.json and skipped-<market>.json.
tools/practice_score.py reads them. It can only suggest; a person decides.
"""
import copy
import os
import random
from datetime import date

from . import engine, splits, store, strength

MARKET_KEYS = ("us", "asx")

# The main rules when the test was set up. Written out here so a later change to the main bot cannot quietly change
# the control half-way through a test (a test fails if the two ever differ).
MAIN_SETTINGS = {"picks": 5, "keep": 10, "stop_pct": 25.0}

VERSIONS = {
    "control": {"label": "Same rules, no news hold-backs", "change": {},
                "why": "The like-for-like yardstick: the only thing a version changes against it is its one setting."},
    "picks-3": {"label": "Holds 3 shares", "change": {"picks": 3},
                "why": "If strength really carries on, the very strongest few should do best. The risk is one bad share hurting more."},
    "picks-8": {"label": "Holds 8 shares", "change": {"picks": 8},
                "why": "Spreads the same money wider, so one bad share hurts less. Costs more in minimum fees and dilutes the strongest."},
    "stop-20": {"label": "Emergency stop at 20%", "change": {"stop_pct": 20.0},
                "why": "Gets out of a falling share sooner. The risk is selling on an ordinary dip and missing the recovery."},
    "stop-35": {"label": "Emergency stop at 35%", "change": {"stop_pct": 35.0},
                "why": "Leaves almost everything to the monthly check, for the opposite reason: fewer sales on ordinary dips."},
    "keep-5": {"label": "Sells anything outside the top 5", "change": {"keep": 5},
               "why": "Always holds the current five strongest instead of waiting for a share to leave the top 10. Fresher picks, more trading costs."},
}

SKIPPED_CHECKS = (30, 90)  # days after a hold-back at which the share is compared with the index
MAX_ERRORS = 50


class PracticeError(Exception):
    pass


def practice_key(key):
    return f"practice-{key}"


def skipped_key(key):
    return f"skipped-{key}"


def settings_of(name):
    return {**MAIN_SETTINGS, **VERSIONS[name]["change"]}


def version_cfg(cfg, name):
    """A private copy of the market's cfg with one version's settings in it."""
    return {**copy.deepcopy(cfg), **settings_of(name)}


def step(state, cfg, prices, now_iso, date_local, feed_failed=False):
    """One session of one version: the main bot's own code with its own state and settings, and no hold-backs."""
    engine.mark_to_market(state, prices)
    if feed_failed:  # the main bot does not trade on a broken price feed either
        return []
    return strength.run(state, cfg, prices, {}, now_iso, date_local)[0]


def _slim(t):
    keep = ("date", "ticker", "action", "shares", "price", "refPrice", "fee", "bucket", "exitReason", "realizedPnL")
    return {k: t[k] for k in keep if k in t}


def _load(name):
    """The saved file, or None if there is none yet. A damaged file raises: it is never replaced by a fresh start."""
    return store.load(name) if os.path.exists(store.path(name)) else None


def _ok(prices, ticker):
    r = prices.get(ticker) or {}
    return r["price"] if r.get("ok") else None


def _new_test(s, prices):
    """The opening record, or None if the prices are too poor to start on."""
    cfg, state, today = s["cfg"], s["data"]["state"], s["date_local"]
    index = _ok(prices, cfg["benchmark"])
    if s["feed_failed"] or index is None or strength.ranked(cfg, prices) is None:
        return None
    cash = state["startingCash"]
    late = state["freshStart"] != today
    earlier = [h for h in s["data"]["nav_history"] if h["date"] < today]
    main_start = max(earlier, key=lambda h: h["date"])["nav"] if late and earlier else cash
    return {
        "about": "Practice versions of the share rules. Pretend money. They never affect the main bot. See bot/practice.py.",
        "start": today, "startedLate": late, "startingCash": cash, "mainStart": main_start, "indexStart": index,
        "versions": {n: {"label": v["label"], "why": v["why"], "settings": settings_of(n),
                         "state": {"cash": cash, "startingCash": cash, "positions": {}}, "trades": []} for n, v in VERSIONS.items()},
        "history": [], "errors": [],
    }


def update_versions(s):
    """Run every version for this session. Saved only if all of them finish, so they always stay in step."""
    key, today = s["cfg"]["key"], s["date_local"]
    prices = copy.deepcopy(s["prices"])
    data = _load(practice_key(key)) or _new_test(s, prices)
    if data is None:
        return
    saved = {n: v["settings"] for n, v in data["versions"].items()}
    if saved != {n: settings_of(n) for n in VERSIONS}:
        raise PracticeError("the versions were changed while a test was running")
    if data["history"] and data["history"][-1]["date"] > today:
        raise PracticeError("this session is older than the last one saved")
    if data["history"]:  # the index prices noted so far, if the index fund itself has split since
        ratio, _ = splits.ratio_since(prices.get(s["cfg"]["benchmark"]), s["cfg"], data["history"][-1]["date"])
        if ratio != 1:
            data["indexStart"] /= ratio
            for h in data["history"]:
                h["index"] /= ratio
    navs = {}
    for name, v in data["versions"].items():
        splits.rescale(v["state"], s["cfg"], prices, data["start"])
        done = step(v["state"], version_cfg(s["cfg"], name), prices, s["now_iso"], today, s["feed_failed"])
        v["trades"] += [_slim(t) for t in done]
        if v["state"]["cash"] < -0.01:
            raise PracticeError("a version spent more than it had")
        navs[name] = round(engine.nav_of(v["state"]), 2)
    index = _ok(prices, s["cfg"]["benchmark"]) or (data["history"][-1]["index"] if data["history"] else data["indexStart"])
    row = {"date": today, "index": index, "main": round(engine.nav_of(s["data"]["state"]), 2), "versions": navs}
    data["history"] = [h for h in data["history"] if h["date"] != today] + [row]
    store.save(practice_key(key), data)


def _days(a, b):
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def update_skipped(s):
    """Log shares the main bot held back on news, then how each did against the index after 30 and 90 days."""
    key, today, prices = s["cfg"]["key"], s["date_local"], s["prices"]
    plan = s["data"]["state"].get("strength") or {}
    data = _load(skipped_key(key))
    if data is None:
        if not plan.get("vetoes"):
            return
        data = {"about": "Shares the main bot held back on news, and how they did afterwards. Price changes only, no dividends.",
                "skipped": [], "errors": []}
    before = copy.deepcopy(data)
    known = {(e["month"], e["ticker"]) for e in data["skipped"]}
    for ticker, reason in (plan.get("vetoes") or {}).items():
        if (plan["month"], ticker) not in known:
            data["skipped"].append({"ticker": ticker, "month": plan["month"], "date": today, "reason": reason,
                                    "priceDate": None, "price": None, "index": None, "after": {}})
    index = _ok(prices, s["cfg"]["benchmark"])
    for e in data["skipped"]:
        price = _ok(prices, e["ticker"])
        if price is None or index is None:
            continue  # a halted share may have no price; it is filled in at the first session that has one
        if e["price"] is None:
            e.update(priceDate=today, price=price, index=index)
        for days in SKIPPED_CHECKS:
            if str(days) not in e["after"] and _days(e["priceDate"], today) >= days:
                was, index_was = (e[k] / splits.ratio_since(prices[t], s["cfg"], e["priceDate"])[0]
                                  for k, t in (("price", e["ticker"]), ("index", s["cfg"]["benchmark"])))
                share, market = (price / was - 1) * 100, (index / index_was - 1) * 100
                e["after"][str(days)] = {"date": today, "sharePct": round(share, 2), "indexPct": round(market, 2),
                                         "vsIndexPct": round(share - market, 2)}
    if data != before:
        store.save(skipped_key(key), data)


def _log_error(name, today, error):
    """Note a failure in the last good file. Only the error's type: this file is public."""
    data = _load(name)
    if data is not None:
        data["errors"] = (data["errors"] + [{"date": today, "error": type(error).__name__}])[-MAX_ERRORS:]
        store.save(name, data)


def after_session(s):
    """Called by core.run_practice once the main bot's results are saved. `s` is only read, never changed."""
    if s["cfg"]["key"] not in MARKET_KEYS or not s["cfg"].get("strength") or not s["data"]["state"].get("freshStart"):
        return
    dice = random.getstate()  # trade ids use random numbers; leave the main bot's sequence as it was
    try:
        for part, name in ((update_versions, practice_key), (update_skipped, skipped_key)):
            try:
                part(s)
            except Exception as e:  # noqa: BLE001 - practice must never disturb the main bot
                print(f"Practice versions: skipped this session ({type(e).__name__}). The main bot is not affected; nothing to do.")
                try:
                    _log_error(name(s["cfg"]["key"]), s["date_local"], e)
                except Exception:  # noqa: BLE001 - the file itself is damaged; tools/practice_score.py will say so
                    pass
    finally:
        random.setstate(dice)
