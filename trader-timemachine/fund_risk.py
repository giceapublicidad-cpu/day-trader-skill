#!/usr/bin/env python3
"""Risk level (1 to 5) of each Mexican fund, the fund against a basket of the same ETFs, and three example
profiles followed on paper. Used by fund_panel.py (perfiles.html). Standard library only.

Risk level, from measured prices and the published documents:

- price: the higher of the volatility level (1-year, under 1 / 3 / 8 / 16 %) and the worst-drop level
  (last 5 years, up to 1 / 5 / 15 / 35 %); the two are never averaged.
- concentration: +1 (up to 5) when the 4 largest individual stocks or FIBRAs weigh more than 50 % of the
  fund (government bonds and ETFs are not single companies and do not count). Needs a full portfolio.
- dollar: a fund that moves with USD/MXN (correlation above 0.5) is at least level 3.
- official rating: the market-risk number of the rating printed in the documents (CNBV scale 1 to 7, e.g.
  "AAA/4") is put on this 1-to-5 scale with OFFICIAL_MAP, a correspondence chosen here and shown as such;
  when it says more risk than the prices, it wins and both are shown.
- under 3 years of prices: the level is shown with a "short history" note.

Replica: for funds with 60 % or more in ETFs, the same ETFs at the weights of the fund's latest portfolio,
bought and held, in pesos, net of buying and selling once (GBM guide fee), against the fund's own series
for a persona física when Yahoo lists it. A calculation, with today's portfolio applied to the past.

Profiles (examples, not advice): fixed weights on groups of levels. Shown two ways: a calculation with the
median past returns of the funds in each group, and a paper record that starts on the first build and
never fills the past.
"""

import datetime
import importlib.util
import json
import os
import re
import statistics

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("fr_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fd = _load("funds")

NAMES = {1: "Muy bajo", 2: "Bajo", 3: "Medio", 4: "Alto", 5: "Muy alto"}
VOL_CUTS = (1, 3, 8, 16)          # % per year: below each cut -> level 1, 2, 3, 4; else 5
DD_CUTS = (1, 5, 15, 35)          # worst drop in %: up to each cut -> level 1, 2, 3, 4; else 5
CONC_PCT = 50
FX_CORR = 0.5
OFFICIAL_MAP = {1: 1, 2: 2, 3: 2, 4: 3, 5: 3, 6: 4, 7: 4}
OFFICIAL_SCALE = {1: "extremadamente baja", 2: "baja", 3: "baja a moderada", 4: "moderada", 5: "moderada a alta",
                  6: "alta", 7: "muy alta"}
GROUPS = {"1-2": (1, 2), "3": (3,), "4": (4,), "4-5": (4, 5)}
PROFILES = [("Bajo", [("1-2", 80), ("3", 20)]),
            ("Medio", [("1-2", 50), ("3", 30), ("4", 20)]),
            ("Alto", [("1-2", 30), ("4-5", 70)])]
FX_SYMBOL = {"USD": "MXN=X", "EUR": "EURMXN=X", "GBP": "GBPMXN=X", "GBp": "GBPMXN=X", "CHF": "CHFMXN=X"}
MIN_COVER = 90                    # % of the fund's ETF weight that must have prices for a replica


def level_of(x, cuts, strict):
    for i, c in enumerate(cuts):
        if (x < c) if strict else (x <= c):
            return i + 1
    return 5


def market_risk(rating):
    """The market-risk number (1 to 7) at the end of a rating such as 'Aaa-bf.mx/MRA4 (AAA/4)' or
    'HR AAA / 3CP'; None for 'No Aplica' or no rating."""
    if not rating:
        return None
    m = re.findall(r"/\s*(?:MRA)?(\d)", rating)
    return int(m[-1]) if m else None


def stock_top4(portfolio):
    """Weight of the 4 largest individual stocks or FIBRAs; None without a full portfolio."""
    if not portfolio or portfolio.get("kind") != "completa":
        return None
    w = {}
    for h in portfolio["holdings"]:
        if not h["grouped"] and h.get("bucket") == "Acciones y FIBRAs":
            w[h["emisora"]] = w.get(h["emisora"], 0) + h["pct"]
    return round(sum(sorted(w.values(), reverse=True)[:4]), 2)


def risk(row, portfolio=None, rating=None):
    """Level 1 to 5 with each part of the rule, or None without volatility."""
    if row.get("vol") is None:
        return None
    if (row.get("jump") or 0) >= 25:
        return {"level": None, "why": ["el precio salta más de 25 % en un día (error de datos o cambio de serie): "
                                       "sin nivel"], "rating": rating, "short": row.get("y3") is None, "dd": None,
                "conc": None, "official_level": None}
    dd = abs(row["dd5"] if row.get("dd5") is not None else row.get("dd") or 0)
    lv, ld = level_of(row["vol"], VOL_CUTS, True), level_of(dd, DD_CUTS, False)
    level = max(lv, ld)
    why = ["volatilidad %.1f %% → %d" % (row["vol"], lv), "peor caída %.1f %% → %d" % (dd, ld)]
    conc = stock_top4(portfolio)
    if conc is not None and conc > CONC_PCT and level < 5:
        level += 1
        why.append("4 mayores acciones %.0f %% → +1" % conc)
    if row.get("fxcorr") is not None and row["fxcorr"] > FX_CORR and level < 3:
        level = 3
        why.append("se mueve con el dólar → mínimo 3")
    mr = market_risk(rating)
    off = OFFICIAL_MAP.get(mr) if mr else None
    if off and off > level:
        level = off
        why.append("calificación oficial %s → %d" % (rating, off))
    return {"level": level, "vol_level": lv, "dd_level": ld, "dd": round(dd, 2), "conc": conc, "rating": rating,
            "official_level": off, "short": row.get("y3") is None, "why": why}


def risk_all(doc):
    ports = {(p["op"], p["fund"]): p for p in doc.get("portfolios") or []}
    ratings = doc.get("ratings") or {}
    out = {}
    for r in doc["returns"]["rows"]:
        k = "%s|%s" % (r["op"], r["fund"])
        x = risk(r, ports.get((r["op"], r["fund"])), ratings.get(k))
        if x:
            out[k] = x
    return out


# ---------------------------------------------------------------- replica

def chart_meta(sym):
    """(currency, instrument type, [(date, close)]) from Yahoo, 10 years."""
    d = json.loads(fd.scan.yahoo_get(fd.ly.chart_path(sym, "10y")))
    try:
        meta = d["chart"]["result"][0]["meta"]
    except (KeyError, IndexError, TypeError):
        raise fd.FundsError("no chart for %s" % sym)
    return meta.get("currency"), meta.get("instrumentType"), fd.closes(d)


def in_pesos(px, currency, fx):
    if currency == "MXN":
        return px
    rate = fx.get(currency)
    if not rate:
        return []
    out, j, last = [], 0, None
    for d, c in px:
        while j < len(rate) and rate[j][0] <= d:
            last = rate[j][1]
            j += 1
        if last:
            out.append((d, c * last))
    return out


def candidates(ticker, etf_meta, names):
    """Yahoo symbols that are this same ETF: its SIC listing (.MX), the listings Vanguard publishes (RIC)
    and the single ETF Yahoo's search finds for the exact ticker. The plain ticker is used only when Yahoo
    marks it as an ETF and the .MX listing exists too."""
    rics = list((etf_meta or {}).get("rics") or [])
    rics.sort(key=lambda r: not r.upper().startswith(ticker.upper() + "."))      # the ticker's own listing first
    c = [ticker + ".MX"] + rics
    if names and names.get("sym"):
        c.append(names["sym"])
    return [x for i, x in enumerate(c) if x not in c[:i]]


def resolve(tickers, etf, names, fx):
    """{ticker: {sym, currency, px (pesos)}} choosing, among the candidates, the longest history."""
    out = {}
    for t in sorted(tickers):
        best = None
        cands = candidates(t, etf.get(t), names.get(t))
        mx_ok = False
        for sym in cands + ([] if t in cands else [t]):
            if sym == t and t not in cands and not mx_ok:
                continue
            try:
                cur, typ, px = chart_meta(sym)
            except (fd.FundsError, fd.scan.ScanError, ValueError):
                continue
            if sym == t + ".MX" and px:
                mx_ok = True
            if sym == t and t not in cands and typ != "ETF":
                continue
            p = in_pesos(px, cur, fx)
            if len(p) > 30 and (best is None or p[0][0] < best["px"][0][0]):
                best = {"sym": sym, "currency": cur, "px": p}
        if best:
            out[t] = best
    return out


def basket(weights, prices):
    """Buy and hold from the first day every ETF has a price: [(date, value)] starting at 1."""
    start = max(prices[t][0][0] for t in weights)
    tot = float(sum(weights.values()))
    dates = sorted({d for t in weights for d, _ in prices[t] if d >= start})
    first, last, idx = {}, {}, {t: 0 for t in weights}
    out = []
    for d in dates:
        for t in weights:
            px = prices[t]
            while idx[t] < len(px) and px[idx[t]][0] <= d:
                last[t] = px[idx[t]][1]
                idx[t] += 1
            if t not in first and t in last:
                first[t] = last[t]
        if len(first) == len(weights):
            out.append((d, sum(weights[t] / tot * last[t] / first[t] for t in weights)))
    return out


def net_of_trades(m, trade_pct):
    """Subtract buying and selling once from the replica's 1-, 3- and 5-year returns."""
    keep = 1 - 2 * trade_pct / 100.0
    out = dict(m)
    for k, years in (("y1", 1), ("y3", 3), ("y5", 5)):
        if m.get(k) is None:
            continue
        cum = (1 + m[k] / 100.0) if k == "y1" else (1 + m[k] / 100.0) ** years
        cum *= keep
        out[k] = round(100 * (cum - 1) if k == "y1" else 100 * (cum ** (1.0 / years) - 1), 3)
    return out


def fund_series(op, fund, series):
    """{symbol: metrics} of every Yahoo series of a fund, without series whose price jumps 25 % in a day."""
    return {s: v["m"] for s, v in series.items() if v.get("op") == op and v.get("m") and
            fd.fund_name(s, v.get("name")) == fund and v["m"].get("jump", 0) < 25}


def conservative(op, fund, series):
    """(symbol, metrics) of the fund's series with the lowest 3-year return (12 months if none has 3 years):
    the comparison never flatters the fund."""
    ss = fund_series(op, fund, series)
    for key in ("y3", "y1"):
        have = [(m[key], s) for s, m in ss.items() if m.get(key) is not None]
        if have:
            s = min(have)[1]
            return s, ss[s]
    return None, None


def person_series(fund, op, access_row, series):
    """The Yahoo series a persona física gets (GBM BO; Sura per its DICI rule), else None."""
    code = None
    if op == "GBM" and access_row and access_row.get("acc") is not None:
        code = "BO"
    elif op == "Sura" and access_row and access_row.get("acc_rule"):
        m = re.match(r"Serie (\S+):", access_row["acc_rule"])
        code = m.group(1) if m else None
    if not code:
        return None
    for sym, m in fund_series(op, fund, series).items():
        if (series[sym].get("name") or "").split()[-1:] == [code] and m.get("y1") is not None:
            return sym
    return None


def replicas(doc, fx_px, prices):
    """One comparison per fund with 60 % or more in ETFs."""
    ports = {(p["op"], p["fund"]): p for p in doc.get("portfolios") or []}
    acc = {(a["op"], a["fund"]): a for a in doc.get("access") or []}
    series = doc["returns"].get("series") or {}
    rows = {(r["op"], r["fund"]): r for r in doc["returns"]["rows"]}
    trade = doc.get("trade_pct", fd.TRADE_PCT)
    out = []
    for fr in doc.get("fee_rows") or []:
        if fr["etf_w"] < 60:
            continue
        k = (fr["op"], fr["fund"])
        w = {}
        for h in ports[k]["holdings"]:
            if h.get("bucket") == "ETFs" and not h["grouped"]:
                w[h["emisora"]] = w.get(h["emisora"], 0) + h["pct"]
        priced = {t: v for t, v in w.items() if t in prices}
        cover = 100 * sum(priced.values()) / fr["etf_w"] if fr["etf_w"] else 0
        rec = dict(op=fr["op"], fund=fr["fund"], etf_w=fr["etf_w"], cover=round(cover, 1),
                   missing=sorted(set(w) - set(priced)), fee=fr["rep_fee"] if fr["rep_fee"] is not None else fr["max"],
                   etf_cost=fr["etf_cost_on_known"])
        ps = person_series(fr["fund"], fr["op"], acc.get(k), series)
        if ps:
            rec["fund_series"], rec["fund_m"], rec["fund_why"] = ps, series[ps]["m"], "persona física"
        else:
            cs, cm = conservative(fr["op"], fr["fund"], series)
            if cs:
                rec["fund_series"], rec["fund_m"], rec["fund_why"] = cs, cm, "menor rendimiento"
        if cover >= MIN_COVER and priced:
            idx = basket(priced, {t: prices[t]["px"] for t in priced})
            m = fd.metrics(idx, fx_px) if len(idx) > 30 else None
            if m:
                rec["replica_m"] = net_of_trades(m, trade)
                rec["replica_start"] = idx[0][0].isoformat()
                rk = risk(m)
                rec["replica_level"] = rk["level"] if rk else None
                rec["symbols"] = {t: prices[t]["sym"] for t in priced}
        out.append(rec)
    return out


def replica_part(doc, log):
    fx_px = fd.chart("MXN=X")
    fx = {"USD": fx_px}
    for cur in ("EUR", "GBP", "CHF"):
        try:
            fx[cur] = fd.chart(FX_SYMBOL[cur])
        except (fd.scan.ScanError, fd.ly.LYError, ValueError):
            fx[cur] = []
    fx["GBp"] = fx["GBP"]
    tickers = set()
    for fr in doc.get("fee_rows") or []:
        if fr["etf_w"] >= 60:
            tickers |= {t for t in fr.get("etf_items") or {} if t != "(agrupado)"}
    prices = resolve(tickers, doc.get("etf") or {}, doc.get("etf_names") or {}, fx)
    log("replica: %d of %d ETFs with prices" % (len(prices), len(tickers)))
    return replicas(doc, fx_px, prices)


# ---------------------------------------------------------------- profiles

def group_of(level):
    return [g for g, lv in GROUPS.items() if level in lv]


def past_by_group(doc, levels):
    """Median 12-month and 3-year returns and worst drop of the funds in each group (a calculation)."""
    series = doc["returns"].get("series") or {}
    rows = {}
    for r in doc["returns"]["rows"]:
        s, m = conservative(r["op"], r["fund"], series)
        rows["%s|%s" % (r["op"], r["fund"])] = m or r
    out = {}
    for g, lv in GROUPS.items():
        rs = [rows[k] for k, x in levels.items() if x["level"] and x["level"] in lv and k in rows]
        med = lambda key: round(statistics.median([r[key] for r in rs if r.get(key) is not None]), 2) \
            if any(r.get(key) is not None for r in rs) else None
        out[g] = {"n": len(rs), "y1": med("y1"), "y3": med("y3"), "dd5": med("dd5")}
    return out


def profiles_past(groups):
    out = []
    for name, mix in PROFILES:
        rec = {"name": name, "mix": mix}
        for key in ("y1", "y3", "dd5"):
            vals = [(groups[g][key], w) for g, w in mix]
            rec[key] = None if any(v is None for v, _ in vals) else round(sum(v * w / 100.0 for v, w in vals), 2)
        out.append(rec)
    return out


def paper(prev, doc, levels, today):
    """The paper record: on its first day each group holds every fund of its levels in equal parts (the
    series with the longest history, at its last price). Later builds value it with the new prices; funds
    that stop having prices leave the average. Never filled backwards."""
    series = doc["returns"].get("series") or {}
    if not prev or not prev.get("start"):
        start = {g: {} for g in GROUPS}
        for r in doc["returns"]["rows"]:
            x = levels.get("%s|%s" % (r["op"], r["fund"]))
            s, m = conservative(r["op"], r["fund"], series)
            if x and x["level"] and m and m.get("last"):
                for g in group_of(x["level"]):
                    start[g][s] = m["last"]
        prev = {"since": today.isoformat(), "start": start, "history": []}
    rec = {"date": today.isoformat(), "groups": {}, "profiles": {}}
    for g, held in prev["start"].items():
        rs = [(series.get(s) or {}).get("m") for s in held]
        moves = [m["last"] / held[s] - 1 for s, m in zip(held, rs) if m and m.get("last") and held[s]]
        rec["groups"][g] = round(100 * sum(moves) / len(moves), 3) if moves else None
    for name, mix in PROFILES:
        vals = [(rec["groups"].get(g), w) for g, w in mix]
        rec["profiles"][name] = None if any(v is None for v, _ in vals) else \
            round(sum(v * w / 100.0 for v, w in vals), 3)
    hist = [h for h in prev.get("history") or [] if h["date"] != rec["date"]] + [rec]
    return dict(prev, history=hist)


def enrich(doc, prev, today, log):
    """Adds risk levels, replicas and profiles to a freshly built fondos.json document."""
    levels = risk_all(doc)
    doc["risk"] = levels
    try:
        doc["replicas"] = replica_part(doc, log)
    except (fd.FundsError, fd.scan.ScanError, fd.ly.LYError, ValueError) as ex:
        doc["problems"].append("réplica con ETFs: %s" % ex)
        doc["replicas"] = (prev or {}).get("replicas") or []
    groups = past_by_group(doc, levels)
    doc["profiles"] = {"groups": groups, "past": profiles_past(groups)}
    doc["paper"] = paper((prev or {}).get("paper"), doc, levels, today)
    return doc
