"""Read-only dashboard for the paper bot. Run: uvicorn web:app --host 127.0.0.1 --port 8000"""
import csv, os, secrets, time
from collections import deque

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import HTMLResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials

import analyze
import bot
import scanner

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
basic = HTTPBasic()


def auth(c: HTTPBasicCredentials = Depends(basic)):
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not password:
        raise HTTPException(503, "Set ADMIN_PASSWORD")
    user = os.environ.get("ADMIN_USER", "admin")
    ok_user = secrets.compare_digest(c.username.encode(), user.encode())
    ok_pass = secrets.compare_digest(c.password.encode(), password.encode())
    if not (ok_user and ok_pass):
        raise HTTPException(401, "Wrong login", headers={"WWW-Authenticate": "Basic"})


def tail(filename, n):
    try:
        with open(os.path.join(bot.DATA, filename), newline="") as f:
            return list(deque(csv.DictReader(f), maxlen=n))
    except FileNotFoundError:
        return []


@app.get("/api/state", dependencies=[Depends(auth)])
def state():
    s = bot.load()
    history = {}
    for r in tail("history.csv", 20000):          # about a week at one point per 5 minutes
        history.setdefault(r["strategy"], []).append(float(r["equity"]))
    rows = []
    for name, a in s["accounts"].items():
        market, tf, _ = bot.STRATEGIES[name]
        eq = bot.equity(a, s["prices"][market])
        side = "STOP" if a["halted"] else "long" if a["qty"] > 0 else "short" if a["qty"] < 0 else "cash"
        rows.append({"name": name, "market": market, "tf": tf, "equity": eq, "pnl": eq - bot.START,
                     "max_dd": a["max_dd"], "trades": a["trades"], "fees": a["fees"],
                     "funding": a["funding"], "side": side, "history": history.get(name, [])})
    rows.sort(key=lambda r: r["equity"], reverse=True)
    updated = s.get("updated", 0)
    return {"price": s["prices"].get("linear"), "updated": updated,
            "stale": time.time() - updated > 180, "days": (time.time() - s["started"]) / 86400,
            "strategies": rows, "trades": tail("trades.csv", 50)[::-1]}


def thin(values, n=300):
    step = max(1, len(values) // n)
    return values[::-1][::step][::-1]            # always keeps the latest point


@app.get("/api/scan", dependencies=[Depends(auth)])
def scan():
    s = scanner.load()
    prices, history, trades = s["prices"], {}, tail("scan_trades.csv", 3000)
    for r in tail("scan_history.csv", 30000):
        history.setdefault(r["strategy"], []).append(float(r["equity"]))
    books = []
    for name, b in s["books"].items():
        positions = []
        for sym, p in b["positions"].items():
            px = prices.get(sym, p["entry"])
            positions.append({"symbol": sym, "side": "long" if p["qty"] > 0 else "short", "entry": p["entry"],
                              "price": px, "size": abs(p["qty"]) * px,
                              "pnl": p["qty"] * (px - p["entry"]) - p["cost"] + p["funding"],
                              "minutes": (time.time() - p["opened"]) / 60})
        eq = scanner.equity(b, prices)
        books.append({"name": name, "title": scanner.STRATEGIES[name]["title"], "equity": eq,
                      "pnl": eq - scanner.START, "max_dd": b["max_dd"], "closed": b["closed"],
                      "win": b["wins"] / b["closed"] if b["closed"] else 0, "fees": b["fees"],
                      "funding": b["funding"], "halted": b["halted"], "positions": positions,
                      "coins": [{"symbol": k, **v} for k, v in b["stats"].items()],
                      "signals": b["signals"][::-1],
                      "trades": [t for t in trades if t["strategy"] == name][-100:][::-1],
                      "history": thin(history.get(name, []))})
    return {"updated": s["updated"], "stale": time.time() - s["updated"] > 90,
            "universe": s["universe"], "books": books}


@app.get("/api/analysis", dependencies=[Depends(auth)])
def analysis():
    return analyze.collect()


@app.get("/api/export", dependencies=[Depends(auth)])
def export():
    name = time.strftime("paper-export-%Y%m%d-%H%M.zip", time.gmtime())
    return Response(analyze.export_bytes(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/", response_class=HTMLResponse, dependencies=[Depends(auth)])
def index():
    return PAGE


PAGE = """<!doctype html>
<html lang="uk"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Paper-бот</title>
<style>
body{font:14px system-ui,sans-serif;background:#0f1216;color:#e6e6e6;margin:16px}
h1{font-size:18px} h2{font-size:15px;margin-top:24px}
nav{display:flex;flex-wrap:wrap;gap:6px;margin:12px 0}
button,select{background:#1b2027;color:#e6e6e6;border:1px solid #2a2f36;border-radius:6px;padding:6px 12px;cursor:pointer}
button.on{background:#2d5a9e;border-color:#6aa9ff}
.wrap{overflow:auto;max-height:420px} table{border-collapse:collapse;width:100%}
td,th{padding:6px 10px;border-bottom:1px solid #2a2f36;text-align:right;white-space:nowrap}
th{cursor:pointer;color:#9aa4b2}
td:first-child,th:first-child{text-align:left}
.up{color:#4cc38a}.down{color:#ff6b6b}.warn{color:#ffb020}
.cards{display:flex;flex-wrap:wrap;gap:8px}.card{background:#1b2027;border-radius:8px;padding:8px 14px}
.card small{display:block;color:#9aa4b2}.card b{font-size:17px}
polyline{fill:none;stroke:#6aa9ff;stroke-width:1.5}
</style></head><body>
<h1>Paper-бот: віртуальні гроші</h1>
<nav id="tabs"></nav>
<div id="head">Завантаження...</div>
<div id="main"></div>
<script>
let tab = "btc", coin = "", btc = null, scan = null, report = null;
const sorts = {};
const el = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };
const money = v => ({v: v, text: v.toFixed(2), cls: v >= 0 ? "up" : "down"});
const num = (v, text) => ({v: v, text: text === undefined ? v : text});
const pct = v => num(v, (v * 100).toFixed(1) + "%");
const when = ts => new Date(ts * 1000).toLocaleTimeString();

function spark(v, w, h) {
  const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
  svg.setAttribute("width", w); svg.setAttribute("height", h);
  if (v.length > 1) {
    const lo = Math.min(...v), span = (Math.max(...v) - lo) || 1;
    const line = document.createElementNS(ns, "polyline");
    line.setAttribute("points", v.map((y, i) => (i * w / (v.length - 1)) + "," + (h - 2 - (y - lo) / span * (h - 4))).join(" "));
    svg.append(line);
  }
  return svg;
}

// sortable table: click a header to sort, click again to reverse
function table(id, title, columns, rows) {
  const main = document.getElementById("main");
  main.append(el("h2", title));
  if (!rows.length) { main.append(el("div", "Поки порожньо")); return; }
  const s = sorts[id];
  const value = c => (c && typeof c === "object" && !(c instanceof Node)) ? c.v : c;
  if (s) rows = [...rows].sort((a, b) => (value(a[s.col]) > value(b[s.col]) ? 1 : value(a[s.col]) < value(b[s.col]) ? -1 : 0) * s.dir);
  const wrap = el("div", undefined, "wrap"), t = el("table"), head = t.insertRow();
  columns.forEach((c, i) => {
    const th = el("th", c);
    th.onclick = () => { sorts[id] = {col: i, dir: s && s.col === i ? -s.dir : -1}; draw(); };
    head.append(th);
  });
  for (const r of rows) {
    const tr = t.insertRow();
    for (const c of r) {
      const td = tr.insertCell();
      if (c instanceof Node) td.append(c);
      else if (c && typeof c === "object") { td.textContent = c.text; if (c.cls) td.className = c.cls; }
      else td.textContent = c;
    }
  }
  wrap.append(t); main.append(wrap);
}

function status(updated, stale, extra) {
  const head = document.getElementById("head");
  head.textContent = updated ? extra + " | оновлено " + when(updated) + (stale ? " | УВАГА: процес не оновлює дані" : "")
    : "Даних ще немає: процес не зробив першого кроку";
  head.className = stale && updated ? "warn" : "";
}

function drawBtc() {
  status(btc.updated, btc.stale, "BTC " + btc.price + " | день " + (btc.days || 0).toFixed(1));
  table("btc", "10 стратегій по BTC",
    ["Стратегія", "Свічки", "Баланс $", "PnL $", "Макс. просадка", "Угоди", "Комісії", "Funding", "Позиція", "Графік"],
    btc.strategies.map(r => [r.name, r.tf, num(r.equity, r.equity.toFixed(2)), money(r.pnl), pct(r.max_dd), r.trades,
      num(r.fees, r.fees.toFixed(2)), num(r.funding, r.funding.toFixed(2)), r.side, spark(r.history, 120, 28)]));
  table("btct", "Останні угоди (UTC)", ["Час", "Стратегія", "Ціна", "Ціль", "Баланс $"],
    btc.trades.map(x => [x.utc, x.strategy, +x.price, +x.target, +x.equity]));
}

function drawOverview() {
  status(scan.updated, scan.stale, "Монет у скані: " + scan.universe.length);
  table("ov", "Стратегії по всьому ринку",
    ["Стратегія", "Баланс $", "PnL $", "Макс. просадка", "Закрито", "Win rate", "Комісії", "Funding", "Відкрито", "Графік"],
    scan.books.map(b => [b.title + (b.halted ? " (STOP)" : ""), num(b.equity, b.equity.toFixed(2)), money(b.pnl), pct(b.max_dd),
      b.closed, pct(b.win), num(b.fees, b.fees.toFixed(2)), num(b.funding, b.funding.toFixed(2)), b.positions.length, spark(b.history, 120, 28)]));
  document.getElementById("main").append(el("p", "Монети: " + scan.universe.join(", ")));
}

function drawBook(b) {
  const main = document.getElementById("main");
  status(scan.updated, scan.stale, b.title + (b.halted ? " | ЗУПИНЕНА стопом $80" : ""));
  const cards = el("div", undefined, "cards");
  for (const [label, value] of [["Баланс $", b.equity.toFixed(2)], ["PnL $", b.pnl.toFixed(2)], ["Макс. просадка", pct(b.max_dd).text],
       ["Закрито угод", b.closed], ["Win rate", pct(b.win).text], ["Комісії $", b.fees.toFixed(2)], ["Funding $", b.funding.toFixed(2)]]) {
    const c = el("div", undefined, "card"); c.append(el("small", label), el("b", value)); cards.append(c);
  }
  main.append(cards, spark(b.history, 600, 90), el("br"));
  const coins = [...new Set([...b.positions, ...b.coins, ...b.trades, ...b.signals].map(x => x.symbol))].sort();
  const pick = el("select");
  pick.append(new Option("Усі монети", ""), ...coins.map(c => new Option(c, c)));
  if (coin && !coins.includes(coin)) pick.append(new Option(coin, coin));
  pick.value = coin;
  pick.onchange = () => { coin = pick.value; pick.blur(); draw(); };
  main.append(el("span", "Монета: "), pick);
  const only = list => coin ? list.filter(x => x.symbol === coin) : list;
  table("pos", "Відкриті позиції", ["Монета", "Сторона", "Вхід", "Зараз", "Розмір $", "PnL $", "Хвилин"],
    only(b.positions).map(p => [p.symbol, p.side, p.entry.toPrecision(6) * 1, p.price, num(p.size, p.size.toFixed(2)), money(p.pnl), Math.round(p.minutes)]));
  table("coins", "Результат по монетах (закриті угоди)", ["Монета", "Угоди", "Win rate", "PnL $", "Комісії $"],
    only(b.coins).sort((x, y) => y.pnl - x.pnl).map(c => [c.symbol, c.trades, pct(c.wins / c.trades), money(c.pnl), num(c.fees, c.fees.toFixed(3))]));
  table("tr", "Угоди (UTC)", ["Час", "Монета", "Дія", "Сторона", "Ціна", "PnL $", "Причина"],
    only(b.trades).map(t => [t.utc, t.symbol, t.action, t.side, +t.price, t.pnl === "" ? "" : money(+t.pnl), t.reason]));
  table("sig", "Сигнали сканера", ["Час", "Монета", "Сторона", "Взято"],
    only(b.signals).map(x => [when(x.ts), x.symbol, x.side > 0 ? "long" : "short", x.taken ? "так" : "ні"]));
}

function drawAnalysis() {
  const main = document.getElementById("main"), h = report.health;
  const bad = Object.entries(h.processes).filter(([k, v]) => !v.ok).map(([k]) => k);
  const head = document.getElementById("head");
  head.textContent = (bad.length ? "НЕ ОНОВЛЮЄТЬСЯ: " + bad.join(", ") : "Усі процеси працюють") + " | помилок у логах: " + h.errors
    + " | еталон BTC: " + (report.benchmark === null ? "-" : pct(report.benchmark).text);
  head.className = bad.length ? "warn" : "";
  const link = el("a", "Скачати все для аналізу (.zip)"); link.href = "api/export"; link.style.color = "#6aa9ff";
  main.append(el("p"), link);
  const opt = (v, f) => v === null || v === undefined ? num(-1e9, "-") : f(v);
  const dec = v => num(v, v.toFixed(2));
  table("an", "Порівняння всіх стратегій",
    ["Стратегія", "Днів", "Дохід", "Просадка", "Закрито", "Win", "Profit factor", "t", "Sharpe", "Комісії $", "Простій год", "Вердикт"],
    report.strategies.map(m => [m.name, dec(m.days), pct(m.return), pct(m.max_dd), m.closed, opt(m.win, pct), opt(m.profit_factor, dec),
      opt(m.t, dec), opt(m.sharpe, dec), dec(m.fees), dec(m.downtime_h), m.verdict]));
  if (h.last_errors.length) table("er", "Останні помилки", ["Рядок логу"], h.last_errors.map(x => [x]));
  main.append(el("p", "Менше 30 угод або t нижче 2: висновків ще немає."));
}

function draw() {
  const nav = document.getElementById("tabs");
  const tabs = [["btc", "BTC (10)"], ["market", "Ринок: огляд"], ["analysis", "Аналіз"], ...(scan ? scan.books.map(b => [b.name, b.title]) : [])];
  nav.replaceChildren(...tabs.map(([id, title]) => {
    const b = el("button", title, id === tab ? "on" : "");
    b.onclick = () => { tab = id; coin = ""; draw(); if (id === "analysis") load(); };
    return b;
  }));
  const main = document.getElementById("main");
  const scrolled = [...main.querySelectorAll(".wrap")].map(w => [w.scrollTop, w.scrollLeft]), y = window.scrollY;
  main.replaceChildren();
  if (tab === "btc" && btc) drawBtc();
  else if (tab === "market" && scan) drawOverview();
  else if (tab === "analysis") { if (report) drawAnalysis(); }
  else if (scan) { const b = scan.books.find(x => x.name === tab); if (b) drawBook(b); }
  main.querySelectorAll(".wrap").forEach((w, i) => { if (scrolled[i]) [w.scrollTop, w.scrollLeft] = scrolled[i]; });
  window.scrollTo(0, y);
}

async function get(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error("HTTP " + res.status);
  return res.json();
}
async function load() {
  try {
    [btc, scan] = await Promise.all([get("api/state"), get("api/scan")]);
    if (tab === "analysis") report = await get("api/analysis");
    if (document.activeElement.tagName !== "SELECT") draw();
  } catch (e) {
    const head = document.getElementById("head");
    head.textContent = "Немає зв'язку: " + e.message; head.className = "warn";
  }
}
load(); setInterval(load, 5000);
</script></body></html>"""
