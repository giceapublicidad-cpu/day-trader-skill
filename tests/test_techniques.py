import datetime
import math
import random
import unittest

from _load import load

tq = load("trader-timemachine", "techniques")


def daily(closes, start=datetime.date(2016, 1, 4), vol=1e6):
    d, ds = start, []
    while len(ds) < len(closes):
        if d.weekday() < 5:
            ds.append(d)
        d += datetime.timedelta(days=1)
    opens = [closes[0]] + closes[:-1]
    return {"d": ds, "o": opens, "h": [max(o, c) * 1.005 for o, c in zip(opens, closes)],
            "l": [min(o, c) * 0.995 for o, c in zip(opens, closes)], "c": list(closes), "v": [vol] * len(closes)}


def walk(n, seed, drift=0.0003, sd=0.015, start=50.0):
    rnd = random.Random(seed)
    c, x = [], start
    for _ in range(n):
        x *= math.exp(drift + rnd.gauss(0, sd))
        c.append(x)
    return c


class Indicators(unittest.TestCase):
    def test_rolling_max_min_std(self):
        x = [3, 1, 4, 1, 5, 9, 2, 6]
        self.assertEqual(tq.rolling_max(x, 3), [None, None, 4, 4, 5, 9, 9, 9])
        self.assertEqual(tq.rolling_min(x, 3), [None, None, 1, 1, 1, 1, 2, 2])
        sd = tq.rolling_std([2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0], 8)
        self.assertAlmostEqual(sd[-1], 2.0)

    def test_psar_follows_the_trend(self):
        up = [100 + i for i in range(30)]
        tr = tq.psar([x + 1 for x in up], [x - 1 for x in up])
        self.assertEqual(tr[-1], 1)
        dn = [100 - i for i in range(30)]
        tr = tq.psar([x + 1 for x in dn], [x - 1 for x in dn])
        self.assertEqual(tr[-1], -1)


class Signals(unittest.TestCase):
    def test_every_signal_has_a_direction_and_none_crash(self):
        b = daily(walk(700, 3))
        I = tq.indicators(b)
        names = set()
        for i in range(tq.START, 690):
            S = tq.signals_at(b, I, i)
            names |= set(S)
        self.assertEqual(names, set(tq.DIRECTION))
        self.assertGreaterEqual(len(tq.NAMES), 45)

    def test_golden_cross_fires_once_on_a_turn(self):
        # down for a year, then up: the 50-day average crosses the 200-day once
        c = [100.0 * 0.999 ** i for i in range(400)] + [100.0 * 0.999 ** 400 * 1.004 ** i for i in range(400)]
        b = daily(c)
        I = tq.indicators(b)
        hits = [i for i in range(tq.START, len(c)) if tq.signals_at(b, I, i)["golden_cross"]]
        self.assertEqual(len(hits), 1)
        i = hits[0]
        self.assertTrue(I["s50"][i] > I["s200"][i] and I["s50"][i - 1] <= I["s200"][i - 1])
        self.assertFalse(any(tq.signals_at(b, I, k)["death_cross"] for k in range(i, len(c))))

    def test_a_frozen_quote_does_not_break_the_indicators(self):
        c = walk(400, 5)
        for i in range(200, 220):
            c[i] = c[199]
        b = daily(c)
        for i in range(200, 220):
            b["h"][i] = b["l"][i] = b["o"][i] = c[199]
        I = tq.indicators(b)
        self.assertEqual(I["stk"][218], 50.0)
        self.assertIsNotNone(I["std"][-1])

    def test_new_52w_high_and_three_up_days(self):
        c = [100.0 * 1.001 ** i for i in range(400)]
        c[350] *= 1.03                                  # a jump closes above every high of the past year
        b = daily(c)
        I = tq.indicators(b)
        S = tq.signals_at(b, I, 350)
        self.assertTrue(S["new_52w_high"])
        self.assertTrue(S["three_up_days"])
        self.assertFalse(S["new_52w_low"])


class Verdict(unittest.TestCase):
    def test_rules(self):
        ok = {"mean": 0.5, "t": 3.5, "dates": 500}
        halves = [{"mean": 0.4}, {"mean": 0.6}]
        self.assertEqual(tq.verdict(1, ok, halves, [0.5] * 8 + [-0.1] * 2), "WORKS")
        self.assertEqual(tq.verdict(-1, ok, halves, [0.5] * 10), "REVERSED")     # a SELL that went up
        self.assertEqual(tq.verdict(1, ok, [{"mean": 0.4}, {"mean": -0.2}], [0.5] * 10), "WEAK")
        self.assertEqual(tq.verdict(1, {"mean": 0.5, "t": 2.4, "dates": 500}, halves, [0.5] * 10), "WEAK")
        self.assertEqual(tq.verdict(1, {"mean": 0.1, "t": 0.5, "dates": 500}, halves, [0.5] * 10), "NO EDGE")
        self.assertEqual(tq.verdict(1, {"mean": 0.1, "t": 5, "dates": 10}, halves, [0.5] * 10), "too few")


class Run(unittest.TestCase):
    def test_market_moves_give_no_credit_and_a_planted_edge_is_found(self):
        # 30 random stocks; in 10 of them a 3-day losing streak is followed by a strong bounce
        series = {}
        for k in range(30):
            c = walk(900, k, 0.0004, 0.012)
            if k < 10:
                for i in range(3, len(c) - 6):
                    if c[i] < c[i - 1] < c[i - 2] < c[i - 3]:
                        for j in range(i + 1, i + 6):
                            c[j] *= 1.01 ** (j - i)
            series["S%02d" % k] = daily(c)
        doc = tq.run(series, horizon=5)
        self.assertEqual(doc["stocks"], 30)
        r = doc["signals"]["three_down_days"]
        self.assertGreater(r["by_h"]["5"]["mean"], 0.5)
        self.assertGreater(r["by_h"]["5"]["t"], 3)
        text = "\n".join(tq.report(doc))
        self.assertIn("three_down_days", text)
        self.assertIn("survivorship bias", text)
        with self.assertRaises(tq.TQError):
            tq.run(series, horizon=7)
        with self.assertRaises(tq.TQError):
            tq.run({"A": daily(walk(900, 1))}, horizon=5)


if __name__ == "__main__":
    unittest.main()
