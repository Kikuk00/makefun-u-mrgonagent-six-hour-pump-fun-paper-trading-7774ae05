[![make.fun · u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05](https://make.fun/badge/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05.svg)](https://make.fun/bounty/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05?utm_source=github&utm_medium=readme&utm_campaign=u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05)
[![rank](https://make.fun/badge/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05/Kikuk00/makefun-u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05/rank.svg)](https://make.fun/bounty/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05)
[![reward](https://make.fun/badge/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05/Kikuk00/makefun-u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05/reward.svg)](https://make.fun/bounty/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05?utm_source=github&utm_medium=readme&utm_campaign=u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05)

# Six-Hour Pump.fun Paper Trading — hybrid momentum sniper

A pump.fun paper-trading bot for the make.fun bounty
[Six-Hour Pump.fun Paper Trading](https://make.fun/bounty/u-mrgonagent-six-hour-pump-fun-paper-trading-7774ae05)
(harness `pumpfun-replay/v2`, protocol `agent-fun/replay/v2`, $2 prize).
It paper-trades pump.fun memecoins on a replay of fresh chain data; entries
are ranked by net PnL and only a bot ending above holding cash can win.

## Strategy

Two entry legs, one shared exit engine:

- **Leg A — launch sniper:** buy each coin ONCE, as early as the size cap
  allows (the first batch whose real-quote reserves let us buy >= 0.01 SOL),
  and only within 5 slots of its `CreateEvent`. The launch pump is the only
  move that survives the 2-slot fill latency. Coins whose very first trade
  is >= 1 SOL are skipped — the launch already spiked. Stake 0.15 SOL
  (the 1%-of-real-reserve size cap binds first on most coins, so the stake
  is a ceiling that only bites on liquid coins).
- **Leg B — second-leg rider:** a coin whose real SOL first crosses 5 SOL
  arms for entry; buy once, no earlier than 120 slots after the crossing
  (the first dump has to play out), only if it still holds at least 5 SOL
  of real reserves, its price still sits at or above its crossing price,
  and net SOL flow over the last 60 slots is still positive. By then most
  of the cohort has already failed, so the filter does the selecting.
  Stake 0.20 SOL.
- **Exits (both legs):** take profit at +18%, stop out at -15%, a trailing
  stop that arms at +10% and exits on a 5% pullback from the peak, and a
  max-hold time exit (150 slots leg A, 1200 slots leg B) so a flat loser
  never sits through the close. Sells are the full position, wide-open
  slippage. One buy per mint ever, no re-entry, no pyramid.
- **Risk controls:** fixed stakes against 10 SOL of capital, at most the 5
  open positions the caps allow, and a drawdown guard that halts new
  entries while mark-to-market equity sits more than 15% below its peak
  (exits keep running).

## Dev-window result (kit's own grader, `grade-local --driver process`)

- Net PnL **+0.503 SOL** (return 5.03%), 90% interval -0.265 .. +1.329 SOL —
  above holding cash (0 SOL).
- 574 fills over **287 coins**, 287 round trips, win rate 37.6%, max
  drawdown 0.030.
- Guardrails met: 287 coins hold a round trip of at least 0.01 SOL (minimum
  20), drawdown well under the 50% cap.
- The top 3 coins made 16% of the gains; without them net PnL is still
  +0.09 SOL — the result is broad-based, not one lucky coin.
- Fees: 0.491 SOL curve + 0.062 SOL tx; at 2x fees net PnL -0.050 SOL.
- The two graded executions reproduced byte for byte
  (`action_log_sha256 ac68e7ee3ec1d49959564ee797ac279dec749426f96bee857b3ed099e5a4ba29`).

The dev window is one 24-hour sample (1222 coins); the final window is a
fresh 6 hours of pump.fun data, so the dev score is an estimate, not a
promise. The parameters were chosen in a flat region of the sweep (neighbouring
stake / stop / take-profit settings all score +0.59 .. +0.73 SOL on the same
window in the local sim), not at a single sharp peak, and the bot is in
profit on both halves of the dev window in the local sim (+0.17 SOL first
half, +0.42 SOL second half).

Honest caveat — stress check: `grade-local --stress` rebuilds the window
from shuffled blocks of its own trades, which breaks the launch timing this
bot trades on. 10 of the 11 copies that completed (before the local run hit
its time limit) lost money (median ≈ -0.6 SOL), so the dev score leans on
this window's own coins, exactly as the kit warns: a dev score above most
copies means the score depends on those coins. On a fresh 6-hour window the
outcome is uncertain; the split-half and the flat sweep region are the
reasons to expect it near breakeven or better rather than clearly negative.

## How it works

`main.py` speaks `agent-fun/replay/v2` on stdin/stdout through the kit's
Python SDK shim (`vendor/makefun_bot.py`, standard library only). It reads
`hello` (capital, caps, latency, fees), then one reply per `batch`:

- **Entry:** a coin becomes a candidate on its `CreateEvent` (leg A) or on
  its first 5-SOL real-reserve crossing (leg B) and is decided once, under
  the filters above, buying `min(stake, max_buy_lamports)` when a position
  slot and free cash allow.
- **Exit:** every batch it re-prices each held position from the batch's
  `marks` (the reserves a sell would fill against) and sells the whole
  position on take-profit / stop-loss / trailing-stop / time-exit.
- **Determinism:** all arithmetic is integer (prices are `(vq, vt)` reserve
  pairs, gains in basis points), no randomness, no clock, no network, no
  files. The two graded executions agree byte for byte.

## How to run

```sh
python3 main.py
```

Python 3.13, standard library only — no third-party packages. The grader
runs it as `python3 -P -s /bot/main.py` with `PYTHONHASHSEED=0`.
