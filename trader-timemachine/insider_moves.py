#!/usr/bin/env python3
"""Do insiders' sales come before BIGGER moves (up or down), rather than a fall? Standard library only.

    SEC_USER_AGENT="Name email" python3 insider_moves.py backtest            # 2016 to now
    python3 insider_moves.py backtest --from-year 2019 --write trader/insider-moves.json

insiders.py found that large voluntary sales and clusters of sellers did NOT come before a fall.
This study asks a different question: after them, does the stock MOVE more than usual? That would
matter for the size of a position or the distance of a stop, not for betting on the direction.

Same data and events as insiders.py (the SEC's quarterly Form 4 data sets, dated by filing day,
entered at the next session's open). Per event and horizon h (5, 20, 60 sessions):

  movement   log(volatility of the daily returns over the h sessions after entry /
                 volatility over the 60 sessions before the filing)
             minus the same ratio for every liquid stock over the same days (the market's own
             changes in volatility cancel out). Shown as % more (+) or less (-) movement.
  big up     the share of events whose return from the entry was above +2 standard deviations
             (the stock's own past volatility x sqrt(h)), minus that share for all liquid stocks
             the same day, in percentage points. big down: below -2 standard deviations.

Signals: any_sale (voluntary, outside a 10b5-1 plan), sale_over_1m, cluster_3_sellers (3+
insiders selling outside a plan in 30 days), plan_sale (only sales under a 10b5-1 plan that
day: a control, they carry no news) and any_purchase (a control). Verdict on movement at 20
sessions with the rules of techniques.py (WORKS = more movement with |t| >= 3, the same sign in
both halves of the years and in 70 % of the years; REVERSED = less movement).
Limits: delisted stocks are missing (survivorship bias); insiders file up to 2 business days
late; overlapping windows make the t-statistics somewhat optimistic. Not financial advice.
"""

import argparse
import datetime
import importlib.util
import json
import math
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("im_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ins = _load("insiders")
ly, fx, tq, fd, scan = ins.ly, ins.fx, ins.tq, ins.fd, ins.scan

HORIZONS = (5, 20, 60)
PAST = 60
BIG = 2.0
SIGNALS = ["any_sale", "sale_over_1m", "cluster_3_sellers", "plan_sale", "any_purchase"]
SIGNAL_ES = {"any_sale": "Cualquier venta voluntaria (fuera de plan)",
             "sale_over_1m": "Venta voluntaria de 1 millón USD o más",
             "cluster_3_sellers": "3 o más directivos vendiendo en 30 días (fuera de plan)",
             "plan_sale": "Solo ventas con plan 10b5-1 (control)",
             "any_purchase": "Cualquier compra (control)"}
NOTE = ("Stocks that are no longer listed are missing (survivorship bias); insiders can file 2 business days "
        "after trading; overlapping windows make t somewhat optimistic. Not financial advice.")


def events(trades):
    """{(symbol, filing date): set of signals} for the movement study."""
    by_sym = {}
    for row in trades:
        sym, d, code, v, cik, role, plan = row[:7]
        by_sym.setdefault(sym, []).append((datetime.date.fromisoformat(d), code, v, cik or ("?" + d), plan))
    ev = {}
    for sym, rows in by_sym.items():
        rows.sort()
        vol_sells = [r for r in rows if r[1] == "S" and not r[4]]
        days = {}
        for r in rows:
            days.setdefault(r[0], []).append(r)
        for d, rs in days.items():
            s = set()
            if any(r[1] == "P" for r in rs):
                s.add("any_purchase")
            vs = [r for r in rs if r[1] == "S" and not r[4]]
            if vs:
                s.add("any_sale")
                if sum(r[2] for r in vs) >= 1e6:
                    s.add("sale_over_1m")
                who = {r[3] for r in vol_sells if d - datetime.timedelta(days=30) <= r[0] <= d}
                if len(who) >= 3:
                    s.add("cluster_3_sellers")
            elif any(r[1] == "S" and r[4] for r in rs):
                s.add("plan_sale")
            if s:
                ev[(sym, d)] = s
    return ev


def prepare(b):
    """Daily log returns with running sums, for the volatility of any window in O(1)."""
    c = b["c"]
    r = [0.0] + [math.log(c[i] / c[i - 1]) if c[i] > 0 and c[i - 1] > 0 else 0.0 for i in range(1, len(c))]
    s1, s2 = [0.0], [0.0]
    for x in r:
        s1.append(s1[-1] + x)
        s2.append(s2[-1] + x * x)
    p = ins.prepare(b)
    p.update({"s1": s1, "s2": s2})
    return p


def vol(p, a, b):
    """Standard deviation of the daily returns at indices a..b (inclusive)."""
    n = b - a + 1
    if n < 3:
        return None
    s1, s2 = p["s1"][b + 1] - p["s1"][a], p["s2"][b + 1] - p["s2"][a]
    var = (s2 - s1 * s1 / n) / (n - 1)
    return math.sqrt(var) if var > 0 else None


def measure(b, p, k, h):
    """(log vol ratio, big up 0/1, big down 0/1) for a filing at session k, or None."""
    if k < PAST or k + h >= len(b["c"]) or b["o"][k + 1] <= 0:
        return None
    past = vol(p, k - PAST + 1, k)
    fut = vol(p, k + 2, k + h) if h >= 4 else None
    if not past:
        return None
    ret = math.log(b["c"][k + h] / b["o"][k + 1]) if b["c"][k + h] > 0 else None
    if ret is None:
        return None
    band = BIG * past * math.sqrt(h)
    return (math.log(fut / past) if fut else None, 1 if ret > band else 0, 1 if ret < -band else 0)


def liquid(b, p, i):
    dv = p["dv63"][i]
    return b["c"][i] >= ins.MIN_PRICE and dv is not None and dv >= ins.SMALL_DV


def baseline(series, preps):
    """{(date, h): (mean log vol ratio, big up share, big down share)} over every liquid stock."""
    acc = {}
    for sym, b in series.items():
        p = preps[sym]
        for i in range(max(63, PAST), len(b["c"]) - max(HORIZONS) - 1):
            if not liquid(b, p, i):
                continue
            for h in HORIZONS:
                m = measure(b, p, i, h)
                if m is None or m[0] is None:
                    continue
                k = (b["d"][i], h)
                a = acc.get(k)
                if a:
                    a[0] += m[0]
                    a[1] += m[1]
                    a[2] += m[2]
                    a[3] += 1
                else:
                    acc[k] = [m[0], m[1], m[2], 1]
    return {k: (a[0] / a[3], a[1] / float(a[3]), a[2] / float(a[3])) for k, a in acc.items() if a[3] >= 30}


def study(series, ev, horizon=20):
    preps = {s: prepare(b) for s, b in series.items()}
    base = baseline(series, preps)
    agg, fired = {}, {}
    for (sym, d), sigs in ev.items():
        b = series.get(sym)
        if not b:
            continue
        p = preps[sym]
        k = next((i for i in range(len(b["d"]) - 1, -1, -1) if b["d"][i] <= d), None)
        if k is None or k < max(63, PAST) or k + max(HORIZONS) + 1 >= len(b["c"]) or not liquid(b, p, k):
            continue
        size = ins.size_of(p["dv63"][k])
        for sig in sigs:
            for grp in (size, "all"):
                fired[(sig, grp)] = fired.get((sig, grp), 0) + 1
                for h in HORIZONS:
                    m = measure(b, p, k, h)
                    bl = base.get((b["d"][k], h))
                    if m is None or m[0] is None or bl is None:
                        continue
                    key = (sig, grp, h, b["d"][k])
                    x = (m[0] - bl[0], m[1] - bl[1], m[2] - bl[2])
                    a = agg.get(key)
                    if a:
                        a[0] += x[0]
                        a[1] += x[1]
                        a[2] += x[2]
                        a[3] += 1
                    else:
                        agg[key] = [x[0], x[1], x[2], 1]
    grouped = {}
    for (sig, grp, h, d), a in agg.items():
        grouped.setdefault((sig, grp, h), []).append((d, a[0] / a[3], a[1] / a[3], a[2] / a[3], a[3]))
    years = sorted({k[3].year for k in agg}) if agg else []
    mid = years[len(years) // 2] if years else None
    out = {}
    for sig in SIGNALS:
        out[sig] = {}
        for grp in ("all", "large", "small"):
            res = {"fired": fired.get((sig, grp), 0), "by_h": {}}
            for h in HORIZONS:
                rows = grouped.get((sig, grp, h), [])
                if len(rows) < 3:
                    res["by_h"][str(h)] = {"dates": len(rows)}
                    continue
                xs = [r[1] for r in rows]
                n = sum(r[4] for r in rows)
                t = fx.tstat(xs)
                st = {"dates": len(xs), "events": n, "mean": round(statistics.mean(xs), 4),
                      "t": round(t, 2) if t is not None else None,
                      "more_pct": round((math.exp(statistics.mean(xs)) - 1) * 100, 1),
                      "big_up_pp": round(100 * sum(r[2] * r[4] for r in rows) / n, 2),
                      "big_down_pp": round(100 * sum(r[3] * r[4] for r in rows) / n, 2)}
                tu, td = fx.tstat([r[2] for r in rows]), fx.tstat([r[3] for r in rows])
                st["t_up"] = round(tu, 2) if tu is not None else None
                st["t_down"] = round(td, 2) if td is not None else None
                res["by_h"][str(h)] = st
                if h == horizon:
                    halves = [{"mean": round(statistics.mean(q), 4) if q else None}
                              for q in ([r[1] for r in rows if r[0].year < mid], [r[1] for r in rows if r[0].year >= mid])]
                    ys = {}
                    for y in years:
                        q = [r[1] for r in rows if r[0].year == y]
                        if len(q) >= 5:
                            ys[str(y)] = {"more_pct": round((math.exp(statistics.mean(q)) - 1) * 100, 1),
                                          "mean": round(statistics.mean(q), 4), "dates": len(q)}
                    res["by_year"] = ys
                    res["verdict"] = tq.verdict(1, st, halves, [v["mean"] for v in ys.values()])
            out[sig][grp] = res
    return {"created_by": "trader-timemachine/insider_moves", "horizon": horizon, "stocks": len(series),
            "events": len(ev), "years": years, "signals": out, "big_band_sd": BIG, "past_sessions": PAST,
            "note": NOTE}


def report(doc):
    h = str(doc["horizon"])
    yrs = [str(y) for y in doc["years"]]
    L = ["Do insider sales come before bigger moves? %s events on %d stocks with prices, %s to %s. Movement = "
         "volatility after / before, over all liquid stocks the same days (+ = moved more). Big up / down = share "
         "beyond %g standard deviations, minus the market's share, in points. Verdict at %s sessions."
         % ("{:,}".format(doc["events"]), doc["stocks"], yrs[0] if yrs else "?", yrs[-1] if yrs else "?",
            doc["big_band_sd"], h), ""]
    for grp, lab in (("large", "LARGE stocks ($10M+ a day)"), ("small", "SMALL stocks ($1M to $10M a day)"),
                     ("all", "ALL")):
        L += ["== %s" % lab, "%-18s %8s | %-22s | %-22s | %-22s | %s | %s" % (
            "signal", "events", "5d move up down", "20d move up down", "60d move up down",
            " ".join("%5s" % y[2:] for y in yrs), "verdict")]
        for sig in SIGNALS:
            r = doc["signals"][sig][grp]
            cells = []
            for hh in ("5", "20", "60"):
                st = r["by_h"].get(hh, {})
                cells.append("%+5.1f%%%s %+5.2f %+5.2f" % (st["more_pct"], "*" if abs(st.get("t") or 0) >= 3 else " ",
                                                          st["big_up_pp"], st["big_down_pp"])
                             if st.get("more_pct") is not None else "%-22s" % "n/a")
            ycells = ["%+5.1f" % r["by_year"][y]["more_pct"] if y in r.get("by_year", {}) else "    ." for y in yrs]
            st = r["by_h"].get(h, {})
            L.append("%-18s %8s | %s | %s | %s (t %.1f)" % (sig, "{:,}".format(r["fired"]), " | ".join(cells),
                                                           " ".join(ycells), r.get("verdict", "n/a"), st.get("t") or 0))
        L.append("")
    L += ["* = |t| >= 3 on movement. Year columns: movement at %s sessions, %%." % h, doc["note"]]
    return L


def main(argv=None):
    ap = argparse.ArgumentParser(description="Do insider sales come before bigger moves? (trader-timemachine)")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("backtest")
    p.add_argument("--from-year", type=int, default=2016)
    p.add_argument("--horizon", type=int, default=20, choices=list(HORIZONS))
    p.add_argument("--max-stocks", type=int, default=4000)
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--cache", default=ly.CACHE)
    p.add_argument("--now")
    p.add_argument("--write", metavar="PATH")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1

    def say(msg):
        print(msg, file=sys.stderr)
    try:
        ua = fd.user_agent()
        now = scan.parse_now(a.now)
        today = scan.to_eastern(now).date()
        say("Reading the SEC insider data sets from %d..." % a.from_year)
        trades = ins.load_trades(a.from_year, today, ua, a.cache, say)
        ev = events(trades)
        series = ins.prices(ev, a, now, say)
        say("Prices for %d stocks; measuring..." % len(series))
        doc = study(series, ev, a.horizon)
    except (ins.INError, fd.FDError, ly.LYError, scan.ScanError) as e:
        print("insider_moves.py: %s" % e, file=sys.stderr)
        return 1
    if a.write:
        d = os.path.dirname(a.write)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.write, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1, default=str)
    print(json.dumps(doc, indent=1, default=str) if a.json else "\n".join(report(doc)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
