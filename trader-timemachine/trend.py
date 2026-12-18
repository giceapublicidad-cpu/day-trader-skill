#!/usr/bin/env python3
"""Trend following across 28 markets, long or in cash, in pesos. Standard library only.

    python3 trend.py backtest --markdown out.md --write out.json

Written on 2026-12-18, before any result was seen; the last of four studies agreed that day, and nothing is
tuned after it. baselayer.py's trend_4 times 4 ETFs with one average; this asks whether more markets, several
horizons and sizing by volatility do better. Markets, horizons and sizes are fixed here:

  markets   stocks SPY QQQ IWM EFA EEM EWJ EWZ EWW VNQ; bonds IEF TLT LQD HYG TIP EMB; commodities GLD SLV DBC
            USO UNG DBA DBB; currencies UUP FXE FXY FXB FXA FXC (total-return ETF prices, with roll costs)
  signal    at each month end, the share of the 3, 6 and 12-month returns (in dollars) above zero: 0, 1/3, 2/3, 1
  size      1 / its 12-month volatility in pesos, as a share of all the markets', times the signal; what is
            not used earns CETES. Never short, never leveraged
  costs     0.30 % of everything bought or sold (baselayer.py's)

Yardstick: SPY in pesos mixed with CETES at the same volatility. It passes only if ALL are true:
  1. the average monthly difference against the yardstick is above zero with t >= 2;
  2. it is above zero in the first two thirds of the months and in the last third;
  3. its worst drop is smaller than the yardstick's.
Shown for information, not to choose from: the same markets and sizes always held (what the signal adds), each
horizon alone, and the same rule in dollars against T-bills (what the peso adds). ETFs alive today; a Mexican
broker may not list them all. Taxes are not counted. Not financial advice.
"""

import argparse
import datetime
import gzip
import importlib.util
import json
import math
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("tr_baselayer", os.path.join(HERE, "baselayer.py"))
bl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bl)

MARKETS = {"Acciones": ["SPY", "QQQ", "IWM", "EFA", "EEM", "EWJ", "EWZ", "EWW", "VNQ"],
           "Bonos": ["IEF", "TLT", "LQD", "HYG", "TIP", "EMB"],
           "Materias primas": ["GLD", "SLV", "DBC", "USO", "UNG", "DBA", "DBB"],
           "Divisas": ["UUP", "FXE", "FXY", "FXB", "FXA", "FXC"]}
ASSETS = [a for g in MARKETS.values() for a in g]
HORIZONS = (3, 6, 12)
MIN_LIVE = 20
TBILL = "^IRX"


def load(sym, cache, today):
    p = os.path.join(cache, "%s-max-1mo-%s.json.gz" % (bl.ly._safe(sym), today.isoformat()))
    if os.path.exists(p):
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            return bl.monthly(fh.read(), today)
    text = bl.scan.yahoo_get(bl.ly.chart_path(sym, "max").replace("interval=1d", "interval=1mo") + "&events=div%2Csplit")
    os.makedirs(cache, exist_ok=True)
    with gzip.open(p, "wt", encoding="utf-8") as fh:
        fh.write(text)
    return bl.monthly(text, today)


def monthly_rate(rate, keys):
    """{month: yearly %} -> {month: return}, with the rate of the month before; Yahoo leaves many months of
    ^IRX empty, and those keep the last one known."""
    out, last, first = {}, None, min(rate)
    k = first
    while k <= max(keys):
        last = rate.get(k, last)
        out[bl.nxt(k)] = last / 1200.0
        k = bl.nxt(k)
    return out


def decider(usd, rets, horizons=HORIZONS, always=False):
    """-> decide(key): the weights at the close of month `key`, from data up to that month."""
    order = {a: sorted(r) for a, r in rets.items()}

    def decide(key):
        size, signal = {}, {}
        for a in usd:
            past = [bl.trailing(usd[a], key, h) for h in HORIZONS]
            last = [rets[a][k] for k in order[a] if k <= key][-12:]
            if None in past or len(last) < 12 or bl.nxt(key) not in rets[a]:
                continue
            size[a] = 1.0 / max(statistics.pstdev(last), 1e-4)
            signal[a] = 1.0 if always else sum(p > 0 for p, h in zip(past, HORIZONS) if h in horizons) / float(len(horizons))
        if len(size) < min(MIN_LIVE, len(usd)):
            return None
        total = sum(size.values())
        w = {a: signal[a] * size[a] / total for a in size if signal[a] > 0}
        w["CETES"] = 1.0 - sum(w.values())
        return w
    return decide


def tstat(xs):
    sd = statistics.stdev(xs) if len(xs) > 1 else 0
    return statistics.mean(xs) / (sd / math.sqrt(len(xs))) if sd else 0.0


def against(run, market, cash, keys):
    """run - (market and cash at the volatility of run)."""
    ex, mk = [run[k] - cash[k] for k in keys], [market[k] - cash[k] for k in keys]
    share = min(1.0, statistics.stdev(ex) / statistics.stdev(mk))
    yard = {k: cash[k] + share * (market[k] - cash[k]) for k in keys}
    diff, cut = [run[k] - yard[k] for k in keys], len(keys) * 2 // 3
    years = {}
    for k, d in zip(keys, diff):
        years.setdefault(k[0], []).append(d)
    a = bl.stats([(k, run[k]) for k in keys], cash)
    b = bl.stats([(k, yard[k]) for k in keys], cash)
    first, last = statistics.mean(diff[:cut]), statistics.mean(diff[cut:])
    t = tstat(diff)
    return {"run": a, "yardstick": b, "share": share, "diff_pct": 100 * statistics.mean(diff), "t": t, "first_pct": 100 * first,
            "last_pct": 100 * last, "cut": "%d-%02d" % keys[cut], "years_ahead": sum(sum(v) > 0 for v in years.values()),
            "years": len(years), "passed": bool(t >= 2 and first > 0 and last > 0 and a["worst_drop_pct"] > b["worst_drop_pct"])}


def study(usd, fx, cetes, tbill):
    """usd {etf: {(y, m): price}}, fx {(y, m): pesos per dollar}, cetes / tbill {(y, m): return of the month}."""
    keys = sorted(set().union(*[set(v) for v in usd.values()]))
    out = {"months_by_asset": {a: len(v) for a, v in usd.items()}}
    for name, cash, px in (("pesos", cetes, {a: bl.in_pesos(v, fx) for a, v in usd.items()}), ("dollars", tbill, usd)):
        rets = {a: bl.returns(v) for a, v in px.items()}
        weights = {}
        runs = {"trend": bl.simulate(decider(usd, rets), rets, cash, keys, weights),
                "always": bl.simulate(decider(usd, rets, always=True), rets, cash, keys)}
        if name == "pesos":
            for h in HORIZONS:
                runs["only_%d" % h] = bl.simulate(decider(usd, rets, (h,)), rets, cash, keys)
        runs = {k: dict(v) for k, v in runs.items()}
        common = sorted(set.intersection(*[set(v) for v in runs.values()]) & set(rets["SPY"]) & set(cash))
        doc = {"from": "%d-%02d" % common[0], "to": "%d-%02d" % common[-1], "months": len(common),
               "runs": {k: against(v, rets["SPY"], cash, common) for k, v in runs.items()},
               "spy": bl.stats([(k, rets["SPY"][k]) for k in common], cash),
               "cash_pct": round((math.exp(12 * statistics.mean(math.log(1 + cash[k]) for k in common)) - 1) * 100, 2)}
        add = [runs["trend"][k] - runs["always"][k] for k in common]
        doc["signal_adds_pct"], doc["signal_adds_t"] = 100 * statistics.mean(add), tstat(add)
        used = [1 - w["CETES"] for k, w in weights.items() if bl.nxt(k) in runs["trend"]]
        doc["invested_pct"] = 100 * statistics.mean(used)
        doc["corr_spy"] = corr([runs["trend"][k] - cash[k] for k in common], [rets["SPY"][k] - cash[k] for k in common])
        out[name] = doc
    out["passed"] = out["pesos"]["runs"]["trend"]["passed"]
    return out


def corr(a, b):
    ma, mb = statistics.mean(a), statistics.mean(b)
    den = math.sqrt(sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b))
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / den if den else 0.0


# ---------------------------------------------------------------- report (Spanish, for the user)

NAMES = {"trend": "Tendencia diversificada", "always": "Mismos mercados, siempre dentro", "only_3": "Solo 3 meses",
         "only_6": "Solo 6 meses", "only_12": "Solo 12 meses"}


def markdown(doc):
    out = ["# Tendencia diversificada en %d mercados" % len(doc["months_by_asset"]), "", "**%s**" % (
        "PASA el criterio escrito antes de correrla." if doc["passed"] else "NO PASA el criterio escrito antes de correrla.")]
    for name, title, cash in (("pesos", "En pesos (decide)", "CETES"), ("dollars", "En dólares (informativo)", "T-bills")):
        d, r = doc[name], doc[name]["runs"]["trend"]
        out += ["", "## " + title, "", "De %s a %s, %d meses." % (d["from"], d["to"], d["months"]), "",
                "| | Al año | Volatilidad | Peor caída | t sobre %s |" % cash, "|---|---|---|---|---|"]
        for label, s in ((NAMES["trend"], r["run"]), ("SPY %.0f %% + %s" % (100 * r["share"], cash), r["yardstick"]),
                         (NAMES["always"], d["runs"]["always"]["run"]), ("SPY", d["spy"])):
            out.append("| %s | %.1f %% | %.1f %% | %.1f %% | %.1f |" % (label, s["yearly_pct"], s["vol_pct"], s["worst_drop_pct"], s["t"]))
        out += ["| %s | %.1f %% | - | - | - |" % (cash, d["cash_pct"]), "",
                "Tendencia menos vara: %+.2f %% al mes, t %.1f; %+.2f %% hasta %s y %+.2f %% desde entonces; adelante en %d de %d años." % (
                    r["diff_pct"], r["t"], r["first_pct"], r["cut"], r["last_pct"], r["years_ahead"], r["years"]),
                "Lo que aporta la señal sobre estar siempre dentro: %+.2f %% al mes (t %.1f). Invertido en promedio: %.0f %%. "
                "Correlación con SPY: %+.2f." % (d["signal_adds_pct"], d["signal_adds_t"], d["invested_pct"], d["corr_spy"])]
    out += ["", "## Cada plazo solo, en pesos (no es para elegir)", "", "| | Al año | Peor caída | Contra su vara (t) |", "|---|---|---|---|"]
    for h in HORIZONS:
        x = doc["pesos"]["runs"]["only_%d" % h]
        out.append("| %s | %.1f %% | %.1f %% | %+.2f %% (%.1f) |" % (NAMES["only_%d" % h], x["run"]["yearly_pct"], x["run"]["worst_drop_pct"], x["diff_pct"], x["t"]))
    out += ["", "CETES: %s. Con costos de 0.30 %% por movimiento, sin impuestos. No es asesoría financiera." % doc.get("cetes_source", "n/d"), ""]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Trend following on 28 markets, long or cash, in pesos.")
    ap.add_argument("cmd", choices=["backtest"])
    ap.add_argument("--cache", default=bl.ly.CACHE)
    ap.add_argument("--markdown")
    ap.add_argument("--write")
    a = ap.parse_args(argv)
    today = datetime.date.today()
    try:
        px = {s: load(s, a.cache, today) for s in ASSETS + [bl.FX, TBILL]}       # all or nothing: no market is dropped quietly
    except (bl.BLError, bl.scan.ScanError) as ex:
        print("trend.py: %s" % ex, file=sys.stderr)
        return 1
    fx, rate = px.pop(bl.FX), px.pop(TBILL)
    real = bl.load_cetes(a.cache, today)
    cetes = bl.cetes_monthly(sorted(k for k in fx if k >= (2006, 1)), real)
    doc = study(px, fx, cetes, monthly_rate(rate, fx))
    doc["cetes_source"] = "Banxico" if real else "aproximación"
    text = markdown(doc)
    print(text)
    for path, body in ((a.markdown, text), (a.write, json.dumps(doc, indent=1))):
        if path:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
