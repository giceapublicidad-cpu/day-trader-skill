#!/usr/bin/env python3
"""Do company insiders' own trades tell where the stock goes next? Standard library only.

    SEC_USER_AGENT="Name email" python3 insiders.py backtest            # 2016 to now, all US issuers
    python3 insiders.py backtest --from-year 2019 --horizon 60

Data: the SEC's quarterly Insider Transactions Data Sets (every Form 4, from
https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/YYYYqN_form345.zip),
cached in trader/cache. Open-market purchases are transaction code P (acquired); open-market
sales are code S (disposed). The filing's AFF10B5ONE flag says a trade was made under a
pre-arranged 10b5-1 plan, which carries no news, so those sales are left out of the sale signals.

An event is a stock and the day the Form 4 was FILED (the day the public could know). It is
bought at the next session's open and judged 5, 20 or 60 sessions later against the average of
every liquid stock in the test over the same days (so a rising market gives no credit), after
round-trip costs: 0.10 % for large stocks ($10 million a day or more traded over 3 months),
0.30 % for small ones ($1 to $10 million a day). Price $2 or more.

Signals (BUY unless said):
  any_purchase             an open-market purchase by any insider
  purchase_over_100k       purchases of $100,000 or more in the filing
  ceo_cfo_purchase         a purchase by the chief executive or the chief financial officer
  director_purchase        a purchase by a director who is not an officer
  cluster_3_insiders       a purchase that makes 3 or more different insiders buying the stock
                           within 30 days
  purchase_after_drop      a purchase after the stock fell 15 % or more in the 20 sessions before
  sale_over_1m (SELL)      sales of $1 million or more NOT under a 10b5-1 plan
  cluster_3_sellers (SELL) 3 or more different insiders selling (not under a plan) within 30 days

Per signal, size and horizon: the average excess, a t-statistic over filing dates (the events of
one day are averaged first), year by year, and the same verdict rules as techniques.py (WORKS needs
|t| >= 3, the same sign in both halves of the years and in 70 % of the years).
Limits: stocks Yahoo no longer has (delisted) are missing, which flatters the past; insiders
file up to 2 business days late. Not financial advice.
"""

import argparse
import concurrent.futures
import csv
import datetime
import gzip
import importlib.util
import io
import json
import os
import statistics
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("in_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ly = _load("layers")
fx = _load("factors")
fd = _load("fundamentals")
tq = _load("techniques")
scan = ly.scan

URL = "https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/%dq%d_form345.zip"
HORIZONS = (5, 20, 60)
SIGNALS = ["any_purchase", "purchase_over_100k", "ceo_cfo_purchase", "director_purchase", "cluster_3_insiders",
           "purchase_after_drop", "sale_over_1m", "cluster_3_sellers"]
DIRECTION = {k: (-1 if k in ("sale_over_1m", "cluster_3_sellers") else 1) for k in SIGNALS}
SIGNAL_ES = {"any_purchase": "Cualquier compra de un directivo", "purchase_over_100k": "Compras de 100.000 USD o más",
             "ceo_cfo_purchase": "Compra del director general (CEO) o financiero (CFO)",
             "director_purchase": "Compra de un consejero (no ejecutivo)",
             "cluster_3_insiders": "3 o más directivos comprando en 30 días",
             "purchase_after_drop": "Compra tras una caída del 15 % o más",
             "sale_over_1m": "Venta voluntaria de 1 millón USD o más",
             "cluster_3_sellers": "3 o más directivos vendiendo en 30 días"}
MIN_PRICE = 2.0
MAX_TRADE = 5e9
RANK = {"ceo_cfo": 0, "officer": 1, "director": 2, "owner": 3}
SMALL_DV, LARGE_DV = 1e6, 10e6
COST = {"large": 0.10, "small": 0.30}
NOTE = ("Stocks that are no longer listed are missing (survivorship bias); insiders can file 2 business days "
        "after trading. Not financial advice.")


class INError(Exception):
    pass


def _date(s):
    try:
        return datetime.datetime.strptime(s.strip(), "%d-%b-%Y").date()
    except ValueError:
        return None


def _num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- the SEC files

def quarters(first_year, today):
    out = []
    for y in range(first_year, today.year + 1):
        for q in (1, 2, 3, 4):
            if datetime.date(y, 3 * q, 1) <= today:
                out.append((y, q))
    return out


def read_zip(raw):
    """One quarterly ZIP -> compact trades [[symbol, filed, code, value, owner, role, plan, avg price, issuer CIK]]:
    open-market purchases (P) and sales (S) of common stock only."""
    z = zipfile.ZipFile(io.BytesIO(raw))

    def rows(name):
        with z.open(name) as fh:
            text = io.TextIOWrapper(fh, encoding="utf-8", errors="replace", newline="")
            for r in csv.DictReader(text, delimiter="\t", quoting=csv.QUOTE_NONE):
                yield r
    sub = {}
    for r in rows("SUBMISSION.tsv"):
        if (r.get("DOCUMENT_TYPE") or "").strip() not in ("4", "4/A"):
            continue
        sym = (r.get("ISSUERTRADINGSYMBOL") or "").strip().upper()
        d = _date(r.get("FILING_DATE") or "")
        if sym and d and sym.replace(".", "").replace("-", "").isalpha() and len(sym) <= 6:
            sub[r["ACCESSION_NUMBER"]] = (sym, d, (r.get("AFF10B5ONE") or "").strip() in ("1", "true", "True"),
                                          (r.get("ISSUERCIK") or "").strip().lstrip("0"))
    owners = {}
    for r in rows("REPORTINGOWNER.tsv"):
        acc = r["ACCESSION_NUMBER"]
        if acc not in sub:
            continue
        rel = (r.get("RPTOWNER_RELATIONSHIP") or "").lower()
        title = (r.get("RPTOWNER_TITLE") or "").lower()
        if "chief executive" in title or "ceo" in title.split() or "chief financial" in title or "cfo" in title.split():
            role = "ceo_cfo"
        elif "officer" in rel:
            role = "officer"
        elif "director" in rel:
            role = "director"
        else:
            role = "owner"
        # a filing can name several owners: keep the most senior role
        prev = owners.get(acc)
        if prev is None or RANK[role] < RANK[prev[1]]:
            owners[acc] = ((r.get("RPTOWNERCIK") or "").strip(), role)
    value, shares = {}, {}
    for r in rows("NONDERIV_TRANS.tsv"):
        acc = r["ACCESSION_NUMBER"]
        if acc not in sub:
            continue
        code = (r.get("TRANS_CODE") or "").strip()
        ad = (r.get("TRANS_ACQUIRED_DISP_CD") or "").strip()
        if not ((code == "P" and ad == "A") or (code == "S" and ad == "D")):
            continue
        sh, px = _num(r.get("TRANS_SHARES")), _num(r.get("TRANS_PRICEPERSHARE"))
        if not sh or not px or px <= 0 or sh * px > MAX_TRADE:
            continue                                      # missing, or a typo (a trade worth trillions)
        key = (acc, code)
        value[key] = value.get(key, 0.0) + sh * px
        shares[key] = shares.get(key, 0.0) + sh
    out = []
    for (acc, code), v in value.items():
        sym, d, plan, issuer = sub[acc]
        cik, role = owners.get(acc, ("", "owner"))
        # the 8th field, the average price paid, sizes the company on that day even when Yahoo no longer
        # has its prices (delisted)
        # 9th: the issuer's CIK, which stays when a company is delisted or changes its ticker
        out.append([sym, d.isoformat(), code, round(v, 2), cik, role, plan, round(v / shares[(acc, code)], 4),
                    int(issuer) if issuer.isdigit() else None])
    return out


def load_trades(first_year, today, ua, cache, say=None):
    """Every quarter's compact trades, downloaded once and cached."""
    trades = []
    for y, q in quarters(first_year, today):
        p = os.path.join(cache, "insiders3-%dq%d.json.gz" % (y, q)) if cache else None
        fresh = (y, q) >= quarters(first_year, today)[-2]          # the last two quarters may still change
        if p and os.path.exists(p) and not fresh:
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                trades.extend(json.load(fh))
            continue
        fd.THROTTLE.wait()
        import urllib.request
        import urllib.error
        req = urllib.request.Request(URL % (y, q), headers={"User-Agent": ua})
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue                                           # not published yet
            raise INError("SEC answered HTTP %d for %dq%d" % (e.code, y, q))
        except (urllib.error.URLError, OSError) as e:
            raise INError("could not reach SEC: %s" % getattr(e, "reason", e))
        rows = read_zip(raw)
        if say:
            say("  %dq%d: %s open-market trades" % (y, q, "{:,}".format(len(rows))))
        if p:
            os.makedirs(cache, exist_ok=True)
            with gzip.open(p, "wt", encoding="utf-8") as fh:
                json.dump(rows, fh)
        trades.extend(rows)
    return trades


# ---------------------------------------------------------------- events

def events(trades):
    """{(symbol, filing date): set of signals}. Clusters look back 30 days on distinct insiders."""
    by_sym = {}
    for row in trades:
        sym, d, code, v, cik, role, plan = row[:7]
        by_sym.setdefault(sym, []).append((datetime.date.fromisoformat(d), code, v, cik or ("?" + d), role, plan))
    ev = {}
    for sym, rows in by_sym.items():
        rows.sort()
        buys = [r for r in rows if r[1] == "P"]
        sells = [r for r in rows if r[1] == "S" and not r[5]]
        day_buys, day_sells = {}, {}
        for r in buys:
            day_buys.setdefault(r[0], []).append(r)
        for r in sells:
            day_sells.setdefault(r[0], []).append(r)
        for d, rs in day_buys.items():
            s = {"any_purchase"}
            if sum(r[2] for r in rs) >= 100000:
                s.add("purchase_over_100k")
            if any(r[4] == "ceo_cfo" for r in rs):
                s.add("ceo_cfo_purchase")
            if any(r[4] == "director" for r in rs):
                s.add("director_purchase")
            who = {r[3] for r in buys if d - datetime.timedelta(days=30) <= r[0] <= d}
            if len(who) >= 3:
                s.add("cluster_3_insiders")
            ev[(sym, d)] = s
        for d, rs in day_sells.items():
            s = ev.setdefault((sym, d), set())
            if sum(r[2] for r in rs) >= 1e6:
                s.add("sale_over_1m")
            who = {r[3] for r in sells if d - datetime.timedelta(days=30) <= r[0] <= d}
            if len(who) >= 3:
                s.add("cluster_3_sellers")
    return {k: v for k, v in ev.items() if v}


# ---------------------------------------------------------------- the study

def size_of(dv):
    return "large" if dv >= LARGE_DV else "small" if dv >= SMALL_DV else None


def prepare(b):
    c, v = b["c"], b["v"]
    return {"dv63": ly.sma([a * x for a, x in zip(c, v)], 63)}


def forward(b, i, h):
    j = i + h
    e = b["o"][i + 1]
    return (b["c"][j] / e - 1) * 100 if j < len(b["c"]) and e > 0 else None


def baseline(series, preps):
    """{(date, h): mean forward return of all liquid stocks}."""
    acc = {}
    for sym, b in series.items():
        dv = preps[sym]["dv63"]
        for i in range(63, len(b["c"]) - max(HORIZONS) - 1):
            if b["c"][i] < MIN_PRICE or dv[i] is None or dv[i] < SMALL_DV:
                continue
            for h in HORIZONS:
                r = forward(b, i, h)
                if r is not None:
                    k = (b["d"][i], h)
                    s = acc.get(k)
                    acc[k] = (s[0] + r, s[1] + 1) if s else (r, 1)
    return {k: s / n for k, (s, n) in acc.items() if n >= 30}


def study(series, ev, horizon=20):
    """-> the backtest document."""
    preps = {s: prepare(b) for s, b in series.items()}
    base = baseline(series, preps)
    agg = {}
    fired = {}
    for (sym, d), sigs in ev.items():
        b = series.get(sym)
        if not b:
            continue
        k = next((i for i in range(len(b["d"]) - 1, -1, -1) if b["d"][i] <= d), None)
        if k is None or k < 63 or k + max(HORIZONS) + 1 >= len(b["c"]):
            continue
        # filed on a weekend or holiday: k is the last session before, and the entry is the next open
        dv = preps[sym]["dv63"][k]
        size = size_of(dv) if dv is not None and b["c"][k] >= MIN_PRICE else None
        if size is None:
            continue
        s = set(sigs)
        if "any_purchase" in s and k >= 20 and b["c"][k] / b["c"][k - 20] - 1 <= -0.15:
            s.add("purchase_after_drop")
        for sig in s:
            for grp in (size, "all"):
                fired[(sig, grp)] = fired.get((sig, grp), 0) + 1
                for h in HORIZONS:
                    r = forward(b, k, h)
                    bl = base.get((b["d"][k], h))
                    if r is None or bl is None:
                        continue
                    cost = COST[size]
                    net = (r - bl - cost) if DIRECTION[sig] > 0 else (r - bl + cost)
                    key = (sig, grp, h, b["d"][k])
                    a = agg.get(key)
                    agg[key] = [a[0] + net, a[1] + 1] if a else [net, 1]
    grouped = {}
    for (sig, grp, h, d), (sm, n) in agg.items():
        grouped.setdefault((sig, grp, h), []).append((d, sm / n))
    years = sorted({d.year for (_, _, _, d) in agg}) if agg else []
    mid = years[len(years) // 2] if years else None
    out = {}
    for sig in SIGNALS:
        dr = DIRECTION[sig]
        out[sig] = {"direction": "BUY" if dr > 0 else "SELL"}
        for grp in ("all", "large", "small"):
            res = {"fired": fired.get((sig, grp), 0), "by_h": {}}
            for h in HORIZONS:
                pdl = grouped.get((sig, grp, h), [])
                xs = [x for _, x in pdl]
                if len(xs) < 3:
                    res["by_h"][str(h)] = {"dates": len(xs)}
                    continue
                t = fx.tstat(xs)
                st = {"dates": len(xs), "mean": round(statistics.mean(xs), 3), "t": round(t, 2) if t is not None else None}
                res["by_h"][str(h)] = st
                if h == horizon:
                    halves = [{"mean": round(statistics.mean(p), 3) if p else None}
                              for p in ([x for d, x in pdl if d.year < mid], [x for d, x in pdl if d.year >= mid])]
                    ys = {}
                    for y in years:
                        py = [x for d, x in pdl if d.year == y]
                        if len(py) >= 5:
                            ys[str(y)] = {"mean": round(statistics.mean(py), 3), "dates": len(py)}
                    res["by_year"] = ys
                    res["verdict"] = tq.verdict(dr, st, halves, [v["mean"] for v in ys.values()])
            out[sig][grp] = res
    return {"created_by": "trader-timemachine/insiders", "horizon": horizon, "stocks": len(series),
            "events": len(ev), "years": years, "signals": out, "costs_pct": COST, "note": NOTE}


def report(doc):
    h = str(doc["horizon"])
    yrs = [str(y) for y in doc["years"]]
    L = ["Insider trades (SEC Form 4), %s events on %d stocks with prices, %s to %s. Excess over all liquid "
         "stocks, after costs, in the signal's own direction (+ = it worked). Verdict at %s sessions."
         % ("{:,}".format(doc["events"]), doc["stocks"], yrs[0] if yrs else "?", yrs[-1] if yrs else "?", h), ""]
    for grp, lab in (("large", "LARGE stocks ($10M+ a day)"), ("small", "SMALL stocks ($1M to $10M a day)"),
                     ("all", "ALL")):
        L += ["== %s" % lab, "%-22s %4s %7s | %8s %8s %8s | %s | %s" % (
            "signal", "dir", "events", "5d", "20d", "60d", " ".join("%5s" % y[2:] for y in yrs), "verdict")]
        for sig in SIGNALS:
            r = doc["signals"][sig][grp]
            dr = DIRECTION[sig]
            cells = []
            for hh in ("5", "20", "60"):
                st = r["by_h"].get(hh, {})
                cells.append("%+5.2f%%%s" % (st["mean"] * dr, "*" if st.get("t") is not None and abs(st["t"]) >= 3 else " ")
                             if st.get("mean") is not None else "     n/a ")
            ycells = ["%+5.1f" % (r.get("by_year", {}).get(y, {}).get("mean", 0) * dr)
                      if y in r.get("by_year", {}) else "    ." for y in yrs]
            st = r["by_h"].get(h, {})
            L.append("%-22s %4s %7s | %s | %s | %s (t %.1f)" % (
                sig, doc["signals"][sig]["direction"], "{:,}".format(r["fired"]), " ".join(cells), " ".join(ycells),
                r.get("verdict", "n/a"), (st.get("t") or 0) * dr))
        L.append("")
    L += ["* = |t| >= 3 at that horizon. Year columns: the average at %s sessions." % h, doc["note"]]
    return L


def prices(ev, a, now, say):
    """10 years of daily bars for the a.max_stocks stocks with the most events."""
    counts = {}
    for (sym, _), s in ev.items():
        counts[sym] = counts.get(sym, 0) + 1
    syms = [s for s, _ in sorted(counts.items(), key=lambda kv: -kv[1])][:a.max_stocks]
    say("%s events on %d stocks; reading their prices..." % ("{:,}".format(len(ev)), len(syms)))
    a.offline, a.no_cache = None, False
    get = ly._getter(a, now)
    series = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(get, s, "10y"): s for s in syms}
        for f in concurrent.futures.as_completed(futs):
            try:
                b = f.result()
            except (ly.LYError, scan.ScanError):
                continue
            if len(b["c"]) >= 150:
                series[futs[f]] = b
    return series


# ---------------------------------------------------------------- command

def main(argv=None):
    ap = argparse.ArgumentParser(description="Insider trades (Form 4) backtest (trader-timemachine).")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("backtest")
    p.add_argument("--from-year", type=int, default=2016)
    p.add_argument("--horizon", type=int, default=20, choices=list(HORIZONS))
    p.add_argument("--max-stocks", type=int, default=4000, help="price at most this many stocks with events")
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--cache", default=ly.CACHE)
    p.add_argument("--now")
    p.add_argument("--write", nargs="?", const="trader/insiders-backtest.json", metavar="PATH")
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
        say("Reading the SEC insider data sets from %d..." % a.from_year)
        trades = load_trades(a.from_year, today, ua, a.cache, say)
        ev = events(trades)
        series = prices(ev, a, now, say)
        say("Prices for %d stocks; measuring..." % len(series))
        doc = study(series, ev, a.horizon)
    except (INError, fd.FDError, ly.LYError, scan.ScanError) as e:
        print("insiders.py: %s" % e, file=sys.stderr)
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
