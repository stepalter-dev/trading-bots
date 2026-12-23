"""The strength rules that start after the 25 Dec 2026 review."""
import copy
import json
from datetime import datetime, timezone

from bot import core, engine, notify, store, strength
from bot.markets import MARKETS, universe

REVIEW = {"date": "2026-12-24", "markets": [{"key": "us", "verdict": "FAIL"}, {"key": "asx", "verdict": "PASS"}, {"key": "crypto", "verdict": "PASS"}]}


def Q(price, mom=10.0, up=True):
    return {"ok": True, "price": price, "ma200": price * (0.9 if up else 1.1), "above_ma200": up, "mom12_1": mom}


def saved(tmp_path, *reviews):
    p = tmp_path / "review.json"
    p.write_text(json.dumps({"reviews": list(reviews)}), encoding="utf-8")
    return str(p)


def on(tmp_path, key):
    return strength.configure({**MARKETS[key], "costs": None}, saved(tmp_path, REVIEW))


def market(key, strong=(), price=10.0):
    """Every name in a downtrend except `strong`, which are in order of strength."""
    px = {t: Q(price, -5.0, False) for t in universe(MARKETS[key]) + [MARKETS[key]["benchmark"]]}
    for i, t in enumerate(strong):
        px[t] = Q(price, 90.0 - i)
    return px


def fresh(cash=10000.0):
    return {"cash": cash, "startingCash": cash, "positions": {}}


def test_nothing_changes_before_the_review(tmp_path):
    for path in (str(tmp_path / "none.json"), saved(tmp_path, {"date": "2026-10-01", "markets": REVIEW["markets"]})):
        assert strength.configure(MARKETS["us"], path) is MARKETS["us"]
    for junk in ("", "[]", '{"reviews": 3}', '{"reviews": [1]}', '{"reviews": [{"date": "2026-12-24"}]}'):
        (tmp_path / "junk.json").write_text(junk)
        assert strength.configure(MARKETS["us"], str(tmp_path / "junk.json")) is MARKETS["us"]


def test_every_slice_starts_even_whatever_the_old_result(tmp_path):
    us, asx, c = on(tmp_path, "us"), on(tmp_path, "asx"), on(tmp_path, "crypto")
    assert (us["anchor_normal"], us["active_max"]) == (0.60, 0.35)  # the old rules failed; that does not count
    assert (asx["anchor_normal"], asx["active_max"]) == (0.60, 0.35)
    assert c["active_max"] == 0.0 and engine.anchor_target(c, Q(1, up=False)) == 0.30 and engine.anchor_target(c, Q(1)) == 0.60
    assert "strength" not in MARKETS["us"]


def test_buys_the_strongest_and_nothing_the_model_asks_for(tmp_path):
    cfg, s = on(tmp_path, "asx"), fresh()
    strong = ["PME.AX", "CBA.AX", "BHP.AX", "RIO.AX", "WES.AX", "TLS.AX"]
    px = market("asx", strong)
    ask = {"trades": [{"action": "buy", "ticker": "XRO.AX", "usd": 5000, "target": 20, "stop": 9, "prob": 90}], "plans": [{"ticker": "PME.AX", "stop": 9.99, "target": 11, "prob": 50}]}
    for day in ("2027-01-04", "2027-01-05", "2027-01-06", "2027-01-07"):
        trades, _ = strength.run(s, cfg, px, ask, day + "T01:00:00Z", day)
        assert sum(t["bucket"] != "anchor" for t in trades) <= 2
    assert set(s["positions"]) == set(strong[:5])
    active = sum(p["shares"] * 10 for p in s["positions"].values())
    assert active <= 0.35 * 10000 + 1e-6 and s["cash"] >= 0.05 * 10000 - 1e-6
    assert all(p["plan"]["stop"] == 7.5 for p in s["positions"].values())


def test_monthly_check_sells_faded_names_only_once_a_month(tmp_path):
    cfg, s = on(tmp_path, "asx"), fresh()
    px = market("asx", ["PME.AX", "CBA.AX"])
    strength.run(s, cfg, px, {}, "2027-01-04T01:00:00Z", "2027-01-04")
    px = market("asx", ["CBA.AX"])
    strength.run(s, cfg, px, {}, "2027-01-20T01:00:00Z", "2027-01-20")
    assert "PME.AX" in s["positions"]  # a dip in the middle of the month is left alone
    trades, _ = strength.run(s, cfg, px, {}, "2027-02-01T01:00:00Z", "2027-02-01")
    assert "PME.AX" not in s["positions"] and "CBA.AX" in s["positions"]
    assert [t["exitReason"] for t in trades if t["ticker"] == "PME.AX"] == ["monthly check"]


def test_emergency_stop_and_no_quick_rebuy(tmp_path):
    cfg, s = on(tmp_path, "asx"), fresh()
    px = market("asx", ["PME.AX"])
    strength.run(s, cfg, px, {}, "2027-01-20T01:00:00Z", "2027-01-20")
    for price, held in ((8.0, True), (7.4, False)):
        px["PME.AX"] = Q(price, 90)
        trades, _ = strength.run(s, cfg, px, {}, "2027-01-21T01:00:00Z", "2027-01-21")
        assert ("PME.AX" in s["positions"]) is held
    assert trades[0]["exitReason"] == "stop"
    strength.run(s, cfg, px, {}, "2027-02-01T01:00:00Z", "2027-02-01")
    assert "PME.AX" not in s["positions"]  # only 11 days later
    strength.run(s, cfg, px, {}, "2027-03-01T01:00:00Z", "2027-03-01")
    assert "PME.AX" in s["positions"]


def test_hold_backs_need_a_reason_a_pick_and_stay_under_the_limit(tmp_path):
    cfg, s = on(tmp_path, "asx"), fresh()
    px = market("asx", ["PME.AX", "CBA.AX", "BHP.AX", "RIO.AX"])
    d = {"vetoes": [{"ticker": "PME.AX"}, {"ticker": "XRO.AX", "reason": "x"}, 7, {"ticker": "CBA.AX", "reason": "halt"}, {"ticker": "BHP.AX", "reason": "fraud"}, {"ticker": "RIO.AX", "reason": "z"}]}
    for day in ("2027-01-04", "2027-01-05"):
        strength.run(s, cfg, px, d, day + "T01:00:00Z", day)
    assert set(s["positions"]) == {"PME.AX", "RIO.AX"} and set(s["strength"]["vetoes"]) == {"CBA.AX", "BHP.AX"}
    for bad in ({"vetoes": "all"}, {"vetoes": None}, {"vetoes": [{"ticker": ["a"], "reason": 3}]}):
        strength.run(s, cfg, px, bad, "2027-01-06T01:00:00Z", "2027-01-06")


def test_broken_price_feed_puts_the_monthly_check_off(tmp_path):
    cfg, s = on(tmp_path, "asx"), fresh()
    good = market("asx", ["PME.AX"])
    broken = {t: ({"ok": False} if i % 2 else r) for i, (t, r) in enumerate(good.items())}
    _, notes = strength.run(s, cfg, broken, {}, "2027-01-04T01:00:00Z", "2027-01-04")
    assert "strength" not in s and not s["positions"] and "put off" in notes[0]
    strength.run(s, cfg, good, {}, "2027-01-04T03:00:00Z", "2027-01-04")
    assert "PME.AX" in s["positions"]


def test_old_holdings_lose_their_tight_stops_at_the_switch(tmp_path):
    cfg, s = on(tmp_path, "asx"), fresh(3400.0)
    s["positions"] = {"PME.AX": {"shares": 60, "avgCost": 10, "lastPrice": 10, "bucket": "growth", "openedDate": "2026-12-18", "plan": {"stop": 9.8, "target": 12, "prob": .5, "rr": 2}}}
    s["anchor"] = {"ticker": "STW.AX", "shares": 600, "avgCost": 10, "lastPrice": 10}
    px = market("asx", ["PME.AX"])
    px["PME.AX"] = Q(9.7, 90)  # below the old stop, still one of the strongest
    strength.run(s, cfg, px, {}, "2026-12-29T01:00:00Z", "2026-12-29")
    assert s["positions"]["PME.AX"]["plan"] == {"kind": "strength", "stop": 7.5}


def test_crypto_ends_up_in_bitcoin_and_cash(tmp_path):
    cfg, s = on(tmp_path, "crypto"), fresh(7000.0)
    s["positions"] = {"SOL-USD": {"shares": 30, "avgCost": 100, "lastPrice": 100, "bucket": "growth"}}
    px = market("crypto", ["SOL-USD", "ETH-USD"], 100.0)
    trades, _ = strength.run(s, cfg, px, {"trades": [{"action": "buy", "ticker": "ETH-USD", "usd": 900}]}, "2026-12-25T02:00:00Z", "2026-12-25")
    assert s["positions"] == {} and {t["ticker"] for t in trades} == {"SOL-USD", "BTC-USD"}
    assert abs(engine.anchor_value(s) / engine.nav_of(s) - 0.30) < 0.001


def test_a_share_too_dear_for_one_part_is_skipped_or_bought_singly(tmp_path):
    cfg, s = on(tmp_path, "asx"), fresh()
    px = market("asx", ["PME.AX", "CBA.AX", "BHP.AX"])
    px["PME.AX"], px["CBA.AX"] = Q(1500, 99), Q(1000, 98)  # over the 12% limit; one share fits
    strength.run(s, cfg, px, {}, "2027-01-04T01:00:00Z", "2027-01-04")
    assert set(s["positions"]) == {"CBA.AX", "BHP.AX"} and s["positions"]["CBA.AX"]["shares"] == 1


def test_whole_session_before_and_after_the_review(tmp_path, monkeypatch):
    posts, now = [], datetime(2026, 12, 29, 1, 10, tzinfo=timezone.utc)
    monkeypatch.setattr(notify, "post", lambda cfg, embeds: posts.append(embeds))
    monkeypatch.setattr(store, "save", lambda key, data: json.dumps(data))
    px = market("asx", ["PME.AX", "CBA.AX"])

    def session(cfg):
        data = {"state": fresh(), "nav_history": [], "trades": [], "journal": [], "lessons": []}
        s = {"cfg": cfg, "data": data, "prices": copy.deepcopy(px), "failed": [], "feed_failed": False, "bench": px["STW.AX"], "now_utc": now, "now_local": now,
             "date_local": "2026-12-29", "now_iso": "2026-12-29T01:10:00Z", "slot": 12, "is_last": False}
        core.finish(s, {"notes": "n", "trades": []})
        return data

    before, after = session(MARKETS["asx"]), session(on(tmp_path, "asx"))
    assert not before["state"]["positions"] and "strength" not in before["state"]
    assert set(after["state"]["positions"]) == {"PME.AX", "CBA.AX"} and len(posts) == 2
    s = after["state"]
    text = strength.briefing(s, on(tmp_path, "asx"), px, engine.nav_of(s), now)
    assert "WAITING TO BE BOUGHT: none" in text and "PME.AX" in text


def test_briefing_shows_picks_without_saving_them(tmp_path):
    s, px = fresh(), market("us", ["AAPL", "MSFT"])
    text = strength.briefing(s, on(tmp_path, "us"), px, 10000, datetime(2026, 12, 29, 15, tzinfo=timezone.utc))
    assert "WAITING TO BE BOUGHT: AAPL, MSFT" in text and "strength" not in s


def old_data():
    return {"state": {"cash": 100.0, "startingCash": 7025.0, "positions": {"AMD": {"shares": 9, "avgCost": 500, "lastPrice": 400, "bucket": "growth"}}, "cashFreed": "x",
                      "lastRunNotes": "old", "lastUpdated": "2026-12-24T20:00:00Z"},
            "nav_history": [{"date": "2026-12-24", "nav": 6500, "benchmarkNav": 6700, "benchmarkClose": 700}], "trades": [{"id": 1}], "journal": [{"id": 1}],
            "lessons": ["old"], "coinbaseRank": [{"date": "2026-12-23", "rank": 75}]}


def test_clean_slate_happens_once_and_keeps_the_old_records(tmp_path):
    cfg, data, px = on(tmp_path, "us"), old_data(), market("us", ["AAPL"])
    before = copy.deepcopy(data)
    assert strength.fresh_start(data, cfg, px, "2026-12-28", 0.66) == before
    assert data["state"]["cash"] == data["state"]["startingCash"] == 6600.0 and data["state"]["positions"] == {}
    assert data["trades"] == data["journal"] == data["lessons"] == data["nav_history"] == [] and data["coinbaseRank"]
    data["state"]["cash"] = 5.0
    assert strength.fresh_start(data, cfg, px, "2027-01-04", 0.66) is None and data["state"]["cash"] == 5.0
    aud = old_data()
    strength.fresh_start(aud, on(tmp_path, "asx"), market("asx"), "2026-12-29", 0.66)
    assert aud["state"]["cash"] == 10000.0


def test_no_clean_slate_on_a_broken_feed(tmp_path):
    cfg, data = on(tmp_path, "us"), old_data()
    assert strength.fresh_start(data, cfg, {}, "2026-12-28", 0.66) is None and data == old_data()
    assert strength.fresh_start(data, cfg, {"SPY": Q(700)}, "2026-12-28", 0.66) is None and data == old_data()


def test_opening_exchange_rate_falls_back_when_odd():
    assert strength.start_rate({"ok": True, "price": 0.66}, 0.7025) == 0.66
    for bad in (None, {"ok": False}, {"ok": True, "price": 66}, {"ok": True, "price": 0}):
        assert strength.start_rate(bad, 0.7025) == 0.7025


def test_archive_is_written_once(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA_DIR", str(tmp_path))
    store.save_archive("us", {"a": 1})
    store.save_archive("us", {"a": 2})
    assert json.load(open(store.archive_path("us"), encoding="utf-8")) == {"a": 1}
