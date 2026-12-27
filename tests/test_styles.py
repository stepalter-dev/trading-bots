"""The day trader and the cautious bot: they do what they say, and never touch the main bot."""
import copy
import random

import pytest

from bot import core, engine, store, styles
from bot.markets import MARKETS, universe
from test_practice import FIRST, desk, run_days  # noqa: F401 - desk is a fixture

NOW, DAY = "2026-12-29T15:00:00Z", "2026-12-29"


def quotes(key, seed=1, up=True):
    dice, cfg = random.Random(seed), MARKETS[key]
    return {t: {"ok": True, "price": dice.uniform(5, 300), "chg": dice.uniform(-6, 6), "above_ma200": up, "ma200": 1.0, "mom12_1": 5.0, "splits": []}
            for t in dict.fromkeys(universe(cfg) + [cfg["benchmark"]])}


def purse(cash=10000.0):
    return {"cash": cash, "startingCash": cash, "positions": {}}


@pytest.mark.parametrize("key", ["us", "asx", "crypto"])
def test_day_trader_goes_all_in_on_the_top_risers(key):
    cfg, st, q = MARKETS[key], purse(), quotes(key)
    done = styles.daytrade(st, cfg, q, NOW, DAY, False)
    assert [t["ticker"] for t in done] == styles.risers(cfg, q)[:5]
    assert 0 <= st["cash"] < 0.12 * 10000 and len(st["positions"]) == 5


def test_day_trader_swaps_only_what_fell_off_the_list():
    cfg, st, q = MARKETS["us"], purse(), quotes("us")
    styles.daytrade(st, cfg, q, NOW, DAY, False)
    held = list(st["positions"])
    assert styles.daytrade(st, cfg, q, NOW, DAY, False) == []  # same list, no pointless sell-and-rebuy
    q[held[0]]["chg"] = -9
    done = styles.daytrade(st, cfg, q, NOW, DAY, False)
    assert [t["action"] for t in done] == ["sell", "buy"] and done[0]["ticker"] == held[0]


def test_shares_are_never_kept_overnight_but_crypto_keeps_going():
    for key in ("us", "asx", "crypto"):
        cfg, st, q = MARKETS[key], purse(), quotes(key)
        styles.daytrade(st, cfg, q, NOW, DAY, False)
        styles.daytrade(st, cfg, q, NOW, DAY, True)
        assert len(st["positions"]) == (5 if key == "crypto" else 0)


def test_a_share_without_a_price_waits_and_a_dear_one_is_passed_over():
    cfg, st, q = MARKETS["us"], purse(1000.0), quotes("us")
    top = styles.risers(cfg, q)[0]
    q[top]["price"] = 900.0
    styles.daytrade(st, cfg, q, NOW, DAY, False)
    assert top not in st["positions"] and len(st["positions"]) == 5
    stuck = list(st["positions"])[0]
    q[stuck] = {"ok": False}
    styles.daytrade(st, cfg, q, NOW, DAY, True)
    assert list(st["positions"]) == [stuck]


def test_day_trader_stops_when_wiped_out():
    cfg, st, q = MARKETS["us"], purse(), quotes("us")
    st["cash"] = 400.0
    assert styles.daytrade(st, cfg, q, NOW, DAY, False) == [] and st["wipedOut"] == DAY


@pytest.mark.parametrize("key,normal,falling", [("us", .4, .1), ("asx", .4, .1), ("crypto", .15, 0)])
def test_cautious_holds_only_the_index_and_backs_off_in_a_fall(key, normal, falling):
    cfg, st, q = MARKETS[key], purse(), quotes(key)
    styles.cautious(st, cfg, q, NOW, DAY, False)
    assert not st["positions"] and engine.anchor_value(st) / engine.nav_of(st) == pytest.approx(normal, abs=0.01)
    q[cfg["benchmark"]]["above_ma200"] = False
    styles.cautious(st, cfg, q, NOW, DAY, False)
    assert engine.anchor_value(st) / engine.nav_of(st) == pytest.approx(falling, abs=0.01) and st["cash"] > 0


@pytest.mark.parametrize("key", ["us", "asx", "crypto"])
def test_main_bot_is_identical_with_and_without_the_styles(key, desk, monkeypatch, capsys):  # noqa: F811
    seen = []
    for name, on in (("with", True), ("without", False)):
        folder, posts = desk(name)
        random.seed(7)
        if not on:
            monkeypatch.setattr(styles, "after_session", lambda s: None)
        prompts, _ = run_days(key, folder, monkeypatch, capsys, days=60)[:2]
        seen.append((store.load(key), copy.deepcopy(posts), prompts))
        assert (folder / f"styles-{key}.json").exists() == on
        if on:
            d = store.load(f"styles-{key}")
            assert not d["errors"] and len(d["history"]) > 30 and d["styles"]["cautious"]["totals"]["trades"] >= 1
            assert all(len(v["trades"]) <= styles.KEEP_TRADES for v in d["styles"].values())
    assert seen[0] == seen[1]


def test_a_crash_or_damaged_file_never_reaches_the_main_bot(desk, monkeypatch, capsys):  # noqa: F811
    folder, _ = desk("bad")
    (folder / "styles-us.json").write_text("{broken")
    run_days("us", folder, monkeypatch, capsys, days=3)
    assert store.load("us")["state"]["freshStart"] and (folder / "styles-us.json").read_text() == "{broken"


def test_opens_with_the_main_bots_money(desk, monkeypatch, capsys):  # noqa: F811
    folder, _ = desk("open")
    run_days("us", folder, monkeypatch, capsys, days=1)
    d, main = store.load("styles-us"), store.load("us")
    assert d["start"] == main["state"]["freshStart"] == str(FIRST["us"]) and d["startingCash"] == d["mainStart"] == main["state"]["startingCash"]
    assert d["styles"]["cautious"]["state"]["startingCash"] == d["startingCash"]
    assert d["styles"]["daytrader"]["state"]["startingCash"] == round(0.3 * d["startingCash"], 2)
