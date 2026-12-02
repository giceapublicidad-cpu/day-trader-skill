#!/usr/bin/env python3
"""Mid caps, step 3: short interest. Standard library only.

    SEC_USER_AGENT="Name email" python3 midshort.py backtest         # ~1 hour cold

Data: FINRA's consolidated short interest (api.finra.org, public, no key): every exchange-listed
stock, twice a month, from 2018. Each record is known 12 calendar days after its settlement date
(FINRA publishes about 7 business days after). Shares outstanding from SEC (point in time).

Each month end, for each stock of a size band (midcaps.py) with its latest known record, at most
45 days old:
  short_pct      shares sold short / shares outstanding
  days_to_cover  shares sold short / average daily volume (FINRA's own figure)
  short_rise     short_pct now minus short_pct six records (about three months) earlier

Hypotheses, written before any result (monthly rebalancing, equal weight, excess over the average
stock of the band with a record, after round-trip costs x turnover: 0.30 / 0.20 / 0.10 %):
  H1 high_short    the top tenth by short_pct does WORSE than the band average
  H2 high_dtc      the top tenth by days to cover does WORSE
  H3 short_rise    the top tenth by the rise in short_pct does WORSE
  low_short (the bottom tenth) and low_minus_high (low_short minus high_short) are shown too.
Profiting from H1-H3 means selling short, which costs a borrow fee that is often high for
exactly these stocks and is NOT counted here; their practical use is as a filter (what to avoid).

Survivorship: symbols FINRA lists that Yahoo no longer prices are found by the issuer CIK of their
Form 4s, sized by their public float, and count as the band average except in the month they ended
(+15 % acquired, -30 % failed or unknown; pessimistic: -30 % every end), as in midquality.py.
t over months; verdict rules of techniques.py on the realistic series, in sample = the first two
thirds of the months, out of sample = the last third. Not financial advice.
"""

import argparse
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
    spec = importlib.util.spec_from_file_location("ms_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ly = _load("layers")
fx = _load("factors")
fd = _load("fundamentals")
md = _load("midcaps")
mq = _load("midquality")
ins = _load("insiders")
tq = _load("techniques")
scan = ly.scan

API = "https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest"
KNOWN_AFTER = 12            # calendar days from settlement to publication
MAX_AGE = 45
PORTFOLIOS = ["high_short", "high_dtc", "short_rise", "low_short", "low_minus_high"]
DIRECTION = {"high_short": -1, "high_dtc": -1, "short_rise": -1, "low_short": 1, "low_minus_high": 1}
PORT_ES = {"high_short": "Más vendidas en corto (décimo superior)", "high_dtc": "Más días para cubrir",
           "short_rise": "Mayor aumento de las ventas en corto", "low_short": "Menos vendidas en corto",
           "low_minus_high": "Menos vendidas menos más vendidas"}
MIN_MEMBERS = 50
NOTE = ("FINRA short interest from 2018; stocks Yahoo no longer prices stay in the test (realistic and pessimistic "
        "scenarios); borrow fees for selling short are not counted; free unofficial prices. Not financial advice.")


class MSError(Exception):
    pass


# ---------------------------------------------------------------- FINRA

_lock, _last = threading.Lock(), [0.0]


def finra_post(body, tries=4):
    """POST a query to FINRA's API -> list of rows (dicts). At most 4 calls a second."""
    data = json.dumps(body).encode()
    for k in range(tries):
        with _lock:
            wait = _last[0] + 0.25 - time.time()
            if wait > 0:
                time.sleep(wait)
            _last[0] = time.time()
        req = urllib.request.Request(API, data=data, headers={"Content-Type": "application/json",
                                                              "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                text = r.read().decode("utf-8")
            return json.loads(text) if text.strip() else []
        except (urllib.error.URLError, OSError, ValueError) as e:
            if isinstance(e, urllib.error.HTTPError) and e.code in (400, 401, 403, 404):
                raise MSError("FINRA refused the query: %s" % e)
            time.sleep(2 * (k + 1))
    raise MSError("FINRA kept failing")


def settlement_dates(start, end, cache):
    """The settlement dates between start and end: one query per half month (cached)."""
    p = os.path.join(cache, "finra-dates.json")
    known = {}
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            known = json.load(fh)
    out = []
    d = datetime.date(start.year, start.month, 1)
    while d <= end:
        nxt = datetime.date(d.year + d.month // 12, d.month % 12 + 1, 1)
        for a, b in ((d, d.replace(day=20)), (d.replace(day=21), nxt - datetime.timedelta(days=1))):
            key = a.isoformat()
            if key not in known or (end - b).days < 30:          # recent windows: ask again
                rows = finra_post({"limit": 1, "fields": ["settlementDate"],
                                   "dateRangeFilters": [{"fieldName": "settlementDate", "startDate": a.isoformat(),
                                                         "endDate": b.isoformat()}]})
                known[key] = rows[0]["settlementDate"] if rows else None
            if known[key]:
                out.append(datetime.date.fromisoformat(known[key]))
        d = nxt
    os.makedirs(cache, exist_ok=True)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(known, fh)
    return sorted(set(x for x in out if start <= x <= end))


def norm(sym):
    return sym.strip().upper().replace(".", "-").replace("/", "-")


def records(day, cache):
    """[[symbol, short shares, days to cover]] of exchange-listed stocks for one settlement date (cached)."""
    p = os.path.join(cache, "finra-si-%s.json.gz" % day.isoformat())
    if os.path.exists(p):
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    out, off = [], 0
    while True:
        rows = finra_post({"limit": 5000, "offset": off,
                           "fields": ["symbolCode", "marketClassCode", "currentShortPositionQuantity",
                                      "daysToCoverQuantity"],
                           "compareFilters": [{"compareType": "EQUAL", "fieldName": "settlementDate",
                                               "fieldValue": day.isoformat()}]})
        for r in rows:
            if (r.get("marketClassCode") or "OTC") != "OTC" and r.get("symbolCode") and \
                    r.get("currentShortPositionQuantity") is not None:
                out.append([norm(r["symbolCode"]), float(r["currentShortPositionQuantity"]),
                            float(r["daysToCoverQuantity"]) if r.get("daysToCoverQuantity") is not None else None])
        if len(rows) < 5000:
            break
        off += 5000
    os.makedirs(cache, exist_ok=True)
    with gzip.open(p, "wt", encoding="utf-8") as fh:
        json.dump(out, fh)
    return out


def by_symbol(dated):
    """{settlement date: rows} -> {symbol: [(settlement date, short shares, days to cover)]} sorted."""
    out = {}
    for d in sorted(dated):
        for sym, q, dtc in dated[d]:
            out.setdefault(sym, []).append((d, q, dtc))
    return out


def known_at(recs, t, F):
    """{"short_pct", "days_to_cover", "short_rise"} as of t from one stock's records and SEC facts, or None."""
    ok = [r for r in recs if r[0] + datetime.timedelta(days=KNOWN_AFTER) <= t]
    if not ok or (t - ok[-1][0]).days > MAX_AGE + KNOWN_AFTER:
        return None
    d, q, dtc = ok[-1]
    sh = fd.shares_at(F, d) if F else None
    if not sh or sh <= 0:
        return None
    pct = q / sh
    if pct > 1.5:                                            # a share-count mismatch, not a real position
        return None
    rise = None
    if len(ok) >= 7:
        d0, q0, _ = ok[-7]
        sh0 = fd.shares_at(F, d0)
        if sh0 and 60 <= (d - d0).days <= 120:
            rise = pct - q0 / sh0
    return {"short_pct": pct, "days_to_cover": dtc, "short_rise": rise}


# ---------------------------------------------------------------- portfolios

def select(members):
    """{portfolio: [member indexes]}: tenths of each measure within one band and month."""
    out = {}

    def tenth(field, top):
        xs = [(m[field], j) for j, m in enumerate(members) if m.get(field) is not None]
        if len(xs) < 20:
            return []
        xs.sort(reverse=top)
        return [j for _, j in xs[:len(xs) // 10]]
    out["high_short"] = tenth("short_pct", True)
    out["low_short"] = tenth("short_pct", False)
    out["high_dtc"] = tenth("days_to_cover", True)
    out["short_rise"] = tenth("short_rise", True)
    return out


def study(series, splits, facts, si, fates, mdy):
    """series/splits by symbol (priced); facts by symbol; si = by_symbol(...); fates for unpriced symbols."""
    P = {s: mq.parse(F) for s, F in facts.items()}
    mend = fx.month_end_index(mdy["d"])
    keys = sorted(mend)
    dates, mdy_next = {}, {}
    for a, b in zip(keys, keys[1:]):
        dates[a] = (mdy["d"][mend[a]], mdy["d"][mend[b]])
        mdy_next[a] = mdy["c"][mend[b]] / mdy["c"][mend[a]] - 1
    cells = {}
    for sym, b in series.items():
        if sym not in facts or sym not in si:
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
            k = known_at(si[sym], t, facts[sym])
            if k is None:
                continue
            k.update({"sym": sym, "r": e["next"]})
            cells.setdefault((band, key), []).append(k)
    unpriced = [s for s in facts if s not in series and s in si]
    for sym in unpriced:
        for key, (t, t_next) in dates.items():
            band = md.band_of(mq.float_at(P[sym], t))
            if not band:
                continue
            k = known_at(si[sym], t, facts[sym])
            if k is None:
                continue
            real, pess = mq.month_end_scenarios(fates.get(sym), t, t_next)
            k.update({"sym": sym, "r": None, "real": real, "pess": pess})
            cells.setdefault((band, key), []).append(k)
    series_out, held = {}, {}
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
        rows = {}
        for p, idx in select(mem).items():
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
                       "mdy": statistics.mean(pr) - mdy_next[key] - cost, "n": len(idx),
                       "unpriced": len(idx) - len(pr), "turnover": turnover,
                       "level": statistics.median(mem[j]["short_pct"] for j in idx)}
        if "low_short" in rows and "high_short" in rows:
            lo, hi = rows["low_short"], rows["high_short"]
            rows["low_minus_high"] = {k: lo[k] - hi[k] for k in ("priced", "real", "pess")}
            rows["low_minus_high"].update({"mdy": None, "n": lo["n"] + hi["n"], "unpriced": lo["unpriced"] + hi["unpriced"],
                                           "turnover": (lo["turnover"] + hi["turnover"]) / 2, "level": None})
        for p, r in rows.items():
            r.update({"date": dates[key][0], "members": len(mem)})
            series_out.setdefault((p, band), []).append(r)
    out, years_all = {}, set()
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
            lv = [r["level"] for r in rs if r["level"] is not None]
            res = {"months": len(rs), "from": rs[0]["date"].isoformat(), "to": rs[-1]["date"].isoformat(),
                   "priced": stat([r["priced"] for r in rs]), "realistic": stat(real),
                   "pessimistic": stat([r["pess"] for r in rs]), "in": stat(real[:cut]), "oos": stat(real[cut:]),
                   "names": round(statistics.mean(r["n"] for r in rs), 1),
                   "unpriced_names": round(statistics.mean(r["unpriced"] for r in rs), 1),
                   "band_members": round(statistics.mean(r["members"] for r in rs), 1),
                   "turnover": round(statistics.mean(r["turnover"] for r in rs), 3),
                   "median_short_pct": round(statistics.median(lv) * 100, 2) if lv else None}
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
            res["verdict"] = tq.verdict(DIRECTION[p], dict(res["realistic"], dates=len(rs)), [res["in"], res["oos"]],
                                        list(ys.values()))
            out[p][band] = res
    return {"created_by": "trader-timemachine/midshort", "portfolios": out, "years": sorted(years_all),
            "priced_companies": sum(1 for s in series if s in si), "unpriced_companies": len(unpriced),
            "costs_pct": md.COST, "note": NOTE}


def report(doc):
    yrs = [str(y) for y in doc["years"]]
    L = ["Short interest by company size, monthly, %d priced and %d unpriced stocks. Excess per MONTH over the "
         "average stock of the band, after costs, %%. The verdict reads each portfolio in its expected direction "
         "(the 'high' ones should LOSE: REVERSED means they won)." % (doc["priced_companies"],
                                                                     doc["unpriced_companies"]), ""]
    for p in PORTFOLIOS:
        L += ["== %s (%s), expected %s" % (p, PORT_ES[p], "worse" if DIRECTION[p] < 0 else "better"),
              "%-6s %6s %6s %7s | %-14s | %-14s | %-8s | %-14s | %-14s | %-14s | %s | %s" % (
                  "size", "months", "names", "short%", "priced (t)", "realistic (t)", "pessim.", "in sample",
                  "out of sample", "vs MDY (t)", " ".join("%5s" % y[2:] for y in yrs), "verdict")]
        for band, _, _ in md.BANDS:
            r = doc["portfolios"][p][band]
            if "realistic" not in r:
                L.append("%-6s %6d  too few" % (band, r["months"]))
                continue

            def c(s):
                return "%+6.2f (%+5.1f)" % (s["mean"], s["t"] or 0) if s else "n/a"
            ys = " ".join("%+5.2f" % r["by_year"][y] if y in r["by_year"] else "    ." for y in yrs)
            lvl = "%6.1f%%" % r["median_short_pct"] if r.get("median_short_pct") is not None else "      ."
            L.append("%-6s %6d %6.0f %7s | %s | %s | %+8.2f | %s | %s | %-14s | %s | %s" % (
                band, r["months"], r["names"], lvl, c(r["priced"]), c(r["realistic"]), r["pessimistic"]["mean"],
                c(r["in"]), c(r["oos"]), c(r.get("vs_mdy")), ys, r["verdict"]))
        L.append("")
    L += ["short% = the median share of the stock sold short in the portfolio; realistic = stocks without prices count "
          "as the band average except in the month they ended: +15 % if acquired, -30 % if failed or unknown; "
          "pessimistic = -30 % for every end. Borrow fees are not counted.", doc["note"]]
    return L


def main(argv=None):
    ap = argparse.ArgumentParser(description="Mid caps, step 3: short interest (trader-timemachine).")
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
        say("FINRA settlement dates...")
        days = settlement_dates(datetime.date(2018, 1, 1), today, a.cache)
        say("%d dates (%s to %s): short interest..." % (len(days), days[0], days[-1]))
        dated = {}
        for n, d in enumerate(days):
            dated[d] = records(d, a.cache)
            if (n + 1) % 25 == 0:
                say("  %d of %d" % (n + 1, len(days)))
        si = by_symbol(dated)
        m = json.loads(fd.sec_get(fd.TICKERS_URL, ua))
        cik = {}
        for v in m.values():
            cik.setdefault(norm(v["ticker"]), int(v["cik_str"]))
        listed = set(cik)
        trades = ins.load_trades(2017, today, ua, a.cache, say)
        for sym, c in md.issuer_ciks(trades).items():
            cik.setdefault(norm(sym), int(c))
        keys = {s: cik[s] for s in si if s in cik}
        say("%d of %d FINRA symbols matched to a company (%d listed today): SEC numbers..." % (
            len(keys), len(si), sum(1 for s in keys if s in listed)))
        facts = mq.load_qfacts(keys, ua, a.cache, stamp, say)
        pr = sorted(s for s in facts if s in listed)
        say("Prices for %d listed companies..." % len(pr))
        series, splits = mq.load_prices(pr, a.cache, now, a.workers, say)
        mdy = ly._getter(argparse.Namespace(cache=a.cache, no_cache=False, offline=None), now)("MDY", "10y")
        no_px = {s: keys[s] for s in facts if s not in series}
        say("Why %d companies have no prices (SEC submissions)..." % len(no_px))
        fates = md.load_fates(no_px, ua, a.cache, today, say)
        say("Every stock, every month...")
        doc = study(series, splits, facts, si, fates, mdy)
        doc["finra_dates"] = len(days)
        doc["finra_symbols"] = len(si)
    except (MSError, mq.MQError, md.MDError, fd.FDError, ins.INError, ly.LYError, scan.ScanError) as e:
        print("midshort.py: %s" % e, file=sys.stderr)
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
