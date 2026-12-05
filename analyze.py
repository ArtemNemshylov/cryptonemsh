#!/usr/bin/env python3
"""Analyse everything the paper bots wrote. Read-only for their data.

  python3 analyze.py            # print the report and save it to data/reports/
  python3 analyze.py export     # data/export.zip: report + trades + state + logs
  python3 analyze.py run        # daily report, alerts when a bot stops updating
"""
import calendar, csv, io, json, math, os, sys, time, zipfile
from collections import defaultdict

import bot, logs, scanner

MIN_TRADES, GOOD_TRADES, MIN_DAYS = 30, 100, 14


def path(*parts):
    return os.path.join(bot.DATA, *parts)


def rows(name):
    try:
        with open(path(name), newline="") as f:
            yield from csv.DictReader(f)
    except FileNotFoundError:
        return


def state(name):
    try:
        with open(path(name)) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def epoch(utc):
    return calendar.timegm(time.strptime(utc, "%Y-%m-%d %H:%M:%S"))


def histories(name):
    out = defaultdict(list)
    for r in rows(name):
        try:
            out[r["strategy"]].append((int(r["ts"]), float(r["equity"])))
        except (TypeError, ValueError):          # a line cut off by a crash
            continue
    return out


# ---------- metrics ----------
def curve(points, max_gap):
    """Return, drawdown, daily Sharpe and downtime from an equity history."""
    if not points:
        return {"days": 0.0, "return": 0.0, "max_dd": 0.0, "sharpe": None, "downtime_h": 0.0}
    peak, dd, down, days = bot.START, 0.0, 0.0, {}
    for i, (ts, e) in enumerate(points):
        peak = max(peak, e)
        dd = max(dd, 1 - e / peak)
        if i and ts - points[i - 1][0] > max_gap:
            down += ts - points[i - 1][0]
        days[ts // 86400] = e
    closes = [days[d] for d in sorted(days)]
    rets = [b / a - 1 for a, b in zip(closes, closes[1:]) if a > 0]
    sharpe = None
    if len(rets) >= MIN_DAYS:
        m = sum(rets) / len(rets)
        sd = math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1))
        sharpe = m / sd * math.sqrt(365) if sd else None
    return {"days": (points[-1][0] - points[0][0]) / 86400, "return": points[-1][1] / bot.START - 1,
            "max_dd": dd, "sharpe": sharpe, "downtime_h": down / 3600}


def trade_stats(pnls):
    n = len(pnls)
    wins, losses = [p for p in pnls if p > 0], [p for p in pnls if p <= 0]
    mean = sum(pnls) / n if n else 0.0
    t = None
    if n > 1:
        sd = math.sqrt(sum((p - mean) ** 2 for p in pnls) / (n - 1))
        t = mean / (sd / math.sqrt(n)) if sd else None
    return {"closed": n, "win": len(wins) / n if n else None, "expectancy": mean if n else None,
            "profit_factor": sum(wins) / -sum(losses) if sum(losses) < 0 else None,
            "avg_win": sum(wins) / len(wins) if wins else None,
            "avg_loss": sum(losses) / len(losses) if losses else None, "t": t, "net_closed": sum(pnls)}


def verdict(m):
    if m["halted"]:
        return "зупинена стопом"
    if m["closed"] < MIN_TRADES:
        return "мало даних"
    if m["net_closed"] <= 0 or m["return"] <= 0:
        return "мінус після витрат"
    if m["closed"] >= GOOD_TRADES and m["days"] >= MIN_DAYS and (m["t"] or 0) > 2 and m["max_dd"] < 0.2:
        return "кандидат на глибшу перевірку"
    return "плюс, але може бути везіння"


def breakdown(trades, key):
    groups = defaultdict(list)
    for t in trades:
        groups[t[key]].append(t["pnl"])
    out = [{"key": k, "closed": len(v), "pnl": sum(v), "win": sum(p > 0 for p in v) / len(v)} for k, v in groups.items()]
    return sorted(out, key=lambda r: r["pnl"], reverse=True)


# ---------- the two bots ----------
def btc_strategies():
    s = state("state.json")
    if not s:
        return []
    history, segments, last = histories("history.csv"), defaultdict(list), {}
    for r in rows("trades.csv"):
        try:
            name, eq, qty = r["strategy"], float(r["equity"]), float(r["qty"])
        except (TypeError, ValueError):
            continue
        if name in last and last[name][1]:        # equity change while a position was held
            segments[name].append(eq - last[name][0])
        last[name] = (eq, qty)
    out = []
    for name, a in s["accounts"].items():
        px = s["prices"][bot.STRATEGIES[name][0]]
        m = {"name": name, "group": "BTC", "equity": bot.equity(a, px), "fees": a["fees"], "funding": a["funding"],
             "orders": a["trades"], "halted": a["halted"], "by": {}}
        m.update(curve(history.get(name, []), 900))
        m.update(trade_stats(segments[name]))
        m["return"], m["max_dd"] = m["equity"] / bot.START - 1, max(m["max_dd"], a["max_dd"])
        out.append(m)
    return out


def market_strategies():
    s = state("scan_state.json")
    if not s:
        return []
    history, opened, closed, orders = histories("scan_history.csv"), {}, defaultdict(list), defaultdict(int)
    for r in rows("scan_trades.csv"):
        try:
            key, ts = (r["strategy"], r["symbol"]), epoch(r["utc"])
            orders[r["strategy"]] += 1
            if r["action"] == "open":
                opened[key] = ts
                continue
            closed[r["strategy"]].append({
                "symbol": r["symbol"], "side": r["side"], "reason": r["reason"], "pnl": float(r["pnl"]),
                "hour": time.gmtime(opened.get(key, ts)).tm_hour, "minutes": (ts - opened.get(key, ts)) / 60})
        except (TypeError, ValueError):
            continue
    out = []
    for name, b in s["books"].items():
        trades = closed[name]
        m = {"name": name, "group": "ринок", "equity": scanner.equity(b, s["prices"]), "fees": b["fees"],
             "funding": b["funding"], "orders": orders[name], "halted": b["halted"],
             "avg_minutes": sum(t["minutes"] for t in trades) / len(trades) if trades else None,
             "by": {k: breakdown(trades, k) for k in ("symbol", "reason", "side", "hour")}}
        m.update(curve(history.get(name, []), 300))
        m.update(trade_stats([t["pnl"] for t in trades]))
        m["return"], m["max_dd"] = m["equity"] / scanner.START - 1, max(m["max_dd"], b["max_dd"])
        out.append(m)
    return out


def health(now=None):
    now = now or time.time()
    out = {}
    for label, name, limit in (("BTC-бот", "state.json", 600), ("сканер", "scan_state.json", 600)):
        s = state(name)
        age = now - s.get("updated", 0) if s else None
        out[label] = {"age": age, "ok": age is not None and age <= limit}
    errors = []
    for name in ("bot", "scanner", "analyzer"):
        try:
            with open(path("logs", name + ".log"), errors="replace") as f:
                errors += [f"{name}: {line.rstrip()}" for line in f if " ERROR " in line]
        except FileNotFoundError:
            pass
    return {"processes": out, "errors": len(errors), "last_errors": errors[-10:]}


def collect():
    strategies = btc_strategies() + market_strategies()
    for m in strategies:
        m["verdict"] = verdict(m)
    hold = next((m for m in strategies if m["name"] == "01_hold_benchmark"), None)
    return {"generated": int(time.time()), "benchmark": hold["return"] if hold else None,
            "strategies": sorted(strategies, key=lambda m: m["return"], reverse=True), "health": health()}


# ---------- output ----------
def fmt(v, kind=""):
    if v is None:
        return "-"
    return f"{v:.1%}" if kind == "%" else f"{v:.2f}" if isinstance(v, float) else str(v)


def table(header, body):
    return ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)] + ["| " + " | ".join(r) + " |" for r in body]


def markdown(a):
    out = [f"# Звіт {time.strftime('%F %H:%M', time.gmtime(a['generated']))} UTC", "",
           f"Еталон (купив і тримаєш BTC): {fmt(a['benchmark'], '%')}", ""]
    out += table(["Стратегія", "Група", "Днів", "Дохід", "Просадка", "Закрито", "Win", "PF", "Очік. $", "t",
                  "Sharpe", "Комісії $", "Funding $", "Простій год", "Вердикт"],
                 [[m["name"], m["group"], fmt(m["days"]), fmt(m["return"], "%"), fmt(m["max_dd"], "%"), str(m["closed"]),
                   fmt(m["win"], "%"), fmt(m["profit_factor"]), "-" if m["expectancy"] is None else f"{m['expectancy']:.4f}",
                   fmt(m["t"]), fmt(m["sharpe"]), fmt(m["fees"]), fmt(m["funding"]), fmt(m["downtime_h"]), m["verdict"]]
                  for m in a["strategies"]])
    titles = {"symbol": "монетах", "reason": "причинах виходу", "side": "стороні", "hour": "годині входу (UTC)"}
    for m in a["strategies"]:
        for key, groups in m["by"].items():
            if groups:
                shown = groups if len(groups) <= 16 else groups[:8] + groups[-8:]
                out += ["", f"## {m['name']}: по {titles[key]}", ""]
                out += table(["Група", "Угод", "Win", "PnL $"],
                             [[str(g["key"]), str(g["closed"]), fmt(g["win"], "%"), fmt(g["pnl"])] for g in shown])
    h = a["health"]
    out += ["", "## Стан системи", ""]
    out += [f"- {k}: {'працює' if v['ok'] else 'НЕ ОНОВЛЮЄТЬСЯ'}" for k, v in h["processes"].items()]
    out += [f"- помилок у логах: {h['errors']}"] + [f"    {line}" for line in h["last_errors"]]
    out += ["", "## Як читати", "",
            f"- Менше {MIN_TRADES} закритих угод: висновків немає.",
            "- t нижче 2: результат не відрізнити від везіння. Угоди залежні між собою, тож t ще й завищує впевненість.",
            f"- Стратегій {len(a['strategies'])}: хоч одна може виглядати добре випадково.",
            "- У BTC-стратегій «угода» це відрізок між двома змінами позиції.",
            "- Усе це paper: реальне виконання буде іншим."]
    return "\n".join(out) + "\n"


def write_report():
    a = collect()
    text = markdown(a)
    os.makedirs(path("reports"), exist_ok=True)
    for name in (time.strftime("%F", time.gmtime()) + ".md", "latest.md"):
        with open(path("reports", name), "w") as f:
            f.write(text)
    return a, text


def export_bytes():
    """Zip with only the bots' own output; nothing from .env or the environment."""
    a = collect()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("report.md", markdown(a))
        z.writestr("report.json", json.dumps(a, indent=1))
        names = ["state.json", "scan_state.json", "trades.csv", "scan_trades.csv", "history.csv", "scan_history.csv"]
        for folder in ("logs", "reports"):
            if os.path.isdir(path(folder)):
                names += [f"{folder}/{n}" for n in sorted(os.listdir(path(folder)))[-30:]]
        for n in names:
            if os.path.isfile(path(n)):
                z.write(path(n), n)
    return buf.getvalue()


def run():
    log = logs.get("analyzer")
    was_ok, reported = {}, ""
    log.info("started")
    time.sleep(120)                              # let the bots write their first state
    while True:
        try:
            for label, v in health()["processes"].items():
                if was_ok.get(label, True) != v["ok"]:
                    text = f"{label}: {'знову працює' if v['ok'] else 'не оновлюється понад 10 хв'}"
                    log.warning(text)
                    bot.telegram(text)
                was_ok[label] = v["ok"]
            today = time.strftime("%F", time.gmtime())
            if reported != today:
                a, _ = write_report()
                summary = "\n".join(f"{m['name']:20}{m['return']:7.1%}{m['closed']:5d}" for m in a["strategies"])
                log.info("daily report saved\n%s", summary)
                if a["strategies"]:
                    bot.telegram(summary)
                    reported = today
        except Exception as e:
            log.error("%s: %s", type(e).__name__, e)
        time.sleep(300)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "run":
        run()
    elif cmd == "export":
        os.makedirs(bot.DATA, exist_ok=True)
        with open(path("export.zip"), "wb") as f:
            f.write(export_bytes())
        print(path("export.zip"))
    elif not cmd:
        print(write_report()[1])
    else:
        sys.exit(__doc__)
