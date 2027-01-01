#!/usr/bin/env python3
"""Insider purchases in large US stocks, watched day by day, with a forward record.
Standard library only. The page it writes (acciones.html) is in Spanish.

    SEC_USER_AGENT="Name email" python3 insider_panel.py --log insider-log.json --site site
    python3 insider_panel.py --log insider-log.json --site site --backfill-days 30

What insiders.py found (Nov 2026): open-market purchases by insiders of large stocks beat the
market by about +0.5 % over 20 sessions and +1.1 % over 60, after costs, every year since 2021
(not in 2017, 2019, 2020). This tool watches that signal going forward, so it can be checked on
data nobody has seen:

1. The pool: today's 1,000 most traded US stocks (refreshed weekly, kept in the log), mapped to
   SEC CIK numbers.
2. Every SEC business day not yet read: the daily form index; the Form 4s of those issuers;
   each one parsed for open-market purchases (transaction code P, acquired). One event per stock
   and filing day.
3. The forward record: each event is entered at the next session's open after the filing day,
   and at 20 and 60 sessions its return is compared with SPY's over the same days, minus 0.10 %
   costs. (The backtest compared with all liquid stocks; SPY is the simpler yardstick here.)
4. The page: recent purchases, the running record with its 95 % interval, the backtest year by
   year, and what it cannot promise.

The log (JSON) is the memory between runs: the GitHub workflow keeps it on the `panel` branch.
Not financial advice.
"""

import argparse
import datetime
import importlib.util
import json
import math
import os
import re
import statistics
import sys
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("ip_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ly = _load("layers")
fx = _load("factors")
fd = _load("fundamentals")
db = _load("dashboard")
scan = ly.scan

INDEX_URL = "https://www.sec.gov/Archives/edgar/daily-index/%d/QTR%d/form.%s.idx"
ARCHIVE = "https://www.sec.gov/Archives/"
HORIZONS = (20, 60)
COST_PCT = 0.10
POOL_DAYS = 7
BACKTEST = {  # insiders.py, large stocks, open-market purchases, measured Nov 2026
    "measured": "2026-11", "events": 16654, "excess_20": 0.52, "t_20": 3.9, "excess_60": 1.13, "t_60": 4.1,
    "years": [("2017", -0.4), ("2018", 0.9), ("2019", -0.9), ("2020", -0.5), ("2021", 1.3), ("2022", 0.8),
              ("2023", 0.4), ("2024", 1.7), ("2025", 0.6), ("2026*", 3.5)]}
ROLE_ES = {"ceo_cfo": "CEO/CFO", "officer": "Directivo", "director": "Consejero", "owner": "Accionista 10 %"}


class IPError(Exception):
    pass


# ---------------------------------------------------------------- SEC: index and Form 4

def parse_index(text):
    """A daily form.idx -> [(form, cik, file)] for Form 4 rows."""
    out = []
    for line in text.splitlines():
        if not line.startswith("4 "):
            continue
        m = re.search(r"\s(\d{1,10})\s+(\d{8})\s+(edgar/\S+)\s*$", line)
        if m:
            out.append(("4", int(m.group(1)), m.group(3)))
    return out


def _txt(node, path):
    el = node.find(path)
    return (el.text or "").strip() if el is not None and el.text else ""


def parse_form4(doc):
    """A Form 4 submission (.txt with the XML inside) -> dict, or None.
    {"symbol", "issuer", "owners": [(cik, name, role)], "value", "shares", "price", "plan", "sale_value"}:
    value, shares and price of the open-market purchases (code P, acquired), sale_value of the open-market
    sales (code S, disposed); plan = made under a 10b5-1 plan. None when the filing has neither."""
    i, j = doc.find("<ownershipDocument"), doc.find("</ownershipDocument>")
    if i < 0 or j < 0:
        return None
    try:
        root = ET.fromstring(doc[i:j + len("</ownershipDocument>")])
    except ET.ParseError:
        return None
    if _txt(root, "documentType") != "4":
        return None
    value = shares = sold = 0.0
    for t in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        code = _txt(t, "transactionCoding/transactionCode")
        ad = _txt(t, "transactionAmounts/transactionAcquiredDisposedCode/value")
        try:
            sh = float(_txt(t, "transactionAmounts/transactionShares/value") or 0)
            px = float(_txt(t, "transactionAmounts/transactionPricePerShare/value") or 0)
        except ValueError:
            continue
        if sh <= 0 or px <= 0 or sh * px > 5e9:
            continue
        if code == "P" and ad == "A":
            value += sh * px
            shares += sh
        elif code == "S" and ad == "D":
            sold += sh * px
    if value <= 0 and sold <= 0:
        return None
    owners = []
    for o in root.findall("reportingOwner"):
        title = _txt(o, "reportingOwnerRelationship/officerTitle").lower()
        is_off = _txt(o, "reportingOwnerRelationship/isOfficer") in ("1", "true")
        is_dir = _txt(o, "reportingOwnerRelationship/isDirector") in ("1", "true")
        words = re.split(r"[^a-z]+", title)
        if "chief executive" in title or "chief financial" in title or "ceo" in words or "cfo" in words:
            role = "ceo_cfo"
        elif is_off:
            role = "officer"
        elif is_dir:
            role = "director"
        else:
            role = "owner"
        owners.append((_txt(o, "reportingOwnerId/rptOwnerCik"), _txt(o, "reportingOwnerId/rptOwnerName"), role))
    return {"symbol": _txt(root, "issuer/issuerTradingSymbol").upper(), "issuer": _txt(root, "issuer/issuerName"),
            "owners": owners, "value": round(value, 2), "shares": shares,
            "price": round(value / shares, 4) if shares else None, "sale_value": round(sold, 2),
            "plan": _txt(root, "aff10b5One") in ("1", "true")}


def business_days(start, end):
    d, out = start, []
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += datetime.timedelta(days=1)
    return out


def read_day(day, ciks, ua, say=None):
    """All open-market purchases and sales filed on `day` by insiders of the issuers in `ciks`."""
    q = (day.month - 1) // 3 + 1
    try:
        idx = fd.sec_get(INDEX_URL % (day.year, q, day.strftime("%Y%m%d")), ua)
    except fd.FDError as e:
        if "HTTP 403" in str(e) or "no XBRL" in str(e) or "404" in str(e):
            return None                                   # a holiday, or not published yet
        raise
    files = sorted({f for _, cik, f in parse_index(idx) if cik in ciks})
    found = []
    for f in files:
        try:
            p = parse_form4(fd.sec_get(ARCHIVE + f, ua))
        except fd.FDError:
            continue
        if p:
            p["filed"] = day.isoformat()
            p["file"] = f
            found.append(p)
    if say:
        say("  %s: %d Form 4 of large issuers, %d with purchases, %d with sales"
            % (day, len(files), sum(1 for p in found if p["value"] > 0), sum(1 for p in found if p["sale_value"] > 0)))
    return found


# ---------------------------------------------------------------- the log

def new_log():
    return {"version": 1, "pool": {"date": None, "symbols": {}}, "days_read": [], "events": []}


def add_events(log, purchases):
    """Group purchases into one event per stock and filing day; keep events already there."""
    have = {(e["symbol"], e["filed"]) for e in log["events"]}
    group = {}
    for p in purchases:
        if p.get("value", 0) <= 0:
            continue                                      # a sale only: see add_sales
        if not p["symbol"] or p["symbol"] not in log["pool"]["symbols"]:
            continue
        k = (p["symbol"], p["filed"])
        g = group.setdefault(k, {"symbol": p["symbol"], "issuer": p["issuer"], "filed": p["filed"], "value": 0.0,
                                 "insiders": {}, "filings": []})
        if p["file"] in g["filings"]:
            continue
        g["filings"].append(p["file"])
        g["value"] = round(g["value"] + p["value"], 2)
        for cik, name, role in p["owners"]:
            g["insiders"][cik or name] = [name, role]
    added = 0
    for k, g in sorted(group.items()):
        if k in have:
            continue
        g["insiders"] = [[n, r] for n, r in g["insiders"].values()]
        g["entry"] = None
        g["out"] = {}
        log["events"].append(g)
        added += 1
    log["events"].sort(key=lambda e: (e["filed"], e["symbol"]))
    return added


SALES_DAYS = 120   # sales are context, not a signal: only the recent ones are kept


def add_sales(log, found, today):
    """Keep the open-market sales as context: one row per stock and filing day, the voluntary amount
    apart from the amount under a 10b5-1 plan. Rows older than SALES_DAYS are dropped."""
    sales = log.setdefault("sales", [])
    if found and not log.get("sales_since"):
        log["sales_since"] = min(p["filed"] for p in found)
    rows = {(x["symbol"], x["filed"]): x for x in sales}
    added = 0
    for p in found:
        if p.get("sale_value", 0) <= 0 or not p["symbol"] or p["symbol"] not in log["pool"]["symbols"]:
            continue
        k = (p["symbol"], p["filed"])
        x = rows.get(k)
        if x is None:
            x = rows[k] = {"symbol": p["symbol"], "issuer": p["issuer"], "filed": p["filed"], "voluntary": 0.0,
                           "plan": 0.0, "sellers": [], "filings": []}
            added += 1
        if p["file"] in x["filings"]:
            continue
        x["filings"].append(p["file"])
        x["plan" if p["plan"] else "voluntary"] = round(x["plan" if p["plan"] else "voluntary"] + p["sale_value"], 2)
        if not p["plan"]:
            for cik, name, role in p["owners"]:
                if not any(s[0] == name for s in x["sellers"]):
                    x["sellers"].append([name, role])
    cut = (today - datetime.timedelta(days=SALES_DAYS)).isoformat()
    log["sales"] = sorted((x for x in rows.values() if x["filed"] >= cut), key=lambda x: (x["filed"], x["symbol"]))
    return added


def activity(log, today, days=90):
    """{symbol: {"buys", "buy_value", "buyers", "sales_value", "sellers", "plan_value", "issuer"}} over the last
    `days` calendar days: purchases from the events, sales from the sales rows."""
    cut = (today - datetime.timedelta(days=days)).isoformat()
    out = {}

    def one(sym, issuer):
        return out.setdefault(sym, {"issuer": issuer, "buys": 0, "buy_value": 0.0, "buyers": set(),
                                    "sales_value": 0.0, "sellers": set(), "plan_value": 0.0})
    for x in log["events"]:
        if x["filed"] >= cut:
            a = one(x["symbol"], x["issuer"])
            a["buys"] += 1
            a["buy_value"] += x["value"]
            a["buyers"].update(n for n, _ in x["insiders"])
    for x in log.get("sales", []):
        if x["filed"] >= cut:
            a = one(x["symbol"], x["issuer"])
            a["sales_value"] += x["voluntary"]
            a["plan_value"] += x["plan"]
            a["sellers"].update(n for n, _ in x["sellers"])
    return out


def balance(a):
    """A plain label for a stock's recent insider activity (context, not a signal)."""
    if a["buy_value"] > 0 and a["sales_value"] <= 0:
        return "solo compras"
    if a["buy_value"] <= 0 and a["sales_value"] <= 0:
        return "solo ventas con plan"
    if a["buy_value"] <= 0:
        return "solo ventas"
    return "más compras" if a["buy_value"] >= a["sales_value"] else "más ventas"


def settle(log, get_bars, spy, today):
    """Fill each event's entry (the next session's open after filing) and, once there, its
    20- and 60-session result against SPY over the same days."""
    pending = [e for e in log["events"] if e["entry"] is None or len(e["out"]) < len(HORIZONS)]
    cache = {}
    for e in pending:
        if e["symbol"] not in cache:
            try:
                cache[e["symbol"]] = get_bars(e["symbol"])
            except (ly.LYError, scan.ScanError):
                cache[e["symbol"]] = None
        b = cache[e["symbol"]]
        if not b:
            continue
        filed = datetime.date.fromisoformat(e["filed"])
        k = next((i for i in range(len(b["d"]) - 1, -1, -1) if b["d"][i] <= filed), None)
        if k is None or k + 1 >= len(b["d"]):
            continue
        sk = next((i for i in range(len(spy["d"]) - 1, -1, -1) if spy["d"][i] <= filed), None)
        e["entry"] = {"date": b["d"][k + 1].isoformat(), "price": round(b["o"][k + 1], 4)}
        e["last"] = {"date": b["d"][-1].isoformat(), "price": round(b["c"][-1], 4)}
        for h in HORIZONS:
            if str(h) in e["out"] or k + h >= len(b["c"]) or sk is None or sk + h >= len(spy["c"]):
                continue
            r = (b["c"][k + h] / b["o"][k + 1] - 1) * 100
            m = (spy["c"][sk + h] / spy["o"][sk + 1] - 1) * 100
            e["out"][str(h)] = {"date": b["d"][k + h].isoformat(), "ret": round(r, 3), "spy": round(m, 3),
                                "excess": round(r - m - COST_PCT, 3)}
    log["settled_at"] = today.isoformat()


def record(log, h):
    xs = [e["out"][str(h)]["excess"] for e in log["events"] if str(h) in e["out"]]
    if not xs:
        return {"n": 0}
    n, m = len(xs), statistics.mean(xs)
    half = 1.96 * statistics.stdev(xs) / math.sqrt(n) if n > 1 else None
    wins = sum(1 for x in xs if x > 0)
    return {"n": n, "mean": round(m, 3), "ci95": (round(m - half, 3), round(m + half, 3)) if half else None,
            "beat": round(wins / float(n), 3), "beat_ci95": ly.tm.wilson(wins, n)}


# ---------------------------------------------------------------- the page

def money(x):
    return "{:,.0f}".format(x) if x >= 1000 else "{:,.2f}".format(x)


def market_context(spy, vix):
    """S&P 500 (SPY) trend, its return this year and over 12 months, its worst drop over 12 months,
    and the VIX. Kept in the log so the page can be written even when prices fail."""
    c, d = spy["c"], spy["d"]
    i = len(c) - 1
    s50, s200 = ly.sma(c, 50)[i], ly.sma(c, 200)[i]
    ytd0 = next((k for k in range(i, -1, -1) if d[k].year < d[i].year), None)
    y1 = next((k for k in range(i, -1, -1) if (d[i] - d[k]).days >= 365), None)
    peak, dd = 0.0, 0.0
    for x in c[y1 if y1 is not None else 0:]:
        peak = max(peak, x)
        dd = min(dd, x / peak - 1)
    if s50 and s200:
        trend = "up" if c[i] > s200 and s50 > s200 else "down" if c[i] < s200 else "mixed"
    else:
        trend = None
    out = {"date": d[i].isoformat(), "spy": round(c[i], 2), "sma50": round(s50, 2) if s50 else None,
           "sma200": round(s200, 2) if s200 else None, "trend": trend,
           "ytd_pct": round((c[i] / c[ytd0] - 1) * 100, 2) if ytd0 is not None else None,
           "y1_pct": round((c[i] / c[y1] - 1) * 100, 2) if y1 is not None else None,
           "y1_drawdown_pct": round(dd * 100, 1)}
    if vix and vix.get("c"):
        v = vix["c"][-1]
        out["vix"] = round(v, 2)
        out["vix_level"] = "calm" if v < 15 else "normal" if v < 20 else "nervous" if v < 30 else "fear"
    return out


_MC = []


def _mc():
    if not _MC:
        _MC.append(_load("macro"))
    return _MC[0]


def load_gpr(cache, today):
    """Caldara and Iacoviello's daily geopolitical risk (macro.py source), or None (no xlrd, no network)."""
    mc = _mc()
    try:
        g = mc.parse_gpr(mc.cached(cache, "gpr", today.isoformat(), lambda: mc._get(mc.GPR_URL)))
    except (OSError, ValueError) as ex:
        print("insider_panel.py: geopolitical risk not read: %s" % ex, file=sys.stderr)
        return None
    if not g:
        print("insider_panel.py: geopolitical risk not read: install xlrd", file=sys.stderr)
        return None
    return {k: mc.Daily(v) for k, v in g.items()}


def gpr_status(G, day):
    """The geopolitical risk as macro.py's states see it on `day` (values up to the day before)."""
    mc = _mc()
    w = G["gpr"].window(day, 30)
    if not w:
        return None
    hist = G["gpr"].window(day, 3 * 365 + 30) or []
    cur = sum(w) / float(len(w))
    means = [sum(hist[j - 29:j + 1]) / 30.0 for j in range(29, len(hist) - 30, 15)]
    return {"date": G["gpr"].d[mc.bisect.bisect_left(G["gpr"].d, day) - 1].isoformat(), "gpr30": round(cur, 1),
            "pct3y": round(sum(1 for m in means if m < cur) / float(len(means)), 3) if means else None,
            "high": mc.rolling_stat_state(G["gpr"], day, 30, 3 * 365, pct=0.9),
            "threat_spike": mc.rolling_stat_state(G["threat"], day, 7, 365, ratio=2.0),
            "act_spike": mc.rolling_stat_state(G["act"], day, 7, 365, ratio=2.0)}


def tag_geo(log, G):
    """Mark each event with the geopolitical state of its filing day, once, for the forward record."""
    mc = _mc()
    for e in log["events"]:
        if "gpr_high" not in e:
            e["gpr_high"] = mc.rolling_stat_state(G["gpr"], datetime.date.fromisoformat(e["filed"]), 30, 3 * 365,
                                                  pct=0.9)


def record_by(log, h, high):
    xs = [e["out"][str(h)]["excess"] for e in log["events"] if str(h) in e["out"] and e.get("gpr_high") is high]
    return {"n": len(xs), "mean": round(statistics.mean(xs), 3) if xs else None}


def highlight(x):
    """Why a purchase stands out (empty: an ordinary one): $1M or more, several insiders, CEO/CFO."""
    why = []
    if x["value"] >= 1e6:
        why.append("1M+")
    if len(x["insiders"]) >= 2:
        why.append("%d directivos" % len(x["insiders"]))
    if any(r == "ceo_cfo" for _, r in x["insiders"]):
        why.append("CEO/CFO")
    return why


def curve(log, h):
    """Cumulative excess % of the settled events at horizon h, in the order their result came in."""
    done = sorted((x["out"][str(h)]["date"], x["out"][str(h)]["excess"]) for x in log["events"] if str(h) in x["out"])
    out, acc = [], 0.0
    for d, v in done:
        acc += v
        out.append((d, round(acc, 3)))
    return out


def since_entry(x):
    ent, last = x.get("entry"), x.get("last")
    return (last["price"] / ent["price"] - 1) * 100 if ent and last else None


VIEWS = [  # (id, label, keep, sort key, newest first): written out, no JavaScript (the iframe blocks it)
    ("top", "⭐ Destacadas", lambda x: bool(highlight(x)), lambda x: x["filed"], True),
    ("new", "🕐 Más recientes", lambda x: True, lambda x: (x["filed"], x["value"]), True),
    ("big", "💰 Mayor importe", lambda x: True, lambda x: x["value"], True),
    ("many", "👥 Más directivos a la vez", lambda x: len(x["insiders"]) >= 2, lambda x: (len(x["insiders"]), x["value"]),
     True),
    ("best", "📈 Mejor desde la entrada", lambda x: since_entry(x) is not None, lambda x: since_entry(x), True),
    ("worst", "📉 Peor desde la entrada", lambda x: since_entry(x) is not None, lambda x: since_entry(x), False),
    ("ceo", "👔 Solo CEO/CFO", lambda x: any(r == "ceo_cfo" for _, r in x["insiders"]), lambda x: x["filed"], True),
]
VIEW_CSS = (".tdash .views input{position:absolute;opacity:0;pointer-events:none}"
            ".tdash .views label{display:inline-block;margin:0 6px 8px 0;padding:6px 10px;border:1px solid var(--line);"
            "border-radius:999px;font-size:13px;cursor:pointer;background:var(--card)}"
            ".tdash .views .view{display:none}"
            + "".join(".tdash .views #v-%s:checked~.bar label[for=v-%s]{background:var(--acc);color:#fff;"
                      "border-color:var(--acc)}.tdash .views #v-%s:checked~#p-%s{display:block}" % (k, k, k, k)
                      for k, _, _, _, _ in VIEWS))


def views_html(e, recent):
    """Radio buttons and one pre-sorted table per view: pure HTML and CSS, works without scripts."""
    radios = "".join("<input type='radio' name='vista' id='v-%s'%s>" % (k, " checked" if i == 0 else "")
                     for i, (k, _, _, _, _) in enumerate(VIEWS))
    bar = "<div class='bar'>%s</div>" % "".join("<label for='v-%s'>%s</label>" % (k, lab) for k, lab, _, _, _ in VIEWS)
    panes = []
    for k, lab, keep, key, rev in VIEWS:
        rows = sorted([x for x in recent if keep(x)], key=key, reverse=rev)
        panes.append("<div class='view tbl' id='p-%s'><p class='sub'>%s: %d compra%s</p><table>%s%s</table></div>"
                     % (k, lab, len(rows), "" if len(rows) == 1 else "s", HEAD,
                        "".join(_row(e, x) for x in rows) or "<tr><td colspan='8'>Ninguna en estos días.</td></tr>"))
    return "<div class='views'>%s%s%s</div>" % (radios, bar, "".join(panes))


def _row(e, x):
    roles = ", ".join(sorted({ROLE_ES.get(r, r) for _, r in x["insiders"]}))
    ent, last = x.get("entry"), x.get("last")
    chg = (last["price"] / ent["price"] - 1) * 100 if ent and last else None
    res = []
    for h in HORIZONS:
        o = x["out"].get(str(h))
        res.append("<span class='%s'>%+.1f %%</span>" % ("up" if o["excess"] > 0 else "down", o["excess"])
                   if o else "<span class='sub'>pendiente</span>")
    why = highlight(x)
    tag = "".join(" <span class='badge ok'>%s</span>" % e(w) for w in why)
    return ("<tr><td><b>%s</b>%s<br><span class='sub'>%s<br>%s</span></td>"
            "<td>%s</td><td>%s</td>"
            "<td class='num'>%s</td><td class='num'>%s</td><td class='num %s'>%s</td><td class='num'>%s</td>"
            "<td class='num'>%s</td></tr>"
            % (e(x["symbol"]), tag, e(x["issuer"][:28]), db.chart_links(x["symbol"]), e(x["filed"]), e(roles), money(x["value"]),
               money(ent["price"]) if ent else "<span class='sub'>mañana</span>",
               "up" if chg and chg > 0 else "down" if chg and chg < 0 else "",
               ("%+.1f %%" % chg) if chg is not None else "", res[0], res[1]))


HEAD = ("<tr><th>Acción</th><th>Publicada</th><th>Quién</th><th>Importe USD</th><th>Entrada*</th>"
        "<th>Desde entrada</th><th>20 ses.**</th><th>60 ses.**</th></tr>")
TREND_ES = {"up": ("ALCISTA", "ok", "sobre su media de 200 días y con la de 50 por encima"),
            "down": ("BAJISTA", "no", "bajo su media de 200 días"),
            "mixed": ("MIXTO", "wait", "sin una tendencia clara")}
VIX_ES = {"calm": "tranquilo", "normal": "normal", "nervous": "nervioso", "fear": "miedo"}


def sales_section(e, log, today):
    """Purchases and sales side by side, last 90 days: the stocks with the largest voluntary sales, then
    the stocks with purchases that also had sales. Context only."""
    since = log.get("sales_since")
    if not since:
        return ("<h2>Compras y ventas juntas</h2><div class='card'><p class='sub'>Las ventas de directivos se "
                "empiezan a registrar con la próxima lectura de la SEC.</p></div>")
    act = activity(log, today)
    sells = sorted([(s, a) for s, a in act.items() if a["sales_value"] > 0], key=lambda kv: -kv[1]["sales_value"])
    both = sorted([(s, a) for s, a in act.items() if a["buy_value"] > 0 and a["sales_value"] > 0],
                  key=lambda kv: -kv[1]["buy_value"])
    plan_total = sum(a["plan_value"] for a in act.values())

    def row(s, a):
        return ("<tr><td><b>%s</b><br><span class='sub'>%s</span></td><td class='num'>%s</td><td class='num'>%s</td>"
                "<td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td><td>%s</td></tr>"
                % (e(s), e(a["issuer"][:28]), len(a["buyers"]) or "", money(a["buy_value"]) if a["buy_value"] else "",
                   len(a["sellers"]) or "", money(a["sales_value"]) if a["sales_value"] else "",
                   money(a["plan_value"]) if a["plan_value"] else "", e(balance(a))))
    head = ("<tr><th>Acción</th><th>Compradores</th><th>Compras USD</th><th>Vendedores*</th>"
            "<th>Ventas voluntarias USD*</th><th>Ventas con plan USD**</th><th>Balance</th></tr>")
    tbl = lambda rows, empty: ("<div class='tbl'><table>%s%s</table></div>" % (head, "".join(row(s, a) for s, a in rows))
                               if rows else "<p class='sub'>%s</p>" % empty)
    return ("<h2>Compras y ventas juntas (últimos 90 días)</h2><div class='card'>"
            "<p><b>Es contexto, no una señal.</b> En el backtest (2017 a 2026), después de ventas grandes o de varios "
            "directivos vendiendo, las acciones NO bajaron más que el mercado: les fue un poco mejor. Los directivos "
            "venden por muchas razones (diversificar, impuestos, gastos personales); compran con su dinero por una "
            "sola. Tampoco anticiparon movimientos más grandes: en las 20 sesiones siguientes la acción se movió "
            "un 3,6 %% MENOS de lo habitual y las caídas fuertes fueron algo más raras (389.450 casos; sobre todo "
            "porque los directivos solo pueden operar después de publicar resultados, cuando el salto ya pasó).</p>"
            "<p><b>Acciones con compras y también ventas (%d)</b></p>%s"
            "<p><b>Mayores ventas voluntarias (%d acciones; se muestran 25)</b></p>%s"
            "<p class='sub'>Ventas registradas desde el %s (antes de esa fecha solo se leían compras). * Fuera de un "
            "plan 10b5-1. ** Con plan 10b5-1: programadas con meses de anticipación, no reflejan noticias; en total "
            "%s en estos 90 días. Importes en dólares, del formulario 4 de la SEC.</p></div>"
            % (len(both), tbl(both, "Ninguna en estos días."), len(sells), tbl(sells[:25], "Ninguna en estos días."),
               e(since), money(plan_total)))


def render(log, now):
    e = db.e
    today = now.date()
    recent = [x for x in log["events"] if (today - datetime.date.fromisoformat(x["filed"])).days <= 45]
    recent.sort(key=lambda x: (x["filed"], x["value"]), reverse=True)
    r20, r60 = record(log, 20), record(log, 60)

    def kpi(r, h):
        if not r["n"]:
            return "<div class='kpi'><b>0</b><span>señales con %d sesiones cumplidas (aún ninguna)</span></div>" % h
        ci = r.get("ci95")
        return ("<div class='kpi'><b>%+.2f %%</b><span>media frente al S&amp;P 500 a %d sesiones, %d señales%s; "
                "superaron al índice el %.0f %%</span></div>"
                % (r["mean"], h, r["n"], (" [%+.2f a %+.2f]" % ci) if ci else "", 100 * r["beat"]))

    def chart(h):
        cv = curve(log, h)
        if len(cv) < 2:
            return ("<p class='sub'>La curva aparecerá cuando haya al menos 2 resultados a %d sesiones.</p>" % h)
        return "<p><b>A %d sesiones</b></p>%s" % (h, db.svg_curve(cv))
    m = log.get("market") or {}
    if m:
        tl, tc, tw = TREND_ES.get(m.get("trend"), ("n/d", "wait", ""))
        vix = ("<div class='kpi'><b>%s</b><span>VIX (volatilidad esperada): %s</span></div>"
               % (m["vix"], VIX_ES.get(m.get("vix_level"), "")) if m.get("vix") is not None else "")
        market = ("<h2>El mercado hoy</h2><div class='card'><p>S&amp;P 500 <span class='badge %s'>%s</span> %s "
                  "(SPY %s, media 50: %s, media 200: %s; datos del %s).</p><div class='grid'>"
                  "<div class='kpi'><b>%s</b><span>S&amp;P 500 en lo que va del año</span></div>"
                  "<div class='kpi'><b>%s</b><span>S&amp;P 500 en 12 meses</span></div>"
                  "<div class='kpi'><b>%s</b><span>peor caída en 12 meses</span></div>%s</div>"
                  "<p class='sub'>Es la referencia: una señal solo vale si supera esto. En el periodo de validación "
                  "de los estudios, ningún método de selección de acciones superó al índice salvo las compras de "
                  "directivos.</p></div>"
                  % (tc, tl, tw, money(m["spy"]), money(m["sma50"]) if m.get("sma50") else "n/d",
                     money(m["sma200"]) if m.get("sma200") else "n/d", e(m["date"]), db.pct(m.get("ytd_pct")),
                     db.pct(m.get("y1_pct")), db.pct(m.get("y1_drawdown_pct")), vix))
    else:
        market = ""
    g = log.get("geo")
    if g:
        high = g.get("high")
        geo = ("<h2>Riesgo geopolítico</h2><div class='card%s'><p>Índice de riesgo geopolítico (Caldara e Iacoviello, "
               "medido en prensa): <span class='badge %s'>%s</span> media de 30 días %s, por encima del %.0f %% de los "
               "últimos 3 años (datos hasta el %s).%s%s</p>%s</div>"
               % (" warn" if high else "", "no" if high else "ok", "ALTO" if high else "NORMAL", g["gpr30"],
                  100 * (g.get("pct3y") or 0), e(g["date"]),
                  " <b>Pico de amenazas</b> esta semana." if g.get("threat_spike") else "",
                  " <b>Pico de hechos</b> esta semana." if g.get("act_spike") else "",
                  "<p><b>Cuidado:</b> en el backtest, las compras de directivos hechas con riesgo geopolítico alto "
                  "rindieron PEOR a 60 sesiones en 7 de 8 episodios (2017 a 2026). Es una pista, no una regla: se "
                  "comprueba en el registro de abajo.</p>" if high else
                  "<p class='sub'>Con riesgo alto, en el backtest las compras de directivos rindieron peor a 60 "
                  "sesiones en 7 de 8 episodios. Hoy no es el caso.</p>"))
    else:
        geo = ""
    hi20, lo20 = record_by(log, 20, True), record_by(log, 20, False)
    hi60, lo60 = record_by(log, 60, True), record_by(log, 60, False)

    def split_line(h, hi, lo):
        def one(r):
            return ("%+.2f %% (%d)" % (r["mean"], r["n"])) if r["n"] else "aún sin datos"
        return "<li>A %d sesiones: con riesgo geopolítico alto %s; con riesgo normal %s.</li>" % (h, one(hi), one(lo))
    geo_record = ("<p><b>¿Se cumple la pista geopolítica?</b></p><ul>%s%s</ul>"
                  % (split_line(20, hi20, lo20), split_line(60, hi60, lo60)))
    years = "".join("<td class='num %s'>%+.1f</td>" % ("up" if v > 0 else "down", v) for _, v in BACKTEST["years"])
    started = log["days_read"][0] if log["days_read"] else "n/d"
    body = ["<div class='tdash'><style>%s</style>" % db.CSS,
            "<p class='sub'><a href='index.html'>Panel cripto</a> · <b>Acciones: compras de directivos</b> · <a href='base.html'>Capa base</a> · <a href='dividendos.html'>Dividendos</a> · <a href='fondos.html'>Fondos</a> · <a href='resumen.html'>Resumen para decidir</a> · <a href='glosario.html'>Glosario</a></p>",
            "<h1>Acciones: compras de directivos</h1>",
            "<div class='sub'>Generado %s · formularios 4 de la SEC leídos desde %s · %d empresas grandes vigiladas</div>"
            % (e(db.mx_time(now)), e(started), len(log["pool"]["symbols"])),
            "<div class='card warn'><b>En observación, no es una señal de compra validada en vivo.</b> En el backtest "
            "(2017 a 2026, %s compras en empresas grandes) las acciones superaron al mercado en <b>%+.2f %%</b> a 20 "
            "sesiones y <b>%+.2f %%</b> a 60, ya descontados los costos; pero fallaron en 2017, 2019 y 2020. Este "
            "registro comprueba si sigue funcionando con datos nuevos.</div>"
            % ("{:,}".format(BACKTEST["events"]), BACKTEST["excess_20"], BACKTEST["excess_60"]),
            market,
            geo,
            "<h2>Compras de los últimos 45 días (%d)</h2><div class='card'><style>%s</style>%s"
            "<p class='sub'>Toca un botón para ordenar o filtrar. Destacada = 1 millón USD o más, varios directivos "
            "a la vez, o el CEO/CFO. Ojo: en el backtest estas variantes NO funcionaron mejor que cualquier compra; "
            "se destacan porque son las que más llaman la atención, no porque rindan más. * Apertura de la sesión "
            "siguiente a la publicación. ** Frente al S&amp;P 500, menos costos.</p></div>"
            % (len(recent), VIEW_CSS, views_html(e, recent)),
            sales_section(e, log, today),
            "<h2>Registro hacia adelante (desde %s)</h2><div class='card'><div class='grid'>%s%s</div>%s%s"
            "<p class='sub'>Curva: suma de los resultados frente al S&amp;P 500, en el orden en que se cumplen. Si "
            "sube, las compras están superando al índice. Cada compra se cuenta desde la apertura siguiente a su "
            "publicación, menos 0,10 %% de costos. Con pocas señales el resultado es ruido: hacen falta cientos.</p>"
            "%s</div>" % (e(started), kpi(r20, 20), kpi(r60, 60), chart(20), chart(60), geo_record),
            "<h2>El backtest, año por año</h2><div class='card tbl'><table><tr>%s</tr><tr>%s</tr></table>"
            "<p class='sub'>Diferencia media frente al mercado a 20 sesiones, %%. * 2026: solo el primer trimestre. "
            "Medido en %s.</p></div>" % ("".join("<th>%s</th>" % y for y, _ in BACKTEST["years"]), years,
                                         BACKTEST["measured"]),
            "<div class='card'><b>Cómo leerlo.</b><ul><li>Una compra de un directivo con su propio dinero es "
            "información pública, no privilegiada: se publica hasta 2 días hábiles después.</li><li>La ventaja medida "
            "es pequeña (alrededor de 1 % en 3 meses) y desigual entre años: no es para concentrar el capital en "
            "una sola señal.</li><li>Las ventas de directivos NO resultaron una señal de alarma en el backtest.</li>"
            "<li>No es asesoría financiera.</li></ul></div></div>"]
    return "\n".join(body)


def page(body):
    return db.ux.finish("<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' "
            "content='width=device-width,initial-scale=1'><meta name='robots' content='noindex,nofollow'>"
            "<meta http-equiv='refresh' content='3600'><title>Compras de directivos</title></head>"
            "<body style='margin:0'>%s</body></html>" % body)


# ---------------------------------------------------------------- command

def refresh_pool(log, a, now, ua, say):
    pool = log["pool"]
    if pool["date"] and (now.date() - datetime.date.fromisoformat(pool["date"])).days < POOL_DAYS:
        return
    say("Refreshing the pool of large stocks...")
    syms = fx.liquid_pool(a.pool, a, now)
    m = json.loads(fd.sec_get(fd.TICKERS_URL, ua))
    cik = {v["ticker"].upper().replace("-", "."): int(v["cik_str"]) for v in m.values()}
    pool["symbols"] = {s: cik[s] for s in syms if s in cik}
    pool["date"] = now.date().isoformat()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Insider purchases watch and forward record (acciones.html).")
    ap.add_argument("--log", default="trader/insider-log.json")
    ap.add_argument("--site", default="trader/site")
    ap.add_argument("--pool", type=int, default=1000)
    ap.add_argument("--backfill-days", type=int, default=7, help="calendar days to read on the first run (7)")
    ap.add_argument("--max-days", type=int, default=10, help="SEC days read in one run at most (10)")
    ap.add_argument("--cache", default=ly.CACHE)
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    a.offline, a.no_cache, a.json = None, False, False
    now = scan.parse_now(a.now)

    def say(msg):
        print(msg, file=sys.stderr)
    log = new_log()
    if os.path.exists(a.log):
        try:
            with open(a.log, encoding="utf-8") as fh:
                loaded = json.load(fh)
            if loaded.get("version") == 1:
                log = loaded
        except (OSError, ValueError):
            pass
    status = "ok"
    try:
        ua = fd.user_agent()
        refresh_pool(log, a, now, ua, say)
        ciks = set(log["pool"]["symbols"].values())
        today = scan.to_eastern(now).date()
        start = (datetime.date.fromisoformat(log["days_read"][-1]) + datetime.timedelta(days=1)
                 if log["days_read"] else today - datetime.timedelta(days=a.backfill_days))
        todo = business_days(start, today - datetime.timedelta(days=1))[:a.max_days]
        for d in todo:
            if not scan.trading_day(d)[0]:
                log["days_read"].append(d.isoformat())    # a market holiday: SEC files no index either
                continue
            found = read_day(d, ciks, ua, say)
            if found is None and (today - d).days <= 1:
                break                                     # yesterday's index not published yet: next run
            if found:
                say("    %d new events, %d new sale rows" % (add_events(log, found), add_sales(log, found, today)))
            log["days_read"].append(d.isoformat())
        get = ly._getter(a, now)
        spy = get("SPY", "2y")
        settle(log, lambda s: get(s, "1y"), spy, today)
        try:
            vix = get("^VIX", "1y")
        except (ly.LYError, scan.ScanError):
            vix = None
        log["market"] = market_context(spy, vix)
        G = load_gpr(a.cache, today)
        if G:
            log["geo"] = gpr_status(G, today)
            tag_geo(log, G)
    except fd.FDError as ex:
        status = "SEC: %s" % ex
        say("insider_panel.py: %s (the page is written from the log as it is)" % ex)
    except (ly.LYError, scan.ScanError) as ex:
        status = "prices: %s" % ex
        say("insider_panel.py: %s" % ex)
    log["status"] = status
    for path, text in ((a.log, json.dumps(log, indent=1, ensure_ascii=False)),
                       (os.path.join(a.site, "acciones.html"), page(render(log, now)))):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    print("Wrote %s and %s: %d events, %d days read, status %s." % (a.log, os.path.join(a.site, "acciones.html"),
                                                                    len(log["events"]), len(log["days_read"]), status))
    return 0


if __name__ == "__main__":
    sys.exit(main())
