"""Share splits and consolidations must not look like losses or gains, and real crashes must still sell."""
import copy
import json
import sys
from datetime import date, datetime, timezone

import pytest
import test_practice as desk_tools
from test_practice import desk, run_days  # noqa: F401 - desk is a fixture

from bot import edge, engine, practice, prices as pricing, splits, store
from bot.markets import MARKETS

HELD = {"us": ["AAPL", "NFLX", "KO"], "asx": ["PME.AX", "CBA.AX", "BHP.AX"]}  # flat prices, so any change in value is false
INDEX = {"us": "SPY", "asx": "STW.AX"}
SPLIT_DAY = date(2027, 1, 13)


def opens(key, day):
    """Unix time of that day's market open, which is how Yahoo dates a split."""
    return datetime(day.year, day.month, day.day, 14 if key == "us" else 0, 30, tzinfo=timezone.utc).timestamp()


def flat_feed(key, events=(), listed_from=None, crash=None):
    """Prices that never move except for `events` [(ticker, day, new shares per old share)] and `crash` (ticker, day, factor)."""
    def feed(day, broken=False):
        def quotes(tickers):
            out = {}
            for t in tickers:
                price = 100.0
                for name, when, ratio in events:
                    if name == t and day >= when:
                        price /= ratio
                if crash and crash[0] == t and day >= crash[1]:
                    price *= crash[2]
                up = t in HELD[key]
                out[t] = {"ok": not broken, "price": price, "ma200": price * (0.9 if up else 1.1), "above_ma200": up, "mom12_1": 50.0 if up else -5.0,
                          "splits": [[opens(key, when), ratio] for name, when, ratio in events if name == t and day >= (listed_from or when)]}
            return out
        return quotes
    return feed


@pytest.fixture
def trade(desk, monkeypatch, capsys):  # noqa: F811
    """Runs real sessions on flat prices and returns (the main file, the practice file, the skipped file)."""
    def go(key="us", name="a", days=30, **kw):
        extra = {k: kw.pop(k) for k in ("every", "decide", "broken_on") if k in kw}
        folder, posts = desk(name)
        monkeypatch.setattr(desk_tools, "feed", flat_feed(key, **kw))
        run_days(key, folder, monkeypatch, capsys, days=days, **extra)
        return [json.loads(p.read_text()) if (p := folder / f"{n}.json").exists() else None for n in (key, f"practice-{key}", f"skipped-{key}")]
    return go


def navs(main):
    return [h["nav"] for h in main["nav_history"]]


def after_buying(main):
    return [h["nav"] for h in main["nav_history"] if h["date"] >= "2027-01-08"]


# --- whole sessions ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key,ratio", [("us", 2.0), ("us", 0.1), ("us", 10.0), ("asx", 2.0), ("asx", 0.1)])
def test_a_split_changes_the_shares_and_not_the_value(trade, key, ratio):
    t = HELD[key][0]
    main, prac, _ = trade(key, events=[(t, SPLIT_DAY, ratio)])
    plain, plain_prac, _ = trade(key, "b")
    states = [(main["state"], plain["state"])] + [(prac["versions"][v]["state"], plain_prac["versions"][v]["state"]) for v in practice.VERSIONS]
    for got, want in states:
        p, q = got["positions"][t], want["positions"][t]
        assert p["shares"] == pytest.approx(q["shares"] * ratio)
        assert p["avgCost"] == pytest.approx(q["avgCost"] / ratio) and p["plan"]["stop"] == pytest.approx(q["plan"]["stop"] / ratio)
        assert p["lastPrice"] == pytest.approx(100 / ratio) and p["splitDate"] == "2027-01-13" and p["openedDate"] == q["openedDate"]
    assert navs(main) == navs(plain)
    assert [h["versions"] for h in prac["history"]] == [h["versions"] for h in plain_prac["history"]]
    assert len(main["trades"]) == len(plain["trades"]) and not any(x.get("exitReason") == "stop" for x in main["trades"])


def test_a_real_crash_still_sells(trade):
    main, prac, _ = trade(crash=("AAPL", SPLIT_DAY, 0.5))
    for state, trades in [(main["state"], main["trades"])] + [(v["state"], v["trades"]) for v in prac["versions"].values()]:
        assert "AAPL" not in state["positions"]
        assert [x["date"][:10] for x in trades if x.get("exitReason") == "stop"] == ["2027-01-13"]


def test_a_crash_after_a_split_still_sells(trade):
    main, _, _ = trade(events=[("AAPL", SPLIT_DAY, 2.0)], crash=("AAPL", date(2027, 1, 20), 0.5))
    assert [x["date"][:10] for x in main["trades"] if x.get("exitReason") == "stop"] == ["2027-01-20"]


def test_missed_days_and_two_splits_in_the_gap(trade):
    events = [("AAPL", SPLIT_DAY, 2.0), ("AAPL", date(2027, 1, 18), 5.0)]
    main, prac, _ = trade(events=events, every=14, days=43)  # sessions on 28 Dec, 11 Jan, 25 Jan and 8 Feb only
    assert [h["date"] for h in main["nav_history"]] == ["2026-12-28", "2027-01-11", "2027-01-25", "2027-02-08"]
    p = main["state"]["positions"]["AAPL"]
    assert p["shares"] % 10 == 0 and p["lastPrice"] == 10 and p["plan"]["stop"] == 7.5 and p["splitDate"] == "2027-01-18"
    assert navs(main)[1] == navs(main)[2] == navs(main)[3] and "AAPL" in prac["versions"]["stop-20"]["state"]["positions"]


def test_a_split_is_applied_once_however_often_sessions_run(trade, desk, monkeypatch, capsys):  # noqa: F811
    main, prac, _ = trade(events=[("AAPL", SPLIT_DAY, 2.0)], days=17)  # ends on the split day
    folder = desk_folder(store.DATA_DIR)
    for start in (SPLIT_DAY, SPLIT_DAY, date(2027, 1, 14)):
        run_days("us", folder, monkeypatch, capsys, days=1, start=start)
    again, prac2 = json.loads((folder / "us.json").read_text()), json.loads((folder / "practice-us.json").read_text())
    assert again["state"]["positions"] == main["state"]["positions"] and again["trades"] == main["trades"]
    assert prac2["versions"]["control"]["state"]["positions"] == prac["versions"]["control"]["state"]["positions"]
    assert "AAPL split 2 for 1" in main["state"]["lastRunNotes"] and "split" not in again["state"]["lastRunNotes"]


def desk_folder(path):
    from pathlib import Path

    return Path(path)


def test_a_split_on_or_before_the_buy_day_is_ignored(trade):
    plain, _, _ = trade(name="plain")
    for i, when in enumerate((date(2025, 11, 17), date(2026, 12, 27), date(2026, 12, 28))):
        # the feed is on the new basis from the first session, as the real one is
        main, _, _ = trade(name=str(i), events=[("AAPL", when, 2.0)])
        p = main["state"]["positions"]["AAPL"]
        assert "splitDate" not in p and p["shares"] == 9 and p["lastPrice"] == 50  # 9 whole shares at $50, as bought
        assert len(main["trades"]) == len(plain["trades"]) and "split" not in main["state"]["lastRunNotes"]


def test_a_split_listed_a_day_late_is_still_put_right(trade):
    """Without the listing the first day is wrong, exactly as before; a consolidation does not hit the stop, so it recovers."""
    main, _, _ = trade(events=[("AAPL", SPLIT_DAY, 0.5)], listed_from=date(2027, 1, 14))
    p = main["state"]["positions"]["AAPL"]
    assert p["lastPrice"] == 200 and p["avgCost"] > 200 and p["splitDate"] == "2027-01-13"


def test_a_split_missing_from_the_source_behaves_as_before(trade):
    unlisted, _, _ = trade(events=[("AAPL", SPLIT_DAY, 2.0)], listed_from=date(2030, 1, 1))
    crash, _, _ = trade(name="b", crash=("AAPL", SPLIT_DAY, 0.5))
    assert navs(unlisted) == navs(crash) and "AAPL" not in unlisted["state"]["positions"]


def test_the_index_fund_and_every_saved_index_price(trade):
    main, prac, _ = trade(events=[("SPY", SPLIT_DAY, 2.0)])
    plain, plain_prac, _ = trade(name="b")
    assert main["state"]["anchor"]["shares"] == pytest.approx(plain["state"]["anchor"]["shares"] * 2)
    assert [(h["nav"], h["benchmarkNav"]) for h in main["nav_history"]] == [(h["nav"], h["benchmarkNav"]) for h in plain["nav_history"]]
    assert prac["indexStart"] == 50 and {h["index"] for h in prac["history"]} == {50}
    assert [h["versions"] for h in prac["history"]] == [h["versions"] for h in plain_prac["history"]]


def test_held_back_shares_are_compared_on_the_same_basis(trade):
    veto = lambda prompt: {"notes": "n", "vetoes": [{"ticker": "NFLX", "reason": "trading halt"}]}  # noqa: E731
    _, _, skipped = trade(events=[("NFLX", SPLIT_DAY, 10.0), ("SPY", SPLIT_DAY, 2.0)], decide=veto, days=100)
    after = [e["after"] for e in skipped["skipped"] if e["price"] == 100][0]
    assert {k: (v["sharePct"], v["indexPct"]) for k, v in after.items()} == {"30": (0, 0), "90": (0, 0)}


def test_a_consolidation_that_pays_cash_back_is_left_alone(trade):
    """Suncorp, February 2025: 0.8511 new shares for each old one, and the price stayed about the same."""
    state = {"cash": 0.0, "positions": {"SUN.AX": {"shares": 100, "avgCost": 20.0, "lastPrice": 19.96, "openedDate": "2025-01-02", "plan": {"stop": 15.0}}}}
    before = copy.deepcopy(state)
    quote = {"ok": True, "price": 18.91, "splits": [[1739746800, 0.8511]]}
    assert splits.rescale(state, MARKETS["asx"], {"SUN.AX": quote}, None) == [] and state == before


def test_practice_trouble_with_a_split_never_reaches_the_main_bot(trade, monkeypatch):
    events = [("AAPL", SPLIT_DAY, 2.0)]
    good, good_prac, _ = trade(events=events)
    real = splits.rescale

    def fails_for_practice(state, *a):
        if "freshStart" not in state:  # only the main bot's state has it
            raise RuntimeError("practice is broken")
        return real(state, *a)
    with monkeypatch.context() as m:
        m.setattr(splits, "rescale", fails_for_practice)
        main, prac, _ = trade(name="b", events=events)
    for d in (good, main):  # trade ids are random
        for x in d["trades"] + d["journal"]:
            x.pop("id")
    assert main == good and prac is None and good_prac


def test_old_splits_and_no_splits_change_nothing_saved(trade, monkeypatch):
    plain = flat_feed("us")

    def without_key(day, broken=False):
        return lambda tickers: {t: {k: v for k, v in r.items() if k != "splits"} for t, r in plain(day, broken)(tickers).items()}
    seen = []
    for i, feed in enumerate((without_key, plain)):
        desk_tools.random.seed(7)
        monkeypatch.setattr(sys.modules[__name__], "flat_feed", lambda *a, feed=feed, **k: feed)
        seen.append(trade(name=str(i)))
    assert seen[0] == seen[1] and "split" not in json.dumps(seen)


def test_crypto_is_untouched():
    state = {"cash": 0.0, "positions": {}, "anchor": {"ticker": "BTC-USD", "shares": 1.0, "avgCost": 100.0, "lastPrice": 100.0}}
    before = copy.deepcopy(state)
    assert splits.rescale(state, MARKETS["crypto"], {"BTC-USD": {"ok": True, "price": 50.0, "splits": [[1799000000, 2.0]]}}, "2026-12-25") == [] and state == before


# --- reading the price source -----------------------------------------------------------------------------------

NFLX_SPLIT = 1763389800  # the real event: 14:30 UTC on 17 November 2025
NFLX = {"date": NFLX_SPLIT, "numerator": 10.0, "denominator": 1.0, "splitRatio": "10:1"}


def chart(*events, traded=NFLX_SPLIT + 1800):
    ts = [NFLX_SPLIT - pricing.DAY * d for d in (3, 2, 1)] + [NFLX_SPLIT]
    res = {"meta": {"regularMarketPrice": 110.29, "regularMarketTime": traded}, "timestamp": ts,
           "indicators": {"quote": [{"close": [115.75, 115.42, 111.22, 110.29], "volume": [1, 1, 1, 1]}]}}
    return {**res, "events": {"splits": {str(i): e for i, e in enumerate(events)}}} if events else res


def test_reads_the_real_netflix_split():
    assert pricing.parse_chart(chart(NFLX))["splits"] == [[NFLX_SPLIT, 10.0]] and "events=split" in pricing.URL
    assert pricing.parse_chart(chart({**NFLX, "numerator": 1.0, "denominator": 10.0}))["splits"] == [[NFLX_SPLIT, 0.1]]


def test_malformed_splits_are_as_good_as_none():
    plain = pricing.parse_chart(chart())
    assert plain["splits"] == [] and plain["price"] == 110.29
    for change in ({"denominator": 0}, {"numerator": None}, {"numerator": "ten"}, {"numerator": -10}, {"numerator": float("nan")}, {"numerator": float("inf")},
                   {"numerator": 1}, {"date": None}, {"date": "soon"}, {"date": -5}, {"date": 10 ** 400}, {"date": 9e12}):
        assert pricing.parse_chart(chart({**NFLX, **change})) == plain, change
    assert pricing.parse_chart(chart({}, 7, None, "x")) == plain
    for events in (None, [], "x", 3, {}, {"splits": None}, {"splits": []}, {"splits": "x"}):
        assert pricing.parse_chart({**chart(), "events": events}) == plain, events
    assert pricing.parse_chart(chart({}, NFLX))["splits"] == [[NFLX_SPLIT, 10.0]]  # one bad entry does not hide a good one


def test_a_price_from_before_the_split_is_not_used(monkeypatch):
    """The share has not traded since the split took effect: no price today, so nothing is sold and nothing rescaled."""
    monkeypatch.setattr(pricing.time, "sleep", lambda s: None)
    monkeypatch.setattr(pricing, "get_json", lambda url: {"chart": {"result": [chart(NFLX, traded=NFLX_SPLIT - 60000)]}})
    q = pricing.fetch_one("NFLX")
    assert q == {"ok": False, "error": "no trade since the share split"}
    state = {"cash": 0.0, "strength": {"month": "2025-11", "picks": [], "sells": [], "vetoes": {}, "stopped": {}},
             "positions": {"NFLX": {"shares": 3, "avgCost": 1112.0, "lastPrice": 1112.2, "openedDate": "2025-11-03", "plan": {"kind": "strength", "stop": 834.0}}}}
    before = copy.deepcopy(state)
    assert splits.rescale(state, MARKETS["us"], {"NFLX": q}, None) == [] and edge.stop_exits(state, MARKETS["us"], {"NFLX": q}, "t", "d", engine._sell) == ([], [])
    engine.mark_to_market(state, {"NFLX": q})
    assert state == before
    monkeypatch.setattr(pricing, "get_json", lambda url: {"chart": {"result": [chart(NFLX)]}})
    splits.rescale(state, MARKETS["us"], {"NFLX": pricing.fetch_one("NFLX")}, None)
    p = state["positions"]["NFLX"]
    assert p["shares"] == 30 and p["plan"]["stop"] == 83.4 and p["splitDate"] == "2025-11-17"


def test_a_split_still_to_come_is_ignored():
    soon = pricing.time.time() + 3600
    assert pricing.parse_chart(chart({**NFLX, "date": soon}))["splits"] == []


def test_a_failed_fetch_waits_for_the_next_good_one():
    state = {"cash": 0.0, "positions": {"NFLX": {"shares": 3, "avgCost": 1112.0, "lastPrice": 1112.2, "openedDate": "2025-11-03", "plan": {"stop": 834.0, "target": 1500.0, "entryRef": 1110.0}}}}
    for bad in ({}, {"NFLX": None}, {"NFLX": {"ok": False, "error": "x"}}, {"NFLX": {"ok": True, "price": 110.0}}):
        assert splits.rescale(state, MARKETS["us"], bad, None) == []
    assert splits.rescale(state, MARKETS["us"], {"NFLX": pricing.parse_chart(chart(NFLX))}, None) == ["NFLX split 10 for 1: 3 became 30, same value."]
    assert state["positions"]["NFLX"]["plan"] == {"stop": 83.4, "target": 150.0, "entryRef": 111.0}
