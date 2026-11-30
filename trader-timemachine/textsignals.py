#!/usr/bin/env python3
"""What companies write in their annual reports (10-K), turned into monthly stock factors.
Standard library only.

    SEC_USER_AGENT="Name email" python3 textsignals.py backtest            # 300 most traded stocks
    python3 textsignals.py backtest --pool 200 --from-year 2016

Each 10-K since --from-year is downloaded once from SEC EDGAR (gzip), stripped of its HTML and
hidden XBRL, and reduced to a few numbers, cached per company (filings never change):

  similarity        cosine similarity of its word counts with the company's previous 10-K. The
                    "Lazy Prices" study (Cohen, Malloy and Nguyen, 2020) found that companies that
                    change their reports a lot do worse afterwards. Hypothesis: higher is better.
  tone              (positive - negative words) per 100 words, with a reduced finance word list in
                    the spirit of Loughran and McDonald (the full list is not reachable from here).
                    Hypothesis: higher is better.
  low_uncertainty   minus the uncertainty words per 100. Hypothesis: higher is better.
  demand            demand phrases per 10,000 words ("strong demand", "backlog"...). Higher better.
  innovation        innovation phrases ("new product", "artificial intelligence", "patent"...).
                    Higher better.
  low_supply_risk   minus the supply chain risk phrases ("shortage", "disruption"...).
  low_geo_exposure  minus the geopolitical phrases ("china", "tariff", "sanction", "war"...).
  demand_change     demand now minus demand in the previous 10-K. Higher better.
  low_geo_change    minus the change in geopolitical phrases.

All the lists and signs were written down here BEFORE any result. Each month, a stock carries the
numbers of its latest 10-K FILED by then (at most 400 days old). The test is the monthly one of
fundamentals.run: rank IC with next month's return, weights from the first two thirds (t >= 2),
the top fifth out of sample against SPY. Not financial advice.
"""

import argparse
import collections
import concurrent.futures
import datetime
import gzip
import html
import importlib.util
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("tx_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ly = _load("layers")
fx = _load("factors")
fd = _load("fundamentals")
scan = ly.scan

TEXT = ["similarity", "tone", "low_uncertainty", "demand", "innovation", "low_supply_risk", "low_geo_exposure",
        "demand_change", "low_geo_change"]
TEXT_ES = {"similarity": "Texto estable frente al año anterior", "tone": "Tono positivo",
           "low_uncertainty": "Poca incertidumbre", "demand": "Habla de demanda", "innovation": "Habla de innovación",
           "low_supply_risk": "Poco riesgo de suministro", "low_geo_exposure": "Poca exposición geopolítica",
           "demand_change": "Habla más de demanda que el año anterior",
           "low_geo_change": "Habla menos de geopolítica que el año anterior"}
POSITIVE = set("""achieve achieved achievement achievements advantage advantages advantageous attractive benefit
benefited benefits beneficial best better boost boosted breakthrough collaborate effective efficiencies efficiency
efficient enable enabled enhance enhanced enhancement excellent exceed exceeded exceeding excellence favorable gain
gained gains great greater highest improve improved improvement improvements improving innovative leadership leading
opportunities opportunity optimistic outperform outperformed positive positively profitable profitability progress
record rebound strength strengthen strengthened strong stronger strongest succeed succeeded success successes
successful successfully superior surpass""".split())
NEGATIVE = set("""abandon abandoned adverse adversely against bankruptcy breach breaches claim claims closure closures
concern concerns damage damages decline declined declines declining default defaults deficiencies deficiency delay
delayed delays deteriorate deteriorated deterioration difficult difficulties difficulty disruption disruptions
downturn fail failed failure failures fraud impair impaired impairment impairments investigation investigations
lawsuit lawsuits layoffs litigation loss losses negative negatively penalties penalty problem problems recall recalls
restatement restructuring shortage shortages slowdown terminate terminated termination unfavorable violation
violations volatile weak weaken weakened weakness writedown writedowns""".split())
UNCERTAIN = set("""almost ambiguity anticipate anticipated appear appears approximate approximately assume assumed
assumption assumptions believe believed contingency contingent could depend dependent depending depends doubt
estimate estimated estimates exposure fluctuate fluctuation fluctuations indefinite may maybe might perhaps possible
possibly predict probable probably risk risks risky roughly seldom sometime sometimes speculative uncertain
uncertainties uncertainty unclear unknown unpredictable variability variable vary""".split())
PHRASES = {
    "demand": ["strong demand", "record demand", "increased demand", "growing demand", "higher demand",
               "robust demand", "backlog", "capacity constraints", "demand exceeded", "sold out"],
    "innovation": ["new product", "new products", "artificial intelligence", "generative ai", "machine learning",
                   "innovation", "innovative", "next generation", "patent", "patents", "product launch",
                   "launched", "research and development", "breakthrough"],
    "supply": ["supply chain", "shortage", "shortages", "supply disruption", "supply disruptions",
               "raw material costs", "inflationary pressures", "logistics", "sole source", "single source"],
    "geo": ["china", "chinese", "tariff", "tariffs", "sanction", "sanctions", "russia", "ukraine", "taiwan",
            "geopolitical", "war", "export controls", "trade restrictions", "middle east", "israel"],
}
STOP = set("""about above after again against also among another because been before being below between both
could does doing down during each from further have having here into itself just more most other over same should
some such than that their them then there these they this those through under until upon very were what when where
which while will with within would your company companies including include includes certain other such year years
fiscal ended total million billion percent primarily related result results""".split())
NOTE = ("Annual reports of stocks that still trade today (survivorship bias); a reduced word list; free "
        "unofficial prices. Not financial advice.")


# ---------------------------------------------------------------- text

TAG = re.compile(r"<[^>]+>")
HIDDEN = re.compile(r"<ix:header>.*?</ix:header>|<script.*?</script>|<style.*?</style>", re.S | re.I)
WORD = re.compile(r"[a-z]+")


def to_words(raw):
    t = HIDDEN.sub(" ", raw)
    t = TAG.sub(" ", t)
    t = html.unescape(t).lower()
    return WORD.findall(t)


def features(words, prev=None):
    """words of one 10-K (and the previous 10-K's counts) -> (numbers, word counts)."""
    n = len(words)
    cnt = collections.Counter(words)
    text = " " + " ".join(words) + " "
    out = {"words": n}
    if n < 2000:
        return out, cnt
    # the similarity is taken on content words only: the commonest words would make every report look
    # alike (cosine about 0.999 for everyone)
    content = collections.Counter({w: c for w, c in cnt.items() if len(w) > 3 and w not in STOP})
    pos = sum(cnt[w] for w in POSITIVE)
    neg = sum(cnt[w] for w in NEGATIVE)
    unc = sum(cnt[w] for w in UNCERTAIN)
    out["tone"] = round((pos - neg) * 100.0 / n, 4)
    out["low_uncertainty"] = round(-unc * 100.0 / n, 4)
    dens = {}
    for g, phrases in PHRASES.items():
        hits = sum(text.count(" %s " % p) for p in phrases)
        dens[g] = hits * 10000.0 / n
    out["demand"] = round(dens["demand"], 3)
    out["innovation"] = round(dens["innovation"], 3)
    out["low_supply_risk"] = round(-dens["supply"], 3)
    out["low_geo_exposure"] = round(-dens["geo"], 3)
    out["_geo"] = round(dens["geo"], 3)
    if prev is not None and prev.get("cnt"):
        out["similarity"] = round(cosine(content, prev["cnt"]), 5)
        out["demand_change"] = round(dens["demand"] - prev["demand"], 3)
        out["low_geo_change"] = round(-(dens["geo"] - prev["geo"]), 3)
    return out, content


def cosine(a, b):
    num = sum(v * b.get(k, 0) for k, v in a.items())
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    return num / (na * nb) if na and nb else 0.0


# ---------------------------------------------------------------- SEC

def ten_ks(cik, ua, from_year):
    """[(filing date, accession, primary document)] of the company's 10-Ks since from_year, oldest first."""
    base = "https://data.sec.gov/submissions/"
    doc = json.loads(fd.sec_get(base + "CIK%010d.json" % cik, ua))
    blocks = [doc.get("filings", {}).get("recent", {})]
    for f in doc.get("filings", {}).get("files", []):
        if f.get("filingTo", "9999") >= "%d-01-01" % from_year:
            blocks.append(json.loads(fd.sec_get(base + f["name"], ua)))
    out = set()
    for b in blocks:
        for form, d, acc, prim in zip(b.get("form", []), b.get("filingDate", []), b.get("accessionNumber", []),
                                      b.get("primaryDocument", [])):
            if form == "10-K" and d >= "%d-01-01" % (from_year - 1) and prim:
                out.add((d, acc, prim))
    return sorted(out)


def company_text(cik, ua, from_year, cache):
    """{filing date: features} for one company, cached (filings never change)."""
    p = os.path.join(cache, "sectext-%010d-%d.json.gz" % (cik, from_year)) if cache else None
    if p and os.path.exists(p):
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    out, prev = {}, None
    for d, acc, prim in ten_ks(cik, ua, from_year):
        url = "https://www.sec.gov/Archives/edgar/data/%d/%s/%s" % (cik, acc.replace("-", ""), prim)
        try:
            raw = fd.sec_get(url, ua)
        except fd.FDError:
            continue
        f, cnt = features(to_words(raw[:40000000]), prev)
        if f.get("words", 0) >= 2000:
            out[d] = {k: v for k, v in f.items()}
            prev = {"cnt": cnt, "demand": f["demand"], "geo": f["_geo"]}
    if p:
        os.makedirs(cache, exist_ok=True)
        with gzip.open(p, "wt", encoding="utf-8") as fh:
            json.dump(out, fh)
    return out


# ---------------------------------------------------------------- panels

def text_panel(b, filings):
    """A monthly panel (factors.stock_panel) whose factors are the latest 10-K's numbers filed by
    each month end, at most 400 days old."""
    p = fx.stock_panel(b)
    dates = sorted(filings)
    for key, e in p.items():
        t = b["d"][e["i"]].isoformat()
        known = [d for d in dates if d <= t]
        f = dict.fromkeys(TEXT)
        if known:
            last = known[-1]
            age = (datetime.date.fromisoformat(t) - datetime.date.fromisoformat(last)).days
            if age <= 400:
                for k in TEXT:
                    f[k] = filings[last].get(k)
        e["f"] = f
    return p


def main(argv=None):
    ap = argparse.ArgumentParser(description="10-K text signals backtest (trader-timemachine).")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("backtest")
    p.add_argument("--pool", type=int, default=300)
    p.add_argument("--top", type=int, default=300)
    p.add_argument("--from-year", type=int, default=2015)
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--cache", default=ly.CACHE)
    p.add_argument("--now")
    p.add_argument("--write", nargs="?", const="trader/text-backtest.json", metavar="PATH")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    a.offline, a.no_cache = None, False

    def say(msg):
        if not a.json:
            print(msg, file=sys.stderr)
    try:
        ua = fd.user_agent()
        now = scan.parse_now(a.now)
        syms = fx.liquid_pool(a.pool, a, now)
        m = json.loads(fd.sec_get(fd.TICKERS_URL, ua))
        cik = {v["ticker"].upper().replace("-", "."): int(v["cik_str"]) for v in m.values()}
        syms = [s for s in syms if s in cik]
        say("Reading the 10-Ks of %d companies since %d (cached per company)..." % (len(syms), a.from_year))
        texts, done = {}, 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as ex:
            futs = {ex.submit(company_text, cik[s], ua, a.from_year, a.cache): s for s in syms}
            for f in concurrent.futures.as_completed(futs):
                s = futs[f]
                try:
                    texts[s] = f.result()
                except (fd.FDError, ValueError) as e:
                    say("  %s: %s" % (s, e))
                done += 1
                if done % 25 == 0:
                    say("  %d of %d companies" % (done, len(syms)))
        get = ly._getter(a, now)
        panels = {}
        for s, filings in texts.items():
            if not filings:
                continue
            try:
                b = get(s, "10y")
            except (ly.LYError, scan.ScanError):
                continue
            if len(b["c"]) >= 300:
                panels[s] = text_panel(b, filings)
        spy = get("SPY", "10y")
        doc = fd.run(panels, spy, a.top, names=TEXT)
        doc["filings"] = sum(len(v) for v in texts.values())
        doc["note"] = NOTE
    except (fd.FDError, fx.FXError, ly.LYError, scan.ScanError) as e:
        print("textsignals.py: %s" % e, file=sys.stderr)
        return 1
    if a.write:
        d = os.path.dirname(a.write)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.write, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1, default=str)
    if a.json:
        print(json.dumps(doc, indent=1, default=str))
    else:
        rep = fd.report(doc)
        rep[0] = "10-K text factors: %d annual reports. " % doc["filings"] + rep[0]
        rep[-1] = NOTE
        print("\n".join(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
