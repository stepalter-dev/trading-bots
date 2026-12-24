"""Score the practice versions (bot/practice.py) by rules fixed before any of them had been scored.

    python tools/practice_score.py

It only reads and prints. It never changes a setting, a data file or the main bot: a person decides.

A version may be SUGGESTED only if every one of these holds:
  1. today falls in a quarterly review week (24th to 31st of March, June, September or December), so nobody can
     keep looking until a lucky day comes along;
  2. it has run for at least MIN_DAYS;
  3. it has made at least MIN_TRADES share trades, and at least MIN_DIFFERENT trades differ from the control's
     (a version that traded the same as the control has shown nothing about its setting);
  4. after all costs it is ahead of the control, the main bot AND the index over the same days;
  5. no more than MAX_MISSED_DAYS of the main bot's days are missing from its record.
"""
import os
import sys
from collections import Counter
from datetime import date, datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bot import practice, store  # noqa: E402
from bot.markets import MARKETS  # noqa: E402

MIN_DAYS = 350        # about a year, so the first possible suggestion is the December 2027 review
MIN_TRADES = 20
MIN_DIFFERENT = 10
MAX_MISSED_DAYS = 5
REVIEW_MONTHS = (3, 6, 9, 12)


def is_review_week(day):
    return day.month in REVIEW_MONTHS and day.day >= 24


def share_trades(v):
    return Counter((t["date"][:10], t["ticker"], t["action"]) for t in v["trades"] if t["bucket"] != "anchor")


def worst_drop(values):
    peak, worst = values[0], 0.0
    for x in values:
        peak = max(peak, x)
        worst = min(worst, x / peak - 1)
    return worst * 100


def score(data, main_dates, today):
    """Results for one market since its practice versions started. main_dates: days the main bot has on record."""
    hist = data["history"]
    first, last = date.fromisoformat(data["start"]), hist[-1]
    days = (date.fromisoformat(last["date"]) - first).days
    have = {h["date"] for h in hist}
    missed = sorted(d for d in main_dates if d >= data["start"] and d not in have)
    main = (last["main"] / data["mainStart"] - 1) * 100
    index = (last["index"] / data["indexStart"] - 1) * 100
    cash = data["startingCash"]
    result = {n: (last["versions"][n] / cash - 1) * 100 for n in data["versions"]}
    base = share_trades(data["versions"]["control"])
    rows = []
    for name, v in data["versions"].items():
        mine = share_trades(v)
        trades, different = sum(mine.values()), sum((mine - base).values()) + sum((base - mine).values())
        why_not = []
        if name != "control":
            if not is_review_week(today):
                why_not.append("not a quarterly review week")
            if days < MIN_DAYS:
                why_not.append(f"only {days} of {MIN_DAYS} days")
            if trades < MIN_TRADES:
                why_not.append(f"only {trades} of {MIN_TRADES} trades")
            if different < MIN_DIFFERENT:
                why_not.append(f"only {different} of {MIN_DIFFERENT} trades differ from the control")
            behind = [w for w, x in (("control", result["control"]), ("main bot", main), ("index", index)) if result[name] <= x]
            if behind:
                why_not.append("not ahead of the " + ", ".join(behind))
            if len(missed) > MAX_MISSED_DAYS:
                why_not.append(f"{len(missed)} days missing from its record")
        rows.append({"name": name, "label": v["label"], "return": result[name], "worst": worst_drop([cash] + [h["versions"][name] for h in hist]),
                     "trades": trades, "different": different, "fees": sum(t["fee"] for t in v["trades"]), "whyNot": why_not,
                     "suggest": name != "control" and not why_not})
    return {"from": data["start"], "to": last["date"], "days": days, "main": main, "index": index, "missed": missed,
            "late": data["startedLate"], "errors": len(data["errors"]), "rows": rows}


def report(key, r):
    out = [f"== {MARKETS[key]['label']}: {r['from']} to {r['to']} ({r['days']} days), after all costs",
           f"   {'index':42} {r['index']:+7.2f}%", f"   {'main bot':42} {r['main']:+7.2f}%"]
    for x in r["rows"]:
        out.append(f"   {x['name'] + ': ' + x['label']:42} {x['return']:+7.2f}%  worst drop {x['worst']:6.2f}%  "
                   f"{x['trades']:3} trades ({x['different']} differ)  fees {x['fees']:,.2f}")
        if x["name"] != "control":
            out.append("        " + ("MAY BE SUGGESTED: every rule is met. A person decides." if x["suggest"] else "No suggestion: " + "; ".join(x["whyNot"]) + "."))
    if r["late"]:
        out.append("   Note: these started after the main bot's fresh start. The main bot is measured from the same day, but it had already paid for its shares.")
    if r["missed"] or r["errors"]:
        out.append(f"   Note: {len(r['missed'])} day(s) missing and {r['errors']} error(s) recorded.")
    return out


def skipped_report(key, data):
    out = [f"== {MARKETS[key]['label']}: shares the main bot held back on news ({len(data['skipped'])} so far)"]
    for e in data["skipped"]:
        parts = []
        for days in practice.SKIPPED_CHECKS:
            a = e["after"].get(str(days))
            parts.append(f"{days} days: share {a['sharePct']:+.1f}%, index {a['indexPct']:+.1f}%" if a else f"{days} days: not known yet")
        out.append(f"   {e['date']} {e['ticker']}: " + "; ".join(parts) + f" | {e['reason'][:100]}")
    for days in practice.SKIPPED_CHECKS:
        done = [e["after"][str(days)] for e in data["skipped"] if str(days) in e["after"]]
        if done:
            worse = sum(a["vsIndexPct"] < 0 for a in done)
            out.append(f"   After {days} days: {worse} of {len(done)} did worse than the index, so holding them back helped; average {sum(a['vsIndexPct'] for a in done) / len(done):+.1f}% against it.")
    out.append("   Price changes only: no dividends, and a share split would show up as a false fall. A handful of cases proves nothing either way.")
    return out


def luck_note(per_market, markets):
    return [f"READ THIS FIRST: {per_market} versions per market were compared, {per_market * markets} in all.",
            "With that many tries, one can come out on top by luck alone, even if none of these settings matters.",
            "Being ahead is a reason to look closer, not proof. This tool changes nothing: a person decides."]


def main(today=None):
    today = today or datetime.now(timezone.utc).date()
    out = luck_note(len(practice.VERSIONS) - 1, len(practice.MARKET_KEYS))
    for key in practice.MARKET_KEYS:
        out.append("")
        for name, show in ((practice.practice_key(key), lambda d: report(key, score(d, [h["date"] for h in store.load(key)["nav_history"]], today))),
                           (practice.skipped_key(key), lambda d: skipped_report(key, d))):
            if not os.path.exists(store.path(name)):
                out.append(f"== {MARKETS[key]['label']}: no {name}.json yet")
                continue
            try:
                out += show(store.load(name))
            except (ValueError, KeyError, IndexError, TypeError) as e:
                out.append(f"== {MARKETS[key]['label']}: {name}.json cannot be read ({type(e).__name__}); it needs a person to look at it")
    print("\n".join(out))


if __name__ == "__main__":
    main()
