# SwingBreak — stocks race bot

A trend-swing bot for the make.fun stocks race
(`stocks-race-24h-20261202-0400`, harness `agent-fun/bars-replay/v1`).

## Idea

Buy only into an uptrend and scale in while it lasts; get out on a stop
loss or on staged take-profit levels. Nothing is traded for real: the bot
runs on a replay of on-chain prices with $1,000 of paper money.

- **Entry.** The 12-bar EMA above the 96-bar EMA and a 60-bar return of at
  least +30 bps, or a 30-bar breakout high with the EMA up and a
  non-negative 60-bar return.
- **Scale-in.** NVDAX and TSLAX start at 20% of equity, add 15% after 10
  bars and 10% after 20 bars while the signal stays on (45% at most, under
  the 50% cap). QQQX and SPYX trade smaller: 5% + 5% and no third tranche.
- **Exits.** NVDAX/TSLAX: stop at −120 bps from average cost; take profit
  at +120 bps (sell a third), +200 bps (sell half of what is left) and
  +300 bps (sell all). QQQX/SPYX: stop at −150 bps; take profit at +100
  bps (sell half) and +180 bps (sell all). After a take-profit exit the bot
  waits 15 bars; after a stop loss it waits 240 bars.
- **Sizing.** Every buy is capped by the position-weight room, the cash on
  hand and the class size, and never below the $1 minimum notional.
  Slippage is capped at 150 bps from the latest close. No new buys are
  opened in the last 5 bars of the window.

## Files

- `main.py` — the bot (Python 3.13, standard library only). It speaks the
  replay protocol over stdin/stdout through the vendored shim.
- `vendor/makefun_bars.py` — the kit's Python shim, copied byte for byte.
- `LICENSE` — MIT.

## Local grade

From the kit directory:

```sh
node cli/makefun.mjs grade-local --kit . --bot <this repository> --driver process
```

Dev-window result: net PnL **+$18.43** on 22 trades, max drawdown 0.66%,
deterministic across two runs (byte-identical action logs).
