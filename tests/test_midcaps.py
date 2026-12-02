import datetime
import math
import random
import unittest

from _load import load

md = load("trader-timemachine", "midcaps")
D = datetime.date


def daily(n, start=D(2017, 1, 2), price=50.0, seed=1, vol=2e5):
    rnd = random.Random(seed)
    ds, d, c, x = [], start, [], price
    while len(ds) < n:
        if d.weekday() < 5:
            ds.append(d)
            x *= math.exp(rnd.gauss(0.0002, 0.015))
            c.append(x)
        d += datetime.timedelta(days=1)
    return {"d": ds, "o": list(c), "h": c, "l": c, "c": c, "v": [vol] * n}


def facts(shares):
    return {"flows": {}, "instants": {}, "shares": [["2016-12-31", shares, "2017-01-15"]] +
            [["%d-12-31" % y, shares, "%d-01-15" % (y + 1)] for y in range(2017, 2026)]}


class Basics(unittest.TestCase):
    def test_bands(self):
        self.assertEqual([md.band_of(x) for x in (1e8, 5e8, 3e9, 5e10, None)], [None, "small", "mid", "large", None])

    def test_purchase_prices_are_value_weighted(self):
        t = [["ABC", "2024-01-02", "P", 1000.0, "1", "director", False, 10.0],
             ["ABC", "2024-01-02", "P", 3000.0, "2", "director", False, 30.0],
             ["ABC", "2024-01-02", "S", 9999.0, "3", "officer", False, 99.0],
             ["OLD", "2024-01-02", "P", 1000.0, "1", "director", False]]          # old 7-field rows: skipped
        p = md.purchase_prices(t)
        self.assertEqual(list(p), [("ABC", D(2024, 1, 2))])
        self.assertAlmostEqual(p[("ABC", D(2024, 1, 2))], 4000.0 / (100 + 100))


class Study(unittest.TestCase):
    def test_a_planted_mid_cap_edge_is_found_and_delisted_firms_are_counted(self):
        series, splits, fx_, ev = {}, {}, {}, {}
        for k in range(60):
            sym = "S%02d" % k
            b = daily(1600, seed=k)
            # 20 mid caps (about $50 x 100 million shares = $5 billion) that rise after each purchase
            shares = 1e8 if k < 20 else 1e9 if k < 40 else 1.5e7
            fx_[sym] = facts(shares)
            for m in range(150 + 3 * k, 1450, 70):     # staggered dates: one purchase every 70 sessions
                if k < 20:                              # a 5 % rise over 20 sessions that lasts 60, then fades
                    b["c"] = b["c"][:m + 1] + [x * (1 + 0.05 * min(1.0, (j + 1) / 20.0)) if j < 60 else x
                                               for j, x in enumerate(b["c"][m + 1:])]
                ev[(sym, b["d"][m])] = {"any_purchase"}
            b["o"] = list(b["c"])
            series[sym], splits[sym] = b, []
        # a delisted mid cap: no prices, sized by the Form 4 price
        fx_["GONE"] = facts(1e8)
        ev[("GONE", D(2019, 6, 3))] = {"any_purchase"}
        prices = {("GONE", D(2019, 6, 3)): 40.0}
        mdy = daily(1600, seed=999)
        doc = md.study(series, splits, fx_, ev, prices, mdy)
        mid = doc["signals"]["any_purchase"]["mid"]
        self.assertGreater(mid["by_h"]["60"]["mean"], 2.0)
        self.assertGreater(mid["by_h"]["60"]["t"], 3)
        self.assertEqual(mid["no_prices"], 1)
        self.assertLess(mid["by_h"]["60"]["pessimistic"], mid["by_h"]["60"]["event_mean"])
        self.assertIn("vs_mdy", mid["by_h"]["60"])
        self.assertLess(abs(doc["signals"]["any_purchase"]["large"]["by_h"]["60"]["mean"]),
                        mid["by_h"]["60"]["mean"])
        text = "\n".join(md.report(doc))
        self.assertIn("== any_purchase", text)
        self.assertIn("pessimistic", text)


if __name__ == "__main__":
    unittest.main()
