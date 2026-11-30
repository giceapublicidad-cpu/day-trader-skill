import datetime
import os
import random
import unittest

from _load import load

fd = load("trader-timemachine", "fundamentals")
D = datetime.date


def fact(start, end, val, filed):
    f = {"end": end, "val": val, "filed": filed}
    if start:
        f["start"] = start
    return f


class Quarters(unittest.TestCase):
    def test_year_to_date_cash_flow_becomes_quarters(self):
        # a fiscal year reported as 3, 6, 9 and 12 months accumulated (how cash flow is filed)
        facts = [fact("2024-01-01", "2024-03-31", 10, "2024-05-01"),
                 fact("2024-01-01", "2024-06-30", 25, "2024-08-01"),
                 fact("2024-01-01", "2024-09-30", 45, "2024-11-01"),
                 fact("2024-01-01", "2024-12-31", 70, "2025-02-15"),
                 # the same 6 months repeated in a later filing: the FIRST filing date counts
                 fact("2024-01-01", "2024-06-30", 25, "2025-08-01")]
        q = fd.quarterly(facts)
        self.assertEqual([(e.isoformat(), v) for e, v, _ in q],
                         [("2024-03-31", 10), ("2024-06-30", 15), ("2024-09-30", 20), ("2024-12-31", 25)])
        self.assertEqual(q[1][2], D(2024, 8, 1))
        self.assertEqual(q[3][2], D(2025, 2, 15))       # Q4 is known when the 10-K is filed

    def test_direct_quarters_win_and_odd_spans_are_ignored(self):
        facts = [fact("2024-04-01", "2024-06-30", 7, "2024-08-01"),
                 fact("2024-01-01", "2024-06-30", 25, "2024-08-01"),
                 fact("2024-01-01", "2024-03-31", 10, "2024-05-01"),
                 fact("2024-01-01", "2024-02-15", 99, "2024-05-01")]   # 6 weeks: not a quarter
        q = dict((e, v) for e, v, _ in fd.quarterly(facts))
        self.assertEqual(q[D(2024, 6, 30)], 7)
        self.assertNotIn(D(2024, 2, 15), q)

    def test_instants_keep_the_first_filing(self):
        rows = fd.instants([fact(None, "2024-12-31", 100, "2025-02-01"), fact(None, "2024-12-31", 100, "2026-02-01")])
        self.assertEqual(rows, [(D(2024, 12, 31), 100, D(2025, 2, 1))])


class PointInTime(unittest.TestCase):
    def compact(self):
        F = {"flows": {n: [] for n in fd.FLOWS}, "instants": {n: [] for n in fd.INSTANTS}, "shares": []}
        ends = [D(2023, 3, 31), D(2023, 6, 30), D(2023, 9, 30), D(2023, 12, 31),
                D(2024, 3, 31), D(2024, 6, 30), D(2024, 9, 30), D(2024, 12, 31)]
        for k, e in enumerate(ends):
            filed = (e + datetime.timedelta(days=40)).isoformat()
            F["flows"]["revenue"].append([e.isoformat(), 100 + 10 * k, filed])
            F["flows"]["gross_profit"].append([e.isoformat(), 40, filed])
            F["flows"]["net_income"].append([e.isoformat(), 10, filed])
            F["flows"]["ocf"].append([e.isoformat(), 12, filed])
            F["flows"]["capex"].append([e.isoformat(), 2, filed])
            F["instants"]["assets"].append([e.isoformat(), 1000 + 50 * k, filed])
            F["instants"]["equity"].append([e.isoformat(), 400, filed])
            F["shares"].append([e.isoformat(), 10, filed])
        return F

    def test_nothing_is_used_before_it_is_filed(self):
        F = self.compact()
        before = fd.fundamentals_at(F, D(2025, 2, 8), 1000)      # Q4 2024 is filed on Feb 9, 2025
        after = fd.fundamentals_at(F, D(2025, 2, 9), 1000)
        # the year to Sep 2024 against the year to Sep 2023 is not available (only 7 quarters), so None
        self.assertIsNone(before["revenue_growth"])
        self.assertAlmostEqual(after["revenue_growth"], (140 + 150 + 160 + 170) / float(100 + 110 + 120 + 130) - 1)
        self.assertAlmostEqual(after["gross_profitability"], 160 / 1350.0)
        self.assertAlmostEqual(after["fcf_yield"], (48 - 8) / 1000.0)
        self.assertAlmostEqual(after["low_accruals"], -(40 - 48) / 1350.0)
        self.assertAlmostEqual(after["low_leverage"], -(1350 - 400) / 1350.0)   # liabilities = assets - equity
        self.assertAlmostEqual(after["low_asset_growth"], -(1350 / 1150.0 - 1))
        self.assertEqual(fd.shares_at(F, D(2023, 1, 1)), None)

    def test_ttm_needs_consecutive_fresh_quarters(self):
        rows = [(D(2024, 3, 31), 1), (D(2024, 6, 30), 1), (D(2024, 12, 31), 1), (D(2025, 3, 31), 1)]
        self.assertIsNone(fd.ttm(rows))                           # a missing quarter
        rows = [(D(2024, 3, 31), 1), (D(2024, 6, 30), 2), (D(2024, 9, 30), 3), (D(2024, 12, 31), 4)]
        self.assertEqual(fd.ttm(rows, t=D(2025, 2, 1)), 10)
        self.assertIsNone(fd.ttm(rows, t=D(2026, 1, 1)))          # stale

    def test_surprise(self):
        noise = [0.02, -0.01, 0.03, 0.0, -0.02, 0.01, 0.02, -0.01, 0.0, 0.01, -0.02, 0.03]
        eps = [(D(2022, 3, 31) + datetime.timedelta(days=91 * k), 1.0 + 0.01 * k + noise[k]) for k in range(12)]
        eps.append((eps[-1][0] + datetime.timedelta(days=91), 3.0))
        filed = {e: e + datetime.timedelta(days=30) for e, _ in eps}
        t = eps[-1][0] + datetime.timedelta(days=40)
        self.assertGreater(fd.surprise(eps, filed, t), 10)
        self.assertIsNone(fd.surprise(eps, filed, t + datetime.timedelta(days=100)))   # the drift window is over


class Splits(unittest.TestCase):
    def test_unadjust(self):
        ds = [D(2024, 6, 7), D(2024, 6, 10), D(2024, 6, 11)]
        self.assertEqual(fd.unadjust(ds, [100.0, 101.0, 102.0], [(D(2024, 6, 10), 10.0)]), [1000.0, 101.0, 102.0])

    def test_split_events(self):
        text = ('{"chart":{"result":[{"meta":{"gmtoffset":-14400},"events":{"splits":{"1":{"date":1718026200,'
                '"numerator":10,"denominator":1}}}}]}}')
        self.assertEqual(fd.split_events(text), [(D(2024, 6, 10), 10.0)])
        self.assertEqual(fd.split_events("nope"), [])


class Access(unittest.TestCase):
    def test_refuses_without_an_identity(self):
        old = os.environ.pop("SEC_USER_AGENT", None)
        try:
            with self.assertRaises(fd.FDError):
                fd.user_agent(config="/nonexistent.json")
            os.environ["SEC_USER_AGENT"] = "Someone someone@example.com"
            self.assertEqual(fd.user_agent(config="/nonexistent.json"), "Someone someone@example.com")
        finally:
            os.environ.pop("SEC_USER_AGENT", None)
            if old is not None:
                os.environ["SEC_USER_AGENT"] = old


class Run(unittest.TestCase):
    def test_a_planted_fundamental_is_found(self):
        # 80 stocks; next month's return follows their gross profitability
        rnd = random.Random(3)
        spy_d = [D(2016, 1, 4) + datetime.timedelta(days=k) for k in range(3000)]
        spy_d = [d for d in spy_d if d.weekday() < 5][:1800]
        spy = {"d": spy_d, "c": [100 * 1.0003 ** k for k in range(len(spy_d))]}
        ends = fd.fx.month_end_index(spy_d)
        panels = {}
        for s in range(80):
            q = rnd.random()
            pnl = {}
            for key, i in ends.items():
                if i < 252:
                    continue
                f = dict.fromkeys(fd.ALL)
                f["gross_profitability"] = q + rnd.gauss(0, 0.05)
                f["momentum_12_1"] = rnd.gauss(0, 1)
                pnl[key] = {"f": f, "dv": 1e8 + s, "px": 50.0, "next": 0.02 * q + rnd.gauss(0, 0.04), "i": i}
            panels["S%02d" % s] = pnl
        doc = fd.run(panels, spy, top=80)
        self.assertGreater(doc["factors"]["gross_profitability"]["in"]["t"], 3)
        self.assertGreater(doc["weights"]["gross_profitability"], 0)
        self.assertTrue(doc["has_score"])
        self.assertEqual(doc["factors"]["roe"]["in"]["ic"], None)           # never known: no IC
        self.assertGreater(doc["oos"]["portfolio"]["cagr_pct"], doc["oos"]["equal_weight_universe"]["cagr_pct"])
        self.assertIn("Fundamental + price factors", "\n".join(fd.report(doc)))



class Ties(unittest.TestCase):
    def test_tied_values_do_not_borrow_the_return(self):
        # half the stocks have the factor at 0 (tied), the rest at random; the return is pure noise:
        # the top-minus-bottom spread must be noise too, not sorted by the return inside the ties
        rnd = random.Random(9)
        spy_d = [d for d in (D(2016, 1, 4) + datetime.timedelta(days=k) for k in range(3000)) if d.weekday() < 5][:1800]
        spy = {"d": spy_d, "c": [100.0] * len(spy_d)}
        ends = fd.fx.month_end_index(spy_d)
        panels = {}
        for s in range(100):
            pnl = {}
            for key, i in ends.items():
                if i < 252:
                    continue
                f = dict.fromkeys(fd.ALL)
                f["roe"] = 0.0 if s < 60 else rnd.random()
                pnl[key] = {"f": f, "dv": 1e8 + s, "px": 50.0, "next": rnd.gauss(0, 0.05), "i": i}
            panels["S%03d" % s] = pnl
        doc = fd.run(panels, spy, top=100, names=["roe"])
        self.assertLess(abs(doc["factors"]["roe"]["all"]["spread_pct_month"]), 1.0)

if __name__ == "__main__":
    unittest.main()
