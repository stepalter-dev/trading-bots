"""The day trader and the cautious bot: they do what they say, and never touch the main bot."""
import copy
import json
import random
from datetime import datetime, timezone

import pytest

from bot import daytrader, engine, store, styles
from bot.markets import MARKETS, universe
from test_practice import FIRST, desk, run_days  # noqa: F401 - desk is a fixture

NOW, DAY = "2026-12-29T15:00:00Z", "2026-12-29"


def quotes(key, seed=1, up=True):
    dice, cfg = random.Random(seed), MARKETS[key]
    return {t: {"ok": True, "price": dice.uniform(5, 300), "chg": dice.uniform(-6, 6), "chg5": dice.uniform(-9, 9), "above_ma200": up, "ma200": 1.0, "mom12_1": 5.0, "splits": []}
            for t in dict.fromkeys(universe(cfg) + [cfg["benchmark"]])}


def purse(cash=10000.0):
    return {"cash": cash, "startingCash": cash, "positions": {}}


def use(st, key, book):
    """A trader whose mind is made up, so a test can check one idea at a time."""
    st["brain"] = daytrader.new_brain(key, path="none")
    st["brain"]["scores"][book] = 9.0
    return st


def best(cfg, q, field="chg", way=-1):
    names = [t for t in universe(cfg) if t != cfg["benchmark"] or cfg["key"] == "crypto"]
    return sorted(names, key=lambda t: (way * q[t][field], t))


@pytest.mark.parametrize("key", ["us", "asx", "crypto"])
@pytest.mark.parametrize("book,way,bets", [("up-today/5/swap", -1, 5), ("down-today/3/swap", 1, 3), ("up-today/1/hold", -1, 1)])
def test_day_trader_goes_all_in_on_its_idea(key, book, way, bets):
    cfg, st, q = MARKETS[key], use(purse(), key, book), quotes(key)
    done = styles.daytrade(st, cfg, q, NOW, DAY, False)
    assert [t["ticker"] for t in done] == best(cfg, q, way=way)[:bets]
    assert 0 <= st["cash"] < 0.12 * 10000 and len(st["positions"]) == bets


def test_swap_changes_only_what_fell_off_the_list_and_hold_waits():
    for pace, moves in (("swap", ["sell", "buy"]), ("hold", [])):
        cfg, st, q = MARKETS["us"], use(purse(), "us", f"up-today/5/{pace}"), quotes("us")
        styles.daytrade(st, cfg, q, NOW, DAY, False)
        held = list(st["positions"])
        assert styles.daytrade(st, cfg, q, NOW, DAY, False) == []  # same list, no pointless sell-and-rebuy
        q[held[0]]["chg"] = -9
        assert [t["action"] for t in styles.daytrade(st, cfg, q, NOW, DAY, False)] == moves


def test_shares_are_never_kept_overnight_but_crypto_keeps_going():
    for key in ("us", "asx", "crypto"):
        cfg, st, q = MARKETS[key], use(purse(), key, "up-today/5/swap"), quotes(key)
        styles.daytrade(st, cfg, q, NOW, DAY, False)
        styles.daytrade(st, cfg, q, NOW, DAY, True)
        assert len(st["positions"]) == (5 if key == "crypto" else 0)


def test_a_share_without_a_price_waits_and_a_dear_one_is_passed_over():
    cfg, st, q = MARKETS["us"], use(purse(1000.0), "us", "up-today/5/swap"), quotes("us")
    for t in q:
        q[t]["price"] /= 3
    top = best(cfg, q)[0]
    q[top]["price"] = 900.0
    styles.daytrade(st, cfg, q, NOW, DAY, False)
    assert top not in st["positions"] and len(st["positions"]) == 5
    stuck = list(st["positions"])[0]
    q[stuck] = {"ok": False}
    styles.daytrade(st, cfg, q, NOW, DAY, True)
    assert list(st["positions"]) == [stuck]


def test_wiped_out_it_stops_trading_but_keeps_learning():
    cfg, st, q = MARKETS["us"], use(purse(), "us", "up-today/5/swap"), quotes("us")
    st["cash"] = 400.0
    for last in (False, True):
        assert styles.daytrade(st, cfg, q, NOW, DAY, last) == []
    assert st["wipedOut"] == DAY and st["brain"]["learnedFrom"] > 50


def test_at_the_goal_the_winnings_are_banked_and_it_starts_again():
    cfg, st, q = MARKETS["us"], use(purse(3000.0), "us", "up-today/5/swap"), quotes("us")
    styles.daytrade(st, cfg, q, NOW, DAY, False, goal=10000.0)
    assert not st.get("fund")
    for r in q.values():
        r["price"] *= 3.6
    engine.mark_to_market(st, q)  # the live session does this before the style trades
    done = styles.daytrade(st, cfg, q, NOW, DAY, False, goal=10000.0)
    assert 6900 < st["fund"] < 7900 and st["banked"] == [{"date": DAY, "amount": st["fund"]}]
    assert 2900 < engine.nav_of(st) <= 3000 and {t["action"] for t in done} == {"sell", "buy"}
    for r in q.values():
        r["price"] *= 3.6
    engine.mark_to_market(st, q)  # the live session does this before the style trades
    styles.daytrade(st, cfg, q, NOW, DAY, False, goal=10000.0)
    assert len(st["banked"]) == 2 and st["fund"] == pytest.approx(sum(b["amount"] for b in st["banked"]))


def test_winnings_wait_until_everything_can_be_sold():
    cfg, st, q = MARKETS["us"], use(purse(3000.0), "us", "up-today/5/swap"), quotes("us")
    styles.daytrade(st, cfg, q, NOW, DAY, False, goal=10000.0)
    for p in st["positions"].values():
        p["lastPrice"] *= 5
    q[list(st["positions"])[0]] = {"ok": False}
    styles.daytrade(st, cfg, q, NOW, DAY, False, goal=10000.0)
    assert not st.get("fund")


def test_it_learns_which_idea_works_and_changes_its_mind():
    """Fallers always bounce here, so buying fallers must win; later risers keep rising, and it must notice."""
    cfg, brain, dice = MARKETS["crypto"], daytrader.new_brain("crypto", path="none"), random.Random(4)
    price, chg, used = {t: 100.0 for t in universe(cfg)}, {t: 0.0 for t in universe(cfg)}, []
    for n in range(400):
        carry = -0.5 if n < 200 else 0.5
        chg = {t: carry * chg[t] + dice.gauss(0, 3) for t in price}
        price = {t: price[t] * (1 + chg[t] / 100) for t in price}
        q = {t: {"ok": True, "price": price[t], "chg": chg[t], "chg5": dice.gauss(0, 5), "splits": []} for t in price}
        daytrader.think(brain, cfg, q, f"day{n:03d}", False, 3000.0)
        used.append(daytrader.parts(brain["using"])[0])
    assert set(used[150:200]) <= {"down-today", "down-hours"} and set(used[-40:]) <= {"up-today", "up-hours"}
    assert any(e["kind"] == "day" for e in brain["diary"]) and brain["days"] == 399
    s = daytrader.summary(brain)
    assert s["ideas"][0]["using"] and s["now"].startswith(s["ideas"][0]["idea"])


def test_costs_count_against_an_idea_and_a_split_is_not_a_loss():
    cfg = MARKETS["asx"]
    q = quotes("asx")
    brain = daytrader.new_brain("asx", path="none")
    daytrader.think(brain, cfg, q, "2026-12-29", False, 3000.0)
    assert brain["today"]["up-today/5/swap"] < brain["today"]["up-today/1/swap"] < 0  # five small orders cost more than one
    brain = daytrader.new_brain("us", path="none")
    q = quotes("us")
    daytrader.think(brain, MARKETS["us"], q, "2026-12-29", False, 3000.0)
    before = dict(brain["today"])
    when = datetime(2026, 12, 30, 14, 30, tzinfo=timezone.utc).timestamp()
    for r in q.values():
        r["price"], r["splits"] = r["price"] / 2, [[when, 2.0]]
    brain["scores"] = {b: 0.0 for b in daytrader.BOOKS}
    daytrader.think(brain, MARKETS["us"], q, "2026-12-30", True, 3000.0)
    k = 1 - daytrader.KEEP
    assert brain["scores"]["up-today/5/swap"] == pytest.approx(k * before["up-today/5/swap"])


def test_starts_with_what_past_prices_taught():
    for key in ("us", "asx", "crypto"):
        b = daytrader.new_brain(key)
        assert b["pastDays"] > 500 and set(b["scores"]) == set(daytrader.BOOKS) and any(b["scores"].values())
    assert len(json.dumps(b)) < 20000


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
            assert d["styles"]["daytrader"]["learned"]["days"] > d["styles"]["daytrader"]["learned"]["pastDays"]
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
