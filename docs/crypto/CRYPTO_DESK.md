# Crypto desk (paper only)

`src/ats/crypto/` is a Solana memecoin desk with a market-regime filter. It is
**PAPER ONLY**: there is no code path that places an order, signs a
transaction, holds a key or touches a wallet. Going live needs Eric's separate
written authorization (README, RISK_POLICY) plus a venue adapter that does not
exist yet.

It started from a 20-page "Grok Bot Trading Desk" prompt shared on X
(2026-12-02). We kept its best ideas and fixed what made it unsafe or
misleading.

## What we kept
- Kills before scores: liquidity floor, pool age, top-10 concentration, late
  chase (+200% in 1h). Missing data never counts as a pass.
- Rug audit: mint and freeze authority revoked, LP locked, no Token-2022 fee,
  hook, permanent delegate or non-transferable flag, dev and insider holdings.
- Exits that only ever tighten: a stop set at the buy, half out at the take,
  a trailing stop on the rest, a "dead money" clock.
- A market mode (GREEN, QUIET, RED) that trades smaller in fear.
- Every setting in one place with a range; nothing can loosen a rule past it.

## What we changed, and why
| Their version | Ours | Why |
|---|---|---|
| Every link carries the author's FOMO referral code; Step 1 is signing up through it | No venue and no referral code. A venue is a later adapter Eric picks | The prompt was a signup funnel |
| Replays without fees or slippage, on coins that already trended | Fees, slippage and price impact on both sides; pools from the PumpSwap pool lists (including dead and rugged ones), not just winners | Trending-only replays are survivorship bias |
| Stop and take checked in whatever order looks best | Pessimistic: a candle that touches both is a stop; a gap through the stop fills at the open | Honest intrabar handling |
| No comparison to chance | Random-entry baseline on the same coins with the same exits | Win rate means nothing without a baseline |
| No out-of-sample check | First half vs second half of trades, in time order, plus a bootstrap interval on the average trade | Catches luck and overfitting |
| Risk 3% of cash per stop | 2% default, 3% hard max, plus a daily loss stop and a 20% drawdown halt (kill switch) | A losing streak of 10 at 3% costs 26% |
| Grok, a browser and a webhook clicking buttons | Deterministic Python, stdlib only, unit-tested | Rules are code, not chat |

## Commands
```bash
PYTHONPATH=src python -m ats.crypto market           # BTC/SOL moves, Fear & Greed, mode
PYTHONPATH=src python -m ats.crypto scan --pages 2   # live new pools: every kill with its reason
PYTHONPATH=src python -m ats.crypto collect --pages 10
PYTHONPATH=src python -m ats.crypto backtest --out data/crypto/report.json
```
Data is cached in `data/crypto/` (git-ignored). Sources are free and keyless:
GeckoTerminal, DexScreener, RugCheck, GoPlus, Hyperliquid info API,
alternative.me Fear & Greed, CoinGecko.

## Known limits of the replay
- GeckoTerminal has no free "all pools created on day X" list, so the sample is
  the most-traded PumpSwap pools of the last ~3 days. That includes rugs and
  dead coins, but it is still tilted toward coins that got attention. A forward
  recorder (snapshot `new_pools` every few minutes on an always-on host) is the
  unbiased fix; it needs the VPS.
- Candles have no holder, buyer or audit data, so the replay checks price and
  volume rules only. Real nights skip more coins.
- Liquidity history isn't in candles; impact is costed as if every pool sat at
  the $20K floor.

## Results
See `docs/crypto/BACKTEST_2026-12-02.md`.
