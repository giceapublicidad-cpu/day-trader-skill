#!/usr/bin/env python3
"""Risk-parity fund profiles, tested walk-forward. Used by confidence.py; standard library only.

Hypothesis, written before any result: at the SAME volatility as each fixed profile (Bajo, Medio, Alto), a
risk-parity mix of the 4 fund categories (Deuda, Mixto / deuda larga, Dólar/internacional, Renta variable)
has a higher return and a smaller worst drop than the fixed profile, and the monthly difference has t >= 2.

Method:
  - each category = all the funds in it in equal parts (the same funds as the paper record, from 2018);
  - every month, with only the 36 months before it: the covariance of the 4 categories, the weights where
    each category adds the same risk (equal risk contribution), and the share `a` of that mix (the rest in
    Deuda) whose volatility equals the fixed profile's volatility over those same 36 months; no leverage,
    so `a` is at most 1 and a profile riskier than the risk-parity mix cannot reach its target;
  - the weights are applied to the next month (walk-forward); funds charge no fee to buy or sell here, their
    fees are already in the price.
Education, not financial advice.
"""

import math
import statistics

CATS = ["Deuda", "Mixto / deuda larga", "Dólar/internacional", "Renta variable"]
WINDOW = 36


def cov(rows):
    n, k = len(rows), len(rows[0])
    mu = [sum(r[j] for r in rows) / float(n) for j in range(k)]
    return [[sum((r[a] - mu[a]) * (r[b] - mu[b]) for r in rows) / (n - 1) for b in range(k)] for a in range(k)]


def vol(w, s):
    k = len(w)
    return math.sqrt(max(0.0, sum(w[i] * s[i][j] * w[j] for i in range(k) for j in range(k))))


def risk_contributions(w, s):
    k = len(w)
    m = [sum(s[i][j] * w[j] for j in range(k)) for i in range(k)]
    tot = sum(w[i] * m[i] for i in range(k))
    return [w[i] * m[i] / tot if tot else 0.0 for i in range(k)]


def erc(s, iterations=500):
    """Long-only weights summing to 1 where every asset adds the same share of the risk."""
    k = len(s)
    w = [1.0 / math.sqrt(s[i][i]) if s[i][i] > 0 else 0.0 for i in range(k)]
    t = sum(w)
    w = [x / t for x in w]
    for _ in range(iterations):
        rc = risk_contributions(w, s)
        w = [w[i] * ((1.0 / k) / rc[i]) ** 0.5 if rc[i] > 0 else w[i] for i in range(k)]
        t = sum(w)
        w = [x / t for x in w]
    return w


def scale_to(w, s, target, cash=0):
    """(share a of the mix w, the rest in asset `cash`) whose volatility is `target`; a <= 1 (no leverage)."""
    if vol(w, s) <= target:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(60):
        a = (lo + hi) / 2
        if vol(blend(w, a, cash), s) > target:
            hi = a
        else:
            lo = a
    return lo


def blend(w, a, cash=0):
    return [a * w[i] + (1 - a) * (1.0 if i == cash else 0.0) for i in range(len(w))]


def walk_forward(cats, prof, cetes, window=WINDOW):
    """cats: {category: {month: return}}; prof: {profile: {month: return}}; cetes: {month: return}.
    -> {from, to, months, weights_avg, now: {weights, profiles: {name: weights}}, profiles: {name: {...}}}"""
    if not cats or any(c not in cats for c in CATS) or not prof:
        return None
    months = sorted(set.intersection(*[set(cats[c]) for c in CATS]) &
                    set.intersection(*[set(v) for v in prof.values()]) & set(cetes))
    if len(months) < window + 24:
        return None
    rp = {n: [] for n in prof}
    shares = {n: [] for n in prof}
    used = {}
    wsum = [0.0] * len(CATS)
    for t in range(window, len(months) + 1):
        win = months[t - window:t]
        s = cov([[cats[c][m] for c in CATS] for m in win])
        w = erc(s)
        mixes = {}
        for n in prof:
            a = scale_to(w, s, statistics.stdev([prof[n][m] for m in win]))
            mixes[n] = (a, blend(w, a))
        if t == len(months):                      # the mix for the month that has not happened yet
            now = {"weights": dict(zip(CATS, [round(x, 3) for x in w])),
                   "profiles": {n: dict(zip(CATS, [round(x, 3) for x in mixes[n][1]])) for n in prof},
                   "share": {n: round(mixes[n][0], 3) for n in prof}, "based_on": win[-1]}
            break
        m = months[t]
        used[m] = {n: [round(x, 6) for x in mixes[n][1]] for n in prof}
        wsum = [x + y for x, y in zip(wsum, w)]
        for n in prof:
            rp[n].append(sum(x * cats[c][m] for x, c in zip(mixes[n][1], CATS)))
            shares[n].append(mixes[n][0])
    test = months[window:]
    out = {"from": test[0], "to": test[-1], "months": len(test),
           "weights_avg": dict(zip(CATS, [round(x / len(test), 3) for x in wsum])), "now": now, "profiles": {}}
    ce = [cetes[m] for m in test]
    for n in prof:
        fx = [prof[n][m] for m in test]
        d = [a - b for a, b in zip(rp[n], fx)]
        sd = statistics.stdev(d)
        t_diff = statistics.mean(d) / sd * math.sqrt(len(d)) if sd else 0.0
        row = {"rp": stats(rp[n]), "fixed": stats(fx), "cetes_year_pct": yearly(ce),
               "share_avg": round(sum(shares[n]) / len(shares[n]), 2),
               "reached_target_pct": round(100.0 * sum(1 for x in shares[n] if x < 1.0) / len(shares[n])),
               "t_vs_fixed": round(t_diff, 2), "series": [round(x, 6) for x in rp[n]]}
        better = (row["rp"]["year_pct"] > row["fixed"]["year_pct"] and row["rp"]["drop_pct"] > row["fixed"]["drop_pct"]
                  and t_diff >= 2)
        row["verdict"] = "WORKS" if better else "NO EDGE"
        out["profiles"][n] = row
    out["months_list"] = test
    out["mixes"] = used
    return out


def yearly(rets):
    v = 1.0
    for r in rets:
        v *= 1 + r
    return round((v ** (12.0 / len(rets)) - 1) * 100, 2)


def stats(rets):
    v = peak = 1.0
    dd = 0.0
    for r in rets:
        v *= 1 + r
        peak = max(peak, v)
        dd = min(dd, v / peak - 1)
    return {"year_pct": yearly(rets), "vol_pct": round(statistics.stdev(rets) * math.sqrt(12) * 100, 2),
            "drop_pct": round(dd * 100, 2)}
