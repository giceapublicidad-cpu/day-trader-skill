import random
import unittest

from _load import load

tr = load("trader-timemachine", "trend")


def months(n, start=2008):
    return [(start + i // 12, i % 12 + 1) for i in range(n)]


def walk(seed, n, mean=0.0, sd=0.04, trend=0.0):
    """Prices; with `trend`, the drift changes sign every 18 months."""
    r, p, out = random.Random(seed), 100.0, {}
    for i, k in enumerate(months(n)):
        p *= 1 + r.gauss(mean + (trend if (i // 18 + seed) % 2 else -trend), sd)
        out[k] = p
    return out


def world(n=216, trend=0.0, sd=0.04):
    usd = {a: walk(i + 1, n, 0.002, sd, trend) for i, a in enumerate(tr.ASSETS)}
    usd["SPY"] = walk(99, n, 0.006, 0.04)
    ks = months(n + 1)
    return usd, {k: 18.0 for k in ks}, {k: 0.004 for k in ks}, {k: 0.002 for k in ks}


class Trend(unittest.TestCase):
    def test_twenty_eight_different_markets(self):
        self.assertEqual((len(tr.ASSETS), len(set(tr.ASSETS))), (28, 28))

    def test_weights_by_hand(self):
        ks = months(30)
        up = {k: 100 * 1.01 ** i * (1.001 if i % 2 else 1) for i, k in enumerate(ks)}
        down = {k: 100 * 0.99 ** i * (1.001 if i % 2 else 1) for i, k in enumerate(ks)}
        usd = {"A": up, "B": down}
        w = tr.decider(usd, {a: tr.bl.returns(v) for a, v in usd.items()})(ks[20])
        self.assertNotIn("B", w)
        self.assertAlmostEqual(w["A"] + w["CETES"], 1.0)
        self.assertTrue(0.45 < w["A"] < 0.55)                 # half of the risk, all three horizons up

    def test_never_leveraged_never_short_and_no_look_ahead(self):
        usd, fx, _, _ = world()
        ks = months(216)
        rets = {a: tr.bl.returns(v) for a, v in usd.items()}
        cut = {a: {k: v for k, v in p.items() if k <= ks[101]} for a, p in usd.items()}      # one month more, to score it
        for k, v in cut.items():
            v[ks[101]] *= 3                                                              # and that month is changed
        full, part = tr.decider(usd, rets), tr.decider(cut, {a: tr.bl.returns(v) for a, v in cut.items()})
        self.assertEqual(full(ks[100]), part(ks[100]))
        for k in ks[20:200:10]:
            w = full(k)
            self.assertTrue(all(x >= -1e-12 for x in w.values()))
            self.assertAlmostEqual(sum(w.values()), 1.0)

    def test_planted_trends_pass_and_random_walks_do_not(self):
        self.assertTrue(tr.study(*world(trend=0.04, sd=0.02))["passed"])
        doc = tr.study(*world())
        self.assertFalse(doc["passed"])
        self.assertIn("NO PASA", tr.markdown(doc))

    def test_missing_rates_keep_the_last_one(self):
        out = tr.monthly_rate({(2020, 1): 1.2, (2020, 4): 2.4}, months(6, 2020))
        self.assertEqual([round(out[k] * 1200, 6) for k in months(7, 2020)[1:]], [1.2, 1.2, 1.2, 2.4, 2.4, 2.4])

    def test_yardstick_against_itself_is_zero(self):
        usd, _, cetes, _ = world()
        spy = tr.bl.returns(usd["SPY"])
        x = tr.against(spy, spy, cetes, sorted(spy))
        self.assertAlmostEqual(x["diff_pct"], 0.0)
        self.assertFalse(x["passed"])


if __name__ == "__main__":
    unittest.main()
