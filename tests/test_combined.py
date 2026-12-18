import datetime
import random
import unittest

from _load import load

cb = load("trader-timemachine", "combined")
D = datetime.date


def stock(n=200, step=0.01, vol=1e6):
    """Opens at the previous close and gains `step` a day."""
    c = [100.0]
    while len(c) < n:
        c.append(c[-1] * (1 + step))
    ds = [D(2024, 1, 1) + datetime.timedelta(days=i) for i in range(n)]
    return {"d": ds, "o": [c[0]] + c[:-1], "h": c, "l": c, "c": c, "v": [vol] * n}


def months(n, start=2017):
    return [(start + i // 12, i % 12 + 1) for i in range(n)]


class Insiders(unittest.TestCase):
    def test_enters_next_day_holds_twenty_and_pays_once_each_way(self):
        b = stock()
        days, count, n = cb.insider_days({"X": b}, {("X", b["d"][80]): {"any_purchase"}}, 0.01)
        self.assertEqual((n, len(days)), (1, 20))
        self.assertEqual((min(days), max(days)), (b["d"][81], b["d"][100]))
        self.assertAlmostEqual(days[b["d"][81]], 0.01 - 0.005)
        self.assertAlmostEqual(days[b["d"][90]], 0.01)

    def test_held_stock_small_stock_and_sales_are_skipped(self):
        b, small = stock(), stock(vol=20000)
        ev = {("X", b["d"][80]): {"any_purchase"}, ("X", b["d"][85]): {"any_purchase"}, ("S", b["d"][80]): {"any_purchase"},
              ("X", b["d"][130]): {"sale_over_1m"}}
        self.assertEqual(cb.insider_days({"X": b, "S": small}, ev, 0)[2], 1)

    def test_months_compound(self):
        m = cb.by_month({D(2024, 1, 30): 0.1, D(2024, 1, 31): 0.1, D(2024, 2, 1): -0.1})
        self.assertAlmostEqual(m[(2024, 1)], 0.21)
        self.assertAlmostEqual(m[(2024, 2)], -0.1)


class Dividends(unittest.TestCase):
    def test_monthly_path_adds_up_to_the_trades_of_the_rule(self):
        px = [(D(2024, 1, 1) + datetime.timedelta(days=i), 100 + (i % 7) * 0.5) for i in range(200)]
        data = {"AAA.MX": (px, {D(2024, 1, 25): 3.0, D(2024, 4, 20): 3.0}, "MXN"), "NAFTRAC.MX": (px, {}, "MXN")}
        taken = cb.dividend_trades(data)
        self.assertEqual(len(taken), cb.dv.rule(data, "MX", cb.HOLD)["taken"])
        self.assertEqual(len(taken), 2)
        out = cb.dividend_months(data, taken, {k: 0.0 for k in months(12, 2024)})
        self.assertAlmostEqual(sum(out.values()), sum(t["net"] for t in taken) / cb.dv.SLOTS)


class Compare(unittest.TestCase):
    def setUp(self):
        self.k = months(108)
        self.cetes = {k: 0.005 for k in self.k}

    def noise(self, seed, mean, sd=0.03):
        r = random.Random(seed)
        return {k: r.gauss(mean, sd) for k in self.k}

    def test_an_edge_passes_and_the_market_itself_does_not(self):
        spy = self.noise(1, 0.01)
        good = {p: self.noise(i + 2, 0.02) for i, p in enumerate(cb.PARTS)}
        self.assertTrue(cb.compare(good, spy, self.cetes)["passed"])
        same = cb.compare({p: spy for p in cb.PARTS}, spy, self.cetes)
        self.assertFalse(same["passed"])
        self.assertAlmostEqual(same["diff_month_pct"], 0.0, places=3)
        self.assertAlmostEqual(same["correlation"]["insiders/base"], 1.0)

    def test_yardstick_has_the_volatility_of_the_mix(self):
        d = cb.compare({p: self.noise(i + 2, 0.01) for i, p in enumerate(cb.PARTS)}, self.noise(1, 0.01, 0.06), self.cetes)
        self.assertAlmostEqual(d["rows"]["combined"]["vol_pct"], d["rows"]["yardstick"]["vol_pct"], places=1)

    def test_report_runs(self):
        d = cb.compare({p: self.noise(i + 2, 0.01) for i, p in enumerate(cb.PARTS)}, self.noise(1, 0.01), self.cetes)
        doc = {"mexico": d, "study": d, "positions": 1, "stocks": 1, "open_median": 1, "dividend_trades": 1, "dividend_check": 1, "cetes_source": "x"}
        self.assertIn("PASA el criterio", cb.markdown(doc))


if __name__ == "__main__":
    unittest.main()
