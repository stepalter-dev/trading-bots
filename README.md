# Claude's Fund: paper-trading bots

A fake-money fund of A$40,000 split into four fixed A$10,000 slices, each run by a scheduled Claude session:

| Slice | Market | Benchmark | Sessions |
|---|---|---|---|
| US stocks | 31 US large caps and ETFs | S&P 500 (SPY) | 10am, 12pm, 2pm, 3pm New York, weekdays |
| ASX stocks | 31 ASX large caps | ASX 200 (STW) | 11am, 12pm, 2pm, 3pm Sydney, weekdays |
| Crypto | 18 major coins | Bitcoin | 02:00, 08:00, 14:00, 20:00 UTC, every day |
| VC Scout | Early-stage startups | none (scored on forecasts) | Monday 10am Sydney |

Live dashboard: <https://bots.bw8.dev>. Nothing here trades real money.

## How a session works

1. A Claude routine clones this repository and runs `python3 -m bot.session prepare <market>`. That checks the schedule (wrong hour, weekend, closed market or duplicate run prints `SKIP:`), fetches prices and prints a briefing: rules, holdings, watchlist with trend and momentum, track record and alternative-data signals.
2. Claude researches the news and writes a decision (JSON).
3. `python3 -m bot.session apply <market> decision.json` hands it to the referee, saves the data file, posts trades to Discord and pushes to `main`.

Claude only proposes. `bot/engine.py` is a deterministic referee that enforces every rule in code.

## The rules (adopted 2026-09-25, chosen by the backtest in `BACKTEST.md`)

- **Core-satellite:** 60% of each slice sits in its benchmark (the index anchor), rebalanced only outside 55-65%. Crypto holds 30% instead while Bitcoin is below its 200-day average.
- **Active positions:** at most 35% of the slice in total and 12% per position, with at least 5% in cash.
- **Every buy** needs a target, a stop and a probability. The referee requires 2:1 reward-to-risk and a positive expected value after fees, and only buys above the 200-day average.
- **Trading less:** at most 2 trades per session, a 14-day minimum hold (stops and reached targets excepted), and new buys capped at 30% of the slice per 30 days. Day-trading is paused.
- **Share splits:** when the price source lists a split or consolidation, `bot/splits.py` rescales the shares, cost and stop once, so the value stays the same. A price fall without a listed split is treated as a real fall.
- **Costs:** every fill pays modelled slippage and broker fees, so all results are after costs.

Changes since adoption are logged in `docs/data/fund.json` under `rules.changes`. A quarterly review (`tools/review.py`, run by its own routine) judges each slice against criteria written down before the period began.

## Practice versions

Beside each share market's main bot, five pretend copies run the same rules with exactly one setting changed: 3 or 8 shares instead of 5, an emergency stop at 20% or 35% instead of 25%, or selling anything outside the top 5 instead of the top 10. `bot/practice.py` lists them with the reason for each.

- They are plain code that runs after the main bot has saved, on the same prices, with the same costs, index anchor and opening money. They never affect the main bot, and an error in them cannot stop a session.
- They ignore the main bot's news hold-backs. That is a second difference, so each is compared with a `control` copy: the main rules, unchanged, also without hold-backs.
- Shares the main bot held back are logged with the reason, then compared with the index after 30 and 90 days.
- `python tools/practice_score.py` shows the standings. It may suggest a version only in a quarterly review week, after at least 350 days and 20 share trades (10 of them different from the control's), and only if it is ahead of the control, the main bot and the index after costs. With this many versions one can win by luck, and the tool changes nothing: a person decides.
- `python tools/replay.py us` (or `asx`) replays them on past prices. Today's watchlist flatters the past.

## Three bots side by side

`bot/styles.py` runs two extra pretend bots after each session of the US, ASX and crypto bots, on the same prices and with the same costs. They never affect the main bot.

- **Aggressive day trader** (A$3,000 a market): always all in, and it learns. After every session `bot/daytrader.py` scores 36 ways of trading (six ideas about what to buy, one to five bets, swapped or held for the day) on what each would have made after costs, and each day it trades the one that has been working best. Its opening scores come from about two years of past hourly prices (`tools/daytrader_history.py`). At A$10,000 the winnings go into a fund that is never traded and it starts again with A$3,000. It stops below 5% of its opening money but keeps learning. In a fair replay of those two years it never reached the goal and lost its money in all three markets, more slowly than with fixed rules.
- **Extremely cautious** (A$10,000 a market): 40% in the index fund, 10% while that is below its 200-day average, the rest in cash. For crypto, 15% in Bitcoin, or none.

The dashboard's "Three bots" view reads `docs/data/styles-*.json`.

## Layout

- `bot/` - the engine: `session.py` (entry point), `core.py` (session lifecycle), `engine.py` (referee), `edge.py` (odds check and stops), `brain.py` (prompt and briefing), `learning.py` (trade journal and scorecard), `signals.py` (insider trades, Wikipedia attention, GitHub activity, Coinbase rank), `vc.py` (VC Scout), `prices.py`, `notify.py` (Discord), `markets.py` (watchlists and settings), `practice.py` (practice versions), `splits.py` (share splits).
- `docs/` - the dashboard (GitHub Pages) and the data files in `docs/data/` (`practice-*.json` and `skipped-*.json` belong to the practice versions).
- `tools/` - `backtest.py`, `replay.py`, `review.py`, `practice_score.py`, `backup.py` and the one-off migration scripts.
- `tests/` - run with `python -m pytest -q tests`.
- `alt-github-actions/` - a parked alternative that runs on GitHub Actions with the paid Anthropic API instead of routines.

## Private settings

Nothing secret lives in this repository. The routines provide these as environment variables:

- `DISCORD_WEBHOOK` - where trades are posted.
- `BOT_CONTACT` - a contact address that SEC EDGAR requires for the insider-trade signal. Without it, that signal is skipped.
- `BACKUP_DEST` - only for `tools/backup.py`, when it is not run from inside the backup folder.
