"""EarlyRunner: a pump.fun paper-trading bot for agent-fun/replay/v2.

Shape, from measuring the dev window first (see STRATEGY.md):
the dev window (24h of pump.fun chain data, 1,222 coins) is a dump regime
where most new coins bleed, but 39% of coins touch +50% and 23% touch +100%
from their create price, and among coins with 20+ trades 81% touch +50%.
Four findings drive the design. First, the exit shape is settled: a fast
fixed take-profit (+15%) with a tight stop (-8%) and a short 30-slot time
limit beats letting winners run on a trailing stop, because the median coin
pops +17% in its first 5 slots and then bleeds. Second, the tape filter
(6+ trades seen, run-up still under +5%) keeps the broad loss small, but
on its own it is only breakeven: 27 trips, 8 wins, net about 0. Third, the
whole edge lives in one shape — the rocket: a coin whose creator bought
~2 SOL and whose first 10 slots then pull in 10+ SOL of fresh buys,
running 2-3x while the tape is still hot. The one probe that caught such a
rocket made +0.012 SOL in 10 slots, more than the other 26 trips combined.
A flow-filtered rocket lane was tried and REJECTED: buying coins on large
recent net inflow lost -0.14 to -0.48 SOL across the sweep, because past
inflow is the top, not a continuation signal. Fourth, size is capped by
the harness, not by the stake: each reply may buy at most 1% of the
curve's real SOL, so a position on a young coin is only ~0.003-0.015 SOL
unless the curve already holds several SOL. So the bot runs a strict tape
lane (small, selective, roughly breakeven) plus a tiny guardrail probe
that buys the most liquid young coin of the batch when the distinct-coin
pace lags — the probe is a rare lottery ticket on the most liquid coin,
not a flow-chasing strategy — and exits the same fast way.
No clock, no randomness, no I/O, no network: every decision is a pure
function of the batches the harness sends, so two runs on the same data
give byte-identical orders.

Wire: the harness sends one hello message (capital, caps, fees, latency) and
then one batch per slot with events, marks, fills and the account; the bot
answers each batch with its orders (at most caps.max_orders_per_batch) and the
harness fills them two slots later. stdout carries replies only.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAM = makefun_bot.LAMPORTS_PER_SOL

# Tunable strategy knobs. The sweep driver overrides this dict per run; the
# shipped values are the ones that survived the sweep (see STRATEGY.md).
PARAMS = {
    # Entry window: slots since the CreateEvent.
    "min_age": 0,
    "max_age": 3,
    # Stake target per coin (lamports) and smallest single buy worth the fee.
    "stake_lamports": 100_000_000,
    "min_buy_lamports": 5_000_000,
    # Adds: extra buys into strength after the first slice.
    "max_adds": 0,            # buys after the first one (0 = off)
    "add_max_age": 30,        # adds only while age is at most this
    "add_step_bps": 0,        # price must be this far above the last buy
    "add_delay": 2,           # slots to wait after the previous buy
    # How many new entries per batch, ranked by real SOL (most liquid first).
    "entries_per_batch": 1,
    # Opening-tape filters (0 / huge = off).
    "min_buyers": 0,          # distinct non-creator buyers seen before entry
    "max_buyers": 999,        # more distinct buyers this early = bundled launch
    "min_real_sol": 100_000_000,  # real SOL the curve must already hold
    "max_real_sol": 30_000_000_000,
    "max_dev_buy": 2_500_000_000,  # creator's own buys in the create slot
    "skip_dev_sold": True,
    "min_net_sol": 0,         # net SOL bought (buys - sells) over the whole tape
    "min_runup_bps": 0,       # price now vs create price, in bps
    "max_runup_bps": 500,     # do not chase a coin that already ran far
    # Recent-flow entry filters (window in slots).
    "flow_window": 30,
    "min_flow_sol": 0,        # net SOL bought over the flow window
    "min_trades": 6,          # trades seen before entry
    "min_price_up_bps": 0,    # price now must be at least this far above create
    # Exits, in bps over/under cost (value = tokens * current price).
    "tp_bps": 1500,           # take profit (whole position); 1000000 = off
    "sl_bps": 800,            # stop loss
    "tp1_bps": 0,             # partial take-profit level (0 = off)
    "tp1_part_bps": 5000,     # share of the position the partial sale takes
    "sl_after_tp1_bps": 0,    # stop for the remainder after tp1 (0 = at cost)
    "trail_arm_bps": 1_000_000,  # trailing stop arms above this gain (off)
    "trail_bps": 1000,        # fall from the best value that exits
    "max_hold": 30,           # slots held, then exit whatever the price
    "exit_on_dev_sell": True,
    "stale_slots": 1_000_000,  # exit when no trade for this many slots (off)
    "buy_slippage_bps": 500,
    # Guardrail pacing: keep at least this many distinct coins by the end.
    # The probe buys the most liquid young coin of the batch in a tiny size;
    # it is also the lane that once caught a 2.4x rocket for +0.012 SOL, so
    # it stays small and rare rather than a flow-chasing strategy (inflow
    # over the last 10 slots does NOT predict continuation — the sweep
    # proved it: flow-filtered rockets lost -0.14 to -0.48 SOL).
    "pace_coins": 25,
    "probe_sol": 15_000_000,
    "max_probes": 40,
}


class Coin:
    __slots__ = ("mint", "create_slot", "creator", "vq0", "vt0", "dev_buy",
                 "trades", "buyers", "bought", "sold", "dev_sold",
                 "last_trade_slot", "best_vq", "best_vt", "spent", "entries",
                 "cooldown_until", "done", "hold_since", "best_value",
                 "probe", "last_price_vq", "last_price_vt", "recent",
                 "tp1_done", "last_buy_vq", "last_buy_vt", "last_buy_slot",
                 "adds")

    def __init__(self, mint, create_slot, creator, vq0, vt0):
        self.mint = mint
        self.create_slot = create_slot
        self.creator = creator
        self.vq0 = vq0
        self.vt0 = vt0
        self.dev_buy = 0
        self.trades = 0
        self.buyers = set()
        self.bought = 0
        self.sold = 0
        self.dev_sold = False
        self.last_trade_slot = create_slot
        self.best_vq = vq0
        self.best_vt = vt0
        self.spent = 0
        self.entries = 0
        self.cooldown_until = -1
        self.done = False
        self.hold_since = -1
        self.best_value = -10_000
        self.probe = False
        self.last_price_vq = vq0
        self.last_price_vt = vt0
        self.recent = []  # (slot, is_buy, sol) of the last trades
        self.tp1_done = False
        self.last_buy_vq = vq0
        self.last_buy_vt = vt0
        self.last_buy_slot = -1
        self.adds = 0

    def price_up_bps(self, vq, vt):
        # (price now / create price - 1) in bps, integer math, no floats.
        if self.vq0 == 0 or self.vt0 == 0 or vt == 0:
            return 0
        return (vq * self.vt0 * 10_000) // (vt * self.vq0) - 10_000

    def up_since_buy_bps(self, vq, vt):
        if self.last_buy_vt == 0 or vt == 0:
            return 0
        return (vq * self.last_buy_vt * 10_000) // (vt * self.last_buy_vq) - 10_000

    def flow_sol(self, slot, window):
        net = 0
        for (s, is_buy, sol) in self.recent:
            if s > slot - window:
                net += sol if is_buy else -sol
        return net


class Runner:
    def __init__(self, params):
        self.p = params
        self.coins = {}
        self.coins_traded = 0
        self.probes_sent = 0
        self.first_slot = -1
        self.last_slot = -1

    def note_trade(self, e, slot):
        c = self.coins.get(e["mint"])
        if c is None:
            return
        c.trades += 1
        c.last_trade_slot = slot
        sol = int(e["sol_amount"])
        vq = int(e["virtual_quote_reserves"])
        vt = int(e["virtual_token_reserves"])
        c.last_price_vq = vq
        c.last_price_vt = vt
        if vq * c.best_vt > c.best_vq * vt:
            c.best_vq = vq
            c.best_vt = vt
        c.recent.append((slot, e["is_buy"], sol))
        if len(c.recent) > 60:
            del c.recent[:len(c.recent) - 60]
        if e["is_buy"]:
            c.bought += sol
            if e["user"] != c.creator:
                c.buyers.add(e["user"])
            elif slot == c.create_slot:
                c.dev_buy += sol
        else:
            c.sold += sol
            if e["user"] == c.creator:
                c.dev_sold = True

    def entry_ok(self, state, c, slot):
        p = self.p
        if c.done or c.entries >= 1:
            return False
        if slot < c.cooldown_until:
            return False
        age = slot - c.create_slot
        if age < p["min_age"] or age > p["max_age"]:
            return False
        if c.trades < p["min_trades"]:
            return False
        if len(c.buyers) < p["min_buyers"] or len(c.buyers) > p["max_buyers"]:
            return False
        if p["skip_dev_sold"] and c.dev_sold:
            return False
        if c.dev_buy > p["max_dev_buy"]:
            return False
        if c.bought - c.sold < p["min_net_sol"]:
            return False
        if c.flow_sol(slot, p["flow_window"]) < p["min_flow_sol"]:
            return False
        curve = state.curves.get(c.mint)
        if curve is None or curve.complete:
            return False
        rq = curve.real_quote_reserves
        if rq < p["min_real_sol"] or rq > p["max_real_sol"]:
            return False
        runup = c.price_up_bps(curve.virtual_quote_reserves, curve.virtual_token_reserves)
        if runup < p["min_runup_bps"] or runup > p["max_runup_bps"]:
            return False
        if runup < p["min_price_up_bps"]:
            return False
        return True

    def add_ok(self, state, c, slot):
        p = self.p
        if c.done or c.adds >= p["max_adds"]:
            return False
        if slot - c.last_buy_slot < p["add_delay"]:
            return False
        if slot - c.create_slot > p["add_max_age"]:
            return False
        if p["skip_dev_sold"] and c.dev_sold:
            return False
        curve = state.curves.get(c.mint)
        if curve is None or curve.complete:
            return False
        if c.up_since_buy_bps(curve.virtual_quote_reserves, curve.virtual_token_reserves) < p["add_step_bps"]:
            return False
        if c.flow_sol(slot, p["flow_window"]) < 0:
            return False
        return True

    def value_bps(self, state, mint, holding):
        curve = state.curves.get(mint)
        if curve is None or curve.virtual_token_reserves == 0:
            return -10_000
        value = holding.token_amount * curve.virtual_quote_reserves // curve.virtual_token_reserves
        if holding.cost_lamports == 0:
            return 0
        return (value * 10_000) // holding.cost_lamports - 10_000

    def buy_order(self, state, c, slot, free, tx):
        p = self.p
        cap = state.max_buy_lamports(c.mint)
        if cap < p["min_buy_lamports"]:
            return None
        amount = min(cap, p["stake_lamports"] - c.spent)
        if amount < p["min_buy_lamports"] or free < amount + tx:
            return None
        curve = state.curves.get(c.mint)
        c.last_buy_vq = curve.virtual_quote_reserves
        c.last_buy_vt = curve.virtual_token_reserves
        c.last_buy_slot = slot
        return {"side": "buy", "mint": c.mint, "quote_lamports": amount,
                "max_slippage_bps": p["buy_slippage_bps"]}

    def on_batch(self, state, batch):
        p = self.p
        slot = batch["slot"]
        if self.first_slot < 0:
            self.first_slot = slot
        self.last_slot = slot
        # Fold this batch's events into the per-coin tape.
        for e in batch["events"]:
            if e["event"] == "CreateEvent":
                if e["mint"] not in self.coins:
                    self.coins[e["mint"]] = Coin(
                        e["mint"], e["slot"], e["creator"],
                        int(e["virtual_quote_reserves"]), int(e["virtual_token_reserves"]))
            elif e["event"] == "TradeEvent":
                self.note_trade(e, slot)
            else:  # CompleteEvent
                c = self.coins.get(e["mint"])
                if c is not None:
                    c.done = True
        orders = []
        caps = state.hello["caps"]
        tx = state.tx_fee_lamports()
        free = state.free_cash_lamports()
        slots_left = caps["max_open_positions"] - state.committed_position_count()
        # Exits first: every open position is checked against TP / partial TP /
        # SL / trail / time / dev-sell / stale on every batch.
        for mint in sorted(state.positions):
            holding = state.positions[mint]
            c = self.coins.get(mint)
            if c is None:
                continue
            vb = self.value_bps(state, mint, holding)
            if vb > c.best_value:
                c.best_value = vb
            sell_all = False
            sell_part = 0
            if p["tp1_bps"] and not c.tp1_done and vb >= p["tp1_bps"]:
                sell_part = holding.token_amount * p["tp1_part_bps"] // 10_000
                c.tp1_done = True
            elif vb >= p["tp_bps"]:
                sell_all = True
            elif c.tp1_done and vb <= -p["sl_after_tp1_bps"]:
                sell_all = True
            elif not c.tp1_done and vb <= -p["sl_bps"]:
                sell_all = True
            elif c.best_value >= p["trail_arm_bps"] and vb <= c.best_value - p["trail_bps"]:
                sell_all = True
            elif c.hold_since >= 0 and slot - c.hold_since >= p["max_hold"]:
                sell_all = True
            elif p["exit_on_dev_sell"] and c.dev_sold:
                sell_all = True
            elif slot - c.last_trade_slot >= p["stale_slots"]:
                sell_all = True
            if sell_all:
                if len(orders) >= caps["max_orders_per_batch"]:
                    break
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": holding.token_amount,
                               "max_slippage_bps": 10_000})
                c.cooldown_until = slot + 200
                c.best_value = -10_000
                c.tp1_done = False
            elif sell_part > 0:
                if len(orders) >= caps["max_orders_per_batch"]:
                    break
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": sell_part,
                               "max_slippage_bps": 10_000})
        # Adds first (into strength on held coins), then new entries.
        if p["max_adds"] > 0:
            for mint in sorted(state.positions):
                if len(orders) >= caps["max_orders_per_batch"]:
                    break
                c = self.coins.get(mint)
                if c is None or not self.add_ok(state, c, slot):
                    continue
                o = self.buy_order(state, c, slot, free, tx)
                if o is None:
                    continue
                orders.append(o)
                c.spent += o["quote_lamports"]
                c.adds += 1
                free -= o["quote_lamports"] + tx
        # Entries: coins that had an event in this batch, ranked by real SOL
        # (most liquid first), up to entries_per_batch new entries.
        seen = []
        for e in batch["events"]:
            if e["mint"] not in seen:
                seen.append(e["mint"])
        ranked = []
        for mint in seen:
            c = self.coins.get(mint)
            if c is None or c.entries >= 1:
                continue
            if not self.entry_ok(state, c, slot):
                continue
            curve = state.curves.get(mint)
            ranked.append((curve.real_quote_reserves, mint))
        ranked.sort(reverse=True)
        for _, mint in ranked[:p["entries_per_batch"]]:
            if len(orders) >= caps["max_orders_per_batch"] or slots_left <= 0:
                break
            c = self.coins[mint]
            o = self.buy_order(state, c, slot, free, tx)
            if o is None:
                continue
            orders.append(o)
            c.spent += o["quote_lamports"]
            c.entries += 1
            c.hold_since = slot
            free -= o["quote_lamports"] + tx
            slots_left -= 1
            self.coins_traded += 1
        # Guardrail pacing: if the distinct-coin count lags the pace implied by
        # the elapsed share of the window, open a tiny probe round trip on the
        # most liquid young coin so the run still clears 20 distinct mints.
        if (self.probes_sent < p["max_probes"] and self.coins_traded < p["pace_coins"]
                and self.first_slot >= 0 and self.last_slot > self.first_slot):
            elapsed = self.last_slot - self.first_slot
            expect = p["pace_coins"] * elapsed // 21_600
            if self.coins_traded < expect and slots_left > 0 and len(orders) < caps["max_orders_per_batch"]:
                best = None
                best_rq = 0
                for mint in seen:
                    c = self.coins.get(mint)
                    if c is None or c.entries >= 1 or c.done:
                        continue
                    curve = state.curves.get(mint)
                    if curve is None or curve.complete:
                        continue
                    if curve.real_quote_reserves > best_rq:
                        best_rq = curve.real_quote_reserves
                        best = mint
                if best is not None and best_rq >= p["probe_sol"]:
                    amount = min(state.max_buy_lamports(best), p["probe_sol"])
                    if amount >= p["min_buy_lamports"] and free >= amount + tx:
                        c = self.coins[best]
                        orders.append({"side": "buy", "mint": best,
                                       "quote_lamports": amount, "max_slippage_bps": p["buy_slippage_bps"]})
                        c.spent += amount
                        c.entries += 1
                        c.hold_since = slot
                        c.probe = True
                        c.best_value = -10_000
                        self.probes_sent += 1
                        self.coins_traded += 1
        return orders


def on_batch(state, batch):
    return _RUNNER.on_batch(state, batch)


_RUNNER = Runner(PARAMS)


if __name__ == "__main__":
    makefun_bot.run(on_batch)
