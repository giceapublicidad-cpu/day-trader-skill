#!/usr/bin/env python3
"""How much to trust each strategy on the panel. Three tests, all on data the panel already publishes:

1. Luck or edge: the probabilistic Sharpe ratio (Bailey and Lopez de Prado) of each strategy's excess over
   CETES, the same deflated for the number of rules tried together, and the years of data needed before a
   Sharpe that size can be told apart from zero ((1.96 / Sharpe)^2 periods, at 95 %).
2. Monte Carlo: 10,000 paths stitched from 12-month blocks of the real history (the same blocks for every
   series, CETES included) give the chance of ending above CETES at 1, 3, 5 and 10 years and the worst drop
   in the worst 5 % of paths. For the crypto strategy, its trades shuffled 10,000 times give the range of
   the worst losing run, and a year of trades resampled gives the chance of a losing year.
3. Live record: what the panel has logged since it started (insider purchases scored at 20 sessions),
   never filled backwards.

The fund profiles need each fund's monthly prices, which the panel does not keep: they are fetched from
Yahoo once a month (when fondos.json is rebuilt) and the profile series are stored in confidence.json.

    python3 confidence.py --site trader/site        # reads the panel's JSON files, writes confidence.json

Standard library only. Education, not financial advice.
"""

import argparse
import concurrent.futures
import datetime
import json
import math
import os
import random
import statistics
import sys
import time
import urllib.error
import urllib.request
import importlib.util

_spec = importlib.util.spec_from_file_location("cf_riskparity", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                                           "riskparity.py"))
rpm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rpm)

UA = "day-trader-skill research (stdlib)"
NORMAL = statistics.NormalDist()
SIMS = 10000
BLOCK = 12
HORIZONS = (12, 36, 60, 120)
BASE_RULES = ("permanent", "dual_momentum", "trend_4", "inverse_vol")
REFERENCES = ("spy_pesos", "naftrac")
PROFILES = (("Bajo", (("1-2", 80), ("3", 20))), ("Medio", (("1-2", 50), ("3", 30), ("4", 20))),
            ("Alto", (("1-2", 30), ("4-5", 70))))
MIN_FUNDS = 3              # a risk group needs this many funds with a price in a month
GLITCH = 0.25              # a fund's monthly move this big is a price error, not a return
FUND_SINCE = "2018-01"     # Yahoo's Mexican fund history is thin before 2018


# ---------------------------------------------------------------- statistics

def moments(x):
    n = len(x)
    m = sum(x) / float(n)
    sd = math.sqrt(sum((v - m) ** 2 for v in x) / (n - 1)) if n > 1 else 0.0
    if not sd:
        return m, 0.0, 0.0, 3.0
    sk = sum(((v - m) / sd) ** 3 for v in x) / n
    ku = sum(((v - m) / sd) ** 4 for v in x) / n
    return m, sd, sk, ku


def psr(x, benchmark=0.0):
    """Probability that the true Sharpe (per period) is above `benchmark`, allowing for skew and fat tails."""
    m, sd, sk, ku = moments(x)
    if not sd or len(x) < 3:
        return None, None
    sr = m / sd
    den = math.sqrt(max(1e-12, 1 - sk * sr + (ku - 1) / 4.0 * sr * sr))
    return NORMAL.cdf((sr - benchmark) * math.sqrt(len(x) - 1) / den), sr


def expected_max_sharpe(srs):
    """The best Sharpe that len(srs) rules with no skill would show by chance (deflated Sharpe benchmark)."""
    n = len(srs)
    if n < 2:
        return 0.0
    v = statistics.pvariance(srs)
    g = 0.5772156649
    return math.sqrt(v) * ((1 - g) * NORMAL.inv_cdf(1 - 1.0 / n) + g * NORMAL.inv_cdf(1 - 1.0 / (n * math.e)))


def luck_test(x, per_year, trials=None):
    """x: excess returns per period (or R per trade)."""
    if len(x) < 3:
        return None
    m, sd, sk, ku = moments(x)
    p, sr = psr(x)
    if p is None:
        return None
    out = {"n": len(x), "years": round(len(x) / float(per_year), 1), "sharpe_year": round(sr * math.sqrt(per_year), 2),
           "t": round(m / sd * math.sqrt(len(x)), 2), "psr_pct": round(100 * p, 1),
           "need_years": round((1.96 / sr) ** 2 / per_year, 1) if sr > 0 else None,
           "mean": m, "skew": round(sk, 2), "kurt": round(ku, 1)}
    if trials and len(trials) > 1:
        bench = expected_max_sharpe(trials)
        out["dsr_pct"] = round(100 * psr(x, bench)[0], 1)
        out["trials"] = len(trials)
    return out


def pct(xs, q):
    xs = sorted(xs)
    return xs[int(round(q * (len(xs) - 1)))]


def max_drop(rets):
    v = peak = 1.0
    dd = 0.0
    for r in rets:
        v *= 1 + r
        peak = max(peak, v)
        dd = min(dd, v / peak - 1)
    return dd


def block_monte_carlo(series, months, horizons=HORIZONS, sims=SIMS, block=BLOCK, seed=7, against="cetes"):
    """series: {name: {month: return}} all defined on `months`. The same blocks are drawn for every series.
    -> {name: {horizon: {beat_pct, median_year_pct, p5_year_pct, drop_p5_pct}}} (beat = ends above `against`)."""
    rnd = random.Random(seed)
    L = len(months)
    if L < block * 2:
        return {}
    out = {}
    for h in horizons:
        ends = {k: [] for k in series}
        drops = {k: [] for k in series}
        for _ in range(sims):
            path = []
            while len(path) < h:
                s = rnd.randrange(0, L - block + 1)
                path.extend(months[s:s + block])
            path = path[:h]
            for k, ser in series.items():
                rr = [ser[m] for m in path]
                ends[k].append(math.prod(1 + r for r in rr))
                if k != against:
                    drops[k].append(max_drop(rr))
        for k in series:
            if k == against:
                continue
            ann = [(v ** (12.0 / h) - 1) * 100 for v in ends[k]]
            out.setdefault(k, {})[str(h)] = {
                "beat_pct": round(100.0 * sum(1 for a, c in zip(ends[k], ends[against]) if a > c) / sims),
                "median_year_pct": round(pct(ann, 0.5), 1), "p5_year_pct": round(pct(ann, 0.05), 1),
                "drop_p5_pct": round(100 * pct(drops[k], 0.05), 1)}
    return out


def run_drop(trades):
    c = peak = dd = 0.0
    for r in trades:
        c += r
        peak = max(peak, c)
        dd = min(dd, c - peak)
    return dd


def shuffle_test(trades, per_year, sims=SIMS, seed=7):
    """Worst losing run of the real order against the same trades shuffled; and one year of trades resampled."""
    rnd = random.Random(seed)
    runs = []
    for _ in range(sims):
        x = list(trades)
        rnd.shuffle(x)
        runs.append(run_drop(x))
    n = int(round(per_year))
    years = [sum(rnd.choice(trades) for _ in range(n)) for _ in range(sims)]
    real = run_drop(trades)
    return {"real_run_R": round(real, 1), "median_run_R": round(pct(runs, 0.5), 1), "p5_run_R": round(pct(runs, 0.05), 1),
            "p1_run_R": round(pct(runs, 0.01), 1),
            "real_worse_than_pct": round(100.0 * sum(1 for r in runs if r > real) / sims),
            "year_trades": n, "year_median_R": round(pct(years, 0.5), 1), "year_p5_R": round(pct(years, 0.05), 1),
            "year_loss_pct": round(100.0 * sum(1 for v in years if v < 0) / sims)}


# ---------------------------------------------------------------- the panel's strategies

def monthly_returns(curve):
    """[[month, index], ...] -> {month: return}"""
    out = {}
    for (a, va), (b, vb) in zip(curve, curve[1:]):
        if va and vb:
            out[b] = vb / va - 1
    return out


def base_tests(base, sims=SIMS):
    curves = base.get("curves") or {}
    if "cetes" not in curves:
        return None
    R = {k: monthly_returns(v) for k, v in curves.items()}
    months = sorted(R["cetes"])
    keys = [k for k in BASE_RULES + REFERENCES if k in R]
    excess = {k: [R[k][m] - R["cetes"][m] for m in months if m in R[k]] for k in keys}
    srs = [psr(excess[k])[1] for k in BASE_RULES if k in excess and len(excess[k]) > 2]
    luck = {k: luck_test(excess[k], 12, srs if k in BASE_RULES else None) for k in keys}
    mc = block_monte_carlo({k: R[k] for k in ["cetes"] + keys}, months, sims=sims)
    return {"from": months[0], "to": months[-1], "luck": luck, "monte_carlo": mc}


def crypto_tests(dash, sims=SIMS):
    s = ((dash or {}).get("strategy") or {}).get("oos") or {}
    curve = s.get("curve") or []
    if len(curve) < 20:
        return None
    vals = [v for _, v in curve]
    trades = [vals[0]] + [b - a for a, b in zip(vals, vals[1:])]
    d0 = datetime.date.fromisoformat(curve[0][0])
    d1 = datetime.date.fromisoformat(curve[-1][0])
    per_year = len(trades) / max(0.25, (d1 - d0).days / 365.25)
    out = {"from": curve[0][0], "to": curve[-1][0], "per_year": round(per_year, 1),
           "luck": luck_test(trades, per_year), "shuffle": shuffle_test(trades, per_year, sims)}
    return out


def insider_live(log):
    ev = [x for x in (log or {}).get("events") or [] if (x.get("out") or {}).get("20")]
    if len(ev) < 3:
        return {"n": len(ev)}
    xs = [x["out"]["20"]["excess"] / 100.0 for x in ev]
    m, sd, _, _ = moments(xs)
    days = (log.get("days_read") or [])
    rate = len(log.get("events") or []) / float(max(1, len(days)))
    need = (1.96 * sd / 0.0052) ** 2 if sd else None              # to see the backtest's +0.52 % at 20 sessions
    return {"n": len(xs), "since": days[0] if days else None, "mean_pct": round(100 * m, 2), "sd_pct": round(100 * sd, 2),
            "t": round(m / sd * math.sqrt(len(xs)), 2) if sd else None,
            "beat_pct": round(100.0 * sum(1 for v in xs if v > 0) / len(xs)),
            "need_events": int(need) if need else None,
            "need_years": round(need / (rate * 252), 1) if need and rate else None}


# ---------------------------------------------------------------- fund profiles

def yahoo_monthly(sym, timeout=40):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=10y&interval=1mo" %
           urllib.request.quote(sym, safe=""))
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode("utf-8"))
            res = d["chart"]["result"][0]
            closes = res["indicators"]["quote"][0]["close"]
            out = {}
            for t, c in zip(res.get("timestamp") or [], closes):
                if c:
                    dt = datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=t)
                    out["%04d-%02d" % (dt.year, dt.month)] = c
            return out
        except urllib.error.HTTPError as ex:
            if ex.code == 404:
                return {}
            time.sleep(3 * (attempt + 1))
        except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError):
            time.sleep(3 * (attempt + 1))
    return None


def group_series(start, prices, last_month):
    """start: {group: {symbol: price}} (the paper record's funds); prices: {symbol: {month: close}}.
    -> {group: {month: equal-weight return}} for months with MIN_FUNDS or more funds."""
    out = {}
    for g, syms in start.items():
        acc = {}
        for s in syms:
            mc = prices.get(s) or {}
            ks = sorted(k for k in mc if k <= last_month)
            for a, b in zip(ks, ks[1:]):
                if mc[a] > 0 and abs(mc[b] / mc[a] - 1) < GLITCH and b >= FUND_SINCE:
                    acc.setdefault(b, []).append(mc[b] / mc[a] - 1)
        out[g] = {m: sum(v) / len(v) for m, v in acc.items() if len(v) >= MIN_FUNDS}
    return out


def profile_series(groups):
    if not groups or any(not v for v in groups.values()):
        return {}
    need = set(g for _, mix in PROFILES for g, _ in mix)
    if not need <= set(groups):
        return {}
    common = sorted(set.intersection(*[set(groups[g]) for g in need]))
    return {name: {m: sum(groups[g][m] * w / 100.0 for g, w in mix) for m in common} for name, mix in PROFILES}


def yearly(ser, months):
    if not months:
        return None
    return round((math.prod(1 + ser[m] for m in months) ** (12.0 / len(months)) - 1) * 100, 2)


def profile_tests(prof, cetes, sims=SIMS):
    if not prof:
        return None
    months = sorted(set.intersection(*[set(v) for v in prof.values()]) & set(cetes))
    if len(months) < 36:
        return None
    luck, windows = {}, {}
    for name, ser in prof.items():
        luck[name] = luck_test([ser[m] - cetes[m] for m in months], 12)
    for n in (12, 36, 60, len(months)):
        ms = months[-n:]
        windows[str(n)] = dict({name: yearly(ser, ms) for name, ser in prof.items()},
                               CETES=yearly(cetes, ms), start=ms[0], end=ms[-1])
    mc = block_monte_carlo(dict(prof, cetes={m: cetes[m] for m in months}), months, sims=sims)
    return {"from": months[0], "to": months[-1], "luck": luck, "windows": windows, "monte_carlo": mc}


# ---------------------------------------------------------------- build

def fund_categories(fondos):
    """{category: {symbol: 1}} for the paper record's funds (the same funds as the profiles)."""
    start = (fondos.get("paper") or {}).get("start") or {}
    returns = fondos.get("returns") or {}
    cat = {"%s|%s" % (r["op"], r["fund"]): r.get("cat") for r in returns.get("rows") or []}
    series = returns.get("series") or {}
    out = {}
    for sym in sorted(set(x for g in start.values() for x in g)):
        v = series.get(sym) or {}
        name = v.get("name")
        fund = name.split()[0] if name and " " in name else sym[:-3]
        c = cat.get("%s|%s" % (v.get("op"), fund))
        if c:
            out.setdefault(c, {})[sym] = 1
    return out


def risk_parity_tests(cats, prof, cetes, sims=SIMS):
    rp = rpm.walk_forward(cats, prof, cetes)
    if not rp:
        return None
    months = rp.pop("months_list")
    rp.pop("mixes", None)
    series = {n: dict(zip(months, rp["profiles"][n].pop("series"))) for n in rp["profiles"]}
    for n, ser in series.items():
        rp["profiles"][n]["luck"] = luck_test([ser[m] - cetes[m] for m in months], 12)
    rp["monte_carlo"] = block_monte_carlo(dict(series, cetes={m: cetes[m] for m in months}), months,
                                          horizons=(12, 36), sims=sims)
    return rp


def build(prev, docs, today, fetch=yahoo_monthly, log=print, sims=SIMS):
    """docs: {"base": ..., "dashboard": ..., "insider": ..., "fondos": ...}. The fund prices are fetched only
    when fondos.json has a new build date (or none were stored); otherwise the stored series are reused."""
    prev = prev or {}
    base = docs.get("base") or {}
    fondos = docs.get("fondos") or {}
    out = {"built": today.isoformat(), "problems": []}
    try:
        out["base"] = base_tests(base, sims)
    except (ValueError, ZeroDivisionError, KeyError, TypeError) as ex:
        out["problems"].append("capa base: %s" % ex)
    try:
        out["crypto"] = crypto_tests(docs.get("dashboard"), sims)
    except (ValueError, ZeroDivisionError, KeyError, TypeError) as ex:
        out["problems"].append("cripto: %s" % ex)
    out["insider"] = insider_live(docs.get("insider"))
    cetes = monthly_returns((base.get("curves") or {}).get("cetes") or [])
    groups = prev.get("fund_groups")
    cats = prev.get("fund_cats")
    built = fondos.get("built")
    start = (fondos.get("paper") or {}).get("start") or {}
    if start and cetes and (not groups or not cats or prev.get("funds_built") != built):
        syms = sorted(set(s for g in start.values() for s in g))
        log("confidence: fetching monthly prices of %d funds" % len(syms))
        prices, missing = {}, 0
        with concurrent.futures.ThreadPoolExecutor(3) as ex:
            for s, px in zip(syms, ex.map(fetch, syms)):
                if px is None:
                    missing += 1
                else:
                    prices[s] = px
        if missing > len(syms) // 4:
            out["problems"].append("precios de fondos: %d de %d sin respuesta de Yahoo" % (missing, len(syms)))
        if prices and missing <= len(syms) // 4:
            groups = group_series(start, prices, max(cetes))
            cats = group_series(fund_categories(fondos), prices, max(cetes))
            out["funds_built"] = built
        else:
            out["funds_built"] = prev.get("funds_built")
    else:
        out["funds_built"] = prev.get("funds_built")
    out["fund_groups"] = groups or {}
    out["fund_cats"] = cats or {}
    out["profiles"] = profile_tests(profile_series(groups or {}), cetes, sims) if groups else None
    try:
        out["risk_parity"] = risk_parity_tests(cats or {}, profile_series(groups or {}), cetes, sims) if groups else None
    except (ValueError, ZeroDivisionError, KeyError, TypeError) as ex:
        out["problems"].append("paridad de riesgo: %s" % ex)
    return out


def _read(site, name):
    try:
        with open(os.path.join(site, name), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def load_docs(site):
    return {"base": _read(site, "base.json"), "dashboard": _read(site, "dashboard.json"),
            "insider": _read(site, "insider-log.json"), "fondos": _read(site, "fondos.json")}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Confidence tests for the panel's strategies (confidence.json).")
    ap.add_argument("--site", default="trader/site")
    ap.add_argument("--today")
    a = ap.parse_args(argv)
    today = datetime.date.fromisoformat(a.today) if a.today else datetime.datetime.utcnow().date()
    doc = build(_read(a.site, "confidence.json"), load_docs(a.site), today)
    with open(os.path.join(a.site, "confidence.json"), "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False)
    print("confidence.json written%s." % ("; problems: " + "; ".join(doc["problems"]) if doc["problems"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
