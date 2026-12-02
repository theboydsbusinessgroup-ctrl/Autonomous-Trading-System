# ATS Implementation Roadmap

> 2026-11-29: Day Trader Skill is vendored as a paper-only reference for Phases 2–7 (see `docs/integrations/DAY_TRADER_SKILL.md`). No checkbox below is ticked because of it: its pieces are upstream reference code, not the ATS implementations these items describe.

## Phase 0 — Foundation
- [x] Repository created
- [x] Architecture specification
- [x] Risk policy
- [x] Python package skeleton
- [ ] Configuration system
- [ ] Logging and audit framework
- [x] CI test pipeline (domain regression suite)

## Phase 1 — Domain Core
- [x] Instrument model (minimal)
- [ ] Quote/bar models
- [x] Signal model (minimal)
- [x] Trade intent model (minimal)
- [x] Order model (minimal)
- [x] Fill model (minimal)
- [x] Position model (minimal)
- [ ] Portfolio/account model
- [ ] Session model

## Phase 2 — Data
- [ ] Historical data interface
- [ ] Streaming data interface
- [ ] Data normalization
- [ ] Data-quality validation
- [ ] Point-in-time safeguards

## Phase 3 — Research
- [ ] Feature framework
- [ ] Backtest engine
- [ ] Transaction-cost model
- [ ] Slippage model
- [ ] Performance metrics
- [ ] Out-of-sample evaluation
- [ ] Walk-forward evaluation

## Phase 4 — Strategies
- [ ] Momentum
- [ ] Breakout
- [ ] VWAP
- [ ] Mean reversion
- [ ] Trend following
- [ ] Strategy registry

## Phase 5 — Decision & Risk
- [ ] Market regime detection
- [ ] Expected-value model
- [ ] Opportunity ranking
- [ ] Position sizing
- [ ] Risk governor
- [ ] Kill switch

## Phase 6 — Paper Trading
- [ ] Paper broker
- [ ] Simulated fills
- [ ] Position reconciliation
- [ ] Autonomous scheduler
- [ ] Daily reporting

## Phase 7 — Broker Integration
- [ ] Broker abstraction
- [ ] Initial broker adapter
- [ ] Account/position synchronization
- [ ] Order lifecycle handling
- [ ] Live capability feature-flagged OFF

## Phase 8 — Validation
- [ ] Long-duration paper trading
- [ ] Shadow trading
- [ ] Failure injection tests
- [ ] Operational readiness review

## Phase 9 — Micro-Live
- [ ] Explicit live enablement
- [ ] Small capital cap
- [ ] Enhanced monitoring
- [ ] Automatic halt thresholds

## Phase 10 — Expansion
- [ ] Options engine
- [ ] Futures engine
- [ ] Crypto engine (paper-only meme desk + recorder started 2026-12-02, `docs/crypto/`)
- [ ] Additional brokers
- [ ] Advanced statistical/ML models
- [ ] Adaptive strategy allocation
