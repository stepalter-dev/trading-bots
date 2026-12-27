"""Practice versions: they must learn beside the main bot without ever touching it."""
import copy
import json
import os
import random
import re
import sys
from datetime import date, datetime, timedelta, timezone

import pytest

from bot import core, engine, notify, practice, prices as pricing, session, store, strength
from bot.markets import MARKETS, universe

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))

import practice_score  # noqa: E402

REVIEW = {"reviews": [{"date": "2026-12-24", "markets": [{"key": "us"}]}]}
FIRST = {"us": date(2026, 12, 28), "asx": date(2026, 12, 29), "crypto": date(2026, 12, 28)}


def feed(day, broken=False):
    """Made-up but lively prices: every share wanders, strength changes monthly, some fall far enough to hit stops."""
    def quotes(tickers):
        out = {}
        n = (day - date(2026, 12, 1)).days
        for i, t in enumerate(tickers):
            dice = random.Random(f"{t}-{n // 30}")
            if broken and i % 3:
                out[t] = {"ok": False, "error": "x"}
                continue
            swing = 1 + 0.45 * ((n * (i % 7 + 1)) % 60) / 60 * (1 if i % 2 else -1)
            price = round((20 + 9 * i) * (swing if t not in ("SPY", "STW.AX") else 1 + n / 2000), 4)
            up = dice.random() < 0.6
            out[t] = {"ok": True, "price": price, "prev": price, "chg": 0.0, "chg5": 0.0, "volratio": 1.0, "ma200": price * (0.9 if up else 1.1),
                      "above_ma200": up, "mom12_1": dice.uniform(1, 90), "quote_time": None}
        return out
    return quotes


def old_market():
    return {"state": {"cash": 100.0, "startingCash": 7025.0, "positions": {}, "lastUpdated": "2026-12-24T20:00:00Z"},
            "nav_history": [{"date": "2026-12-24", "nav": 6500, "benchmarkNav": 6700, "benchmarkClose": 700}], "trades": [], "journal": [], "lessons": []}


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """Runs real sessions (prepare, then apply) in a throwaway data folder and records all the main bot shows or saves."""
    def build(name):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "review.json").write_text(json.dumps(REVIEW))
        (folder / "fund.json").write_text(json.dumps({"startAudUsd": 0.7}))
        for k in MARKETS:
            (folder / f"{k}.json").write_text(json.dumps(old_market()))
        monkeypatch.setattr(store, "DATA_DIR", str(folder))
        monkeypatch.setattr(strength, "REVIEW_PATH", str(folder / "review.json"))
        monkeypatch.setattr(pricing, "fetch_one", lambda t: {"ok": True, "price": 0.66})
        monkeypatch.setattr(core.signals, "record_rank", lambda d: None)
        monkeypatch.setattr(core.signals, "refresh_dev", lambda d: None)
        posts = []
        monkeypatch.setattr(notify, "post", lambda cfg, embeds: posts.append(copy.deepcopy(embeds)))
        return folder, posts
    return build


BEGIN = core.begin


def run_days(key, folder, monkeypatch, capsys, days=130, every=1, decide=None, broken_on=(), start=None):
    """Returns the prompts the main bot was shown and everything the apply step printed."""
    decision, prompts, printed = folder / "decision.txt", [], []
    for n in range(0, days, every):
        day = (start or FIRST[key]) + timedelta(days=n)
        if day.weekday() >= 5 and key != "crypto":
            continue
        now = datetime(day.year, day.month, day.day, 4 if key == "asx" else 17, tzinfo=timezone.utc)
        monkeypatch.setattr(pricing, "fetch_all", feed(day, broken=n in broken_on))
        monkeypatch.setattr(core, "begin", lambda k, force=False, now=now: BEGIN(k, force, now))
        capsys.readouterr()
        assert session.main(["prepare", key, "--force"]) == 0
        prompts.append(capsys.readouterr().out)
        decision.write_text(json.dumps(decide(prompts[-1]) if decide else {"notes": "ok"}))
        assert session.main(["apply", key, str(decision), "--force", "--no-push"]) == 0
        printed.append(capsys.readouterr().out)
    return prompts, printed


def hold_back_first(prompt):
    m = re.search(r"WAITING TO BE BOUGHT: ([\w.]+)", prompt)
    return {"notes": "n", "vetoes": [{"ticker": m.group(1), "reason": "trading halt"}] if m and m.group(1) != "none" else []}


def everything(folder, posts, prompts, key):
    """All that belongs to the main bot, as exact bytes: its data, its archive, the other files, its prompts, its posts."""
    files = {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*.json")) if not p.name.startswith(("practice-", "skipped-", "styles-"))}
    assert f"{key}.json" in files and (key == "crypto" or f"archive/{key}-to-2026-12.json" in files)
    return files, prompts, posts


def constants():
    """Every setting the main bot reads (the review path is moved by these tests themselves)."""
    return MARKETS, *({k: v for k, v in vars(m).items() if k.isupper() and not k.endswith("_PATH")} for m in (strength, engine))


def explode(*a, **k):
    raise RuntimeError("practice is broken")


def vandal(state, cfg, prices, *a, **k):
    """Damages everything it can reach, uses up random numbers, then fails."""
    for r in prices.values():
        r.clear()
    cfg["costs"].clear()
    cfg["growth"].clear()
    state.clear()
    random.random()
    raise ValueError("vandal")


# --- the main bot is never changed -------------------------------------------------------------------------------

@pytest.mark.parametrize("key", ["us", "asx", "crypto"])
def test_main_bot_is_byte_identical_with_practice_on_off_or_broken(key, desk, monkeypatch, capsys):
    seen = {}
    before = copy.deepcopy(constants())
    for how in ("off", "on", "raises", "vandal", "cannot save", "will not import"):
        with monkeypatch.context() as m:
            folder, posts = desk(how.replace(" ", "-"))
            if how == "off":
                m.setattr(core, "run_practice", lambda s: None)
            elif how == "raises":
                m.setattr(practice, "after_session", explode)
            elif how == "vandal":
                m.setattr(practice, "step", vandal)
            elif how == "cannot save":
                real = store.save
                m.setattr(store, "save", lambda k, d: explode() if k.startswith(("practice", "skipped")) else real(k, d))
            elif how == "will not import":
                m.delattr("bot.practice")
                m.setitem(sys.modules, "bot.practice", None)
            random.seed(7)
            prompts, printed = run_days(key, folder, m, capsys, decide=hold_back_first)
            seen[how] = everything(folder, posts, prompts, key)
            assert (folder / f"practice-{key}.json").exists() == (how == "on" and key != "crypto")
            if how == "on":
                clean = printed
            elif how != "off" and key != "crypto":
                assert all("The main bot is not affected" in p for p in printed)
    main = json.loads(seen["off"][0][f"{key}.json"])
    assert len(main["trades"]) > (0 if key == "crypto" else 20)  # the comparison covers real trading, not idle days
    for how in seen:
        assert seen[how] == seen["off"], how
    assert not any("Practice" in p for p in clean)
    assert before == constants()


def test_shared_settings_never_change_even_while_a_version_runs(desk, monkeypatch, capsys):
    folder, _ = desk("a")
    before, real, seen = copy.deepcopy(constants()), strength.run, []

    def watched(state, cfg, *a):
        seen.append((cfg.get("picks"), constants() == before))
        done = real(state, cfg, *a)
        seen.append((cfg.get("picks"), constants() == before))
        return done
    monkeypatch.setattr(strength, "run", watched)
    run_days("asx", folder, monkeypatch, capsys, days=1)
    assert [p for p, _ in seen[::2]] == [None, 5, 3, 8, 5, 5, 5]  # the main bot first, then every version
    assert all(same for _, same in seen)


def test_dry_runs_and_the_old_rules_leave_no_practice_files(desk, monkeypatch, capsys, tmp_path):
    folder, _ = desk("a")
    now = datetime(2026, 12, 28, 17, tzinfo=timezone.utc)
    monkeypatch.setattr(pricing, "fetch_all", feed(now.date()))
    monkeypatch.setattr(core, "begin", lambda k, force=False: BEGIN(k, force, now))
    (folder / "d.txt").write_text("{}")
    session.main(["apply", "us", str(folder / "d.txt"), "--force", "--dry"])
    assert not (folder / "practice-us.json").exists()
    (folder / "review.json").write_text("{}")  # no finished review: the September rules are still running
    session.main(["apply", "us", str(folder / "d.txt"), "--force", "--no-push"])
    assert not (folder / "practice-us.json").exists()


def test_the_other_runner_updates_them_too(desk, monkeypatch, capsys):
    from bot import run

    folder, _ = desk("a")
    now = datetime(2026, 12, 28, 17, tzinfo=timezone.utc)
    monkeypatch.setattr(pricing, "fetch_all", feed(now.date()))
    monkeypatch.setattr(core, "begin", lambda k, force=False: BEGIN(k, force, now))
    monkeypatch.setattr(run.signals, "briefing_text", lambda *a: "")
    run.main(["us", "--force", "--stub", "--dry"])
    assert not (folder / "practice-us.json").exists()
    run.main(["us", "--force", "--stub"])
    assert (folder / "practice-us.json").exists()


def test_push_adds_the_practice_files_only_when_they_exist(monkeypatch, tmp_path):
    import subprocess

    calls = []
    monkeypatch.setattr(store, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: calls.append(cmd) or type("R", (), {"returncode": 0, "stdout": "", "stderr": ""}))
    session.push_data("us")
    added = [c[-1] for c in calls if "add" in c]
    assert added == ["docs/data/us.json"]
    calls.clear()
    (tmp_path / "practice-us.json").write_text("{}")
    (tmp_path / "skipped-asx.json").write_text("{}")
    session.push_data("us")
    assert [c[-1] for c in calls if "add" in c] == ["docs/data/us.json", "docs/data/practice-us.json"]


# --- the versions themselves -------------------------------------------------------------------------------------

def test_each_version_changes_exactly_one_setting_of_the_real_main_rules():
    assert practice.MAIN_SETTINGS == {"picks": strength.PICKS, "keep": strength.KEEP, "stop_pct": strength.STOP_PCT}
    assert practice.VERSIONS["control"]["change"] == {}
    for name, v in practice.VERSIONS.items():
        changed = [k for k in practice.MAIN_SETTINGS if practice.settings_of(name)[k] != practice.MAIN_SETTINGS[k]]
        assert len(changed) == (0 if name == "control" else 1) and list(v["change"]) == changed and v["why"]
        assert practice.settings_of(name)["keep"] >= practice.settings_of(name)["picks"]
    assert len({json.dumps(practice.settings_of(n)) for n in practice.VERSIONS}) == len(practice.VERSIONS) == 6


def test_control_matches_the_main_bot_exactly_until_it_holds_a_share_back(desk, monkeypatch, capsys):
    folder, _ = desk("same")
    run_days("asx", folder, monkeypatch, capsys)
    main, p = json.loads((folder / "asx.json").read_text()), json.loads((folder / "practice-asx.json").read_text())
    ours = p["versions"]["control"]["state"]
    for part in ("cash", "startingCash", "positions", "anchor", "strength"):
        assert ours[part] == main["state"][part]
    assert all(h["main"] == h["versions"]["control"] for h in p["history"]) and len(p["history"]) > 80
    assert p["start"] == main["state"]["freshStart"] == "2026-12-29" and p["startingCash"] == p["mainStart"] == 10000.0 and not p["startedLate"]
    assert not (folder / "skipped-asx.json").exists()
    folder, _ = desk("different")
    run_days("asx", folder, monkeypatch, capsys, decide=hold_back_first)
    p = json.loads((folder / "practice-asx.json").read_text())
    assert any(h["main"] != h["versions"]["control"] for h in p["history"])


def test_settings_really_take_effect(desk, monkeypatch, capsys):
    folder, _ = desk("a")
    run_days("asx", folder, monkeypatch, capsys, days=10)
    v = json.loads((folder / "practice-asx.json").read_text())["versions"]
    for name, pct in (("control", 25), ("stop-20", 20), ("stop-35", 35)):
        buys = {t["ticker"]: t["refPrice"] for t in v[name]["trades"] if t["action"] == "buy" and t["bucket"] != "anchor"}
        assert all(p["plan"]["stop"] == pytest.approx(buys[t] * (1 - pct / 100)) for t, p in v[name]["state"]["positions"].items())
    # keep-5: a share that slips to sixth is sold at the monthly check, while the control keeps it
    cfg = {**MARKETS["asx"], "strength": True, "anchor_normal": 0.6, "active_max": 0.35}
    names = ["PME.AX", "CBA.AX", "BHP.AX", "RIO.AX", "WES.AX", "TLS.AX"]

    def px(order):
        base = {t: {"ok": True, "price": 10.0, "above_ma200": False, "mom12_1": -1} for t in universe(cfg) + ["STW.AX"]}
        return {**base, **{t: {"ok": True, "price": 10.0, "above_ma200": True, "mom12_1": 90 - i} for i, t in enumerate(order)}}
    many = names + ["TCL.AX", "SUN.AX", "QBE.AX"]
    for name, count in (("picks-3", 3), ("control", 5), ("picks-8", 8)):
        s = {"cash": 10000.0, "startingCash": 10000.0, "positions": {}}
        for d in range(4, 9):
            practice.step(s, practice.version_cfg(cfg, name), px(many), f"2027-01-0{d}T01:00:00Z", f"2027-01-0{d}")
        assert list(s["positions"]) == many[:count]
        assert 3300 < sum(p["shares"] * 10 for p in s["positions"].values()) <= 3500  # the same money, split differently
    for name, kept in (("control", True), ("keep-5", False)):
        s = {"cash": 10000.0, "startingCash": 10000.0, "positions": {}}
        for day, order in (("2027-01-04", names), ("2027-01-05", names), ("2027-01-06", names), ("2027-02-01", names[1:] + names[:1])):
            practice.step(s, practice.version_cfg(cfg, name), px(order), day + "T01:00:00Z", day)
        assert ("PME.AX" in s["positions"]) is kept


def test_bad_price_days_do_not_trade_and_do_not_start(desk, monkeypatch, capsys):
    folder, _ = desk("a")
    run_days("us", folder, monkeypatch, capsys, days=2, broken_on=(0,))
    p = json.loads((folder / "practice-us.json").read_text())
    assert p["start"] == "2026-12-29" and not p["startedLate"]
    trades = {n: len(v["trades"]) for n, v in p["versions"].items()}
    run_days("us", folder, monkeypatch, capsys, days=1, broken_on=(0,), start=date(2026, 12, 30))
    p = json.loads((folder / "practice-us.json").read_text())
    assert p["history"][-1]["date"] == "2026-12-30" and trades == {n: len(v["trades"]) for n, v in p["versions"].items()}


def test_a_late_start_is_marked_and_measured_from_the_same_day(desk, monkeypatch, capsys):
    folder, _ = desk("a")
    with monkeypatch.context() as m:
        m.setattr(core, "run_practice", lambda s: None)
        run_days("us", folder, m, capsys, days=3)
    main = json.loads((folder / "us.json").read_text())
    run_days("us", folder, monkeypatch, capsys, days=1, start=date(2026, 12, 31))
    p = json.loads((folder / "practice-us.json").read_text())
    assert p["startedLate"] and p["start"] == "2026-12-31" and p["mainStart"] == main["nav_history"][-1]["nav"] and p["startingCash"] == 6600.0


def test_a_failure_saves_nothing_for_that_day_is_noted_and_carries_on(desk, monkeypatch, capsys):
    folder, _ = desk("a")
    run_days("us", folder, monkeypatch, capsys, days=2)
    good = json.loads((folder / "practice-us.json").read_text())
    real, calls = practice.step, []

    def third_fails(*a, **k):
        calls.append(1)
        return explode() if len(calls) == 3 else real(*a, **k)
    with monkeypatch.context() as m:
        m.setattr(practice, "step", third_fails)
        run_days("us", folder, m, capsys, days=1, start=date(2026, 12, 30))
    after = json.loads((folder / "practice-us.json").read_text())
    assert after.pop("errors") == [{"date": "2026-12-30", "error": "RuntimeError"}] and good.pop("errors") == [] and after == good
    run_days("us", folder, monkeypatch, capsys, days=1, start=date(2026, 12, 31))
    assert json.loads((folder / "practice-us.json").read_text())["history"][-1]["date"] == "2026-12-31"


def test_a_damaged_file_is_never_overwritten(desk, monkeypatch, capsys):
    folder, _ = desk("a")
    (folder / "practice-us.json").write_text("{broken")
    _, printed = run_days("us", folder, monkeypatch, capsys, days=1, decide=hold_back_first)
    assert (folder / "practice-us.json").read_text() == "{broken" and "main bot is not affected" in printed[0]
    assert (folder / "skipped-us.json").exists()  # the other half still works


def test_changing_the_versions_during_a_test_is_refused(desk, monkeypatch, capsys):
    folder, _ = desk("a")
    run_days("us", folder, monkeypatch, capsys, days=1)
    monkeypatch.setitem(practice.VERSIONS["picks-3"], "change", {"picks": 4})
    run_days("us", folder, monkeypatch, capsys, days=1, start=date(2026, 12, 29))
    p = json.loads((folder / "practice-us.json").read_text())
    assert len(p["history"]) == 1 and p["errors"][0]["error"] == "PracticeError"


# --- learning from held-back shares -----------------------------------------------------------------------------

def skipped_session(day, prices, vetoes=None, month="2027-01"):
    state = {"freshStart": "2026-12-28", "strength": {"month": month, "vetoes": vetoes or {}}}
    return {"cfg": MARKETS["us"], "date_local": day, "prices": prices, "data": {"state": state}}


def quote(price):
    return {"ok": True, "price": price} if price else {"ok": False}


def test_held_back_shares_are_followed_up(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "DATA_DIR", str(tmp_path))
    practice.update_skipped(skipped_session("2027-01-04", {"SPY": quote(100), "AAPL": quote(50)}))
    assert not list(tmp_path.iterdir())  # nothing held back, nothing written
    v = {"AAPL": "trading halt", "AMD": "fraud"}
    practice.update_skipped(skipped_session("2027-01-04", {"SPY": quote(100), "AAPL": quote(None), "AMD": quote(20)}, v))
    practice.update_skipped(skipped_session("2027-01-06", {"SPY": quote(110), "AAPL": quote(50), "AMD": quote(20)}, v))
    practice.update_skipped(skipped_session("2027-02-03", {"SPY": quote(110), "AAPL": quote(40), "AMD": quote(30)}))
    aapl, amd = store.load("skipped-us")["skipped"]
    assert (aapl["date"], aapl["priceDate"], aapl["price"], aapl["index"], aapl["reason"]) == ("2027-01-04", "2027-01-06", 50, 110, "trading halt")
    assert aapl["after"] == {} and amd["after"] == {"30": {"date": "2027-02-03", "sharePct": 50.0, "indexPct": 10.0, "vsIndexPct": 40.0}}
    practice.update_skipped(skipped_session("2027-04-10", {"SPY": quote(121), "AAPL": quote(25), "AMD": quote(None)}, {"AMD": "again"}, "2027-04"))
    aapl, amd, again = store.load("skipped-us")["skipped"]
    assert aapl["after"]["90"] == {"date": "2027-04-10", "sharePct": -50.0, "indexPct": 10.0, "vsIndexPct": -60.0}
    assert "90" not in amd["after"] and again["month"] == "2027-04" and again["price"] is None
    text = "\n".join(practice_score.skipped_report("us", store.load("skipped-us")))
    assert "After 90 days: 1 of 1 did worse than the index" in text and "proves nothing" in text


# --- scoring ----------------------------------------------------------------------------------------------------

def record(final, trades=None, days=361, main=10500.0, index=105.0, start="2026-12-29"):
    """A practice file whose versions end on `final`; versions trade on different days unless `trades` says otherwise."""
    end = (date.fromisoformat(start) + timedelta(days=days)).isoformat()
    vs = {}
    for i, n in enumerate(practice.VERSIONS):
        k = (trades or {}).get(n, (0 if n == "control" else i, 30))
        vs[n] = {"label": "x", "trades": [{"date": f"2027-{1 + j % 12:02}-{1 + k[0] + j // 12:02}T00:00:00Z", "ticker": "AAPL", "action": "buy", "bucket": "core", "fee": 1.0} for j in range(k[1])]}
    cash = {n: 10000.0 for n in vs}
    return {"start": start, "startedLate": False, "startingCash": 10000.0, "mainStart": 10000.0, "indexStart": 100.0, "versions": vs, "errors": [],
            "history": [{"date": start, "index": 100.0, "main": 10000.0, "versions": cash}, {"date": end, "index": index, "main": main, "versions": {**cash, "control": 10400.0, **final}}]}


def verdicts(data, today=date(2027, 12, 25), main_dates=()):
    return {r["name"]: r for r in practice_score.score(data, main_dates, today)["rows"]}


def test_a_suggestion_needs_every_rule():
    win = {"picks-3": 11000.0}
    v = verdicts(record(win))
    assert v["picks-3"]["suggest"] and [n for n in v if v[n]["suggest"]] == ["picks-3"]
    assert v["picks-8"]["whyNot"] == ["not ahead of the control, main bot, index"]
    for data, today, dates, why in (
        (record(win), date(2027, 11, 30), (), "not a quarterly review week"),
        (record(win, days=349), date(2027, 12, 25), (), "only 349 of 350 days"),
        (record(win, {"picks-3": (1, 19)}), date(2027, 12, 25), (), "only 19 of 20 trades"),
        (record(win, {"picks-3": (0, 30)}), date(2027, 12, 25), (), "only 0 of 10 trades differ"),
        (record({**win, "control": 11000.0}), date(2027, 12, 25), (), "not ahead of the control"),
        (record(win, main=11000.0), date(2027, 12, 25), (), "not ahead of the main bot"),
        (record(win, index=110.0), date(2027, 12, 25), (), "not ahead of the index"),
        (record(win), date(2027, 12, 25), [f"2027-03-0{i}" for i in range(1, 7)], "6 days missing"),
    ):
        r = verdicts(data, today, dates)["picks-3"]
        assert not r["suggest"] and len(r["whyNot"]) == 1 and why in r["whyNot"][0], why
    assert not verdicts(record({"control": 99999.0}))["control"]["suggest"]


def test_the_tool_warns_about_luck_and_changes_nothing(desk, monkeypatch, capsys):
    folder, _ = desk("a")
    practice_score.main(date(2027, 3, 25))
    assert "no practice-us.json yet" in capsys.readouterr().out
    run_days("us", folder, monkeypatch, capsys, days=60, decide=hold_back_first)
    (folder / "practice-asx.json").write_text("{broken")
    before = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
    practice_score.main(date(2027, 3, 25))
    text = capsys.readouterr().out
    assert "5 versions per market were compared, 10 in all" in text and "by luck alone" in text and "a person decides" in text
    assert "cannot be read" in text and "MAY BE SUGGESTED" not in text and "held back on news" in text
    assert before == {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
