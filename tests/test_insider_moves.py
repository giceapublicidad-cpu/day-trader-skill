import datetime
import math
import random
import unittest

from _load import load

im = load("trader-timemachine", "insider_moves")
D = datetime.date


def daily(closes, start=D(2016, 1, 4), vol=1e7):
    d, ds = start, []
    while len(ds) < len(closes):
        if d.weekday() < 5:
            ds.append(d)
        d += datetime.timedelta(days=1)
    return {"d": ds, "o": [closes[0]] + closes[:-1], "h": closes, "l": closes, "c": list(closes),
            "v": [vol] * len(closes)}


class Events(unittest.TestCase):
    def test_voluntary_plan_and_purchase(self):
        t = [["XYZ", "2024-02-01", "S", 3e6, "7", "officer", False],
             ["XYZ", "2024-02-02", "S", 9e6, "8", "officer", True],        # only a plan sale that day
             ["XYZ", "2024-02-05", "S", 5e5, "9", "director", False],
             ["XYZ", "2024-02-05", "S", 5e5, "9", "director", True],       # plan and voluntary: voluntary wins
             ["XYZ", "2024-02-20", "S", 1e5, "10", "officer", False],       # a 3rd seller within 30 days
             ["XYZ", "2024-02-20", "P", 1e5, "11", "director", False]]
        ev = im.events(t)
        self.assertEqual(ev[("XYZ", D(2024, 2, 1))], {"any_sale", "sale_over_1m"})
        self.assertEqual(ev[("XYZ", D(2024, 2, 2))], {"plan_sale"})
        self.assertEqual(ev[("XYZ", D(2024, 2, 5))], {"any_sale"})
        self.assertEqual(ev[("XYZ", D(2024, 2, 20))], {"any_sale", "cluster_3_sellers", "any_purchase"})


class Measure(unittest.TestCase):
    def test_vol_matches_statistics(self):
        rnd = random.Random(3)
        c, x = [], 10.0
        for _ in range(100):
            x *= math.exp(rnd.gauss(0, 0.02))
            c.append(x)
        b = daily(c)
        p = im.prepare(b)
        r = [math.log(c[i] / c[i - 1]) for i in range(1, 100)]
        self.assertAlmostEqual(im.vol(p, 10, 40), __import__("statistics").stdev(r[9:40]), 12)

    def test_planted_bigger_moves_are_found(self):
        rnd = random.Random(1)
        series, ev = {}, {}
        for k in range(60):
            x, c = 20.0, []
            for _ in range(1200):
                x *= math.exp(rnd.gauss(0.0, 0.015))
                c.append(x)
            ms = list(range(100, 1100, 100))          # 100 apart: a shock is not in the next one's past window
            if k < 20:                              # after a sale, 20 sessions move three times as much
                for m in ms:
                    for j in range(m + 2, m + 21):
                        extra = rnd.gauss(0.0, 0.03)
                        for q in range(j, len(c)):
                            c[q] *= math.exp(extra)
            b = daily(c)
            if k < 20:
                for m in ms:
                    ev[("S%02d" % k, b["d"][m])] = {"any_sale"}
            elif k < 40:
                for m in ms:
                    ev[("S%02d" % k, b["d"][m])] = {"plan_sale"}
            series["S%02d" % k] = b
        doc = im.study(series, ev, horizon=20)
        r = doc["signals"]["any_sale"]["large"]["by_h"]["20"]
        self.assertGreater(r["more_pct"], 50)
        self.assertGreater(r["t"], 3)
        self.assertGreater(r["big_up_pp"] + r["big_down_pp"], 5)
        c = doc["signals"]["plan_sale"]["large"]["by_h"]["20"]
        self.assertLess(abs(c["more_pct"]), r["more_pct"])
        self.assertEqual(doc["signals"]["any_sale"]["small"]["fired"], 0)
        text = "\n".join(im.report(doc))
        self.assertIn("LARGE stocks", text)
        self.assertIn("survivorship bias", text)


if __name__ == "__main__":
    unittest.main()
