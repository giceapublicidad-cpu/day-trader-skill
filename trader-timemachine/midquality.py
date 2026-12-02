#!/usr/bin/env python3
"""Mid caps, step 2: Piotroski's F-score and quality + value. Standard library only.

    SEC_USER_AGENT="Name email" python3 midquality.py backtest        # ~1 hour cold

Universe, chosen to include the companies that later disappeared: every SEC filer that reported
total assets of $200 million or more at a year end from 2015 to 2025 (SEC XBRL "frames"), found by
CIK. Companies on SEC's current ticker list are priced with Yahoo; the rest (delisted, acquired,
failed) cannot be priced and are handled as in step 1 (see "Survivorship" below).

Each month end, for each company with fresh numbers (point in time: only what was filed by then):
size band from midcaps.py (market value = shares outstanding x the price quoted that day; for a
company without prices, its last public float from the 10-K cover), price $2 or more, $1 million a
day traded.

F-score (Piotroski 2000), nine points, trailing twelve months against the twelve months a year
earlier, written down before any result:
  1 net income / assets > 0            2 operating cash flow > 0
  3 return on assets rose              4 operating cash flow > net income
  5 long-term debt / assets did not rise (no long-term debt tagged = none)
  6 current ratio rose                 7 shares outstanding grew 2 % or less
  8 gross margin rose (gross profit, or revenue minus cost of revenue)
  9 asset turnover (revenue / assets) rose
A company needs every input (so banks and insurers, which have no current ratio, drop out).

Hypotheses (monthly rebalancing, equal weight, excess over the average company of the same band
with a score, after round-trip costs x turnover: 0.30 / 0.20 / 0.10 %):
  H1 f_high          F-score 8 or 9 beats the band average.
  H2 cheap_high_f    Piotroski's own test: in the cheapest third by book-to-market, F 7-9 beats the
                     band average; cheap_spread = cheap F 7-9 minus cheap F 0-3.
  H3 quality_value   the top fifth by rank(gross profit / assets) + rank(book-to-market) beats the
                     band average (Novy-Marx).
f_low (F 0-2) is shown for direction only. Mid caps are the question; small and large are shown
for comparison. t over months; verdict rules of techniques.py on the realistic series, the two
halves being the first two thirds (in sample) and the last third (out of sample).

Survivorship: a company without prices stays in its band while it keeps filing. Its excess for a
month is 0 (the band average) unless its SEC history (midcaps.fate) says it ended within that
month: +15 % if acquired, -30 % if it failed or the cause is unknown (realistic); -30 % for every
end (pessimistic). "priced" is the result on priced companies only. Not financial advice.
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

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("mq_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ly = _load("layers")
fx = _load("factors")
fd = _load("fundamentals")
md = _load("midcaps")
tq = _load("techniques")
scan = ly.scan

EXTRA = {"assets_current": ("instants", ["AssetsCurrent"]),
         "liabilities_current": ("instants", ["LiabilitiesCurrent"]),
         "ltd": ("instants", ["LongTermDebtNoncurrent", "LongTermDebt", "LongTermDebtAndCapitalLeaseObligations"]),
         "cost_of_revenue": ("flows", ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"])}
PORTFOLIOS = ["f_high", "f_low", "cheap_high_f", "cheap_low_f", "cheap_spread", "quality_value"]
PORT_ES = {"f_high": "F-score 8-9", "f_low": "F-score 0-2", "cheap_high_f": "Baratas con F 7-9",
           "cheap_low_f": "Baratas con F 0-3", "cheap_spread": "Baratas: F alto menos F bajo",
           "quality_value": "Calidad + valor (quinto superior)"}
MIN_ASSETS = 200e6
MIN_MEMBERS = 30
NOTE = ("Companies Yahoo no longer prices stay in the test (realistic and pessimistic scenarios); free unofficial "
        "prices, point-in-time SEC numbers. Not financial advice.")


class MQError(Exception):
    pass


# ---------------------------------------------------------------- SEC numbers

def extract_q(doc):
    """companyfacts JSON -> fundamentals.extract plus current assets and liabilities, long-term debt,
    cost of revenue and the public float (dei)."""
    out = fd.extract(doc)
    g = (doc.get("facts") or {}).get("us-gaap") or {}
    for name, (kind, concepts) in EXTRA.items():
        merged = {}
        for concept in concepts:
            facts = ((g.get(concept) or {}).get("units") or {}).get("USD") or []
            for end, val, filed in (fd.quarterly(facts) if kind == "flows" else fd.instants(facts)):
                merged.setdefault(end, (val, filed))
        out[kind][name] = [[e.isoformat(), v, f.isoformat()] for e, (v, f) in sorted(merged.items())]
    dei = (doc.get("facts") or {}).get("dei") or {}
    pf = ((dei.get("EntityPublicFloat") or {}).get("units") or {}).get("USD") or []
    out["float"] = [[e.isoformat(), v, f.isoformat()] for e, v, f in fd.instants(pf)]
    return out


def parse(F):
    """Compact facts -> the same with end dates parsed (filed dates stay ISO text, compared as text)."""
    def rows(xs):
        return [(fd._d(e), v, f) for e, v, f in xs]
    return {"flows": {k: rows(v) for k, v in F.get("flows", {}).items()},
            "instants": {k: rows(v) for k, v in F.get("instants", {}).items()},
            "shares": rows(F.get("shares", [])), "float": rows(F.get("float", []))}


def fscore_at(P, t):
    """{"score", "parts", "equity", "gpa"} as of date t from parsed facts, or None when an input is missing."""
    ts = t.isoformat()

    def fl(n):
        return [(e, v) for e, v, f in P["flows"].get(n, []) if f <= ts]

    def it(n):
        return [(e, v) for e, v, f in P["instants"].get(n, []) if f <= ts]
    ni, ocf, rev, gp, cogs = fl("net_income"), fl("ocf"), fl("revenue"), fl("gross_profit"), fl("cost_of_revenue")
    ni0, ni1, ocf0 = fd.ttm(ni, t=t), fd.ttm(ni, offset=4), fd.ttm(ocf, t=t)
    rev0, rev1 = fd.ttm(rev, t=t), fd.ttm(rev, offset=4)
    gp0, gp1 = fd.ttm(gp, t=t), fd.ttm(gp, offset=4)
    if gp0 is None or gp1 is None:
        c0, c1 = fd.ttm(cogs, t=t), fd.ttm(cogs, offset=4)
        gp0, gp1 = (rev0 - c0, rev1 - c1) if None not in (rev0, rev1, c0, c1) else (None, None)
    A, CA, CL, L = it("assets"), it("assets_current"), it("liabilities_current"), it("ltd")
    S = [(e, v) for e, v, f in P["shares"] if f <= ts]
    a0, a1 = fd.latest(A, t), fd.year_before(A, t)
    ca0, ca1, cl0, cl1 = fd.latest(CA, t), fd.year_before(CA, t), fd.latest(CL, t), fd.year_before(CL, t)
    s0, s1 = fd.latest(S, t, max_age=400), fd.year_before(S, t, max_age=400)
    l0, l1 = fd.latest(L, t) or 0.0, fd.year_before(L, t) or 0.0
    need = (ni0, ni1, ocf0, rev0, rev1, gp0, gp1, a0, a1, ca0, ca1, cl0, cl1, s0, s1)
    if any(x is None for x in need) or min(a0, a1, cl0, cl1, rev0, rev1, s1) <= 0:
        return None
    parts = [ni0 / a0 > 0, ocf0 > 0, ni0 / a0 > ni1 / a1, ocf0 > ni0, l0 / a0 <= l1 / a1,
             ca0 / cl0 > ca1 / cl1, s0 <= s1 * 1.02, gp0 / rev0 > gp1 / rev1, rev0 / a0 > rev1 / a1]
    return {"score": sum(parts), "parts": [int(p) for p in parts], "equity": fd.latest(it("equity"), t),
            "gpa": gp0 / a0}


def float_at(P, t):
    ts = t.isoformat()
    rows = [(e, v) for e, v, f in P["float"] if f <= ts]
    return rows[-1][1] if rows and (t - rows[-1][0]).days <= 400 else None


# ---------------------------------------------------------------- portfolios

def select(members):
    """{portfolio: [member indexes]} for one band and month. members: dicts with score, bm, gpa."""
    out = {"f_high": [], "f_low": [], "cheap_high_f": [], "cheap_low_f": [], "quality_value": []}
    for j, m in enumerate(members):
        if m["score"] >= 8:
            out["f_high"].append(j)
        if m["score"] <= 2:
            out["f_low"].append(j)
    bms = sorted(m["bm"] for m in members if m["bm"] is not None)
    if len(bms) >= 3:
        cut = bms[len(bms) - len(bms) // 3]                          # the cheapest third: highest book-to-market
        for j, m in enumerate(members):
            if m["bm"] is not None and m["bm"] >= cut:
                if m["score"] >= 7:
                    out["cheap_high_f"].append(j)
                if m["score"] <= 3:
                    out["cheap_low_f"].append(j)
    both = [j for j, m in enumerate(members) if m["bm"] is not None and m["gpa"] is not None]
    if len(both) >= 5:
        rg = fx.ranks([members[j]["gpa"] for j in both])
        rb = fx.ranks([members[j]["bm"] for j in both])
        order = sorted(range(len(both)), key=lambda q: -(rg[q] + rb[q]))
        out["quality_value"] = [both[q] for q in order[:len(both) // 5]]
    return out


def month_end_scenarios(f, t, t_next):
    """(realistic, pessimistic) excess, in fractions, of a company without prices for the month (t, t_next]."""
    if not f or f.get("cause") == "alive" or not f.get("end"):
        return 0.0, 0.0
    end = datetime.date.fromisoformat(f["end"])
    if not t < end <= t_next:
        return 0.0, 0.0
    real = md.ACQUIRED_GAIN if f["cause"] == "acquired" else md.FAILED_LOSS
    return real / 100.0, md.FAILED_LOSS / 100.0


def study(series, splits, facts, fates, mdy):
    """series/splits by symbol (priced); facts by symbol (parsed or compact, priced and unpriced);
    fates for the unpriced; mdy bars. Returns the document for report()."""
    P = {s: parse(F) for s, F in facts.items()}
    mend = fx.month_end_index(mdy["d"])
    keys = sorted(mend)
    mdy_next, dates = {}, {}
    for a, b in zip(keys, keys[1:]):
        dates[a] = (mdy["d"][mend[a]], mdy["d"][mend[b]])
        mdy_next[a] = mdy["c"][mend[b]] / mdy["c"][mend[a]] - 1
    cells = {}                                                       # (band, key) -> [member]
    for sym, b in series.items():
        if sym not in P:
            continue
        panel = fx.stock_panel(b)
        raw = fd.unadjust(b["d"], b["c"], splits.get(sym, []))
        for key, e in panel.items():
            if e["next"] is None or key not in dates or e["px"] < 2.0 or e["dv"] < 1e6:
                continue
            i = e["i"]
            t = b["d"][i]
            sh = fd.shares_at(facts[sym], t)
            band = md.band_of(raw[i] * sh) if sh else None
            if not band:
                continue
            q = fscore_at(P[sym], t)
            if q is None:
                continue
            mcap = raw[i] * sh
            cells.setdefault((band, key), []).append(
                {"sym": sym, "score": q["score"], "gpa": q["gpa"], "r": e["next"],
                 "bm": q["equity"] / mcap if q["equity"] and q["equity"] > 0 else None})
    unpriced = [s for s in P if s not in series]
    for sym in unpriced:
        for key, (t, t_next) in dates.items():
            fl = float_at(P[sym], t)
            band = md.band_of(fl)
            if not band:
                continue
            q = fscore_at(P[sym], t)
            if q is None:
                continue
            real, pess = month_end_scenarios(fates.get(sym), t, t_next)
            cells.setdefault((band, key), []).append(
                {"sym": sym, "score": q["score"], "gpa": q["gpa"], "r": None, "real": real, "pess": pess,
                 "bm": q["equity"] / fl if q["equity"] and q["equity"] > 0 else None})
    series_out = {}                                                  # (port, band) -> [month rows]
    held = {}
    for (band, key) in sorted(cells, key=lambda x: (x[1], x[0])):
        mem = cells[(band, key)]
        priced = [m for m in mem if m["r"] is not None]
        if len(priced) < MIN_MEMBERS:
            continue
        u = statistics.mean(m["r"] for m in priced)
        for m in mem:
            if m["r"] is not None:
                m["real"] = m["pess"] = m["r"] - u
        u_real = statistics.mean(m["real"] for m in mem)
        u_pess = statistics.mean(m["pess"] for m in mem)
        sel = select(mem)
        rows = {}
        for p, idx in sel.items():
            pr = [mem[j]["r"] for j in idx if mem[j]["r"] is not None]
            if len(pr) < 5:
                continue
            names = {mem[j]["sym"] for j in idx}
            prev = held.get((p, band))
            turnover = 1.0 if not prev else len(names - prev) / float(len(names))
            held[(p, band)] = names
            cost = turnover * md.COST[band] / 100.0
            rows[p] = {"priced": statistics.mean(pr) - u - cost,
                       "real": statistics.mean(mem[j]["real"] for j in idx) - u_real - cost,
                       "pess": statistics.mean(mem[j]["pess"] for j in idx) - u_pess - cost,
                       "mdy": statistics.mean(pr) - mdy_next[key] - cost, "n": len(idx), "unpriced": len(idx) - len(pr),
                       "turnover": turnover}
        if "cheap_high_f" in rows and "cheap_low_f" in rows:
            h, lo = rows["cheap_high_f"], rows["cheap_low_f"]
            rows["cheap_spread"] = {k: h[k] - lo[k] for k in ("priced", "real", "pess")}
            rows["cheap_spread"].update({"mdy": None, "n": h["n"] + lo["n"], "unpriced": h["unpriced"] + lo["unpriced"],
                                         "turnover": (h["turnover"] + lo["turnover"]) / 2})
        for p, r in rows.items():
            r.update({"date": dates[key][0], "members": len(mem), "band_unpriced": len(mem) - len(priced)})
            series_out.setdefault((p, band), []).append(r)
    out = {}
    years_all = set()
    for p in PORTFOLIOS:
        out[p] = {}
        for band, _, _ in md.BANDS:
            rs = series_out.get((p, band), [])
            if len(rs) < 3:
                out[p][band] = {"months": len(rs)}
                continue
            cut = int(len(rs) * 2 / 3)

            def stat(xs):
                xs = [x * 100 for x in xs]
                t = fx.tstat(xs)
                return {"mean": round(statistics.mean(xs), 3), "t": round(t, 2) if t is not None else None}
            real = [r["real"] for r in rs]
            res = {"months": len(rs), "from": rs[0]["date"].isoformat(), "to": rs[-1]["date"].isoformat(),
                   "priced": stat([r["priced"] for r in rs]), "realistic": stat(real),
                   "pessimistic": stat([r["pess"] for r in rs]),
                   "in": stat(real[:cut]), "oos": stat(real[cut:]),
                   "names": round(statistics.mean(r["n"] for r in rs), 1),
                   "unpriced_names": round(statistics.mean(r["unpriced"] for r in rs), 1),
                   "band_members": round(statistics.mean(r["members"] for r in rs), 1),
                   "turnover": round(statistics.mean(r["turnover"] for r in rs), 3)}
            vm = [r["mdy"] for r in rs if r["mdy"] is not None]
            if vm:
                res["vs_mdy"] = stat(vm)
            ys = {}
            for y in sorted({r["date"].year for r in rs}):
                py = [r["real"] * 100 for r in rs if r["date"].year == y]
                if len(py) >= 3:
                    ys[str(y)] = round(statistics.mean(py), 3)
                    years_all.add(y)
            res["by_year"] = ys
            st = dict(res["realistic"], dates=len(rs))
            res["verdict"] = tq.verdict(1, st, [res["in"], res["oos"]], list(ys.values()))
            out[p][band] = res
    return {"created_by": "trader-timemachine/midquality", "portfolios": out, "years": sorted(years_all),
            "priced_companies": len(series), "unpriced_companies": len(unpriced), "costs_pct": md.COST,
            "note": NOTE}


def report(doc):
    yrs = [str(y) for y in doc["years"]]
    L = ["Piotroski F-score and quality + value by company size, monthly, %d priced and %d unpriced companies. "
         "Excess per MONTH over the average company of the band with a score, after costs, %%." % (
             doc["priced_companies"], doc["unpriced_companies"]), ""]
    for p in PORTFOLIOS:
        L += ["== %s (%s)" % (p, PORT_ES[p]),
              "%-6s %6s %6s | %-14s | %-14s | %-8s | %-14s | %-14s | %-14s | %s | %s" % (
                  "size", "months", "names", "priced (t)", "realistic (t)", "pessim.", "in sample", "out of sample",
                  "vs MDY (t)", " ".join("%5s" % y[2:] for y in yrs), "verdict")]
        for band, _, _ in md.BANDS:
            r = doc["portfolios"][p][band]
            if "realistic" not in r:
                L.append("%-6s %6d  too few" % (band, r["months"]))
                continue

            def c(s):
                return "%+6.2f (%+5.1f)" % (s["mean"], s["t"] or 0) if s else "n/a"
            ys = " ".join("%+5.2f" % r["by_year"][y] if y in r["by_year"] else "    ." for y in yrs)
            L.append("%-6s %6d %6.0f | %s | %s | %+8.2f | %s | %s | %-14s | %s | %s" % (
                band, r["months"], r["names"], c(r["priced"]), c(r["realistic"]), r["pessimistic"]["mean"],
                c(r["in"]), c(r["oos"]), c(r.get("vs_mdy")), ys, r["verdict"]))
        L.append("")
    L += ["names = companies held on average (of which some without prices); realistic = those without prices count as "
          "the band average except in the month they ended: +15 % if acquired, -30 % if failed or unknown; "
          "pessimistic = -30 % for every end. Verdict on the realistic series; in / out of sample = first two thirds / "
          "last third of the months.", doc["note"]]
    return L


# ---------------------------------------------------------------- data

def frame_ciks(ua, cache, stamp, years):
    """{cik: largest total assets at a calendar year end} for every filer in SEC's XBRL frames."""
    out = {}
    for y in years:
        p = os.path.join(cache, "frame-assets-%d-%s.json.gz" % (y, stamp))
        if os.path.exists(p):
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                data = json.load(fh)
        else:
            try:
                data = json.loads(fd.sec_get("https://data.sec.gov/api/xbrl/frames/us-gaap/Assets/USD/CY%dQ4I.json" % y,
                                             ua))["data"]
            except (fd.FDError, ValueError, KeyError) as e:
                raise MQError("SEC frames for %d: %s" % (y, e))
            data = [[d["cik"], d["val"]] for d in data]
            os.makedirs(cache, exist_ok=True)
            with gzip.open(p, "wt", encoding="utf-8") as fh:
                json.dump(data, fh)
        for c, v in data:
            out[c] = max(out.get(c, 0), v)
    return out


def load_qfacts(ciks, ua, cache, stamp, say=None):
    """{key: compact facts with the extra concepts} for {key: CIK}, cached per month."""
    out = {}

    def one(item):
        key, c = item
        p = os.path.join(cache, "secq-%010d-%s.json.gz" % (c, stamp))
        if os.path.exists(p):
            try:
                with gzip.open(p, "rt", encoding="utf-8") as fh:
                    return key, json.load(fh)
            except (OSError, EOFError, ValueError):
                pass                                         # a damaged file: fetch it again
        try:
            F = extract_q(json.loads(fd.sec_get(fd.FACTS_URL % c, ua)))
        except (fd.FDError, ValueError):
            return key, None
        os.makedirs(cache, exist_ok=True)
        tmp = "%s.%d.tmp" % (p, threading.get_ident())
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            json.dump(F, fh)
        os.replace(tmp, p)                                   # atomic: a reader never sees half a file
        return key, F
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for n, (key, F) in enumerate(ex.map(one, sorted(ciks.items()))):
            if F:
                out[key] = F
            if say and (n + 1) % 500 == 0:
                say("  SEC numbers: %d of %d" % (n + 1, len(ciks)))
    return out


def load_prices(syms, cache, now, workers, say=None):
    """Yahoo 10-year daily bars with split events, the same cache as midcaps.py."""
    today = scan.to_eastern(now).date().isoformat()

    def one(sym):
        p = os.path.join(cache, "%s-10y-1d-splits-%s.json.gz" % (ly._safe(sym), today))
        if os.path.exists(p):
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                text = fh.read()
        else:
            text = scan.yahoo_get(ly.chart_path(sym, "10y") + "&events=split")
            os.makedirs(cache, exist_ok=True)
            with gzip.open(p, "wt", encoding="utf-8") as fh:
                fh.write(text)
        return ly.bars_from_chart(text, sym, now), fd.split_events(text)
    series, splits = {}, {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(one, s): s for s in syms}
        for n, f in enumerate(concurrent.futures.as_completed(futs)):
            try:
                b, sp = f.result()
            except (ly.LYError, scan.ScanError):
                continue
            if len(b["c"]) >= 300:
                series[futs[f]], splits[futs[f]] = b, sp
            if say and (n + 1) % 500 == 0:
                say("  prices: %d of %d" % (n + 1, len(syms)))
    return series, splits


def main(argv=None):
    ap = argparse.ArgumentParser(description="Mid caps, step 2: F-score and quality + value (trader-timemachine).")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("backtest")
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
        if not a.json:
            print(msg, file=sys.stderr)
    try:
        ua = fd.user_agent()
        now = scan.parse_now(a.now)
        today = scan.to_eastern(now).date()
        stamp = today.isoformat()[:7]
        say("SEC frames: every filer with total assets at a year end, 2015 to %d..." % (today.year - 1))
        assets = frame_ciks(ua, a.cache, stamp, range(2015, today.year))
        ciks = sorted(c for c, v in assets.items() if v >= MIN_ASSETS)
        m = json.loads(fd.sec_get(fd.TICKERS_URL, ua))
        ticker = {}
        for v in m.values():
            ticker.setdefault(int(v["cik_str"]), v["ticker"].upper())
        keys = {(ticker.get(c) or "CIK%d" % c): c for c in ciks}
        say("%d companies with $%dM of assets or more (%d on the current ticker list): SEC numbers..." % (
            len(keys), MIN_ASSETS / 1e6, sum(1 for c in ciks if c in ticker)))
        facts = load_qfacts(keys, ua, a.cache, stamp, say)
        listed = sorted(k for k in facts if not k.startswith("CIK"))
        say("Prices for %d listed companies..." % len(listed))
        series, splits = load_prices(listed, a.cache, now, a.workers, say)
        mdy = ly._getter(argparse.Namespace(cache=a.cache, no_cache=False, offline=None), now)("MDY", "10y")
        no_px = {k: keys[k] for k in facts if k not in series}
        say("Why %d companies have no prices (SEC submissions)..." % len(no_px))
        fates = md.load_fates(no_px, ua, a.cache, today, say)
        say("Scoring every company, every month...")
        doc = study(series, splits, facts, fates, mdy)
        doc["filers"] = len(keys)
    except (MQError, md.MDError, fd.FDError, ly.LYError, scan.ScanError) as e:
        print("midquality.py: %s" % e, file=sys.stderr)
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
