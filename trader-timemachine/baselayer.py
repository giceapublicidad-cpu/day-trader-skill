#!/usr/bin/env python3
"""Commodities and a base layer for money in Mexican pesos. Standard library only.

    python3 baselayer.py backtest           # Yahoo monthly ETFs + CFTC COT, ~2 minutes cold

Everything is measured in PESOS: US ETFs are converted with Yahoo's USD/MXN month-end rate, using
total-return prices (Yahoo's adjusted closes, dividends included). ETF prices already include the
cost of rolling futures (the trap of "continuous" futures prices). Monthly decisions at the
month-end close, acting on the next month; costs 0.30 % of each amount bought or sold (a Mexican
broker's commission plus the spread). Taxes are not counted.

CETES: with a Banxico SIE token in BANXICO_TOKEN (free, banxico.org.mx/SieAPIRest), cash earns the
28-day CETES yield of the first weekly auction of each month (series SF43936). Without it, an
APPROXIMATION: Banxico's overnight target rate minus 0.10 points, from the table of policy
decisions in BANXICO below (the rate at the start of each month).

Hypotheses, written down before any result:
 Commodities (GLD, SLV, USO, UNG, DBA, DBB, CPER, DBC)
  C1 trend      each ETF held only while its price is above its 10-month average, otherwise CETES:
                the equal-weight trend portfolio has a smaller worst drop and a higher Sharpe than
                holding them all, and beats CETES
  C2 momentum   each month the 3 ETFs with the best 12-month return (only if positive, otherwise
                that third in CETES) beat the equal-weight basket
  C3 gold hedge in months the S&P 500 (SPY) falls more than 5 % in dollars, gold (GLD) rises
  C4 COT        when managed money's net position (CFTC, % of open interest) is in the top tenth of
                its last 3 years, the market does worse the next month than usual; bottom tenth,
                better. Markets: gold, silver, WTI crude, natural gas, copper, corn (for DBA).
                A report (Tuesday) is known the following Friday.
 Base layer (beat CETES with a worst drop under 20 %)
  permanent     25 % CETES, 25 % SPY, 25 % IEF (US Treasuries 7-10y), 25 % GLD, monthly rebalance
  dual_momentum the best of SPY, EFA, EEM and NAFTRAC by 12-month return in pesos, if it beat CETES
                over those 12 months; otherwise CETES
  trend_4       SPY, IEF, GLD and DBC, 25 % each while above their 10-month average, else CETES
  inverse_vol   SPY, EFA, IEF, GLD and DBC weighted by 1 / their 12-month volatility in pesos
SPY and NAFTRAC held in pesos are shown for reference. t over months of the excess over CETES;
the verdict rules of techniques.py; in sample = the first two thirds of the months.
Not financial advice.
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
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("bl_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ly = _load("layers")
tq = _load("techniques")
scan = ly.scan

USD = ["SPY", "EFA", "EEM", "IEF", "TLT", "GLD", "SLV", "USO", "UNG", "DBA", "DBB", "CPER", "DBC"]
MXN_ASSETS = ["NAFTRAC.MX"]
FX = "MXN=X"
COMMOD = ["GLD", "SLV", "USO", "UNG", "DBA", "DBB", "CPER", "DBC"]
COT_MARKETS = {"GLD": "088691", "SLV": "084691", "USO": "067651", "UNG": "023651", "CPER": "085692", "DBA": "002602"}
COT_API = "https://publicreporting.cftc.gov/resource/72hh-3qpy.json"
COST = 0.0030
# Banxico overnight target rate, % a year: (first month in force, rate). Public policy decisions.
BANXICO = [("2005-12", 8.25), ("2006-01", 8.00), ("2006-02", 7.75), ("2006-03", 7.50), ("2006-04", 7.00),
           ("2007-11", 7.50), ("2008-06", 7.75), ("2008-07", 8.00), ("2008-08", 8.25), ("2009-01", 7.75),
           ("2009-02", 7.50), ("2009-03", 6.75), ("2009-04", 6.00), ("2009-05", 5.25), ("2009-06", 4.75),
           ("2009-07", 4.50), ("2013-03", 4.00), ("2013-09", 3.75), ("2013-10", 3.50), ("2014-06", 3.00),
           ("2015-12", 3.25), ("2016-02", 3.75), ("2016-07", 4.25), ("2016-09", 4.75), ("2016-11", 5.25),
           ("2016-12", 5.75), ("2017-02", 6.25), ("2017-03", 6.50), ("2017-05", 6.75), ("2017-06", 7.00),
           ("2017-12", 7.25), ("2018-02", 7.50), ("2018-06", 7.75), ("2018-11", 8.00), ("2018-12", 8.25),
           ("2019-08", 8.00), ("2019-09", 7.75), ("2019-11", 7.50), ("2019-12", 7.25), ("2020-02", 7.00),
           ("2020-03", 6.50), ("2020-04", 6.00), ("2020-05", 5.50), ("2020-06", 5.00), ("2020-08", 4.50),
           ("2020-09", 4.25), ("2021-02", 4.00), ("2021-06", 4.25), ("2021-08", 4.50), ("2021-09", 4.75),
           ("2021-11", 5.00), ("2021-12", 5.50), ("2022-02", 6.00), ("2022-03", 6.50), ("2022-05", 7.00),
           ("2022-06", 7.75), ("2022-08", 8.50), ("2022-09", 9.25), ("2022-11", 10.00), ("2022-12", 10.50),
           ("2023-02", 11.00), ("2023-03", 11.25), ("2024-03", 11.00), ("2024-08", 10.75), ("2024-09", 10.50),
           ("2024-11", 10.25), ("2024-12", 10.00), ("2025-02", 9.50), ("2025-03", 9.00), ("2025-05", 8.50),
           ("2025-06", 8.00), ("2025-08", 7.75), ("2025-09", 7.50), ("2025-11", 7.25), ("2025-12", 7.00)]
CETES_SPREAD = 0.10
SIE = "https://www.banxico.org.mx/SieAPIRest/service/v1/series/%s/datos/%s/%s"
SIE_SERIES = "SF43936"           # CETES 28 days, weekly auction yield
NOTE = ("CETES approximated by Banxico's target rate - 0.10 (the table ends Dec 2025 and is held after); pesos via "
        "Yahoo USD/MXN; total-return ETF prices; 0.30 % per trade; no taxes. Not financial advice.")


class BLError(Exception):
    pass


# ---------------------------------------------------------------- data

def monthly(text, today):
    """Yahoo monthly chart JSON -> {(y, m): adjusted close}, without the month in progress."""
    try:
        res = json.loads(text)["chart"]["result"][0]
    except (ValueError, KeyError, TypeError, IndexError):
        raise BLError("no chart")
    ts = res.get("timestamp") or []
    adj = ((res.get("indicators") or {}).get("adjclose") or [{}])[0].get("adjclose") \
        or res["indicators"]["quote"][0]["close"]
    off = int((res.get("meta") or {}).get("gmtoffset") or 0)
    out = {}
    for t, v in zip(ts, adj):
        d = (datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=int(t) + off + 43200)).date()
        if v is None or (d.year, d.month) == (today.year, today.month):
            continue
        out[(d.year, d.month)] = float(v)
    return out


def load_prices(cache, today, say=None):
    out = {}
    for sym in USD + MXN_ASSETS + [FX]:
        p = os.path.join(cache, "%s-max-1mo-%s.json.gz" % (ly._safe(sym), today.isoformat()))
        if os.path.exists(p):
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                text = fh.read()
        else:
            text = scan.yahoo_get(ly.chart_path(sym, "max").replace("interval=1d", "interval=1mo") +
                                  "&events=div%2Csplit")
            os.makedirs(cache, exist_ok=True)
            with gzip.open(p, "wt", encoding="utf-8") as fh:
                fh.write(text)
        out[sym] = monthly(text, today)
        if say:
            say("  %s: %d months" % (sym, len(out[sym])))
    return out


def load_cot(cache, today):
    """{ETF: [(known date, managed money net / open interest)]} from CFTC's public API."""
    p = os.path.join(cache, "cot-%s.json.gz" % today.isoformat()[:7])
    if os.path.exists(p):
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            raw = json.load(fh)
    else:
        raw = {}
        for etf, code in COT_MARKETS.items():
            q = {"$select": "report_date_as_yyyy_mm_dd,open_interest_all,m_money_positions_long_all,"
                            "m_money_positions_short_all",
                 "$where": "cftc_contract_market_code='%s'" % code, "$order": "report_date_as_yyyy_mm_dd",
                 "$limit": "5000"}
            try:
                with urllib.request.urlopen(COT_API + "?" + urllib.parse.urlencode(q), timeout=90) as r:
                    rows = json.loads(r.read().decode("utf-8"))
            except (urllib.error.URLError, OSError, ValueError) as e:
                raise BLError("CFTC: %s" % e)
            raw[etf] = [[x["report_date_as_yyyy_mm_dd"][:10], float(x["open_interest_all"]),
                         float(x["m_money_positions_long_all"]), float(x["m_money_positions_short_all"])]
                        for x in rows if x.get("open_interest_all") and x.get("m_money_positions_long_all")]
        os.makedirs(cache, exist_ok=True)
        with gzip.open(p, "wt", encoding="utf-8") as fh:
            json.dump(raw, fh)
    out = {}
    for etf, rows in raw.items():
        seen = {}
        for d, oi, lo, sh in rows:
            if oi > 0:
                seen[d] = (lo - sh) / oi
        out[etf] = [(datetime.date.fromisoformat(d) + datetime.timedelta(days=3), v) for d, v in sorted(seen.items())]
    return out


# ---------------------------------------------------------------- series

def cetes_monthly(keys, real=None):
    """{(y, m): CETES return for that month}. real = {(y, m): % a year} from Banxico (load_cetes)
    wins; otherwise the BANXICO table minus CETES_SPREAD (rate at the start of the month)."""
    table = [(tuple(int(x) for x in k.split("-")), r) for k, r in BANXICO]
    last = max(real) if real else None
    out = {}
    for key in keys:
        if real and key in real:
            out[key] = real[key] / 100.0 / 12.0
            continue
        if real and key > last:                          # this month's first auction is not out yet
            out[key] = real[last] / 100.0 / 12.0
            continue
        rate = None
        for k, r in table:
            if k <= key:
                rate = r
        if rate is not None:
            out[key] = (rate - CETES_SPREAD) / 100.0 / 12.0
    return out


def parse_sie(text):
    """Banxico SIE JSON -> {(y, m): yield of the month's FIRST weekly auction, % a year}: the rate a
    28-day CETES bought at the start of the month earns."""
    try:
        rows = json.loads(text)["bmx"]["series"][0]["datos"]
    except (ValueError, KeyError, TypeError, IndexError):
        raise BLError("Banxico: unexpected answer")
    out = {}
    for r in rows:
        try:
            d, m, y = (int(x) for x in r["fecha"].split("/"))
            v = float(r["dato"].replace(",", ""))
        except (KeyError, ValueError, AttributeError):
            continue                                     # "N/E" (no auction)
        key = (y, m)
        if key not in out or d < out[key][0]:
            out[key] = (d, v)
    return {k: v for k, (_, v) in out.items()}


def load_cetes(cache, today, token=None):
    """CETES 28 days from Banxico's SIE API (series SF43936), cached for the day; None without a token
    (BANXICO_TOKEN) or when Banxico fails, and the table approximation is used instead."""
    token = token if token is not None else os.environ.get("BANXICO_TOKEN", "").strip()
    if not token:
        return None
    p = os.path.join(cache, "banxico-SF43936-%s.json" % today.isoformat())
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            text = fh.read()
    else:
        req = urllib.request.Request(SIE % (SIE_SERIES, "2005-01-01", today.isoformat()),
                                     headers={"Bmx-Token": token, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                text = r.read().decode("utf-8")
        except (urllib.error.URLError, OSError) as e:
            print("baselayer.py: Banxico failed (%s); CETES approximated." % e, file=sys.stderr)
            return None
        os.makedirs(cache, exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)
    try:
        return parse_sie(text)
    except BLError as e:
        print("baselayer.py: %s; CETES approximated." % e, file=sys.stderr)
        return None


def returns(px):
    """{(y, m): close} -> {(y, m): return over that month} for consecutive months."""
    ks = sorted(px)
    out = {}
    for a, b in zip(ks, ks[1:]):
        if (a[0] * 12 + a[1]) + 1 == b[0] * 12 + b[1]:
            out[b] = px[b] / px[a] - 1
    return out


def in_pesos(px, fx):
    return {k: v * fx[k] for k, v in px.items() if k in fx}


def nxt(key):
    return (key[0] + key[1] // 12, key[1] % 12 + 1)


def sma_above(px, key, n=10):
    ks = [k for k in sorted(px) if k <= key][-n:]
    if len(ks) < n or ks[-1] != key:
        return None
    return px[key] > sum(px[k] for k in ks) / n


def trailing(px, key, n=12):
    back = key
    for _ in range(n):
        back = (back[0] - 1, 12) if back[1] == 1 else (back[0], back[1] - 1)
    if key not in px or back not in px:
        return None
    return px[key] / px[back] - 1


# ---------------------------------------------------------------- portfolios

def simulate(decide, rets, cetes, keys, record=None):
    """decide(key) -> {asset or "CETES": weight} at the close of `key` (None = skip). Returns
    [(month, return net of costs)] for the month after each decision. record: a dict that receives
    {key: weights} (lookahead.py compares them with a run on data cut at that month)."""
    out, held = [], {}
    for key in keys:
        w = decide(key)
        if record is not None and w is not None:
            record[key] = w
        k2 = nxt(key)
        if w is None or k2 not in cetes:
            continue
        if any(a != "CETES" and k2 not in rets[a] for a in w):
            continue
        turnover = sum(abs(w.get(a, 0) - held.get(a, 0)) for a in set(w) | set(held) if a != "CETES")
        r = sum(wt * (cetes[k2] if a == "CETES" else rets[a][k2]) for a, wt in w.items())
        out.append((k2, r - turnover * COST))
        held = {a: wt * (1 + (cetes[k2] if a == "CETES" else rets[a][k2])) / (1 + r) for a, wt in w.items()}
    return out


def stats(series, cetes):
    """[(month, r)] -> yearly return, volatility, worst drop, Sharpe over CETES, t, worst 12 months..."""
    if len(series) < 24:
        return {"months": len(series)}
    eq, peak, dd, path = 1.0, 1.0, 0.0, []
    for _, r in series:
        eq *= 1 + r
        peak = max(peak, eq)
        dd = min(dd, eq / peak - 1)
        path.append(eq)
    ex = [r - cetes[k] for k, r in series]
    sd = statistics.stdev(ex)
    t = statistics.mean(ex) / (sd / math.sqrt(len(ex))) if sd > 0 else None
    c_eq, c_path = 1.0, []
    for k, _ in series:
        c_eq *= 1 + cetes[k]
        c_path.append(c_eq)
    r12 = [path[i] / path[i - 12] - 1 for i in range(12, len(path))]
    beat = [path[i] / path[i - 12] > c_path[i] / c_path[i - 12] for i in range(12, len(path))]
    yrs = len(series) / 12.0
    return {"months": len(series), "from": "%d-%02d" % series[0][0], "to": "%d-%02d" % series[-1][0],
            "yearly_pct": round((eq ** (1 / yrs) - 1) * 100, 2),
            "vol_pct": round(statistics.pstdev([r for _, r in series]) * math.sqrt(12) * 100, 2),
            "worst_drop_pct": round(dd * 100, 2),
            "sharpe": round(statistics.mean(ex) / sd * math.sqrt(12), 2) if sd > 0 else None,
            "excess_pct_month": round(statistics.mean(ex) * 100, 3), "t": round(t, 2) if t is not None else None,
            "worst_12m_pct": round(min(r12) * 100, 2) if r12 else None,
            "beat_cetes_12m": round(sum(beat) / float(len(beat)), 3) if beat else None}


def judged(series, cetes):
    s = stats(series, cetes)
    if "t" not in s:
        return s
    cut = int(len(series) * 2 / 3)
    s["in"] = stats(series[:cut], cetes)
    s["oos"] = stats(series[cut:], cetes)
    ys = {}
    for y in sorted({k[0] for k, _ in series}):
        ex = [(r - cetes[k]) * 100 for k, r in series if k[0] == y]
        if len(ex) >= 6:
            ys[str(y)] = round(sum(ex), 2)
    s["by_year_excess"] = ys
    halves = [{"mean": s["in"].get("excess_pct_month")}, {"mean": s["oos"].get("excess_pct_month")}]
    s["verdict"] = tq.verdict(1, {"mean": s["excess_pct_month"], "t": s["t"], "dates": s["months"]}, halves,
                              list(ys.values()))
    return s


def study(px, cot, real_cetes=None, decisions=None):
    fx = px[FX]
    usd = {a: px[a] for a in USD}
    mxn = {a: in_pesos(px[a], fx) for a in USD}
    mxn.update({a: px[a] for a in MXN_ASSETS})
    rets = {a: returns(v) for a, v in mxn.items()}
    keys = sorted(set().union(*[set(v) for v in mxn.values()]))
    cetes = cetes_monthly(sorted(set(keys) | {nxt(k) for k in keys}), real_cetes)
    doc = {"commodities": {}, "base": {}, "reference": {}}

    # C1, C2: commodity trend and momentum
    def ew(key, assets):
        live = [a for a in assets if key in usd[a] and nxt(key) in rets[a] and trailing(usd[a], key) is not None]
        return {a: 1.0 / len(live) for a in live} if len(live) >= 4 else None

    def trend_all(key):
        base = ew(key, COMMOD)
        if base is None:
            return None
        w = {}
        for a, wt in base.items():
            k = "CETES" if not sma_above(usd[a], key) else a
            w[k] = w.get(k, 0) + wt
        return w

    def momentum(key):
        base = ew(key, COMMOD)
        if base is None:
            return None
        ranked = sorted(((trailing(usd[a], key), a) for a in base), reverse=True)[:3]
        w = {}
        for r, a in ranked:
            k = a if r > 0 else "CETES"
            w[k] = w.get(k, 0) + 1.0 / 3
        return w
    hold = simulate(lambda k: ew(k, COMMOD), rets, cetes, keys)
    tr = simulate(trend_all, rets, cetes, keys)
    mo = simulate(momentum, rets, cetes, keys)
    common = sorted(set(k for k, _ in hold) & set(k for k, _ in tr) & set(k for k, _ in mo))
    pick = lambda s: [(k, r) for k, r in s if k in set(common)]
    doc["commodities"]["basket_hold"] = judged(pick(hold), cetes)
    doc["commodities"]["basket_trend"] = judged(pick(tr), cetes)
    doc["commodities"]["top3_momentum"] = judged(pick(mo), cetes)
    for name, s in (("trend_minus_hold", tr), ("momentum_minus_hold", mo)):
        h = dict(pick(hold))
        d = [(k, r - h[k] + cetes[k]) for k, r in pick(s)]                # judged as an excess over the basket
        doc["commodities"][name] = judged(d, cetes)
    per = {}
    for a in COMMOD:
        h = simulate(lambda k, a=a: {a: 1.0} if trailing(usd[a], k) is not None else None, rets, cetes, keys)
        t = simulate(lambda k, a=a: ({a: 1.0} if sma_above(usd[a], k) else {"CETES": 1.0})
                     if trailing(usd[a], k) is not None else None, rets, cetes, keys)
        per[a] = {"hold": stats(h, cetes), "trend": stats(t, cetes)}
    doc["commodities"]["each"] = per

    # C3: gold in bad months for the S&P 500 (dollars and pesos)
    spy_r, gld_r = returns(usd["SPY"]), returns(usd["GLD"])
    bad = [k for k in spy_r if spy_r[k] < -0.05 and k in gld_r]
    g_usd = [gld_r[k] * 100 for k in bad]
    g_mxn = [rets["GLD"][k] * 100 for k in bad if k in rets["GLD"]]
    s_mxn = [rets["SPY"][k] * 100 for k in bad if k in rets["SPY"]]
    tt = lambda xs: round(statistics.mean(xs) / (statistics.stdev(xs) / math.sqrt(len(xs))), 2) if len(xs) > 2 else None
    doc["commodities"]["gold_in_bad_months"] = {
        "months": len(bad), "gold_usd_mean": round(statistics.mean(g_usd), 2), "gold_usd_t": tt(g_usd),
        "gold_usd_up": round(sum(1 for x in g_usd if x > 0) / float(len(g_usd)), 3),
        "gold_mxn_mean": round(statistics.mean(g_mxn), 2), "spy_mxn_mean": round(statistics.mean(s_mxn), 2),
        "spy_usd_mean": round(statistics.mean(spy_r[k] * 100 for k in bad), 2)}

    # C4: COT extremes
    obs = {"long": [], "short": [], "n_long_episodes": 0, "n_short_episodes": 0}
    for etf, rows in (cot or {}).items():
        r_usd = returns(usd[etf])
        if not r_usd:
            continue
        mean_r = statistics.mean(r_usd.values())
        prev = None
        for key in sorted(usd[etf]):
            end = datetime.date(*nxt(key), 1) - datetime.timedelta(days=1)
            known = [v for d, v in rows if d <= end]
            hist = [v for d, v in rows if end - datetime.timedelta(days=3 * 365) < d <= end]
            k2 = nxt(key)
            if len(hist) < 104 or k2 not in r_usd:
                prev = None
                continue
            pct = sum(1 for v in hist if v <= known[-1]) / float(len(hist))
            state = "long" if pct >= 0.9 else "short" if pct <= 0.1 else None
            if state:
                obs[state].append((r_usd[k2] - mean_r) * 100)
                if state != prev:
                    obs["n_%s_episodes" % state] += 1
            prev = state
    doc["commodities"]["cot"] = {
        s: {"months": len(obs[s]), "episodes": obs["n_%s_episodes" % s],
            "mean_vs_usual_pct": round(statistics.mean(obs[s]), 2) if obs[s] else None,
            "t": tt(obs[s])} for s in ("long", "short")}

    # base layer
    live = {"now": False}

    def need(key, assets, n=12):
        """Enough history at `key`, and (in the backtest) the next month's return to score it."""
        return all(trailing(mxn[a], key, n) is not None and (live["now"] or nxt(key) in rets[a]) for a in assets)

    def permanent(key):
        return {"CETES": 0.25, "SPY": 0.25, "IEF": 0.25, "GLD": 0.25} if need(key, ["SPY", "IEF", "GLD"]) else None

    def dual(key):
        cands = ["SPY", "EFA", "EEM", "NAFTRAC.MX"]
        if not need(key, cands):
            return None
        c12 = 1.0
        back = key
        for _ in range(12):
            if back in cetes:
                c12 *= 1 + cetes[back]
            back = (back[0] - 1, 12) if back[1] == 1 else (back[0], back[1] - 1)
        best = max(cands, key=lambda a: trailing(mxn[a], key))
        return {best: 1.0} if trailing(mxn[best], key) > c12 - 1 else {"CETES": 1.0}

    def trend4(key):
        assets = ["SPY", "IEF", "GLD", "DBC"]
        if not need(key, assets):
            return None
        w = {}
        for a in assets:
            k = a if sma_above(usd[a], key) else "CETES"
            w[k] = w.get(k, 0) + 0.25
        return w

    def invvol(key):
        assets = ["SPY", "EFA", "IEF", "GLD", "DBC"]
        if not need(key, assets):
            return None
        iv = {}
        for a in assets:
            rs = [rets[a][k] for k in sorted(rets[a]) if k <= key][-12:]
            iv[a] = 1.0 / max(statistics.pstdev(rs), 1e-4)
        s = sum(iv.values())
        return {a: v / s for a, v in iv.items()}
    rec = decisions if decisions is not None else {}
    for name in ("dual_momentum", "trend_4"):
        rec.setdefault(name, {})
    runs = {"permanent": simulate(permanent, rets, cetes, keys),
            "dual_momentum": simulate(dual, rets, cetes, keys, rec["dual_momentum"]),
            "trend_4": simulate(trend4, rets, cetes, keys, rec["trend_4"]), "inverse_vol": simulate(invvol, rets, cetes, keys),
            "spy_pesos": simulate(lambda k: {"SPY": 1.0} if need(k, ["SPY"]) else None, rets, cetes, keys),
            "naftrac": simulate(lambda k: {"NAFTRAC.MX": 1.0} if need(k, ["NAFTRAC.MX"]) else None, rets, cetes, keys)}
    common = set.intersection(*[set(k for k, _ in s) for s in runs.values()])
    for name, s in runs.items():
        (doc["reference"] if name in ("spy_pesos", "naftrac") else doc["base"])[name] = \
            judged([(k, r) for k, r in s if k in common], cetes)
    cs = [(k, cetes[k]) for k in sorted(common)]
    doc["cetes"] = stats(cs, cetes)
    last = max(k for k in keys if all(k in mxn[a] for a in ("SPY", "EFA", "EEM", "IEF", "GLD", "DBC", "NAFTRAC.MX")))
    live["now"] = True                                     # today's decision: no next month to score yet
    doc["now"] = {"month": "%d-%02d" % nxt(last), "dual_momentum": dual(last), "trend_4": trend4(last),
                  "commodity_trend": {a: bool(sma_above(usd[a], last)) for a in COMMOD if sma_above(usd[a], last) is not None}}
    live["now"] = False
    doc["now"]["data_through"] = "%d-%02d" % last
    doc["now"]["assets"] = {a: {"above_10m": sma_above(usd[a] if a in usd else mxn[a], last),
                                "r12_mxn_pct": round(trailing(mxn[a], last) * 100, 1)
                                if trailing(mxn[a], last) is not None else None}
                            for a in ("SPY", "EFA", "EEM", "NAFTRAC.MX", "IEF", "GLD", "DBC")}
    c12, back = 1.0, last
    for _ in range(12):
        c12 *= 1 + cetes.get(back, 0.0)
        back = (back[0] - 1, 12) if back[1] == 1 else (back[0], back[1] - 1)
    doc["now"]["cetes_12m_pct"] = round((c12 - 1) * 100, 1)
    doc["now"]["cetes_rate_pct"] = round(cetes.get(nxt(last), 0.0) * 1200, 2)

    def growth(s):
        eq, out = 1.0, []
        for k, r in s:
            eq *= 1 + r
            out.append(["%d-%02d" % k, round(eq, 4)])
        return out
    doc["curves"] = {name: growth([(k, r) for k, r in s if k in common]) for name, s in runs.items()}
    doc["curves"]["cetes"] = growth(cs)
    doc["cetes_source"] = "banxico" if real_cetes else "approximation"
    doc.update({"created_by": "trader-timemachine/baselayer", "cost_pct": COST * 100,
                "note": NOTE if not real_cetes else NOTE.replace(
                    "CETES approximated by Banxico's target rate - 0.10 (the table ends Dec 2025 and is held after)",
                    "CETES 28 days from Banxico (SIE SF43936, first auction of each month)")})
    return doc


def report(doc):
    def row(name, s):
        if "yearly_pct" not in s:
            return "%-20s too few months" % name
        return "%-20s %6.2f%% %6.2f%% %7.2f%% %6s %+7.3f (%+5.1f) %7.2f%% %5.0f%% | %+7.3f | %+7.3f | %s" % (
            name, s["yearly_pct"], s["vol_pct"], s["worst_drop_pct"], s["sharpe"], s["excess_pct_month"], s["t"] or 0,
            s["worst_12m_pct"] or 0, (s["beat_cetes_12m"] or 0) * 100,
            s.get("in", {}).get("excess_pct_month", 0) or 0, s.get("oos", {}).get("excess_pct_month", 0) or 0,
            s.get("verdict", ""))
    head = "%-20s %7s %7s %8s %6s %16s %8s %6s | %-7s | %-7s | %s" % (
        "", "a year", "vol", "worst", "Sharpe", "excess/mo (t)", "worst12m", ">CETES", "in", "out", "verdict")
    c = doc["cetes"]
    L = ["Base layer and commodities, in PESOS, monthly, after 0.30 % per trade. Excess = over CETES.",
         "CETES (%s): %.2f %% a year, %s to %s." % ("Banxico" if doc.get("cetes_source") == "banxico" else "approx.", c["yearly_pct"], c["from"], c["to"]), "",
         "== Base layer", head]
    L += [row(k, v) for k, v in doc["base"].items()] + [row(k, v) for k, v in doc["reference"].items()]
    L += ["", "== Commodities (equal weight of %s)" % ", ".join(COMMOD), head]
    for k in ("basket_hold", "basket_trend", "top3_momentum", "trend_minus_hold", "momentum_minus_hold"):
        L.append(row(k, doc["commodities"][k]))
    L += ["", "Each commodity ETF: hold vs 10-month trend (a year / worst drop / Sharpe):"]
    for a, s in doc["commodities"]["each"].items():
        h, t = s["hold"], s["trend"]
        if "yearly_pct" in h:
            L.append("  %-5s hold %6.2f%% %7.2f%% %5s | trend %6.2f%% %7.2f%% %5s   (from %s)" % (
                a, h["yearly_pct"], h["worst_drop_pct"], h["sharpe"], t["yearly_pct"], t["worst_drop_pct"], t["sharpe"],
                h["from"]))
    g = doc["commodities"]["gold_in_bad_months"]
    L += ["", "Gold when the S&P 500 fell more than 5 %% in a month (%d months): gold %+.2f %% in dollars (t %s, up in "
          "%.0f %% of them), %+.2f %% in pesos; the S&P 500 itself %+.2f %% in dollars, %+.2f %% in pesos." % (
              g["months"], g["gold_usd_mean"], g["gold_usd_t"], g["gold_usd_up"] * 100, g["gold_mxn_mean"],
              g["spy_usd_mean"], g["spy_mxn_mean"])]
    ct = doc["commodities"]["cot"]
    L.append("COT, managed money in the top tenth of 3 years: next month %s %% vs usual (t %s, %d months, %d episodes); "
             "bottom tenth: %s %% (t %s, %d months, %d episodes)." % (
                 ct["long"]["mean_vs_usual_pct"], ct["long"]["t"], ct["long"]["months"], ct["long"]["episodes"],
                 ct["short"]["mean_vs_usual_pct"], ct["short"]["t"], ct["short"]["months"], ct["short"]["episodes"]))
    n = doc["now"]
    L += ["", "For %s: dual momentum -> %s; trend_4 -> %s; commodities above their 10-month average: %s." % (
        n["month"], n["dual_momentum"], n["trend_4"], ", ".join(a for a, v in n["commodity_trend"].items() if v) or "none"),
          doc["note"]]
    return L


def main(argv=None):
    ap = argparse.ArgumentParser(description="Commodities and a base layer in pesos (trader-timemachine).")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("backtest")
    p.add_argument("--cache", default=ly.CACHE)
    p.add_argument("--no-cot", action="store_true")
    p.add_argument("--write", metavar="PATH")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    today = scan.to_eastern(scan.parse_now(None)).date()
    say = (lambda m: print(m, file=sys.stderr)) if not a.json else None
    try:
        px = load_prices(a.cache, today, say)
        cot = None if a.no_cot else load_cot(a.cache, today)
        doc = study(px, cot, load_cetes(a.cache, today))
    except (BLError, ly.LYError, scan.ScanError) as e:
        print("baselayer.py: %s" % e, file=sys.stderr)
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
