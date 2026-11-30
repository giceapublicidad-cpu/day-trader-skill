import datetime
import random
import unittest

from _load import load

cx = load("trader-timemachine", "context")
D = datetime.date


def series(closes, start=D(2010, 1, 4)):
    ds, d = [], start
    while len(ds) < len(closes):
        if d.weekday() < 5:
            ds.append(d)
        d += datetime.timedelta(days=1)
    return cx.Series({"d": ds, "c": list(closes), "o": list(closes)})


class Climate(unittest.TestCase):
    def test_states_from_known_data(self):
        n = 400
        vix = [15.0] * n
        vix[-1] = 35.0                                  # a spike to 35: high, and +50 % on its 20-day low
        S = {"spy": series([100.0] * (n - 1) + [85.0]), "vix": series(vix), "vix3m": series([20.0] * n),
             "oil": series([50.0] * (n - 1) + [62.0]), "gold": series([1000.0] * n), "dxy": series([100.0] * n),
             "move": None, "hyg": None, "ief": None}
        st = cx.climate_states(S, S["spy"].d[-1])
        self.assertTrue(st["vix_high"])
        self.assertTrue(st["vix_spike"])
        self.assertTrue(st["vix_backwardation"])       # 35 against 20 further out
        self.assertFalse(st["vix_low"])
        self.assertTrue(st["oil_shock"])               # +24 %
        self.assertFalse(st["gold_rush"])
        self.assertTrue(st["spx_drawdown"])            # 15 % under the year's high
        self.assertIsNone(st["bond_fear"])             # no data: unknown, not False
        self.assertIsNone(st["credit_stress"])

    def test_no_look_ahead(self):
        n = 400
        a = {"spy": series([100.0 + k for k in range(n)]), "vix": series([15.0] * n), "vix3m": series([16.0] * n)}
        d = a["spy"].d[300]
        before = cx.climate_states(a, d)
        b = {"spy": series([100.0 + k for k in range(301)] + [10.0] * (n - 301)), "vix": series([15.0] * 301 + [80.0] * (n - 301)),
             "vix3m": series([16.0] * n)}
        self.assertEqual(before, cx.climate_states(b, d))

    def test_forward_return_and_episodes(self):
        s = series([100.0, 100.0, 110.0, 121.0])
        self.assertAlmostEqual(cx.fwd(s, 0, 2), 10.0)
        self.assertIsNone(cx.fwd(s, 2, 5))
        self.assertIsNone(cx.fwd(s, None, 1))
        ds = [D(2020, 1, 1), D(2020, 1, 2), D(2020, 1, 3), D(2021, 1, 1)]
        self.assertEqual(cx.episodes(ds), 2)

    def test_compare_and_verdict(self):
        rnd = random.Random(2)
        all_ = [rnd.gauss(0, 1) for _ in range(5000)]
        on = [rnd.gauss(3, 1) for _ in range(400)]
        c = cx.compare(on, all_, 20)
        self.assertGreater(c["t"], 3)
        self.assertEqual(cx.verdict(c, [2.9, 3.1]), "BETTER")
        self.assertEqual(cx.verdict(c, [2.9, -0.5]), "NO CLEAR EFFECT")     # not in both halves
        self.assertEqual(cx.compare(on[:5], all_, 20), {"n": 5})


class InsiderSplits(unittest.TestCase):
    def test_a_planted_difference_is_found(self):
        rnd = random.Random(4)
        rows = []
        d0 = D(2017, 1, 3)
        for k in range(3000):
            d = d0 + datetime.timedelta(days=k)
            growing = k % 2 == 0
            sp = dict.fromkeys(cx.SPLITS)
            sp["revenue_growing"] = growing
            sp["_lev"] = rnd.random()
            sp["_ey"] = rnd.random()
            r = {20: rnd.gauss(2.0 if growing else 0.0, 3.0), 60: rnd.gauss(0.0, 5.0)}
            rows.append((d, "large", sp, r))
        doc = cx.run_insiders(rows, {})
        g = doc["splits"]["revenue_growing"]["20"]
        self.assertEqual(g["verdict"], "STRONGER WHEN YES")
        self.assertAlmostEqual(g["diff"], 2.0, delta=0.4)
        self.assertEqual(doc["splits"]["revenue_growing"]["60"]["verdict"], "NO CLEAR DIFFERENCE")
        self.assertIn("yes", doc["splits"]["low_debt"]["20"])            # split at the median
        self.assertNotIn("yes", doc["splits"]["profitable"]["20"])       # never known: too few
        self.assertIn("revenue_growing", "\n".join(cx.report_insiders(doc)))


if __name__ == "__main__":
    unittest.main()
