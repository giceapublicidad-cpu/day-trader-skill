import datetime
import math
import random
import unittest

from _load import load

fx = load("trader-timemachine", "factors")


def daily(closes, start=datetime.date(2015, 1, 1), vol=1000.0):
    d, ds = start, []
    while len(ds) < len(closes):
        if d.weekday() < 5:
            ds.append(d)
        d += datetime.timedelta(days=1)
    return {"d": ds, "o": list(closes), "h": [c * 1.01 for c in closes], "l": [c * 0.99 for c in closes],
            "c": list(closes), "v": [vol] * len(closes)}


def walk(n, seed, drift=0.0003, sd=0.015):
    rnd = random.Random(seed)
    c, x = [], 50.0
    for _ in range(n):
        x *= math.exp(drift + rnd.gauss(0, sd))
        c.append(x)
    return c


class Stats(unittest.TestCase):
    def test_ranks_and_spearman(self):
        self.assertEqual(fx.ranks([10, 30, 20, 20]), [0.0, 3.0, 1.5, 1.5])
        xs = list(range(20))
        self.assertAlmostEqual(fx.spearman(xs, [x ** 3 for x in xs]), 1.0)
        self.assertAlmostEqual(fx.spearman(xs, [-x for x in xs]), -1.0)
        self.assertIsNone(fx.spearman([1, 2], [1, 2]))

    def test_perf(self):
        p = fx.perf([0.1, -0.5, 0.2])
        self.assertEqual(p["months"], 3)
        self.assertEqual(p["total_pct"], round((1.1 * 0.5 * 1.2 - 1) * 100, 1))
        self.assertEqual(p["max_drawdown_pct"], -50.0)
        self.assertEqual(fx.perf([0.1]), {"months": 1})
        self.assertIsNone(fx.tstat([1.0, 1.0, 1.0]))


class Panel(unittest.TestCase):
    def test_month_ends_and_next_month(self):
        b = daily([100.0 * 1.001 ** i for i in range(400)])
        p = fx.stock_panel(b)
        keys = sorted(p)
        first = p[keys[0]]
        self.assertEqual(set(first["f"]), set(fx.FACTORS))
        i, j = first["i"], p[keys[1]]["i"]
        self.assertAlmostEqual(first["next"], b["c"][j] / b["c"][i] - 1)
        self.assertIsNone(p[keys[-1]]["next"])
        self.assertAlmostEqual(first["f"]["high_52w"], 1.0)     # always at a new high
        self.assertGreater(first["f"]["momentum_12_1"], 0)

    def test_a_gap_month_has_no_next_return(self):
        b = daily([100.0] * 400)
        drop = [k for k, d in enumerate(b["d"]) if (d.year, d.month) == (2016, 3)]
        for key in ("d", "o", "h", "l", "c", "v"):
            b[key] = [x for k, x in enumerate(b[key]) if k not in drop]
        p = fx.stock_panel(b)
        self.assertIsNone(p[(2016, 2)]["next"])                 # March is missing, so no "next month"


class Run(unittest.TestCase):
    def test_noise_gives_no_score_and_says_so(self):
        series = {"S%02d" % k: daily(walk(1500, k)) for k in range(60)}
        doc = fx.run(series, daily(walk(1500, 999, 0.0004, 0.01)), top=50)
        self.assertGreaterEqual(doc["months"], 24)
        self.assertEqual(set(doc["factors"]), set(fx.FACTORS))
        text = "\n".join(fx.report(doc))
        self.assertIn("Monthly stock factors", text)
        self.assertIn("survivorship bias", text)
        if not doc["has_score"]:
            self.assertIn("NO SCORE", text)
            self.assertEqual(doc["track"], [])

    def test_a_planted_factor_is_found(self):
        # next month's return follows the 12-1 momentum rank: the backtest must find and weigh it
        n = 1500
        # each stock has its own steady drift (0 to 0.3 % a day) under the noise: past winners keep winning
        base = [walk(n, k, 0.0, 0.008) for k in range(80)]
        strength = [k / 80.0 for k in range(80)]
        series = {}
        for k in range(80):
            c = [x * math.exp(0.003 * strength[k] * i) for i, x in enumerate(base[k])]
            series["P%02d" % k] = daily(c)
        doc = fx.run(series, daily(walk(n, 7, 0.0003, 0.01)), top=80)
        self.assertGreater(doc["factors"]["momentum_12_1"]["in"]["ic"], 0.05)
        self.assertTrue(doc["has_score"])
        self.assertGreater(doc["weights"]["momentum_12_1"], 0)
        self.assertGreater(doc["oos"]["portfolio"]["cagr_pct"], doc["oos"]["equal_weight_universe"]["cagr_pct"])

    def test_too_few_months(self):
        with self.assertRaises(fx.FXError):
            fx.run({"A": daily(walk(300, 1))}, daily(walk(300, 2)))


if __name__ == "__main__":
    unittest.main()
