#!/usr/bin/env python3
"""Multi-layer analysis for trader-timemachine: 17 measurable layers on any asset, and a backtest
that tells which of them (if any) relate to what the price did next. Standard library only.

    python3 layers.py backtest                       # 65 assets, 10 years of daily bars, 10-session horizon
    python3 layers.py backtest --classes crypto,fx --horizon 5
    python3 layers.py backtest --write-model         # save the learned weights to trader/layers-model.json
    python3 layers.py now AAPL GC=F BTC-USD          # today's layers, score and verdict for each asset
    python3 layers.py now ^GSPC --json

Asset classes: stock, index, fx, commodity, crypto (from the symbol: ^ index, =X fx, =F future,
-USD crypto, anything else a stock). Data: Yahoo's free daily bars, dated in each market's own
time zone; a bar still in progress is never used.

The layers, each a vote of +1 (bullish), -1 (bearish) or 0 (neutral) as of a day's close,
using only data known by that close:
  structure      20-day highs AND lows above the 20 days before (+1), both below (-1)
  timeframes     close above its 20-day EMA, 50-day and 200-day averages (+1), below all three (-1)
  ichimoku       above the cloud with tenkan over kijun (+1), below with tenkan under (-1)
  averages       EMA 20 > EMA 50 > SMA 200 (+1), the reverse (-1)
  volume         OBV and price both up over 20 days (+1), both down (-1); none for fx and some indices
  price_action   closed in the top quarter of the day's range and above yesterday's high (+1), mirror (-1)
  rsi            RSI 14 over 55 (+1), under 45 (-1)
  macd           MACD histogram (12, 26, 9) above zero (+1), below (-1)
  adx            ADX 14 over 20: +DI over -DI (+1), under (-1); no trend (0)
  cci            CCI 20 over +100 (+1), under -100 (-1)
  macro          dollar index AND 10-year yield both under their 50-day average (+1), both over (-1)
  correlation    60-day correlation with the class benchmark over 0.3 in size, times the benchmark's
                 trend: rides with a rising benchmark or against a falling one (+1), the opposite (-1)
  sentiment      VIX over 30, fear (+1, contrarian), VIX under 14, complacency (-1)
  rel_strength   60-day return above the class benchmark's (+1), below (-1)
  levels         broke the 60-day high (+1) or low (-1); else a pullback to the lower 38.2 % of the
                 range above the 200-day average (+1), or a bounce to the upper 38.2 % below it (-1)
  smc            close above the last confirmed swing high (break of structure, +1), below the
                 last swing low (-1); swings are 5-bar fractals
  seasonality    the same calendar month was up on average in the earlier years (+1), down (-1)
Benchmarks: S&P 500 for stocks and indices, the dollar index for fx and commodities, bitcoin
for crypto. A layer that cannot be worked out (no volume, the asset is its own benchmark,
not enough history) is left out, never counted as neutral.

backtest  For each asset and day: the layers, and the return from the NEXT open to the close
          `--horizon` sessions later (5, 10 or 20). It reports, by asset class:
          1. each layer alone: its correlation with the next move (the information coefficient,
             IC) and the average return when it said +1 against -1. Returns are also divided by
             each asset's own recent volatility so classes can be compared.
          2. which layers repeat each other (correlation of their votes over 0.6).
          3. the prompt's rule: how often 90 % or more of the layers agreed, and what followed;
             and the return by share of bullish layers.
          4. a score with weights learned from the FIRST two thirds of the dates only (each
             layer weighs its IC there, zero unless its t-statistic is 2 or more), tested on the
             LAST third: does a higher score come before better returns, by score quintile, with
             how often the price was higher (a probability measured, with its 95 % interval).
          Costs come off every return (stock 0.10 %, index 0.05 %, fx 0.03 %, commodity 0.10 %,
          crypto 0.20 %, round trip). Overlapping days are not independent: intervals use n / horizon.

now       The layers for today, the learned score and its quintile (with --model, written by
          backtest --write-model), the measured probability for that quintile, an entry at the
          last close, a stop 1.5 ATR below, a target 3 ATR above (2R) and one verdict:
          CONFIRM only when the score is in the top quintile AND that class's model held up out
          of sample; REJECT in the bottom quintile; WAIT otherwise. The stop and target are a
          plan, not something this backtest tested.

Not financial advice. Past relations can vanish; the data is free and unofficial; today's
assets are survivors, which flatters the past.
"""

import argparse
import bisect
import datetime
import gzip
import importlib.util
import json
import math
import os
import statistics
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))


def _sibling(folder, name):
    path = os.path.join(os.path.dirname(HERE), folder, name + ".py")
    spec = importlib.util.spec_from_file_location("ly_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


scan = _sibling("trader-scanner", "scan")
tm = _sibling("trader-timemachine", "timemachine")

UNIVERSE = {
    "stock": ("AAPL MSFT NVDA AMZN GOOGL META TSLA AVGO ORCL CRM AMD INTC NFLX ADBE JPM BAC GS MS V MA "
              "XOM CVX COP UNH JNJ LLY MRK PFE PG KO PEP WMT COST HD MCD DIS CAT BA GE HON").split(),
    "index": "^GSPC ^NDX ^DJI ^RUT ^GDAXI ^FTSE ^N225 ^MXX".split(),
    "fx": "EURUSD=X GBPUSD=X USDJPY=X USDMXN=X AUDUSD=X USDCAD=X".split(),
    "commodity": "GC=F SI=F CL=F NG=F HG=F ZC=F".split(),
    "crypto": ("BTC-USD ETH-USD SOL-USD XRP-USD BNB-USD ADA-USD DOGE-USD AVAX-USD LINK-USD LTC-USD DOT-USD "
               "TRX-USD BCH-USD XLM-USD").split(),
}
CLASSES = ["stock", "index", "fx", "commodity", "crypto"]
CONTEXT = {"spx": "^GSPC", "dxy": "DX-Y.NYB", "tnx": "^TNX", "vix": "^VIX", "btc": "BTC-USD"}
BENCH = {"stock": "spx", "index": "spx", "fx": "dxy", "commodity": "dxy", "crypto": "btc"}
COST = {"stock": 0.10, "index": 0.05, "fx": 0.03, "commodity": 0.10, "crypto": 0.20}   # % round trip
LAYERS = ["structure", "timeframes", "ichimoku", "averages", "volume", "price_action", "rsi", "macd", "adx",
          "cci", "macro", "correlation", "sentiment", "rel_strength", "levels", "smc", "seasonality"]
HORIZONS = (5, 10, 20)
WARMUP = 260           # bars before the first day scored (200-day average + the Ichimoku shift)
MIN_T = 2.0            # a layer gets a weight only with a t-statistic this big in the first two thirds
CACHE = "trader/cache"
MODEL = "trader/layers-model.json"
NOTE = ("Measured on today's assets (survivors flatter the past) with free unofficial data. A relation in the "
        "past can vanish. Not financial advice.")


class LYError(Exception):
    pass


def asset_class(sym):
    s = sym.upper()
    for k, v in UNIVERSE.items():
        if s in v:
            return k
    if s.startswith("^"):
        return "index"
    if s.endswith("=X"):
        return "fx"
    if s.endswith("=F"):
        return "commodity"
    if s.endswith("-USD"):
        return "crypto"
    return "stock"


# ---------------------------------------------------------------- data

def chart_path(sym, rng):
    return "/v8/finance/chart/%s?range=%s&interval=1d" % (urllib.parse.quote(sym.upper(), safe=""), rng)


def _safe(sym):
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in sym.upper())


def fetch(sym, rng, cache=None, today=None, offline=None):
    if offline:
        for name in ("%s.json" % _safe(sym), "%s.json.gz" % _safe(sym)):
            p = os.path.join(offline, name)
            if os.path.exists(p):
                op = gzip.open if p.endswith(".gz") else open
                with op(p, "rt", encoding="utf-8") as fh:
                    return fh.read()
        raise LYError("no offline file for %s" % sym)
    p = os.path.join(cache, "%s-%s-1d-%s.json.gz" % (_safe(sym), rng, today)) if cache and today else None
    if p and os.path.exists(p):
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            return fh.read()
    try:
        text = scan.yahoo_get(chart_path(sym, rng))
    except scan.ScanError as e:
        raise LYError("%s: %s" % (sym, e))
    if p:
        os.makedirs(cache, exist_ok=True)
        with gzip.open(p, "wt", encoding="utf-8") as fh:
            fh.write(text)
    return text


def bars_from_chart(text, sym, now_utc):
    """-> {"d": [date], "o", "h", "l", "c", "v"} of complete daily bars, dated in the market's own
    time zone (meta gmtoffset). Today's bar is dropped while it can still change: always for
    crypto, fx and futures (their day runs into the evening or past midnight); for stocks and cash
    indices until 18:00 local."""
    try:
        doc = json.loads(text)
        res = doc["chart"]["result"][0]
    except (ValueError, KeyError, TypeError, IndexError):
        raise LYError("no data for %s" % sym)
    meta = res.get("meta") or {}
    gran = meta.get("dataGranularity")
    if gran and gran != "1d":
        raise LYError("%s came back in %s bars, not daily (Yahoo does that for range=max)" % (sym, gran))
    off = int(meta.get("gmtoffset") or 0)
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0] or {}
    ts = res.get("timestamp") or []
    local_now = now_utc + datetime.timedelta(seconds=off)
    today = local_now.date()
    # stocks and cash indices close in the afternoon; futures and fx reopen the same evening and
    # crypto never closes, so their bar for today is always still moving
    keep_today = asset_class(sym) in ("stock", "index") and local_now.hour >= 18
    rows, empty = {}, set()
    for i, t in enumerate(ts):
        vals = [(q.get(k) or [None] * len(ts))[i] if i < len(q.get(k) or []) else None
                for k in ("open", "high", "low", "close", "volume")]
        o, h, l, c, v = vals
        if t is None:
            continue
        d = (datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=int(t) + off)).date()
        if d > today or (d == today and not keep_today):
            continue
        if None in (o, h, l, c) or c <= 0:
            empty.add(d)                         # Yahoo listed a finished day without a price
            continue
        rows[d] = (float(o) if o > 0 else float(c), float(h), float(l), float(c), float(v or 0))
    ds = sorted(rows)
    return {"d": ds, "o": [rows[d][0] for d in ds], "h": [rows[d][1] for d in ds], "l": [rows[d][2] for d in ds],
            "c": [rows[d][3] for d in ds], "v": [rows[d][4] for d in ds],
            # finished days after the last good bar that Yahoo listed with no close (a gap it may fill later)
            "empty_after": sorted(d for d in empty if not ds or d > ds[-1])}


def hourly_days(text):
    """{UTC date: (open, high, low, close, volume, hours)} from a Yahoo 1-hour chart JSON."""
    try:
        res = json.loads(text)["chart"]["result"][0]
    except (ValueError, KeyError, TypeError, IndexError):
        return {}
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0] or {}
    out = {}
    for i, t in enumerate(res.get("timestamp") or []):
        try:
            o, h, l, c, v = (q[k][i] for k in ("open", "high", "low", "close", "volume"))
        except (KeyError, IndexError, TypeError):
            continue
        if t is None or None in (o, h, l, c) or c <= 0:
            continue
        d = (datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=int(t))).date()
        x = out.get(d)
        out[d] = (x[0] if x else float(o), max(x[1], h) if x else float(h), min(x[2], l) if x else float(l),
                  float(c), (x[4] if x else 0.0) + float(v or 0), (x[5] if x else 0) + 1)
    return out


def fill_from_hourly(b, text):
    """Rebuilds the finished crypto days Yahoo listed empty at the end of the daily series (b["empty_after"])
    from Yahoo's own 1-hour bars of those days, only when all 24 hours are there and the days follow the
    last good bar. Open, high, low and close come from the hours; the hours' volume is far below the daily
    figure, so it is scaled by the median ratio daily / hourly of the days both cover (a calculation). The
    rebuilt dates go to b["filled"]. Returns b."""
    days = hourly_days(text)
    if not b.get("empty_after") or not b.get("d") or not days:
        return b
    ratios = sorted(b["v"][i] / days[d][4] for i, d in enumerate(b["d"])
                    if d in days and days[d][5] == 24 and days[d][4] > 0 and b["v"][i] > 0)
    ratio = ratios[len(ratios) // 2] if ratios else None
    filled = []
    for d in sorted(b["empty_after"]):
        x = days.get(d)
        if not x or x[5] < 24 or d != b["d"][-1] + datetime.timedelta(days=1):
            break
        for k, val in zip(("d", "o", "h", "l", "c", "v"), (d, x[0], x[1], x[2], x[3], x[4] * ratio if ratio else 0.0)):
            b[k].append(val)
        filled.append(d)
    b["filled"] = filled
    b["empty_after"] = [d for d in b["empty_after"] if d not in filled]
    return b


# ---------------------------------------------------------------- indicators (lists aligned with the bars)

def sma(x, n):
    out, s = [None] * len(x), 0.0
    for i, v in enumerate(x):
        s += v
        if i >= n:
            s -= x[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(x, n):
    out = [None] * len(x)
    if len(x) < n:
        return out
    k = 2.0 / (n + 1)
    e = sum(x[:n]) / n
    out[n - 1] = e
    for i in range(n, len(x)):
        e = x[i] * k + e * (1 - k)
        out[i] = e
    return out


def ema_opt(x, n):
    """EMA of a list that starts with None."""
    first = next((i for i, v in enumerate(x) if v is not None), None)
    out = [None] * len(x)
    if first is None:
        return out
    tail = ema(x[first:], n)
    out[first:] = tail
    return out


def rsi_series(c, n=14):
    out = [None] * len(c)
    if len(c) <= n:
        return out
    g = [max(0.0, c[i] - c[i - 1]) for i in range(1, len(c))]
    lo = [max(0.0, c[i - 1] - c[i]) for i in range(1, len(c))]
    ag, al = sum(g[:n]) / n, sum(lo[:n]) / n
    out[n] = 100 - 100 / (1 + ag / al) if al else 100.0
    for i in range(n, len(g)):
        ag = (ag * (n - 1) + g[i]) / n
        al = (al * (n - 1) + lo[i]) / n
        out[i + 1] = 100 - 100 / (1 + ag / al) if al else 100.0
    return out


def wilder(x, n):
    """Wilder's smoothing of a list (first value = the average of the first n)."""
    out = [None] * len(x)
    if len(x) < n:
        return out
    s = sum(x[:n]) / n
    out[n - 1] = s
    for i in range(n, len(x)):
        s = (s * (n - 1) + x[i]) / n
        out[i] = s
    return out


def atr_adx(h, l, c, n=14):
    """(atr, adx, +di, -di) lists."""
    m = len(c)
    tr, pdm, mdm = [0.0] * m, [0.0] * m, [0.0] * m
    for i in range(1, m):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm[i] = up if up > dn and up > 0 else 0.0
        mdm[i] = dn if dn > up and dn > 0 else 0.0
    atr = [None] + wilder(tr[1:], n)
    sp, sm = [None] + wilder(pdm[1:], n), [None] + wilder(mdm[1:], n)
    pdi, mdi, dx = [None] * m, [None] * m, [None] * m
    for i in range(m):
        if atr[i]:
            pdi[i] = 100 * sp[i] / atr[i]
            mdi[i] = 100 * sm[i] / atr[i]
            s = pdi[i] + mdi[i]
            dx[i] = 100 * abs(pdi[i] - mdi[i]) / s if s else 0.0
    first = next((i for i, v in enumerate(dx) if v is not None), None)
    adx = [None] * m
    if first is not None:
        adx[first:] = wilder(dx[first:], n)
    return atr, adx, pdi, mdi


def cci_series(h, l, c, n=20):
    tp = [(a + b + d) / 3.0 for a, b, d in zip(h, l, c)]
    out = [None] * len(c)
    for i in range(n - 1, len(c)):
        w = tp[i - n + 1:i + 1]
        m = sum(w) / n
        md = sum(abs(x - m) for x in w) / n
        out[i] = (tp[i] - m) / (0.015 * md) if md else 0.0
    return out


def obv_series(c, v):
    out, s = [0.0] * len(c), 0.0
    for i in range(1, len(c)):
        s += v[i] if c[i] > c[i - 1] else -v[i] if c[i] < c[i - 1] else 0.0
        out[i] = s
    return out


def mid_of(h, l, i, n):
    """(highest high + lowest low) / 2 of the n bars ending at i."""
    return (max(h[i - n + 1:i + 1]) + min(l[i - n + 1:i + 1])) / 2.0


def swings(h, l):
    """Fractal swing highs / lows: index i is a swing high if its high beats the 2 bars on each side.
    -> (list of (confirmed_at, price) highs, same for lows). Confirmed 2 bars later."""
    sh, sl = [], []
    for i in range(2, len(h) - 2):
        if h[i] > max(h[i - 2], h[i - 1], h[i + 1], h[i + 2]):
            sh.append((i + 2, h[i]))
        if l[i] < min(l[i - 2], l[i - 1], l[i + 1], l[i + 2]):
            sl.append((i + 2, l[i]))
    return sh, sl


def last_confirmed(sw, i):
    """Price of the last swing confirmed at or before bar i."""
    k = bisect.bisect_right([x[0] for x in sw], i) - 1
    return sw[k][1] if k >= 0 else None


class Ctx(object):
    """A context series (SPX, DXY, ...) looked up as of a date: the latest close on or before it."""

    def __init__(self, bars):
        self.d = bars["d"]
        self.c = bars["c"]
        self.s50 = sma(self.c, 50)
        self.ret = [None] + [self.c[i] / self.c[i - 1] - 1 for i in range(1, len(self.c))]

    def idx(self, d):
        k = bisect.bisect_right(self.d, d) - 1
        return k if k >= 0 else None


# ---------------------------------------------------------------- the layers

def sign(x):
    return 1 if x > 0 else -1 if x < 0 else 0


def prepare(b):
    """Every indicator for one asset's bars."""
    c, h, l, v = b["c"], b["h"], b["l"], b["v"]
    p = {"e20": ema(c, 20), "e50": ema(c, 50), "s50": sma(c, 50), "s200": sma(c, 200),
         "rsi": rsi_series(c), "cci": cci_series(h, l, c), "obv": obv_series(c, v)}
    e12, e26 = ema(c, 12), ema(c, 26)
    macd = [a - b2 if a is not None and b2 is not None else None for a, b2 in zip(e12, e26)]
    sig = ema_opt(macd, 9)
    p["hist"] = [a - b2 if a is not None and b2 is not None else None for a, b2 in zip(macd, sig)]
    p["atr"], p["adx"], p["pdi"], p["mdi"] = atr_adx(h, l, c)
    p["sh"], p["sl"] = swings(h, l)
    p["ret"] = [None] + [c[i] / c[i - 1] - 1 for i in range(1, len(c))]
    # month returns known by each bar: {(year, month): return} of COMPLETED months
    p["month_close"] = {}
    for i, d in enumerate(b["d"]):
        p["month_close"][(d.year, d.month)] = c[i]
    return p


def corr(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    sxx = sum((a - mx) ** 2 for a in xs)
    syy = sum((b - my) ** 2 for b in ys)
    return sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else None


def seasonality(b, p, i):
    d = b["d"][i]
    mc = p["month_close"]
    rets = []
    for y in range(d.year - 10, d.year):
        prev = (y, d.month - 1) if d.month > 1 else (y - 1, 12)
        if (y, d.month) in mc and prev in mc:
            rets.append(mc[(y, d.month)] / mc[prev] - 1)
    return sign(sum(rets) / len(rets)) if len(rets) >= 3 else None


def layers_at(b, p, i, cls, ctx, bench_key):
    """The 17 votes at bar i (None = cannot be worked out)."""
    c, h, l, v = b["c"], b["h"], b["l"], b["v"]
    x = c[i]
    out = {}
    hh, hl = max(h[i - 19:i + 1]) > max(h[i - 39:i - 19]), min(l[i - 19:i + 1]) > min(l[i - 39:i - 19])
    lh, ll = max(h[i - 19:i + 1]) < max(h[i - 39:i - 19]), min(l[i - 19:i + 1]) < min(l[i - 39:i - 19])
    out["structure"] = 1 if hh and hl else -1 if lh and ll else 0
    ups = [x > p["e20"][i], x > p["s50"][i], x > p["s200"][i]]
    out["timeframes"] = 1 if all(ups) else -1 if not any(ups) else 0
    tk, kj = mid_of(h, l, i, 9), mid_of(h, l, i, 26)
    j = i - 26
    span_a = (mid_of(h, l, j, 9) + mid_of(h, l, j, 26)) / 2.0
    span_b = mid_of(h, l, j, 52)
    out["ichimoku"] = 1 if x > max(span_a, span_b) and tk > kj else -1 if x < min(span_a, span_b) and tk < kj else 0
    e20, e50, s200 = p["e20"][i], p["e50"][i], p["s200"][i]
    out["averages"] = 1 if e20 > e50 > s200 else -1 if e20 < e50 < s200 else 0
    if sum(v[i - 19:i + 1]) > 0 and all(vv > 0 for vv in v[i - 19:i + 1]):
        do, dc = p["obv"][i] - p["obv"][i - 20], x - c[i - 20]
        out["volume"] = 1 if do > 0 and dc > 0 else -1 if do < 0 and dc < 0 else 0
    else:
        out["volume"] = None
    rng = h[i] - l[i]
    if rng > 0:
        pos = (x - l[i]) / rng
        out["price_action"] = 1 if pos >= 0.75 and x > h[i - 1] else -1 if pos <= 0.25 and x < l[i - 1] else 0
    else:
        out["price_action"] = 0
    r = p["rsi"][i]
    out["rsi"] = 1 if r > 55 else -1 if r < 45 else 0
    out["macd"] = sign(p["hist"][i]) if p["hist"][i] is not None else None
    adx = p["adx"][i]
    out["adx"] = (1 if p["pdi"][i] > p["mdi"][i] else -1) if adx is not None and adx > 20 else 0
    cc = p["cci"][i]
    out["cci"] = 1 if cc > 100 else -1 if cc < -100 else 0
    d = b["d"][i]
    dx, tn = ctx["dxy"], ctx["tnx"]
    a, t = dx.idx(d), tn.idx(d)
    if a is not None and t is not None and dx.s50[a] and tn.s50[t]:
        du, tu = dx.c[a] > dx.s50[a], tn.c[t] > tn.s50[t]
        out["macro"] = -1 if du and tu else 1 if not du and not tu else 0
    else:
        out["macro"] = None
    bench = ctx[bench_key]
    k = bench.idx(d)
    own = b.get("is_bench", False)
    if k is not None and k >= 60 and bench.s50[k] and not own:
        # align the last 60 daily returns by date
        bd = {bench.d[m]: bench.ret[m] for m in range(k - 59, k + 1)}
        pairs = [(p["ret"][m], bd[b["d"][m]]) for m in range(i - 59, i + 1) if b["d"][m] in bd]
        rc = corr([q[0] for q in pairs], [q[1] for q in pairs]) if len(pairs) >= 30 else None
        trend = 1 if bench.c[k] > bench.s50[k] else -1
        out["correlation"] = (sign(rc) * trend if abs(rc) > 0.3 else 0) if rc is not None else None
        r60 = x / c[i - 60] - 1
        b60 = bench.c[k] / bench.c[k - 60] - 1
        out["rel_strength"] = 1 if r60 > b60 else -1
    else:
        out["correlation"] = out["rel_strength"] = None
    vx = ctx["vix"]
    kv = vx.idx(d)
    out["sentiment"] = (1 if vx.c[kv] > 30 else -1 if vx.c[kv] < 14 else 0) if kv is not None else None
    hi60, lo60 = max(h[i - 60:i]), min(l[i - 60:i])
    if x > hi60:
        out["levels"] = 1
    elif x < lo60:
        out["levels"] = -1
    else:
        pos = (x - lo60) / (hi60 - lo60) if hi60 > lo60 else 0.5
        out["levels"] = 1 if pos <= 0.382 and x > s200 else -1 if pos >= 0.618 and x < s200 else 0
    sh, sl = last_confirmed(p["sh"], i - 1), last_confirmed(p["sl"], i - 1)
    out["smc"] = 1 if sh is not None and x > sh else -1 if sl is not None and x < sl else 0
    out["seasonality"] = seasonality(b, p, i)
    return out


# ---------------------------------------------------------------- statistics

def stats(xs, h):
    """mean, 95 % interval (n / h effective samples), share above 0 with its Wilson interval."""
    n = len(xs)
    if n < 2:
        return {"n": n}
    m = statistics.mean(xs)
    ne = max(2, n // h)
    half = 1.96 * statistics.stdev(xs) / math.sqrt(ne)
    up = sum(1 for x in xs if x > 0)
    wl = tm.wilson(int(round(up * ne / float(n))), ne)
    return {"n": n, "mean": round(m, 4), "ci95": (round(m - half, 4), round(m + half, 4)),
            "p_up": round(up / float(n), 4), "p_up_ci95": wl}


def ic_stats(xs, ys, h):
    """Correlation of layer votes with next returns, and its t-statistic on n / h samples."""
    r = corr(xs, ys)
    if r is None:
        return {"ic": None, "t": None, "n": len(xs)}
    ne = max(3, len(xs) // h)
    t = r * math.sqrt((ne - 2) / max(1e-12, 1 - r * r))
    return {"ic": round(r, 4), "t": round(t, 2), "n": len(xs)}


# ---------------------------------------------------------------- building the table

def asset_rows(sym, b, ctx, horizon):
    """One row a day: date, layers, net return % (next open to the close `horizon` later), and that
    return over the asset's 20-day volatility scaled to the horizon."""
    cls = asset_class(sym)
    p = prepare(b)
    rows = []
    n = len(b["c"])
    for i in range(WARMUP, n - horizon - 1):
        entry = b["o"][i + 1]
        if entry <= 0:
            continue
        rets = [r for r in p["ret"][i - 19:i + 1] if r is not None]
        vol = statistics.pstdev(rets) if len(rets) > 5 else 0
        if vol <= 0:
            continue
        ret = (b["c"][i + horizon] / entry - 1) * 100 - COST[cls]
        rows.append({"d": b["d"][i], "sym": sym, "cls": cls,
                     "L": layers_at(b, p, i, cls, ctx, BENCH[cls]),
                     "ret": ret, "z": ret / 100.0 / (vol * math.sqrt(horizon))})
    return rows


def share_bullish(L):
    vals = [v for v in L.values() if v is not None]
    return sum(1 for v in vals if v > 0) / float(len(vals)) if vals else None


def score(L, w):
    num = den = 0.0
    for k, wk in w.items():
        if wk and L.get(k) is not None:
            num += wk * L[k]
            den += abs(wk)
    return num / den if den else None


def quintiles(xs):
    s = sorted(xs)
    return [s[int(len(s) * q)] for q in (0.2, 0.4, 0.6, 0.8)] if s else []


def bucket(x, th):
    return bisect.bisect_right(th, x)


BANDS = [(0.0, 0.3, "under 30 %"), (0.3, 0.5, "30-50 %"), (0.5, 0.7, "50-70 %"), (0.7, 0.9, "70-90 %"),
         (0.9, 1.01, "90 % or more (the prompt's rule)")]


def analyse(rows, horizon, cut):
    """Everything for one group of rows (a class, or all)."""
    ins = [r for r in rows if r["d"] < cut - datetime.timedelta(days=int(horizon * 1.5) + 1)]
    oos = [r for r in rows if r["d"] >= cut]
    out = {"rows": len(rows), "in_sample": len(ins), "out_of_sample": len(oos),
           "baseline": stats([r["ret"] for r in rows], horizon),
           "baseline_oos": stats([r["ret"] for r in oos], horizon)}
    layers = {}
    for k in LAYERS:
        have = [r for r in rows if r["L"].get(k) is not None]
        if len(have) < 100:
            layers[k] = {"n": len(have)}
            continue
        e = {"all": ic_stats([r["L"][k] for r in have], [r["z"] for r in have], horizon),
             "in": ic_stats([r["L"][k] for r in ins if r["L"].get(k) is not None],
                            [r["z"] for r in ins if r["L"].get(k) is not None], horizon),
             "oos": ic_stats([r["L"][k] for r in oos if r["L"].get(k) is not None],
                             [r["z"] for r in oos if r["L"].get(k) is not None], horizon),
             "bull": stats([r["ret"] for r in have if r["L"][k] > 0], horizon),
             "bear": stats([r["ret"] for r in have if r["L"][k] < 0], horizon),
             "share_bull": round(sum(1 for r in have if r["L"][k] > 0) / float(len(have)), 3)}
        layers[k] = e
    out["layers"] = layers
    out["bands"] = []
    for lo, hi, label in BANDS:
        sel = [r for r in rows if r["share"] is not None and lo <= r["share"] < hi]
        out["bands"].append({"label": label, "all": stats([r["ret"] for r in sel], horizon),
                             "oos": stats([r["ret"] for r in sel if r["d"] >= cut], horizon)})
    # learned weights: first two thirds only
    w = {}
    for k in LAYERS:
        e = layers[k].get("in") if isinstance(layers[k], dict) else None
        w[k] = round(e["ic"], 4) if e and e.get("t") is not None and abs(e["t"]) >= MIN_T else 0.0
    out["weights"] = w
    s_in = [score(r["L"], w) for r in ins]
    s_in = [x for x in s_in if x is not None]
    th = quintiles(s_in) if any(w.values()) else []
    out["thresholds"] = [round(t, 4) for t in th]
    qs = []
    if th:
        scored = [(score(r["L"], w), r) for r in oos]
        scored = [(s, r) for s, r in scored if s is not None]
        out["score_ic_oos"] = ic_stats([s for s, _ in scored], [r["z"] for _, r in scored], horizon)
        for qn in range(5):
            sel = [r for s, r in scored if bucket(s, th) == qn]
            sel_in = [r for r in ins if score(r["L"], w) is not None and bucket(score(r["L"], w), th) == qn]
            qs.append({"quintile": qn + 1, "in": stats([r["ret"] for r in sel_in], horizon),
                       "oos": stats([r["ret"] for r in sel], horizon)})
    out["quintiles"] = qs
    ic = out.get("score_ic_oos") or {}
    q1 = qs[0]["oos"] if qs else {}
    q5 = qs[-1]["oos"] if qs else {}
    out["validated"] = bool(ic.get("t") is not None and ic["t"] >= MIN_T and q5.get("mean") is not None
                            and q1.get("mean") is not None and q5["mean"] > q1["mean"])
    return out


def redundancy(rows, threshold=0.6):
    """Pairs of layers whose votes move together (|correlation| >= threshold), strongest first."""
    pairs = []
    for a in range(len(LAYERS)):
        for b2 in range(a + 1, len(LAYERS)):
            ka, kb = LAYERS[a], LAYERS[b2]
            xs = [(r["L"][ka], r["L"][kb]) for r in rows if r["L"].get(ka) is not None and r["L"].get(kb) is not None]
            if len(xs) < 100:
                continue
            c = corr([q[0] for q in xs], [q[1] for q in xs])
            if c is not None and abs(c) >= threshold:
                pairs.append((ka, kb, round(c, 3)))
    return sorted(pairs, key=lambda x: -abs(x[2]))


def trade_path(b, p, i, stop_atr, target_atr, max_hold, cost_pct):
    """One trade from a signal at bar i's close: buy bar i+1's open, stop `stop_atr` ATRs below,
    target `target_atr` above, both checked on every bar from the entry bar on (stop first when a
    bar touches both: the conservative call), out at the close of bar i + max_hold otherwise.
    -> dict, or None when there is not enough data after i."""
    n = len(b["c"])
    if i + max_hold >= n or not p["atr"][i]:
        return None
    entry = b["o"][i + 1]
    risk = stop_atr * p["atr"][i]
    stop, target = entry - risk, entry + target_atr * risk / stop_atr
    out, j = None, i + 1
    for j in range(i + 1, i + max_hold + 1):
        if b["l"][j] <= stop:
            out, px = "stop", stop
            break
        if b["h"][j] >= target:
            out, px = "target", target
            break
    if out is None:
        out, px = "time", b["c"][i + max_hold]
        j = i + max_hold
    R = (px - entry) / risk - (cost_pct / 100.0) * entry / risk
    return {"entry_date": b["d"][i + 1], "exit_date": b["d"][j], "exit_i": j, "entry": entry, "stop": stop,
            "target": target, "outcome": out, "R": R, "days": j - i}


def strategy_stats(trades):
    """Win rate, average R, profit factor and the worst drop of cumulative R (trades in exit order:
    positions open at the same time all count, as they would in an account)."""
    n = len(trades)
    if not n:
        return {"n": 0}
    rs = [t["R"] for t in trades]
    wins = [r for r in rs if r > 0]
    loss = [-r for r in rs if r <= 0]
    eq, peak, dd, curve = 0.0, 0.0, 0.0, []
    for t in sorted(trades, key=lambda t: (t["exit_date"], t["sym"])):
        eq += t["R"]
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
        curve.append((t["exit_date"], round(eq, 3)))
    sd = statistics.stdev(rs) if n > 1 else 0.0
    half = 1.96 * sd / math.sqrt(n) if n > 1 else None
    by = {}
    for t in trades:
        by[t["outcome"]] = by.get(t["outcome"], 0) + 1
    return {"n": n, "win": round(len(wins) / float(n), 4), "win_ci95": tm.wilson(len(wins), n),
            "avg_R": round(statistics.mean(rs), 4),
            "avg_R_ci95": (round(statistics.mean(rs) - half, 4), round(statistics.mean(rs) + half, 4)) if half else None,
            "total_R": round(sum(rs), 2), "profit_factor": round(sum(wins) / sum(loss), 3) if loss and sum(loss) else None,
            "max_drawdown_R": round(dd, 2), "outcomes": by,
            "avg_days": round(statistics.mean(t["days"] for t in trades), 1), "curve": curve}


def run_strategy(series, ctx, weights, thresholds, cut, stop_atr=2.0, target_atr=4.0, max_hold=10,
                 max_open=(3, 1), classes=("crypto",)):
    """The trade the dashboard proposes, tested. A signal: the learned score in the top quintile (above
    the 4th threshold). Variants:
      top_quintile    every signal, one position per asset at a time (no account-wide cap)
      max_open_N      an account holding at most N positions at once: each day, the strongest
                      scores among assets not already held fill the free slots
      every_day       the same exits entered every day, to show what the score adds
    -> {variant: {"in": stats, "oos": stats, "trades": [...]}, "rules": {...}}"""
    signals, every = [], []
    for sym in sorted(series):
        cls = asset_class(sym)
        if cls not in classes:
            continue
        b = dict(series[sym], is_bench=(CONTEXT[BENCH[cls]] == sym.upper()))
        if len(b["c"]) < WARMUP + max_hold + 2:
            continue
        p = prepare(b)
        busy_e = -1
        for i in range(WARMUP, len(b["c"]) - max_hold - 1):
            if i > busy_e:
                t = trade_path(b, p, i, stop_atr, target_atr, max_hold, COST[cls])
                if t:
                    every.append(dict(t, sym=sym, signal_date=b["d"][i]))
                    busy_e = t["exit_i"]
            if not thresholds:
                continue
            sc = score(layers_at(b, p, i, cls, ctx, BENCH[cls]), weights)
            if sc is None or sc <= thresholds[-1]:
                continue
            t = trade_path(b, p, i, stop_atr, target_atr, max_hold, COST[cls])
            if t:
                signals.append(dict(t, sym=sym, signal_date=b["d"][i], score=round(sc, 4)))
    variants = {"top_quintile": [], "every_day": every}
    held = {}
    for t in sorted(signals, key=lambda t: (t["signal_date"], t["sym"])):
        if t["sym"] in held and t["signal_date"] <= held[t["sym"]]:
            continue
        variants["top_quintile"].append(t)
        held[t["sym"]] = t["exit_date"]
    by_day = {}
    for t in signals:
        by_day.setdefault(t["signal_date"], []).append(t)
    for cap in max_open:
        taken, open_ = [], []
        for d in sorted(by_day):
            open_ = [o for o in open_ if o["exit_date"] > d]
            mine = {o["sym"] for o in open_}
            for t in sorted(by_day[d], key=lambda t: -t["score"]):
                if len(open_) >= cap:
                    break
                if t["sym"] in mine:
                    continue
                taken.append(t)
                open_.append(t)
                mine.add(t["sym"])
        variants["max_open_%d" % cap] = taken
    out = {}
    for k, trades in variants.items():
        ins = [t for t in trades if t["exit_date"] < cut]
        oos = [t for t in trades if t["signal_date"] >= cut]
        out[k] = {"in": strategy_stats(ins), "oos": strategy_stats(oos), "trades": trades}
    out["rules"] = {"stop_atr": stop_atr, "target_atr": target_atr, "max_hold": max_hold,
                    "reward_risk": round(target_atr / stop_atr, 2), "cut": cut}
    return out


def load_context(get):
    """{key: Ctx} from a getter(symbol) -> bars."""
    return {k: Ctx(get(s)) for k, s in CONTEXT.items()}


def run_backtest(series, ctx, horizon=10, classes=None):
    """series = {SYM: bars}; ctx = {key: Ctx}. -> the backtest document."""
    if horizon not in HORIZONS:
        raise LYError("--horizon must be one of 5, 10 or 20")
    rows, used, skipped = [], {}, {}
    for sym in sorted(series):
        cls = asset_class(sym)
        if classes and cls not in classes:
            continue
        b = series[sym]
        if len(b["c"]) < WARMUP + horizon + 60:
            skipped[sym] = "under %d sessions" % (WARMUP + horizon + 60)
            continue
        b = dict(b, is_bench=(CONTEXT[BENCH[cls]] == sym.upper()))
        rs = asset_rows(sym, b, ctx, horizon)
        for r in rs:
            r["share"] = share_bullish(r["L"])
        rows.extend(rs)
        used.setdefault(cls, []).append(sym)
    if not rows:
        raise LYError("no asset had enough history")
    cut = tm_split([r["d"] for r in rows])
    doc = {"created_by": "trader-timemachine/layers", "horizon": horizon, "from": min(r["d"] for r in rows),
           "to": max(r["d"] for r in rows), "out_of_sample_from": cut, "assets": used, "skipped": skipped,
           "costs_pct": COST, "classes": {}, "note": NOTE}
    for cls in CLASSES:
        rs = [r for r in rows if r["cls"] == cls]
        if rs:
            doc["classes"][cls] = analyse(rs, horizon, cut)
    doc["all"] = analyse(rows, horizon, cut)
    doc["redundant"] = redundancy(rows)
    return doc


def tm_split(dates):
    ds = sorted(set(dates))
    return ds[int(len(ds) * 2 / 3)]


# ---------------------------------------------------------------- reports

def _p(x):
    return "%+.2f %%" % x if x is not None else "n/a"


def _pu(s):
    if not s.get("n") or s.get("p_up") is None:
        return "n/a"
    c = s["p_up_ci95"]
    return "%.0f %% [%.0f-%.0f]" % (100 * s["p_up"], 100 * c[0], 100 * c[1]) if c else "%.0f %%" % (100 * s["p_up"])


NAMES = {"stock": "Stocks", "index": "Indices", "fx": "Currencies", "commodity": "Commodities", "crypto": "Crypto",
         "all": "All assets"}


def report_backtest(doc):
    h = doc["horizon"]
    L = ["Layers backtest: %s, %s to %s, buy the next open, sell the close %d sessions later, costs taken off."
         % (", ".join("%d %s" % (len(v), k) for k, v in doc["assets"].items()), doc["from"], doc["to"], h),
         "Weights learned on the dates before %s only; everything marked OOS is after it." % doc["out_of_sample_from"],
         ""]
    for key in CLASSES + ["all"]:
        g = doc["classes"].get(key) if key != "all" else doc["all"]
        if not g:
            continue
        L.append("== %s: %s rows, baseline (buy any day) %s, OOS %s, price higher %s"
                 % (NAMES[key], "{:,}".format(g["rows"]), _p(g["baseline"].get("mean")),
                    _p(g["baseline_oos"].get("mean")), _pu(g["baseline"])))
        L.append("   %-13s %8s %7s %8s %8s   %10s %10s" % ("layer", "IC", "t", "IC 1st", "IC OOS", "if +1", "if -1"))
        for k in LAYERS:
            e = g["layers"][k]
            if "all" not in e:
                L.append("   %-13s %8s" % (k, "n/a"))
                continue
            L.append("   %-13s %+8.3f %7.1f %+8.3f %+8.3f   %10s %10s%s" % (
                k, e["all"]["ic"] or 0, e["all"]["t"] or 0, e["in"]["ic"] or 0, e["oos"]["ic"] or 0,
                _p(e["bull"].get("mean")), _p(e["bear"].get("mean")),
                "   weight %+.3f" % g["weights"][k] if g["weights"][k] else ""))
        L.append("   Share of layers bullish -> average return (all dates; OOS):")
        for bd in g["bands"]:
            L.append("     %-34s %8s (%s)  %8s (%s)" % (bd["label"], _p(bd["all"].get("mean")),
                                                       "{:,}".format(bd["all"].get("n", 0)),
                                                       _p(bd["oos"].get("mean")), "{:,}".format(bd["oos"].get("n", 0))))
        if g["quintiles"]:
            ic = g.get("score_ic_oos") or {}
            L.append("   Learned score, OOS: IC %+.3f (t %.1f). By quintile (1 = lowest score):"
                     % (ic.get("ic") or 0, ic.get("t") or 0))
            for q in g["quintiles"]:
                L.append("     Q%d  first part %8s, OOS %8s, price higher OOS %s"
                         % (q["quintile"], _p(q["in"].get("mean")), _p(q["oos"].get("mean")), _pu(q["oos"])))
            L.append("   Verdict: %s" % ("the score HELD UP out of sample (higher score, better returns)"
                                         if g["validated"] else "NOT validated: the score did not hold up out of sample"))
        else:
            L.append("   Learned score: no layer passed t >= %g in the first part, so there is no score." % MIN_T)
        L.append("")
    if doc["redundant"]:
        L.append("Layers that repeat each other (correlation of their votes >= 0.6): "
                 + "; ".join("%s ~ %s %.2f" % p for p in doc["redundant"]))
    L += ["IC = correlation between a layer's vote and the next move (volatility-adjusted). Around 0.02 to 0.05 is "
          "already useful in markets; t of 2 or more means it is unlikely to be luck.", doc["note"]]
    return L


# ---------------------------------------------------------------- today's analysis

def analyse_now(sym, b, ctx, model=None):
    cls = asset_class(sym)
    if len(b["c"]) < WARMUP:
        raise LYError("%s has %d sessions; the layers need %d" % (sym, len(b["c"]), WARMUP))
    b = dict(b, is_bench=(CONTEXT[BENCH[cls]] == sym.upper()))
    p = prepare(b)
    i = len(b["c"]) - 1
    L = layers_at(b, p, i, cls, ctx, BENCH[cls])
    vals = [v for v in L.values() if v is not None]
    x, atr = b["c"][i], p["atr"][i]
    stop, target = x - 1.5 * atr, x + 3.0 * atr
    res = {"symbol": sym.upper(), "class": cls, "date": b["d"][i].isoformat(), "close": round(x, 4),
           "layers": L, "active": len(vals), "bullish": sum(1 for v in vals if v > 0),
           "bearish": sum(1 for v in vals if v < 0), "share_bullish": round(share_bullish(L) or 0, 3),
           "plan": {"entry": round(x, 4), "stop": round(stop, 4), "target": round(target, 4), "atr": round(atr, 4),
                    "reward_risk": 2.0}}
    g = (model or {}).get("classes", {}).get(cls)
    verdict, why = "WAIT", "no model yet: run backtest --write-model"
    if g and g.get("thresholds"):
        s = score(L, g["weights"])
        q = bucket(s, g["thresholds"]) + 1 if s is not None else None
        res["score"] = round(s, 3) if s is not None else None
        res["quintile"] = q
        qs = g["quintiles"][q - 1]["oos"] if q else {}
        res["measured"] = {"p_up": qs.get("p_up"), "p_up_ci95": qs.get("p_up_ci95"), "mean_return": qs.get("mean"),
                           "n": qs.get("n"), "horizon": model.get("horizon")}
        if q == 5 and g.get("validated"):
            verdict, why = "CONFIRM", "top score quintile, and this class's score held up out of sample"
        elif q == 1:
            verdict, why = "REJECT", "bottom score quintile"
        elif q == 5:
            why = "top quintile, but this class's score did NOT hold up out of sample"
        else:
            why = "score in quintile %s of 5" % q
    elif g:
        why = "no layer passed the significance test for this class, so there is no score"
    res["verdict"], res["why"] = verdict, why
    return res


def report_now(r):
    lab = {1: "+", -1: "-", 0: "0", None: "n/a"}
    L = ["%s (%s), close %s on %s" % (r["symbol"], r["class"], r["close"], r["date"]),
         "  ACTIVE LAYERS: %d of %d  |  bullish %d, bearish %d, neutral %d  (%.0f %% bullish)" % (
             r["active"], len(LAYERS), r["bullish"], r["bearish"], r["active"] - r["bullish"] - r["bearish"],
             100 * r["share_bullish"]),
         "  " + "  ".join("%s %s" % (k, lab[r["layers"][k]]) for k in LAYERS)]
    if r.get("score") is not None:
        m = r["measured"]
        L.append("  Learned score %+.3f, quintile %s of 5. In that quintile out of sample the price was higher after "
                 "%s sessions %s of the time (average %s, %s days)."
                 % (r["score"], r["quintile"], m["horizon"],
                    _pu({"n": m["n"], "p_up": m["p_up"], "p_up_ci95": m["p_up_ci95"]}), _p(m["mean_return"]),
                    "{:,}".format(m["n"] or 0)))
    p = r["plan"]
    L.append("  Plan (not backtested as stop/target): entry %s, stop %s (1.5 ATR), target %s (3 ATR), R:B 1:2"
             % (p["entry"], p["stop"], p["target"]))
    L.append("  VERDICT: %s (%s)" % (r["verdict"], r["why"]))
    return L


# ---------------------------------------------------------------- commands

def _getter(a, now):
    today = scan.to_eastern(now).date().isoformat()
    cache = None if a.no_cache else a.cache
    memo = {}

    def get(sym, rng):
        key = (sym.upper(), rng)
        if key not in memo:
            b = bars_from_chart(fetch(sym, rng, cache, today, a.offline), sym, now)
            if b.get("empty_after") and asset_class(sym) == "crypto" and not a.offline:
                try:                             # Yahoo left a finished day empty: rebuild it from its hours
                    fill_from_hourly(b, scan.yahoo_get("/v8/finance/chart/%s?range=7d&interval=1h"
                                                       % urllib.parse.quote(sym.upper(), safe="")))
                except scan.ScanError:
                    pass
            memo[key] = b
        return memo[key]
    return get


def cmd_backtest(a):
    now = scan.parse_now(a.now)
    get = _getter(a, now)
    classes = [c.strip() for c in a.classes.split(",")] if a.classes else CLASSES
    for c in classes:
        if c not in CLASSES:
            raise LYError("unknown class %r (use %s)" % (c, ", ".join(CLASSES)))
    rng = "%dy" % a.years
    ctx = load_context(lambda s: get(s, rng))
    syms = [s for c in classes for s in UNIVERSE[c]]
    if a.symbols:
        syms = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    series, failed = {}, {}
    if not a.json:
        print("Reading %d assets and 5 context series (%d years of daily bars)..." % (len(syms), a.years), file=sys.stderr)
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
        futs = {ex.submit(get, s, rng): s for s in syms}
        for f in concurrent.futures.as_completed(futs):
            s = futs[f]
            try:
                series[s] = f.result()
            except (LYError, scan.ScanError) as e:
                failed[s] = str(e)
    doc = run_backtest(series, ctx, a.horizon, classes)
    doc["failed"] = failed
    if a.write_model:
        model = {"created_by": "trader-timemachine/layers", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "horizon": doc["horizon"], "out_of_sample_from": doc["out_of_sample_from"],
                 "classes": {k: {"weights": g["weights"], "thresholds": g["thresholds"], "quintiles": g["quintiles"],
                                 "validated": g["validated"], "score_ic_oos": g.get("score_ic_oos")}
                             for k, g in doc["classes"].items()}}
        _write(a.write_model, model)
    return doc


def cmd_now(a):
    now = scan.parse_now(a.now)
    get = _getter(a, now)
    ctx = load_context(lambda s: get(s, "5y"))
    model = None
    if a.model and os.path.exists(a.model):
        with open(a.model, encoding="utf-8") as fh:
            model = json.load(fh)
    out = []
    for sym in a.symbols:
        try:
            out.append(analyse_now(sym, get(sym, "5y"), ctx, model))
        except (LYError, scan.ScanError) as e:
            out.append({"symbol": sym.upper(), "error": str(e)})
    return out


def _write(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, default=str)
        fh.write("\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Multi-layer analysis and its backtest (trader-timemachine).")
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--cache", default=CACHE)
        p.add_argument("--no-cache", action="store_true")
        p.add_argument("--offline", metavar="DIR", help="read <SYMBOL>.json(.gz) chart files instead (^ = _)")
        p.add_argument("--now", help='pretend it is this time ("2026-11-27 18:00" New York)')
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("backtest", help="which layers relate to the next move, by asset class")
    common(p)
    p.add_argument("--classes", help="comma-separated: stock, index, fx, commodity, crypto (default all)")
    p.add_argument("--symbols", help="comma-separated tickers instead of the built-in list")
    p.add_argument("--years", type=int, default=10, choices=[2, 5, 10])
    p.add_argument("--horizon", type=int, default=10, help="sessions to hold: 5, 10 or 20")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--write", nargs="?", const="trader/layers-backtest.json", metavar="PATH")
    p.add_argument("--write-model", nargs="?", const=MODEL, metavar="PATH",
                   help="save the learned weights for `now` (default %s)" % MODEL)
    p = sub.add_parser("now", help="today's layers, score and verdict")
    common(p)
    p.add_argument("symbols", nargs="+")
    p.add_argument("--model", default=MODEL, help="weights from backtest --write-model (default %s)" % MODEL)
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        if a.cmd == "backtest":
            doc = cmd_backtest(a)
            if a.write:
                _write(a.write, doc)
            if a.json:
                print(json.dumps(doc, indent=1, default=str))
            else:
                print("\n".join(report_backtest(doc)))
                if doc.get("failed"):
                    print("No data for: %s." % ", ".join(sorted(doc["failed"])))
                if a.write_model:
                    print("Wrote %s." % a.write_model)
        else:
            res = cmd_now(a)
            if a.json:
                print(json.dumps(res, indent=1, default=str))
            else:
                for r in res:
                    print("\n".join(report_now(r)) if "error" not in r else "%s: %s" % (r["symbol"], r["error"]))
                    print("")
                print(NOTE)
    except (LYError, scan.ScanError) as e:
        print("layers.py: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
