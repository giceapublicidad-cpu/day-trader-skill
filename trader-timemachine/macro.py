#!/usr/bin/env python3
"""Narratives, policy and geopolitics, measured: what followed spikes of policy uncertainty,
geopolitical risk, news about tariffs or war, and an inverted yield curve? Standard library only,
except the geopolitical risk file, an old .xls (reads it with xlrd when installed, else skips it).

    python3 macro.py backtest
    SEC_USER_AGENT="Name email" python3 macro.py backtest --insiders     # also split insider purchases
    python3 macro.py backtest --no-gdelt                                  # skip the slow news queries

Sources (free, public):
  EPU    Baker, Bloom and Davis's daily Economic Policy Uncertainty index (newspapers), since 1985,
         https://www.policyuncertainty.com/media/All_Daily_Policy_Data.csv
  GPR    Caldara and Iacoviello's daily Geopolitical Risk index (acts and threats), since 1985,
         https://www.matteoiacoviello.com/gpr_files/data_gpr_daily_recent.xls
  GDELT  the daily share of world news articles on a theme, and the tone of news on the economy,
         since 2017 (api.gdeltproject.org; it asks for at most one request a minute from here)
  Yahoo  the 10-year yield (^TNX) and the 3-month bill (^IRX) for the yield curve; TIP against IEF for
         inflation expectations; SPY and bitcoin. (FRED does not answer automated requests from here.)

Each state on day d uses index values dated d-1 or earlier: the indices are published with a delay.
States, all written down here before any result:
  epu_high            EPU 30-day average in the top 10 % of the 3 years before
  epu_spike           EPU 7-day average at least twice its median of the year before
  gpr_high            GPR 30-day average in the top 10 % of the 3 years before
  gpr_threat_spike    GPR threats 7-day average at least twice the year's median
  gpr_act_spike       GPR acts 7-day average at least twice the year's median
  curve_inverted      10-year yield under the 3-month bill
  curve_uninverting   back above it after 60 or more of the last 120 sessions inverted
  inflation_fear      TIP / IEF up over 60 sessions more than in 90 % of the 3 years before
  news_<theme>_spike  the theme's share of news, 7-day average, twice the year's median
                      (tariffs, war, sanctions, inflation, recession)
  news_economy_gloom  tone of news on the economy, 30-day average, in the bottom 10 % of 2 years
Tests: the S&P 500 and bitcoin from the next open to 20 and 60 sessions later against all days; the
crypto strategy's trades by state; insider purchases of large stocks by state (--insiders); and
whether companies with more geopolitical talk in their 10-K did worse in months of high GPR. Same
strict reading: |t| >= 3 and the same sign in both halves of the years. Not financial advice.
"""

import argparse
import bisect
import csv
import datetime
import gzip
import importlib.util
import io
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("mc_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ly = _load("layers")
cx = _load("context")
fx = _load("factors")
scan = ly.scan

EPU_URL = "https://www.policyuncertainty.com/media/All_Daily_Policy_Data.csv"
GPR_URL = "https://www.matteoiacoviello.com/gpr_files/data_gpr_daily_recent.xls"
GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc?%s"
THEMES = {"tariffs": "tariffs", "war": "(war OR invasion OR airstrike)", "sanctions": "sanctions",
          "inflation": "inflation", "recession": "recession"}
STATES = ["epu_high", "epu_spike", "gpr_high", "gpr_threat_spike", "gpr_act_spike", "curve_inverted",
          "curve_uninverting", "inflation_fear"] + ["news_%s_spike" % t for t in THEMES] + ["news_economy_gloom"]
STATE_ES = {"epu_high": "Incertidumbre política alta", "epu_spike": "Pico de incertidumbre política",
            "gpr_high": "Riesgo geopolítico alto", "gpr_threat_spike": "Pico de amenazas geopolíticas",
            "gpr_act_spike": "Pico de hechos geopolíticos", "curve_inverted": "Curva de tipos invertida",
            "curve_uninverting": "Curva saliendo de la inversión", "inflation_fear": "Temor a la inflación",
            "news_tariffs_spike": "Pico de noticias de aranceles", "news_war_spike": "Pico de noticias de guerra",
            "news_sanctions_spike": "Pico de noticias de sanciones",
            "news_inflation_spike": "Pico de noticias de inflación",
            "news_recession_spike": "Pico de noticias de recesión", "news_economy_gloom": "Noticias económicas sombrías"}
UA = "day-trader-skill research (stdlib)"
NOTE = "Past relations, few independent episodes for rare states, free data. Not financial advice."


class MCError(Exception):
    pass


# ---------------------------------------------------------------- sources

def _get(url, timeout=120):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def cached(cache, name, today, fetch):
    p = os.path.join(cache, "macro-%s-%s.gz" % (name, today)) if cache else None
    if p and os.path.exists(p):
        with gzip.open(p, "rb") as fh:
            return fh.read()
    raw = fetch()
    if p:
        os.makedirs(cache, exist_ok=True)
        with gzip.open(p, "wb") as fh:
            fh.write(raw)
    return raw


def parse_epu(raw):
    out = {}
    for r in csv.DictReader(io.StringIO(raw.decode("utf-8", "replace"))):
        try:
            out[datetime.date(int(r["year"]), int(r["month"]), int(r["day"]))] = float(r["daily_policy_index"])
        except (KeyError, ValueError):
            continue
    return out


def parse_gpr(raw):
    """-> {"gpr": {date: v}, "act": {...}, "threat": {...}} or None without xlrd."""
    try:
        import xlrd
    except ImportError:
        return None
    sh = xlrd.open_workbook(file_contents=raw).sheet_by_index(0)
    head = [str(x) for x in sh.row_values(0)]
    ix = {k: head.index(k) for k in ("DAY", "GPRD", "GPRD_ACT", "GPRD_THREAT") if k in head}
    out = {"gpr": {}, "act": {}, "threat": {}}
    for r in range(1, sh.nrows):
        row = sh.row_values(r)
        try:
            s = str(int(float(row[ix["DAY"]])))
            d = datetime.date(int(s[:4]), int(s[4:6]), int(s[6:8]))
            for key, col in (("gpr", "GPRD"), ("act", "GPRD_ACT"), ("threat", "GPRD_THREAT")):
                v = row[ix[col]]
                if v not in ("", None):
                    out[key][d] = float(v)
        except (ValueError, KeyError, IndexError):
            continue
    return out


def gdelt(query, mode, start, end):
    q = urllib.parse.urlencode({"query": query + " sourcelang:english", "mode": mode, "format": "csv",
                                "startdatetime": start.strftime("%Y%m%d000000"),
                                "enddatetime": end.strftime("%Y%m%d000000")})
    for attempt in range(4):
        try:
            raw = _get(GDELT_URL % q, timeout=180)
        except urllib.error.HTTPError as e:
            raw = b"" if e.code != 429 else b"Please limit"
        except (urllib.error.URLError, OSError):
            raw = b""                                     # a dropped connection: GDELT's way of saying wait
        if raw and not raw.startswith(b"Please limit"):
            return raw
        time.sleep(70)
    raise MCError("GDELT kept asking to slow down for %s" % query)


def parse_gdelt(raw, mode):
    """timelinevolraw -> {date: share of articles}; timelinetone -> {date: tone}."""
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig", "replace"))))
    out, tot = {}, {}
    for r in rows[1:]:
        if len(r) < 3:
            continue
        try:
            d = datetime.date.fromisoformat(r[0][:10])
            v = float(r[2])
        except ValueError:
            continue
        if mode == "timelinevolraw":
            if r[1].startswith("Article"):
                out[d] = v
            elif r[1].startswith("Total"):
                tot[d] = v
        else:
            out[d] = v
    if mode == "timelinevolraw":
        return {d: out[d] / tot[d] for d in out if tot.get(d)}
    return out


# ---------------------------------------------------------------- states

class Daily(object):
    """A daily index, looked up with a one-day lag (values dated d-1 or earlier)."""

    def __init__(self, data):
        self.d = sorted(data)
        self.v = [data[x] for x in self.d]

    def window(self, day, n):
        k = bisect.bisect_left(self.d, day) - 1               # strictly before `day`
        if k < 0:
            return None
        lo = max(0, k - n + 1)
        return self.v[lo:k + 1]


def mean(xs):
    return sum(xs) / float(len(xs)) if xs else None


def rolling_stat_state(ix, day, short, long_, pct=None, ratio=None, low=False):
    """short-window mean against the long window before it: a percentile or a multiple of the median."""
    w = ix.window(day, long_ + short)
    if not w or len(w) < long_ // 2 + short:
        return None
    cur = mean(w[-short:])
    hist = w[:-short]
    if ratio is not None:
        med = statistics.median(hist)
        return cur >= ratio * med if med > 0 else None
    means = [mean(hist[j - short + 1:j + 1]) for j in range(short - 1, len(hist), max(1, short // 2))]
    # strict: "high" means above that share of the past (a flat series is neither high nor low)
    if low:
        return sum(1 for m in means if m > cur) / float(len(means)) >= 1 - pct
    return sum(1 for m in means if m < cur) / float(len(means)) >= pct


def macro_states(M, S, day):
    out = dict.fromkeys(STATES)
    if M.get("epu"):
        out["epu_high"] = rolling_stat_state(M["epu"], day, 30, 3 * 365, pct=0.9)
        out["epu_spike"] = rolling_stat_state(M["epu"], day, 7, 365, ratio=2.0)
    if M.get("gpr"):
        out["gpr_high"] = rolling_stat_state(M["gpr"], day, 30, 3 * 365, pct=0.9)
        out["gpr_threat_spike"] = rolling_stat_state(M["threat"], day, 7, 365, ratio=2.0)
        out["gpr_act_spike"] = rolling_stat_state(M["act"], day, 7, 365, ratio=2.0)
    tnx, irx = S.get("tnx"), S.get("irx")
    if tnx and irx:
        def spread_at(k_back):
            a, b = tnx.at(day), irx.at(day)
            if a is None or b is None or a - k_back < 0 or b - k_back < 0:
                return None
            return tnx.c[a - k_back] - irx.c[b - k_back]
        sp = spread_at(0)
        if sp is not None:
            out["curve_inverted"] = sp < 0
            past = [spread_at(j) for j in range(1, 121)]
            past = [x for x in past if x is not None]
            out["curve_uninverting"] = sp > 0 and len(past) >= 100 and sum(1 for x in past if x < 0) >= 60
    tip, ief = S.get("tip"), S.get("ief")
    if tip and ief:
        a, b = tip.at(day), ief.at(day)
        if a is not None and b is not None and a >= 816 and b >= 816:
            ch = [tip.c[a - j] / tip.c[a - j - 60] - ief.c[b - j] / ief.c[b - j - 60] for j in range(0, 756, 5)]
            out["inflation_fear"] = sum(1 for x in ch[1:] if x <= ch[0]) / float(len(ch) - 1) >= 0.9
    for t in THEMES:
        ix = M.get("news_" + t)
        if ix:
            out["news_%s_spike" % t] = rolling_stat_state(ix, day, 7, 365, ratio=2.0)
    if M.get("tone"):
        out["news_economy_gloom"] = rolling_stat_state(M["tone"], day, 30, 730, pct=0.1, low=True)
    return out


# ---------------------------------------------------------------- tests

def run(M, S, crypto_trades=None, insider_rows=None, geo=None):
    spy, btc = S["spy"], S.get("btc")
    days = spy.d[252:]
    states = {d: macro_states(M, S, d) for d in days}
    mid = days[len(days) // 2]
    out = {"from": days[0].isoformat(), "to": days[-1].isoformat(), "states": {}}
    allr = {}
    for name, s in (("spy", spy), ("btc", btc)):
        if not s:
            continue
        for h in cx.HORIZONS:
            allr[(name, h)] = {d: cx.fwd(s, s.at(d), h) for d in days}
    for st in STATES:
        on_days = [d for d in days if states[d].get(st)]
        known = [d for d in days if states[d].get(st) is not None]
        res = {"days": len(on_days), "known_days": len(known), "episodes": cx.episodes(on_days),
               "from": known[0].isoformat() if known else None}
        for name, s in (("spy", spy), ("btc", btc)):
            if not s:
                continue
            for h in cx.HORIZONS:
                ar = allr[(name, h)]
                base = [ar[d] for d in known if ar[d] is not None]
                on = [ar[d] for d in on_days if ar[d] is not None]
                c = cx.compare(on, base, h)
                halves = []
                for part in ([d for d in on_days if d < mid], [d for d in on_days if d >= mid]):
                    pr = [ar[d] for d in part if ar[d] is not None]
                    halves.append(round(statistics.mean(pr) - statistics.mean(base), 2) if len(pr) >= 10 and base
                                  else None)
                c["halves"] = halves
                c["verdict"] = cx.verdict(c, halves)
                res["%s_%d" % (name, h)] = c
        out["states"][st] = res

    def state_of(d, st):
        k = spy.at(d)
        return states.get(spy.d[k], {}).get(st) if k is not None else None
    if crypto_trades:
        cs = {}
        for st in STATES:
            on = [(t["signal_date"], t["R"]) for t in crypto_trades if state_of(t["signal_date"], st)]
            off = [(t["signal_date"], t["R"]) for t in crypto_trades if state_of(t["signal_date"], st) is False]
            cs[st] = dict(split_test(on, off, mid), on=cx.summary([x for _, x in on]),
                          off=cx.summary([x for _, x in off]))
        out["crypto_strategy"] = cs
    if insider_rows:
        ins = {}
        for st in STATES:
            res = {}
            for h in cx.HORIZONS:
                on = [(d, r[h]) for d, r in insider_rows if h in r and state_of(d, st)]
                off = [(d, r[h]) for d, r in insider_rows if h in r and state_of(d, st) is False]
                res[str(h)] = dict(split_test(on, off, mid, by_date=True), on=cx.summary([x for _, x in on]),
                                   off=cx.summary([x for _, x in off]))
            ins[st] = res
        out["insiders"] = ins
    if geo:
        out["geo_exposure"] = geo_test(geo, lambda d: state_of(d, "gpr_high"))
    return out


def split_test(on, off, mid=None, by_date=False):
    """In-state against out-of-state: the difference of the means, its t, and the same sign in both
    halves of the years. by_date: average the events of one day first (they share the same market)."""
    def collapse(rows):
        if not by_date:
            return rows
        agg = {}
        for d, x in rows:
            a = agg.setdefault(d, [0.0, 0])
            a[0] += x
            a[1] += 1
        return [(d, v / n) for d, (v, n) in agg.items()]
    on, off = collapse(on), collapse(off)
    if len(on) < 20 or len(off) < 20:
        return {"diff": None, "t": None, "verdict": "too few"}
    ds = sorted(d for d, _ in on + off)
    mid = ds[len(ds) // 2]                                # the middle of THIS test's own dates
    a, b = [x for _, x in on], [x for _, x in off]
    diff = statistics.mean(a) - statistics.mean(b)
    se = (statistics.variance(a) / len(a) + statistics.variance(b) / len(b)) ** 0.5
    t = diff / se if se > 0 else None
    halves = []
    for lo, hi in ((datetime.date.min, mid), (mid, datetime.date.max)):
        pa = [x for d, x in on if lo <= d < hi]
        pb = [x for d, x in off if lo <= d < hi]
        halves.append(round(statistics.mean(pa) - statistics.mean(pb), 2) if len(pa) >= 10 and len(pb) >= 10 else None)
    same = all(h is not None and (h > 0) == (diff > 0) for h in halves)
    verdict = ("BETTER IN STATE" if diff > 0 else "WORSE IN STATE") if t is not None and abs(t) >= 3 and same \
        else "NO CLEAR DIFFERENCE"
    return {"diff": round(diff, 3), "t": round(t, 2) if t is not None else None, "halves": halves, "verdict": verdict}


def geo_test(months, is_high):
    """months = [(date, [(low_geo_exposure, next return)])]: the monthly rank IC of less geopolitical talk
    with next month's return, in months of high GPR against the others."""
    hi, lo = [], []
    for d, pairs in months:
        if len(pairs) < 30:
            continue
        ic = fx.spearman([a for a, _ in pairs], [b for _, b in pairs])
        st = is_high(d)
        if ic is None or st is None:
            continue
        (hi if st else lo).append(ic)
    res = {"high_months": len(hi), "other_months": len(lo)}
    if len(hi) >= 3:
        res["ic_high"] = round(statistics.mean(hi), 4)
        t = fx.tstat(hi)
        res["t_high"] = round(t, 2) if t is not None else None
    if len(lo) >= 3:
        res["ic_other"] = round(statistics.mean(lo), 4)
        t = fx.tstat(lo)
        res["t_other"] = round(t, 2) if t is not None else None
    return res


def report(doc):
    L = ["Narratives, policy and geopolitics, %s to %s. Each state against the days where it is known: "
         "average return from the next open, %%, and t (n / horizon)." % (doc["from"], doc["to"]), "",
         "%-22s %5s %4s %-10s | %-25s | %-25s | %s" % ("state", "days", "epi", "known from", "S&P 500 20d (t)",
                                                     "S&P 500 60d", "bitcoin 20d")]
    for st in STATES:
        r = doc["states"][st]

        def cell(k):
            c = r.get(k) or {}
            if "mean" not in c:
                return "n/a"
            return "%+5.1f / %+4.1f (t %+.1f)%s" % (c["mean"], c["all"], c["t"] or 0,
                                                   {"BETTER": " UP", "WORSE": " DN"}.get(c["verdict"], ""))
        L.append("%-22s %5d %4d %-10s | %-25s | %-25s | %s" % (st, r["days"], r["episodes"], r["from"] or "n/a",
                                                             cell("spy_20"), cell("spy_60"), cell("btc_20")))
    if doc.get("crypto_strategy"):
        L += ["", "Crypto strategy trades by state: average R (trades) in / out"]
        for st in STATES:
            c = doc["crypto_strategy"][st]
            L.append("  %-22s %s / %s  t %s  %s" % (
                st, ("%+.2fR (%d)" % (c["on"]["avg_R"], c["on"]["n"])) if "avg_R" in c["on"] else "n/a",
                ("%+.2fR (%d)" % (c["off"]["avg_R"], c["off"]["n"])) if "avg_R" in c["off"] else "n/a",
                c.get("t"), c.get("verdict")))
    if doc.get("insiders"):
        L += ["", "Insider purchases of large stocks by state: excess % at 20 / 60 sessions, in / out (events); "
              "t on filing dates"]
        for st in STATES:
            r = doc["insiders"][st]
            cells = []
            for h in ("20", "60"):
                on, off = r[h]["on"], r[h]["off"]
                cells.append("%s / %s t %s%s" % (("%+.2f (%d)" % (on["avg_R"], on["n"])) if "avg_R" in on else "n/a",
                                                ("%+.2f (%d)" % (off["avg_R"], off["n"])) if "avg_R" in off else "n/a",
                                                r[h].get("t"), " *" if r[h].get("verdict", "").startswith(("BETTER", "WORSE"))
                                                else ""))
            L.append("  %-22s 20d %-36s 60d %s" % (st, cells[0], cells[1]))
    if doc.get("geo_exposure"):
        g = doc["geo_exposure"]
        L += ["", "Less geopolitical talk in the 10-K, monthly rank IC with next month: high-GPR months %s (t %s, %d "
              "months), other months %s (t %s, %d months)" % (g.get("ic_high"), g.get("t_high"), g["high_months"],
                                                              g.get("ic_other"), g.get("t_other"), g["other_months"])]
    L += ["", "UP / DN = |t| >= 3 and the same sign in both halves of the years.", NOTE]
    return L


# ---------------------------------------------------------------- command

def load_all(a, now, say):
    today = scan.to_eastern(now).date().isoformat()
    M = {}
    M["epu"] = Daily(parse_epu(cached(a.cache, "epu", today, lambda: _get(EPU_URL))))
    g = parse_gpr(cached(a.cache, "gpr", today, lambda: _get(GPR_URL)))
    if g:
        M["gpr"], M["act"], M["threat"] = Daily(g["gpr"]), Daily(g["act"]), Daily(g["threat"])
    else:
        say("GPR skipped: install xlrd to read its .xls file")
    if not a.no_gdelt:
        start, end = datetime.date(2017, 1, 1), scan.to_eastern(now).date()
        jobs = [("news_" + t, "gdelt-" + t, q, "timelinevolraw") for t, q in THEMES.items()]
        jobs.append(("tone", "gdelt-tone-economy", "economy", "timelinetone"))
        for key, name, q, mode in jobs:
            fresh = not os.path.exists(os.path.join(a.cache, "macro-%s-%s.gz" % (name, today)))
            say("GDELT: %s (one request a minute)..." % q)
            try:
                raw = cached(a.cache, name, today, lambda q=q, mode=mode: gdelt(q, mode, start, end))
                M[key] = Daily(parse_gdelt(raw, mode))
            except MCError as e:
                say("  skipped: %s" % e)               # one theme missing does not stop the study
            if fresh:
                time.sleep(65)
    get = ly._getter(a, now)
    S = cx.load_series(get, "20y")
    for k, sym in (("tnx", "^TNX"), ("irx", "^IRX"), ("tip", "TIP")):
        try:
            S[k] = cx.Series(get(sym, "20y"))
        except (ly.LYError, scan.ScanError):
            S[k] = None
    return M, S, get


def main(argv=None):
    ap = argparse.ArgumentParser(description="Policy, geopolitics and news states (trader-timemachine).")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("backtest")
    p.add_argument("--cache", default=ly.CACHE)
    p.add_argument("--now")
    p.add_argument("--no-gdelt", action="store_true")
    p.add_argument("--no-crypto", action="store_true")
    p.add_argument("--insiders", action="store_true", help="also split insider purchases (needs SEC_USER_AGENT)")
    p.add_argument("--geo", action="store_true", help="also test 10-K geopolitical talk in high-GPR months")
    p.add_argument("--write", metavar="PATH")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    a.offline, a.no_cache = None, False
    now = scan.parse_now(a.now)

    def say(msg):
        if not a.json:
            print(msg, file=sys.stderr)
    try:
        M, S, get = load_all(a, now, say)
        trades = insider_rows = geo = None
        if not a.no_crypto:
            db = _load("dashboard")
            ctx = ly.load_context(lambda s: get(s, "10y"))
            series = {s: get(s, "10y") for s in ly.UNIVERSE["crypto"]}
            bt = ly.run_backtest(series, ctx, 10, ["crypto"])
            g = bt["classes"]["crypto"]
            trades = ly.run_strategy(series, ctx, g["weights"], g["thresholds"], bt["out_of_sample_from"],
                                     db.STOP_ATR, db.TARGET_ATR, db.MAX_HOLD, (3,))["max_open_3"]["trades"]
        if a.insiders:
            insider_rows = insider_events(a, now, get, say)
        if a.geo:
            geo = geo_months(a, now, get, say)
        doc = run(M, S, trades, insider_rows, geo)
    except (MCError, cx.CXError, ly.LYError, scan.ScanError, urllib.error.URLError, OSError) as e:
        print("macro.py: %s" % e, file=sys.stderr)
        return 1
    if a.write:
        d = os.path.dirname(a.write)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.write, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1, default=str)
    print(json.dumps(doc, indent=1, default=str) if a.json else "\n".join(report(doc)))
    return 0


def insider_events(a, now, get, say):
    """[(filing date, {h: excess %})] for open-market purchases of large stocks (insiders.py rules)."""
    ins = _load("insiders")
    fd = _load("fundamentals")
    ua = fd.user_agent()
    today = scan.to_eastern(now).date()
    ev = ins.events(ins.load_trades(2016, today, ua, a.cache))
    buys = {}
    for (sym, d), s in ev.items():
        if "any_purchase" in s:
            buys.setdefault(sym, []).append(d)
    say("Insider purchases on %d stocks: prices..." % len(buys))
    series, preps = {}, {}
    for sym in buys:
        try:
            b = get(sym, "10y")
        except (ly.LYError, scan.ScanError):
            continue
        if len(b["c"]) >= 300:
            series[sym], preps[sym] = b, ins.prepare(b)
    base = ins.baseline(series, preps)
    rows = []
    for sym, b in series.items():
        dv = preps[sym]["dv63"]
        for d in buys[sym]:
            k = bisect.bisect_right(b["d"], d) - 1
            if k < 63 or k + 61 >= len(b["c"]) or b["c"][k] < ins.MIN_PRICE or dv[k] is None or dv[k] < ins.LARGE_DV:
                continue
            r = {}
            for h in cx.HORIZONS:
                x, bl = ins.forward(b, k, h), base.get((b["d"][k], h))
                if x is not None and bl is not None:
                    r[h] = x - bl - ins.COST["large"]
            if r:
                rows.append((b["d"][k], r))
    return rows


def geo_months(a, now, get, say):
    """[(month end, [(low_geo_exposure, next month's return)])] from the cached 10-K texts."""
    tx = _load("textsignals")
    fd = _load("fundamentals")
    ua = fd.user_agent()
    m = json.loads(fd.sec_get(fd.TICKERS_URL, ua))
    cik = {v["ticker"].upper().replace("-", "."): int(v["cik_str"]) for v in m.values()}
    syms = fx.liquid_pool(300, a, now)
    by_month = {}
    for s in syms:
        if s not in cik:
            continue
        try:
            filings = tx.company_text(cik[s], ua, 2015, a.cache)
            b = get(s, "10y")
        except (fd.FDError, ly.LYError, scan.ScanError, ValueError):
            continue
        if len(b["c"]) < 300 or not filings:
            continue
        for key, e in tx.text_panel(b, filings).items():
            v = e["f"].get("low_geo_exposure")
            if v is not None and e["next"] is not None:
                by_month.setdefault(b["d"][e["i"]], []).append((v, e["next"]))
    say("Geopolitical talk: %d months" % len(by_month))
    return sorted(by_month.items())


if __name__ == "__main__":
    sys.exit(main())
