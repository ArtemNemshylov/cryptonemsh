#!/usr/bin/env python3
"""Paper-trading 3 fast strategies across the most traded Bybit USDT perps. No keys, no real orders.

  python3 scanner.py run                 # loop: prices every 5 s, signals on every closed 5m candle
  python3 scanner.py status
  python3 scanner.py backtest [days]     # default 14

Env: SCAN_TOP=30, or a fixed list SCAN_SYMBOLS=ETHUSDT,SOLUSDT
"""
import csv, json, logging, os, sys, time

import bot, logs

TF, BAR = "5", 300
START, STOP = 100.0, 80.0
FEE, SLIP = 0.00055, 0.0007            # alts: wider slippage than BTC (an assumption)
STABLES = {"USDCUSDT", "USDEUSDT", "FDUSDUSDT", "DAIUSDT"}
HISTORY = 300                          # candles handed to the strategies

# stop/take are fractions of the entry price, hold is in seconds
STRATEGIES = {
    "breakout": {"title": "Пробій з обсягом", "slots": 6, "stop": 0.015, "take": 0.03, "hold": 4 * 3600},
    "rotation": {"title": "Ротація сили", "slots": 6, "stop": 0.03, "take": None, "hold": None},
    "rsi": {"title": "RSI-відскок", "slots": 6, "stop": 0.02, "take": None, "hold": 2 * 3600},
}


# ---------- signals: candles are [(ts, high, low, close, volume)], oldest first ----------
def rsi(closes, k=14):
    d = [b - a for a, b in zip(closes[-k - 1:-1], closes[-k:])]
    total = sum(abs(x) for x in d)
    return 100 * sum(x for x in d if x > 0) / total if total else 50.0


def breakout_signal(c):
    if len(c) < 49:
        return 0
    last, prev = c[-1], c[-13:-1]
    avg_volume = sum(x[4] for x in c[-49:-1]) / 48
    if last[4] <= 2 * avg_volume:
        return 0
    if last[3] > max(x[1] for x in prev):
        return 1
    if last[3] < min(x[2] for x in prev):
        return -1
    return 0


def rsi_signal(c):
    if len(c) < 15:
        return 0
    r = rsi([x[3] for x in c])
    return 1 if r < 25 else -1 if r > 75 else 0


def rotation_targets(market, k=3):
    """{symbol: side} for the k strongest and k weakest over the last 4 hours."""
    ret = {s: c[-1][3] / c[-49][3] - 1 for s, c in market.items() if len(c) >= 49}
    if len(ret) < 2 * k:
        return {}
    ranked = sorted(ret, key=ret.get)
    return {**{s: -1 for s in ranked[:k]}, **{s: 1 for s in ranked[-k:]}}


# ---------- virtual portfolio ----------
def new_book():
    return {"cash": START, "positions": {}, "stats": {}, "signals": [], "cooldown": {},
            "peak": START, "max_dd": 0.0, "halted": False, "fees": 0.0, "funding": 0.0, "closed": 0, "wins": 0}


def equity(book, prices):
    return book["cash"] + sum(p["qty"] * prices.get(s, p["entry"]) for s, p in book["positions"].items())


def open_position(book, sym, side, px, now, prices, slots):
    if sym in book["positions"] or len(book["positions"]) >= slots or book["halted"]:
        return None
    size = equity(book, prices) / slots           # never more than 1x in total at entry
    fill = px * (1 + side * SLIP)
    qty = side * size / fill
    fee = size * FEE
    book["cash"] -= qty * fill + fee
    book["fees"] += fee
    book["positions"][sym] = {"qty": qty, "entry": fill, "opened": now, "cost": fee, "funding": 0.0}
    return {"symbol": sym, "action": "open", "side": side, "price": fill, "pnl": None, "reason": "signal"}


def close_position(book, sym, px, now, reason):
    p = book["positions"].pop(sym)
    side = 1 if p["qty"] > 0 else -1
    fill = px * (1 - side * SLIP)
    fee = abs(p["qty"]) * fill * FEE
    book["cash"] += p["qty"] * fill - fee
    book["fees"] += fee
    pnl = p["qty"] * (fill - p["entry"]) - p["cost"] - fee + p["funding"]
    st = book["stats"].setdefault(sym, {"trades": 0, "wins": 0, "pnl": 0.0, "fees": 0.0})
    st["trades"] += 1
    st["wins"] += pnl > 0
    st["pnl"] += pnl
    st["fees"] += p["cost"] + fee
    book["closed"] += 1
    book["wins"] += pnl > 0
    book["cooldown"][sym] = now + 6 * BAR
    return {"symbol": sym, "action": "close", "side": side, "price": fill, "pnl": pnl, "reason": reason}


def check_exits(name, book, prices, now):
    """Stop-loss, take-profit, max hold and the account stop. Runs on every price update."""
    cfg, events = STRATEGIES[name], []
    for sym in list(book["positions"]):
        p, px = book["positions"][sym], prices.get(sym)
        if px is None:
            continue
        move = (px / p["entry"] - 1) * (1 if p["qty"] > 0 else -1)
        reason = ("stop" if move <= -cfg["stop"] else
                  "take" if cfg["take"] and move >= cfg["take"] else
                  "time" if cfg["hold"] and now - p["opened"] >= cfg["hold"] else None)
        if reason:
            events.append(close_position(book, sym, px, now, reason))
    if not book["halted"] and equity(book, prices) <= STOP:
        for sym in list(book["positions"]):
            events.append(close_position(book, sym, prices.get(sym, book["positions"][sym]["entry"]), now, "account stop"))
        book["halted"] = True
    e = equity(book, prices)
    book["peak"] = max(book["peak"], e)
    book["max_dd"] = max(book["max_dd"], 1 - e / book["peak"])
    return events


def on_bar(name, book, market, prices, now):
    """Entries (and signal-based exits) on a freshly closed 5m candle."""
    cfg, events = STRATEGIES[name], []
    if book["halted"]:
        return events

    def enter(sym, side, why):
        taken = None
        if sym in prices and now >= book["cooldown"].get(sym, 0):
            taken = open_position(book, sym, side, prices[sym], now, prices, cfg["slots"])
        book["signals"] = (book["signals"] + [{"ts": now, "symbol": sym, "side": side, "taken": bool(taken), "why": why}])[-50:]
        if taken:
            events.append(taken)

    if name == "rotation":
        bar_close = int(now // BAR * BAR)
        if bar_close % 3600 and book["positions"]:          # rebalance on the hour
            return events
        targets = rotation_targets(market)
        if not targets:
            return events
        for sym, p in list(book["positions"].items()):
            if targets.get(sym) != (1 if p["qty"] > 0 else -1) and sym in prices:
                events.append(close_position(book, sym, prices[sym], now, "rotation"))
        for sym, side in targets.items():
            if sym not in book["positions"]:
                book["cooldown"].pop(sym, None)
                enter(sym, side, "4h strength" if side > 0 else "4h weakness")
        return events

    if name == "rsi":
        for sym, p in list(book["positions"].items()):
            if sym in market and sym in prices:
                r = rsi([x[3] for x in market[sym]])
                if (p["qty"] > 0 and r >= 50) or (p["qty"] < 0 and r <= 50):
                    events.append(close_position(book, sym, prices[sym], now, "rsi 50"))
    signal = breakout_signal if name == "breakout" else rsi_signal
    for sym, candles in market.items():
        side = signal(candles)
        if side and sym not in book["positions"]:
            enter(sym, side, name)
    return events


# ---------- exchange ----------
def tickers():
    return {t["symbol"]: t for t in bot.api("/v5/market/tickers", category="linear")["list"]}


def universe(all_tickers):
    fixed = os.environ.get("SCAN_SYMBOLS")
    if fixed:
        return [s.strip().upper() for s in fixed.split(",") if s.strip().upper() in all_tickers]
    usdt = [s for s in all_tickers if s.endswith("USDT") and s not in STABLES]
    usdt.sort(key=lambda s: float(all_tickers[s].get("turnover24h") or 0), reverse=True)
    return usdt[:int(os.environ.get("SCAN_TOP", "30"))]


def klines(sym, bars, end=None):
    rows = {}
    while len(rows) < bars:
        extra = {"end": end} if end else {}
        page = bot.api("/v5/market/kline", category="linear", symbol=sym, interval=TF, limit=min(1000, bars + 1), **extra)["list"]
        if not page:
            break
        for r in page:
            ts = int(r[0]) // 1000
            rows[ts] = (ts, float(r[2]), float(r[3]), float(r[4]), float(r[5]))
        end = min(int(r[0]) for r in page) - 1
        if len(page) < min(1000, bars + 1):
            break
    now = time.time()
    return [rows[t] for t in sorted(rows) if t + BAR <= now][-bars:]


# ---------- files ----------
def path(name):
    return os.path.join(bot.DATA, name)


def load():
    try:
        with open(path("scan_state.json")) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"started": int(time.time()), "updated": 0, "bar": 0, "history_ts": 0, "universe": [],
                "universe_ts": 0, "prices": {}, "funding": {}, "books": {n: new_book() for n in STRATEGIES}}


def save(state):
    os.makedirs(bot.DATA, exist_ok=True)
    with open(path("scan_state.json.tmp"), "w") as f:
        json.dump(state, f)
    os.replace(path("scan_state.json.tmp"), path("scan_state.json"))


def append(filename, header, rows):
    if not rows:
        return
    os.makedirs(bot.DATA, exist_ok=True)
    new = not os.path.exists(path(filename))
    with open(path(filename), "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerows(rows)


# ---------- live loop ----------
def tick(state, now=None):
    now = int(now or time.time())
    all_t = tickers()
    if now - state["universe_ts"] >= 3600 or not state["universe"]:
        state["universe"], state["universe_ts"] = universe(all_t), now
    held = {s for b in state["books"].values() for s in b["positions"]}
    watched = set(state["universe"]) | held
    for s in watched:
        if s in all_t:
            state["prices"][s] = float(all_t[s]["lastPrice"])
    prices, events = state["prices"], []

    # funding: charge the last seen rate once the funding time we stored has passed
    for s in watched:
        old = state["funding"].get(s)
        if old and now >= old[0] and s in prices:
            for book in state["books"].values():
                p = book["positions"].get(s)
                if p and p["opened"] < old[0]:
                    cost = p["qty"] * prices[s] * old[1]
                    book["cash"] -= cost
                    book["funding"] -= cost
                    p["funding"] -= cost
        t = all_t.get(s, {})
        if t.get("nextFundingTime") and t.get("fundingRate"):
            state["funding"][s] = [int(t["nextFundingTime"]) // 1000, float(t["fundingRate"])]

    for name, book in state["books"].items():
        events += [(name, e) for e in check_exits(name, book, prices, now)]

    bar = (now - 5) // BAR                      # 5 s grace so the exchange has closed the candle
    if bar != state["bar"]:
        market = {}
        for s in state["universe"]:
            try:
                c = klines(s, HISTORY)
            except Exception as e:              # one bad symbol must not stop the scan
                logging.getLogger("scanner").error("%s %s: %s", s, type(e).__name__, e)
                continue
            if c and c[-1][0] == (bar - 1) * BAR:
                market[s] = c
        for name, book in state["books"].items():
            events += [(name, e) for e in on_bar(name, book, market, prices, now)]
        if market:
            state["bar"] = bar
        logging.getLogger("scanner").info("candle: %d/%d symbols | %s", len(market), len(state["universe"]), " ".join(
            f"{n}={equity(b, prices):.2f}({len(b['positions'])})" for n, b in state["books"].items()))

    for n, e in events:
        logging.getLogger("scanner").info("%s %s %s %s @ %.8g%s (%s)", n, e["action"], "long" if e["side"] > 0 else "short",
                 e["symbol"], e["price"], "" if e["pnl"] is None else f" pnl={e['pnl']:.4f}", e["reason"])

    stamp = time.strftime("%F %T", time.gmtime(now))
    append("scan_trades.csv", ["utc", "strategy", "symbol", "action", "side", "price", "pnl", "reason"],
           [[stamp, n, e["symbol"], e["action"], "long" if e["side"] > 0 else "short", f"{e['price']:.8g}",
             "" if e["pnl"] is None else f"{e['pnl']:.4f}", e["reason"]] for n, e in events])
    if now - state["history_ts"] >= 60:
        append("scan_history.csv", ["ts", "strategy", "equity"],
               [[now, n, f"{equity(b, prices):.3f}"] for n, b in state["books"].items()])
        state["history_ts"] = now
    state["updated"] = now
    save(state)


def report(state):
    out = [f"{'strategy':12}{'equity':>8}{'maxDD':>7}{'closed':>7}{'win%':>6}{'fees':>7}{'open':>5}"]
    for name, b in state["books"].items():
        win = 100 * b["wins"] / b["closed"] if b["closed"] else 0
        out.append(f"{name:12}{equity(b, state['prices']):8.2f}{b['max_dd']:7.1%}{b['closed']:7d}{win:6.0f}"
                   f"{b['fees']:7.2f}{len(b['positions']):5d}")
    return "\n".join(out)


def run():
    log = logs.get("scanner")
    log.info("started")
    while True:
        try:
            state = load()
            tick(state)
        except Exception as e:
            log.error("%s: %s", type(e).__name__, e)
        time.sleep(5)


# ---------- backtest ----------
def simulate(market, start_ts):
    """Replay candle by candle. Stops are checked on closes only; funding is ignored."""
    index = {s: {c[0]: i for i, c in enumerate(cs)} for s, cs in market.items()}
    books, prices = {n: new_book() for n in STRATEGIES}, {}
    for ts in sorted({t for ix in index.values() for t in ix if t >= start_ts}):
        window = {}
        for s, ix in index.items():
            i = ix.get(ts)
            if i is not None:
                window[s] = market[s][max(0, i - 60):i + 1]
                prices[s] = market[s][i][3]
        for name, book in books.items():
            check_exits(name, book, prices, ts + BAR)
            on_bar(name, book, window, prices, ts + BAR)
    return books, prices


def backtest(days=14):
    symbols = universe(tickers())
    market = {}
    for i, s in enumerate(symbols, 1):
        print(f"\rloading {i}/{len(symbols)} {s:16}", end="", flush=True)
        market[s] = klines(s, days * 288 + 60)
    start = int(time.time()) - days * 86400
    books, prices = simulate(market, start)
    print(f"\n{days} days, {len(symbols)} symbols (picked by TODAY's volume, which flatters the result)")
    print(report({"books": books, "prices": prices}))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "run":
        run()
    elif cmd == "status":
        print(report(load()))
    elif cmd == "backtest":
        backtest(int(sys.argv[2]) if len(sys.argv) > 2 else 14)
    else:
        sys.exit(__doc__)
