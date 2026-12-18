#!/usr/bin/env python3
"""Confirmed-breakout study for trader-timemachine: four filters in sequence, an ATR stop and a
leverage cap, tested on years of daily bars. Standard library only.

    python3 breakout.py backtest                        # the nine assets fixed in advance, 10 years
    python3 breakout.py backtest --symbols BTC-USD,ETH-USD
    python3 breakout.py backtest --markdown out.md --write out.json
    python3 breakout.py holdout                         # the trigger alone, on coins not used before
    python3 breakout.py panel                           # the crypto panel's own trades against any day
    python3 breakout.py now BTC-USD                     # today's filters and the plan

A port of the "Escalera de apalancamiento" page (version 1, December 2026); tests/test_breakout.py holds
this file to the page's own signals and trades. It reads prices through layers.py and changes nothing
that the panel, the alerts or the other studies write.

The filters, each worked out with closed bars only. One that fails means no entry:
  permit    close above the 200-day average (the page also asks for funding under 0.03 % per 8 hours;
            not applied here, so the test is a little looser than the page)
  trigger   in the last 3 bars a close crossed above the falling line (from the highest high of 45 bars,
            tangent to the later highs, at least 10 bars apart), still above it, on a bullish bar with a body
            of 60 % or more and an upper wick under 30 %, on more volume than its 20 bars before
  confirm   the week is not a bearish reversal, and the 10-bar low is above the low of the 10 before
  risk      at least 2R of room to the nearest of EMA 21, 50, 100 and SMA 200 overhead

The trade: entry at the next open, stop 1.5 ATR (= 1R), half out at +2R and the stop to the entry, the
rest behind a stop 1.5 ATR under the highest close. A bar that touches both counts the stop first.
Costs: 0.10 % a side (fee and slippage) and, in crypto, 0.03 % a day of funding.
Leverage cap: the liquidation price at least twice as far as the stop, never over 10x.

The average has an interval that groups trades by entry month, because coins signal together. Under 30
trades or 20 different months the answer is "not conclusive", whatever the average says.

holdout   Written on 2026-12-18, before running it. The first study found that the trigger alone did as well
          per trade as the four filters, with more trades; that was seen after the fact, so it is tested on
          the eight coins of layers.py that study did not use, with the same exits and costs. It passes only
          if, with at least 30 trades in 20 months, BOTH are true: the interval of the average is above zero,
          and the average beats entering on any day with the same exits (interval of the difference above
          zero, by month). Anything else is a fail: no retuning on these coins. They are not independent of
          the first nine (coins fall together), so a pass would be a reason to follow it on paper, not proof.

panel     The crypto panel's strategy (dashboard.py: same calls, rules, costs and cut date, nothing changed)
          against the same exits entered on any day, with an interval by entry month. The yardstick: in the
          out-of-sample part, the panel's trades (3 positions at most) beat any day with the interval of the
          difference above zero. Both averages were already on the panel (+0.11R and 0.00R) when this was
          written; the interval was not. The panel's costs leave funding out (it assumes spot).
Not financial advice.
"""

import argparse
import datetime
import importlib.util
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("bk_layers", os.path.join(HERE, "layers.py"))
ly = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ly)

ASSETS = ["BTC-USD", "ETH-USD", "BNB-USD", "SOL-USD", "XRP-USD", "LTC-USD", "GLD", "QQQ", "SPY"]   # fixed before any result
HOLDOUT = ["ADA-USD", "DOGE-USD", "AVAX-USD", "LINK-USD", "DOT-USD", "TRX-USD", "BCH-USD", "XLM-USD"]
FILTERS = ["permit", "trigger", "confirm", "risk"]
ES = {"permit": "Permiso", "trigger": "Gatillo", "confirm": "Confirmación", "risk": "Riesgo"}
VARIANTS = [("Los 4 filtros", FILTERS), ("Sin permiso", ["trigger", "confirm", "risk"]),
            ("Sin confirmación", ["permit", "trigger", "risk"]),
            ("Sin filtro de riesgo", ["permit", "trigger", "confirm"]), ("Solo gatillo", ["trigger"])]
WINDOW, WARMUP = 320, 200
STOP_ATR, TARGET_R, MAX_LEVERAGE = 1.5, 2.0, 10
SIDE_COST, FUNDING_DAY, MAINTENANCE = 0.001, 0.0003, 0.005
MIN_TRADES, MIN_MONTHS = 30, 20
EPOCH = datetime.date(1970, 1, 1)


# ---------------------------------------------------------------- signal

def _smooth(x, n, k):
    """Running mean for the first n values, then exponential with weight k (as the page does)."""
    out, e = [], 0.0
    for i, v in enumerate(x):
        e = (e * i + v) / (i + 1) if i < n else v * k + e * (1 - k)
        out.append(e)
    return out


def ema(x, n):
    return _smooth(x, n, 2.0 / (n + 1))


def wilder(x, n):
    return _smooth(x, n, 1.0 / n)


def falling_line(h, m):
    """The line over the highs as of bar m: a function of the bar number, or None."""
    i0 = max(0, m - 44)
    for i in range(i0, m + 1):
        if h[i] > h[i0]:
            i0 = i
    slope, found = -1e99, False
    for j in range(i0 + 10, m - 2):
        s = (h[j] - h[i0]) / (j - i0)
        if s > slope:
            slope, found = s, True
    return (lambda i: h[i0] + slope * (i - i0)) if found else None


def weeks(days, o, l, c):
    """The last two weeks (Monday to Sunday) as (open, low, close). The day after the last bar counts as
    open and flat, as on the page."""
    out = []
    rows = list(zip(days, o, l, c)) + [(days[-1] + datetime.timedelta(days=1), c[-1], c[-1], c[-1])]
    for d, op, lo, cl in rows:
        key = ((d - EPOCH).days + 3) // 7
        if out and out[-1][0] == key:
            out[-1][2] = min(out[-1][2], lo)
            out[-1][3] = cl
        else:
            out.append([key, op, lo, cl])
    return [tuple(w[1:]) for w in out[-2:]]


def signal(b, t):
    """The filters as of the close of bar t -> {"ok": {filter: bool}, "atr", "sma200", "line"}. Uses bars
    up to t and nothing later."""
    a = max(0, t - WINDOW + 1)
    d, o, h, l, c, v = (b[k][a:t + 1] for k in "dohlcv")
    m, p = len(c) - 1, c[-1]
    x = c + [p]
    averages = [ema(x, 21)[-1], ema(x, 50)[-1], ema(x, 100)[-1], sum(x[-200:]) / 200.0]
    tr = [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, m + 1)]
    atr = wilder(tr, 14)[-1]
    line = falling_line(h, m)
    cross = -1
    if line:
        for i in range(m, m - 3, -1):
            if c[i] > line(i) and c[i - 1] <= line(i - 1):
                cross = i
                break
    k = cross if cross >= 0 else m
    size = max(h[k] - l[k], 1e-9)
    body, wick = abs(c[k] - o[k]) / size, (h[k] - max(o[k], c[k])) / size
    before = v[max(0, k - 20):k]
    w1, w0 = weeks(d, o, l, c)
    reversal = w0[2] < w0[0] and w0[2] < w1[1]
    over = [z for z in averages if z > p]
    room = (min(over) / p - 1) / (STOP_ATR * atr / p) if over else 99.0
    ok = {"permit": p > averages[3],
          "trigger": cross > 0 and p > line(m) and c[k] > o[k] and body >= 0.6 and wick < 0.3
          and v[k] > sum(before) / len(before),
          "confirm": not reversal and min(l[m - 9:m + 1]) > min(l[m - 19:m - 9]),
          "risk": room >= TARGET_R}
    return {"ok": ok, "atr": atr, "sma200": averages[3], "line": line(m) if line else None, "room": room}


def max_leverage(stop_share, maintenance=MAINTENANCE):
    """Whole leverage whose liquidation is at least twice as far as the stop, 1 to 10."""
    if 2 * stop_share >= 1:
        return 1
    return max(1, min(MAX_LEVERAGE, int(math.floor(1 / (1 - (1 - 2 * stop_share) * (1 - maintenance)) + 1e-9))))


# ---------------------------------------------------------------- trades

def trades(b, signals, need, side_cost=SIDE_COST, funding=0.0, start=WARMUP):
    """One position at a time. Results in R, after costs."""
    out, t, n = [], start, len(b["c"])
    while t < n - 1:
        s = signals[t]
        if not s or not all(s["ok"][f] for f in need):
            t += 1
            continue
        e, r1 = b["o"][t + 1], STOP_ATR * s["atr"]
        stop, half, top, gain, size, cost, j, left = e - r1, False, e, 0.0, 1.0, e * side_cost, t + 1, None
        while j < n:
            op, hi, lo, cl = b["o"][j], b["h"][j], b["l"][j], b["c"][j]
            cost += size * cl * funding
            if lo <= stop:
                left = min(op, stop)
                break
            if not half and hi >= e + TARGET_R * r1:
                x = max(op, e + TARGET_R * r1)
                gain, cost, size, half, stop = 0.5 * (x - e), cost + 0.5 * x * side_cost, 0.5, True, e
            top = max(top, cl)
            if half:
                stop = max(stop, top - r1)
            j += 1
        still_open = left is None
        if still_open:
            j, left = n - 1, b["c"][n - 1]
        gain += size * (left - e)
        cost += size * left * side_cost
        out.append({"entry": b["d"][t + 1], "exit": b["d"][j], "r": (gain - cost) / r1, "open": still_open})
        t = max(j, t + 1)
    return out


def summary(ts):
    n = len(ts)
    if not n:
        return {"n": 0, "months": 0, "win_pct": None, "avg_r": None, "low": None, "high": None, "total_r": 0.0,
                "worst_run_r": 0.0}
    rs = [x["r"] for x in ts]
    avg, by = sum(rs) / n, {}
    for x in ts:
        key = x["entry"].strftime("%Y-%m")
        by[key] = by.get(key, 0.0) + x["r"] - avg
    g = len(by)
    se = math.sqrt(g / (g - 1.0) * sum(z * z for z in by.values())) / n if g > 1 else None
    run = peak = worst = 0.0
    for r in rs:
        run += r
        peak = max(peak, run)
        worst = min(worst, run - peak)
    return {"n": n, "months": g, "win_pct": 100.0 * sum(r > 0 for r in rs) / n, "avg_r": avg,
            "low": avg - 2 * se if se is not None else None, "high": avg + 2 * se if se is not None else None,
            "total_r": sum(rs), "worst_run_r": worst}


def verdict(s):
    if s["n"] < MIN_TRADES or s["months"] < MIN_MONTHS or s["low"] is None:
        return "No concluyente: %d operaciones en %d meses (mínimo %d en %d)." % (s["n"], s["months"], MIN_TRADES, MIN_MONTHS)
    if s["low"] > 0:
        return "Ventaja positiva en este historial. Falta confirmarla con operaciones nuevas."
    if s["high"] < 0:
        return "Pierde en este historial."
    return "No concluyente: el promedio no se distingue de cero."


def pooler(series):
    """-> a function: the trades of every asset under the filters it is given ([] = any day), by date."""
    sig = {k: [None] * WARMUP + [signal(b, t) for t in range(WARMUP, len(b["c"]))] for k, b in series.items()}

    def pool(need):
        out = []
        for k, b in series.items():
            f = FUNDING_DAY if ly.asset_class(k) == "crypto" else 0.0
            out += [dict(x, symbol=k) for x in trades(b, sig[k], need, funding=f)]
        return sorted(out, key=lambda x: (x["entry"], x["symbol"]))
    return pool


def difference(a, b):
    """Average R of a minus that of b, with an interval that groups both by entry month."""
    if not a or not b:
        return None
    ma, mb, by = sum(x["r"] for x in a) / len(a), sum(x["r"] for x in b) / len(b), {}
    for ts, mean, sign in ((a, ma, 1.0), (b, mb, -1.0)):
        for x in ts:
            key = x["entry"].strftime("%Y-%m")
            by[key] = by.get(key, 0.0) + sign * (x["r"] - mean) / len(ts)
    g = len(by)
    if g < 2:
        return None
    se = math.sqrt(g / (g - 1.0) * sum(z * z for z in by.values()))
    return {"avg_r": ma - mb, "low": ma - mb - 2 * se, "high": ma - mb + 2 * se}


def holdout(series):
    pool = pooler(series)
    ts, anyday = pool(["trigger"]), pool([])
    s, diff = summary(ts), difference(ts, anyday)
    enough = s["n"] >= MIN_TRADES and s["months"] >= MIN_MONTHS and s["low"] is not None
    ok = bool(enough and s["low"] > 0 and diff and diff["low"] > 0)
    first = min(b["d"][WARMUP] for b in series.values())
    last = max(b["d"][-1] for b in series.values())
    cut = first + datetime.timedelta(days=int((last - first).days * 2 / 3.0))
    return {"from": first, "to": last, "cut": cut, "passed": ok, "enough": enough, "trigger": s, "any_day": summary(anyday),
            "difference": diff, "assets": [(k, summary([x for x in ts if x["symbol"] == k])) for k in series],
            "any_day_assets": [(k, summary([x for x in anyday if x["symbol"] == k])) for k in series],
            "before": summary([x for x in ts if x["entry"] < cut]), "after": summary([x for x in ts if x["entry"] >= cut]),
            "four_filters": summary(pool(FILTERS)), "trades": ts}


def panel(get, log=None):
    """The panel's trades and the any-day trades, as dashboard.build makes them."""
    spec = importlib.util.spec_from_file_location("bk_dashboard", os.path.join(HERE, "dashboard.py"))
    db = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(db)
    pl = db.ly
    ctx, series, failed = pl.load_context(lambda s: get(s, "10y")), {}, {}
    for s in pl.UNIVERSE["crypto"]:
        try:
            series[s] = get(s, "10y")
        except (ly.LYError, pl.LYError, ly.scan.ScanError, pl.scan.ScanError) as ex:
            failed[s] = str(ex)
    doc = pl.run_backtest(series, ctx, db.MAX_HOLD, ["crypto"])
    g, cut = doc["classes"]["crypto"], doc["out_of_sample_from"]
    strat = pl.run_strategy(series, ctx, g["weights"], g["thresholds"], cut, db.STOP_ATR, db.TARGET_ATR, db.MAX_HOLD, (3,))
    return compare_panel(strat, cut, failed)


def compare_panel(strat, cut, failed=None):
    def part(key, after):
        ts = [t for t in strat[key]["trades"] if (t["signal_date"] >= cut if after else t["exit_date"] < cut)]
        return sorted(({"entry": t["entry_date"], "r": t["R"], "symbol": t["sym"]} for t in ts),
                      key=lambda x: (x["entry"], x["symbol"]))
    out = {"cut": cut, "failed": failed or {}, "rows": []}
    for name, key in (("Panel, máximo 3 posiciones", "max_open_3"), ("Panel, sin límite", "top_quintile")):
        for label, after in (("fuera de muestra", True), ("donde aprendió", False)):
            a, b = part(key, after), part("every_day", after)
            out["rows"].append({"name": name, "part": label, "rule": summary(a), "any_day": summary(b), "difference": difference(a, b)})
    d, s = out["rows"][0]["difference"], out["rows"][0]["rule"]
    out["passed"] = bool(d and d["low"] > 0 and s["n"] >= MIN_TRADES and s["months"] >= MIN_MONTHS)
    half = part("max_open_3", True)
    mid = half[0]["entry"] + datetime.timedelta(days=(half[-1]["entry"] - half[0]["entry"]).days // 2) if half else None
    out["mid"] = mid
    out["halves"] = [summary([x for x in half if x["entry"] < mid]), summary([x for x in half if x["entry"] >= mid])] if half else []
    return out


def panel_markdown(doc):
    out = ["# Panel cripto contra entrar cualquier día", "", "**%s**" % (
        "La puntuación del panel SUPERA a entrar cualquier día." if doc["passed"] else
        "No se demuestra que la puntuación del panel supere a entrar cualquier día."), "",
        "Fuera de muestra desde el %s." % doc["cut"], "",
        "| Regla | Tramo | Ops. | Promedio | Rango | Cualquier día | Diferencia | Rango de la diferencia |",
        "|---|---|---|---|---|---|---|---|"]
    for r in doc["rows"]:
        s, d, a = r["rule"], r["difference"], r["any_day"]
        if not s["n"] or not d or s["low"] is None:
            out.append("| %s | %s | %d | - | - | - | - | - |" % (r["name"], r["part"], s["n"]))
            continue
        out.append("| %s | %s | %d | %+.2fR | %+.2f a %+.2fR | %+.2fR (%d) | %+.2fR | %+.2f a %+.2fR |" % (
            r["name"], r["part"], s["n"], s["avg_r"], s["low"], s["high"], a["avg_r"], a["n"], d["avg_r"], d["low"], d["high"]))
    out += ["", "## Panel fuera de muestra, por mitades", "", "| | Ops. | Gana | Promedio | Total |", "|---|---|---|---|---|"]
    out += [_row(n, s) for n, s in zip(("Antes del %s" % doc["mid"], "Después"), doc["halves"])]
    if doc["failed"]:
        out += ["", "Sin datos: " + ", ".join(sorted(doc["failed"]))]
    out += ["", "Mismas reglas y costos del panel, sin funding. No es asesoría financiera.", ""]
    return "\n".join(out)


def study(series):
    pool = pooler(series)
    base = pool(FILTERS)
    first = min(b["d"][WARMUP] for b in series.values())
    last = max(b["d"][-1] for b in series.values())
    cut = first + datetime.timedelta(days=int((last - first).days * 2 / 3.0))
    total = summary(base)
    return {"from": first, "to": last, "cut": cut, "total": total, "verdict": verdict(total),
            "variants": [(name, summary(pool(need))) for name, need in VARIANTS + [("Cualquier día", [])]],
            "assets": [(k, summary([x for x in base if x["symbol"] == k])) for k in series],
            "before": summary([x for x in base if x["entry"] < cut]),
            "after": summary([x for x in base if x["entry"] >= cut]), "trades": base}


# ---------------------------------------------------------------- report (Spanish, for the user)

def _row(name, s):
    if not s["n"]:
        return "| %s | 0 | - | - | - |" % name
    return "| %s | %d | %.0f %% | %+.2fR | %+.1fR |" % (name, s["n"], s["win_pct"], s["avg_r"], s["total_r"])


def markdown(doc, failed=None):
    s, head = doc["total"], ["", "| | Ops. | Gana | Promedio | Total |", "|---|---|---|---|---|"]
    out = ["# Rupturas confirmadas: prueba histórica", "", "**%s**" % doc["verdict"], "",
           "Del %s al %s." % (doc["from"], doc["to"])]
    if s["low"] is not None:
        out.append("Promedio %+.2fR por operación (rango probable %+.2f a %+.2fR); peor racha %.1fR." % (
            s["avg_r"], s["low"], s["high"], s["worst_run_r"]))
    out += ["", "## Filtros"] + head + [_row(n, x) for n, x in doc["variants"]]
    out += ["", "## Activos"] + head + [_row(n, x) for n, x in doc["assets"]]
    out += ["", "## En el tiempo"] + head + [_row("Antes del %s" % doc["cut"], doc["before"]), _row("Después", doc["after"])]
    if failed:
        out += ["", "Sin datos: " + "; ".join("%s (%s)" % kv for kv in sorted(failed.items()))]
    out += ["", "Con costos. Activos que siguen vivos hoy, lo que favorece el pasado. No es asesoría financiera.", ""]
    return "\n".join(out)


def holdout_markdown(doc, failed=None):
    s, d = doc["trigger"], doc["difference"]
    head = ["", "| | Ops. | Gana | Promedio | Total |", "|---|---|---|---|---|"]
    out = ["# Solo gatillo en criptos no usadas antes", "", "**%s**" % (
        "PASA el criterio escrito antes de correrla." if doc["passed"] else "NO PASA el criterio escrito antes de correrla."),
        "", "Del %s al %s." % (doc["from"], doc["to"])]
    if s["low"] is not None:
        out.append("Promedio %+.2fR (rango probable %+.2f a %+.2fR), %d operaciones en %d meses; peor racha %.1fR." % (
            s["avg_r"], s["low"], s["high"], s["n"], s["months"], s["worst_run_r"]))
    if d:
        out.append("Ventaja sobre entrar cualquier día: %+.2fR (rango probable %+.2f a %+.2fR)." % (d["avg_r"], d["low"], d["high"]))
    out += head + [_row("Solo gatillo", s), _row("Cualquier día", doc["any_day"]), _row("Los 4 filtros", doc["four_filters"]),
                   _row("Gatillo antes del %s" % doc["cut"], doc["before"]), _row("Gatillo después", doc["after"])]
    out += ["", "## Solo gatillo por activo"] + head + [_row(n, x) for n, x in doc["assets"]]
    out += ["", "## Cualquier día por activo"] + head + [_row(n, x) for n, x in doc["any_day_assets"]]
    if failed:
        out += ["", "Sin datos: " + "; ".join("%s (%s)" % kv for kv in sorted(failed.items()))]
    out += ["", "Con costos. Activos que siguen vivos hoy, lo que favorece el pasado. No es asesoría financiera.", ""]
    return "\n".join(out)


def _json(x):
    return x.isoformat() if isinstance(x, datetime.date) else str(x)


def _save(a, doc, text):
    print(text)
    if a.markdown:
        with open(a.markdown, "w", encoding="utf-8") as fh:
            fh.write(text)
    if a.write:
        with open(a.write, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, default=_json, indent=1)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Confirmed breakouts: four filters, ATR stop, leverage cap.")
    sub = ap.add_subparsers(dest="cmd")
    sub.required = True
    for name in ("backtest", "holdout", "panel", "now"):
        p = sub.add_parser(name)
        if name == "now":
            p.add_argument("symbols", nargs="+")
        else:
            p.add_argument("--symbols", default=",".join(ASSETS if name == "backtest" else HOLDOUT))
            p.add_argument("--markdown")
            p.add_argument("--write")
        p.add_argument("--years", type=int, default=10)
        p.add_argument("--cache", default=ly.CACHE)
        p.add_argument("--no-cache", action="store_true")
        p.add_argument("--offline")
        p.add_argument("--now")
    a = ap.parse_args(argv)
    now = ly.scan.parse_now(a.now)
    get = ly._getter(a, now)
    if a.cmd == "panel":
        doc = panel(get)
        return _save(a, doc, panel_markdown(doc))
    syms = a.symbols if a.cmd == "now" else [x for x in a.symbols.split(",") if x.strip()]
    series, failed = {}, {}
    for s in (x.strip().upper() for x in syms):
        try:
            b = get(s, "%dy" % a.years)
            if len(b["c"]) <= WARMUP:
                raise ly.LYError("solo %d velas" % len(b["c"]))
            series[s] = b
        except (ly.LYError, ly.scan.ScanError) as ex:
            failed[s] = str(ex)
    if not series:
        print("Sin datos: %s" % failed, file=sys.stderr)
        return 1
    if a.cmd == "now":
        for k, b in series.items():
            s, p = signal(b, len(b["c"]) - 1), b["c"][-1]
            share = STOP_ATR * s["atr"] / p
            stops = [ES[f] for f in FILTERS if not s["ok"][f]]
            print("%s, cierre del %s: %.6g. %s" % (k, b["d"][-1], p, "Pasa los cuatro filtros (falta revisar el funding)."
                                                    if not stops else "Sin entrada; falla: %s." % ", ".join(stops)))
            print("  Plan: stop %.6g (%.1f %%), 2R en %.6g, apalancamiento máximo %dx." % (
                p * (1 - share), share * 100, p * (1 + TARGET_R * share), max_leverage(share)))
    else:
        doc = study(series) if a.cmd == "backtest" else holdout(series)
        text = (markdown if a.cmd == "backtest" else holdout_markdown)(doc, failed)
        _save(a, dict(doc, failed=failed), text)
    if failed:
        print("Sin datos: %s" % failed, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
