"""Share splits and consolidations: rescale what is stored per share, once, so that a holding keeps its value.

A 2-for-1 split doubles the shares and halves the price. Without this the bot would see a 50% loss and sell.

- Only a split that the price source lists counts (bot/prices.py). A price drop on its own is never taken for one.
- It is applied to whatever was bought before the split day. The day is then noted on the holding ("splitDate"),
  so later sessions leave it alone. After missed days, every split since then is applied together.
- Timing: a listed split is used only with a price from a trade on or after the split day. While the last trade is
  older, bot/prices.py treats the share as having no price, so nothing is sold or rescaled until it trades again.
- Shares only. Crypto is left alone.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

# A consolidation milder than 1-for-2 is how ASX companies hand cash back (Suncorp 2025: 0.8511 new shares for each old
# one, plus cash). The price stays about the same, so rescaling would show a loss that nobody had. Those are left alone.
MILDEST_CONSOLIDATION = 0.5


def ratio_since(quote, cfg, day):
    """(new shares per old share, day of the latest split) over all splits after `day`; (1.0, None) if there are none."""
    ratio, last = 1.0, None
    for when, new_per_old in (quote or {}).get("splits") or []:
        split_day = datetime.fromtimestamp(when, ZoneInfo(cfg["tz"])).strftime("%Y-%m-%d")
        if cfg["stock_hours"] and day and split_day > day[:10] and (new_per_old > 1 or new_per_old <= MILDEST_CONSOLIDATION):
            ratio, last = ratio * new_per_old, split_day
    return ratio, last


def rescale(state, cfg, prices, anchor_from):
    """Apply new splits to the positions and the index anchor (held since `anchor_from`). Returns notes."""
    held = [(t, p, p.get("openedDate")) for t, p in state["positions"].items()]
    if state.get("anchor"):
        held.append((state["anchor"]["ticker"], state["anchor"], anchor_from))
    notes = []
    for ticker, h, opened in held:
        ratio, day = ratio_since(prices.get(ticker), cfg, h.get("splitDate") or opened)
        if not day:
            continue
        old = h["shares"]
        h["shares"] = round(old * ratio, 8)
        for k in ("avgCost", "lastPrice"):
            if h.get(k):
                h[k] /= ratio
        plan = h.get("plan") or {}
        for k in ("stop", "target", "entryRef"):
            if plan.get(k):
                plan[k] = round(plan[k] / ratio, 6)
        h["splitDate"] = day
        kind = f"split {ratio:g} for 1" if ratio > 1 else f"consolidated 1 for {1 / ratio:g}"
        notes.append(f"{ticker} {kind}: {old:g} became {h['shares']:g}, same value.")
    return notes
