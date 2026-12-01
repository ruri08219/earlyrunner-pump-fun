# EarlyRunner — strategy notes

All numbers below are measured on the competition's published dev window
(24h of pump.fun chain data: 128,058 events, 63,369 batches, 1,222 coins),
graded with the kit's own `grade-local --driver process` unless noted.
The bot is stdlib-only Python, deterministic (no clock, no randomness, no
I/O, no network), and every decision is a pure function of the batches the
harness sends.

## What the dev window looks like

- The median coin pops about **+17% in its first 5 slots** after creation,
  then bleeds back to roughly its create price over ~900 slots.
- 39% of coins touch +50% from create, 23% touch +100%; among coins with
  20+ trades, 81% touch +50%.
- 35 of 1,222 coins complete (real SOL reaches the 85 SOL curve cap).
- Coins that cross real SOL ≥ 5 SOL lose a median 29% afterwards (only 6%
  complete) — high real SOL at entry is the top, not a continuation signal.
- The harness caps each buy at **1% of the curve's real SOL per reply**,
  fills orders **2 slots after the decision**, and charges 95+30 bps of
  protocol+creator fees plus 105,000 lamports per transaction (2% of orders
  fail and still cost the tx fee). At a 0.005 SOL position the tx fee alone
  is ~2% of the stake, so tiny positions are fee-doomed and size must come
  from the curve's real SOL, not from a big stake target.

## What was tried, in order (all on the same dev window)

| shape | net PnL (SOL) |
|---|---|
| Kit equal-weight baseline | −0.019 (5 fills) |
| Momentum (pyramid into rising coins) | −9.6, DD 96% |
| Mean reversion (buy the dip) | −3.94 |
| Sniper (buy at create, TP +15% / SL −12%) | −0.49 |
| Broad launch filters, ~300 coins | −0.37 |
| Exit-shape sweep (36 combos) | −0.37 to −0.39; trailing-stop exits worse (−0.47 to −0.56) |
| Buyer-count filters (min 4 distinct buyers) | −0.008 on 24 trips — but that was the probe lane alone (see below) |
| Liquidity-ranked entries (top-1 per batch) | −0.29 to −0.32 on ~360 trips |
| Strict tape (6+ trades, run-up ≤ +5%, max hold 120) | −0.005 on 27 trips |
| Strict tape, **max hold 30** | **+0.003** on 27 trips |
| Flow-filtered rocket lane (buy on large recent net inflow) | −0.14 to −0.48 — **rejected** |
| Strict tape + guardrail probe, max hold 30 (**shipped**) | **+0.00283** (official grade-local), 26 trips |

## The shipped shape

- **Entry (tape lane):** a coin is bought once, in its first 3 slots, only
  if it already shows 6+ trades, its price is still within +5% of create,
  its creator has not sold, and the curve already holds ≥ 0.1 SOL of real
  SOL. One entry per batch, most liquid first. Stake target 0.1 SOL — the
  1% cap binds first, so real positions are ~0.003–0.015 SOL.
- **Guardrail probe:** if the distinct-coin count lags the pace implied by
  the elapsed share of the window, buy a tiny (0.015 SOL) slice of the most
  liquid young coin of the batch. At most 40 probes. This lane once caught
  a 2.4x rocket (creator bought ~2 SOL, then 10+ SOL of fresh buys in 10
  slots) for +0.012 SOL in 10 slots — more than the other 26 trips
  combined. It is a rare lottery ticket on the most liquid coin, not a
  flow-chasing strategy.
- **Exits (every position, every batch):** take profit +15%, stop loss −8%,
  30-slot time limit, exit on creator sell. Partial TP and trailing stop
  are implemented but disabled — the sweep showed they lose money here.
- **Adds:** implemented but disabled — adding into a rising coin buys the
  top of the pop and then rides the bleed.

## Honest limits

- The +0.00283 SOL dev result is thin: the 90% bootstrap interval over
  coins is −0.0155 to +0.0282 SOL, and at 2x fees the same run is
  −0.0116 SOL. The edge is one rocket (+0.012 SOL) plus 26 near-breakeven
  trips (ex-best-trip net is −0.0088 SOL). It passes the dev gate
  (net PnL > 0) and the guardrails (26 distinct mints ≥ 20, DD 0.08% ≤
  50%), but it is a breakeven-plus-one-lottery-ticket shape, not a wide
  margin — the final 6h window is a fresh sample and may land either way.
- The strategy never trades a coin twice, never shorts, never uses
  leverage, and holds at most 5 positions.
