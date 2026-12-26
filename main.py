"""Paper bot for the Solana 1H bar sprint (hello / batch / orders / bar).

Idea: in a 72-bar unseen window the biggest avoidable loss is being fully
invested in a falling tape, and the biggest avoidable miss is sitting in
cash through a broad rally. So gross exposure follows market breadth,
names are picked by volatility-normalised relative strength with a small
bounded dip sleeve, and every position carries a volatility-scaled stop.
Deterministic, standard library only, no lookahead: each batch decision
uses only bars already seen in earlier batches plus the current bar.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- tunables (fixed before grading, not fitted bar by bar) ---
FIRST_DECISION = 6          # first bar index that may place orders
REBALANCE_EVERY = 12        # bars between full rebalances
TOP_N = 4                   # names held at full conviction
KEEP_N = 6                  # hysteresis: held names ranked this high stay
MAX_WEIGHT = 0.24           # per-name cap, under the 25% house cap
MIN_TRADE_FRAC = 0.004      # ignore resizes smaller than this of equity
RESIZE_BAND = 0.14          # relative band before trimming / topping up
COOLDOWN_BARS = 10          # bars a stopped name sits out
IMPACT_CAP_BPS = 30         # skip a buy whose pool impact exceeds this

# --- per-run memory, rebuilt from the batch stream every run ---
HISTORY = {}      # symbol -> list of closes, oldest first
PEAK = {}         # symbol -> highest close since the position opened
ENTRY = {}        # symbol -> close when the position first appeared
COOLDOWN = {}     # symbol -> last bar index it may not be bought on
LAST_TARGET = {}  # symbol -> target weight from the last rebalance


def note_bars(batch):
    """Fold this batch's bars into history; returns symbols present."""
    seen = []
    for bar in batch.get("bars", []):
        symbol = bar["symbol"]
        HISTORY.setdefault(symbol, []).append(int(bar["c"]))
        seen.append(symbol)
    return seen


def closes(symbol):
    return HISTORY.get(symbol, [])


def log_return(symbol, hours):
    """Log return over the last `hours` bars, shrinking early on."""
    series = closes(symbol)
    if len(series) < 3:
        return None
    step = min(hours, len(series) - 1)
    if series[-1 - step] <= 0:
        return None
    return math.log(series[-1] / series[-1 - step])


def hourly_vol(symbol, hours=24):
    """Root-mean-square hourly log move; floored so calm names stay sane."""
    series = closes(symbol)
    if len(series) < 4:
        return 0.01
    moves = []
    start = max(1, len(series) - hours)
    for i in range(start, len(series)):
        if series[i - 1] > 0:
            moves.append(math.log(series[i] / series[i - 1]))
    if not moves:
        return 0.01
    rms = math.sqrt(sum(m * m for m in moves) / len(moves))
    return max(rms, 0.0025)


def mean_close(symbol, hours):
    series = closes(symbol)
    if not series:
        return None
    window = series[-hours:]
    return sum(window) / len(window)


def dip_bonus(symbol):
    """Small bonus for a pullback that has not broken its longer trend.

    A name a few percent under its 12-bar mean, still near its 36-bar
    mean and not in free fall over 18 bars, often mean-reverts inside a
    72-bar window. The bonus is capped so it can lift a name into the
    book but never crown a falling knife.
    """
    series = closes(symbol)
    if len(series) < 14:
        return 0.0
    last = series[-1]
    short_mean = mean_close(symbol, 12)
    long_mean = mean_close(symbol, 36)
    ret18 = log_return(symbol, 18)
    if short_mean is None or long_mean is None or ret18 is None:
        return 0.0
    if ret18 < -0.02 or last < 0.94 * long_mean:
        return 0.0
    pullback = 1.0 - last / short_mean
    if pullback <= 0.004:
        return 0.0
    return min(pullback * 6.0, 0.55)


def breakout_bonus(symbol):
    """Tiny bonus when the close clears the prior 18-bar high."""
    series = closes(symbol)
    if len(series) < 20:
        return 0.0
    prior_high = max(series[-19:-1])
    if series[-1] > prior_high:
        return 0.18
    return 0.0


def score(symbol):
    """Volatility-normalised relative strength, 6h and 18h blended."""
    vol = hourly_vol(symbol)
    fast = log_return(symbol, 6)
    slow = log_return(symbol, 18)
    if fast is None or slow is None:
        return None
    strength = 0.45 * fast / (vol * math.sqrt(6))
    strength += 0.55 * slow / (vol * math.sqrt(18))
    return strength + dip_bonus(symbol) + breakout_bonus(symbol)


def breadth(symbols):
    """Share of names with a positive 18-bar return: the tape's mood."""
    judged = 0
    rising = 0
    for symbol in symbols:
        ret18 = log_return(symbol, 18)
        if ret18 is None:
            continue
        judged += 1
        if ret18 > 0:
            rising += 1
    if judged == 0:
        return 0.5
    return rising / judged


def gross_target(symbols):
    """Exposure scaled by breadth: defensive down, near-full up."""
    share = breadth(symbols)
    gross = 0.18 + 0.72 * share
    return max(0.18, min(0.95, gross))


def ranked(symbols, seq):
    """Symbols by score, best first, cooled-down names excluded."""
    scored = []
    for symbol in symbols:
        if COOLDOWN.get(symbol, -1) >= seq:
            continue
        value = score(symbol)
        if value is not None:
            scored.append((value, symbol))
    scored.sort(reverse=True)
    return scored


def pick_targets(state, symbols, seq):
    """Target weights for this rebalance, hysteresis included."""
    board = ranked(symbols, seq)
    if not board:
        return {}
    held = set(state.positions)
    chosen = []
    for rank, (value, symbol) in enumerate(board):
        if len(chosen) >= TOP_N:
            break
        if rank < TOP_N or (symbol in held and rank < KEEP_N):
            chosen.append((value, symbol))
    if not chosen:
        return {}
    gross = gross_target(symbols)
    # Inverse-volatility weights, tilted a little toward the leaders.
    raw = {}
    for value, symbol in chosen:
        tilt = 1.0 + 0.12 * max(-1.0, min(1.5, value))
        raw[symbol] = tilt / hourly_vol(symbol)
    total = sum(raw.values())
    targets = {}
    for symbol, weight in raw.items():
        targets[symbol] = min(MAX_WEIGHT, gross * weight / total)
    # Scout slots: if conviction is thin, keep a small foot in the next
    # names so the trade-count guardrail and optionality both survive.
    if len(targets) < TOP_N:
        for value, symbol in board:
            if symbol in targets or len(targets) >= TOP_N:
                continue
            targets[symbol] = 0.06
    return targets


def track_positions(state):
    """Remember entry and peak closes for stops; forget closed names."""
    for symbol in list(ENTRY):
        if symbol not in state.positions:
            ENTRY.pop(symbol, None)
            PEAK.pop(symbol, None)
    for symbol in state.positions:
        series = closes(symbol)
        if not series:
            continue
        last = series[-1]
        if symbol not in ENTRY:
            ENTRY[symbol] = last
            PEAK[symbol] = last
        elif last > PEAK.get(symbol, last):
            PEAK[symbol] = last


def stop_hit(symbol):
    """Vol-scaled stop from entry, and a trailing stop from the peak."""
    series = closes(symbol)
    if not series or symbol not in ENTRY:
        return False
    last = series[-1]
    vol = hourly_vol(symbol)
    entry_band = max(0.04, 3.2 * vol)
    peak_band = max(0.058, 4.4 * vol)
    if last < ENTRY[symbol] * (1.0 - entry_band):
        return True
    if last < PEAK.get(symbol, last) * (1.0 - peak_band):
        return True
    return False


def sell_order(state, symbol, qty):
    return {"side": "sell", "symbol": symbol, "qty": int(qty),
            "max_slippage_bps": 600}


def buy_order(symbol, amount):
    return {"side": "buy", "symbol": symbol,
            "notional_quote_units": int(amount), "max_slippage_bps": 320}


def rebalance_orders(state, symbols, seq):
    """Sells first in the list, buys sized from cash already in hand.

    Sell proceeds never fund a same-bar buy in this market, so buys are
    capped by current cash; names sold this bar are re-bought, if still
    wanted, on a later bar from the freed cash.
    """
    targets = pick_targets(state, symbols, seq)
    LAST_TARGET.clear()
    LAST_TARGET.update(targets)
    equity = max(state.equity, 1)
    orders = []
    for symbol, holding in sorted(state.positions.items()):
        want = targets.get(symbol, 0.0) * equity
        have = state.value(symbol, holding.qty)
        if want <= 0:
            orders.append(sell_order(state, symbol, holding.qty))
        elif have > want * (1.0 + RESIZE_BAND) and have - want > MIN_TRADE_FRAC * equity:
            excess = have - want
            qty = int(holding.qty * excess / max(have, 1))
            if qty > 0:
                orders.append(sell_order(state, symbol, qty))
    cash = state.cash
    for symbol, weight in sorted(targets.items(), key=lambda kv: -kv[1]):
        want = weight * equity
        held = state.positions.get(symbol)
        have = state.value(symbol, held.qty) if held else 0
        gap = want - have
        if gap <= MIN_TRADE_FRAC * equity:
            continue
        if have > 0 and gap < RESIZE_BAND * want:
            continue
        amount = int(min(gap, cash * 0.985, state.weight_room(symbol)))
        if amount <= 0:
            continue
        impact = state.impact_bps(symbol, amount)
        if impact is not None and impact > IMPACT_CAP_BPS:
            continue
        orders.append(buy_order(symbol, amount))
        cash -= amount
    return orders[:16]


def topup_orders(state, seq):
    """Between rebalances, spend freed cash toward the last targets."""
    if not LAST_TARGET:
        return []
    equity = max(state.equity, 1)
    cash = state.cash
    orders = []
    for symbol, weight in sorted(LAST_TARGET.items(), key=lambda kv: -kv[1]):
        if COOLDOWN.get(symbol, -1) >= seq:
            continue
        want = weight * equity
        held = state.positions.get(symbol)
        have = state.value(symbol, held.qty) if held else 0
        gap = want - have
        if gap <= max(MIN_TRADE_FRAC * equity, RESIZE_BAND * want):
            continue
        amount = int(min(gap, cash * 0.985, state.weight_room(symbol)))
        if amount <= 0:
            continue
        impact = state.impact_bps(symbol, amount)
        if impact is not None and impact > IMPACT_CAP_BPS:
            continue
        orders.append(buy_order(symbol, amount))
        cash -= amount
    return orders[:16]


def on_batch(state, batch):
    """One reply per batch: stops every bar, rebalance on schedule."""
    symbols = note_bars(batch)
    seq = state.seq
    if state.warming_up or seq < FIRST_DECISION:
        return []
    track_positions(state)
    orders = []
    stopped = set()
    for symbol, holding in sorted(state.positions.items()):
        if stop_hit(symbol):
            orders.append(sell_order(state, symbol, holding.qty))
            COOLDOWN[symbol] = seq + COOLDOWN_BARS
            stopped.add(symbol)
            LAST_TARGET.pop(symbol, None)
    if orders:
        return orders[:16]
    universe = sorted(HISTORY) or symbols
    if (seq - FIRST_DECISION) % REBALANCE_EVERY == 0:
        return rebalance_orders(state, universe, seq)
    return topup_orders(state, seq)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
