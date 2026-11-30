#!/usr/bin/env python3
"""Every classic technical analysis signal, tested on ~1,000 US stocks, year by year.
Standard library only.

    python3 techniques.py backtest                      # ~1,000 most traded stocks, 10 years
    python3 techniques.py backtest --pool 500 --horizon 10
    python3 techniques.py backtest --symbols AAPL,MSFT --offline DIR

A signal is an event on a stock's daily chart (a golden cross, RSI leaving 30, a hammer...).
Each one is written as an exact rule with a direction: BUY (it says the price should rise) or
SELL (it should fall). For every time it fired:

  return     from the next day's open to the close 1, 5, 10 or 20 sessions later,
  excess     that return minus the average return of ALL the stocks in the test over the same
             days, so a rising market gives a signal no credit,
  costs      0.10 % round trip taken off every BUY's excess (and added to every SELL's, which
             profits when the excess is negative).

Only stocks liquid at that date count: price $5 or more and $10 million a day traded over the
3 months before.

Year by year, per signal and horizon: the average excess, and a t-statistic over DATES (the
signals of one day are averaged first, so 50 stocks firing together count once). Verdict at the
--horizon (default 10 sessions):

  WORKS      edge in its own direction with t >= 3 over all years (strict: ~40 signals are
             tested at once, so t >= 2 alone would let a couple through by chance), the same sign
             in the first and the second half of the years, and in at least 70 % of the years
  REVERSED   the same, but the price did the OPPOSITE of what the signal says
  WEAK       right direction with t >= 2, but not consistent enough
  NO EDGE    otherwise

Limits: today's stocks (survivorship bias), free unofficial data, and events on the same stock a
few days apart overlap. Not financial advice.
"""

import argparse
import collections
import concurrent.futures
import datetime
import importlib.util
import json
import math
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("tq_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ly = _load("layers")
fx = _load("factors")
scan = ly.scan

HORIZONS = (1, 5, 10, 20)
COST_PCT = 0.10
MIN_PRICE = 5.0
MIN_DOLLAR_VOL = 10e6
START = 260
NOTE = ("Today's stocks only (survivorship bias), free unofficial data, overlapping events. A signal that "
        "worked can stop working. Not financial advice.")


class TQError(Exception):
    pass


# ---------------------------------------------------------------- indicators

def rolling_max(x, n):
    """Max of x[i-n+1..i] for every i (None before n values)."""
    out, dq = [None] * len(x), collections.deque()
    for i, v in enumerate(x):
        while dq and x[dq[-1]] <= v:
            dq.pop()
        dq.append(i)
        if dq[0] <= i - n:
            dq.popleft()
        if i >= n - 1:
            out[i] = x[dq[0]]
    return out


def rolling_min(x, n):
    neg = rolling_max([-v for v in x], n)
    return [None if v is None else -v for v in neg]


def rolling_std(x, n):
    out, s, s2 = [None] * len(x), 0.0, 0.0
    for i, v in enumerate(x):
        s += v
        s2 += v * v
        if i >= n:
            s -= x[i - n]
            s2 -= x[i - n] ** 2
        if i >= n - 1:
            m = s / n
            out[i] = math.sqrt(max(0.0, s2 / n - m * m))
    return out


def psar(h, l, step=0.02, cap=0.2):
    """Parabolic SAR -> list of +1 (uptrend) / -1 (downtrend)."""
    n = len(h)
    trend = [0] * n
    if n < 3:
        return trend
    up = h[1] > h[0]
    sar = l[0] if up else h[0]
    ep = h[1] if up else l[1]
    af = step
    for i in range(1, n):
        sar = sar + af * (ep - sar)
        if up:
            sar = min(sar, l[i - 1], l[i - 2] if i >= 2 else l[i - 1])
            if l[i] < sar:
                up, sar, ep, af = False, ep, l[i], step
            elif h[i] > ep:
                ep, af = h[i], min(cap, af + step)
        else:
            sar = max(sar, h[i - 1], h[i - 2] if i >= 2 else h[i - 1])
            if h[i] > sar:
                up, sar, ep, af = True, ep, h[i], step
            elif l[i] < ep:
                ep, af = l[i], min(cap, af + step)
        trend[i] = 1 if up else -1
    return trend


def indicators(b):
    o, h, l, c, v = b["o"], b["h"], b["l"], b["c"], b["v"]
    n = len(c)
    I = {"s20": ly.sma(c, 20), "s50": ly.sma(c, 50), "s200": ly.sma(c, 200), "rsi": ly.rsi_series(c),
         "rsi2": ly.rsi_series(c, 2), "cci": ly.cci_series(h, l, c), "obv": ly.obv_series(c, v),
         "sd20": rolling_std(c, 20), "hi20": rolling_max(h, 20), "lo20": rolling_min(l, 20),
         "hi55": rolling_max(h, 55), "lo55": rolling_min(l, 55), "hi252": rolling_max(h, 252),
         "lo252": rolling_min(l, 252), "v20": ly.sma(v, 20), "psar": psar(h, l)}
    e12, e26 = ly.ema(c, 12), ly.ema(c, 26)
    macd = [a - b2 if a is not None and b2 is not None else None for a, b2 in zip(e12, e26)]
    I["macd"], I["sig"] = macd, ly.ema_opt(macd, 9)
    I["atr"], I["adx"], I["pdi"], I["mdi"] = ly.atr_adx(h, l, c)
    hi14, lo14 = rolling_max(h, 14), rolling_min(l, 14)
    # a 14-day window with no range at all (a halted or frozen quote) is neutral: 50
    k = [None if hi14[i] is None else 50.0 if hi14[i] == lo14[i] else 100 * (c[i] - lo14[i]) / (hi14[i] - lo14[i])
         for i in range(n)]
    I["stk"] = k
    I["std"] = ly.ema_opt(k, 3)
    I["wr"] = [None if x is None else x - 100 for x in k]          # Williams %R = %K - 100
    I["obv_hi20"] = rolling_max(I["obv"], 20)
    bw = [None if I["sd20"][i] is None or not I["s20"][i] else 4 * I["sd20"][i] / I["s20"][i] for i in range(n)]
    I["bw"] = bw
    I["bw_lo120"] = rolling_min([x if x is not None else 9e9 for x in bw], 120)
    hi9, lo9 = rolling_max(h, 9), rolling_min(l, 9)
    hi26, lo26 = rolling_max(h, 26), rolling_min(l, 26)
    hi52, lo52 = rolling_max(h, 52), rolling_min(l, 52)
    I["tk"] = [None if hi9[i] is None else (hi9[i] + lo9[i]) / 2 for i in range(n)]
    I["kj"] = [None if hi26[i] is None else (hi26[i] + lo26[i]) / 2 for i in range(n)]
    I["spa"] = [None] * n
    I["spb"] = [None] * n
    for i in range(78, n):
        j = i - 26
        I["spa"][i] = (I["tk"][j] + I["kj"][j]) / 2
        I["spb"][i] = (hi52[j] + lo52[j]) / 2
    I["dv63"] = ly.sma([a * b2 for a, b2 in zip(c, v)], 63)
    return I


# ---------------------------------------------------------------- the signals

def cross_up(a, b, i):
    return a[i - 1] is not None and b[i - 1] is not None and a[i] is not None and b[i] is not None \
        and a[i - 1] <= b[i - 1] and a[i] > b[i]


def cross_dn(a, b, i):
    return cross_up(b, a, i)


def level_up(x, lvl, i):
    return x[i - 1] is not None and x[i] is not None and x[i - 1] <= lvl < x[i]


def level_dn(x, lvl, i):
    return x[i - 1] is not None and x[i] is not None and x[i - 1] >= lvl > x[i]


def body(b, i):
    return b["c"][i] - b["o"][i]


def signals_at(b, I, i):
    """{name: True} for every signal that fires at bar i's close."""
    o, h, l, c, v = b["o"], b["h"], b["l"], b["c"], b["v"]
    rng = h[i] - l[i]
    S = {}
    # moving averages
    S["golden_cross"] = cross_up(I["s50"], I["s200"], i)
    S["death_cross"] = cross_dn(I["s50"], I["s200"], i)
    S["sma20_x_sma50_up"] = cross_up(I["s20"], I["s50"], i)
    S["sma20_x_sma50_down"] = cross_dn(I["s20"], I["s50"], i)
    S["price_x_sma200_up"] = c[i - 1] <= I["s200"][i - 1] and c[i] > I["s200"][i]
    S["price_x_sma200_down"] = c[i - 1] >= I["s200"][i - 1] and c[i] < I["s200"][i]
    S["pullback_to_sma50_in_uptrend"] = (c[i] > I["s200"][i] and I["s50"][i] > I["s200"][i]
                                         and l[i] <= I["s50"][i] < c[i] and c[i - 1] > I["s50"][i - 1])
    # MACD
    S["macd_x_signal_up"] = cross_up(I["macd"], I["sig"], i)
    S["macd_x_signal_down"] = cross_dn(I["macd"], I["sig"], i)
    S["macd_x_zero_up"] = level_up(I["macd"], 0.0, i)
    S["macd_x_zero_down"] = level_dn(I["macd"], 0.0, i)
    # RSI
    S["rsi_leaves_30"] = level_up(I["rsi"], 30, i)
    S["rsi_leaves_70"] = level_dn(I["rsi"], 70, i)
    S["rsi_under_30"] = I["rsi"][i] < 30
    S["rsi_over_70"] = I["rsi"][i] > 70
    S["rsi2_under_10_in_uptrend"] = I["rsi2"][i] < 10 and c[i] > I["s200"][i]
    # oscillators
    S["stochastic_x_up_under_20"] = cross_up(I["stk"], I["std"], i) and I["stk"][i - 1] < 20
    S["stochastic_x_down_over_80"] = cross_dn(I["stk"], I["std"], i) and I["stk"][i - 1] > 80
    S["williams_leaves_minus80"] = level_up(I["wr"], -80, i)
    S["cci_leaves_minus100"] = level_up(I["cci"], -100, i)
    S["cci_over_100"] = level_up(I["cci"], 100, i)
    # Bollinger
    lower = I["s20"][i] - 2 * I["sd20"][i]
    upper = I["s20"][i] + 2 * I["sd20"][i]
    S["bollinger_close_under_lower"] = c[i] < lower
    S["bollinger_close_over_upper"] = c[i] > upper
    S["bollinger_squeeze_breakout_up"] = (c[i] > upper and I["bw"][i - 1] is not None
                                          and I["bw"][i - 1] <= I["bw_lo120"][i - 1] * 1.05)
    # breakouts
    S["donchian20_breakout"] = c[i] > I["hi20"][i - 1]
    S["donchian20_breakdown"] = c[i] < I["lo20"][i - 1]
    S["donchian55_breakout"] = c[i] > I["hi55"][i - 1]
    S["new_52w_high"] = c[i] > I["hi252"][i - 1]
    S["new_52w_low"] = c[i] < I["lo252"][i - 1]
    # trend strength and systems
    S["adx_over_25_plus_di"] = level_up(I["adx"], 25, i) and I["pdi"][i] > I["mdi"][i]
    S["adx_over_25_minus_di"] = level_up(I["adx"], 25, i) and I["pdi"][i] < I["mdi"][i]
    S["psar_flip_up"] = I["psar"][i] == 1 and I["psar"][i - 1] == -1
    S["psar_flip_down"] = I["psar"][i] == -1 and I["psar"][i - 1] == 1
    top, bot = max(I["spa"][i], I["spb"][i]), min(I["spa"][i], I["spb"][i])
    S["ichimoku_above_cloud"] = c[i] > top and c[i - 1] <= max(I["spa"][i - 1], I["spb"][i - 1])
    S["ichimoku_below_cloud"] = c[i] < bot and c[i - 1] >= min(I["spa"][i - 1], I["spb"][i - 1])
    S["ichimoku_tk_cross_up"] = cross_up(I["tk"], I["kj"], i)
    # volume
    S["volume_spike_up_day"] = I["v20"][i - 1] and v[i] > 2 * I["v20"][i - 1] and c[i] > c[i - 1] * 1.02
    S["volume_spike_down_day"] = I["v20"][i - 1] and v[i] > 2 * I["v20"][i - 1] and c[i] < c[i - 1] * 0.98
    S["obv_new_high_price_not"] = (I["obv"][i] >= I["obv_hi20"][i - 1] and I["hi20"][i - 1] is not None
                                   and c[i] < I["hi20"][i - 1] * 0.97)
    # gaps
    S["gap_up_3pct"] = o[i] > h[i - 1] * 1.03
    S["gap_down_3pct"] = o[i] < l[i - 1] * 0.97
    # candlesticks
    S["bullish_engulfing"] = (body(b, i - 1) < 0 and body(b, i) > 0 and o[i] <= c[i - 1] and c[i] >= o[i - 1]
                              and c[i] < I["s20"][i])
    S["bearish_engulfing"] = (body(b, i - 1) > 0 and body(b, i) < 0 and o[i] >= c[i - 1] and c[i] <= o[i - 1]
                              and c[i] > I["s20"][i])
    lower_wick = min(o[i], c[i]) - l[i]
    upper_wick = h[i] - max(o[i], c[i])
    bd = abs(body(b, i))
    S["hammer_at_20d_low"] = (rng > 0 and lower_wick >= 2 * bd and upper_wick <= bd and bd > 0
                              and l[i] <= I["lo20"][i])
    S["shooting_star_at_20d_high"] = (rng > 0 and upper_wick >= 2 * bd and lower_wick <= bd and bd > 0
                                      and h[i] >= I["hi20"][i])
    S["three_down_days"] = c[i] < c[i - 1] < c[i - 2] < c[i - 3]
    S["three_up_days"] = c[i] > c[i - 1] > c[i - 2] > c[i - 3]
    nr = [h[k] - l[k] for k in range(i - 6, i + 1)]
    S["nr7_inside_day"] = nr[-1] == min(nr) and h[i] <= h[i - 1] and l[i] >= l[i - 1]
    # Fibonacci pullback in an uptrend: the low of the day reached 61.8 % of the 55-day range
    hi, lo = I["hi55"][i], I["lo55"][i]
    S["fib618_pullback_in_uptrend"] = (c[i] > I["s200"][i] and hi > lo and l[i] <= hi - 0.618 * (hi - lo) < c[i])
    return S


DIRECTION = {  # +1 the signal says BUY, -1 SELL
    "golden_cross": 1, "death_cross": -1, "sma20_x_sma50_up": 1, "sma20_x_sma50_down": -1,
    "price_x_sma200_up": 1, "price_x_sma200_down": -1, "pullback_to_sma50_in_uptrend": 1,
    "macd_x_signal_up": 1, "macd_x_signal_down": -1, "macd_x_zero_up": 1, "macd_x_zero_down": -1,
    "rsi_leaves_30": 1, "rsi_leaves_70": -1, "rsi_under_30": 1, "rsi_over_70": -1, "rsi2_under_10_in_uptrend": 1,
    "stochastic_x_up_under_20": 1, "stochastic_x_down_over_80": -1, "williams_leaves_minus80": 1,
    "cci_leaves_minus100": 1, "cci_over_100": 1, "bollinger_close_under_lower": 1, "bollinger_close_over_upper": -1,
    "bollinger_squeeze_breakout_up": 1, "donchian20_breakout": 1, "donchian20_breakdown": -1,
    "donchian55_breakout": 1, "new_52w_high": 1, "new_52w_low": -1, "adx_over_25_plus_di": 1,
    "adx_over_25_minus_di": -1, "psar_flip_up": 1, "psar_flip_down": -1, "ichimoku_above_cloud": 1,
    "ichimoku_below_cloud": -1, "ichimoku_tk_cross_up": 1, "volume_spike_up_day": 1, "volume_spike_down_day": -1,
    "obv_new_high_price_not": 1, "gap_up_3pct": 1, "gap_down_3pct": -1, "bullish_engulfing": 1,
    "bearish_engulfing": -1, "hammer_at_20d_low": 1, "shooting_star_at_20d_high": -1, "three_down_days": 1,
    "three_up_days": -1, "nr7_inside_day": 1, "fib618_pullback_in_uptrend": 1,
}
NAMES = list(DIRECTION)


# ---------------------------------------------------------------- the study

def forward(b, i, h):
    j = i + h
    e = b["o"][i + 1]
    return (b["c"][j] / e - 1) * 100 if e > 0 else None


def liquid(b, I, i):
    return b["c"][i] >= MIN_PRICE and I["dv63"][i] is not None and I["dv63"][i] >= MIN_DOLLAR_VOL


def date_means(series):
    """Pass 1: {(date, h): (sum, count)} of every liquid stock's forward return: the market baseline."""
    acc = {}
    for b in series.values():
        I = {"dv63": ly.sma([a * v for a, v in zip(b["c"], b["v"])], 63)}
        for i in range(START, len(b["c"]) - max(HORIZONS) - 1):
            if not liquid(b, I, i):
                continue
            d = b["d"][i]
            for h in HORIZONS:
                r = forward(b, i, h)
                if r is not None:
                    s = acc.get((d, h))
                    acc[(d, h)] = (s[0] + r, s[1] + 1) if s else (r, 1)
    return {k: s / n for k, (s, n) in acc.items() if n >= 20}


def collect(series, base):
    """Pass 2: {(signal, h, date): [sum of excess, count]} and firing counts."""
    agg = {}
    fired = collections.Counter()
    for b in series.values():
        I = indicators(b)
        for i in range(START, len(b["c"]) - max(HORIZONS) - 1):
            if not liquid(b, I, i):
                continue
            d = b["d"][i]
            if (d, HORIZONS[0]) not in base:
                continue
            S = signals_at(b, I, i)
            hits = [k for k, on in S.items() if on]
            if not hits:
                continue
            fw = {h: forward(b, i, h) for h in HORIZONS}
            for k in hits:
                fired[k] += 1
                for h in HORIZONS:
                    if fw[h] is None or (d, h) not in base:
                        continue
                    key = (k, h, d)
                    ex = fw[h] - base[(d, h)]
                    a = agg.get(key)
                    if a:
                        a[0] += ex
                        a[1] += 1
                    else:
                        agg[key] = [ex, 1]
    return agg, fired


def verdict(direction, overall, halves, year_signs):
    t = overall.get("t")
    m = overall.get("mean")
    if t is None or m is None or overall.get("dates", 0) < 30:
        return "too few"
    edge = m * direction                       # positive = the price did what the signal says
    same_halves = all(x.get("mean") is not None and (x["mean"] * direction > 0) == (edge > 0) for x in halves)
    good_years = [s for s in year_signs if s is not None]
    share = sum(1 for s in good_years if (s * direction > 0) == (edge > 0)) / float(len(good_years)) if good_years else 0
    if abs(t) >= 3 and same_halves and share >= 0.7:
        return "WORKS" if edge > 0 else "REVERSED"
    if t * direction >= 2:
        return "WEAK"
    return "NO EDGE"


def summarize(agg, fired, horizon):
    years = sorted({d.year for (_, _, d) in agg})
    mid = years[len(years) // 2]
    grouped = {}
    for (kk, hh, d), (sm, n) in agg.items():
        grouped.setdefault((kk, hh), []).append((d, sm / n))
    out = {}
    for k in NAMES:
        dr = DIRECTION[k]
        res = {"direction": "BUY" if dr > 0 else "SELL", "fired": fired.get(k, 0), "by_h": {}, "by_year": {}}
        for h in HORIZONS:
            per_date = grouped.get((k, h), [])
            if not per_date:
                res["by_h"][str(h)] = {"dates": 0}
                continue
            # costs: a BUY pays them, a SELL (short) pays them too: its edge is -excess - cost
            xs = [x for _, x in per_date]
            cost = COST_PCT
            net = [x - cost if dr > 0 else x + cost for x in xs]
            m = statistics.mean(net)
            t = fx.tstat(net)
            st = {"dates": len(net), "mean": round(m, 3), "t": round(t, 2) if t is not None else None}
            if h == horizon:
                halves = []
                for part in ([x for d, x in per_date if d.year < mid], [x for d, x in per_date if d.year >= mid]):
                    pn = [x - cost if dr > 0 else x + cost for x in part]
                    halves.append({"mean": round(statistics.mean(pn), 3) if pn else None})
                ys = {}
                for y in years:
                    py = [x - cost if dr > 0 else x + cost for d, x in per_date if d.year == y]
                    if len(py) >= 5:
                        ty = fx.tstat(py)
                        ys[str(y)] = {"mean": round(statistics.mean(py), 3), "dates": len(py),
                                      "t": round(ty, 2) if ty is not None else None}
                res["by_year"] = ys
                res["halves"] = halves
                res["verdict"] = verdict(dr, st, halves, [v["mean"] for v in ys.values()])
            res["by_h"][str(h)] = st
        out[k] = res
    return out, years


def run(series, horizon=10):
    if horizon not in HORIZONS:
        raise TQError("--horizon must be one of 1, 5, 10 or 20")
    series = {s: b for s, b in series.items() if len(b["c"]) >= START + max(HORIZONS) + 5}
    if len(series) < 20:
        raise TQError("need at least 20 stocks with enough history, got %d" % len(series))
    base = date_means(series)
    agg, fired = collect(series, base)
    res, years = summarize(agg, fired, horizon)
    dates = sorted({d for (d, _) in base})
    return {"created_by": "trader-timemachine/techniques", "stocks": len(series), "horizon": horizon,
            "from": dates[0].isoformat(), "to": dates[-1].isoformat(), "years": years, "cost_pct": COST_PCT,
            "signals": res, "note": NOTE}


# ---------------------------------------------------------------- report

ORDER = {"WORKS": 0, "REVERSED": 1, "WEAK": 2, "NO EDGE": 3, "too few": 4}


def report(doc):
    h = str(doc["horizon"])
    yrs = [str(y) for y in doc["years"]]
    L = ["Technical signals on %d US stocks, %s to %s. Excess return over all stocks on the same days, after "
         "%.2f %% costs, in the signal's own direction (+ = it worked). Verdict at %s sessions."
         % (doc["stocks"], doc["from"], doc["to"], doc["cost_pct"], h), "",
         "%-32s %4s %8s %7s %6s | %s | %s" % ("signal", "dir", "fired", "edge", "t", " ".join("%5s" % y[2:] for y in yrs),
                                              "verdict")]
    rows = sorted(doc["signals"].items(), key=lambda kv: (ORDER.get(kv[1].get("verdict", "too few"), 9),
                                                          -abs(kv[1]["by_h"].get(h, {}).get("t") or 0)))
    for k, r in rows:
        dr = 1 if r["direction"] == "BUY" else -1
        st = r["by_h"].get(h, {})
        if not st.get("dates"):
            continue
        edge = st["mean"] * dr
        ycells = []
        for y in yrs:
            v = r["by_year"].get(y)
            ycells.append("%+5.1f" % (v["mean"] * dr) if v else "    .")
        L.append("%-32s %4s %8s %+6.2f%% %6.1f | %s | %s" % (k, r["direction"], "{:,}".format(r["fired"]), edge,
                                                           (st["t"] or 0) * dr, " ".join(ycells),
                                                           r.get("verdict", "")))
    L += ["", "edge = average excess %% in the signal's direction at %s sessions; the year columns show the same. "
          "WORKS needs |t| >= 3, the same sign in both halves of the years and in 70 %% of the years." % h,
          doc["note"]]
    return L


# ---------------------------------------------------------------- command

def main(argv=None):
    ap = argparse.ArgumentParser(description="Every classic technical signal, tested on many stocks, year by year.")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("backtest")
    p.add_argument("--pool", type=int, default=1000)
    p.add_argument("--symbols")
    p.add_argument("--horizon", type=int, default=10)
    p.add_argument("--years", type=int, default=10, choices=[5, 10])
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--cache", default=ly.CACHE)
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--offline", metavar="DIR")
    p.add_argument("--now")
    p.add_argument("--write", nargs="?", const="trader/techniques-backtest.json", metavar="PATH")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        now = scan.parse_now(a.now)
        get = ly._getter(a, now)
        syms = [s.strip().upper() for s in a.symbols.split(",")] if a.symbols else fx.liquid_pool(a.pool, a, now)
        if not a.json:
            print("Reading %d stocks..." % len(syms), file=sys.stderr)
        series = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
            futs = {ex.submit(get, s, "%dy" % a.years): s for s in syms}
            for f in concurrent.futures.as_completed(futs):
                try:
                    series[futs[f]] = f.result()
                except (ly.LYError, scan.ScanError):
                    pass
        if not a.json:
            print("Testing %d signals on %d stocks..." % (len(NAMES), len(series)), file=sys.stderr)
        doc = run(series, a.horizon)
    except (TQError, ly.LYError, scan.ScanError) as e:
        print("techniques.py: %s" % e, file=sys.stderr)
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
