#!/usr/bin/env python3
"""Dividend capture for a Mexican resident (persona fisica): is buying a large dividend payer just
before its ex-dividend date, holding it N days and selling worth the commissions and the taxes?

Two answers per company:

1. On paper ("solo el dividendo", price unchanged): price per share, commission to buy and sell,
   tax on the dividend, net gain per share, net return per trade and that return annualized for an
   N-day hold, against CETES over the same days. This is the table the user asked for.
2. What really happened over the last 10 years: for every past ex-date, buy at the close of the last
   day with the right to the dividend, sell at the first close N calendar days later, collect the
   dividend after tax, pay commissions and the 10 % tax on the price gain (a loss offsets other
   gains). Measured raw and against the index over the same days (SPY for US, NAFTRAC for Mexico),
   plus how much of the dividend the price lost on the ex-date itself.

Costs (parameters below, a Mexican online broker, SIC for US shares):
- commission 0.25 % + IVA (16 %) per trade, both on the way in and out;
- US dividends: 10 % US withholding (with form W-8BEN) + 10 % ISR in Mexico = 20 % of the dividend;
- Mexican dividends: 10 % ISR withholding (art. 140 LISR, profits from 2014 on);
- 10 % ISR on the net price gain of shares sold on BMV / SIC.
No bid-ask spread, no exchange-rate move for US shares (both cost more in reality).

Free Yahoo data (prices split-adjusted, dividends per share). Survivors only: today's large payers.
Not tax or financial advice.

  python3 dividends.py [--days 20] [--cache trader/cache] [--json out.json] [--html out.html]
"""
import argparse
import datetime
import gzip
import html
import importlib.util
import json
import math
import os
import statistics
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("dv_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ly = _load("layers")
bl = _load("baselayer")
scan = ly.scan

COMMISSION = 0.0025 * 1.16          # per trade, IVA included
TAX_DIV = {"US": 0.20, "MX": 0.10}  # share of the gross dividend
TAX_GAIN = 0.10                     # on the net price gain
CETES = 6.2                         # % a year, the latest Banxico 28-day auction (baselayer has the series)
INDEX = {"US": "SPY", "MX": "NAFTRAC.MX"}
MIN_DROP_YIELD = 0.4                # % per payment: below it the ex-day drop is lost in daily noise
SPECIAL = 1.8                       # a payment this many times the usual one is an extraordinary dividend

US = ["AAPL", "MSFT", "NVDA", "AVGO", "META", "GOOGL", "JPM", "V", "MA", "XOM", "JNJ", "PG", "HD", "COST",
      "ABBV", "WMT", "KO", "PEP", "MRK", "CVX", "BAC", "LLY", "ORCL", "CSCO", "MCD", "PM", "IBM", "ABT", "TXN",
      "QCOM", "AMGN", "PFE", "CAT", "GS", "UNH", "HON", "UNP", "LOW", "NEE", "T", "VZ", "MO", "MS", "C", "WFC",
      "BMY", "GILD", "DUK", "SO", "MMM", "UPS", "BLK", "TGT", "CL", "KMB", "O"]
MX = ["WALMEX.MX", "AMXB.MX", "FEMSAUBD.MX", "GFNORTEO.MX", "GMEXICOB.MX", "CEMEXCPO.MX", "BIMBOA.MX",
      "GAPB.MX", "ASURB.MX", "OMAB.MX", "KIMBERA.MX", "AC.MX", "GRUMAB.MX", "KOFUBL.MX", "ORBIA.MX",
      "PE&OLES.MX", "ALSEA.MX", "GCARSOA1.MX", "BOLSAA.MX", "TLEVISACPO.MX", "LABB.MX", "CHDRAUIB.MX",
      "GCC.MX", "MEGACPO.MX", "PINFRA.MX", "Q.MX", "VESTA.MX", "GENTERA.MX", "RA.MX", "BBAJIOO.MX"]


class DVError(Exception):
    pass


def market(sym):
    return "MX" if sym.upper().endswith(".MX") else "US"


def parse(text):
    """Yahoo chart JSON -> (sorted [(date, close)], {ex-date: dividend per share}, currency)."""
    try:
        res = json.loads(text)["chart"]["result"][0]
    except (ValueError, KeyError, TypeError, IndexError):
        raise DVError("no data")
    off = int((res.get("meta") or {}).get("gmtoffset") or 0)

    def day(t):
        return (datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=int(t) + off)).date()

    closes = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    px = {}
    for t, c in zip(res.get("timestamp") or [], closes):
        if t is not None and c is not None and c > 0:
            px[day(t)] = float(c)
    divs = {}
    for ev in ((res.get("events") or {}).get("dividends") or {}).values():
        if ev.get("amount") and ev.get("date"):
            d = day(ev["date"])
            divs[d] = divs.get(d, 0.0) + float(ev["amount"])
    return sorted(px.items()), divs, (res.get("meta") or {}).get("currency")


def load(sym, cache, today):
    p = os.path.join(cache, "%s-10y-1d-div-%s.json.gz" % (ly._safe(sym), today.isoformat()))
    if os.path.exists(p):
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            return fh.read()
    text = scan.yahoo_get(ly.chart_path(sym, "10y") + "&events=div%2Csplit")
    os.makedirs(cache, exist_ok=True)
    tmp = p + ".tmp"
    with gzip.open(tmp, "wt", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, p)
    return text


def annualize(r, days):
    """A return over `days` calendar days, compounded over a year (as if repeated back to back)."""
    if r <= -1:
        return -1.0
    return (1 + r) ** (365.0 / days) - 1


def usual_payment(divs, today):
    """The usual payment of the last 12 months (the median, so one extraordinary dividend does not set
    it), payments a year, the 12-month total and whether an extraordinary one was paid."""
    last = sorted((d, a) for d, a in divs.items() if (today - d).days <= 365)
    if not last:
        return None
    amounts = [a for _, a in last]
    med = statistics.median(amounts)
    return {"usual": med, "per_year": len(last), "ttm": sum(amounts),
            "special": any(a > SPECIAL * med for a in amounts) if len(amounts) > 1 else False,
            "last_ex": last[-1][0].isoformat(), "last_amount": last[-1][1]}


def on_paper(price, div, mkt, days):
    """Per share: commissions in and out, tax on the dividend, net gain; the trade's return and that
    return annualized, with the price unchanged."""
    commission = price * COMMISSION * 2
    tax = div * TAX_DIV[mkt]
    net = div - tax - commission
    r = net / price
    return {"price": price, "dividend": div, "yield_pct": 100 * div / price, "commission": commission,
            "tax": tax, "net": net, "net_pct": 100 * r, "annual_pct": 100 * annualize(r, days),
            "breakeven_yield_pct": 100 * 2 * COMMISSION / (1 - TAX_DIV[mkt])}


def _at_or_after(series, d):
    """Index of the first trading day on or after date d (series sorted), None past the end."""
    lo, hi = 0, len(series)
    while lo < hi:
        mid = (lo + hi) // 2
        if series[mid][0] < d:
            lo = mid + 1
        else:
            hi = mid
    return lo if lo < len(series) else None


def history(px, divs, idx, mkt, days):
    """Every past ex-date: buy at the close before it, sell at the first close `days` calendar days
    later. -> list of trades with the raw and index-relative net return and the ex-day drop."""
    by_day = dict(px)
    ib = dict(idx)
    iseries = sorted(idx)
    out = []
    for ex, div in sorted(divs.items()):
        k = _at_or_after(px, ex)
        if k is None or k == 0:
            continue
        buy_d, buy = px[k - 1]
        ex_d, ex_c = px[k]
        if ex_d != ex:                      # the ex-date was not a trading day in the data
            continue
        j = _at_or_after(px, buy_d + datetime.timedelta(days=days))
        if j is None:
            continue
        sell_d, sell = px[j]
        gain = sell - buy
        net = (div * (1 - TAX_DIV[mkt]) + gain * (1 - TAX_GAIN) - (buy + sell) * COMMISSION) / buy
        ia, ib0 = _at_or_after(iseries, buy_d), _at_or_after(iseries, sell_d)
        excess = None
        drop = None
        if ia is not None and ib0 is not None and iseries[ia][0] == buy_d and iseries[ib0][0] == sell_d:
            m = iseries[ib0][1] / iseries[ia][1] - 1
            excess = net - m * (1 - TAX_GAIN)       # the trade with the market's own move taken out
            if ex in ib:
                m0 = ib[ex] / ib[buy_d] - 1                       # the market's own move that day
                drop = (buy * (1 + m0) - ex_c) / div
        out.append({"ex": ex.isoformat(), "buy": buy_d.isoformat(), "sell": sell_d.isoformat(), "dividend": div, "yield_pct": 100 * div / buy, "net": net,
                    "excess": excess, "drop": drop, "special": False})
    if out:
        med = statistics.median(t["dividend"] for t in out)
        for t in out:
            t["special"] = t["dividend"] > SPECIAL * med
    return out


def _mean_t(xs):
    xs = [x for x in xs if x is not None]
    if len(xs) < 2:
        return None, None, len(xs)
    m = sum(xs) / len(xs)
    sd = statistics.stdev(xs)
    return m, (m / (sd / math.sqrt(len(xs))) if sd > 0 else None), len(xs)


RULE_MIN_YIELD = 2.0     # % of the price per payment: the size where Mexico showed an edge
SLOTS = 4                # the capital in four parts, one per open trade; the idle parts earn CETES


def rule(data, mkt, days=20, min_yield=RULE_MIN_YIELD, slots=SLOTS):
    """Every regular dividend of at least min_yield % in one market, each in one of `slots` equal parts
    of the capital (a trade is skipped when all are busy); idle parts earn CETES (Banxico history).
    -> {"years": {year: {...}}, "taken", "skipped", "yearly_pct", "worst_year_pct", "cetes_yearly_pct"}."""
    trades = []
    for sym, (px, divs, _) in data.items():
        if sym in INDEX.values() or market(sym) != mkt or not px:
            continue
        for t in history(px, divs, data.get(INDEX[mkt], ([], {}, None))[0], mkt, days):
            if not t["special"] and t["yield_pct"] >= min_yield:
                trades.append(dict(t, symbol=sym))
    trades.sort(key=lambda t: t["buy"])
    free = [datetime.date.min] * slots
    taken, skipped = [], 0
    for t in trades:
        b, e = datetime.date.fromisoformat(t["buy"]), datetime.date.fromisoformat(t["sell"])
        k = next((i for i, f in enumerate(free) if f <= b), None)
        if k is None:
            skipped += 1
            continue
        free[k] = e
        taken.append((b, e, t["net"], t["symbol"]))
    if not taken:
        return None
    first, last = taken[0][0].year, taken[-1][1].year
    keys = [(y, m) for y in range(first, last + 1) for m in range(1, 13)]
    cetes = bl.cetes_monthly(keys)              # monthly rate, from the Banxico table

    def cetes_days(d0, d1):
        g, d = 1.0, d0
        while d < d1:
            g *= (1 + cetes[(d.year, d.month)]) ** (1 / 30.4)
            d += datetime.timedelta(days=1)
        return g

    years = {}
    for y in range(first, last + 1):
        start, end = datetime.date(y, 1, 1), datetime.date(y + 1, 1, 1)
        if y == last:
            end = min(end, max(e for _, e, _, _ in taken))
        busy = [sorted((b, e, n) for b, e, n, _ in taken if start <= e < end or (y == last and e == end))
                for _ in range(1)][0]
        # each trade sits in its own part: the part's year = CETES on idle days x the trade
        growth = 0.0
        in_trade = 0
        for b, e, n in busy:
            growth += (1 + n) / cetes_days(max(b, start), e) - 1   # the trade minus CETES over its days
            in_trade += (e - max(b, start)).days
        base = cetes_days(start, end)
        g = base * (1 + growth / slots)
        years[y] = {"pct": 100 * (g - 1), "cetes_pct": 100 * (base - 1), "trades": len(busy),
                    "days": (end - start).days}
    full = {y: v for y, v in years.items() if v["days"] >= 360}
    yearly = sum(v["pct"] for v in full.values()) / len(full) if full else None
    return {"years": years, "taken": len(taken), "skipped": skipped, "yearly_pct": yearly,
            "worst_year_pct": min(v["pct"] for v in full.values()) if full else None,
            "cetes_yearly_pct": sum(v["cetes_pct"] for v in full.values()) / len(full) if full else None,
            "min_yield": min_yield, "slots": slots,
            "trade_mean_pct": 100 * sum(n for _, _, n, _ in taken) / len(taken),
            "trade_worst_pct": 100 * min(n for _, _, n, _ in taken)}


YIELD_BUCKETS = [(0, 0.5), (0.5, 1.0), (1.0, 2.0), (2.0, 100.0)]   # % of the price per payment


def _pool(trades):
    m, tt, n = _mean_t([t["excess"] for t in trades])
    r, _, _ = _mean_t([t["net"] for t in trades])
    drops = [t["drop"] for t in trades if t["drop"] is not None]
    return {"excess_mean_pct": None if m is None else 100 * m, "excess_t": tt, "trades": n,
            "net_mean_pct": None if r is None else 100 * r,
            "drop_median": statistics.median(drops) if drops else None}


def judge(paper, days):
    """'pierde', 'menos que CETES' or 'más que CETES' on paper."""
    if paper["net"] <= 0:
        return "pierde"
    cetes = ((1 + CETES / 100.0) ** (days / 365.0) - 1) * 100
    return "más que CETES" if paper["net_pct"] > cetes else "menos que CETES"


def study(data, today, days=20, dates=None):
    """data: {sym: (px, divs, currency)}, with INDEX symbols among them. -> the doc for report/page."""
    rows = []
    for sym, (px, divs, cur) in sorted(data.items()):
        if sym in INDEX.values() or not px:
            continue
        mkt = market(sym)
        u = usual_payment(divs, today)
        if not u:
            rows.append({"symbol": sym, "market": mkt, "currency": cur, "pays": False})
            continue
        price = px[-1][1]
        paper = on_paper(price, u["usual"], mkt, days)
        idx = data.get(INDEX[mkt], ([], {}, None))[0]
        trades = history(px, divs, idx, mkt, days)
        regular = [t for t in trades if not t["special"]]
        m_net, t_net, n = _mean_t([t["net"] for t in regular])
        m_ex, t_ex, n_ex = _mean_t([t["excess"] for t in regular])
        drops = [t["drop"] for t in regular if t["drop"] is not None and t["yield_pct"] >= MIN_DROP_YIELD]
        rows.append({
            "symbol": sym, "market": mkt, "currency": cur, "pays": True, "price_date": px[-1][0].isoformat(),
            **u, "paper": paper, "verdict": judge(paper, days),
            "hold_year_pct": 100 * u["ttm"] * (1 - TAX_DIV[mkt]) / price,
            "history": {"trades": n, "net_mean_pct": None if m_net is None else 100 * m_net, "net_t": t_net,
                        "wins_pct": 100 * sum(1 for t in regular if t["net"] > 0) / n if n else None,
                        "excess_mean_pct": None if m_ex is None else 100 * m_ex, "excess_t": t_ex,
                        "excess_n": n_ex,
                        "annual_excess_pct": None if m_ex is None else 100 * annualize(m_ex, days),
                        "drop_median": statistics.median(drops) if drops else None,
                        "from": trades[0]["ex"] if trades else None}})
    cetes_days = ((1 + CETES / 100.0) ** (days / 365.0) - 1) * 100
    pooled = {}
    for mkt in ("US", "MX"):
        trades = []
        for sym, (px, divs, _) in data.items():
            if sym in INDEX.values() or market(sym) != mkt or not px:
                continue
            trades += [t for t in history(px, divs, data.get(INDEX[mkt], ([], {}, None))[0], mkt, days)
                       if not t["special"]]
        pooled[mkt] = _pool(trades)
        pooled[mkt]["by_yield"] = [dict(_pool([t for t in trades if lo <= t["yield_pct"] < hi]), lo=lo, hi=hi)
                                   for lo, hi in YIELD_BUCKETS]
    rules = {mkt: rule(data, mkt, days) for mkt in ("MX", "US")}
    return {"days": days, "built": today.isoformat(), "rules": rules, "timing": timing(data, dates), "cetes_pct": CETES, "cetes_days_pct": cetes_days,
            "commission_pct": 100 * COMMISSION, "tax_div": TAX_DIV, "tax_gain": TAX_GAIN, "rows": rows,
            "pooled": pooled}


# ------------------------------------------------------------------ timing: when does the price move?

PROFILE = (-90, -60, -30, -20, -10, -5, -1, 0, 5, 10, 15, 20, 30)   # trading days from the ex-date
BEFORE, AFTER = 91, 31
TIMING_BUCKETS = [(0, 1.0), (1.0, 2.0), (2.0, 100.0)]
ENTRY = (-30, -20, -10, -5, -1)
EXIT = (-2, 0, 5, 10, 15, 20, 30)
HOLDS = (7, 14, 20, 28, 40)                                          # calendar days for the yearly rule
NASDAQ = ["AAPL", "MSFT", "NVDA", "AVGO", "META", "GOOGL", "COST", "PEP", "CSCO", "TXN", "QCOM", "AMGN",
          "HON", "GILD"]                                             # Nasdaq lists dates only for its own


def _index_at(series):
    """date -> the index's close on that day or the last one before it (Yahoo misses some BMV days)."""
    ds = [d for d, _ in series]

    def at(d):
        k = _at_or_after(series, d)
        if k is None or ds[k] != d:
            k = (k if k is not None else len(ds)) - 1
        if k < 0 or (d - ds[k]).days > 5:
            return None
        return series[k][1]
    return at


def events(data, mkt, lo, hi):
    """Regular dividends of lo-hi % of the price with BEFORE trading days before the ex-date and AFTER
    from it: [{"symbol", "ex", "div", "p": closes, "i": index}], position BEFORE = the ex-date."""
    at = _index_at(data.get(INDEX[mkt], ([], {}, None))[0])
    out = []
    for sym, (px, divs, _) in sorted(data.items()):
        if sym in INDEX.values() or market(sym) != mkt or not px or not divs:
            continue
        pos = {d: k for k, (d, _) in enumerate(px)}
        med = statistics.median(divs.values())
        for ex, div in sorted(divs.items()):
            k = pos.get(ex)
            if k is None or div > SPECIAL * med or k < BEFORE or k + AFTER > len(px):
                continue
            if not lo <= 100 * div / px[k - 1][1] < hi:
                continue
            win = px[k - BEFORE:k + AFTER]
            idx = [at(d) for d, _ in win]
            if None in idx:
                continue
            paid = [(j - BEFORE, divs[d]) for j, (d, _) in enumerate(win) if d in divs]   # every dividend in the window
            out.append({"symbol": sym, "ex": ex, "div": div, "p": [c for _, c in win], "i": idx, "paid": paid})
    return out


def profile(evs, offsets=PROFILE):
    """Average return against the index from the first offset, in % of the price, with every dividend
    in the window added back from its ex-date on (so a price that drops exactly the dividend stays flat;
    a quarterly payer's previous dividend falls inside 90 days)."""
    base = BEFORE + offsets[0]
    out = []
    for o in offsets:
        v = []
        for e in evs:
            a = e["p"][BEFORE + o] / e["p"][base] - 1 - (e["i"][BEFORE + o] / e["i"][base] - 1)
            a += sum(x for k, x in e["paid"] if offsets[0] < k <= o) / e["p"][base]
            v.append(a)
        out.append(100 * sum(v) / len(v) if v else None)
    return out


def window_net(e, a, b, mkt):
    """Buy at the close of day a, sell at the close of day b (from the ex-date), after commissions and
    taxes (the dividend only if b >= 0), less the index over the same days."""
    pa, pb = e["p"][BEFORE + a], e["p"][BEFORE + b]
    got = sum(x for k, x in e["paid"] if a < k <= b)              # this dividend, and any other in the hold
    r = ((pb - pa) * (1 - TAX_GAIN) - (pa + pb) * COMMISSION + got * (1 - TAX_DIV[mkt])) / pa
    return r - (e["i"][BEFORE + b] / e["i"][BEFORE + a] - 1) * (1 - TAX_GAIN)


def windows(evs, mkt, top=3):
    """Every entry/exit pair, ranked by t: mean, t, first 2/3 and last 1/3, share of positive years."""
    evs = sorted(evs, key=lambda e: e["ex"])
    if len(evs) < 30:
        return []
    cut = evs[len(evs) * 2 // 3]["ex"]
    out = []
    for a in ENTRY:
        for b in EXIT:
            if b <= a:
                continue
            v = [window_net(e, a, b, mkt) for e in evs]
            m, t, n = _mean_t(v)
            h1 = _mean_t([x for e, x in zip(evs, v) if e["ex"] < cut])[0]
            h2 = _mean_t([x for e, x in zip(evs, v) if e["ex"] >= cut])[0]
            years = {}
            for e, x in zip(evs, v):
                years.setdefault(e["ex"].year, []).append(x)
            pos = sum(1 for y in years.values() if sum(y) > 0) / float(len(years))
            ok = t is not None and abs(t) >= 3 and h1 * m > 0 and h2 * m > 0 and pos >= 0.7
            out.append({"in": a, "out": b, "mean_pct": 100 * m, "t": t, "first_pct": 100 * h1, "last_pct": 100 * h2,
                        "years_pos_pct": 100 * pos, "n": n, "holds": ok})
    out.sort(key=lambda w: -(w["t"] or 0))
    return out[:top]


def nasdaq_rows(text):
    """Nasdaq's dividend history JSON -> [(declared, ex, paid, amount)]."""
    try:
        rows = json.loads(text)["data"]["dividends"]["rows"] or []
    except (ValueError, KeyError, TypeError):
        raise DVError("no Nasdaq dividend history")

    def day(s):
        try:
            return datetime.datetime.strptime(s, "%m/%d/%Y").date()
        except (TypeError, ValueError):
            return None
    out = []
    for r in rows:
        dec, ex, pay = day(r.get("declarationDate")), day(r.get("exOrEffDate")), day(r.get("paymentDate"))
        try:
            amount = float(str(r.get("amount", "")).replace("$", "").replace(",", ""))
        except ValueError:
            continue
        if dec and ex and pay and dec < ex <= pay:
            out.append((dec, ex, pay, amount))
    return out


def load_nasdaq(sym, cache, today):
    p = os.path.join(cache, "nasdaq-div-%s-%s.json" % (ly._safe(sym), today.isoformat()))
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            return fh.read()
    req = urllib.request.Request("https://api.nasdaq.com/api/quote/%s/dividends?assetclass=stocks" % sym,
                                 headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        text = r.read().decode("utf-8")
    os.makedirs(cache, exist_ok=True)
    with open(p + ".tmp", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(p + ".tmp", p)
    return text


STAGES = [("antes del anuncio (20 días)", lambda e: (e[0] - datetime.timedelta(days=29), e[0] - datetime.timedelta(days=1))),
          ("el día del anuncio", lambda e: (e[0] - datetime.timedelta(days=1), e[0] + datetime.timedelta(days=1))),
          ("del anuncio a la fecha ex", lambda e: (e[0] + datetime.timedelta(days=1), e[1] - datetime.timedelta(days=1))),
          ("la fecha ex (solo precio)", lambda e: (e[1] - datetime.timedelta(days=1), e[1])),
          ("de la fecha ex al pago", lambda e: (e[1], e[2])),
          ("del pago a 20 días después", lambda e: (e[2], e[2] + datetime.timedelta(days=28)))]
SHIFT = datetime.timedelta(days=45)    # the same windows away from any dividend date: the stocks' own drift


def stages(data, dates):
    """US stocks with Nasdaq dates: the move against SPY in each stage of a dividend, and the same
    window 45 days later as the baseline."""
    spy = data.get("SPY", ([], {}, None))[0]
    if not spy or not dates:
        return None
    at_i = _index_at(spy)
    evs = []
    for sym, rows in dates.items():
        px = data.get(sym, ([], {}, None))[0]
        if not px:
            continue
        at_p = _index_at(px)
        for dec, ex, pay, amount in rows:
            if dec - datetime.timedelta(days=40) >= px[0][0] and pay + SHIFT + datetime.timedelta(days=30) <= px[-1][0]:
                evs.append((dec, ex, pay, at_p))

    def move(e, d0, d1):
        p0, p1, i0, i1 = e[3](d0), e[3](d1), at_i(d0), at_i(d1)
        if None in (p0, p1, i0, i1):
            return None
        return (p1 / p0 - 1) - (i1 / i0 - 1)
    out = []
    for name, f in STAGES:
        v = [move(e, *f(e)) for e in evs]
        b = [move(e, *(d + SHIFT for d in f(e))) for e in evs]
        m, t, n = _mean_t(v)
        mb, tb, _ = _mean_t(b)
        out.append({"stage": name, "mean_pct": None if m is None else 100 * m, "t": t, "n": n,
                    "baseline_pct": None if mb is None else 100 * mb})
    lag = sorted((e[1] - e[0]).days for e in evs)
    pay = sorted((e[2] - e[1]).days for e in evs)
    return {"stages": out, "events": len(evs), "companies": len(dates),
            "days_to_ex": lag[len(lag) // 2] if lag else None, "days_to_pay": pay[len(pay) // 2] if pay else None}


def timing(data, dates=None):
    prof, wins = {}, {}
    for mkt in ("MX", "US"):
        prof[mkt] = []
        for lo, hi in TIMING_BUCKETS:
            evs = events(data, mkt, lo, hi)
            prof[mkt].append({"lo": lo, "hi": hi, "n": len(evs), "car": profile(evs) if evs else None,
                              "div_pct": 100 * sum(e["div"] / e["p"][BEFORE - 1] for e in evs) / len(evs) if evs else None})
            wins["%s-%g" % (mkt, lo)] = windows(evs, mkt)
    holds = []
    for d in HOLDS:
        r = rule(data, "MX", d)
        if r:
            holds.append({"days": d, **{k: r[k] for k in ("taken", "skipped", "trade_mean_pct", "trade_worst_pct",
                                                           "yearly_pct", "cetes_yearly_pct", "worst_year_pct")},
                          "behind": sum(1 for v in r["years"].values() if v["days"] >= 360 and v["pct"] < v["cetes_pct"])})
    return {"offsets": list(PROFILE), "profile": prof, "windows": wins, "tested": len(ENTRY) * len(EXIT),
            "holds": holds, "us_stages": stages(data, dates)}


# ------------------------------------------------------------------ output (Spanish: the user reads it)

def _f(x, nd=2, pct=False, sign=False):
    if x is None:
        return "-"
    s = ("%+." if sign else "%.") + str(nd) + "f"
    return (s % x) + (" %" if pct else "")


def report(doc):
    d = doc["days"]
    out = ["Captura de dividendos, %d días · comisión %.2f %% por operación · CETES %.1f %% al año (%.2f %% en %d días)"
           % (d, doc["commission_pct"], doc["cetes_pct"], doc["cetes_days_pct"], d)]
    for mkt in ("MX", "US"):
        out.append("")
        out.append("== %s" % ("México (BMV)" if mkt == "MX" else "Estados Unidos (SIC)"))
        out.append("%-13s %9s %8s %6s %8s %8s %8s %7s %9s  %-16s %7s %7s %6s"
                   % ("emisora", "precio", "divid.", "pagos", "comis.", "impto.", "neto", "neto%", "anual%",
                      "veredicto", "real%", "vsIdx%", "caída"))
        rows = [r for r in doc["rows"] if r["market"] == mkt and r["pays"]]
        rows.sort(key=lambda r: -r["paper"]["net_pct"])
        for r in rows:
            p, h = r["paper"], r["history"]
            out.append("%-13s %9.2f %8.3f %6d %8.3f %8.3f %8.3f %7.2f %9.1f  %-16s %7s %7s %6s%s"
                       % (r["symbol"], p["price"], p["dividend"], r["per_year"], p["commission"], p["tax"],
                          p["net"], p["net_pct"], p["annual_pct"], r["verdict"], _f(h["net_mean_pct"]),
                          _f(h["excess_mean_pct"], sign=True), _f(h["drop_median"]),
                          " *extra" if r["special"] else ""))
        none = [r["symbol"] for r in doc["rows"] if r["market"] == mkt and not r["pays"]]
        if none:
            out.append("sin dividendos en 12 meses: " + ", ".join(none))
        pl = doc["pooled"][mkt]
        out.append("todas juntas: %s operaciones, contra el índice %s por operación (t %s), el precio cae %s "
                   "del dividendo el día ex" % (pl["trades"], _f(pl["excess_mean_pct"], 3, True, True),
                                               _f(pl["excess_t"], 1), _f(pl["drop_median"])))
        for b in pl["by_yield"]:
            out.append("  dividendo %.1f-%s %% del precio: %4d operaciones, real %s, vs. índice %s (t %s), caída %s"
                       % (b["lo"], "más" if b["hi"] > 50 else "%.1f" % b["hi"], b["trades"],
                          _f(b["net_mean_pct"], 2, True, True), _f(b["excess_mean_pct"], 2, True, True),
                          _f(b["excess_t"], 1), _f(b["drop_median"])))
    for mkt in ("MX", "US"):
        r = doc["rules"].get(mkt)
        if not r:
            continue
        out.append("")
        out.append("== Regla %s: dividendos de %.0f %% o más, capital en %d partes, el resto en CETES"
                   % (mkt, r["min_yield"], r["slots"]))
        out.append("%d operaciones (%d omitidas por falta de capital), %s por operación (peor %s); al año %s "
                   "contra CETES %s, peor año %s"
                   % (r["taken"], r["skipped"], _f(r["trade_mean_pct"], 2, True, True),
                      _f(r["trade_worst_pct"], 1, True), _f(r["yearly_pct"], 1, True), _f(r["cetes_yearly_pct"], 1, True),
                      _f(r["worst_year_pct"], 1, True)))
        out.append("  " + "  ".join("%d: %.1f/%.1f" % (y, v["pct"], v["cetes_pct"]) for y, v in sorted(r["years"].items())))
    out += timing_report(doc)
    out.append("")
    out.append("Investigación en papel con datos gratuitos; no es asesoría fiscal ni financiera.")
    return out


def _bucket(lo, hi):
    return "%.0f %% o más" % lo if hi > 50 else ("menos de %.0f %%" % hi if lo == 0 else "%.0f a %.0f %%" % (lo, hi))


def _day(o):
    return "fecha ex" if o == 0 else ("%+d" % o)


def timing_report(doc):
    tm = doc.get("timing")
    if not tm:
        return []
    out = ["", "== Calendario: contra el índice, en %% del precio, desde el día %d (dividendo sumado desde la fecha ex)"
           % tm["offsets"][0]]
    for mkt in ("MX", "US"):
        for b in tm["profile"][mkt]:
            if b["car"]:
                out.append("%s %-12s %4d: " % (mkt, _bucket(b["lo"], b["hi"]), b["n"]) +
                           " ".join("%s:%+.1f" % (_day(o), c) for o, c in zip(tm["offsets"], b["car"])))
    out.append("Mejores ventanas (de %d probadas por grupo), netas de comisiones e impuestos, contra el índice:" % tm["tested"])
    for key, ws in tm["windows"].items():
        for w in ws:
            out.append("  %-6s entra %+d sale %+d: %+.2f %% (t %.1f; %+.2f / %+.2f; años + %.0f %%)%s"
                       % (key, w["in"], w["out"], w["mean_pct"], w["t"] or 0, w["first_pct"], w["last_pct"],
                          w["years_pos_pct"], "  <- pasa las pruebas" if w["holds"] else ""))
    out.append("Regla México (2 % o más) según los días que se mantiene:")
    for h in tm["holds"]:
        out.append("  %2d días: %d operaciones, %+.2f %% cada una (peor %.1f %%), al año %.1f %% vs CETES %.1f %%, "
                   "peor año %.1f %%, años bajo CETES: %d" % (h["days"], h["taken"], h["trade_mean_pct"], h["trade_worst_pct"],
                                                         h["yearly_pct"], h["cetes_yearly_pct"], h["worst_year_pct"], h["behind"]))
    st = tm.get("us_stages")
    if st:
        out.append("EE. UU. con fechas de Nasdaq (%d empresas, %d dividendos; anuncio a fecha ex %d días, fecha ex a pago %d):"
                   % (st["companies"], st["events"], st["days_to_ex"], st["days_to_pay"]))
        for s in st["stages"]:
            out.append("  %-30s %+.2f %% (t %.1f); la misma ventana lejos del dividendo %+.2f %%"
                       % (s["stage"], s["mean_pct"], s["t"] or 0, s["baseline_pct"]))
    return out


def timing_html(doc, e):
    tm = doc.get("timing")
    if not tm:
        return ""
    h = ["<h2>Calendario: ¿cuándo se mueve el precio?</h2><div class='card'>Cuánto ganó o perdió la acción contra el "
         "índice desde %d días hábiles antes de la fecha ex, sumando el dividendo desde ese día (sin comisiones ni "
         "impuestos). Si el precio solo bajara exactamente el dividendo, la línea quedaría plana.</div>" % -tm["offsets"][0]]
    h.append("<div class='tbl'><table><tr><th>Grupo</th><th>Casos</th>%s</tr>"
             % "".join("<th>%s</th>" % ("Día ex" if o == 0 else "%+d" % o) for o in tm["offsets"]))
    for mkt, name in (("MX", "México"), ("US", "EE. UU.")):
        for b in tm["profile"][mkt]:
            if not b["car"]:
                continue
            h.append("<tr><td>%s, dividendo %s</td><td class='num'>%d</td>%s</tr>"
                     % (name, _bucket(b["lo"], b["hi"]), b["n"],
                        "".join("<td class='num %s'>%+.1f</td>" % ("up" if c > 0.05 else ("down" if c < -0.05 else ""), c)
                                for c in b["car"])))
    h.append("</table></div><p class='sub'>Días hábiles respecto a la fecha ex; cifras en % del precio. El grupo se fija con "
             "el precio del día anterior a la fecha ex: una acción que venía cayendo parece pagar «más», por eso los grupos de "
             "dividendo alto en EE. UU. aparecen bajando antes; no es efecto del dividendo.</p>")
    st = tm.get("us_stages")
    if st:
        h.append("<h2>Anuncio, fecha ex y pago (EE. UU.)</h2><p>Con las fechas de Nasdaq (%d empresas, %d dividendos): "
                 "del anuncio a la fecha ex pasan unos %d días y de la fecha ex al pago otros %d. Contra el S&amp;P 500, sin "
                 "comisiones; la última columna es la misma ventana 45 días después, lejos del dividendo.</p>"
                 % (st["companies"], st["events"], st["days_to_ex"], st["days_to_pay"]))
        h.append("<div class='tbl'><table><tr><th>Etapa</th><th>Contra el índice</th><th>t</th><th>Lejos del dividendo</th></tr>")
        for s in st["stages"]:
            h.append("<tr><td>%s</td><td class='num %s'>%+.2f %%</td><td class='num'>%.1f</td><td class='num'>%+.2f %%</td></tr>"
                     % (e(s["stage"]), "up" if s["mean_pct"] > 0 else "down", s["mean_pct"], s["t"] or 0, s["baseline_pct"]))
        h.append("</table></div><p class='sub'>En México no hay una fuente pública de fechas de anuncio y el pago cae casi "
                 "junto a la fecha ex; por eso el calendario de arriba llega a 90 días antes.</p>")
    h.append("<h2>Cuándo entrar y cuándo salir</h2><p>Las 3 mejores combinaciones de cada grupo, de %d probadas, ya con "
             "comisiones e impuestos y contra el índice. Pasa las pruebas si t ≥ 3, gana en los dos periodos y en 70 %% de los años.</p>"
             % tm["tested"])
    h.append("<div class='tbl'><table><tr><th>Grupo</th><th>Entra</th><th>Sale</th><th>Por operación</th><th>t</th>"
             "<th>Primeros 2/3</th><th>Último 1/3</th><th>Años positivos</th><th></th></tr>")
    names = {"MX": "México", "US": "EE. UU."}
    for key, ws in tm["windows"].items():
        mkt, lo = key.split("-")
        b = [x for x in tm["profile"][mkt] if "%g" % x["lo"] == lo][0]
        for w in ws:
            h.append("<tr><td>%s, %s</td><td class='num'>%s</td><td class='num'>%s</td><td class='num %s'>%+.2f %%</td>"
                     "<td class='num'>%.1f</td><td class='num'>%+.2f %%</td><td class='num'>%+.2f %%</td><td class='num'>%.0f %%</td>"
                     "<td>%s</td></tr>"
                     % (names[mkt], _bucket(b["lo"], b["hi"]), "%+d" % w["in"], _day(w["out"]),
                        "up" if w["mean_pct"] > 0 else "down", w["mean_pct"], w["t"] or 0, w["first_pct"], w["last_pct"],
                        w["years_pos_pct"], "<span class='badge ok'>pasa</span>" if w["holds"] else ""))
    h.append("</table></div><p class='sub'>Entra al cierre del día indicado (−1 = el último día con derecho al dividendo); "
             "sale al cierre del día indicado (−2 = antes de la fecha ex, sin cobrar dividendo).</p>")
    h.append("<h2>Regla de México: ¿cuántos días mantener?</h2><div class='tbl'><table><tr><th>Días</th><th>Operaciones</th>"
             "<th>Por operación</th><th>Peor operación</th><th>Al año</th><th>CETES</th><th>Peor año</th><th>Años bajo CETES</th></tr>")
    for x in tm["holds"]:
        h.append("<tr><td class='num'>%d</td><td class='num'>%d</td><td class='num'>%+.2f %%</td><td class='num down'>%.1f %%</td>"
                 "<td class='num up'><b>%.1f %%</b></td><td class='num'>%.1f %%</td><td class='num'>%.1f %%</td><td class='num'>%d</td></tr>"
                 % (x["days"], x["taken"], x["trade_mean_pct"], x["trade_worst_pct"], x["yearly_pct"], x["cetes_yearly_pct"],
                    x["worst_year_pct"], x["behind"]))
    h.append("</table></div>")
    return "".join(h)


def rule_html(doc, e):
    """The realistic yearly result of the rule in each market."""
    h = ["<h2>Lo que de verdad rinde al año</h2><div class='card'>Anualizar una sola operación de %d días exagera: "
         "no siempre hay un dividendo grande que capturar. Aquí el capital se divide en %d partes; cada operación usa "
         "una y el resto queda en CETES (tasa histórica). Solo dividendos de %.0f %% del precio o más, sin extraordinarios.</div>"
         % (doc["days"], SLOTS, RULE_MIN_YIELD)]
    for mkt, name in (("MX", "México"), ("US", "EE. UU.")):
        r = doc["rules"].get(mkt)
        if not r:
            continue
        h.append("<p><b>%s:</b> %d operaciones en %d años, %s por operación (la peor %s). <b>Al año %s</b> contra "
                 "CETES %s; peor año %s.</p>"
                 % (name, r["taken"], len(r["years"]), _f(r["trade_mean_pct"], 2, True, True),
                    _f(r["trade_worst_pct"], 1, True), _f(r["yearly_pct"], 1, True), _f(r["cetes_yearly_pct"], 1, True),
                    _f(r["worst_year_pct"], 1, True)))
        h.append("<div class='tbl'><table><tr><th>Año</th>%s</tr><tr><td>Regla</td>%s</tr><tr><td>CETES</td>%s</tr>"
                 "<tr><td>Operaciones</td>%s</tr></table></div>"
                 % ("".join("<th>%d%s</th>" % (y, "*" if v["days"] < 360 else "") for y, v in sorted(r["years"].items())),
                    "".join("<td class='num %s'>%.1f %%</td>" % ("up" if v["pct"] > v["cetes_pct"] else "down", v["pct"])
                            for _, v in sorted(r["years"].items())),
                    "".join("<td class='num'>%.1f %%</td>" % v["cetes_pct"] for _, v in sorted(r["years"].items())),
                    "".join("<td class='num'>%d</td>" % v["trades"] for _, v in sorted(r["years"].items()))))
    h.append("<p class='sub'>* año incompleto, no cuenta en el promedio. Verde: le ganó a CETES ese año.</p>")
    return "".join(h)


def page(doc):
    """A standalone Spanish page with both tables (no JavaScript)."""
    e = html.escape
    d = doc["days"]

    def cls(v):
        return "" if v is None else ("up" if v > 0 else "down")

    def table(mkt):
        rows = [r for r in doc["rows"] if r["market"] == mkt and r["pays"]]
        rows.sort(key=lambda r: -r["paper"]["net_pct"])
        cur = "MXN" if mkt == "MX" else "USD"
        h = ["<div class='tbl'><table><tr><th>Emisora</th><th>Precio (%s)</th><th>Dividendo por pago</th>"
             "<th>Pagos al año</th><th>Comisión compra + venta</th><th>Impuesto al dividendo</th>"
             "<th>Ganancia neta por acción</th><th>Neto por operación</th><th>Anualizado (%d días)</th>"
             "<th>En papel</th><th>Real histórico por operación</th><th>Real vs. índice</th>"
             "<th>Caída el día ex</th><th>Mantenerla 1 año: dividendo neto</th></tr>" % (cur, d)]
        for r in rows:
            p, hi = r["paper"], r["history"]
            badge = {"pierde": "no", "menos que CETES": "wait", "más que CETES": "ok"}[r["verdict"]]
            h.append("<tr><td><b>%s</b>%s</td><td class='num'>%.2f</td><td class='num'>%.3f <span class='sub'>(%.2f %%)</span></td>"
                     "<td class='num'>%d</td><td class='num'>%.3f</td><td class='num'>%.3f</td>"
                     "<td class='num %s'>%.3f</td><td class='num %s'>%.2f %%</td><td class='num %s'>%.1f %%</td>"
                     "<td><span class='badge %s'>%s</span></td><td class='num %s'>%s</td><td class='num %s'>%s</td>"
                     "<td class='num'>%s</td><td class='num'>%.2f %%</td></tr>"
                     % (e(r["symbol"].replace(".MX", "")),
                        " <span class='sub'>extraordinario en 12 m</span>" if r["special"] else "",
                        p["price"], p["dividend"], p["yield_pct"], r["per_year"], p["commission"], p["tax"],
                        cls(p["net"]), p["net"], cls(p["net"]), p["net_pct"], cls(p["net"]), p["annual_pct"],
                        badge, e(r["verdict"]), cls(hi["net_mean_pct"]), _f(hi["net_mean_pct"], 2, True),
                        cls(hi["excess_mean_pct"]), _f(hi["excess_mean_pct"], 2, True, True),
                        "-" if hi["drop_median"] is None else "%d %%" % round(100 * hi["drop_median"]),
                        r["hold_year_pct"]))
        h.append("</table></div>")
        none = [r["symbol"].replace(".MX", "") for r in doc["rows"] if r["market"] == mkt and not r["pays"]]
        if none:
            h.append("<p class='sub'>Sin dividendos en los últimos 12 meses: %s.</p>" % e(", ".join(none)))
        pl = doc["pooled"][mkt]
        h.append("<p class='sub'>Todas juntas, %s operaciones en 10 años: contra el índice %s por operación (t %s). "
                 "El día ex, el precio cayó en promedio el %s del dividendo.</p>"
                 % (pl["trades"], _f(pl["excess_mean_pct"], 2, True, True), _f(pl["excess_t"], 1),
                    "-" if pl["drop_median"] is None else "%d %%" % round(100 * pl["drop_median"])))
        h.append("<div class='tbl'><table><tr><th>Tamaño del dividendo (del precio)</th><th>Operaciones</th>"
                 "<th>Real por operación</th><th>Real vs. índice</th><th>t</th><th>Caída el día ex</th></tr>")
        for b in pl["by_yield"]:
            h.append("<tr><td>%s</td><td class='num'>%d</td><td class='num %s'>%s</td><td class='num %s'>%s</td>"
                     "<td class='num'>%s</td><td class='num'>%s</td></tr>"
                     % ("%.1f %% o más" % b["lo"] if b["hi"] > 50 else "%.1f a %.1f %%" % (b["lo"], b["hi"]),
                        b["trades"], cls(b["net_mean_pct"]), _f(b["net_mean_pct"], 2, True, True),
                        cls(b["excess_mean_pct"]), _f(b["excess_mean_pct"], 2, True, True), _f(b["excess_t"], 1),
                        "-" if b["drop_median"] is None else "%d %%" % round(100 * b["drop_median"])))
        h.append("</table></div>")
        return "".join(h)

    css = ("body{margin:0;background:#f7f7f5;color:#1c1c1a;font:14px/1.5 -apple-system,Segoe UI,Roboto,Arial,sans-serif}"
           ".w{max-width:1300px;margin:0 auto;padding:16px}h1{font-size:22px}h2{font-size:17px;margin-top:28px}"
           ".sub{color:#6b6b66;font-size:12px}.tbl{overflow-x:auto;background:#fff;border:1px solid #e4e4df;border-radius:10px}"
           "table{border-collapse:collapse;width:100%;font-size:12.5px}th,td{padding:6px;border-bottom:1px solid #e4e4df;"
           "text-align:left;white-space:nowrap}th{color:#6b6b66;white-space:normal;vertical-align:bottom}"
           "td.num{text-align:right;font-variant-numeric:tabular-nums}.up{color:#137a3e}.down{color:#b42318}"
           ".badge{padding:2px 7px;border-radius:999px;font-size:11px;font-weight:700}.ok{color:#137a3e;background:#e3f4ea}"
           ".wait{color:#8a6100;background:#fbf1d9}.no{color:#b42318;background:#fbe5e2}"
           ".card{background:#fff;border:1px solid #e4e4df;border-radius:10px;padding:12px 14px;margin:10px 0}"
           "@media (prefers-color-scheme:dark){body{background:#151513;color:#ecece8}.tbl,.card{background:#1f1f1c;border-color:#33332f}"
           "th,td{border-color:#33332f}.sub,th{color:#a3a39c}.up{color:#5fd08a}.down{color:#ff8a7a}"
           ".ok{background:#173524;color:#5fd08a}.wait{background:#3a2f12;color:#e8c15c}.no{background:#3e1c18;color:#ff8a7a}}")
    tax = doc["tax_div"]
    body = [
        "<h1>Captura de dividendos: ¿conviene en México y EE. UU.?</h1>",
        "<p class='sub'>Comprar justo antes de la fecha ex-dividendo, mantener %d días y vender. Precios al %s.</p>"
        % (d, e(doc["built"])),
        "<div class='card'><b>Supuestos</b> (persona física residente en México, casa de bolsa en línea):<ul>"
        "<li>Comisión: 0.25 %% + IVA = %.2f %% al comprar y otro tanto al vender.</li>"
        "<li>Impuesto al dividendo: México %d %% (retención de ISR); EE. UU. por el SIC %d %% (10 %% de retención en EE. UU. "
        "con el formato W-8BEN + 10 %% de ISR en México).</li>"
        "<li>Ganancia o pérdida de precio: 10 %% de ISR (la pérdida se descuenta de otras ganancias).</li>"
        "<li>«En papel» supone que el precio no se mueve. CETES a %d días: %.2f %%.</li>"
        "<li>«Real histórico» repite la operación en cada fecha ex de los últimos 10 años con los precios de verdad; "
        "«vs. índice» le resta lo que hizo el S&amp;P 500 (SPY) o NAFTRAC en los mismos días. Sin extraordinarios.</li>"
        "<li>No incluye diferencial compra-venta ni el movimiento del tipo de cambio en acciones de EE. UU.</li></ul></div>"
        % (doc["commission_pct"], round(100 * tax["MX"]), round(100 * tax["US"]), d, doc["cetes_days_pct"]),
        rule_html(doc, e), timing_html(doc, e),
        "<h2>México (BMV)</h2>", table("MX"),
        "<h2>Estados Unidos (por el SIC)</h2>", table("US"),
        "<p class='sub'>Datos gratuitos de Yahoo Finanzas. Solo empresas grandes de hoy. Investigación en papel; "
        "no es asesoría fiscal ni financiera. Las tasas de impuesto dependen de tu situación: confírmalas con tu contador.</p>",
    ]
    return ("<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' "
            "content='width=device-width,initial-scale=1'><meta name='robots' content='noindex,nofollow'>"
            "<title>Captura de dividendos</title><style>%s</style></head><body><div class='w'>%s</div></body></html>"
            % (css, "\n".join(body)))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Dividend capture after Mexican taxes and commissions.")
    ap.add_argument("--days", type=int, default=20)
    ap.add_argument("--cache", default=ly.CACHE)
    ap.add_argument("--json")
    ap.add_argument("--html")
    a = ap.parse_args(argv)
    today = datetime.date.today()
    data = {}
    for sym in US + MX + list(INDEX.values()):
        try:
            data[sym] = parse(load(sym, a.cache, today))
        except (DVError, scan.ScanError, ly.LYError) as ex:
            print("  %s: %s" % (sym, ex), file=sys.stderr)
    dates = {}
    for sym in NASDAQ:
        try:
            dates[sym] = nasdaq_rows(load_nasdaq(sym, a.cache, today))
        except (DVError, OSError, ValueError) as ex:
            print("  Nasdaq %s: %s" % (sym, ex), file=sys.stderr)
    doc = study(data, today, a.days, dates)
    print("\n".join(report(doc)))
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=1, default=str)
    if a.html:
        with open(a.html, "w", encoding="utf-8") as fh:
            fh.write(page(doc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
