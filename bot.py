#!/usr/bin/env python3
"""Paper-trading 10 strategies on public Bybit data. No API keys, no real orders.

  python3 bot.py run        # loop forever (virtual $100 per strategy)
  python3 bot.py once       # single tick
  python3 bot.py status     # leaderboard
  python3 bot.py backtest   # same strategies on history, with fees and funding
"""
import json, math, os, sys, time, urllib.parse, urllib.request

BASE = os.environ.get("BYBIT_BASE", "https://api.bybit.com")
DATA = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
SYMBOL = "BTCUSDT"
START = 100.0
STOP = 80.0                    # account is closed and halted at this equity
SLIP = 0.0002
FEE = {"spot": 0.001, "linear": 0.00055}   # taker; check your own tier
TF = {"15": 900, "60": 3600, "240": 14400, "D": 86400}


# ---------- indicators: each returns a target weight per candle, in [-1, 1] ----------
def sma(p, k):
    out, s = [None] * len(p), 0.0
    for i, x in enumerate(p):
        s += x
        if i >= k:
            s -= p[i - k]
        if i >= k - 1:
            out[i] = s / k
    return out


def ema(p, k):
    a, out = 2 / (k + 1), [p[0]]
    for x in p[1:]:
        out.append(out[-1] + a * (x - out[-1]))
    return out


def donchian(p, entry, short):
    exit_, pos, out = entry // 2, 0, [0] * len(p)
    for i in range(entry, len(p)):
        if pos == 1 and p[i] < min(p[i - exit_:i]):
            pos = 0
        elif pos == -1 and p[i] > max(p[i - exit_:i]):
            pos = 0
        if pos == 0:
            if p[i] > max(p[i - entry:i]):
                pos = 1
            elif short and p[i] < min(p[i - entry:i]):
                pos = -1
        out[i] = pos
    return out


def ensemble(p, short, target_vol=0.40):
    """Daily candles only (volatility is annualised with 365)."""
    parts = [donchian(p, k, short) for k in (20, 40, 80, 150)]
    out, cur = [0.0] * len(p), 0.0
    for i in range(150, len(p)):
        r = [math.log(p[j] / p[j - 1]) for j in range(i - 29, i + 1)]
        m = sum(r) / 30
        vol = math.sqrt(sum((x - m) ** 2 for x in r) / 29 * 365)
        w = sum(d[i] for d in parts) / 4 * (min(1.0, target_vol / vol) if vol else 1.0)
        if w == 0 or abs(w - cur) > 0.10:
            cur = w
        out[i] = cur
    return out


def sma_filter(p, k):
    return [1 if a is not None and x > a else 0 for x, a in zip(p, sma(p, k))]


def ema_cross(p, fast, slow, short):
    f, s = ema(p, fast), ema(p, slow)
    return [0 if i < slow else (1 if f[i] > s[i] else (-1 if short else 0)) for i in range(len(p))]


def momentum(p, k):
    return [0 if i < k else (1 if p[i] > p[i - k] else -1) for i in range(len(p))]


def rsi_reversion(p, k=14):
    pos, out = 0, [0] * len(p)
    for i in range(k, len(p)):
        d = [p[j] - p[j - 1] for j in range(i - k + 1, i + 1)]
        up = sum(x for x in d if x > 0)
        total = sum(abs(x) for x in d)
        r = 100 * up / total if total else 50
        if (pos == 1 and r >= 50) or (pos == -1 and r <= 50):
            pos = 0
        if pos == 0:
            pos = 1 if r < 30 else (-1 if r > 70 else 0)
        out[i] = pos
    return out


# name: (market, timeframe, signal function)
STRATEGIES = {
    "01_hold_benchmark":  ("spot",   "D",   lambda p: [1] * len(p)),
    "02_ensemble_spot":   ("spot",   "D",   lambda p: ensemble(p, False)),
    "03_ensemble_ls":     ("linear", "D",   lambda p: ensemble(p, True)),
    "04_sma50_spot":      ("spot",   "D",   lambda p: sma_filter(p, 50)),
    "05_ema20_100_spot":  ("spot",   "D",   lambda p: ema_cross(p, 20, 100, False)),
    "06_momentum30_ls":   ("linear", "D",   lambda p: momentum(p, 30)),
    "07_donchian_4h_ls":  ("linear", "240", lambda p: donchian(p, 20, True)),
    "08_ema9_21_1h_ls":   ("linear", "60",  lambda p: ema_cross(p, 9, 21, True)),
    "09_donchian_15m_ls": ("linear", "15",  lambda p: donchian(p, 20, True)),
    "10_rsi_15m_ls":      ("linear", "15",  lambda p: rsi_reversion(p)),
}


# ---------- exchange (public endpoints only) ----------
def api(path, **params):
    url = f"{BASE}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "paper-bot"})
    with urllib.request.urlopen(req, timeout=20) as r:
        body = json.load(r)
    if body.get("retCode") != 0:
        raise RuntimeError(f"Bybit: {body.get('retMsg')}")
    return body["result"]


def candles(market, tf, bars):
    """Closed candles only, oldest first: [(open_ts, close_price)]."""
    rows, end = {}, None
    while len(rows) < bars + 1:
        extra = {"end": end} if end else {}
        page = api("/v5/market/kline", category=market, symbol=SYMBOL, interval=tf, limit=1000, **extra)["list"]
        if not page:
            break
        for r in page:
            rows[int(r[0]) // 1000] = float(r[4])
        end = min(int(r[0]) for r in page) - 1
        if len(page) < 1000:
            break
    now = time.time()
    return sorted((t, c) for t, c in rows.items() if t + TF[tf] <= now)[-bars:]


def price(market):
    return float(api("/v5/market/tickers", category=market, symbol=SYMBOL)["list"][0]["lastPrice"])


def funding_since(start):
    """[(ts, rate)] with ts > start, oldest first."""
    out, end = {}, int(time.time() * 1000)
    while True:
        page = api("/v5/market/funding/history", category="linear", symbol=SYMBOL,
                   startTime=int(start * 1000), endTime=end, limit=200)["list"]
        for r in page:
            out[int(r["fundingRateTimestamp"]) // 1000] = float(r["fundingRate"])
        if len(page) < 200:
            break
        end = min(int(r["fundingRateTimestamp"]) for r in page) - 1
    return sorted((t, v) for t, v in out.items() if t > start)


# ---------- virtual account ----------
def new_account():
    return {"cash": START, "qty": 0.0, "target": 0.0, "trades": 0, "fees": 0.0,
            "funding": 0.0, "peak": START, "max_dd": 0.0, "halted": False, "funding_ts": 0}


def equity(a, px):
    return a["cash"] + a["qty"] * px


def trade_to(a, weight, px, market):
    """Move the position to `weight` * equity at price px, paying fee and slippage."""
    if market == "spot":
        weight = max(0.0, weight)
    weight = max(-1.0, min(1.0, weight))
    # keep a small reserve so that a full spot buy never borrows to pay costs
    wanted = weight * max(equity(a, px), 0.0) * (1 - FEE[market] - SLIP) / px
    delta = wanted - a["qty"]
    if abs(delta) * px < 0.01:
        return False
    fill = px * (1 + SLIP if delta > 0 else 1 - SLIP)
    fee = abs(delta) * fill * FEE[market]
    a["cash"] -= delta * fill + fee
    a["qty"] = wanted
    a["fees"] += fee
    a["trades"] += 1
    return True


def apply_funding(a, rate, px):
    cost = a["qty"] * px * rate          # long pays a positive rate, short receives it
    a["cash"] -= cost
    a["funding"] -= cost


def step(a, target, px, market):
    """One decision: stop-loss first, then rebalance only if the signal changed."""
    if a["halted"]:
        return False
    traded = False
    if equity(a, px) <= STOP:
        traded = trade_to(a, 0.0, px, market)
        a["halted"], a["target"] = True, 0.0
    elif target != a["target"]:
        traded = trade_to(a, target, px, market)
        a["target"] = target
    e = equity(a, px)
    a["peak"] = max(a["peak"], e)
    a["max_dd"] = max(a["max_dd"], 1 - e / a["peak"])
    return traded


# ---------- live paper loop ----------
def load():
    try:
        with open(os.path.join(DATA, "state.json")) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"started": int(time.time()), "accounts": {}, "prices": {}, "reported": ""}


def save(state):
    os.makedirs(DATA, exist_ok=True)
    tmp = os.path.join(DATA, "state.json.tmp")
    with open(tmp, "w") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, os.path.join(DATA, "state.json"))


def log_trade(name, px, a):
    path = os.path.join(DATA, "trades.csv")
    new = not os.path.exists(path)
    os.makedirs(DATA, exist_ok=True)
    with open(path, "a") as f:
        if new:
            f.write("utc,strategy,price,target,qty,equity\n")
        f.write(f"{time.strftime('%F %T', time.gmtime())},{name},{px},{a['target']:.3f},"
                f"{a['qty']:.8f},{equity(a, px):.2f}\n")


def log_history(state):
    os.makedirs(DATA, exist_ok=True)
    path = os.path.join(DATA, "history.csv")
    new = not os.path.exists(path)
    with open(path, "a") as f:
        if new:
            f.write("ts,strategy,equity\n")
        for name, a in state["accounts"].items():
            f.write(f"{int(time.time())},{name},{equity(a, state['prices'][STRATEGIES[name][0]]):.2f}\n")


def tick(state):
    cache, prices = {}, {m: price(m) for m in FEE}
    now = int(time.time())
    oldest = min([a["funding_ts"] for a in state["accounts"].values() if a["qty"]] or [now])
    rates = funding_since(oldest) if oldest < now else []
    for name, (market, tf, signal) in STRATEGIES.items():
        a = state["accounts"].setdefault(name, new_account())
        if (market, tf) not in cache:
            cache[market, tf] = candles(market, tf, 1000)
        data = cache[market, tf]
        px = prices[market]
        if market == "linear":
            if a["qty"]:
                for ts, rate in rates:
                    if ts > a["funding_ts"]:
                        apply_funding(a, rate, px)
            a["funding_ts"] = now
        if step(a, signal([c for _, c in data])[-1], px, market):
            log_trade(name, px, a)
    state["prices"], state["updated"] = prices, now
    if now - state.get("history_ts", 0) >= 300:
        log_history(state)
        state["history_ts"] = now
    save(state)


def report(state):
    if not state["accounts"]:
        return "No data yet. Run: python3 bot.py once"
    rows = []
    for name, a in state["accounts"].items():
        px = state["prices"][STRATEGIES[name][0]]
        side = "long" if a["qty"] > 0 else "short" if a["qty"] < 0 else "cash"
        rows.append((equity(a, px), name, a, "STOP" if a["halted"] else side))
    days = (time.time() - state["started"]) / 86400
    out = [f"Day {days:.1f}", f"{'strategy':20}{'equity':>8}{'maxDD':>7}{'trades':>7}{'fees':>7}  pos"]
    for e, name, a, side in sorted(rows, key=lambda r: r[0], reverse=True):
        out.append(f"{name:20}{e:8.2f}{a['max_dd']:7.1%}{a['trades']:7d}{a['fees']:7.2f}  {side}")
    return "\n".join(out)


def telegram(text):
    token, chat = os.environ.get("TG_TOKEN"), os.environ.get("TG_CHAT")
    if not (token and chat):
        return
    data = urllib.parse.urlencode({"chat_id": chat, "text": f"<pre>{text}</pre>", "parse_mode": "HTML"}).encode()
    urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data, timeout=20).close()


def run():
    import logs
    log = logs.get("bot")
    log.info("started, %d strategies", len(STRATEGIES))
    while True:
        state = load()
        try:
            before = {n: a["trades"] for n, a in state["accounts"].items()}
            tick(state)
            for n, a in state["accounts"].items():
                if a["trades"] != before.get(n, 0):
                    log.info("trade %s target=%.3f equity=%.2f%s", n, a["target"],
                             equity(a, state["prices"][STRATEGIES[n][0]]), " STOP" if a["halted"] else "")
            today = time.strftime("%F", time.gmtime())
            if state["reported"] != today:
                log.info("daily\n%s", report(state))
                telegram(report(state))
                state["reported"] = today
                save(state)
        except Exception as e:  # network hiccups must not kill the loop; never print URLs with tokens
            log.error("%s: %s", type(e).__name__, e)
        time.sleep(60)


# ---------- backtest ----------
def simulate(data, weights, market, rates, begin):
    """Signal from candle i-1 close is executed at that close; stop is checked on closes only."""
    a, k = new_account(), 0
    for i in range(max(begin, 1), len(data)):
        prev_t, prev_px = data[i - 1]
        t, px = data[i]
        step(a, weights[i - 1], prev_px, market)
        while k < len(rates) and rates[k][0] <= t:
            if market == "linear" and rates[k][0] > prev_t:
                apply_funding(a, rates[k][1], px)
            k += 1
        e = equity(a, px)
        a["peak"] = max(a["peak"], e)
        a["max_dd"] = max(a["max_dd"], 1 - e / a["peak"])
    return a, equity(a, data[-1][1])


def backtest():
    days = {"D": 730, "240": 365, "60": 365, "15": 365}
    rates = funding_since(time.time() - 731 * 86400)
    cache = {}
    print(f"{'strategy':20}{'days':>5}{'end $':>8}{'maxDD':>7}{'trades':>7}{'fees':>8}  stop")
    for name, (market, tf, signal) in STRATEGIES.items():
        want = days[tf] * 86400 // TF[tf]
        warmup = 200
        if (market, tf) not in cache:
            cache[market, tf] = candles(market, tf, want + warmup)
        data = cache[market, tf]
        begin = max(len(data) - want, min(warmup, len(data) - 1))
        a, end = simulate(data, signal([c for _, c in data]), market, rates, begin)
        span = (data[-1][0] - data[begin][0]) / 86400
        print(f"{name:20}{span:5.0f}{end:8.2f}{a['max_dd']:7.1%}{a['trades']:7d}{a['fees']:8.2f}"
              f"  {'yes' if a['halted'] else ''}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "run":
        run()
    elif cmd == "once":
        s = load()
        tick(s)
        print(report(s))
    elif cmd == "status":
        print(report(load()))
    elif cmd == "backtest":
        backtest()
    else:
        sys.exit(__doc__)
