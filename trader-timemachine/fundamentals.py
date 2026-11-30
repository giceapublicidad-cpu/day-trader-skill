#!/usr/bin/env python3
"""Monthly stock factors from the companies' own numbers (SEC EDGAR), point in time.
Standard library only. Phase 2 of factors.py.

    SEC_USER_AGENT="Your Name you@example.com" python3 fundamentals.py backtest
    python3 fundamentals.py backtest --pool 600 --top 400

The SEC asks every automated client to identify itself with a name and an email in the
User-Agent header (its fair access policy). The tool refuses to call SEC without one: set
SEC_USER_AGENT, or `sec_user_agent` in trader/config.json. It never writes it anywhere else.
Requests are kept under 8 a second.

Point in time. Every number is taken from the XBRL facts of the company's 10-Q and 10-K filings
and used only from the day it was FILED. Quarterly values come from 3-month facts; a fourth
quarter is the year minus the first nine months. Trailing twelve months (TTM) = the last four
consecutive quarters filed by that date. Yahoo's prices are split-adjusted; they are turned back
into the price of the day with Yahoo's split events, so price times the shares then outstanding
is the market value of that day.

Factors, each signed so that, by the research, higher should be better:
  gross_profitability   gross profit TTM / total assets
  roe                   net income TTM / equity (positive equity only)
  revenue_growth        revenue TTM / revenue TTM a year earlier - 1
  earnings_surprise     standardized unexpected earnings: this quarter's diluted EPS minus the same
                        quarter a year before, over the spread of those changes in the past 8
                        quarters; only for 90 days after the filing (the post-earnings drift)
  earnings_yield        net income TTM / market value
  fcf_yield             (operating cash flow - capital spending) TTM / market value
  low_leverage          minus total liabilities / total assets
  low_accruals          minus (net income - operating cash flow) TTM / total assets
  low_asset_growth      minus the growth of total assets over a year
plus the price factors of factors.py for comparison. The test is the same as factors.py: each
month the --top most traded of the pool at that date; monthly rank IC with next month's return;
weights from the first two thirds (t >= 2 only); the top fifth by score out of sample against SPY.
A missing value counts as the middle rank in the score. Not financial advice.
"""

import argparse
import concurrent.futures
import datetime
import gzip
import importlib.util
import json
import os
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("fd_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ly = _load("layers")
fx = _load("factors")
scan = ly.scan

FUND = ["gross_profitability", "roe", "revenue_growth", "earnings_surprise", "earnings_yield", "fcf_yield",
        "low_leverage", "low_accruals", "low_asset_growth"]
PRICE = ["momentum_12_1", "reversal_1m", "low_vol"]
ALL = FUND + PRICE
FACTOR_ES = {"gross_profitability": "Rentabilidad bruta (beneficio bruto / activos)", "roe": "ROE",
             "revenue_growth": "Crecimiento de ventas (anual)", "earnings_surprise": "Sorpresa en resultados",
             "earnings_yield": "Beneficio / valor en bolsa", "fcf_yield": "Flujo de caja libre / valor en bolsa",
             "low_leverage": "Deuda baja", "low_accruals": "Calidad contable (beneficio respaldado por caja)",
             "low_asset_growth": "Crecimiento prudente de activos", "momentum_12_1": "Momentum 12 meses",
             "reversal_1m": "Reversión del último mes", "low_vol": "Baja volatilidad"}
CONCEPTS = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax"],
    "gross_profit": ["GrossProfit"],
    "net_income": ["NetIncomeLoss"],
    "ocf": ["NetCashProvidedByUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment"],
    "eps": ["EarningsPerShareDiluted"],
    "assets": ["Assets"],
    "liabilities": ["Liabilities"],
    "equity": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
}
FLOWS = ["revenue", "gross_profit", "net_income", "ocf", "capex", "eps"]
INSTANTS = ["assets", "liabilities", "equity"]
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK%010d.json"
NOTE = ("Point-in-time SEC numbers on stocks that still trade today (survivorship bias), free unofficial prices. "
        "Not financial advice.")


class FDError(Exception):
    pass


# ---------------------------------------------------------------- SEC access

def user_agent(config="trader/config.json"):
    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    if not ua and os.path.exists(config):
        try:
            with open(config, encoding="utf-8") as fh:
                ua = (json.load(fh).get("sec_user_agent") or "").strip()
        except (OSError, ValueError):
            ua = ""
    if not ua or "@" not in ua:
        raise FDError("SEC asks for a name and an email: set SEC_USER_AGENT=\"Name you@example.com\"")
    return ua


class Throttle(object):
    """At most `rate` calls a second across threads."""

    def __init__(self, rate=8.0):
        self.gap, self.lock, self.last = 1.0 / rate, threading.Lock(), 0.0

    def wait(self):
        with self.lock:
            now = time.time()
            sleep = self.last + self.gap - now
            if sleep > 0:
                time.sleep(sleep)
            self.last = max(now, self.last + self.gap)


THROTTLE = Throttle()


def sec_get(url, ua):
    for attempt in range(3):
        THROTTLE.wait()
        req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Encoding": "gzip"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return raw.decode("utf-8")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise FDError("SEC has no XBRL facts at %s" % url.rsplit("/", 1)[-1])
            if e.code in (429, 503) and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            raise FDError("SEC answered HTTP %d" % e.code)
        except (urllib.error.URLError, OSError) as e:
            if attempt < 2:
                time.sleep(1)
                continue
            raise FDError("could not reach SEC: %s" % getattr(e, "reason", e))
    raise FDError("SEC kept refusing")


def _d(s):
    return datetime.date(int(s[:4]), int(s[5:7]), int(s[8:10]))


# ---------------------------------------------------------------- facts -> point-in-time series

def extract(doc):
    """companyfacts JSON -> compact {"flows": {name: [[end, val, filed], ...] quarterly},
    "instants": {name: [[end, val, filed]]}, "shares": [[end, val, filed]]} (ISO dates)."""
    g = (doc.get("facts") or {}).get("us-gaap") or {}
    out = {"flows": {}, "instants": {}, "shares": []}
    for name, concepts in CONCEPTS.items():
        unit = "USD/shares" if name == "eps" else "USD"
        merged = {}
        for concept in concepts:
            facts = ((g.get(concept) or {}).get("units") or {}).get(unit) or []
            series = quarterly(facts) if name in FLOWS else instants(facts)
            for end, val, filed in series:
                merged.setdefault(end, (val, filed))          # the first concept in the list wins
        out["flows" if name in FLOWS else "instants"][name] = [[e.isoformat(), v, f.isoformat()]
                                                               for e, (v, f) in sorted(merged.items())]
    dei = (doc.get("facts") or {}).get("dei") or {}
    sh = ((dei.get("EntityCommonStockSharesOutstanding") or {}).get("units") or {}).get("shares") or []
    out["shares"] = [[e.isoformat(), v, f.isoformat()] for e, v, f in instants(sh)]
    return out


def instants(facts):
    """Point facts -> [(end, val, first filed)]."""
    best = {}
    for f in facts:
        if "end" not in f or "filed" not in f or f.get("val") is None:
            continue
        e, fd = _d(f["end"]), _d(f["filed"])
        if e not in best or fd < best[e][1]:
            best[e] = (f["val"], fd)
    return [(e, v, fd) for e, (v, fd) in sorted(best.items())]


def quarterly(facts):
    """Duration facts -> [(quarter end, value, first filed)]. Direct 3-month facts first; the rest
    from year-to-date figures of the same fiscal year (6 months minus 3, 9 minus 6, 12 minus 9),
    which is how cash flow statements are reported. A derived quarter is known when BOTH figures
    are filed."""
    span = {}                                          # (start, end) -> (months, val, first filed)
    for f in facts:
        if "start" not in f or "end" not in f or "filed" not in f or f.get("val") is None:
            continue
        s, e, fd = _d(f["start"]), _d(f["end"]), _d(f["filed"])
        days = (e - s).days
        months = 3 if 80 <= days <= 100 else 6 if 170 <= days <= 195 else 9 if 260 <= days <= 285 \
            else 12 if 350 <= days <= 380 else None
        if months is None:
            continue
        if (s, e) not in span or fd < span[(s, e)][2]:
            span[(s, e)] = (months, f["val"], fd)
    by_end = {}
    for (s, e), (m, v, fd) in span.items():
        if m == 3 and (e not in by_end or fd < by_end[e][1]):
            by_end[e] = (v, fd)
    starts = {}
    for (s, e), (m, v, fd) in span.items():
        starts.setdefault(s, []).append((m, e, v, fd))
    for s, pts in starts.items():
        cum = {m: (e, v, fd) for m, e, v, fd in pts}
        for m in (6, 9, 12):
            if m in cum and m - 3 in cum:
                e, v, fd = cum[m]
                pe, pv, pfd = cum[m - 3]
                if e not in by_end and 75 <= (e - pe).days <= 105:
                    by_end[e] = (v - pv, max(fd, pfd))
    return [(e, v, fd) for e, (v, fd) in sorted(by_end.items())]


def known(series, t):
    """The rows of [end, val, filed] filed on or before t, by end."""
    return [(e, v) for e, v, f in series if f <= t]


def ttm(rows, max_age=200, t=None, offset=0):
    """Sum of 4 consecutive quarters. offset=0: the latest; offset=4: the four before those.
    rows = [(end, val)] sorted. None when there is a gap or the data is stale."""
    if len(rows) < 4 + offset:
        return None
    last = len(rows) - 1 - offset
    sel = rows[last - 3:last + 1]
    for a, b in zip(sel, sel[1:]):
        if not 70 <= (b[0] - a[0]).days <= 110:
            return None
    if t is not None and offset == 0 and (t - sel[-1][0]).days > max_age:
        return None
    return sum(v for _, v in sel)


def latest(rows, t, max_age=200):
    return rows[-1][1] if rows and (t - rows[-1][0]).days <= max_age else None


def year_before(rows, t, max_age=200):
    if not rows or (t - rows[-1][0]).days > max_age:
        return None
    target = rows[-1][0] - datetime.timedelta(days=365)
    near = [(abs((e - target).days), v) for e, v in rows if abs((e - target).days) <= 45]
    return min(near)[1] if near else None


def surprise(eps_rows, eps_filed, t):
    """Standardized unexpected earnings for the latest quarter filed within 90 days of t."""
    if len(eps_rows) < 12:
        return None
    end = eps_rows[-1][0]
    filed = eps_filed.get(end)
    if filed is None or (t - filed).days > 90:
        return None
    vals = [v for _, v in eps_rows]
    ch = [vals[k] - vals[k - 4] for k in range(4, len(vals))]
    past = ch[-9:-1]
    if len(past) < 4:
        return None
    sd = statistics.pstdev(past)
    return ch[-1] / sd if sd > 0 else None


def fundamentals_at(F, t, mcap):
    """The 9 fundamental factors as of date t (None when not known)."""
    k = {n: [(_d(e), v) for e, v, f in F["flows"][n] if _d(f) <= t] for n in FLOWS}
    i = {n: [(_d(e), v) for e, v, f in F["instants"][n] if _d(f) <= t] for n in INSTANTS}
    rev, rev1 = ttm(k["revenue"], t=t), ttm(k["revenue"], offset=4)
    gp, ni, ocf, cap = ttm(k["gross_profit"], t=t), ttm(k["net_income"], t=t), ttm(k["ocf"], t=t), ttm(k["capex"], t=t)
    assets, liab, eq = latest(i["assets"], t), latest(i["liabilities"], t), latest(i["equity"], t)
    if liab is None and assets and eq is not None:
        liab = assets - eq                                 # some filers never tag total liabilities
    a1 = year_before(i["assets"], t)
    eps_filed = {_d(e): _d(f) for e, v, f in F["flows"]["eps"]}
    out = dict.fromkeys(FUND)
    if gp is not None and assets:
        out["gross_profitability"] = gp / assets
    if ni is not None and eq and eq > 0:
        out["roe"] = ni / eq
    if rev and rev1 and rev1 > 0:
        out["revenue_growth"] = rev / rev1 - 1
    out["earnings_surprise"] = surprise(k["eps"], eps_filed, t)
    if mcap and mcap > 0:
        if ni is not None:
            out["earnings_yield"] = ni / mcap
        if ocf is not None and cap is not None:
            out["fcf_yield"] = (ocf - cap) / mcap
    if liab is not None and assets:
        out["low_leverage"] = -liab / assets
    if ni is not None and ocf is not None and assets:
        out["low_accruals"] = -(ni - ocf) / assets
    if assets and a1:
        out["low_asset_growth"] = -(assets / a1 - 1)
    return out


def shares_at(F, t):
    rows = [(_d(e), v) for e, v, f in F["shares"] if _d(f) <= t]
    return rows[-1][1] if rows and (t - rows[-1][0]).days <= 200 else None


# ---------------------------------------------------------------- prices with splits

def split_events(text):
    """Yahoo chart JSON -> [(date, ratio)] where ratio = numerator / denominator (4-for-1 = 4)."""
    try:
        res = json.loads(text)["chart"]["result"][0]
    except (ValueError, KeyError, TypeError, IndexError):
        return []
    ev = ((res.get("events") or {}).get("splits") or {})
    off = int((res.get("meta") or {}).get("gmtoffset") or 0)
    out = []
    for v in ev.values():
        try:
            d = (datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=int(v["date"]) + off)).date()
            r = float(v["numerator"]) / float(v["denominator"])
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue
        if r > 0:
            out.append((d, r))
    return sorted(out)


def unadjust(dates, closes, splits):
    """Split-adjusted closes -> the prices actually quoted on each day."""
    out = []
    for d, c in zip(dates, closes):
        f = 1.0
        for sd, r in splits:
            if sd > d:
                f *= r
        out.append(c * f)
    return out


# ---------------------------------------------------------------- the backtest

def build_panel(sym, b, splits, F):
    """{(y, m): {"f": factors, "dv": dollar volume, "px": close, "next": return}} for one stock."""
    p = fx.stock_panel(b)
    raw = unadjust(b["d"], b["c"], splits)
    for key, e in p.items():
        i = e["i"]
        t = b["d"][i]
        sh = shares_at(F, t) if F else None
        mcap = raw[i] * sh if sh else None
        f = fundamentals_at(F, t, mcap) if F else dict.fromkeys(FUND)
        f.update({k: e["f"][k] for k in PRICE})
        e["f"] = f
    return p


def run(panels, spy, top=500, months_min=24, names=None):
    """panels = {SYM: panel}. Same test as factors.run, with missing values allowed.
    names: the factors to test (default ALL: the fundamental and price factors)."""
    names = list(names or ALL)
    spy_end = fx.month_end_index(spy["d"])
    spy_s200 = ly.sma(spy["c"], 200)
    months = sorted(k for k in spy_end if spy_end[k] >= 252)
    rows = []
    for k, key in enumerate(months[:-1]):
        i = spy_end[key]
        spy_next = spy["c"][spy_end[months[k + 1]]] / spy["c"][i] - 1
        cands = [(e["dv"], sym, e) for sym, pnl in panels.items() for e in [pnl.get(key)]
                 if e and e["next"] is not None and e["px"] >= fx.MIN_PRICE]
        if len(cands) < 50:
            continue
        cands.sort(reverse=True)
        rows.append({"date": spy["d"][i], "spy_next": spy_next, "regime_up": bool(spy_s200[i] and spy["c"][i] > spy_s200[i]),
                     "stocks": [(sym, e["f"], e["next"]) for _, sym, e in cands[:top]]})
    if len(rows) < months_min:
        raise FDError("only %d months with enough stocks; need %d" % (len(rows), months_min))
    cut = int(len(rows) * 2 / 3)
    for r in rows:
        nx = [x[2] for x in r["stocks"]]
        r["ew_next"] = statistics.mean(nx)
        r["ic"], r["spread"], r["cover"] = {}, {}, {}
        for f in names:
            pairs = [(x[1][f], x[2]) for x in r["stocks"] if x[1].get(f) is not None]
            r["cover"][f] = len(pairs) / float(len(nx))
            r["ic"][f] = fx.spearman([a for a, _ in pairs], [b2 for _, b2 in pairs]) if len(pairs) >= 30 else None
            if len(pairs) >= 30:
                pairs.sort(key=lambda x: x[0])        # by the factor only: ties must not be broken by the return
                q = len(pairs) // 5
                r["spread"][f] = statistics.mean(b2 for _, b2 in pairs[-q:]) - statistics.mean(b2 for _, b2 in pairs[:q])
            else:
                r["spread"][f] = None

    def part(rs, f):
        ics = [r["ic"][f] for r in rs if r["ic"][f] is not None]
        sp = [r["spread"][f] for r in rs if r["spread"][f] is not None]
        t = fx.tstat(ics)
        return {"ic": round(statistics.mean(ics), 4) if ics else None, "t": round(t, 2) if t is not None else None,
                "spread_pct_month": round(statistics.mean(sp) * 100, 2) if sp else None, "months": len(ics),
                "coverage": round(statistics.mean(r["cover"][f] for r in rs), 3)}
    stats = {f: {"in": part(rows[:cut], f), "oos": part(rows[cut:], f), "all": part(rows, f)} for f in names}
    weights = {f: (stats[f]["in"]["ic"] if stats[f]["in"]["t"] is not None and abs(stats[f]["in"]["t"]) >= fx.MIN_T
                   else 0.0) for f in names}
    port, port_cash, held, track = [], [], set(), []
    if any(weights.values()):
        for r in rows:
            n = len(r["stocks"])
            sc = [0.0] * n
            for f in names:
                if not weights[f]:
                    continue
                idx = [j for j in range(n) if r["stocks"][j][1].get(f) is not None]
                rk = fx.ranks([r["stocks"][j][1][f] for j in idx])
                pos = {j: rk[m] / max(1, len(idx) - 1) for m, j in enumerate(idx)}
                for j in range(n):
                    sc[j] += weights[f] * pos.get(j, 0.5)
            order = sorted(range(n), key=lambda j: -sc[j])
            pick = order[:max(1, n // 5)]
            picked = {r["stocks"][j][0] for j in pick}
            turnover = 1.0 if not held else len(picked - held) / float(len(picked))
            held = picked
            net = statistics.mean(r["stocks"][j][2] for j in pick) - turnover * fx.COST_PCT / 100.0
            port.append(net)
            port_cash.append(net if r["regime_up"] else 0.0)
            r["score_ic"] = fx.spearman(sc, [x[2] for x in r["stocks"]])
            track.append({"date": r["date"].isoformat(), "port": round(net, 5), "spy": round(r["spy_next"], 5),
                          "top": [r["stocks"][j][0] for j in pick[:15]]})
    o = slice(cut, None)
    sics = [r["score_ic"] for r in rows[o] if r.get("score_ic") is not None]
    excess = [p - r["spy_next"] for p, r in zip(port[o], rows[o])] if port else []
    return {"created_by": "trader-timemachine/fundamentals", "top": top, "months": len(rows),
            "from": rows[0]["date"].isoformat(), "to": rows[-1]["date"].isoformat(),
            "out_of_sample_from": rows[cut]["date"].isoformat(), "stocks_seen": len(panels),
            "factors": stats, "weights": weights, "has_score": bool(port), "names": names,
            "score_oos": {"ic": round(statistics.mean(sics), 4) if sics else None,
                          "t": round(fx.tstat(sics), 2) if fx.tstat(sics) is not None else None},
            "oos": {"portfolio": fx.perf(port[o]), "portfolio_cash_in_downtrend": fx.perf(port_cash[o]),
                    "spy": fx.perf([r["spy_next"] for r in rows[o]]),
                    "equal_weight_universe": fx.perf([r["ew_next"] for r in rows[o]]),
                    "beat_spy_months": round(sum(1 for x in excess if x > 0) / float(len(excess)), 3) if excess else None,
                    "excess_vs_spy_pct_month": round(statistics.mean(excess) * 100, 2) if excess else None,
                    "excess_t": round(fx.tstat(excess), 2) if fx.tstat(excess) is not None else None},
            "in": {"portfolio": fx.perf(port[:cut]), "spy": fx.perf([r["spy_next"] for r in rows[:cut]])},
            "latest_top": track[-1]["top"] if track else [], "track": track, "note": NOTE}


def report(doc):
    L = ["Fundamental + price factors: %d months (%s to %s), each month the %d most traded of %d stocks; "
         "SEC numbers used only from their filing date." % (doc["months"], doc["from"], doc["to"], doc["top"],
                                                           doc["stocks_seen"]),
         "Weights learned before %s only; OOS = from then on." % doc["out_of_sample_from"], "",
         "%-20s %6s %8s %6s %8s %6s %9s %9s   %s" % ("factor", "cover", "IC 1st", "t", "IC OOS", "t", "Q5-Q1 1st",
                                                   "Q5-Q1 OOS", "weight")]
    for f in doc.get("names") or ALL:
        s = doc["factors"][f]
        L.append("%-20s %5.0f%% %+8.4f %6.1f %+8.4f %6.1f %8.2f%% %8.2f%%   %s" % (
            f, 100 * s["all"]["coverage"], s["in"]["ic"] or 0, s["in"]["t"] or 0, s["oos"]["ic"] or 0,
            s["oos"]["t"] or 0, s["in"]["spread_pct_month"] or 0, s["oos"]["spread_pct_month"] or 0,
            ("%+.4f" % doc["weights"][f]) if doc["weights"][f] else "-"))
    o = doc["oos"]
    if doc["has_score"]:
        so = doc["score_oos"]
        L += ["", "Score, OOS: IC %+.4f (t %.1f)." % (so["ic"] or 0, so["t"] or 0)]
        sel = (("portfolio", "top fifth by score"), ("portfolio_cash_in_downtrend", "same, cash if SPY<200d"),
               ("equal_weight_universe", "whole universe"), ("spy", "S&P 500 (SPY)"))
    else:
        L += ["", "NO SCORE: no factor reached t >= %g in the first two thirds." % fx.MIN_T]
        sel = (("equal_weight_universe", "whole universe"), ("spy", "S&P 500 (SPY)"))
    L += ["", "Out of sample          yearly     vol   Sharpe   worst drop   total   months up"]
    for k, lab in sel:
        p = o[k]
        L.append("%-22s %7.1f%% %6.1f%% %7s %10.1f%% %7.1f%% %8.0f%%" % (
            lab, p["cagr_pct"], p["vol_pct"], p["sharpe"], p["max_drawdown_pct"], p["total_pct"],
            100 * p["positive_months"]))
    if doc["has_score"]:
        L.append("Top fifth vs SPY: %+.2f %% a month (t %.1f), better in %.0f %% of the months."
                 % (o["excess_vs_spy_pct_month"] or 0, o["excess_t"] or 0, 100 * (o["beat_spy_months"] or 0)))
    L += ["", doc["note"]]
    return L


# ---------------------------------------------------------------- command

def load_sec(syms, ua, cache, today, workers=4, say=None):
    """{SYM: compact facts} for the symbols SEC knows. Cached per day, compact."""
    m = json.loads(sec_get(TICKERS_URL, ua))
    cik = {v["ticker"].upper().replace("-", "."): int(v["cik_str"]) for v in m.values()}
    out, failed = {}, {}

    def one(sym):
        c = cik.get(sym.upper())
        if c is None:
            return sym, None, "no CIK"
        p = os.path.join(cache, "sec-%010d-%s.json.gz" % (c, today)) if cache else None
        if p and os.path.exists(p):
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                return sym, json.load(fh), None
        try:
            F = extract(json.loads(sec_get(FACTS_URL % c, ua)))
        except (FDError, ValueError) as e:
            return sym, None, str(e)
        if p:
            os.makedirs(cache, exist_ok=True)
            with gzip.open(p, "wt", encoding="utf-8") as fh:
                json.dump(F, fh)
        return sym, F, None

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        for n, (sym, F, err) in enumerate(ex.map(one, syms)):
            if F:
                out[sym] = F
            else:
                failed[sym] = err
            if say and (n + 1) % 100 == 0:
                say("  SEC: %d of %d" % (n + 1, len(syms)))
    return out, failed


def main(argv=None):
    ap = argparse.ArgumentParser(description="Monthly factors from SEC fundamentals (trader-timemachine).")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("backtest")
    p.add_argument("--pool", type=int, default=1000)
    p.add_argument("--top", type=int, default=500)
    p.add_argument("--symbols")
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--cache", default=ly.CACHE)
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--offline", metavar="DIR")
    p.add_argument("--now")
    p.add_argument("--write", nargs="?", const="trader/fundamentals-backtest.json", metavar="PATH")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1

    def say(msg):
        if not a.json:
            print(msg, file=sys.stderr)
    try:
        ua = user_agent()
        now = scan.parse_now(a.now)
        today = scan.to_eastern(now).date().isoformat()
        cache = None if a.no_cache else a.cache
        syms = [s.strip().upper() for s in a.symbols.split(",")] if a.symbols else fx.liquid_pool(a.pool, a, now)
        say("Reading SEC facts for %d stocks (under 8 requests a second)..." % len(syms))
        facts, sec_failed = load_sec(syms, ua, cache, today, 4, say)
        say("Reading 10 years of prices with split events for %d stocks..." % len(facts))

        def prices(sym):
            p = os.path.join(cache, "%s-10y-1d-splits-%s.json.gz" % (ly._safe(sym), today)) if cache else None
            if p and os.path.exists(p):
                with gzip.open(p, "rt", encoding="utf-8") as fh:
                    text = fh.read()
            else:
                text = scan.yahoo_get(ly.chart_path(sym, "10y") + "&events=split")
                if p:
                    os.makedirs(cache, exist_ok=True)
                    with gzip.open(p, "wt", encoding="utf-8") as fh:
                        fh.write(text)
            return ly.bars_from_chart(text, sym, now), split_events(text)

        panels = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as ex:
            futs = {ex.submit(prices, s): s for s in facts}
            for f in concurrent.futures.as_completed(futs):
                s = futs[f]
                try:
                    b, sp = f.result()
                except (ly.LYError, scan.ScanError):
                    continue
                if len(b["c"]) >= 300:
                    panels[s] = build_panel(s, b, sp, facts[s])
        spy = ly.bars_from_chart(scan.yahoo_get(ly.chart_path("SPY", "10y")), "SPY", now)
        doc = run(panels, spy, a.top)
        doc["sec_failed"] = len(sec_failed)
    except (FDError, fx.FXError, ly.LYError, scan.ScanError) as e:
        print("fundamentals.py: %s" % e, file=sys.stderr)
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
