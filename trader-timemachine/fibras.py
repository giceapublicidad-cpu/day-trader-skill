#!/usr/bin/env python3
"""Does the Mexican large-dividend rule hold on FIBRAs, which had no part in finding it? Standard library only.

    python3 fibras.py backtest --markdown out.md --write out.json

Written on 2026-12-18, before any FIBRA price was read. dividends.py found, on 30 Mexican companies, that
buying the day before the ex-date of a regular payment of 2 % of the price or more and holding 20 days beat
NAFTRAC by +1.64 % a trade after costs (t 3.3, 102 trades). Same rule here, nothing tuned: same entry, hold,
size of payment, commission and benchmark. None of these 16 FIBRAs was in that list. Any that Yahoo does not
have, or that pays less, is reported, not replaced.

Taxes are the one thing that must change (LISR art. 188, resident individual). The taxable result handed out
has 30 % withheld (creditable later); a return of capital is not taxed when paid; a gain on the exchange is
exempt. Yahoo does not say how each payment splits, so both ends are worked out:
  all_taxed     30 % off every payment (the worst case, the credit ignored)
  all_capital   nothing off (the best case)

A pass needs, with at least 30 trades in 15 different months, ALL of:
  1. the average over NAFTRAC above zero with t >= 2, grouping the trades by the month of the ex-date
     (FIBRAs pay in the same weeks: they are not independent);
  2. above zero in both halves of the trades;
  3. better than the same FIBRAs bought 45 days later, away from that payment, for the same 20 days.
Verdict: PASA if all_taxed passes; DEPENDE DE IMPUESTOS if only all_capital does; NO PASA otherwise.
No bid-ask spread, which is wide in the small ones. Survivors mostly. Not tax or financial advice.
"""

import argparse
import datetime
import importlib.util
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("fb_dividends", os.path.join(HERE, "dividends.py"))
dv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dv)

FIBRAS = ["FUNO11.MX", "FIBRAPL14.MX", "FIBRAMQ12.MX", "FMTY14.MX", "DANHOS13.MX", "FNOVA17.MX", "TERRA13.MX", "FSHOP13.MX",
          "FIHO12.MX", "FINN13.MX", "FIBRAHD15.MX", "FPLUS16.MX", "EDUCA18.MX", "STORAGE18.MX", "SOMA21.MX", "NEXT25.MX"]
INDEX = dv.INDEX["MX"]
DAYS, SHIFT = 20, dv.SHIFT
TAX = {"all_taxed": 0.30, "all_capital": 0.0}
TAX_ES = {"all_taxed": "Todo gravado (30 %)", "all_capital": "Todo reembolso de capital (0 %)"}
MIN_TRADES, MIN_MONTHS = 30, 15
BUCKETS = [(0.0, 1.0), (1.0, 2.0), (2.0, 100.0)]


def net_of(buy, sell, dividends, tax):
    return (sell - buy + dividends * (1 - tax) - (buy + sell) * dv.COMMISSION) / buy


def trades(data):
    """Every regular payment of every FIBRA: the trade and the same one 45 days later. Prices only here;
    the taxes come in measure()."""
    at_i = dv._index_at(data[INDEX][0])
    out = []
    for sym in sorted(s for s in data if s != INDEX):
        px, divs, _ = data[sym]
        day = dict(px)
        for t in dv.history(px, divs, data[INDEX][0], "MX", DAYS):
            if t["special"]:
                continue
            a, b, ex = (datetime.date.fromisoformat(t[k]) for k in ("buy", "sell", "ex"))
            i0, i1 = at_i(a), at_i(b)
            if i0 is None or i1 is None:
                continue
            row = {"symbol": sym, "ex": ex, "yield_pct": t["yield_pct"], "buy": day[a], "sell": day[b],
                   "div": sum(x for d, x in divs.items() if a < d <= b), "index": i1 / i0 - 1, "later": None}
            j = dv._at_or_after(px, a + SHIFT)
            k = dv._at_or_after(px, px[j][0] + datetime.timedelta(days=DAYS)) if j is not None else None
            if k is not None:
                j0, j1 = at_i(px[j][0]), at_i(px[k][0])
                if j0 is not None and j1 is not None:
                    row["later"] = {"buy": px[j][1], "sell": px[k][1], "index": j1 / j0 - 1,
                                    "div": sum(x for d, x in divs.items() if px[j][0] < d <= px[k][0])}
            out.append(row)
    return sorted(out, key=lambda r: (r["ex"], r["symbol"]))


def grouped(values, rows):
    """Mean and t of one value a trade, grouping by the month of the ex-date."""
    n = len(values)
    if not n:
        return {"n": 0, "months": 0, "mean_pct": None, "t": None}
    m, by = sum(values) / n, {}
    for v, r in zip(values, rows):
        k = (r["ex"].year, r["ex"].month)
        by[k] = by.get(k, 0.0) + v - m
    g = len(by)
    se = math.sqrt(g / (g - 1.0) * sum(x * x for x in by.values())) / n if g > 1 else 0.0
    return {"n": n, "months": g, "mean_pct": 100 * m, "t": m / se if se > 0 else None}


def measure(rows, tax, cetes_day=0.0):
    nets = [net_of(r["buy"], r["sell"], r["div"], tax) for r in rows]
    over = [x - r["index"] for x, r in zip(nets, rows)]
    s = grouped(over, rows)
    pairs = [(x, r) for x, r in zip(over, rows) if r["later"]]
    later = [net_of(r["later"]["buy"], r["later"]["sell"], r["later"]["div"], tax) - r["later"]["index"] for _, r in pairs]
    half = len(rows) // 2
    s.update({"net_pct": 100 * sum(nets) / len(nets) if nets else None,
              "wins_pct": 100.0 * sum(x > 0 for x in nets) / len(nets) if nets else None,
              "worst_pct": 100 * min(nets) if nets else None,
              "first": grouped(over[:half], rows[:half]), "second": grouped(over[half:], rows[half:]),
              "later": grouped(later, [r for _, r in pairs]),
              "gap": grouped([x - y for (x, _), y in zip(pairs, later)], [r for _, r in pairs]),
              "over_cetes_pct": 100 * (sum(nets) / len(nets) - cetes_day * DAYS) if nets else None})
    s["enough"] = s["n"] >= MIN_TRADES and s["months"] >= MIN_MONTHS
    s["passed"] = bool(s["enough"] and s["t"] is not None and s["t"] >= 2 and s["first"]["mean_pct"] > 0
                       and s["second"]["mean_pct"] > 0 and s["gap"]["n"] and s["gap"]["mean_pct"] > 0)
    return s


def study(data, failed=None):
    rows = trades(data)
    big = [r for r in rows if r["yield_pct"] >= dv.RULE_MIN_YIELD]
    cetes = 0.0
    if rows:
        keys = sorted({(r["ex"].year, r["ex"].month) for r in rows})
        monthly = dv.bl.cetes_monthly(keys)
        cetes = sum(monthly[(r["ex"].year, r["ex"].month)] for r in (big or rows)) / len(big or rows) / 30.4
    res = {k: measure(big, t, cetes) for k, t in TAX.items()}
    drops = []
    for s in sorted(x for x in data if x != INDEX):
        drops += [t["drop"] for t in dv.history(data[s][0], data[s][1], data[INDEX][0], "MX", DAYS)
                  if not t["special"] and t["drop"] is not None and t["yield_pct"] >= dv.RULE_MIN_YIELD]
    drops.sort()
    verdict = "PASA" if res["all_taxed"]["passed"] else "DEPENDE DE IMPUESTOS" if res["all_capital"]["passed"] else "NO PASA"
    return {"verdict": verdict, "enough": res["all_taxed"]["enough"], "from": big[0]["ex"].isoformat() if big else None,
            "to": big[-1]["ex"].isoformat() if big else None, "rule": res, "drop_median": drops[len(drops) // 2] if drops else None,
            "by_yield": [{"lo": lo, "hi": hi, **{k: grouped([net_of(r["buy"], r["sell"], r["div"], t) - r["index"] for r in rs], rs)
                                                 for k, t in TAX.items()}}
                         for lo, hi in BUCKETS for rs in [[r for r in rows if lo <= r["yield_pct"] < hi]]],
            "assets": {s: {"payments": sum(r["symbol"] == s for r in rows), "prices_from": data[s][0][0][0].isoformat(),
                           "prices_to": data[s][0][-1][0].isoformat(),
                           **{k: grouped([net_of(r["buy"], r["sell"], r["div"], t) - r["index"] for r in big if r["symbol"] == s],
                                         [r for r in big if r["symbol"] == s]) for k, t in TAX.items()}}
                       for s in sorted(data) if s != INDEX}, "failed": failed or {}}


# ---------------------------------------------------------------- report (Spanish, for the user)

def _p(x):
    return "-" if x is None else "%+.2f %%" % x


def _t(x):
    return "-" if x is None else "%.1f" % x


def markdown(doc):
    out = ["# Dividendos grandes en FIBRAs", "", "**%s%s**" % (
        doc["verdict"], "" if doc["enough"] else ": muy pocas operaciones para concluir")]
    out += ["", "Regla de dividends.py sin cambios: pagos de 2 %% o más, %d días, contra NAFTRAC. Del %s al %s." % (DAYS, doc["from"], doc["to"]),
            "", "| | " + " | ".join(TAX_ES[k] for k in TAX) + " |", "|---|---|---|"]
    for name, f in (("Operaciones (meses)", lambda s: "%d (%d)" % (s["n"], s["months"])), ("Sobre NAFTRAC", lambda s: _p(s["mean_pct"])),
                    ("t por mes", lambda s: _t(s["t"])), ("Primera mitad", lambda s: _p(s["first"]["mean_pct"])),
                    ("Segunda mitad", lambda s: _p(s["second"]["mean_pct"])), ("Mismas FIBRAs 45 días después", lambda s: _p(s["later"]["mean_pct"])),
                    ("Diferencia (t)", lambda s: "%s (%s)" % (_p(s["gap"]["mean_pct"]), _t(s["gap"]["t"]))),
                    ("Neto por operación", lambda s: _p(s["net_pct"])), ("Sobre CETES", lambda s: _p(s["over_cetes_pct"])),
                    ("Gana", lambda s: "-" if s["wins_pct"] is None else "%.0f %%" % s["wins_pct"]), ("Peor operación", lambda s: _p(s["worst_pct"]))):
        out.append("| %s | %s |" % (name, " | ".join(f(doc["rule"][k]) for k in TAX)))
    if doc["drop_median"] is not None:
        out += ["", "Caída del precio en la fecha ex: %.2f veces el pago (mediana)." % doc["drop_median"]]
    out += ["", "## Por tamaño del pago (sobre NAFTRAC)", "", "| Pago | Ops. | Todo gravado (t) | Todo reembolso (t) |", "|---|---|---|---|"]
    for b in doc["by_yield"]:
        x, y = b["all_taxed"], b["all_capital"]
        out.append("| %s | %d | %s (%s) | %s (%s) |" % ("2 % o más" if b["hi"] >= 100 else "%g a %g %%" % (b["lo"], b["hi"]), x["n"],
                                                     _p(x["mean_pct"]), _t(x["t"]), _p(y["mean_pct"]), _t(y["t"])))
    out += ["", "## Por FIBRA (pagos de 2 % o más)", "", "| FIBRA | Pagos totales | Ops. | Todo gravado | Todo reembolso |", "|---|---|---|---|---|"]
    for s, a in doc["assets"].items():
        out.append("| %s | %d | %d | %s | %s |" % (s.replace(".MX", ""), a["payments"], a["all_taxed"]["n"], _p(a["all_taxed"]["mean_pct"]), _p(a["all_capital"]["mean_pct"])))
    if doc["failed"]:
        out += ["", "Sin datos en Yahoo: " + ", ".join(s.replace(".MX", "") for s in sorted(doc["failed"]))]
    return "\n".join(out + ["", "Sin diferencial de compra-venta. No es asesoría fiscal ni financiera.", ""])


def main(argv=None):
    ap = argparse.ArgumentParser(description="The Mexican large-dividend rule, unchanged, on FIBRAs.")
    ap.add_argument("cmd", choices=["backtest"])
    ap.add_argument("--cache", default=dv.ly.CACHE)
    ap.add_argument("--markdown")
    ap.add_argument("--write")
    a = ap.parse_args(argv)
    today, data, failed = datetime.date.today(), {}, {}
    for s in FIBRAS + [INDEX]:
        try:
            data[s] = dv.parse(dv.load(s, a.cache, today))
            if not data[s][0]:
                raise dv.DVError("no prices")
        except (dv.DVError, dv.scan.ScanError, dv.ly.LYError) as ex:
            failed[s] = str(ex)
            data.pop(s, None)
    if INDEX not in data or len(data) < 2:
        print("fibras.py: no data: %s" % failed, file=sys.stderr)
        return 1
    doc = study(data, failed)
    text = markdown(doc)
    print(text)
    for path, body in ((a.markdown, text), (a.write, json.dumps(doc, indent=1, default=str))):
        if path:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
