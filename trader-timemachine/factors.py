#!/usr/bin/env python3
"""Monthly stock factors for trader-timemachine: which stocks beat the others next month?
Standard library only.

    python3 factors.py backtest                   # ~1,000 liquid US stocks, 10 years, monthly
    python3 factors.py backtest --top 300 --pool 600
    python3 factors.py backtest --symbols AAPL,MSFT,... --offline DIR

Stocks are not crypto. The useful question is not "will this stock go up" but "which stocks
will do better than the rest", ranked once a month. This tool tests that, the way the
research on stock factors does:

The pool   Today's most traded US common stocks (Nasdaq Trader lists, ranked by 5-day dollar
           volume): --pool of them (default 1,000). Then EVERY MONTH the universe is the --top
           (default 500) most traded of that pool over the 3 months before that date, price $5
           or more: chosen with what was known then, not today. (Stocks that no longer trade
           are still missing: survivorship bias, said in every report.)
Factors    as of each month's last close, from prices only (phase 1; the company's numbers from
           the SEC come in phase 2):
             momentum_12_1  return from 12 months to 1 month ago (skips the last month)
             reversal_1m    minus the last month's return (last month's losers bounce?)
             low_vol        minus the volatility of daily returns over 3 months
             high_52w       price over its 52-week high (near the high: strength)
             trend_200      price over its 200-day average
Next month The return from that close to the next month's last close.
Per factor Each month, the rank correlation (Spearman) between the factor and next month's
           return across the universe: the information coefficient (IC). Its average over the
           months, and a t-statistic over months (months are close to independent here). Also
           the top fifth minus the bottom fifth, per month.
Score      Weights = each factor's average IC over the FIRST two thirds of the months, zero
           unless its t-statistic there is 2 or more. Score = weighted sum of the factor ranks.
Portfolio  Each month, buy the top fifth by score, equal weights; costs 0.10 % round trip on the
           part of the portfolio that changes. Compared, in the LAST third of the months only,
           with the S&P 500 (SPY) and with buying the whole universe equally. A variant holds cash
           when SPY closed under its 200-day average at the rebalance.
Not financial advice.
"""

import argparse
import bisect
import concurrent.futures
import datetime
import importlib.util
import json
import math
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("fx_layers", os.path.join(HERE, "layers.py"))
ly = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ly)
scan = ly.scan

FACTORS = ["momentum_12_1", "reversal_1m", "low_vol", "high_52w", "trend_200"]
FACTOR_ES = {"momentum_12_1": "Momentum 12 meses (sin el último)", "reversal_1m": "Reversión del último mes",
             "low_vol": "Baja volatilidad", "high_52w": "Cerca del máximo de 52 semanas",
             "trend_200": "Sobre la media de 200 días"}
COST_PCT = 0.10
MIN_T = 2.0
MIN_PRICE = 5.0
NOTE = ("Measured on stocks that still trade today (survivorship bias flatters the past), free unofficial data. "
        "Not financial advice.")


class FXError(Exception):
    pass


# ---------------------------------------------------------------- statistics

def ranks(xs):
    """Average ranks, 0-based, ties shared."""
    order = sorted(range(len(xs)), key=lambda k: xs[k])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg = (i + j) / 2.0
        for k in range(i, j + 1):
            r[order[k]] = avg
        i = j + 1
    return r


def spearman(xs, ys):
    return ly.corr(ranks(xs), ranks(ys)) if len(xs) >= 10 else None


def tstat(xs):
    if len(xs) < 3:
        return None
    sd = statistics.stdev(xs)
    return statistics.mean(xs) / (sd / math.sqrt(len(xs))) if sd > 0 else None


def perf(monthly):
    """Monthly returns (fractions) -> yearly return, yearly volatility, Sharpe (no risk-free rate),
    worst drop, share of positive months."""
    n = len(monthly)
    if n < 2:
        return {"months": n}
    eq, peak, dd = 1.0, 1.0, 0.0
    for r in monthly:
        eq *= 1 + r
        peak = max(peak, eq)
        dd = min(dd, eq / peak - 1)
    yrs = n / 12.0
    vol = statistics.stdev(monthly) * math.sqrt(12)
    cagr = eq ** (1 / yrs) - 1 if eq > 0 else -1.0
    return {"months": n, "total_pct": round((eq - 1) * 100, 1), "cagr_pct": round(cagr * 100, 2),
            "vol_pct": round(vol * 100, 2), "sharpe": round(cagr / vol, 2) if vol > 0 else None,
            "max_drawdown_pct": round(dd * 100, 1), "positive_months": round(sum(1 for r in monthly if r > 0) / n, 3)}


# ---------------------------------------------------------------- data

def month_end_index(dates):
    """{(year, month): index of the month's last bar}."""
    out = {}
    for i, d in enumerate(dates):
        out[(d.year, d.month)] = i
    return out


def stock_panel(b):
    """{(y, m): {"f": factors, "dv": 3-month dollar volume, "px": close, "next": None}} for one stock.
    Next month's return is filled by the caller from the following month-end."""
    c, v = b["c"], b["v"]
    ends = month_end_index(b["d"])
    s200 = ly.sma(c, 200)
    out = {}
    for key, i in ends.items():
        if i < 252:
            continue
        rets = [c[k] / c[k - 1] - 1 for k in range(i - 62, i + 1)]
        f = {"momentum_12_1": c[i - 21] / c[i - 252] - 1,
             "reversal_1m": -(c[i] / c[i - 21] - 1),
             "low_vol": -statistics.pstdev(rets),
             "high_52w": c[i] / max(c[i - 251:i + 1]),
             "trend_200": c[i] / s200[i] - 1}
        out[key] = {"f": f, "dv": sum(c[k] * v[k] for k in range(i - 62, i + 1)) / 63.0, "px": c[i], "i": i}
    keys = sorted(out)
    for k in range(len(keys) - 1):
        a, b2 = out[keys[k]], out[keys[k + 1]]
        nxt = keys[k + 1]
        exp = (keys[k][0] + (keys[k][1] // 12), keys[k][1] % 12 + 1)     # the calendar month after
        a["next"] = (b2["px"] / a["px"] - 1) if nxt == exp else None
    if keys:
        out[keys[-1]]["next"] = None
    return out


# ---------------------------------------------------------------- the backtest

def run(series, spy, top=500, months_min=24):
    """series = {SYM: bars}, spy = bars. -> the backtest document."""
    panels = {}
    for sym, b in series.items():
        if len(b["c"]) >= 300:
            panels[sym] = stock_panel(b)
    spy_end = month_end_index(spy["d"])
    spy_s200 = ly.sma(spy["c"], 200)
    months = sorted(k for k in spy_end if spy_end[k] >= 252)
    rows = []          # one per month: date, universe stats
    for k, key in enumerate(months[:-1]):
        i = spy_end[key]
        nxt = months[k + 1]
        spy_next = spy["c"][spy_end[nxt]] / spy["c"][i] - 1
        cands = []
        for sym, pnl in panels.items():
            e = pnl.get(key)
            if e and e["next"] is not None and e["px"] >= MIN_PRICE:
                cands.append((e["dv"], sym, e))
        if len(cands) < 50:
            continue
        cands.sort(reverse=True)
        uni = cands[:top]
        rows.append({"month": key, "date": spy["d"][i], "spy_next": spy_next,
                     "regime_up": bool(spy_s200[i] and spy["c"][i] > spy_s200[i]),
                     "stocks": [(sym, e["f"], e["next"]) for _, sym, e in uni]})
    if len(rows) < months_min:
        raise FXError("only %d months with enough stocks; need %d" % (len(rows), months_min))
    cut = int(len(rows) * 2 / 3)
    for r in rows:
        nx = [x[2] for x in r["stocks"]]
        r["ew_next"] = statistics.mean(nx)
        r["ic"], r["spread"] = {}, {}
        for f in FACTORS:
            fv = [x[1][f] for x in r["stocks"]]
            r["ic"][f] = spearman(fv, nx)
            order = sorted(range(len(fv)), key=lambda j: fv[j])
            q = max(1, len(order) // 5)
            r["spread"][f] = statistics.mean(nx[j] for j in order[-q:]) - statistics.mean(nx[j] for j in order[:q])
    factor_stats = {}
    for f in FACTORS:
        def part(rs):
            ics = [r["ic"][f] for r in rs if r["ic"][f] is not None]
            sp = [r["spread"][f] for r in rs]
            return {"ic": round(statistics.mean(ics), 4) if ics else None,
                    "t": round(tstat(ics), 2) if tstat(ics) is not None else None,
                    "spread_pct_month": round(statistics.mean(sp) * 100, 2) if sp else None,
                    "months": len(ics)}
        factor_stats[f] = {"all": part(rows), "in": part(rows[:cut]), "oos": part(rows[cut:])}
    weights = {f: (factor_stats[f]["in"]["ic"] if factor_stats[f]["in"]["t"] is not None
                   and abs(factor_stats[f]["in"]["t"]) >= MIN_T else 0.0) for f in FACTORS}
    # the portfolio: top fifth by score each month (only when some factor earned a weight)
    port, port_cash, held, track = [], [], set(), []
    for r in (rows if any(weights.values()) else []):
        fr = {f: ranks([x[1][f] for x in r["stocks"]]) for f in FACTORS}
        n = len(r["stocks"])
        sc = [sum(weights[f] * fr[f][j] / (n - 1) for f in FACTORS) for j in range(n)]
        order = sorted(range(n), key=lambda j: -sc[j])
        pick = order[:max(1, n // 5)]
        names = {r["stocks"][j][0] for j in pick}
        turnover = 1.0 if not held else len(names - held) / float(len(names))
        held = names
        gross = statistics.mean(r["stocks"][j][2] for j in pick)
        net = gross - turnover * COST_PCT / 100.0
        port.append(net)
        port_cash.append(net if r["regime_up"] else 0.0)
        r["score_ic"] = spearman(sc, [x[2] for x in r["stocks"]]) if any(weights.values()) else None
        track.append({"date": r["date"].isoformat(), "port": round(net, 5), "spy": round(r["spy_next"], 5),
                      "ew": round(r["ew_next"], 5), "regime_up": r["regime_up"],
                      "top": [r["stocks"][j][0] for j in pick[:10]]})
    oos = slice(cut, None)
    score_ics = [r["score_ic"] for r in rows[oos] if r.get("score_ic") is not None]
    excess = [p - r["spy_next"] for p, r in zip(port[oos], rows[oos])] if port else []
    doc = {
        "created_by": "trader-timemachine/factors", "top": top, "months": len(rows),
        "from": rows[0]["date"].isoformat(), "to": rows[-1]["date"].isoformat(),
        "out_of_sample_from": rows[cut]["date"].isoformat(), "stocks_seen": len(panels),
        "avg_universe": round(statistics.mean(len(r["stocks"]) for r in rows)),
        "factors": factor_stats, "weights": weights,
        "score_oos": {"ic": round(statistics.mean(score_ics), 4) if score_ics else None,
                      "t": round(tstat(score_ics), 2) if tstat(score_ics) is not None else None},
        "has_score": bool(port),
        "oos": {"portfolio": perf(port[oos]), "portfolio_cash_in_downtrend": perf(port_cash[oos]),
                "spy": perf([r["spy_next"] for r in rows[oos]]),
                "equal_weight_universe": perf([r["ew_next"] for r in rows[oos]]),
                "beat_spy_months": round(sum(1 for x in excess if x > 0) / float(len(excess)), 3) if excess else None,
                "excess_vs_spy_pct_month": round(statistics.mean(excess) * 100, 2) if excess else None,
                "excess_t": round(tstat(excess), 2) if tstat(excess) is not None else None},
        "in": {"portfolio": perf(port[:cut]), "spy": perf([r["spy_next"] for r in rows[:cut]])},
        "track": track, "note": NOTE}
    return doc


# ---------------------------------------------------------------- report

def report(doc):
    L = ["Monthly stock factors: %d months (%s to %s), each month the %d most traded stocks of %d (about %d "
         "used), next month's return." % (doc["months"], doc["from"], doc["to"], doc["top"], doc["stocks_seen"],
                                          doc["avg_universe"]),
         "Weights learned on the months before %s only; OOS = from then on." % doc["out_of_sample_from"], "",
         "%-15s %8s %6s %8s %6s %9s %9s   %s" % ("factor", "IC 1st", "t", "IC OOS", "t", "Q5-Q1 1st", "Q5-Q1 OOS",
                                              "weight")]
    for f in FACTORS:
        s = doc["factors"][f]
        L.append("%-15s %+8.4f %6.1f %+8.4f %6.1f %8.2f%% %8.2f%%   %s" % (
            f, s["in"]["ic"] or 0, s["in"]["t"] or 0, s["oos"]["ic"] or 0, s["oos"]["t"] or 0,
            s["in"]["spread_pct_month"] or 0, s["oos"]["spread_pct_month"] or 0,
            ("%+.4f" % doc["weights"][f]) if doc["weights"][f] else "-"))
    so = doc["score_oos"]
    o = doc["oos"]
    if doc["has_score"]:
        L += ["", "Score, OOS: IC %+.4f (t %.1f)." % (so["ic"] or 0, so["t"] or 0)]
        rowsel = (("portfolio", "top fifth by score"), ("portfolio_cash_in_downtrend", "same, cash if SPY<200d"),
                  ("equal_weight_universe", "whole universe"), ("spy", "S&P 500 (SPY)"))
    else:
        L += ["", "NO SCORE: no factor reached t >= %g in the first two thirds, so there is nothing to buy "
              "by. For reference:" % MIN_T]
        rowsel = (("equal_weight_universe", "whole universe"), ("spy", "S&P 500 (SPY)"))
    L += ["", "Out of sample          yearly     vol   Sharpe   worst drop   total   months up"]
    for k, lab in rowsel:
        p = o[k]
        L.append("%-22s %7.1f%% %6.1f%% %7s %10.1f%% %7.1f%% %8.0f%%" % (
            lab, p["cagr_pct"], p["vol_pct"], p["sharpe"], p["max_drawdown_pct"], p["total_pct"],
            100 * p["positive_months"]))
    if doc["has_score"]:
        L.append("Top fifth vs SPY: %+.2f %% a month (t %.1f), better in %.0f %% of the months."
                 % (o["excess_vs_spy_pct_month"] or 0, o["excess_t"] or 0, 100 * (o["beat_spy_months"] or 0)))
    L += ["", "IC = rank correlation of a factor with next month's return across stocks; 0.02 to 0.05 a month is "
          "already useful. t of 2 or more: unlikely to be luck.", doc["note"]]
    return L


# ---------------------------------------------------------------- commands

def liquid_pool(n, a, now):
    """Today's n most traded US common stocks (Nasdaq Trader lists + 5 days of Yahoo spark)."""
    texts = {}
    for fname in scan.NASDAQ_FILES:
        if a.offline:
            with open(os.path.join(a.offline, fname), encoding="utf-8", errors="replace") as fh:
                texts[fname] = fh.read()
        else:
            texts[fname] = scan.http_get(scan.NASDAQ_URL + fname, timeout=60)
    kept, _, _ = scan.build_universe(texts)
    syms = [s for s, _ in kept]
    if not a.json:
        print("Ranking %d stocks by dollar volume (%d requests)..." % (len(syms), (len(syms) + 19) // 20),
              file=sys.stderr)
    data, _ = scan.fetch_spark(syms, "5d", "1d", 0.1)
    dv = []
    for s, ser in data.items():
        m = ser.get("meta") or {}
        px, vol = m.get("regularMarketPrice"), m.get("regularMarketVolume")
        if px and vol and px >= MIN_PRICE:
            dv.append((px * vol, s))
    dv.sort(reverse=True)
    return [s for _, s in dv[:n]]


def cmd_backtest(a):
    now = scan.parse_now(a.now)
    get = ly._getter(a, now)
    syms = [s.strip().upper() for s in a.symbols.split(",")] if a.symbols else liquid_pool(a.pool, a, now)
    if not a.json:
        print("Reading %d years of daily bars for %d stocks and SPY..." % (a.years, len(syms)), file=sys.stderr)
    rng = "%dy" % a.years
    spy = get("SPY", rng)
    series, failed = {}, {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
        futs = {ex.submit(get, s, rng): s for s in syms}
        for f in concurrent.futures.as_completed(futs):
            try:
                series[futs[f]] = f.result()
            except (ly.LYError, scan.ScanError) as e:
                failed[futs[f]] = str(e)
    doc = run(series, spy, a.top)
    doc["failed"] = len(failed)
    return doc


def main(argv=None):
    ap = argparse.ArgumentParser(description="Monthly stock factors backtest (trader-timemachine).")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("backtest", help="which price factors pick next month's better stocks")
    p.add_argument("--pool", type=int, default=1000, help="today's most traded stocks to read (1000)")
    p.add_argument("--top", type=int, default=500, help="most traded at each date that form the universe (500)")
    p.add_argument("--symbols", help="comma-separated tickers instead of the pool")
    p.add_argument("--years", type=int, default=10, choices=[5, 10])
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--cache", default=ly.CACHE)
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--offline", metavar="DIR")
    p.add_argument("--now")
    p.add_argument("--write", nargs="?", const="trader/factors-backtest.json", metavar="PATH")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        doc = cmd_backtest(a)
    except (FXError, ly.LYError, scan.ScanError) as e:
        print("factors.py: %s" % e, file=sys.stderr)
        return 1
    if a.write:
        d = os.path.dirname(a.write)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.write, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1, default=str)
    if a.json:
        print(json.dumps(doc, indent=1, default=str))
    else:
        print("\n".join(report(doc)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
