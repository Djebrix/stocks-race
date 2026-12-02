"""Cross-asset relative-strength rotation with volatility targeting, for the
stocks-race-24h-20261202-0400 competition (agent-fun/bars-replay/v1).

Strategy, in one paragraph: every minute the bot scores each of the four xStocks
by risk-adjusted 60-bar momentum (the 60-bar log return divided by its own
realised volatility, a t-stat), and holds the top two whose score clears 1.25,
sized by inverse volatility and capped at 50% of equity per asset. A position
exits in two tranches: half on an ATR-style trailing stop (1.5 realised
60-bar sigmas below its peak since entry) and the rest when its score turns
non-positive or a challenger beats it by a 0.5 hysteresis margin. Entries are
scaled in two tranches as well (60% at the signal, the rest 10 bars later
while the signal holds), so a rotation never chases a one-bar blip. An asset
whose 120-bar return is more than 2.5 sigmas overextended is not entered
(the 120-bar horizon mean-reverts on the dev window), and no new entries are
opened in the last 60 bars. Only NVDAX and TSLAX are traded outright: their
typical hourly move (83 and 38 bps) clears the ~42 bps round trip, while QQQX
and SPYX (24 and 12 bps) do not; either of those is admitted only in a
genuinely volatile regime, when its 60-bar realised volatility exceeds 60 bps.

The bot is deterministic: no wall clock, no files, no environment, no
randomness. It reads only the hello and the batch stream the harness sends,
keeps its own per-asset close history, and answers every batch with exactly
one reply echoing its seq. Orders decided on a batch fill at the next bar's
open, so a sell decided now never funds a buy decided now: buys are capped
by the cash actually on hand when the reply is built.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- tuned parameters (tuned only on the kit's dev window; see README) ---
LOOKBACK = 60            # momentum / volatility window, in bars
SCORE_MIN = 1.25         # risk-adjusted momentum needed to enter
EVAL_EVERY = 10          # re-evaluate rotation every 10 bars
HYSTERESIS = 0.5         # score margin a challenger needs to rotate us out
TOP_N = 2                # how many assets to hold
TRAIL_SIGMAS = 1.5       # trailing stop, in realised LOOKBACK sigmas
OVEREXTEND = 2.5         # 120-bar return / sigma above which we do not enter
MIN_BARS = 240           # history needed before the first evaluation
STOP_ENTRY_BAR = 1380    # no new entries after this window bar
CORE = ("NVDAX", "TSLAX")  # traded outright: hourly move clears round-trip cost
ADMIT_VOL = 0.0060       # 60-bar realised vol admitting a non-core asset
ALLOC = 0.95             # target fraction of equity invested
MAX_WEIGHT = 0.50        # per-asset cap (the harness cap)
FIRST_TRANCHE = 0.6      # share of the target bought at the signal
SECOND_TRANCHE_DELAY = 10  # bars before the rest may be bought
MAX_SLIPPAGE_BPS = 200   # fills run ~5 bps slip + ~7 bps impact + open gap
MIN_NOTIONAL = 1_000_000  # 1 USDC, in quote units

# --- per-run state (built from the hello and the batch stream only) ---
SYMBOLS = []             # hello order
logc = {}                # symbol -> list of log closes, one per bar seen
peak = {}                # symbol -> log peak since entry
partial = set()          # symbols whose exit is half done
second_tranche_bar = {}  # symbol -> window bar when the 2nd tranche may fire


def _stats(sym, window):
    """(return, sigma, score) over the last `window` bars, or None.

    Return is the log return over the window; sigma is the realised
    volatility of one-bar log changes over the window, scaled to the window;
    score is return / sigma. All from the closes this run has been sent.
    """
    hist = logc[sym]
    n = len(hist)
    if n <= window:
        return None
    ret = hist[n - 1] - hist[n - 1 - window]
    diffs = [hist[j] - hist[j - 1] for j in range(n - window, n)]
    mean = sum(diffs) / window
    var = sum((d - mean) ** 2 for d in diffs) / window
    sigma = math.sqrt(var) * math.sqrt(window)
    if sigma <= 0.0:
        return None
    return ret, sigma, ret / sigma


def _decide(state):
    """The orders decided on this batch, as shim order dicts."""
    orders = []
    bar_no = state.seq - state.warmup_bars
    held = [s for s in SYMBOLS if s in state.positions]
    cash_left = state.cash
    bought = {}    # symbol -> notional bought in this reply
    sold_qty = {}  # symbol -> qty sold in this reply

    def remaining_qty(sym):
        return state.positions[sym].qty - sold_qty.get(sym, 0)

    def sell(sym, qty):
        """Queue a sell of `qty` raw units (int); records it for this reply."""
        if qty <= 0:
            return
        orders.append({"side": "sell", "symbol": sym, "qty": qty,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
        sold_qty[sym] = sold_qty.get(sym, 0) + qty

    def sell_half_or_all(sym):
        """Exit in tranches: half now if it is worth >= $1, else everything."""
        rem = remaining_qty(sym)
        if rem <= 0:
            return
        if sym not in partial:
            half = rem // 2
            if half > 0 and state.value(sym, half) >= MIN_NOTIONAL:
                sell(sym, half)
                partial.add(sym)
                peak[sym] = logc[sym][-1]
                return
        sell(sym, rem)

    def buy(sym, spend):
        """Queue a buy of `spend` quote units, capped by cash and weight room."""
        nonlocal cash_left
        if spend < MIN_NOTIONAL:
            return 0
        room = state.weight_room(sym) - bought.get(sym, 0)
        spend = min(spend, cash_left, room)
        if spend < MIN_NOTIONAL:
            return 0
        orders.append({"side": "buy", "symbol": sym,
                       "notional_quote_units": spend,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
        bought[sym] = bought.get(sym, 0) + spend
        cash_left -= spend
        return spend

    # --- trailing exits, checked on every bar ---
    for sym in held:
        st = _stats(sym, LOOKBACK)
        if st is None:
            continue
        if logc[sym][-1] > peak[sym]:
            peak[sym] = logc[sym][-1]
        if logc[sym][-1] - peak[sym] < -TRAIL_SIGMAS * st[1]:
            sell_half_or_all(sym)

    # --- rotation and entries, every EVAL_EVERY bars, before the close ---
    if bar_no % EVAL_EVERY == 0 and bar_no < STOP_ENTRY_BAR:
        scored = {}
        for sym in SYMBOLS:
            if len(logc[sym]) < MIN_BARS:
                continue
            st = _stats(sym, LOOKBACK)
            if st is None:
                continue
            if sym not in CORE and st[1] < ADMIT_VOL:
                continue
            over = _stats(sym, 120)
            if over is not None and over[0] > OVEREXTEND * over[1]:
                continue
            scored[sym] = st
        ranked = sorted(scored, key=lambda s: -scored[s][2])
        want = [s for s in ranked if scored[s][2] > SCORE_MIN][:TOP_N]

        # score-based exits for holdings that fell out of the wanted set
        for sym in list(held):
            if sym in want or remaining_qty(sym) <= 0:
                continue
            if sym not in scored or scored[sym][2] <= 0.0:
                sell_half_or_all(sym)
            else:
                challengers = [scored[t][2] for t in want if t not in state.positions]
                if challengers and max(challengers) - scored[sym][2] > HYSTERESIS:
                    sell_half_or_all(sym)

        # inverse-volatility target weights over the wanted set
        if want:
            inv = {s: 1.0 / max(scored[s][1], 1e-9) for s in want}
            total = sum(inv.values())
            equity = state.equity
            # second-tranche top-ups for holdings still wanted
            for sym in list(held):
                if sym in want and sym not in partial and sym in second_tranche_bar \
                        and bar_no >= second_tranche_bar[sym] \
                        and remaining_qty(sym) > 0:
                    w = min(ALLOC * inv[sym] / total, MAX_WEIGHT)
                    target = int(w * equity)
                    cur = state.value(sym, remaining_qty(sym))
                    if buy(sym, target - cur):
                        del second_tranche_bar[sym]
            # first-tranche entries for newly wanted assets
            for sym in want:
                if sym in state.positions:
                    continue
                w = min(ALLOC * inv[sym] / total, MAX_WEIGHT)
                target = int(w * equity)
                if buy(sym, int(target * FIRST_TRANCHE)):
                    second_tranche_bar[sym] = bar_no + SECOND_TRANCHE_DELAY

    return orders


def on_hello(state):
    global SYMBOLS
    SYMBOLS = [s["symbol"] for s in state.hello["symbols"]]
    for sym in SYMBOLS:
        logc[sym] = []


def on_batch(state, batch):
    # Warm-up bars carry real closes: fold them into history (the harness
    # rejects orders decided on them, but they still count as history).
    for bar in batch["bars"]:
        sym = bar["symbol"]
        if sym in logc:
            logc[sym].append(math.log(int(bar["c"])))
    if state.warming_up:
        return []
    # Drop tracking state for positions the fills have closed since the
    # last batch, so a later re-entry starts from a fresh peak.
    for sym in list(peak):
        if sym not in state.positions:
            peak.pop(sym, None)
            partial.discard(sym)
            second_tranche_bar.pop(sym, None)
    # a buy decided here fills at the next bar's open; record the peak now so
    # the trailing stop measures from the decision bar's close
    orders = _decide(state)
    for o in orders:
        if o["side"] == "buy" and o["symbol"] not in peak:
            peak[o["symbol"]] = logc[o["symbol"]][-1]
    return orders


def on_done(state, done):
    return None


makefun_bars.run(on_batch, on_hello=on_hello, on_done=on_done)
