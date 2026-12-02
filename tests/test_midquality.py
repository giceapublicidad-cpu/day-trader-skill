import datetime
import math
import random
import unittest

from _load import load

mq = load("trader-timemachine", "midquality")
D = datetime.date


def quarter_ends(start=2014, end=2026):
    return [D(y, m, [31, 30, 30, 31][k]) for y in range(start, end + 1) for k, m in enumerate((3, 6, 9, 12))]


def facts(good, shares=1e8, float_=None):
    """Quarterly numbers, filed 40 days after each quarter. good=True: every F-score point; False: none."""
    q = quarter_ends()
    fl = {n: [] for n in ("revenue", "gross_profit", "net_income", "ocf", "capex", "eps", "cost_of_revenue")}
    ins = {n: [] for n in ("assets", "liabilities", "equity", "assets_current", "liabilities_current", "ltd")}
    sh = []
    for k, e in enumerate(q):
        g = 1.0 + (0.02 if good else -0.02) * k
        f = (e + datetime.timedelta(days=40)).isoformat()
        e = e.isoformat()
        rev = 250e6 * g
        add = lambda n, v: fl[n].append([e, v, f])
        add("revenue", rev)
        add("gross_profit", rev * (0.30 + (0.002 if good else -0.002) * k))
        ni = 20e6 * g if good else -5e6 * (1 + 0.1 * k)
        add("net_income", ni)
        add("ocf", ni * 1.3 if good else ni * 1.5)
        add("capex", 5e6)
        add("eps", ni / shares)
        assets = 2e9 * (1.0 if good else 1 + 0.03 * k)               # bad: assets balloon, turnover falls
        put = lambda n, v: ins[n].append([e, v, f])
        put("assets", assets)
        put("liabilities", assets * 0.4)
        put("equity", assets * 0.6)
        put("assets_current", 6e8 * (1 + (0.02 if good else -0.01) * k))
        put("liabilities_current", 3e8)
        put("ltd", assets * (0.3 - 0.003 * k if good else 0.1 + 0.005 * k))
        sh.append([e, shares * ((1 - 0.005 * k) if good else (1 + 0.03 * k)), f])
    out = {"flows": fl, "instants": ins, "shares": sh, "float": []}
    if float_:
        out["float"] = [["%d-06-30" % y, float_, "%d-02-15" % (y + 1)] for y in range(2014, 2026)]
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


class FScore(unittest.TestCase):
    def test_good_and_bad_companies(self):
        t = D(2022, 6, 30)
        good = mq.fscore_at(mq.parse(facts(True)), t)
        bad = mq.fscore_at(mq.parse(facts(False)), t)
        self.assertEqual(good["parts"], [1] * 9)
        self.assertEqual(bad["parts"], [0] * 9)
        self.assertAlmostEqual(good["gpa"], sum(250e6 * (1 + 0.02 * k) * (0.30 + 0.002 * k) for k in range(29, 33)) / 2e9)

    def test_point_in_time_and_missing_inputs(self):
        P = mq.parse(facts(True))
        self.assertIsNone(mq.fscore_at(P, D(2014, 12, 31)))          # not a year of history yet
        F = facts(True)
        F["instants"]["assets_current"] = []                         # a bank: no current ratio
        self.assertIsNone(mq.fscore_at(mq.parse(F), D(2022, 6, 30)))
        F = facts(True)
        F["instants"]["ltd"] = []                                    # no long-term debt tagged: none
        self.assertEqual(mq.fscore_at(mq.parse(F), D(2022, 6, 30))["score"], 9)
        F = facts(True)
        F["flows"]["gross_profit"] = []                              # gross profit from revenue - cost of revenue
        F["flows"]["cost_of_revenue"] = [[e, v * 0.7, f] for e, v, f in F["flows"]["revenue"]]
        self.assertIsNotNone(mq.fscore_at(mq.parse(F), D(2022, 6, 30)))

    def test_select(self):
        mem = [{"score": s, "bm": b, "gpa": g} for s, b, g in
               [(9, 1.0, 0.5), (8, 0.1, 0.1), (2, 0.9, 0.2), (5, 0.8, 0.4), (0, 0.2, 0.0), (7, 0.95, 0.3)]]
        sel = mq.select(mem)
        self.assertEqual(sel["f_high"], [0, 1])
        self.assertEqual(sel["f_low"], [2, 4])
        self.assertEqual(sorted(sel["cheap_high_f"]), [0, 5])         # cheapest third = bm >= 0.95, F >= 7
        self.assertEqual(sel["cheap_low_f"], [])
        self.assertEqual(sel["quality_value"], [0])

    def test_scenarios(self):
        t, tn = D(2022, 9, 30), D(2022, 10, 31)
        self.assertEqual(mq.month_end_scenarios({"cause": "acquired", "end": "2022-10-14"}, t, tn), (0.15, -0.30))
        self.assertEqual(mq.month_end_scenarios({"cause": "failed", "end": "2022-10-14"}, t, tn), (-0.30, -0.30))
        self.assertEqual(mq.month_end_scenarios({"cause": "failed", "end": "2023-10-14"}, t, tn), (0.0, 0.0))
        self.assertEqual(mq.month_end_scenarios(None, t, tn), (0.0, 0.0))


class Study(unittest.TestCase):
    def test_a_planted_f_score_edge_is_found_and_unpriced_failures_count(self):
        series, splits, F = {}, {}, {}
        for k in range(80):
            good = k % 2 == 0
            sym = "S%02d" % k
            series[sym] = daily(2700, seed=k, drift=0.0006 if good else 0.0)    # about +1.3 % a month for good ones
            splits[sym] = []
            F[sym] = facts(good)                                     # 1e8 shares x ~$50 = mid cap
        for k in range(10):                                          # unpriced bad mid caps that fail one by one
            F["CIK%d" % k] = facts(False, float_=5e9)
        fates = {"CIK%d" % k: {"cause": "failed", "end": "%d-03-15" % (2018 + k % 8)} for k in range(10)}
        mdy = daily(2700, seed=999)
        doc = mq.study(series, splits, F, fates, mdy)
        hi = doc["portfolios"]["f_high"]["mid"]
        lo = doc["portfolios"]["f_low"]["mid"]
        self.assertGreater(hi["priced"]["mean"], 0.4)
        self.assertGreater(hi["priced"]["t"], 3)
        calm = mq.study(series, splits, F, {}, mdy)["portfolios"]["f_low"]["mid"]
        self.assertLess(lo["realistic"]["mean"], calm["realistic"]["mean"])   # the failures land in the low scores
        self.assertLess(lo["pessimistic"]["mean"], calm["pessimistic"]["mean"])
        self.assertGreater(lo["unpriced_names"], 0)
        self.assertEqual(hi["verdict"], "WORKS")
        self.assertEqual(doc["unpriced_companies"], 10)
        text = "\n".join(mq.report(doc))
        self.assertIn("== f_high", text)
        self.assertIn("realistic", text)


if __name__ == "__main__":
    unittest.main()
