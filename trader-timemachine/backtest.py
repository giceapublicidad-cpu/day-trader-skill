#!/usr/bin/env python3
"""Backtest for trader-timemachine: does a setup have an edge across many stocks? Standard library only.

    python3 backtest.py daily                         # the scanner's 5 daily setups, ~100 liquid stocks, 5 years
    python3 backtest.py daily --horizon 5 --cost-pct 0.1
    python3 backtest.py orb                           # opening-range breakouts, ~100 stocks, last 60 days
    python3 backtest.py orb --target 2
    python3 backtest.py daily --symbols AAPL,MSFT,NVDA --years 3
    python3 backtest.py orb --offline FOLDER          # <SYM>-60d5m.json(.gz) files, no network

The Time Machine replays ONE plan on ONE stock. This asks the bigger question first:
when the rule fires on many stocks over a long stretch, does it make money after costs,
and does that hold on data the rule was never looked at on?

daily  The scanner's own find_setups (scan.py), run as of every past close on a
       rolling 63-close window (what the live 3-month scan sees). A signal on day i is
       bought at day i+1's OPEN (you see it after the close) and sold at the CLOSE
       `--horizon` sessions later (default 10; 5 and 20 are shown too). Costs come off
       every trade (--cost-pct, default 0.10 % round trip). One trade at a time per
       stock and setup: a signal while the last one is still open is skipped, so a
       stock that stays oversold for a week counts once.
       Baseline: buying EVERY day of the same stocks, same holding period, same costs.
       A setup only matters if it beats that.
       Context: the market's trend that day (SPY above or below its 50-day average)
       and the stock's 20-day relative strength against SPY.

orb    The pack's opening-range breakout on 60 days of 5-minute bars (all Yahoo
       keeps): a 15-minute range, the first 5-minute bar to CLOSE above its high up to
       15:30 is the entry (at that close), stop at the range midpoint, target 1R
       (--target), out at the 15:55 close otherwise. Stop first when a bar touches
       both. Costs in R: --cost (default 0.02 a share round trip) over the risk.
       Filters compared: breakout bar volume >= 1.5x (bar_rvol), close above VWAP,
       and SPY's daily trend the evening before.

Out of sample: the dates are split in time, the first two thirds and the last third.
A rule that only worked in the first part is not trusted. Every rate comes with a
95 % interval (Wilson for win rates, normal for averages).

Limits, said plainly in every report: the default list is today's big stocks, so the
past is seen through survivors (survivorship bias, it flatters the results). Yahoo's
data is free and unofficial. Averages over overlapping days of different stocks are
not independent, so the intervals are on the optimistic side. A past edge is not a
promise. Not financial advice.
"""

import argparse
import concurrent.futures
import datetime
import gzip
import importlib.util
import json
import math
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def _sibling(folder, name):
    path = os.path.join(os.path.dirname(HERE), folder, name + ".py")
    if not os.path.exists(path):
        raise SystemExit("backtest.py needs %s next to this folder (the pack's own %s)" % (path, name))
    spec = importlib.util.spec_from_file_location("bt_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


scan = _sibling("trader-scanner", "scan")
tm = _sibling("trader-timemachine", "timemachine")

# ~100 liquid US stocks across sectors. Today's names: see the survivorship note above.
DEFAULT_SYMBOLS = (
    "AAPL MSFT NVDA AMZN GOOGL META TSLA AVGO ORCL CRM ADBE NFLX AMD INTC CSCO QCOM TXN IBM "
    "AMAT LRCX MU KLAC ADI MRVL NOW INTU PANW CRWD SNOW PLTR SHOP UBER ABNB PYPL "
    "JPM BAC WFC C GS MS AXP BLK SCHW V MA "
    "XOM CVX COP SLB OXY EOG MPC PSX VLO DVN HAL "
    "UNH JNJ LLY ABBV MRK PFE BMY GILD AMGN VRTX REGN ISRG TMO DHR ABT MDT CVS CI HUM ELV "
    "PG KO PEP COST WMT TGT HD LOW MCD SBUX NKE DIS CMCSA T VZ TMUS BKNG "
    "CAT DE BA GE HON LMT RTX UPS FDX UNP F GM"
).split()
BENCH = "SPY"
WINDOW = 63            # closes the live daily scan sees (3 months)
HORIZONS = (5, 10, 20)
DAILY_YEARS = 5
ORB_RANGE_BARS = 3     # 15 minutes
LAST_ENTRY_SLOT = 71   # the bar that closes at 15:30
FLAT_SLOT = 76         # the bar that closes at 15:55
RVOL_MIN = 1.5
WORKERS = 4
CACHE = "trader/cache"
NOTE = ("Past results on today's big stocks (survivorship bias flatters them), free unofficial data. "
        "A past edge is not a promise. Not financial advice.")


class BTError(Exception):
    pass


# ---------------------------------------------------------------- statistics

def summary(xs):
    """n, mean, median, win rate (x > 0) with its 95 % Wilson interval, and a 95 % interval for the mean."""
    n = len(xs)
    if not n:
        return {"n": 0}
    mean = statistics.mean(xs)
    sd = statistics.stdev(xs) if n > 1 else 0.0
    half = 1.96 * sd / math.sqrt(n) if n > 1 else None
    wins = sum(1 for x in xs if x > 0)
    return {"n": n, "mean": round(mean, 4), "median": round(statistics.median(xs), 4),
            "win": round(wins / float(n), 4), "win_ci95": tm.wilson(wins, n),
            "mean_ci95": (round(mean - half, 4), round(mean + half, 4)) if half is not None else None}


def above(s, base):
    """The whole 95 % interval of the mean is above base."""
    return bool(s and s.get("n", 0) >= 30 and s.get("mean_ci95") and s["mean_ci95"][0] > base)


def judge(ins, oos, base_ins=0.0, base_oos=0.0):
    """One verdict from BOTH halves, each against its own baseline (0 for R):
    edge          the 95 % interval is above the baseline in the first two thirds AND in the last third
    only earlier  it was, but it did not hold out of sample (the usual way a rule stops working)
    only recent   above out of sample but not before: could be this market, not the rule
    worse         out of sample, the whole interval is below the baseline
    no proven edge  otherwise: it could be luck either way."""
    if not oos or oos.get("n", 0) < 30 or not ins or ins.get("n", 0) < 30:
        return "too few trades"
    a, b = above(ins, base_ins), above(oos, base_oos)
    if a and b:
        return "edge"
    if a:
        return "only earlier"
    if b:
        return "only recent"
    if oos.get("mean_ci95") and oos["mean_ci95"][1] < base_oos:
        return "worse"
    return "no proven edge"


def split_date(dates):
    """The date that starts the last third (out of sample)."""
    ds = sorted(set(dates))
    if not ds:
        return None
    return ds[int(len(ds) * 2 / 3)]


# ---------------------------------------------------------------- data

def _cache_path(cache, sym, rng, interval, today):
    return os.path.join(cache, "%s-%s-%s-%s.json.gz" % (sym.upper(), rng, interval, today))


def fetch(sym, rng, interval, cache=None, today=None, offline=None):
    """Yahoo v8 chart JSON text for one symbol. Cached per day under trader/cache."""
    if offline:
        for name in ("%s-%s%s.json" % (sym.upper(), rng, interval), "%s-%s%s.json.gz" % (sym.upper(), rng, interval),
                     "%s.json" % sym.upper(), "%s.json.gz" % sym.upper()):
            p = os.path.join(offline, name)
            if os.path.exists(p):
                op = gzip.open if p.endswith(".gz") else open
                with op(p, "rt", encoding="utf-8") as fh:
                    return fh.read()
        raise BTError("no offline file for %s in %s" % (sym, offline))
    if cache and today:
        p = _cache_path(cache, sym, rng, interval, today)
        if os.path.exists(p):
            with gzip.open(p, "rt", encoding="utf-8") as fh:
                return fh.read()
    try:
        text = scan.yahoo_get(scan.chart_path(sym, rng, interval))
    except scan.ScanError as e:
        raise BTError(str(e))
    if cache and today:
        os.makedirs(cache, exist_ok=True)
        with gzip.open(_cache_path(cache, sym, rng, interval, today), "wt", encoding="utf-8") as fh:
            fh.write(text)
    return text


def fetch_many(symbols, rng, interval, a, today, progress=None):
    """{SYM: text}, {SYM: error}. A few at a time (--workers), politely."""
    got, failed = {}, {}

    def one(sym):
        if a.pause and not a.offline:
            time.sleep(a.pause)
        try:
            return sym, fetch(sym, rng, interval, None if a.no_cache else a.cache, today, a.offline), None
        except BTError as e:
            return sym, None, str(e)

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
        futs = [ex.submit(one, s) for s in symbols]
        for k, f in enumerate(concurrent.futures.as_completed(futs)):
            sym, text, err = f.result()
            if err:
                failed[sym] = err
            else:
                got[sym] = text
            if progress and (k + 1) % 25 == 0:
                progress("  %d of %d charts" % (k + 1, len(symbols)))
    return got, failed


def daily_bars(text, sym, now_utc):
    """[(date, o, h, l, c, v)] of complete daily bars, oldest first."""
    try:
        s = scan.parse_chart(text, sym)
    except scan.ScanError as e:
        raise BTError(str(e))
    now = scan.to_eastern(now_utc)
    today = now.date()
    sess = scan.session(today)
    today_done = sess is None or now.time() >= sess[1]
    out = {}
    for i, ts in enumerate(s["t"]):
        o, h, l, c = (s[k][i] if s.get(k) else None for k in ("o", "h", "l", "c"))
        if None in (o, h, l, c) or ts is None:
            continue
        d = scan.ts_to_eastern(ts).date()
        if d > today or (d == today and not today_done):
            continue
        v = (s["v"][i] or 0) if s.get("v") else 0
        out[d] = (d, float(o), float(h), float(l), float(c), v)
    return [out[d] for d in sorted(out)]


# ---------------------------------------------------------------- daily setups

def market_by_date(spy):
    """{date: (trend, ret20)} from SPY's daily bars, as of each close."""
    closes = [b[4] for b in spy]
    out = {}
    for i, b in enumerate(spy):
        reg = scan.market_regime(closes[max(0, i - 59):i + 1])
        out[b[0]] = (reg["trend"] if reg else None, scan.ret(closes[:i + 1], 20))
    return out


def daily_trades(bars, market, horizons=HORIZONS, cost_pct=0.10):
    """Every signal of the scanner's daily setups on one stock, plus the every-day baseline.
    -> ({setup: {h: [trade]}}, {h: [(date, baseline return)]}). A trade: date, ret (%), trend, rs20."""
    cost = cost_pct
    closes = [b[4] for b in bars]
    setups = {k: {h: [] for h in horizons} for k, _ in scan.SETUPS}
    base = {h: [] for h in horizons}
    busy = {(k, h): -1 for k, _ in scan.SETUPS for h in horizons}   # index the open trade ends on
    for i in range(WINDOW - 1, len(bars) - 1):
        entry = bars[i + 1][1]
        if entry <= 0:
            continue
        d = bars[i][0]
        trend, spy20 = market.get(d, (None, None))
        r20 = scan.ret(closes[:i + 1], 20)
        rs = round(r20 - spy20, 2) if r20 is not None and spy20 is not None else None
        for h in horizons:
            j = i + h
            if j < len(bars):
                base[h].append((d, (bars[j][4] / entry - 1) * 100 - cost))
        tags, _ = scan.find_setups(closes[i - WINDOW + 1:i + 1])
        for k in tags:
            for h in horizons:
                j = i + h
                if j >= len(bars) or i <= busy[(k, h)]:
                    continue
                busy[(k, h)] = j
                setups[k][h].append({"date": d, "ret": (bars[j][4] / entry - 1) * 100 - cost,
                                     "trend": trend, "rs20": rs})
    return setups, base


def run_daily(texts, spy_text, now_utc, horizon=10, cost_pct=0.10):
    """{SYM: chart text} + SPY -> the daily report document."""
    if horizon not in HORIZONS:
        raise BTError("--horizon must be one of %s" % ", ".join(str(h) for h in HORIZONS))
    spy = daily_bars(spy_text, BENCH, now_utc)
    if len(spy) < WINDOW + 50:
        raise BTError("not enough SPY history for the market trend")
    market = market_by_date(spy)
    all_tr = {k: {h: [] for h in HORIZONS} for k, _ in scan.SETUPS}
    base = {h: [] for h in HORIZONS}
    used, skipped = [], {}
    for sym in sorted(texts):
        try:
            bars = daily_bars(texts[sym], sym, now_utc)
        except BTError as e:
            skipped[sym] = str(e)
            continue
        if len(bars) < WINDOW + max(HORIZONS) + 1:
            skipped[sym] = "under %d sessions of history" % (WINDOW + max(HORIZONS) + 1)
            continue
        used.append(sym)
        tr, b = daily_trades(bars, market, HORIZONS, cost_pct)
        for k in tr:
            for h in HORIZONS:
                for t in tr[k][h]:
                    all_tr[k][h].append(dict(t, symbol=sym))
        for h in HORIZONS:
            base[h].extend(b[h])
    if not used:
        raise BTError("no usable stock in the list")
    cut = split_date([b[0] for b in spy[WINDOW:]])
    base_all = summary([r for _, r in base[horizon]])
    base_oos = summary([r for d, r in base[horizon] if d >= cut])
    base_ins = summary([r for d, r in base[horizon] if d < cut])
    rows = []
    for k, label in scan.SETUPS:
        tr = all_tr[k][horizon]
        ins = [t["ret"] for t in tr if t["date"] < cut]
        oos = [t["ret"] for t in tr if t["date"] >= cut]
        s_oos = summary(oos)
        row = {"setup": k, "label": label, "all": summary([t["ret"] for t in tr]),
               "in_sample": summary(ins), "out_of_sample": s_oos,
               "by_horizon": {str(h): summary([t["ret"] for t in all_tr[k][h]]) for h in HORIZONS},
               "market_up": summary([t["ret"] for t in tr if t["trend"] == "up"]),
               "market_down": summary([t["ret"] for t in tr if t["trend"] == "down"]),
               "rs_positive": summary([t["ret"] for t in tr if t["rs20"] is not None and t["rs20"] > 0]),
               "rs_negative": summary([t["ret"] for t in tr if t["rs20"] is not None and t["rs20"] <= 0])}
        row["verdict"] = judge(row["in_sample"], s_oos, base_ins.get("mean", 0.0), base_oos.get("mean", 0.0))
        rows.append(row)
    return {"created_by": "trader-timemachine/backtest", "mode": "daily",
            "created_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "symbols": len(used), "skipped": skipped,
            "from": spy[WINDOW][0].isoformat(), "to": spy[-1][0].isoformat(),
            "out_of_sample_from": cut.isoformat(), "horizon": horizon, "cost_pct": cost_pct,
            "baseline": base_all, "baseline_in_sample": base_ins, "baseline_out_of_sample": base_oos,
            "baseline_by_horizon": {str(h): summary([r for _, r in base[h]]) for h in HORIZONS},
            "setups": rows, "note": NOTE}


# ---------------------------------------------------------------- opening-range breakouts

def orb_trades(sessions, target_r=1.0, cost=0.02, trend_by_date=None):
    """The pack's ORB on each full session. -> [trade]: date, R (after costs), rvol, above_vwap, trend."""
    out = []
    n = ORB_RANGE_BARS
    for d, D in sessions:
        oh = max(b["h"] for b in D[:n])
        ol = min(b["l"] for b in D[:n])
        k = next((i for i in range(n, LAST_ENTRY_SLOT + 1) if D[i]["c"] > oh), None)
        if k is None:
            continue
        e = D[k]["c"]
        s = tm.cents_away((oh + ol) / 2, True)
        risk = e - s
        if risk <= 0.01:
            continue
        t = e + target_r * risk
        oc = None
        for b in D[k + 1:FLAT_SLOT + 1]:
            if b["l"] <= s:
                oc = "stop"
                break
            if b["h"] >= t:
                oc = "target"
                break
        R = target_r if oc == "target" else -1.0 if oc == "stop" else (D[FLAT_SLOT]["c"] - e) / risk
        upto = D[:k + 1]
        vol = sum(b["v"] for b in upto)
        vwap = sum((b["h"] + b["l"] + b["c"]) / 3.0 * b["v"] for b in upto) / vol if vol > 0 else None
        prior = [b["v"] for b in D[1:k]]
        avg = sum(prior) / len(prior) if prior else 0
        prev_trend = None
        if trend_by_date:
            earlier = [x for x in trend_by_date if x < d]
            prev_trend = trend_by_date[max(earlier)] if earlier else None
        out.append({"date": d, "R": R - cost / risk, "outcome": oc or "close",
                    "rvol": (D[k]["v"] / avg) if avg > 0 else None,
                    "above_vwap": (e > vwap) if vwap is not None else None, "trend": prev_trend})
    return out


ORB_FILTERS = [
    ("all", "every breakout", lambda t: True),
    ("rvol", "breakout bar volume >= 1.5x", lambda t: t["rvol"] is not None and t["rvol"] >= RVOL_MIN),
    ("vwap", "closed above VWAP", lambda t: bool(t["above_vwap"])),
    ("rvol_vwap", "volume >= 1.5x and above VWAP",
     lambda t: t["rvol"] is not None and t["rvol"] >= RVOL_MIN and bool(t["above_vwap"])),
    ("market_up", "SPY trend up the evening before", lambda t: t["trend"] == "up"),
    ("market_down", "SPY trend down the evening before", lambda t: t["trend"] == "down"),
    ("rvol_vwap_up", "volume, VWAP and SPY up",
     lambda t: t["rvol"] is not None and t["rvol"] >= RVOL_MIN and bool(t["above_vwap"]) and t["trend"] == "up"),
]


def run_orb(texts, now_utc, target_r=1.0, cost=0.02, spy_daily_text=None):
    trend_by_date = None
    if spy_daily_text:
        spy = daily_bars(spy_daily_text, BENCH, now_utc)
        trend_by_date = {d.isoformat(): v[0] for d, v in market_by_date(spy).items()}
    today = scan.to_eastern(now_utc).date().isoformat()
    trades, used, skipped, dates = [], [], {}, set()
    for sym in sorted(texts):
        try:
            meta, bars, _ = tm.parse_bars(tm.chart_result(texts[sym], sym), now_utc)
        except tm.TMError as e:
            skipped[sym] = str(e)
            continue
        sessions, _ = tm.full_sessions(tm.split_sessions(bars), today)
        if len(sessions) < 10:
            skipped[sym] = "under 10 full sessions"
            continue
        used.append(sym)
        dates.update(d for d, _ in sessions)
        for t in orb_trades(sessions, target_r, cost, trend_by_date):
            trades.append(dict(t, symbol=sym))
    if not used:
        raise BTError("no usable stock in the list")
    cut = split_date(dates)
    rows = []
    for key, label, f in ORB_FILTERS:
        sel = [t for t in trades if f(t)]
        oos = summary([t["R"] for t in sel if t["date"] >= cut])
        rows.append({"filter": key, "label": label, "all": summary([t["R"] for t in sel]),
                     "in_sample": summary([t["R"] for t in sel if t["date"] < cut]),
                     "out_of_sample": oos,
                     "target": sum(1 for t in sel if t["outcome"] == "target"),
                     "stop": sum(1 for t in sel if t["outcome"] == "stop"),
                     "close": sum(1 for t in sel if t["outcome"] == "close")})
        rows[-1]["verdict"] = judge(rows[-1]["in_sample"], oos)
    return {"created_by": "trader-timemachine/backtest", "mode": "orb",
            "created_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "symbols": len(used), "skipped": skipped, "sessions": len(dates),
            "from": min(dates), "to": max(dates), "out_of_sample_from": cut,
            "target_r": target_r, "cost_per_share": cost, "filters": rows, "note": NOTE}


# ---------------------------------------------------------------- output

def _pct(x):
    return "%+.2f %%" % x


def _ci(s, fmt):
    c = s.get("mean_ci95")
    return ("[%s, %s]" % (fmt(c[0]), fmt(c[1]))) if c else "n/a"


def _win(s):
    c = s.get("win_ci95")
    return "%.0f %% [%.0f-%.0f]" % (100 * s["win"], 100 * c[0], 100 * c[1]) if c else "n/a"


def report_daily(doc):
    h = doc["horizon"]
    b = doc["baseline"]
    L = ["Daily setups backtest: %d stocks, %s to %s, buy the next open, sell the close %d sessions later, "
         "%.2f %% costs round trip." % (doc["symbols"], doc["from"], doc["to"], h, doc["cost_pct"]),
         "Out of sample (never used to judge the rules): from %s." % doc["out_of_sample_from"],
         "",
         "Baseline, buying every day of the same stocks: average %s per trade, win %s, %s trades. "
         "First two thirds: %s, last third: %s. Each part of a setup is judged against its own."
         % (_pct(b["mean"]), _win(b), "{:,}".format(b["n"]), _pct(doc["baseline_in_sample"]["mean"]),
            _pct(doc["baseline_out_of_sample"]["mean"])),
         "",
         "%-30s %7s %10s %22s %16s %14s %14s   %s" % ("setup", "trades", "avg", "95 % interval of avg",
                                                     "win [95 %]", "first 2/3", "last 1/3", "verdict"),
         ]
    for r in doc["setups"]:
        a, o = r["all"], r["out_of_sample"]
        if not a.get("n"):
            L.append("%-30s %7d   (never fired)" % (r["label"], 0))
            continue
        i = r["in_sample"]
        L.append("%-30s %7s %10s %22s %16s %14s %14s   %s" % (
            r["label"], "{:,}".format(a["n"]), _pct(a["mean"]), _ci(a, _pct), _win(a),
            _pct(i["mean"]) if i.get("n") else "n/a", _pct(o["mean"]) if o.get("n") else "n/a",
            r["verdict"].upper()))
    L += ["", "By context (average per trade, %d sessions):" % h]
    for r in doc["setups"]:
        if not r["all"].get("n"):
            continue
        parts = []
        for key, name in (("market_up", "market up"), ("market_down", "market down"),
                          ("rs_positive", "stronger than SPY"), ("rs_negative", "weaker than SPY")):
            s = r[key]
            parts.append("%s %s (%s)" % (name, _pct(s["mean"]) if s.get("n") else "n/a", s.get("n", 0)))
        L.append("  %-28s %s" % (r["label"], "; ".join(parts)))
    L += ["", "By holding period (average per trade, all dates):"]
    bh = doc["baseline_by_horizon"]
    L.append("  %-28s %s" % ("baseline (every day)", "; ".join("%s days %s" % (k, _pct(bh[k]["mean"]))
                                                             for k in sorted(bh, key=int))))
    for r in doc["setups"]:
        if r["all"].get("n"):
            L.append("  %-28s %s" % (r["label"], "; ".join(
                "%s days %s" % (k, _pct(v["mean"]) if v.get("n") else "n/a")
                for k, v in sorted(r["by_horizon"].items(), key=lambda kv: int(kv[0])))))
    L += ["", "EDGE = the 95 % interval beats the baseline in BOTH parts. ONLY EARLIER / ONLY RECENT = it held in "
          "one part only, so it is not reliable. NO PROVEN EDGE = it could be luck either way.", doc["note"]]
    return L


def report_orb(doc):
    L = ["Opening-range breakout backtest: %d stocks, %d sessions (%s to %s), 15-min range, stop at the "
         "midpoint, %gR target, out at 3:55 PM, %.2f a share costs." % (
             doc["symbols"], doc["sessions"], doc["from"], doc["to"], doc["target_r"], doc["cost_per_share"]),
         "Out of sample from %s. Results in R after costs (1R = the risk of each trade; 0 = break-even)."
         % doc["out_of_sample_from"], "",
         "%-34s %7s %9s %20s %16s %18s %10s %10s   %s" % ("filter", "trades", "avg R", "95 % interval",
                                                         "win [95 %]", "target/stop/close", "first 2/3",
                                                         "last 1/3", "verdict")]
    for r in doc["filters"]:
        a, o = r["all"], r["out_of_sample"]
        if not a.get("n"):
            L.append("%-34s %7d" % (r["label"], 0))
            continue
        i = r["in_sample"]
        L.append("%-34s %7s %+9.3f %20s %16s %18s %10s %10s   %s" % (
            r["label"], "{:,}".format(a["n"]), a["mean"], _ci(a, lambda x: "%+.3f" % x), _win(a),
            "%d/%d/%d" % (r["target"], r["stop"], r["close"]),
            ("%+.3f" % i["mean"]) if i.get("n") else "n/a", ("%+.3f" % o["mean"]) if o.get("n") else "n/a",
            r["verdict"].upper()))
    L += ["", "EDGE = the 95 % interval is above 0R in BOTH parts. Only 60 days of 5-minute bars exist for "
          "free, so treat any edge here as a lead to keep testing, not as proof.", doc["note"]]
    return L


# ---------------------------------------------------------------- commands

def _symbols(a):
    if a.symbols:
        syms = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    else:
        syms = list(DEFAULT_SYMBOLS)
    if a.limit:
        syms = syms[:a.limit]
    return [s for s in syms if s != BENCH]


def _say(a):
    def p(msg):
        if not a.json:
            print(msg, file=sys.stderr)
    return p


def cmd_daily(a):
    now = scan.parse_now(a.now)
    today = scan.to_eastern(now).date().isoformat()
    syms = _symbols(a)
    rng = "%dy" % a.years
    say = _say(a)
    say("Fetching %d years of daily bars for %d stocks and SPY..." % (a.years, len(syms)))
    texts, failed = fetch_many(syms + [BENCH], rng, "1d", a, today, say)
    if BENCH not in texts:
        raise BTError("could not get SPY: %s" % failed.get(BENCH, "no data"))
    spy = texts.pop(BENCH)
    doc = run_daily(texts, spy, now, a.horizon, a.cost_pct)
    doc["failed"] = failed
    return doc, report_daily


def cmd_orb(a):
    now = scan.parse_now(a.now)
    today = scan.to_eastern(now).date().isoformat()
    syms = _symbols(a)
    say = _say(a)
    say("Fetching 60 days of 5-minute bars for %d stocks..." % len(syms))
    texts, failed = fetch_many(syms, "60d", "5m", a, today, say)
    spy = None
    if not a.offline:
        try:
            spy = fetch(BENCH, "1y", "1d", None if a.no_cache else a.cache, today)
        except BTError:
            spy = None
    doc = run_orb(texts, now, a.target, a.cost, spy)
    doc["failed"] = failed
    return doc, report_orb


def main(argv=None):
    ap = argparse.ArgumentParser(description="Backtest the pack's setups across many stocks (trader-timemachine).")
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--symbols", help="comma-separated tickers (default: ~100 liquid US stocks)")
        p.add_argument("--limit", type=int, help="only the first N symbols")
        p.add_argument("--workers", type=int, default=WORKERS, help="charts fetched at once (%d)" % WORKERS)
        p.add_argument("--pause", type=float, default=0.2, help="seconds before each request")
        p.add_argument("--cache", default=CACHE, help="where downloaded charts are kept for the day (%s)" % CACHE)
        p.add_argument("--no-cache", action="store_true")
        p.add_argument("--offline", metavar="DIR", help="read <SYM>-<range><interval>.json(.gz) files instead")
        p.add_argument("--now", help='pretend it is this time ("2026-10-19 16:30" New York)')
        p.add_argument("--write", nargs="?", const="trader/backtest.json", metavar="PATH",
                       help="save the result (default trader/backtest.json)")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("daily", help="the scanner's daily setups over years of daily bars")
    common(p)
    p.add_argument("--years", type=int, default=DAILY_YEARS, choices=[1, 2, 5, 10])
    p.add_argument("--horizon", type=int, default=10, help="sessions to hold (5, 10 or 20)")
    p.add_argument("--cost-pct", type=float, default=0.10, help="round-trip costs in percent (0.10)")
    p = sub.add_parser("orb", help="opening-range breakouts over 60 days of 5-minute bars")
    common(p)
    p.add_argument("--target", type=float, default=1.0, help="target in R (1)")
    p.add_argument("--cost", type=float, default=0.02, help="round-trip costs, dollars a share (0.02)")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        doc, rep = {"daily": cmd_daily, "orb": cmd_orb}[a.cmd](a)
    except (BTError, scan.ScanError, tm.TMError) as e:
        print("backtest.py: %s" % e, file=sys.stderr)
        return 1
    if a.write:
        d = os.path.dirname(a.write)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.write, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1, default=str)
            fh.write("\n")
    if a.json:
        print(json.dumps(doc, indent=1, default=str))
    else:
        print("\n".join(rep(doc)))
        if doc.get("failed"):
            print("No data for %d symbol(s): %s." % (len(doc["failed"]), ", ".join(sorted(doc["failed"]))))
        if a.write:
            print("Wrote %s." % a.write)
    return 0


if __name__ == "__main__":
    sys.exit(main())
