"""Hybrid momentum sniper for the $2 Six-Hour Pump.fun Paper Trading sprint.

Two entry legs, one shared exit engine, all on the kit's dev window
(1222 coins, 24 h of pump.fun bonding-curve events):

Leg A — launch sniper (from the eager-stork reference): buy each coin ONCE,
as early as the size cap allows (the first batch whose real-quote reserves
let us buy >= 0.01 SOL). The launch pump is the only move that survives the
2-slot fill latency. Small fixed stake so one dead coin cannot hurt; at most
the 5 open positions the caps allow, so capital cycles through many coins.
Coins whose very first trade is huge (>= 1 SOL) are skipped: the launch
already spiked and the fill would be dear.

Leg B — second-leg rider (from the jackxyz72 reference): a coin whose real
SOL first crosses 5 SOL arms for entry; buy once, no earlier than 120 slots
after the crossing (the first dump has to play out), only if it still holds
at least 5 SOL of real reserves, its price still sits at or above its
crossing price, and net SOL flow over the last 60 slots is still positive.
By then most of the cohort has already failed, so the filter does the
selecting.

Exits (both legs): take profit at +18%, stop out at -15%, a trailing stop
that arms at +10% and exits on a 5% pullback from the peak, and a max-hold
time exit (150 slots leg A, 1200 slots leg B) so a flat loser never sits
through the close. Sells are the full position, wide-open slippage (a
rejected sell in a crash is worse than a bad fill). One buy per mint ever,
no re-entry, no pyramid. Leg A only decides a coin within 5 slots of its
CreateEvent: a coin whose size cap is not reachable while it is still fresh
is not chased later.

Risk controls: fixed stakes (0.15 SOL leg A, 0.20 SOL leg B — the size cap
of 1% of real reserves binds first on most coins, so the stake is a ceiling
that only bites on liquid coins) against 10 SOL of capital; at most 5 open
entries while mark-to-market equity sits more than 15% below its peak
(exits keep running). Round trips are >= 0.01 SOL and the bot trades far
more than the 20-coin guardrail minimum. Fees are ~2.9% a round trip, so
the tight exits keep the bot near break-even on price and let the rare
2-5x launch pay for the losers.

All arithmetic is integer (prices are (vq, vt) reserve pairs, gains in
bps), so the two graded executions agree byte for byte. No randomness, no
clock, no network, no files: only the hello/batch/done stream on
stdin/stdout. Parameters live in PARAMS below; PUMP_* environment variables
override them for local tuning only (the graded run sets none, so the
defaults below are what is scored).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script directory off sys.path)

LAMPORTS_PER_SOL = makefun_bot.LAMPORTS_PER_SOL
BPS = 10_000


def _env_int(name, default):
    try:
        return int(os.environ[name])
    except (KeyError, ValueError):
        return default


# --- strategy parameters (tuned on the kit's dev window; see README.md) ---
PARAMS = {
    # leg A: launch sniper
    "stake_a": _env_int("PUMP_STAKE_A", 150_000_000),       # 0.15 SOL per coin
    "min_first_trade": _env_int("PUMP_MIN_FIRST", 0),        # 0 = no floor
    "max_first_trade": _env_int("PUMP_MAX_FIRST", 1_000_000_000),  # skip >= 1 SOL first buys
    "max_entry_age_a": _env_int("PUMP_MAX_AGE_A", 5),        # decide within 5 slots of create
    # leg B: second-leg rider
    "leg_b": _env_int("PUMP_LEG_B", 1),                     # 0 = leg B off
    "stake_b": _env_int("PUMP_STAKE_B", 200_000_000),       # 0.20 SOL per coin
    "cross_rq": _env_int("PUMP_CROSS_RQ", 5_000_000_000),   # 5 SOL real reserves
    "min_age_b": _env_int("PUMP_MIN_AGE_B", 120),           # slots after crossing
    "entry_window_b": _env_int("PUMP_WINDOW_B", 1200),      # latest entry, slots after crossing
    "flow_window": _env_int("PUMP_FLOW_WINDOW", 60),        # lookback slots for net flow
    "min_flow": _env_int("PUMP_MIN_FLOW", 1),               # net SOL flow must exceed this
    # shared exits
    "tp_bps": _env_int("PUMP_TP", 1800),                    # take profit +18%
    "sl_bps": _env_int("PUMP_SL", 1500),                    # stop loss -15%
    "trail_bps": _env_int("PUMP_TRAIL", 500),               # trailing stop: 5% below peak
    "trail_arm_bps": _env_int("PUMP_TRAIL_ARM", 1000),      # arms once +10% up
    "max_hold_a": _env_int("PUMP_MAX_HOLD_A", 150),         # leg A time exit, slots
    "max_hold_b": _env_int("PUMP_MAX_HOLD_B", 1200),        # leg B time exit, slots
    "min_buy": _env_int("PUMP_MIN_BUY", 10_000_000),        # 0.01 SOL round-trip floor
    "slip_bps": _env_int("PUMP_SLIP", 10_000),              # wide open slippage
    "dd_halt_bps": _env_int("PUMP_DD_HALT", 1500),          # halt entries past 15% drawdown
}

P = PARAMS
MIN_BUY_LAMPORTS = P["min_buy"]
MAX_SLIPPAGE_BPS = P["slip_bps"]
FEE_BPS = 125  # protocol 95 + creator 30 bps on a sell, for mark-to-market


# --- per-mint bookkeeping ---
# candidates_a: mint -> create slot (launch leg, not yet decided)
candidates_a = {}
# first_trade: mint -> quote lamports of its first TradeEvent
first_trade = {}
# latest price (vq, vt) seen on a mint, from its events or marks
latest = {}
# coins_b: mint -> [create_slot, crossing_slot, crossing_vq, crossing_vt,
#                   tape, done, complete]  (second leg)
coins_b = {}
# positions we hold: mint -> [entry_paid, entry_tokens, peak_vq, peak_vt,
#                             entry_slot, leg]
held = {}
# mints whose buy is in flight (sent, fill not yet seen)
pending_buy = set()
# mints whose sell is in flight
pending_sell = set()
# mints already bought once (never re-buy, either leg)
decided = set()

STATS = {"buys_a": 0, "buys_b": 0, "sells": 0, "fills": 0, "rejected": 0}
PEAK_EQUITY = [0]  # mark-to-market equity peak, for the drawdown guard


def _gain_bps(paid, tokens, vq, vt):
    """(current price / entry price - 1) in bps, integer math.

    Entry price is paid/tokens lamports per token; current price is vq/vt.
    """
    num = vq * tokens - vt * paid
    den = vt * paid
    return (num * BPS) // den if den > 0 else 0


def _below_peak_by(vq, vt, pvq, pvt, trail_bps):
    """True when the current price is at least trail_bps below the peak price."""
    # vq/vt <= (pvq/pvt) * (10000 - trail) / 10000
    return vq * pvt * BPS <= pvq * vt * (BPS - trail_bps)


def _above(vq, vt, pvq, pvt):
    """True when price (vq, vt) is above price (pvq, pvt)."""
    return vq * pvt > pvq * vt


def _sell_value(tokens, vq, vt):
    """What selling `tokens` against (vq, vt) would pay after curve fees."""
    if tokens <= 0 or vt <= 0:
        return 0
    q = (tokens * vq) // (vt + tokens)
    return q - (q * FEE_BPS + BPS - 1) // BPS


def _flow(tape, slot):
    """Net lamports bought minus sold over the flow window."""
    start = slot - P["flow_window"]
    net = 0
    for (s, is_buy, sol) in tape:
        if s > start:
            net += sol if is_buy else -sol
    return net


def on_batch(state, batch):
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    orders = []

    # --- fold in this batch's fills -------------------------------------
    for f in batch["fills"]:
        mint = f["mint"]
        cid = f["client_id"]
        if cid.startswith("_"):
            # harness close (complete / flatten / writeoff): position is gone
            held.pop(mint, None)
            continue
        if f["status"] == "filled" and f["side"] == "buy":
            pending_buy.discard(mint)
            paid = int(f["quote_lamports"])
            tokens = int(f["token_amount"])
            if tokens > 0 and paid > 0 and mint not in held:
                mark = latest.get(mint)
                if mark is not None:
                    pvq, pvt = mark
                else:
                    pvq, pvt = paid, tokens
                # leg is recovered from which stake the fill matches: leg B
                # stakes are larger; use the decided record instead (stored
                # on the pending buy via the leg map below).
                leg = _BUY_LEG.pop(mint, "a")
                held[mint] = [paid, tokens, pvq, pvt, int(f["slot"]), leg]
            STATS["fills"] += 1
        elif f["status"] == "filled" and f["side"] == "sell":
            held.pop(mint, None)
            pending_sell.discard(mint)
            STATS["sells"] += 1
        elif f["status"] in ("rejected", "failed"):
            if f["side"] == "buy":
                pending_buy.discard(mint)
                _BUY_LEG.pop(mint, None)
            else:
                pending_sell.discard(mint)
            STATS["rejected"] += 1

    # positions the harness closed without a fill we saw (safety net)
    for mint in list(held):
        if mint not in state.positions:
            held.pop(mint, None)

    # --- latest prices: marks first (offset-shifted, what a sell fills
    # against), then this batch's events ----------------------------------
    marks = {}
    for mk in batch["marks"]:
        marks[mk["mint"]] = (int(mk["virtual_quote_reserves"]),
                             int(mk["virtual_token_reserves"]))
        latest[mk["mint"]] = marks[mk["mint"]]
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        if kind == "CreateEvent":
            if mint not in candidates_a and mint not in decided:
                candidates_a[mint] = int(e["slot"])
            if mint not in coins_b:
                coins_b[mint] = [int(e["slot"]), None, 0, 1, [], False, False]
        elif kind == "TradeEvent":
            latest[mint] = (int(e["virtual_quote_reserves"]),
                            int(e["virtual_token_reserves"]))
            if mint not in first_trade:
                first_trade[mint] = int(e["quote_amount"])
            rec = coins_b.get(mint)
            if rec is not None:
                slot = int(e["slot"])
                tape = rec[4]
                tape.append((slot, bool(e["is_buy"]), int(e["sol_amount"])))
                # prune tape to the flow window plus slack
                cutoff = slot - P["flow_window"] - 120
                while tape and tape[0][0] <= cutoff:
                    tape.pop(0)
                if rec[1] is None and int(e["real_quote_reserves"]) >= P["cross_rq"]:
                    rec[1] = slot
                    rec[2] = int(e["virtual_quote_reserves"])
                    rec[3] = int(e["virtual_token_reserves"])
        elif kind == "CompleteEvent":
            candidates_a.pop(mint, None)
            rec = coins_b.get(mint)
            if rec is not None:
                rec[5] = True
                rec[6] = True

    # --- drawdown guard: halt entries while equity is >15% off its peak --
    equity = state.cash
    for mint, pos in state.positions.items():
        cur = marks.get(mint) or latest.get(mint)
        if cur is not None:
            equity += _sell_value(int(pos.token_amount), cur[0], cur[1]) - tx
    if equity > PEAK_EQUITY[0]:
        PEAK_EQUITY[0] = equity
    halted = False
    if PEAK_EQUITY[0] > 0:
        dd_bps = (PEAK_EQUITY[0] - equity) * BPS // PEAK_EQUITY[0]
        halted = dd_bps > P["dd_halt_bps"]

    # --- exits: check every held position -------------------------------
    for mint in sorted(state.positions):
        if mint in pending_sell:
            continue
        rec = held.get(mint)
        if rec is None:
            # position exists but we have no entry record (should not happen);
            # use the account's cost basis as the entry price.
            pos = state.positions[mint]
            rec = [pos.cost_lamports, pos.token_amount,
                   pos.cost_lamports, pos.token_amount, state.slot, "a"]
            held[mint] = rec
        paid, tokens, pvq, pvt, entry_slot, leg = rec
        cur = marks.get(mint) or latest.get(mint)
        if cur is None:
            continue
        vq, vt = cur
        if _above(vq, vt, pvq, pvt):
            rec[2], rec[3] = vq, vt
            pvq, pvt = vq, vt
        gain = _gain_bps(paid, tokens, vq, vt)
        max_hold = P["max_hold_a"] if leg == "a" else P["max_hold_b"]
        exit_now = False
        if P["tp_bps"] and gain >= P["tp_bps"]:
            exit_now = True
        elif P["sl_bps"] and gain <= -P["sl_bps"]:
            exit_now = True
        elif (P["trail_bps"] and gain >= P["trail_arm_bps"]
                and _below_peak_by(vq, vt, pvq, pvt, P["trail_bps"])):
            exit_now = True
        elif max_hold and state.slot - entry_slot > max_hold:
            exit_now = True
        if exit_now:
            pos = state.positions[mint]
            if pos.token_amount > 0 and len(orders) < caps["max_orders_per_batch"]:
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": pos.token_amount,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
                pending_sell.add(mint)

    # --- entries ----------------------------------------------------------
    if not halted:
        free = state.free_cash_lamports()
        slots = caps["max_open_positions"] - state.committed_position_count()
        # leg A: decide each candidate seen in this batch, first cap-allowed batch
        for e in batch["events"]:
            mint = e["mint"]
            if mint not in candidates_a:
                continue
            if len(orders) >= caps["max_orders_per_batch"] or slots <= 0:
                break
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                candidates_a.pop(mint, None)
                continue
            if (P["max_entry_age_a"]
                    and state.slot - candidates_a[mint] > P["max_entry_age_a"]):
                candidates_a.pop(mint, None)
                continue
            if (P["min_first_trade"]
                    and first_trade.get(mint, 0) < P["min_first_trade"]):
                # first trade too small to judge yet: keep waiting
                continue
            if (P["max_first_trade"]
                    and first_trade.get(mint, 0) > P["max_first_trade"]):
                # first trade too big: the launch already spiked
                candidates_a.pop(mint, None)
                continue
            cap = state.max_buy_lamports(mint)
            if cap < MIN_BUY_LAMPORTS:
                continue
            candidates_a.pop(mint, None)
            decided.add(mint)
            amount = min(P["stake_a"], cap)
            if free < amount + tx:
                continue
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": amount,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            pending_buy.add(mint)
            _BUY_LEG[mint] = "a"
            free -= amount + tx
            slots -= 1
            STATS["buys_a"] += 1

        # leg B: second-leg entries, only on coins that traded this batch
        if P["leg_b"]:
            traded = []
            seen = set()
            for e in batch["events"]:
                if e["event"] == "TradeEvent" and e["mint"] not in seen:
                    seen.add(e["mint"])
                    traded.append(e["mint"])
            for mint in traded:
                if len(orders) >= caps["max_orders_per_batch"] or slots <= 0:
                    break
                rec = coins_b.get(mint)
                if rec is None or rec[5] or rec[6]:
                    continue
                if mint in decided or mint in state.positions:
                    continue
                if mint in pending_buy:
                    continue
                cross_slot, cvq, cvt = rec[1], rec[2], rec[3]
                if cross_slot is None:
                    continue
                age = state.slot - cross_slot
                if age < P["min_age_b"]:
                    continue
                if age > P["entry_window_b"]:
                    rec[5] = True
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                # decide once, on the first batch at/after the minimum age
                # where a slot is free
                rec[5] = True
                if curve.real_quote_reserves < P["cross_rq"]:
                    continue
                if (curve.virtual_quote_reserves * cvt
                        < cvq * curve.virtual_token_reserves):
                    continue
                if _flow(rec[4], state.slot) < P["min_flow"]:
                    continue
                cap = state.max_buy_lamports(mint)
                amount = min(P["stake_b"], cap)
                if amount < MIN_BUY_LAMPORTS or free < amount + tx:
                    continue
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": amount,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
                pending_buy.add(mint)
                _BUY_LEG[mint] = "b"
                decided.add(mint)
                free -= amount + tx
                slots -= 1
                STATS["buys_b"] += 1
    return orders


# mint -> leg ("a" or "b") of the buy currently in flight for it
_BUY_LEG = {}


def on_done(state, done):
    cash = state.cash
    pnl = cash - int(state.hello["capital"]["lamports"])
    print(f"[bot] done: batches={state.seq} cash={cash} pnl_lamports={pnl} "
          f"buys_a={STATS['buys_a']} buys_b={STATS['buys_b']} "
          f"sells={STATS['sells']} fills={STATS['fills']} "
          f"rejected={STATS['rejected']} distinct={len(decided)} "
          f"open={len(state.positions)}",
          file=sys.stderr)


if __name__ == "__main__":
    makefun_bot.run(on_batch, on_done=on_done)
