import datetime
import math
import random
import unittest

from _load import load

bl = load("trader-timemachine", "baselayer")


def months(start=(2005, 1), n=240):
    y, m = start
    out = []
    for _ in range(n):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def path(seed, drift=0.005, vol=0.04, n=240, start=(2005, 1), price=100.0):
    rnd = random.Random(seed)
    x, out = price, {}
    for k in months(start, n):
        x *= math.exp(rnd.gauss(drift, vol))
        out[k] = x
    return out


class Basics(unittest.TestCase):
    def test_cetes_table(self):
        c = bl.cetes_monthly([(2009, 7), (2022, 12), (2026, 11)])
        self.assertAlmostEqual(c[(2009, 7)], (4.50 - 0.10) / 1200)
        self.assertAlmostEqual(c[(2022, 12)], (10.50 - 0.10) / 1200)
        self.assertAlmostEqual(c[(2026, 11)], (7.00 - 0.10) / 1200)        # held after the table ends

    def test_banxico_series(self):
        text = ('{"bmx":{"series":[{"idSerie":"SF43936","datos":[{"fecha":"05/11/2026","dato":"6.50"},'
                '{"fecha":"12/11/2026","dato":"6.20"},{"fecha":"03/12/2026","dato":"6.20"},'
                '{"fecha":"10/12/2026","dato":"N/E"}]}]}}')
        real = bl.parse_sie(text)
        self.assertEqual(real, {(2026, 11): 6.50, (2026, 12): 6.20})       # the first auction of each month
        c = bl.cetes_monthly([(2026, 10), (2026, 11), (2027, 1)], real)
        self.assertAlmostEqual(c[(2026, 11)], 6.50 / 1200)
        self.assertAlmostEqual(c[(2027, 1)], 6.20 / 1200)                 # not out yet: the latest auction
        self.assertAlmostEqual(c[(2026, 10)], (7.00 - 0.10) / 1200)        # before the series: the table
        self.assertIsNone(bl.load_cetes("/nonexistent", datetime.date(2026, 12, 3), token=""))
        with self.assertRaises(bl.BLError):
            bl.parse_sie("{}")

    def test_returns_trend_and_trailing(self):
        px = {(2020, m): float(m) for m in range(1, 13)}
        px[(2021, 1)] = 13.0
        del px[(2020, 6)]
        r = bl.returns(px)
        self.assertAlmostEqual(r[(2020, 2)], 1.0)
        self.assertNotIn((2020, 7), r)                                    # a gap: no return
        self.assertTrue(bl.sma_above(px, (2021, 1)))
        self.assertIsNone(bl.sma_above(px, (2020, 3)))                    # not 10 months yet
        self.assertAlmostEqual(bl.trailing(px, (2021, 1)), 13.0 - 1.0)

    def test_monthly_drops_the_month_in_progress(self):
        text = ('{"chart":{"result":[{"meta":{"gmtoffset":-18000},"timestamp":[1764565200,1767243600],'
                '"indicators":{"quote":[{"close":[10,11]}],"adjclose":[{"adjclose":[9.5,11]}]}}]}}')
        self.assertEqual(bl.monthly(text, datetime.date(2026, 1, 15)), {(2025, 12): 9.5})

    def test_simulate_charges_costs_on_changes(self):
        rets = {"A": {(2020, m): 0.01 for m in range(1, 13)}}
        cetes = {(2020, m): 0.005 for m in range(1, 13)}
        keys = [(2020, m) for m in range(1, 12)]
        flip = bl.simulate(lambda k: {"A": 1.0} if k[1] % 2 else {"CETES": 1.0}, rets, cetes, keys)
        self.assertAlmostEqual(flip[0][1], 0.01 - bl.COST)                 # bought A
        self.assertAlmostEqual(flip[1][1], 0.005 - bl.COST)                # sold A
        hold = bl.simulate(lambda k: {"A": 1.0}, rets, cetes, keys)
        self.assertAlmostEqual(hold[5][1], 0.01)                           # no trade, no cost


class Study(unittest.TestCase):
    def test_study_finds_a_planted_trend_and_reports(self):
        px = {a: path(k, drift=0.006) for k, a in enumerate(bl.USD + bl.MXN_ASSETS)}
        # USO: long up-trends and down-trends, where a 10-month trend rule must help
        x, uso = 100.0, {}
        for i, k in enumerate(months()):
            x *= 1.03 if (i // 30) % 2 == 0 else 0.96
            uso[k] = x
        px["USO"] = uso
        px[bl.FX] = {k: 18.0 for k in months()}
        cot = {"GLD": [(datetime.date(2005, 1, 7) + datetime.timedelta(days=7 * i), math.sin(i / 20.0))
                       for i in range(1000)]}
        doc = bl.study(px, cot)
        each = doc["commodities"]["each"]["USO"]
        self.assertGreater(each["trend"]["yearly_pct"], each["hold"]["yearly_pct"])
        self.assertGreater(each["trend"]["worst_drop_pct"], each["hold"]["worst_drop_pct"])
        self.assertIn("permanent", doc["base"])
        self.assertGreater(doc["commodities"]["cot"]["long"]["months"], 0)
        self.assertIn("dual_momentum", doc["now"])
        text = "\n".join(bl.report(doc))
        self.assertIn("CETES (approx.)", text)
        self.assertIn("== Commodities", text)


if __name__ == "__main__":
    unittest.main()
