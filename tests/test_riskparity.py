"""Risk-parity fund profiles (riskparity.py) and their place in confidence.py."""

import random
import unittest

from _load import load

rp = load("trader-timemachine", "riskparity")
cf = load("trader-timemachine", "confidence")


def months(n):
    return ["%04d-%02d" % (2018 + i // 12, i % 12 + 1) for i in range(n)]


class Weights(unittest.TestCase):
    def test_equal_risk_contribution(self):
        s = [[0.0001, 0, 0], [0, 0.0004, 0], [0, 0, 0.0016]]
        w = rp.erc(s)
        self.assertAlmostEqual(sum(w), 1.0)
        for c in rp.risk_contributions(w, s):
            self.assertAlmostEqual(c, 1 / 3.0, places=4)
        self.assertGreater(w[0], w[1])                   # less volatile, more weight
        corr = [[0.0004, 0.0003, 0], [0.0003, 0.0004, 0], [0, 0, 0.0004]]
        for c in rp.risk_contributions(rp.erc(corr), corr):
            self.assertAlmostEqual(c, 1 / 3.0, places=4)

    def test_scale_to_a_volatility_without_leverage(self):
        s = [[0.000001, 0], [0, 0.0004]]
        w = [0.5, 0.5]
        a = rp.scale_to(w, s, 0.005)
        self.assertAlmostEqual(rp.vol(rp.blend(w, a), s), 0.005, places=6)
        self.assertEqual(rp.scale_to(w, s, 1.0), 1.0)    # target above the mix: no leverage


class WalkForward(unittest.TestCase):
    def data(self, n=80):
        rnd = random.Random(5)
        ms = months(n)
        vols = {"Deuda": 0.002, "Mixto / deuda larga": 0.01, "Dólar/internacional": 0.03, "Renta variable": 0.04}
        cats = {c: {m: 0.004 + rnd.gauss(0, v) for m in ms} for c, v in vols.items()}
        prof = {"Bajo": {m: 0.8 * cats["Deuda"][m] + 0.2 * cats["Mixto / deuda larga"][m] for m in ms},
                "Alto": {m: 0.3 * cats["Deuda"][m] + 0.7 * cats["Renta variable"][m] for m in ms}}
        return ms, cats, prof, {m: 0.006 for m in ms}

    def test_out_of_sample_only_and_today(self):
        ms, cats, prof, cetes = self.data()
        r = rp.walk_forward(cats, prof, cetes)
        self.assertEqual(r["from"], ms[36])
        self.assertEqual(r["months"], len(ms) - 36)
        self.assertEqual(r["now"]["based_on"], ms[-1])
        self.assertAlmostEqual(sum(r["now"]["weights"].values()), 1.0, places=2)
        self.assertEqual(r["now"]["share"]["Alto"], 1.0)  # riskier than the mix: capped, no leverage
        self.assertIn(r["profiles"]["Bajo"]["verdict"], ("WORKS", "NO EDGE"))
        self.assertEqual(len(r["profiles"]["Bajo"]["series"]), r["months"])

    def test_the_future_does_not_change_the_past(self):
        ms, cats, prof, cetes = self.data()
        a = rp.walk_forward(cats, prof, cetes)
        cut = {c: {m: v for m, v in s.items() if m <= ms[60]} for c, s in cats.items()}
        b = rp.walk_forward(cut, prof, cetes)
        self.assertEqual(a["profiles"]["Bajo"]["series"][:len(b["profiles"]["Bajo"]["series"])],
                         b["profiles"]["Bajo"]["series"])

    def test_too_little_data(self):
        ms, cats, prof, cetes = self.data(50)
        self.assertIsNone(rp.walk_forward(cats, prof, cetes))
        self.assertIsNone(rp.walk_forward({}, prof, cetes))

    def test_confidence_adds_luck_and_monte_carlo(self):
        ms, cats, prof, cetes = self.data()
        r = cf.risk_parity_tests(cats, prof, cetes, sims=100)
        self.assertNotIn("months_list", r)
        self.assertNotIn("series", r["profiles"]["Bajo"])
        self.assertIn("psr_pct", r["profiles"]["Bajo"]["luck"])
        self.assertIn("36", r["monte_carlo"]["Alto"])


class Categories(unittest.TestCase):
    def test_paper_funds_by_category(self):
        fondos = {"paper": {"start": {"1-2": {"AAAB.MX": 1}, "4": {"BBB1.MX": 1, "CCC.MX": 1}}},
                  "returns": {"rows": [{"op": "X", "fund": "AAA", "cat": "Deuda"},
                                       {"op": "Y", "fund": "BBB", "cat": "Renta variable"}],
                              "series": {"AAAB.MX": {"op": "X", "name": "AAA B"}, "BBB1.MX": {"op": "Y", "name": "BBB 1"},
                                         "CCC.MX": {"op": "Z", "name": "CCC B"}}}}
        self.assertEqual(cf.fund_categories(fondos), {"Deuda": {"AAAB.MX": 1}, "Renta variable": {"BBB1.MX": 1}})


if __name__ == "__main__":
    unittest.main()
