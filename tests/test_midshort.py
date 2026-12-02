import datetime
import math
import random
import unittest

from _load import load

ms = load("trader-timemachine", "midshort")
D = datetime.date


def shares(n=1e8, float_=None):
    q = [(y, m) for y in range(2015, 2027) for m in (3, 6, 9, 12)]             # a 10-Q or 10-K every quarter
    F = {"flows": {}, "instants": {}, "float": [],
         "shares": [["%d-%02d-28" % (y, m), n, (datetime.date(y, m, 28) + datetime.timedelta(days=40)).isoformat()]
                    for y, m in q]}
    if float_:
        F["float"] = [["%d-06-30" % y, float_, "%d-02-15" % (y + 1)] for y in range(2015, 2027)]
    return F


def settlements(start=D(2017, 1, 13), end=D(2026, 6, 30)):
    d, out = start, []
    while d <= end:
        out.append(d)
        d += datetime.timedelta(days=15)
    return out


def daily(n, start=D(2016, 1, 4), price=50.0, seed=1, drift=0.0):
    rnd = random.Random(seed)
    ds, d, c, x = [], start, [], price
    while len(ds) < n:
        if d.weekday() < 5:
            ds.append(d)
            x *= math.exp(rnd.gauss(0.0002 + drift, 0.012))
            c.append(x)
        d += datetime.timedelta(days=1)
    return {"d": ds, "o": list(c), "h": c, "l": c, "c": c, "v": [5e5] * n}


class Known(unittest.TestCase):
    def test_publication_lag_age_and_rise(self):
        F = shares(1e8)
        recs = [(d, 2e6 + 1e5 * k, 3.0) for k, d in enumerate(settlements(D(2020, 1, 15), D(2020, 12, 31)))]
        self.assertIsNone(ms.known_at(recs, D(2020, 1, 20), F))        # settled the 15th, published ~the 27th
        k = ms.known_at(recs, D(2020, 6, 30), F)
        last = [r for r in recs if r[0] + datetime.timedelta(days=12) <= D(2020, 6, 30)]
        self.assertAlmostEqual(k["short_pct"], last[-1][1] / 1e8)
        self.assertAlmostEqual(k["short_rise"], (last[-1][1] - last[-7][1]) / 1e8)
        self.assertIsNone(ms.known_at(recs, D(2021, 6, 30), F))        # stale: no record for months
        self.assertIsNone(ms.known_at([(D(2020, 1, 15), 3e8, 1.0)], D(2020, 3, 1), F))   # 300 %: a mismatch

    def test_select_tenths(self):
        mem = [{"short_pct": k / 100.0, "days_to_cover": 30 - k, "short_rise": None} for k in range(30)]
        sel = ms.select(mem)
        self.assertEqual(sel["high_short"], [29, 28, 27])
        self.assertEqual(sel["low_short"], [0, 1, 2])
        self.assertEqual(sel["high_dtc"], [0, 1, 2])
        self.assertEqual(sel["short_rise"], [])


class Study(unittest.TestCase):
    def test_a_planted_short_interest_edge_is_found(self):
        series, splits, facts, si = {}, {}, {}, {}
        for k in range(120):
            heavy = k % 5 == 0                                        # one in five heavily shorted, and it lags
            sym = "S%03d" % k
            series[sym] = daily(2700, seed=k, price=60.0 if heavy else 50.0, drift=-0.0003 if heavy else 0.0)
            splits[sym] = []
            facts[sym] = shares(1e8)                                 # ~$50 x 1e8 = mid cap
            si[sym] = [(d, (2e7 if heavy else 2e6 + 1e4 * k), 2.0) for d in settlements()]
        for k in range(3):                                           # unpriced, heavily shorted mid caps that fail
            sym = "GONE%d" % k
            facts[sym] = shares(1e8, float_=4e9)
            si[sym] = [(d, 3e7, 9.0) for d in settlements()]
        fates = {"GONE%d" % k: {"cause": "failed", "end": "%d-05-20" % (2019 + k)} for k in range(3)}
        mdy = daily(2700, seed=999)
        doc = ms.study(series, splits, facts, si, fates, mdy)
        hi = doc["portfolios"]["high_short"]["mid"]
        self.assertLess(hi["priced"]["mean"], -0.4)             # about -0.6 % a month, staying a mid cap
        self.assertLess(hi["priced"]["t"], -3)
        self.assertEqual(hi["verdict"], "WORKS")                     # it did worse, as expected
        self.assertGreater(hi["unpriced_names"], 0)
        calm = ms.study(series, splits, facts, si, {}, mdy)["portfolios"]["high_short"]["mid"]
        self.assertLess(hi["realistic"]["mean"], calm["realistic"]["mean"])
        self.assertGreater(doc["portfolios"]["low_minus_high"]["mid"]["priced"]["mean"], 0.5)
        text = "\n".join(ms.report(doc))
        self.assertIn("== high_short", text)
        self.assertIn("Borrow fees", text)


if __name__ == "__main__":
    unittest.main()
