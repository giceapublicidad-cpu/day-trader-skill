#!/usr/bin/env python3
"""Market climate and company context: when does fear, stress or a company's numbers change what a
signal is worth? Standard library only.

    python3 context.py climate                      # what followed each kind of market scare, 20 years
    SEC_USER_AGENT="Name email" python3 context.py insiders   # insider purchases split by context

Every split below was written down BEFORE looking at any result, to keep this from becoming a
search for whatever happens to look good. Same strict reading as the other studies: an effect
counts only with |t| >= 3 and the same sign in both halves of the years.

climate   Daily states of the market, each from data known that day (Yahoo):
            vix_high            VIX above 30 (fear)
            vix_low             VIX under 13 (complacency)
            vix_spike           VIX 50 % above its lowest close of the last 20 sessions
            vix_backwardation   VIX above the 3-month VIX: fear now higher than further out
            bond_fear           MOVE index (bond volatility) in the top fifth of its past year
            credit_stress       high-yield bonds (HYG) losing to Treasuries (IEF) over 20 sessions by
                                more than in 90 % of the past year
            oil_shock           crude oil up 20 % or more in 20 sessions
            gold_rush           gold up 8 % or more in 20 sessions
            dollar_surge        the dollar index up 3 % or more in 20 sessions
            spx_drawdown        the S&P 500 10 % or more under its high of the past year
          For each: the S&P 500 (SPY) and bitcoin from the next open to 20 and 60 sessions later, in
          that state against all days; how many separate episodes (states more than 60 sessions
          apart); and the crypto strategy of dashboard.py split by the state on its signal day.

insiders  Open-market purchases by insiders of large stocks (insiders.py events, $10M+ a day),
          split in two by: revenue growing or not, last earnings surprise positive or not, debt
          under or over the median, profitable or not, cheap or expensive (earnings yield), up or
          down over 12 months, the S&P 500 over or under its 200-day average, VIX over 25 or
          under 20. Excess over all liquid stocks at 20 and 60 sessions after 0.10 % costs; the
          difference between the two halves of each split and its t-statistic.
Not financial advice.
"""

import argparse
import bisect
import datetime
import gzip
import importlib.util
import json
import math
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("cx_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ly = _load("layers")
fx = _load("factors")
scan = ly.scan

STATES = ["vix_high", "vix_low", "vix_spike", "vix_backwardation", "bond_fear", "credit_stress", "oil_shock",
          "gold_rush", "dollar_surge", "spx_drawdown"]
STATE_ES = {"vix_high": "VIX > 30 (miedo)", "vix_low": "VIX < 13 (exceso de calma)",
            "vix_spike": "Pico de VIX (+50 % en días)", "vix_backwardation": "Miedo inmediato > miedo a 3 meses",
            "bond_fear": "Miedo en bonos (MOVE alto)", "credit_stress": "Estrés de crédito",
            "oil_shock": "Petróleo +20 % en un mes", "gold_rush": "Oro +8 % en un mes",
            "dollar_surge": "Dólar +3 % en un mes", "spx_drawdown": "S&P 500 10 % bajo su máximo"}
SPLITS = ["revenue_growing", "surprise_positive", "low_debt", "profitable", "cheap", "up_12m", "market_up",
          "vix_calm"]
SPLIT_ES = {"revenue_growing": ("ventas crecen", "ventas no crecen"),
            "surprise_positive": ("sorpresa positiva", "sorpresa negativa"),
            "low_debt": ("deuda baja", "deuda alta"), "profitable": ("con utilidad", "con pérdidas"),
            "cheap": ("barata", "cara"), "up_12m": ("subió en 12 meses", "bajó en 12 meses"),
            "market_up": ("S&P 500 alcista", "S&P 500 bajista"), "vix_calm": ("VIX < 20", "VIX > 25")}
HORIZONS = (20, 60)
SERIES = {"spy": "SPY", "vix": "^VIX", "vix3m": "^VIX3M", "move": "^MOVE", "hyg": "HYG", "ief": "IEF",
          "oil": "CL=F", "gold": "GC=F", "dxy": "DX-Y.NYB", "btc": "BTC-USD"}
NOTE = "Past relations, free unofficial data, today's survivors. Not financial advice."


class CXError(Exception):
    pass


# ---------------------------------------------------------------- climate

class Series(object):
    def __init__(self, b):
        self.d, self.c = b["d"], b["c"]
        self.o = b.get("o") or b["c"]

    def at(self, d):
        k = bisect.bisect_right(self.d, d) - 1
        return k if k >= 0 else None


def pct_rank(window, x):
    return sum(1 for v in window if v <= x) / float(len(window)) if window else None


def climate_states(S, d):
    """The 10 states on date d, each True / False, or None when the data is missing."""
    out = dict.fromkeys(STATES)

    def val(key, back=0):
        s = S.get(key)
        if not s:
            return None
        k = s.at(d)
        return s.c[k - back] if k is not None and k - back >= 0 else None

    def hist(key, n, f):
        s = S.get(key)
        k = s.at(d) if s else None
        if k is None or k < n:
            return None
        return [f(s, j) for j in range(k - n + 1, k + 1)]
    v = val("vix")
    if v is not None:
        out["vix_high"], out["vix_low"] = v > 30, v < 13
        h = hist("vix", 20, lambda s, j: s.c[j])
        out["vix_spike"] = (v > 1.5 * min(h)) if h else None
        v3 = val("vix3m")
        out["vix_backwardation"] = (v > v3) if v3 else None
    mv = hist("move", 252, lambda s, j: s.c[j])
    if mv:
        out["bond_fear"] = pct_rank(mv[:-1], mv[-1]) >= 0.8
    if S.get("hyg") and S.get("ief"):
        hy, ie = S["hyg"], S["ief"]
        k1, k2 = hy.at(d), ie.at(d)
        if k1 is not None and k2 is not None and k1 >= 272 and k2 >= 272:
            rel = [math.log(hy.c[k1 - j] / hy.c[k1 - j - 20]) - math.log(ie.c[k2 - j] / ie.c[k2 - j - 20])
                   for j in range(0, 252)]
            out["credit_stress"] = pct_rank(rel[1:], rel[0]) <= 0.10
    for key, state, th in (("oil", "oil_shock", 0.20), ("gold", "gold_rush", 0.08), ("dxy", "dollar_surge", 0.03)):
        a, b = val(key), val(key, 20)
        if a and b and b > 0:
            out[state] = a / b - 1 >= th
    sp = hist("spy", 252, lambda s, j: s.c[j])
    if sp:
        out["spx_drawdown"] = sp[-1] <= 0.9 * max(sp)
    return out


def fwd(s, k, h):
    if k is None or k + h >= len(s.c):
        return None
    j = k + h
    e = s.o[k + 1]
    return (s.c[j] / e - 1) * 100 if e > 0 else None


def episodes(dates, gap=60):
    n, last = 0, None
    for d in dates:
        if last is None or (d - last).days > gap * 1.4:
            n += 1
        last = d
    return n


def compare(on, all_, h):
    """Mean of the state against all days; t on n / h effective samples (overlapping windows)."""
    if len(on) < 20 or len(all_) < 20:
        return {"n": len(on)}
    m_on, m_all = statistics.mean(on), statistics.mean(all_)
    ne = max(2, len(on) // h)
    sd = statistics.stdev(on)
    t = (m_on - m_all) / (sd / math.sqrt(ne)) if sd > 0 else None
    return {"n": len(on), "mean": round(m_on, 2), "all": round(m_all, 2), "diff": round(m_on - m_all, 2),
            "t": round(t, 2) if t is not None else None, "up": round(sum(1 for x in on if x > 0) / float(len(on)), 3)}


def run_climate(S, crypto_trades=None):
    spy, btc = S["spy"], S.get("btc")
    days = [d for d in spy.d[252:]]
    states = {d: climate_states(S, d) for d in days}
    mid = days[len(days) // 2]
    out = {"from": days[0].isoformat(), "to": days[-1].isoformat(), "states": {}}
    for st in STATES:
        on_days = [d for d in days if states[d].get(st)]
        res = {"days": len(on_days), "episodes": episodes(on_days), "share": round(len(on_days) / float(len(days)), 3)}
        for name, s in (("spy", spy), ("btc", btc)):
            if not s:
                continue
            for h in HORIZONS:
                all_r = [fwd(s, s.at(d), h) for d in days if s.at(d) is not None]
                all_r = [x for x in all_r if x is not None]
                on_r = [fwd(s, s.at(d), h) for d in on_days]
                on_r = [x for x in on_r if x is not None]
                c = compare(on_r, all_r, h)
                halves = []
                for part in ([d for d in on_days if d < mid], [d for d in on_days if d >= mid]):
                    pr = [fwd(s, s.at(d), h) for d in part]
                    pr = [x for x in pr if x is not None]
                    halves.append(round(statistics.mean(pr) - statistics.mean(all_r), 2) if len(pr) >= 10 else None)
                c["halves"] = halves
                c["verdict"] = verdict(c, halves)
                res["%s_%d" % (name, h)] = c
        out["states"][st] = res
    if crypto_trades:
        ct = {}
        for st in STATES:
            on = [t["R"] for t in crypto_trades if states.get(spy_day(spy, t["signal_date"]), {}).get(st)]
            off = [t["R"] for t in crypto_trades if states.get(spy_day(spy, t["signal_date"]), {}).get(st) is False]
            ct[st] = {"on": summary(on), "off": summary(off)}
        out["crypto_strategy"] = ct
    return out


def spy_day(spy, d):
    k = spy.at(d)
    return spy.d[k] if k is not None else None


def summary(xs):
    if len(xs) < 2:
        return {"n": len(xs)}
    return {"n": len(xs), "avg_R": round(statistics.mean(xs), 3),
            "win": round(sum(1 for x in xs if x > 0) / float(len(xs)), 3)}


def verdict(c, halves):
    t, diff = c.get("t"), c.get("diff")
    if t is None or c.get("n", 0) < 20:
        return "too few"
    same = all(h is not None and (h > 0) == (diff > 0) for h in halves)
    if abs(t) >= 3 and same:
        return "BETTER" if diff > 0 else "WORSE"
    return "NO CLEAR EFFECT"


# ---------------------------------------------------------------- insiders by context

_FD = []


def _fd():
    if not _FD:
        _FD.append(_load("fundamentals"))
    return _FD[0]


def split_values(F, b, k, splits_raw, S):
    """The 8 two-way splits for an insider purchase on bar k (True / False / None)."""
    fd = _fd()
    t = b["d"][k]
    out = dict.fromkeys(SPLITS)
    if F:
        raw = fd.unadjust(b["d"], b["c"], splits_raw)
        sh = fd.shares_at(F, t)
        f = fd.fundamentals_at(F, t, raw[k] * sh if sh else None)
        if f["revenue_growth"] is not None:
            out["revenue_growing"] = f["revenue_growth"] > 0
        if f["earnings_surprise"] is not None:
            out["surprise_positive"] = f["earnings_surprise"] > 0
        out["_lev"] = -f["low_leverage"] if f["low_leverage"] is not None else None
        out["_ey"] = f["earnings_yield"]
        ni_rows = [(fd._d(e), v) for e, v, fl in F["flows"]["net_income"] if fd._d(fl) <= t]
        ni = fd.ttm(ni_rows, t=t)
        if ni is not None:
            out["profitable"] = ni > 0
    if k >= 252:
        out["up_12m"] = b["c"][k - 21] / b["c"][k - 252] > 1
    spy = S["spy"]
    ks = spy.at(t)
    if ks is not None and ks >= 200:
        out["market_up"] = spy.c[ks] > sum(spy.c[ks - 199:ks + 1]) / 200.0
    vix = S.get("vix")
    kv = vix.at(t) if vix else None
    if kv is not None:
        v = vix.c[kv]
        out["vix_calm"] = True if v < 20 else False if v > 25 else None
    return out


def run_insiders(events_k, base):
    """events_k = [(date, size, splits dict, {h: return})]. Median splits for debt and cheapness."""
    lev = sorted(e[2]["_lev"] for e in events_k if e[2].get("_lev") is not None)
    ey = sorted(e[2]["_ey"] for e in events_k if e[2].get("_ey") is not None)
    mlev = lev[len(lev) // 2] if lev else None
    mey = ey[len(ey) // 2] if ey else None
    for e in events_k:
        sp = e[2]
        if sp.get("_lev") is not None and mlev is not None:
            sp["low_debt"] = sp["_lev"] < mlev
        if sp.get("_ey") is not None and mey is not None:
            sp["cheap"] = sp["_ey"] > mey
    years = sorted({e[0].year for e in events_k})
    mid = years[len(years) // 2]
    out = {"events": len(events_k), "splits": {}}

    def per_date(sel, h):
        agg = {}
        for d, _, _, r in sel:
            x = r.get(h)
            if x is not None:
                a = agg.setdefault(d, [0.0, 0])
                a[0] += x
                a[1] += 1
        return [(d, s / n) for d, (s, n) in agg.items()]

    for spl in SPLITS:
        res = {}
        for h in HORIZONS:
            yes = per_date([e for e in events_k if e[2].get(spl) is True], h)
            no = per_date([e for e in events_k if e[2].get(spl) is False], h)
            if len(yes) < 30 or len(no) < 30:
                res[str(h)] = {"yes_dates": len(yes), "no_dates": len(no)}
                continue
            my, mn = statistics.mean(x for _, x in yes), statistics.mean(x for _, x in no)
            se = math.sqrt(statistics.variance([x for _, x in yes]) / len(yes)
                           + statistics.variance([x for _, x in no]) / len(no))
            halves = []
            for lo, hi in ((0, mid), (mid, 9999)):
                yy = [x for d, x in yes if lo <= d.year < hi]
                nn = [x for d, x in no if lo <= d.year < hi]
                halves.append(round(statistics.mean(yy) - statistics.mean(nn), 2) if len(yy) > 10 and len(nn) > 10 else None)
            diff = my - mn
            t = diff / se if se > 0 else None
            same = all(x is not None and (x > 0) == (diff > 0) for x in halves)
            res[str(h)] = {"yes": round(my, 2), "no": round(mn, 2), "diff": round(diff, 2),
                           "t": round(t, 2) if t is not None else None, "yes_dates": len(yes), "no_dates": len(no),
                           "halves": halves,
                           "verdict": ("STRONGER WHEN YES" if diff > 0 else "STRONGER WHEN NO")
                           if t is not None and abs(t) >= 3 and same else "NO CLEAR DIFFERENCE"}
        out["splits"][spl] = res
    return out


# ---------------------------------------------------------------- reports

def report_climate(doc):
    L = ["Market climate, %s to %s. Each state against all days: average return from the next open, in %%, "
         "and its difference (t over n / horizon)." % (doc["from"], doc["to"]), "",
         "%-18s %6s %5s | %-26s | %-26s | %s" % ("state", "days", "epis", "S&P 500 20d: state / all (t)",
                                                "S&P 500 60d", "bitcoin 20d")]
    for st in STATES:
        r = doc["states"][st]

        def cell(k):
            c = r.get(k) or {}
            if "mean" not in c:
                return "n/a"
            return "%+5.1f / %+4.1f (t %+.1f) %s" % (c["mean"], c["all"], c["t"] or 0,
                                                    {"BETTER": "UP", "WORSE": "DN"}.get(c["verdict"], ""))
        L.append("%-18s %6d %5d | %-26s | %-26s | %s" % (st, r["days"], r["episodes"], cell("spy_20"),
                                                        cell("spy_60"), cell("btc_20")))
    if doc.get("crypto_strategy"):
        L += ["", "Crypto strategy (dashboard rules) by the state on its signal day: average R (trades) in / out"]
        for st in STATES:
            c = doc["crypto_strategy"][st]
            on, off = c["on"], c["off"]
            L.append("  %-18s %s / %s" % (st, ("%+.2fR (%d)" % (on["avg_R"], on["n"])) if "avg_R" in on else "n/a",
                                          ("%+.2fR (%d)" % (off["avg_R"], off["n"])) if "avg_R" in off else "n/a"))
    L += ["", "UP / DN = |t| >= 3 and the same sign in both halves of the years.", NOTE]
    return L


def report_insiders(doc):
    L = ["Insider purchases of large stocks (%s events), split by context. Excess over the market after costs, %%."
         % "{:,}".format(doc["events"]), "",
         "%-18s | %-36s | %-36s" % ("split", "20 sessions: yes / no / diff (t)", "60 sessions")]
    for spl in SPLITS:
        r = doc["splits"][spl]
        cells = []
        for h in ("20", "60"):
            c = r.get(h, {})
            cells.append("%+5.2f / %+5.2f / %+5.2f (t %+.1f) %s" % (c["yes"], c["no"], c["diff"], c["t"] or 0,
                                                                  "*" if c["verdict"] != "NO CLEAR DIFFERENCE" else "")
                         if "yes" in c else "too few (%s / %s dates)" % (c.get("yes_dates"), c.get("no_dates")))
        L.append("%-18s | %-36s | %-36s" % (spl, cells[0], cells[1]))
    L += ["", "* = |t| >= 3 and the same sign in both halves of the years.", NOTE]
    return L


# ---------------------------------------------------------------- commands

def load_series(get, rng):
    S = {}
    for k, sym in SERIES.items():
        try:
            S[k] = Series(get(sym, rng))
        except (ly.LYError, scan.ScanError):
            S[k] = None
    if not S.get("spy"):
        raise CXError("no SPY data")
    return S


def cmd_climate(a, now):
    get = ly._getter(a, now)
    S = load_series(get, "20y")
    trades = None
    if not a.no_crypto:
        db = _load("dashboard")
        ctx = ly.load_context(lambda s: get(s, "10y"))
        series = {s: get(s, "10y") for s in ly.UNIVERSE["crypto"]}
        doc = ly.run_backtest(series, ctx, 10, ["crypto"])
        g = doc["classes"]["crypto"]
        st = ly.run_strategy(series, ctx, g["weights"], g["thresholds"], doc["out_of_sample_from"],
                             db.STOP_ATR, db.TARGET_ATR, db.MAX_HOLD, (3,))
        trades = st["max_open_3"]["trades"]
    return run_climate(S, trades), report_climate


def cmd_insiders(a, now):
    ins = _load("insiders")
    fd = _load("fundamentals")
    ua = fd.user_agent()
    today = scan.to_eastern(now).date()
    get = ly._getter(a, now)
    S = load_series(get, "20y")
    trades = ins.load_trades(2016, today, ua, a.cache)
    ev = ins.events(trades)
    m = json.loads(fd.sec_get(fd.TICKERS_URL, ua))
    cik = {v["ticker"].upper().replace("-", "."): int(v["cik_str"]) for v in m.values()}
    buys = {}
    for (sym, d), s in ev.items():
        if "any_purchase" in s:
            buys.setdefault(sym, []).append(d)
    syms = sorted(buys)
    print("Purchases on %d stocks; reading prices and SEC numbers..." % len(syms), file=sys.stderr)
    series, preps = {}, {}
    for sym in syms:
        try:
            b = get(sym, "10y")
        except (ly.LYError, scan.ScanError):
            continue
        if len(b["c"]) >= 300:
            series[sym] = b
            preps[sym] = ins.prepare(b)
    base = ins.baseline(series, preps)
    rows = []
    for sym, b in series.items():
        dv = preps[sym]["dv63"]
        qual = []
        for d in buys[sym]:
            k = next((i for i in range(len(b["d"]) - 1, -1, -1) if b["d"][i] <= d), None)
            if k is None or k < 63 or k + 61 >= len(b["c"]):
                continue
            if b["c"][k] < ins.MIN_PRICE or dv[k] is None or dv[k] < ins.LARGE_DV:
                continue
            qual.append(k)
        if not qual:
            continue                                      # no purchase while it was a large stock
        F, sp = None, []
        c = cik.get(sym)
        p = os.path.join(a.cache, "sec-%010d-%s.json.gz" % (c, today.isoformat())) if c else None
        if c:
            try:
                if p and os.path.exists(p):
                    with gzip.open(p, "rt", encoding="utf-8") as fh:
                        F = json.load(fh)
                else:
                    F = fd.extract(json.loads(fd.sec_get(fd.FACTS_URL % c, ua)))
                    os.makedirs(a.cache, exist_ok=True)
                    with gzip.open(p, "wt", encoding="utf-8") as fh:
                        json.dump(F, fh)
            except (fd.FDError, ValueError):
                F = None
        sp_path = os.path.join(a.cache, "%s-10y-1d-splits-%s.json.gz" % (ly._safe(sym), today.isoformat()))
        if os.path.exists(sp_path):
            with gzip.open(sp_path, "rt", encoding="utf-8") as fh:
                sp = fd.split_events(fh.read())
        for k in qual:
            r = {}
            for h in HORIZONS:
                x = ins.forward(b, k, h)
                bl = base.get((b["d"][k], h))
                if x is not None and bl is not None:
                    r[h] = x - bl - ins.COST["large"]
            if r:
                rows.append((b["d"][k], "large", split_values(F, b, k, sp, S), r))
    return run_insiders(rows, base), report_insiders


def main(argv=None):
    ap = argparse.ArgumentParser(description="Market climate and company context (trader-timemachine).")
    sub = ap.add_subparsers(dest="cmd")
    for name in ("climate", "insiders"):
        p = sub.add_parser(name)
        p.add_argument("--cache", default=ly.CACHE)
        p.add_argument("--now")
        p.add_argument("--write", metavar="PATH")
        p.add_argument("--json", action="store_true")
        if name == "climate":
            p.add_argument("--no-crypto", action="store_true", help="skip the crypto strategy split")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    a.offline, a.no_cache = None, False
    now = scan.parse_now(a.now)
    try:
        doc, rep = (cmd_climate if a.cmd == "climate" else cmd_insiders)(a, now)
    except (CXError, ly.LYError, scan.ScanError) as e:
        print("context.py: %s" % e, file=sys.stderr)
        return 1
    except Exception as e:      # the SEC errors live in another module
        if type(e).__name__ in ("FDError", "INError"):
            print("context.py: %s" % e, file=sys.stderr)
            return 1
        raise
    if a.write:
        d = os.path.dirname(a.write)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.write, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1, default=str)
    print(json.dumps(doc, indent=1, default=str) if a.json else "\n".join(rep(doc)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
