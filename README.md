# Swing trading bot for Interactive Brokers — measured, not believed

*[Versión en español](README.es.md)*

[![tests](https://github.com/Jhonhu/trading-bot/actions/workflows/tests.yml/badge.svg)](https://github.com/Jhonhu/trading-bot/actions/workflows/tests.yml)

A long-only swing trading bot that runs 24/7 against an **Interactive Brokers
paper account**. It scans a fixed universe of US stocks on daily candles, asks
Claude (Anthropic's LLM) for a go/no-go on the setups that qualify, sizes the
position with a mechanical risk rule, and sends a bracket order **only after a
human approves it on Telegram** (`/execute`).

The interesting part is not the strategy. It is the discipline around it: every
parameter has a measurement behind it, every measurement declares its
prediction before running, and the project's own headline finding is that
**there is no demonstrated edge yet** (see [M-09](docs/MEDICIONES.md)).

> **Not financial advice.** This is a personal engineering project. It trades a
> paper account only; nothing here is a recommendation to buy or sell anything.

---

## What makes it different

- **Walk-forward, not a single backtest.** A backtest that showed +$57,782 turned
  into −$62,199 under walk-forward. Parameters were then chosen on rolling folds
  and evaluated on data the choice never saw. Per-fold re-optimisation was
  measured and *rejected* (it lost out-of-sample, M-02).
- **Honest about contamination.** The reward:risk ratio of 4.0 was picked
  looking at the same data it was measured on (M-11). What holds it up is the
  *ordering* between ratios (monotonic 8 of 8 folds), not the dollar figure.
- **A shadow book reconciled against a twin.** In production, every mechanical
  signal is recorded in a *shadow book* that tracks what the rule would have
  done. Each week an independent re-implementation (the "twin") rebuilds the
  same signals from closed candles and the two are diffed trade by trade —
  candle, reference price, limit, ATR, stop, target, fills and exits. The open
  question for March 2027 is simply: *does production reproduce the twin?*
- **Statistical power, stated up front.** With 16 symbols and ~120 sessions the
  shadow book's edge test has **14% power**; ~260 closed trades (~3 years) are
  needed for 80%. So that test is not used as a gate (M-12).
- **Mutation testing as a habit.** A fix is not accepted until breaking it on
  purpose turns the tests red. A "0 differences" result only counts if the
  comparator has been shown to catch a planted difference.
- **Prediction before measurement.** Each study in
  [`docs/MEDICIONES.md`](docs/MEDICIONES.md) (73 entries) records the expected
  result and the pass/fail criterion *before* the run, then the actual result,
  including the ones that invalidated earlier conclusions.
- **"Couldn't ask" ≠ "nothing there".** Broker queries return `None` when the
  connection is down instead of an empty list, so a missing answer is never
  mistaken for "no positions" or "no protective orders".

## How a decision is made

1. Open position? (prevents stacking)
2. Technical analysis on daily candles — 5 indicators, 3 must be bullish.
3. News (Finnhub) — context for the prompt only, never a gate.
4. Local filter — is it worth spending an LLM call?
5. Claude decides the **action** (buy / wait). Its suggested levels are logged
   but **not used**: in simulation they removed ~63% of the edge (M-47).
6. **Mechanical levels**: stop at 2 × ATR(14), clamped to 1.5–8%, target at
   R:R 4.0; the risk manager validates and sizes at 0.5% of equity per trade.
7. Pattern-day-trader and drawdown gates (5% daily / 15% monthly / 20% total).
8. Human approval on Telegram, then a GTC bracket order (OCA-linked stop and
   target).

## Architecture

```
src/
├── main.py            scheduler, Telegram commands, cycle orchestration
├── broker/            ib_insync connection, session monitor, reconnection
├── analysis/          indicators, confluence, market overview, correlation
├── ai/                Claude analyser (budgeted: ~$15/month cap)
├── risk/              position sizing, limits, drawdown brakes
├── trading/           strategy, orders, position manager, atomic state store
├── backtest/          study engine, walk-forward, replay, shadow book,
│                      reconciliation, statistical "bearability" bar
├── compliance/        append-only trade journal
└── notifications/     Telegram
health_check.py        separate process: watches the gateway, never touches accounts
scripts/               measurements and studies (each one cited by an M-NN entry)
docs/                  architecture, decision logic, order management, measurements
```

Two independent systemd services: the trading bot and a health check, each
writing its own state file so one can crash without silencing the other. IB
Gateway runs in Docker, pinned by digest. See
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Stack

Python 3.13 · `ib_insync` 0.9.86 · Anthropic SDK · Finnhub · pandas / numpy ·
PyYAML · pytest (+ pytest-asyncio, pytest-mock, freezegun) · Docker (IB
Gateway) · systemd on a small Linux VPS. All dependencies pinned in
[`requirements.txt`](requirements.txt).

## Running the tests

No broker, API keys or network needed: IB is replaced by a test double whose
assumptions were checked against a real paper account (M-61).

```bash
python -m venv venv
venv/bin/pip install -r requirements.txt        # Windows: venv\Scripts\pip
venv/bin/python -m pytest tests/ -q             # ~1,640 tests
```

Running the bot itself needs an IB Gateway, a `.env` with credentials (never
committed) and a Telegram bot; see [`docs/DEPLOYMENT_GUIDE.md`](docs/DEPLOYMENT_GUIDE.md).

## Language

Code identifiers, docstrings and documentation are in **Spanish** (the author's
working language). This README is the English entry point; the measurement log
is the place to see how decisions were made.

## Status

Running in production on a paper account. Live trading is deliberately off: no
measurement so far justifies real money (M-09, M-49).

## License

[MIT](LICENSE)
