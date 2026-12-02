"""SwingBreak: a trend-swing bot for the stocks race (agent-fun/bars-replay/v1).

The bot trades four tokenized stocks (NVDAX, QQQX, SPYX, TSLAX) on 1-minute
bars. It only buys into an uptrend: the fast EMA (12 bars) above the slow EMA
(96 bars) and a 60-bar return of at least +30 bps, or a 30-bar breakout high
with the EMA up and a non-negative 60-bar return. It scales in with two extra
tranches while the signal stays on, and exits on a stop loss or on staged
take-profit levels. Everything is integer math except the two EMAs, which are
plain floats updated in a fixed order, so two runs on the same bars answer
byte for byte the same.

Money: all amounts are micro-USDC quote units; a price is the raw-unit price
at the symbol's price_scale and a quantity counts raw units at qty_scale, so
a position's value is qty * price scaled by the hello scales. A buy names a
notional in quote units, a sell names a quantity. Orders decided on one batch
fill at the next bar's open, so the bot sizes against the latest close and
its pool depth and caps slippage at 150 bps from that close.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

# The traded universe, always scanned in this order so replies are stable.
SYMBOLS = ["NVDAX", "QQQX", "SPYX", "TSLAX"]

# The two big names carry the full pyramid; the two index sleeves trade small.
MAIN = {"NVDAX", "TSLAX"}

# Shared trend parameters (basis points where a number is a rate).
EMA_FAST = 12
EMA_SLOW = 96
LOOKBACK = 60
ENTRY_BPS = 30
BREAKOUT_WIN = 30
SPLIT_BARS = 10
COOLDOWN = 15          # bars to wait after a take-profit exit
SL_COOLDOWN = 240      # bars to wait after a stop-loss exit
MAX_SLIP_BPS = 150
NO_NEW_BUY_SEQ = 1435  # stop opening (or adding to) positions near the end
LAST_SEQ = 1439        # the final batch: answer with no orders at all
NEVER = -10 ** 9

# Per-class sizing and exits: (tranche1, tranche2, tranche3) in bps of equity,
# how many tranches at most, stop loss in bps, and take-profit levels as
# (trigger in bps above average cost, fraction of the holding to sell in bps).
PARAMS = {
    "main": {
        "sizes": (2000, 1500, 1000),
        "max_tranches": 3,
        "stop_bps": 120,
        "tps": ((120, 3333), (200, 5000), (300, 10000)),
    },
    "sleeve": {
        "sizes": (500, 500, 0),
        "max_tranches": 2,
        "stop_bps": 150,
        "tps": ((100, 5000), (180, 10000)),
    },
}


class Track:
    """Per-symbol trend state: close history, EMAs and the open trade."""

    __slots__ = ("closes", "ema_fast", "ema_slow", "entry_seq", "peak",
                 "tp_done", "tranches", "last_exit")

    def __init__(self):
        self.closes = []
        self.ema_fast = None
        self.ema_slow = None
        self.entry_seq = -1
        self.peak = 0
        self.tp_done = 0
        self.tranches = 0
        self.last_exit = NEVER

    def note_bar(self, close):
        """Fold one close in: history plus both EMAs, seeded at the first."""
        self.closes.append(close)
        alpha_fast = 2.0 / (EMA_FAST + 1)
        alpha_slow = 2.0 / (EMA_SLOW + 1)
        if self.ema_fast is None:
            self.ema_fast = float(close)
        else:
            self.ema_fast += alpha_fast * (close - self.ema_fast)
        if self.ema_slow is None:
            self.ema_slow = float(close)
        else:
            self.ema_slow += alpha_slow * (close - self.ema_slow)

    def ret_bps(self, bars_back):
        """Return over bars_back bars in bps, or NEVER without the history."""
        h = self.closes
        if len(h) <= bars_back:
            return NEVER
        base = h[-1 - bars_back]
        return (h[-1] - base) * 10000 // base

    def breakout_high(self):
        """The highest close of the BREAKOUT_WIN bars before the latest one."""
        return max(self.closes[-1 - BREAKOUT_WIN:-1])


def avg_cost_price(state, symbol):
    """The position's average cost as a raw-unit price, or None if flat."""
    held = state.positions.get(symbol)
    if held is None or held.qty <= 0:
        return None
    info = state.symbols[symbol]
    scale = 10 ** (info["price_scale"] + info["qty_scale"])
    return held.cost * scale // (held.qty * 10 ** state.hello["capital"]["quote_scale"])


def decide(state, batch):
    """The orders decided on this batch (a list of order dicts)."""
    tracks = state.tracks
    for bar in batch["bars"]:
        track = tracks[bar["symbol"]]
        track.note_bar(int(bar["c"]))

    if state.warming_up or state.seq >= LAST_SEQ:
        return []

    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    orders = []
    for symbol in SYMBOLS:
        if symbol not in {b["symbol"] for b in batch["bars"]}:
            continue
        track = tracks[symbol]
        close = state.close(symbol)
        params = PARAMS["main" if symbol in MAIN else "sleeve"]
        above = track.ema_fast > track.ema_slow
        ret = track.ret_bps(LOOKBACK)
        held = state.positions.get(symbol)
        qty = held.qty if held is not None else 0

        if qty > 0:
            avg = avg_cost_price(state, symbol)
            pnl = (close - avg) * 10000 // avg if avg else 0
            if close > track.peak:
                track.peak = close
            sell_frac = 0
            stop_hit = False
            tp_level = -1
            if pnl <= -params["stop_bps"]:
                sell_frac = 10000
                stop_hit = True
            elif track.tp_done < len(params["tps"]):
                trigger, frac = params["tps"][track.tp_done]
                if pnl >= trigger:
                    sell_frac = frac
                    tp_level = track.tp_done
            if sell_frac:
                sell_qty = qty if sell_frac >= 10000 else qty * sell_frac // 10000
                placed = (sell_qty > 0 and (sell_qty == qty
                          or state.value(symbol, sell_qty) >= min_notional))
                if placed:
                    orders.append({"side": "sell", "symbol": symbol,
                                   "qty": sell_qty,
                                   "max_slippage_bps": MAX_SLIP_BPS})
                    # A take-profit level is spent only when its sell
                    # actually goes out: a level skipped by rounding or by
                    # the minimum notional is retried on the next bar
                    # instead of being silently lost.
                    if tp_level >= 0:
                        track.tp_done = tp_level + 1
                if sell_frac >= 10000:
                    track.last_exit = state.seq
                    if stop_hit:
                        track.last_exit = state.seq + SL_COOLDOWN - COOLDOWN
                    track.entry_seq = -1
                    track.peak = 0
                    track.tp_done = 0
                    track.tranches = 0
                continue
            # Scale in while the trend signal stays on: one more tranche
            # every SPLIT_BARS bars, up to the class cap.
            if (track.tranches < params["max_tranches"] and above
                    and ret >= ENTRY_BPS
                    and state.seq - track.entry_seq >= SPLIT_BARS * track.tranches):
                size_bps = params["sizes"][track.tranches]
                room = min(size_bps * state.equity // 10000,
                           state.weight_room(symbol), state.cash)
                if room >= min_notional:
                    orders.append({"side": "buy", "symbol": symbol,
                                   "notional_quote_units": room,
                                   "max_slippage_bps": MAX_SLIP_BPS})
                    track.tranches += 1
            continue

        # Flat: look for a fresh entry once the cooldown has passed.
        if state.seq - track.last_exit < COOLDOWN:
            continue
        if len(track.closes) <= LOOKBACK:
            continue
        signal = False
        if ret >= ENTRY_BPS and above:
            signal = True
        elif above and ret >= 0 and close >= track.breakout_high():
            signal = True
        if signal:
            room = min(params["sizes"][0] * state.equity // 10000,
                       state.weight_room(symbol), state.cash)
            if room >= min_notional:
                orders.append({"side": "buy", "symbol": symbol,
                               "notional_quote_units": room,
                               "max_slippage_bps": MAX_SLIP_BPS})
                track.entry_seq = state.seq
                track.peak = close
                track.tp_done = 0
                track.tranches = 1

    if state.seq >= NO_NEW_BUY_SEQ:
        orders = [o for o in orders if o["side"] != "buy"]
    return orders


def on_batch(state, batch):
    return decide(state, batch)


def on_hello(state):
    state.tracks = {symbol: Track() for symbol in SYMBOLS}


makefun_bars.run(on_batch, on_hello=on_hello)
