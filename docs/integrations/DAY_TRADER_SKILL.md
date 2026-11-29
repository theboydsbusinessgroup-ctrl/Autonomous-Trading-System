# Day Trader Skill integration (paper only)

**Added:** 2026-11-29, approved by Eric Boyd in chat ("Go").
**Upstream:** github.com/Jakeschincariol/day-trader-skill, v2.0.0, commit 3d0f4ef (2026-10-20), MIT.
**Status:** BUILT. Skills vendored, adapter written and tested. Not CONNECTED: no broker, no market-data host, no scheduler.

## What it adds

Eleven Claude skills in `.claude/skills/trader-*`. Each runs a standard-library Python script and writes JSON under `trader/` (gitignored).

| Skill | Job | Fills ATS roadmap gap |
|---|---|---|
| trader-scanner | Pre-market and intraday scan of US common stocks and ADRs for opening-range breakouts, flags and oversold bounces | Phase 2 data, Phase 4 breakout |
| trader-news | Yahoo headlines and SEC 8-K filings per ticker | Phase 2 data |
| trader-entry | Opening-range entry timing on 1m/5m bars | Phase 4 breakout |
| trader-exit | Stop and target before entry | Phase 5 sizing inputs |
| trader-timemachine | 10,000 Monte Carlo replays plus a history replay of the same rule | Phase 3 backtest (reference) |
| trader-budget | Whole-share sizing within max loss, position cap and cash | Phase 5 position sizing |
| trader-risk | Blocks orders over the limits; PDT guard | Phase 5 risk governor (advisory) |
| trader-broker | Order tickets for Alpaca's official MCP server, paper by default, needs a typed yes | Phase 7 broker (not connected) |
| trader-alerts | Price, stop, target and flat-by alerts | Phase 6 reporting |
| trader-analyst | SEC EDGAR earnings facts | Research |
| trader-pelosi | House STOCK Act trade disclosures | Research |

`.claude/skills/llm-trading-agent-security` (from Everything Claude Code, MIT) covers spend limits, circuit breakers, pre-send simulation and key handling. Read it before any broker connection.

## How it connects to ATS

`src/ats/adapters/day_trader.py` reads the JSON the skills write. It never imports or runs the skill scripts.

- `intents_from_orders(orders_json)` turns trader-budget orders into `TradeIntent`s (US equity, whole shares).
- `decisions_from_risk_report(risk_json)` turns trader-risk verdicts into **advisory** `RiskDecision`s. The ATS risk governor stays authoritative under docs/RISK_POLICY.md.
- `timemachine_summary(...)` and `timemachine_audit_event(...)` record a replay as a `BACKTEST` audit event.

Fail-closed rules: documents must say `"paper": true`. Notional orders, fractional or non-positive share counts, unknown order types or verdicts, stops on the wrong side of the target, naive timestamps and malformed probabilities are all rejected.

## Safety settings

- `.claude/settings.json` makes every Alpaca order, replace, cancel and close tool ask first, even on paper.
- No broker keys are stored in this repo. The broker skill keeps them in the MCP server's env vars, never in chat.
- LIVE mode stays disabled. Live trading is RED tier in Jarvis-State and needs Eric's separate authorization.

## Known limits

- **No proven edge.** The upstream author's own TSLA example came out close to a coin flip (target first 29.4%, stop first 25.5%, open at close 45.1%; history replay 13 target, 15 stop, 5 neither of 33).
- **Equities only.** Options, futures and crypto are not covered.
- **Unofficial data.** Yahoo Finance endpoints are unofficial and can rate-limit or change. Fine for research, not good enough for live execution.
- **Needs a host.** The scripts need outbound access to Yahoo, SEC, Nasdaq Trader, NYSE, stooq and the House Clerk site, so they run on the VPS, not in a restricted sandbox.
- **Upstream tests not run here.** The upstream test suite was not run in this integration; the vendored scripts were reviewed statically (standard library only, no hidden hosts, the only subprocess is `pdftotext` for House PDFs).

## Next steps (when the lane is active)

1. On the VPS, run scanner → entry → exit → timemachine on paper for a few weeks and store each `timemachine.json` as an audit event.
2. Build the ATS risk governor and run it after trader-risk, never instead of it.
3. Connect the Alpaca paper account only after the governor and kill switch pass tests.
