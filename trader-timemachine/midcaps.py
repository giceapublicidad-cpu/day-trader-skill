#!/usr/bin/env python3
"""Mid-cap stocks: does what works in large stocks work better where fewer analysts look?
Standard library only. Step 1: insider purchases by company size.

    SEC_USER_AGENT="Name email" python3 midcaps.py insiders            # 2016 to now, ~40 minutes cold

Company size on the filing day = the shares outstanding then (SEC, point in time) x the price
actually quoted that day (Yahoo's split-adjusted closes turned back with its split events). Bands,
written down before any result:
  small   $300 million to $2 billion
  mid     $2 billion to $10 billion
  large   over $10 billion
Liquidity floor: $1 million a day traded over 3 months, price $2 or more.

Signals (insiders.py): any open-market purchase (the main one), a purchase by the CEO or CFO, and
3 or more insiders buying within 30 days (the research says both matter more in smaller firms).
Each from the next open after the filing, at 20 and 60 sessions:
  excess    against every liquid stock in the test over the same days (the yardstick of insiders.py)
  vs MDY    against the S&P 400 mid-cap ETF over the same days (did it beat simply holding mid caps?)
after round-trip costs of 0.10 % (large), 0.20 % (mid), 0.30 % (small). Year by year, t over filing
dates, the verdict rules of techniques.py.

Survivorship: a purchase in a company Yahoo no longer prices (often delisted) is sized with the
Form 4's own price (the company found by its issuer CIK, which survives delistings). Its fate comes
from its SEC submissions: still reporting, acquired (merger proxy, tender offer, 8-K item 2.01),
failed (8-K item 1.03 bankruptcy or 3.01 delisting notice without merger evidence), or unknown; the
end date from Form 25/15 or its last report. Two 60-session scenarios:
  realistic    0 (the market) unless the company ended within 90 days of the purchase: +15 % if
               acquired, -30 % if it failed or the cause is unknown
  pessimistic  every one of them lost 30 %
A result that only holds without them is not trusted. Not financial advice.
"""

import argparse
import bisect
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
    spec = importlib.util.spec_from_file_location("md_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ly = _load("layers")
fx = _load("factors")
fd = _load("fundamentals")
ins = _load("insiders")
tq = _load("techniques")
scan = ly.scan

BANDS = [("small", 300e6, 2e9), ("mid", 2e9, 10e9), ("large", 10e9, float("inf"))]
BAND_ES = {"small": "Pequeñas (300 M a 2.000 M USD)", "mid": "Medianas (2.000 M a 10.000 M USD)",
           "large": "Grandes (más de 10.000 M USD)"}
COST = {"small": 0.30, "mid": 0.20, "large": 0.10}
SIGNALS = ["any_purchase", "ceo_cfo_purchase", "cluster_3_insiders"]
HORIZONS = (20, 60)
DELIST_LOSS = -30.0
NOTE = ("Stocks Yahoo no longer prices are counted and given a pessimistic -30 % at 60 sessions; free unofficial "
        "prices. Not financial advice.")


class MDError(Exception):
    pass


def band_of(mcap):
    if mcap is None:
        return None
    for name, lo, hi in BANDS:
        if lo <= mcap < hi:
            return name
    return None


def issuer_ciks(trades):
    """{symbol: the issuer CIK of its latest Form 4}: it survives delistings and ticker changes."""
    out = {}
    for row in trades:
        if len(row) >= 9 and row[8]:
            out[row[0]] = row[8]
    return out


def load_facts_by_cik(ciks, ua, cache, today, say=None):
    """{symbol: compact SEC facts} for {symbol: CIK}, with the same per-company cache as fundamentals.py."""
    import concurrent.futures as cf
    out = {}

    def one(item):
        sym, c = item
        p = os.path.join(cache, "sec-%010d-%s.json.gz" % (c, today)) if cache else None
        if p and os.path.exists(p):
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                return sym, json.load(fh)
        try:
            F = fd.extract(json.loads(fd.sec_get(fd.FACTS_URL % c, ua)))
        except (fd.FDError, ValueError):
            return sym, None
        if p:
            os.makedirs(cache, exist_ok=True)
            with gzip.open(p, "wt", encoding="utf-8") as fh:
                json.dump(F, fh)
        return sym, F
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        for n, (sym, F) in enumerate(ex.map(one, sorted(ciks.items()))):
            if F:
                out[sym] = F
            if say and (n + 1) % 500 == 0:
                say("  SEC by CIK: %d of %d" % (n + 1, len(ciks)))
    return out


MERGER_FORMS = {"DEFM14A", "DEFM14C", "PREM14A", "PREM14C", "SC 14D9", "SC TO-T", "SC 14D9/A", "SC TO-T/A"}
END_FORMS = {"25-NSE", "25", "15-12B", "15-12G", "15-15D", "15F-12B", "15F-12G"}
REPORTS = {"10-Q", "10-K", "10-K405", "20-F", "40-F"}
WINDOW_DAYS = 90               # calendar days after the filing: about 60 sessions
ACQUIRED_GAIN = 15.0           # a typical takeover premium earned inside the window
FAILED_LOSS = -30.0            # the usual delisting loss in the research


def fate(sub, today):
    """A company's end from its SEC submissions: {"cause": alive / acquired / failed / unknown, "end": date or None}.
    Merger evidence wins over a delisting notice (acquired companies file 8-K item 3.01 too)."""
    rows = []
    blocks = [sub.get("filings", {}).get("recent", {})] + sub.get("_older", [])
    for b in blocks:
        for f, d, it in zip(b.get("form", []), b.get("filingDate", []), b.get("items", [""] * len(b.get("form", [])))):
            try:
                rows.append((f, datetime.date.fromisoformat(d), it or ""))
            except ValueError:
                continue
    if not rows:
        return {"cause": "unknown", "end": None}
    last_report = max((d for f, d, _ in rows if f in REPORTS), default=None)
    if last_report and (today - last_report).days <= 400:
        return {"cause": "alive", "end": None}
    ends = [d for f, d, _ in rows if f in END_FORMS]
    end = max(ends) if ends else (last_report + datetime.timedelta(days=100) if last_report else max(d for _, d, _ in rows))
    near = [(f, d, it) for f, d, it in rows if (end - d).days <= 365 and d <= end + datetime.timedelta(days=30)]
    if any(f in MERGER_FORMS for f, _, _ in near) or any(f == "8-K" and "2.01" in it for f, _, it in near):
        cause = "acquired"
    elif any(f == "8-K" and ("1.03" in it or "3.01" in it) for f, _, it in near):
        cause = "failed"
    else:
        cause = "unknown"
    return {"cause": cause, "end": end.isoformat()}


def scenario_excess(f, filed):
    """The 60-session excess assumed for a purchase in a company Yahoo no longer prices."""
    if not f or f["cause"] == "alive" or not f.get("end"):
        return 0.0
    end = datetime.date.fromisoformat(f["end"])
    if not 0 <= (end - filed).days <= WINDOW_DAYS:
        return 0.0                                     # it still traded normally through the window
    return ACQUIRED_GAIN if f["cause"] == "acquired" else FAILED_LOSS


def load_fates(ciks, ua, cache, today, say=None):
    """{symbol: fate} for {symbol: CIK}, from SEC submissions (with the older pages), cached for the day."""
    import concurrent.futures as cf
    out = {}

    def one(item):
        sym, c = item
        p = os.path.join(cache, "secfate-%010d-%s.json" % (c, today.isoformat())) if cache else None
        if p and os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as fh:
                    return sym, json.load(fh)
            except (OSError, ValueError):
                pass                                         # a damaged file: ask again
        try:
            sub = json.loads(fd.sec_get("https://data.sec.gov/submissions/CIK%010d.json" % c, ua))
            sub["_older"] = [json.loads(fd.sec_get("https://data.sec.gov/submissions/" + f["name"], ua))
                             for f in sub.get("filings", {}).get("files", [])]
        except (fd.FDError, ValueError):
            return sym, None
        f = fate(sub, today)
        if p:
            os.makedirs(cache, exist_ok=True)
            tmp = "%s.%d.tmp" % (p, threading.get_ident())
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(f, fh)
            os.replace(tmp, p)                               # two symbols of one company never clash
        return sym, f
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        for n, (sym, f) in enumerate(ex.map(one, sorted(ciks.items()))):
            if f:
                out[sym] = f
            if say and (n + 1) % 500 == 0:
                say("  SEC fates: %d of %d" % (n + 1, len(ciks)))
    return out


def purchase_prices(trades):
    """{(symbol, filing date): value-weighted average price of the open-market purchases}."""
    acc = {}
    for row in trades:
        if row[2] != "P" or len(row) < 8 or not row[7]:
            continue
        k = (row[0], datetime.date.fromisoformat(row[1]))
        v = acc.setdefault(k, [0.0, 0.0])
        v[0] += row[3]
        v[1] += row[3] / row[7]
    return {k: val / sh for k, (val, sh) in acc.items() if sh > 0}


def study(series, splits, facts, ev, prices, mdy, horizon=60, fates=None):
    """series/splits/facts by symbol; ev = insiders.events; prices = purchase_prices; mdy = bars."""
    preps = {s: ins.prepare(b) for s, b in series.items()}
    base = ins.baseline(series, preps)
    raw = {s: fd.unadjust(b["d"], b["c"], splits.get(s, [])) for s, b in series.items()}
    agg, fired, missing, realistic, causes = {}, {}, {}, {}, {}
    fates = fates or {}
    vs_mdy = {}
    for (sym, d), sigs in ev.items():
        sigs = [x for x in SIGNALS if x in sigs]
        if not sigs:
            continue
        F = facts.get(sym)
        sh = fd.shares_at(F, d) if F else None
        b = series.get(sym)
        if b is None:
            p = prices.get((sym, d))
            band = band_of(p * sh) if p and sh else None
            if band:
                f = fates.get(sym)
                x = scenario_excess(f, d)
                for sg in sigs:
                    missing[(sg, band)] = missing.get((sg, band), 0) + 1
                    realistic.setdefault((sg, band), []).append(x)
                    ck = (sg, band, (f or {}).get("cause", "unknown"))
                    causes[ck] = causes.get(ck, 0) + 1
            continue
        k = bisect.bisect_right(b["d"], d) - 1
        if k < 63 or k + max(HORIZONS) + 1 >= len(b["c"]):
            continue
        dv = preps[sym]["dv63"][k]
        if b["c"][k] < ins.MIN_PRICE or dv is None or dv < ins.SMALL_DV:
            continue
        band = band_of(raw[sym][k] * sh) if sh else None
        if not band:
            continue
        km = bisect.bisect_right(mdy["d"], b["d"][k]) - 1
        for sg in sigs:
            fired[(sg, band)] = fired.get((sg, band), 0) + 1
            for h in HORIZONS:
                r = ins.forward(b, k, h)
                bl = base.get((b["d"][k], h))
                if r is None or bl is None:
                    continue
                net = r - bl - COST[band]
                key = (sg, band, h, b["d"][k])
                a = agg.setdefault(key, [0.0, 0])
                a[0] += net
                a[1] += 1
                if 0 <= km and km + h < len(mdy["c"]) and km + 1 < len(mdy["o"]):
                    m = (mdy["c"][km + h] / mdy["o"][km + 1] - 1) * 100
                    vs_mdy.setdefault((sg, band, h), []).append(r - m - COST[band])
    grouped = {}
    for (sg, band, h, d), (sm, n) in agg.items():
        grouped.setdefault((sg, band, h), []).append((d, sm / n, sm, n))
    years = sorted({d.year for (_, _, _, d) in agg}) if agg else []
    mid_year = years[len(years) // 2] if years else None
    out = {}
    for sg in SIGNALS:
        out[sg] = {}
        for band, _, _ in BANDS:
            res = {"events": fired.get((sg, band), 0), "no_prices": missing.get((sg, band), 0), "by_h": {},
                   "causes": {c: causes.get((sg, band, c), 0) for c in ("alive", "acquired", "failed", "unknown")}}
            for h in HORIZONS:
                pdl = grouped.get((sg, band, h), [])
                xs = [x for _, x, _, _ in pdl]
                if len(xs) < 3:
                    res["by_h"][str(h)] = {"dates": len(xs)}
                    continue
                t = fx.tstat(xs)
                st = {"dates": len(xs), "mean": round(statistics.mean(xs), 3), "t": round(t, 2) if t is not None else None}
                vm = vs_mdy.get((sg, band, h), [])
                if vm:
                    st["vs_mdy"] = round(statistics.mean(vm), 3)
                if h == 60:
                    ev_sum = sum(s for _, _, s, _ in pdl)
                    ev_n = sum(n for _, _, _, n in pdl)
                    m = res["no_prices"]
                    st["event_mean"] = round(ev_sum / ev_n, 3) if ev_n else None
                    st["pessimistic"] = round((ev_sum + m * DELIST_LOSS) / (ev_n + m), 3) if ev_n + m else None
                    rx = realistic.get((sg, band), [])
                    st["realistic"] = round((ev_sum + sum(rx)) / (ev_n + len(rx)), 3) if ev_n + len(rx) else None
                    st["missing_in_window"] = sum(1 for x in rx if x != 0)
                if h == horizon:
                    halves = [{"mean": round(statistics.mean(p), 3) if p else None}
                              for p in ([x for d, x, _, _ in pdl if d.year < mid_year],
                                        [x for d, x, _, _ in pdl if d.year >= mid_year])]
                    ys = {}
                    for y in years:
                        py = [x for d, x, _, _ in pdl if d.year == y]
                        if len(py) >= 5:
                            ys[str(y)] = round(statistics.mean(py), 3)
                    res["by_year"] = ys
                    res["verdict"] = tq.verdict(1, st, halves, list(ys.values()))
                res["by_h"][str(h)] = st
            out[sg][band] = res
    return {"created_by": "trader-timemachine/midcaps", "horizon": horizon, "years": years, "signals": out,
            "costs_pct": COST, "stocks": len(series), "note": NOTE}


def report(doc):
    yrs = [str(y) for y in doc["years"]]
    L = ["Insider purchases by company size (point-in-time market value), %s to %s, %d stocks with prices. Excess "
         "over all liquid stocks after costs, %%; vs MDY = against the mid-cap ETF." % (yrs[0], yrs[-1], doc["stocks"]),
         ""]
    for sg in SIGNALS:
        L += ["== %s" % sg, "%-6s %7s %7s | %-24s | %-46s | %s | %s" % (
            "size", "events", "no px", "20d: excess (t) vs MDY", "60d: excess (t) vs MDY | realistic | pessimistic",
            " ".join("%5s" % y[2:] for y in yrs), "verdict (60d)")]
        for band, _, _ in BANDS:
            r = doc["signals"][sg][band]
            c20, c60 = r["by_h"].get("20", {}), r["by_h"].get("60", {})
            cell20 = ("%+5.2f (%+.1f) %+5.2f" % (c20["mean"], c20["t"] or 0, c20.get("vs_mdy", 0))) if "mean" in c20 else "n/a"
            cell60 = ("%+5.2f (%+.1f) %+5.2f | %+5.2f | %+6.2f" % (
                c60["mean"], c60["t"] or 0, c60.get("vs_mdy", 0), c60.get("realistic") or 0,
                c60.get("pessimistic") or 0)) if "mean" in c60 else "n/a"
            ys = " ".join("%+5.1f" % r.get("by_year", {})[y] if y in r.get("by_year", {}) else "    ." for y in yrs)
            L.append("%-6s %7s %7s | %-24s | %-46s | %s | %s" % (band, "{:,}".format(r["events"]),
                                                               "{:,}".format(r["no_prices"]), cell20, cell60, ys,
                                                               r.get("verdict", "n/a")))
        for band, _, _ in BANDS:
            r = doc["signals"][sg][band]
            c = r.get("causes", {})
            if r["no_prices"]:
                L.append("   %-6s without prices: %d still reporting, %d acquired, %d failed, %d unknown; %d ended "
                         "within 90 days of the purchase" % (band, c.get("alive", 0), c.get("acquired", 0),
                                                             c.get("failed", 0), c.get("unknown", 0),
                                                             r["by_h"].get("60", {}).get("missing_in_window", 0)))
        L.append("")
    L += ["realistic = companies without prices count as the market (0) unless they ended within 90 days of the "
          "purchase: +15 % if acquired, -30 % if they failed or the cause is unknown.",
          "no px = purchases in companies Yahoo no longer prices (sized with the Form 4 price); pessimistic = the 60-"
          "session average if each of them lost 30 %.", doc["note"]]
    return L


def main(argv=None):
    ap = argparse.ArgumentParser(description="Mid-cap studies (trader-timemachine).")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("insiders")
    p.add_argument("--from-year", type=int, default=2016)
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
        trades = ins.load_trades(a.from_year, today, ua, a.cache, say)
        ev = ins.events(trades)
        prices = purchase_prices(trades)
        syms = sorted({s for (s, _), sg in ev.items() if any(x in sg for x in SIGNALS)})
        say("Purchases in %d companies: SEC numbers (shares outstanding)..." % len(syms))
        facts, _ = fd.load_sec(syms, ua, a.cache, today.isoformat(), 4, say)
        ciks = issuer_ciks(trades)
        gone = {sx: ciks[sx] for sx in syms if sx not in facts and sx in ciks}
        say("%d companies are not on SEC's current ticker list (delisted, acquired or renamed): reading them by "
            "CIK, to size them..." % len(gone))
        facts_gone = load_facts_by_cik(gone, ua, a.cache, today.isoformat(), say)
        say("Prices with split events for %d companies..." % len(facts))   # only listed ones can have prices

        def one(sym):
            p = os.path.join(a.cache, "%s-10y-1d-splits-%s.json.gz" % (ly._safe(sym), today.isoformat()))
            if os.path.exists(p):
                with gzip.open(p, "rt", encoding="utf-8") as fh:
                    text = fh.read()
            else:
                text = scan.yahoo_get(ly.chart_path(sym, "10y") + "&events=split")
                os.makedirs(a.cache, exist_ok=True)
                with gzip.open(p, "wt", encoding="utf-8") as fh:
                    fh.write(text)
            return ly.bars_from_chart(text, sym, now), fd.split_events(text)
        series, splits = {}, {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as ex:
            futs = {ex.submit(one, s): s for s in facts}
            for n, f in enumerate(concurrent.futures.as_completed(futs)):
                try:
                    b, sp = f.result()
                except (ly.LYError, scan.ScanError):
                    continue
                if len(b["c"]) >= 150:
                    series[futs[f]], splits[futs[f]] = b, sp
                if (n + 1) % 500 == 0:
                    say("  %d of %d" % (n + 1, len(facts)))
        mdy = ly._getter(argparse.Namespace(cache=a.cache, no_cache=False, offline=None), now)("MDY", "10y")
        no_px = {sx: ciks[sx] for sx in set(gone) | (set(facts) - set(series)) if sx in ciks}
        say("Why %d companies have no prices (SEC submissions)..." % len(no_px))
        fates = load_fates(no_px, ua, a.cache, today, say)
        doc = study(series, splits, dict(facts_gone, **facts), ev, prices, mdy, fates=fates)
        doc["not_on_current_list"] = len(gone)
        doc["sized_by_cik"] = len(facts_gone)
    except (MDError, fd.FDError, ins.INError, ly.LYError, scan.ScanError) as e:
        print("midcaps.py: %s" % e, file=sys.stderr)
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
