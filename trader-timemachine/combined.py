#!/usr/bin/env python3
"""Do the project's own leads work better together? Insider purchases, large Mexican dividends and the
base layer, a third each, in pesos. Standard library only.

    SEC_USER_AGENT="Name email" python3 combined.py backtest --markdown out.md --write out.json

Written on 2026-12-18, before any combined result was seen. The three parts were chosen BECAUSE they
looked good in this project's earlier studies of the same years, so their own averages are flattered:
this study can reject the mix, it cannot prove it. No signal is searched for and no weight is fitted.

  insiders   every open-market purchase in a LARGE stock (insiders.py: Form 4, $10 million a day), bought
             at the next open and held 20 sessions; every open position weighs the same each day; a stock
             already held is not bought again. Dollars to pesos at the month end. Price only (no dividends).
  dividends  dividends.rule as it is: Mexican payments of 2 % or more, bought the day before the ex-date,
             held 20 days, four slots, the idle part in CETES. After commissions and taxes.
  base       baselayer's trend_4: SPY, IEF, GLD and DBC, each while above its 10-month average, else CETES.
  combined   a third in each, set back to thirds every month (0.30 % on what is moved).

Two costs for the insider part: "study" (0.10 % a round trip, as it was measured) and "mexico" (0.58 %: the
0.25 % + IVA each way that dividends.py uses). The verdict uses "mexico", what the user would pay.

Yardstick: SPY in pesos mixed with CETES so that its volatility is the same as the mix's. It passes only
if BOTH are true:
  1. the average monthly difference against that yardstick is above zero with t >= 2;
  2. its worst drop is smaller than the yardstick's.
Daily gains over 100 % in one stock are cut to 100 % (price errors); losses are not touched.
Taxes are counted only in the dividend part. Not financial advice.
"""

import argparse
import concurrent.futures
import datetime
import importlib.util
import json
import math
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("cb_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ins = _load("insiders")
dv = _load("dividends")
bl = _load("baselayer")
HOLD = 20
COSTS = {"study": 0.0010, "mexico": 2 * dv.COMMISSION}
PARTS = ["insiders", "dividends", "base"]
ES = {"insiders": "Directivos (EE.UU.)", "dividends": "Dividendos (México)", "base": "Capa base (trend_4)",
      "combined": "Combinado", "yardstick": "SPY + CETES, misma volatilidad", "spy": "SPY en pesos", "cetes": "CETES"}


# ---------------------------------------------------------------- the parts, month by month

def insider_days(series, ev, cost):
    """{date: average return of the open positions}, and the positions taken."""
    total, count, taken = {}, {}, 0
    by_sym = {}
    for (sym, d), sigs in ev.items():
        if "any_purchase" in sigs and sym in series:
            by_sym.setdefault(sym, []).append(d)
    for sym, days in by_sym.items():
        b = series[sym]
        dv63, n, free, k = ins.prepare(b)["dv63"], len(b["c"]), -1, -1
        for d in sorted(days):
            while k + 1 < n and b["d"][k + 1] <= d:
                k += 1
            if k < 63 or k + HOLD >= n or k < free or dv63[k] is None:
                continue
            if b["c"][k] < ins.MIN_PRICE or ins.size_of(dv63[k]) != "large" or b["o"][k + 1] <= 0:
                continue
            taken += 1
            free = k + HOLD
            for j in range(k + 1, k + HOLD + 1):
                r = b["c"][j] / (b["o"][j] if j == k + 1 else b["c"][j - 1]) - 1
                r = min(r, 1.0) - (cost / 2 if j in (k + 1, k + HOLD) else 0.0)
                total[b["d"][j]] = total.get(b["d"][j], 0.0) + r
                count[b["d"][j]] = count.get(b["d"][j], 0) + 1
    return {d: total[d] / count[d] for d in total}, count, taken


def by_month(days):
    out = {}
    for d in sorted(days):
        k = (d.year, d.month)
        out[k] = (1 + out.get(k, 0.0)) * (1 + days[d]) - 1
    return out


def dividend_trades(data):
    """The trades dividends.rule takes, with what the monthly path needs."""
    rows = []
    for sym, (px, divs, _) in data.items():
        if sym in dv.INDEX.values() or dv.market(sym) != "MX" or not px:
            continue
        for t in dv.history(px, divs, data.get(dv.INDEX["MX"], ([], {}, None))[0], "MX", HOLD):
            if not t["special"] and t["yield_pct"] >= dv.RULE_MIN_YIELD:
                rows.append(dict(t, symbol=sym))
    rows.sort(key=lambda t: t["buy"])
    free, taken = [datetime.date.min] * dv.SLOTS, []
    for t in rows:
        a, b, ex = (datetime.date.fromisoformat(t[x]) for x in ("buy", "sell", "ex"))
        k = next((i for i, f in enumerate(free) if f <= a), None)
        if k is not None:
            free[k] = b
            taken.append({"symbol": t["symbol"], "buy": a, "sell": b, "ex": ex, "net": t["net"], "dividend": t["dividend"]})
    return taken


def dividend_months(data, taken, cetes):
    gain, busy = {}, {}
    prices = {s: dict(v[0]) for s, v in data.items()}
    for t in taken:
        p, start, before = prices[t["symbol"]], prices[t["symbol"]][t["buy"]], 0.0
        last = {}
        for d in sorted(x for x in p if t["buy"] <= x <= t["sell"]):
            last[(d.year, d.month)] = d
        for k in sorted(last):
            d = last[k]
            now = t["net"] if d == t["sell"] else (
                p[d] / start - 1 - dv.COMMISSION + (t["dividend"] * (1 - dv.TAX_DIV["MX"]) / start if d >= t["ex"] else 0.0))
            gain[k] = gain.get(k, 0.0) + now - before
            before = now
        d = t["buy"]
        while d < t["sell"]:
            busy[(d.year, d.month)] = busy.get((d.year, d.month), 0) + 1
            d += datetime.timedelta(days=1)
    out = {}
    for k in cetes:
        n = (datetime.date(*bl.nxt(k), 1) - datetime.date(k[0], k[1], 1)).days
        out[k] = cetes[k] * (1 - busy.get(k, 0) / float(n * dv.SLOTS)) + gain.get(k, 0.0) / dv.SLOTS
    return out


def from_curve(curve):
    """baselayer's growth curve -> {(y, m): return} (the first month is lost)."""
    keys = [tuple(int(x) for x in k.split("-")) for k, _ in curve]
    return {keys[i]: curve[i][1] / curve[i - 1][1] - 1 for i in range(1, len(curve))}


# ---------------------------------------------------------------- the comparison

def thirds(parts, keys):
    out, w = {}, {p: 1.0 / len(parts) for p in parts}
    for k in keys:
        moved = sum(abs(1.0 / len(parts) - x) for x in w.values())
        r = sum(parts[p][k] for p in parts) / len(parts)
        out[k] = r - moved * bl.COST
        w = {p: (1 + parts[p][k]) / len(parts) / (1 + r) for p in parts}
    return out


def corr(a, b):
    ma, mb = statistics.mean(a), statistics.mean(b)
    den = math.sqrt(sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b))
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / den if den else 0.0


def tstat(xs):
    sd = statistics.stdev(xs) if len(xs) > 1 else 0
    return statistics.mean(xs) / (sd / math.sqrt(len(xs))) if sd else 0.0


def compare(parts, spy, cetes):
    keys = sorted(set(spy) & set(cetes) & set.intersection(*[set(p) for p in parts.values()]))
    mix = thirds(parts, keys)
    ex = {n: [s[k] - cetes[k] for k in keys] for n, s in dict(parts, spy=spy, combined=mix).items()}
    w = min(1.0, statistics.stdev(ex["combined"]) / statistics.stdev(ex["spy"]))
    yard = {k: cetes[k] + w * (spy[k] - cetes[k]) for k in keys}
    diff = [mix[k] - yard[k] for k in keys]
    rows = {n: bl.stats([(k, s[k]) for k in keys], cetes)
            for n, s in dict(parts, combined=mix, yardstick=yard, spy=spy).items()}
    rows["cetes"] = {"yearly_pct": round((math.exp(12 * statistics.mean(math.log(1 + cetes[k]) for k in keys)) - 1) * 100, 2),
                     "worst_drop_pct": 0.0, "t": None, "vol_pct": 0.0}
    cut = len(keys) * 2 // 3
    years = {}
    for k, d in zip(keys, diff):
        years.setdefault(k[0], []).append(d)
    t = tstat(diff)
    names = PARTS + ["spy"]
    return {"from": "%d-%02d" % keys[0], "to": "%d-%02d" % keys[-1], "months": len(keys), "spy_share": w, "rows": rows,
            "diff_month_pct": 100 * statistics.mean(diff), "diff_t": t,
            "diff_first_pct": 100 * statistics.mean(diff[:cut]), "diff_last_pct": 100 * statistics.mean(diff[cut:]),
            "cut": "%d-%02d" % keys[cut], "years_ahead": sum(1 for v in years.values() if sum(v) > 0), "years": len(years),
            "correlation": {a + "/" + b: corr(ex[a], ex[b]) for i, a in enumerate(names) for b in names[i + 1:]},
            "passed": bool(t >= 2 and rows["combined"]["worst_drop_pct"] > rows["yardstick"]["worst_drop_pct"])}


# ---------------------------------------------------------------- report (Spanish, for the user)

def markdown(doc):
    out = ["# Portafolio combinado en pesos", "", "**%s**" % (
        "PASA el criterio escrito antes de correrla." if doc["mexico"]["passed"] else "NO PASA el criterio escrito antes de correrla.")]
    for name, title in (("mexico", "Con costos de casa de bolsa mexicana (decide)"), ("study", "Con los costos del estudio original")):
        d = doc[name]
        out += ["", "## " + title, "", "De %s a %s, %d meses." % (d["from"], d["to"], d["months"]), "",
                "| | Al año | Volatilidad | Peor caída | t sobre CETES |", "|---|---|---|---|---|"]
        for k in PARTS + ["combined", "yardstick", "spy", "cetes"]:
            r = d["rows"][k]
            out.append("| %s | %.1f %% | %.1f %% | %.1f %% | %s |" % (
                ES[k], r["yearly_pct"], r["vol_pct"], r["worst_drop_pct"], "-" if r["t"] is None else "%.1f" % r["t"]))
        out += ["", "Combinado menos vara (SPY %.0f %%, resto CETES): %+.2f %% al mes, t %.1f; %+.2f %% hasta %s y %+.2f %% desde "
                "entonces; adelante en %d de %d años." % (100 * d["spy_share"], d["diff_month_pct"], d["diff_t"],
                                                         d["diff_first_pct"], d["cut"], d["diff_last_pct"], d["years_ahead"], d["years"])]
    out += ["", "## Correlación mensual (sobre CETES)", "", "| | |", "|---|---|"]
    out += ["| %s y %s | %+.2f |" % tuple([ES[x] for x in k.split("/")] + [v]) for k, v in doc["mexico"]["correlation"].items()]
    out += ["", "Compras de directivos: %d posiciones, %d acciones con precio; %.0f abiertas en un día típico. Dividendos: %d operaciones "
            "(dividends.py: %s). CETES: %s." % (doc["positions"], doc["stocks"], doc["open_median"], doc["dividend_trades"],
                                                doc["dividend_check"], doc["cetes_source"]),
            "", "Acciones que siguen vivas hoy, lo que favorece el pasado. No es asesoría financiera.", ""]
    return "\n".join(out)


# ---------------------------------------------------------------- command

def build(a, say):
    ly, scan = ins.ly, ins.scan
    ua = ins.fd.user_agent()
    now = scan.parse_now(a.now)
    today = scan.to_eastern(now).date()
    say("Base layer...")
    px = bl.load_prices(a.cache, today)
    real = bl.load_cetes(a.cache, today)
    curves = bl.study(px, {}, real)["curves"]
    spy, base = from_curve(curves["spy_pesos"]), from_curve(curves["trend_4"])
    cetes = {k: v for k, v in bl.cetes_monthly(sorted(spy), real).items()}
    fx = bl.returns(px[bl.FX])
    say("Mexican dividends...")
    data = {}
    for s in dv.MX + [dv.INDEX["MX"]]:
        try:
            data[s] = dv.parse(dv.load(s, a.cache, today))
        except (dv.DVError, dv.scan.ScanError) as e:
            say("  %s: %s" % (s, e))
    taken = dividend_trades(data)
    check = dv.rule(data, "MX", HOLD)
    divs = dividend_months(data, taken, cetes)
    say("SEC insider data sets...")
    ev = ins.events(ins.load_trades(2016, today, ua, a.cache, say))
    counts = {}
    for (sym, _), s in ev.items():
        counts[sym] = counts.get(sym, 0) + 1
    syms = [s for s, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))][:a.max_stocks]
    a.offline, a.no_cache = None, False
    get, series = ly._getter(a, now), {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(get, s, "10y"): s for s in syms}
        for f in concurrent.futures.as_completed(futs):
            try:
                b = f.result()
            except (ly.LYError, scan.ScanError):
                continue
            if len(b["c"]) >= 150:
                series[futs[f]] = b
    say("Prices for %d stocks" % len(series))
    doc = {"stocks": len(series), "dividend_trades": len(taken), "dividend_check": check["taken"] if check else 0,
           "cetes_source": "Banxico" if real else "aproximación"}
    first = min(b["d"][0] for b in series.values())
    start = min((d.year, d.month) for d in (t["buy"] for t in taken))
    for name, cost in COSTS.items():
        days, count, n = insider_days(series, ev, cost)
        usd = by_month(days)
        full = max((first.year, first.month), start, min(usd))          # the first month is not complete
        tail = max(usd)                                                  # nor the last one
        pesos = {k: (1 + r) * (1 + fx[k]) - 1 for k, r in usd.items() if k in fx and full < k < tail}
        doc[name] = compare({"insiders": pesos, "dividends": divs, "base": base}, spy, cetes)
        doc["positions"], doc["open_median"] = n, statistics.median(count.values())
    return doc


def main(argv=None):
    ap = argparse.ArgumentParser(description="Insiders, Mexican dividends and the base layer together, in pesos.")
    ap.add_argument("cmd", choices=["backtest"])
    ap.add_argument("--max-stocks", type=int, default=4000)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--cache", default=ins.ly.CACHE)
    ap.add_argument("--now")
    ap.add_argument("--markdown")
    ap.add_argument("--write")
    a = ap.parse_args(argv)
    try:
        doc = build(a, lambda m: print(m, file=sys.stderr))
    except (ins.INError, ins.fd.FDError, bl.BLError, ins.ly.LYError, ins.scan.ScanError, bl.scan.ScanError) as e:
        print("combined.py: %s" % e, file=sys.stderr)
        return 1
    text = markdown(doc)
    print(text)
    for path, body in ((a.markdown, text), (a.write, json.dumps(doc, indent=1))):
        if path:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
