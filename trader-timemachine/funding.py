#!/usr/bin/env python3
"""Crypto funding-rate carry: buy the coin, sell its perpetual future, collect the funding.
Standard library only. Paper research, no orders.

    python3 funding.py backtest              # Binance public archive, 2020 to last month, ~5 minutes cold

Data: data.binance.vision (Binance's public archive; no key, no account): every funding payment of
the USDT-margined perpetuals and daily closes of the spot pair and the perpetual.

The position: long Q coins on spot, short Q coins on the perpetual. Price moves cancel; what is
left each day is the funding the short side receives (or pays, when the rate is negative) plus
the change in the gap between the two prices (basis). Daily return on notional = spot return -
perpetual return + that day's funding. Capital = 2 x notional: the spot itself plus the same
amount kept as margin for the short (1x, no liquidation below a 100 % rise), so the yield on
capital is half the yield on notional. Costs: taker fees 0.10 % spot and 0.05 % perpetual per side,
0.30 % of notional per round trip (entry and exit), counted on every change.

Rules, written down before any result:
  always_btc_eth   hold BTC and ETH half and half, all the time
  switch_btc_eth   per coin: in when the trailing 7-day funding is above 10 % a year, out when it
                   falls below 0; decided at the daily close, acting the next day
  top3_rotation    each Monday, the 3 coins with the highest trailing 7-day funding among the
                   liquid list, only those above 10 % a year; the rest of the capital in cash
For each: yield a year on capital, volatility, worst drop, share of months positive, the months
with a loss, year by year; in sample = the first two thirds of the months, out of sample = the
last third. Cash earns nothing here (compare with US T-bills or CETES yourself).

What this does NOT include: the exchange failing or freezing withdrawals (FTX, 2022), being
liquidated when price spikes faster than margin is topped up, borrow or transfer costs,
taxes, and the USD/MXN exchange rate for an investor in pesos (the yield is in dollars).
Not financial advice.
"""

import argparse
import concurrent.futures
import csv
import datetime
import io
import json
import math
import os
import statistics
import sys
import urllib.error
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = "https://data.binance.vision/data/"
COINS = ["BTC", "ETH", "BNB", "SOL", "XRP", "DOGE", "ADA", "LTC", "LINK", "AVAX", "DOT", "TRX", "BCH"]
FEE_ROUND_TRIP = 0.0030              # of notional: 0.10 % + 0.05 % per side, two sides
CAPITAL_PER_NOTIONAL = 2.0
ENTER, EXIT = 0.10, 0.0              # trailing 7-day funding, a year
START = datetime.date(2020, 1, 1)
NOTE = ("Binance public archive; no exchange failure, liquidation, tax or USD/MXN risk counted; cash earns 0. "
        "Paper research, not financial advice.")


class FDGError(Exception):
    pass


# ---------------------------------------------------------------- data

def fetch(path, cache):
    """A file from the archive (cached; None when it does not exist)."""
    p = os.path.join(cache, "bnb-" + path.replace("/", "_"))
    if os.path.exists(p):
        with open(p, "rb") as fh:
            raw = fh.read()
        return raw or None
    for k in range(4):
        try:
            with urllib.request.urlopen(BASE + path, timeout=60) as r:
                raw = r.read()
            break
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raw = b""
                break
            if k == 3:
                raise FDGError("archive: %s" % e)
        except (urllib.error.URLError, OSError) as e:
            if k == 3:
                raise FDGError("archive: %s" % e)
    os.makedirs(cache, exist_ok=True)
    tmp = p + ".tmp%d" % os.getpid()
    with open(tmp, "wb") as fh:
        fh.write(raw)
    os.replace(tmp, p)
    return raw or None


def rows_of(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        text = z.read(z.namelist()[0]).decode("utf-8")
    return [r for r in csv.reader(io.StringIO(text)) if r and r[0][:1].isdigit()]


def _day(ms):
    ms = int(ms)
    if ms > 10 ** 14:                  # the spot archive moved to microseconds in 2025
        ms //= 1000
    return (datetime.datetime(1970, 1, 1) + datetime.timedelta(milliseconds=ms)).date()


def months(start, end):
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def load_coin(coin, end, cache):
    """{"funding": {date: sum of that day's rates}, "spot": {date: close}, "perp": {date: close}}."""
    sym = coin + "USDT"
    out = {"funding": {}, "spot": {}, "perp": {}}
    for y, m in months(START, end):
        tag = "%d-%02d" % (y, m)
        raw = fetch("futures/um/monthly/fundingRate/%s/%s-fundingRate-%s.zip" % (sym, sym, tag), cache)
        for r in rows_of(raw) if raw else []:
            d = _day(r[0])
            out["funding"][d] = out["funding"].get(d, 0.0) + float(r[2])
        for kind, path in (("spot", "spot/monthly/klines/%s/1d/%s-1d-%s.zip"),
                           ("perp", "futures/um/monthly/klines/%s/1d/%s-1d-%s.zip")):
            raw = fetch(path % (sym, sym, tag), cache)
            for r in rows_of(raw) if raw else []:
                out[kind][_day(r[0])] = float(r[4])
    return out


# ---------------------------------------------------------------- the carry

def daily_carry(c):
    """{date: return on notional} for days with spot, perpetual and funding, plus the trailing
    7-day funding a year known at each close: {date: rate}."""
    days = sorted(d for d in c["spot"] if d in c["perp"] and d in c["funding"])
    ret, trail = {}, {}
    for a, b in zip(days, days[1:]):
        if (b - a).days != 1:
            continue
        ret[b] = (c["spot"][b] / c["spot"][a] - 1) - (c["perp"][b] / c["perp"][a] - 1) + c["funding"][b]
    for k, d in enumerate(days):
        w = [c["funding"][x] for x in days[max(0, k - 6):k + 1] if (d - x).days <= 6]
        if len(w) == 7:
            trail[d] = sum(w) / 7.0 * 365
    return ret, trail


def run_rule(carry, rule, coins):
    """carry = {coin: (ret, trail)}. -> [(date, return on capital, weights)]: weights decided at
    the previous close."""
    days = sorted(set().union(*[set(carry[c][0]) for c in coins]))
    held = {}
    out = []
    for k, d in enumerate(days):
        prev = days[k - 1] if k else None
        if prev is not None:
            want = dict(held)
            if rule == "always_btc_eth":
                want = {c: 0.5 for c in ("BTC", "ETH") if prev in carry[c][1] or c in held}
            elif rule == "switch_btc_eth":
                for c in ("BTC", "ETH"):
                    t = carry[c][1].get(prev)
                    if t is None:
                        continue
                    if c not in want and t > ENTER:
                        want[c] = 0.5
                    elif c in want and t < EXIT:
                        del want[c]
            elif rule == "top3_rotation":
                if prev.weekday() == 6 or not out:                    # decided at Sunday's close
                    ranked = sorted(((carry[c][1][prev], c) for c in coins if prev in carry[c][1]), reverse=True)
                    pick = [c for t, c in ranked[:3] if t > ENTER]
                    want = {c: 1.0 / 3 for c in pick}
            turnover = sum(abs(want.get(c, 0) - held.get(c, 0)) for c in set(want) | set(held))
            held = want
            gross = sum(w * carry[c][0].get(d, 0.0) for c, w in held.items())
            cost = turnover / 2.0 * FEE_ROUND_TRIP                    # a full switch pays one round trip
            out.append((d, (gross - cost) / CAPITAL_PER_NOTIONAL, dict(held)))
    return out


def perf(daily):
    """[(date, r)] -> yearly yield, volatility, worst drop, monthly table."""
    if len(daily) < 30:
        return {"days": len(daily)}
    eq, peak, dd = 1.0, 1.0, 0.0
    by_month = {}
    for d, r in daily:
        eq *= 1 + r
        peak = max(peak, eq)
        dd = min(dd, eq / peak - 1)
        by_month.setdefault((d.year, d.month), []).append(r)
    yrs = len(daily) / 365.0
    rs = [r for _, r in daily]
    mon = [math.prod(1 + x for x in v) - 1 for _, v in sorted(by_month.items())]
    return {"days": len(daily), "yield_pct": round((eq ** (1 / yrs) - 1) * 100, 2),
            "vol_pct": round(statistics.pstdev(rs) * math.sqrt(365) * 100, 2),
            "worst_drop_pct": round(dd * 100, 2), "months": len(mon),
            "months_positive": round(sum(1 for x in mon if x > 0) / float(len(mon)), 3),
            "worst_month_pct": round(min(mon) * 100, 2),
            "monthly": mon}


def study(carry, coins):
    out = {}
    for rule in ("always_btc_eth", "switch_btc_eth", "top3_rotation"):
        daily = run_rule(carry, rule, coins)
        daily = [x for x in daily if x[0] >= START]
        if not daily:
            continue
        cut = daily[int(len(daily) * 2 / 3)][0]
        res = perf([(d, r) for d, r, _ in daily])
        mon = res.pop("monthly", [])
        t = None
        if len(mon) >= 3 and statistics.stdev(mon) > 0:
            t = statistics.mean(mon) / (statistics.stdev(mon) / math.sqrt(len(mon)))
        res["t_months"] = round(t, 2) if t is not None else None
        res["in"] = {k: v for k, v in perf([(d, r) for d, r, _ in daily if d < cut]).items() if k != "monthly"}
        res["oos"] = {k: v for k, v in perf([(d, r) for d, r, _ in daily if d >= cut]).items() if k != "monthly"}
        res["out_of_sample_from"] = cut.isoformat()
        res["invested_share"] = round(sum(1 for _, _, w in daily if w) / float(len(daily)), 3)
        res["by_year"] = {}
        for y in sorted({d.year for d, _, _ in daily}):
            p = perf([(d, r) for d, r, _ in daily if d.year == y])
            if "yield_pct" in p:
                res["by_year"][str(y)] = p["yield_pct"]
        res["from"], res["to"] = daily[0][0].isoformat(), daily[-1][0].isoformat()
        res["latest"] = {c: round(w, 3) for c, w in daily[-1][2].items()}
        out[rule] = res
    fund = {}
    for c in coins:
        ret, trail = carry[c]
        if trail:
            last = max(trail)
            neg = sum(1 for v in trail.values() if v < 0) / float(len(trail))
            fund[c] = {"since": min(trail).isoformat(), "trailing_7d_now_pct": round(trail[last] * 100, 2),
                       "share_of_days_negative": round(neg, 3),
                       "mean_pct": round(statistics.mean(trail.values()) * 100, 2)}
    return {"created_by": "trader-timemachine/funding", "rules": out, "coins": fund,
            "capital_per_notional": CAPITAL_PER_NOTIONAL, "fee_round_trip_pct": FEE_ROUND_TRIP * 100, "note": NOTE}


def report(doc):
    rules = doc["rules"]
    yrs = sorted({y for r in rules.values() for y in r["by_year"]})
    L = ["Funding-rate carry (long spot, short perpetual), yield a YEAR on capital (2 x notional), after fees.", "",
         "%-16s %7s %6s %7s %7s %8s %8s %6s | %-10s | %-10s | %s" % (
             "rule", "yield", "vol", "worst", "t(mo)", "mo +", "worst mo", "in mkt", "in sample", "out sample",
             " ".join("%6s" % y for y in yrs))]
    for name, r in rules.items():
        L.append("%-16s %6.2f%% %5.2f%% %6.2f%% %7s %7.0f%% %7.2f%% %5.0f%% | %9.2f%% | %9.2f%% | %s" % (
            name, r["yield_pct"], r["vol_pct"], r["worst_drop_pct"], r["t_months"], r["months_positive"] * 100,
            r["worst_month_pct"], r["invested_share"] * 100, r["in"].get("yield_pct", 0), r["oos"].get("yield_pct", 0),
            " ".join("%5.1f%%" % r["by_year"][y] if y in r["by_year"] else "     ." for y in yrs)))
    L += ["", "Funding by coin (trailing 7 days, a year, on notional):",
          "%-5s %-11s %8s %8s %10s" % ("coin", "since", "average", "now", "days < 0")]
    for c, f in doc["coins"].items():
        L.append("%-5s %-11s %7.2f%% %7.2f%% %9.0f%%" % (c, f["since"], f["mean_pct"], f["trailing_7d_now_pct"],
                                                      f["share_of_days_negative"] * 100))
    L += ["", "Now: " + ", ".join("%s %s" % (k, ", ".join(sorted(v["latest"])) or "cash") for k, v in rules.items()),
          doc["note"]]
    return L


def main(argv=None):
    ap = argparse.ArgumentParser(description="Funding-rate carry study (trader-timemachine).")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("backtest")
    p.add_argument("--cache", default=os.path.join("trader", "cache"))
    p.add_argument("--coins", default=",".join(COINS))
    p.add_argument("--write", metavar="PATH")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    coins = [c.strip().upper() for c in a.coins.split(",") if c.strip()]
    today = datetime.date.today()
    end = today.replace(day=1) - datetime.timedelta(days=1)          # the archive holds complete months
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            data = dict(zip(coins, ex.map(lambda c: load_coin(c, end, a.cache), coins)))
    except FDGError as e:
        print("funding.py: %s" % e, file=sys.stderr)
        return 1
    carry = {c: daily_carry(data[c]) for c in coins}
    doc = study(carry, coins)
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
