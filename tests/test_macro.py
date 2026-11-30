import datetime
import unittest

from _load import load

mc = load("trader-timemachine", "macro")
D = datetime.date


class Parse(unittest.TestCase):
    def test_epu(self):
        raw = b"day,month,year,daily_policy_index\n1,1,1985,103.83\n2,1,1985,296.43\nx,1,1985,1\n"
        self.assertEqual(mc.parse_epu(raw), {D(1985, 1, 1): 103.83, D(1985, 1, 2): 296.43})

    def test_gdelt_volume_is_a_share_of_all_articles(self):
        raw = ("﻿Date,Series,Value\n2017-01-01,Article Count,264\n2017-01-01,Total Monitored Articles,427906\n"
               "2017-01-02,Article Count,10\n2017-01-02,Total Monitored Articles,0\n").encode("utf-8")
        self.assertEqual(mc.parse_gdelt(raw, "timelinevolraw"), {D(2017, 1, 1): 264 / 427906.0})
        tone = b"Date,Series,Value\n2017-01-01,Average Tone,-1.5\n"
        self.assertEqual(mc.parse_gdelt(tone, "timelinetone"), {D(2017, 1, 1): -1.5})

    def test_gdelt_waits_when_asked_to_slow_down(self):
        calls = []
        old_get, old_sleep = mc._get, mc.time.sleep

        def fake(url, timeout=0):
            calls.append(url)
            return b"Please limit requests" if len(calls) < 2 else b"Date,Series,Value\n"
        mc._get, mc.time.sleep = fake, lambda s: None
        try:
            self.assertEqual(mc.gdelt("tariffs", "timelinevolraw", D(2017, 1, 1), D(2017, 2, 1)),
                             b"Date,Series,Value\n")
            self.assertEqual(len(calls), 2)
            dropped = []

            def drop(url, timeout=0):
                dropped.append(url)
                if len(dropped) < 2:
                    raise ConnectionResetError(104, "Connection reset by peer")
                return b"Date,Series,Value\n"
            mc._get = drop
            self.assertEqual(mc.gdelt("tariffs", "timelinevolraw", D(2017, 1, 1), D(2017, 2, 1)),
                             b"Date,Series,Value\n")
            mc._get = lambda url, timeout=0: b"Please limit"
            with self.assertRaises(mc.MCError):
                mc.gdelt("war", "timelinevolraw", D(2017, 1, 1), D(2017, 2, 1))
        finally:
            mc._get, mc.time.sleep = old_get, old_sleep


class States(unittest.TestCase):
    def test_one_day_lag(self):
        ix = mc.Daily({D(2020, 1, 1): 1.0, D(2020, 1, 2): 2.0, D(2020, 1, 3): 3.0})
        self.assertEqual(ix.window(D(2020, 1, 3), 5), [1.0, 2.0])         # the 3rd's own value is not known yet
        self.assertIsNone(ix.window(D(2020, 1, 1), 5))

    def test_spike_and_percentile(self):
        days = [D(2020, 1, 1) + datetime.timedelta(days=k) for k in range(1200)]
        vals = {d: 100.0 for d in days}
        for d in days[-7:]:
            vals[d] = 300.0
        ix = mc.Daily(vals)
        after = days[-1] + datetime.timedelta(days=1)
        self.assertTrue(mc.rolling_stat_state(ix, after, 7, 365, ratio=2.0))
        self.assertFalse(mc.rolling_stat_state(ix, days[-30], 7, 365, ratio=2.0))
        self.assertTrue(mc.rolling_stat_state(ix, after, 30, 3 * 365, pct=0.9))
        self.assertIsNone(mc.rolling_stat_state(ix, days[10], 7, 365, ratio=2.0))   # not enough history

    def test_curve_and_unknown_states(self):
        cx = mc.cx

        def series(vals):
            ds, d = [], D(2015, 1, 5)
            while len(ds) < len(vals):
                if d.weekday() < 5:
                    ds.append(d)
                d += datetime.timedelta(days=1)
            return cx.Series({"d": ds, "c": vals, "o": vals})
        n = 400
        tnx = series([4.0] * (n - 1) + [4.5])
        irx = series([5.0] * (n - 1) + [4.2])                              # inverted for a year, then not
        S = {"spy": series([100.0] * n), "tnx": tnx, "irx": irx}
        st = mc.macro_states({}, S, tnx.d[-1])
        self.assertFalse(st["curve_inverted"])
        self.assertTrue(st["curve_uninverting"])
        self.assertIsNone(st["epu_high"])                                  # no data: unknown, not False
        self.assertTrue(mc.macro_states({}, S, tnx.d[-2])["curve_inverted"])


class Geo(unittest.TestCase):
    def test_geo_test_splits_months(self):
        months = []
        for k in range(12):
            d = D(2020, 1, 31) + datetime.timedelta(days=30 * k)
            sign = 1 if k % 3 == 0 else -1
            pairs = [(float(j), sign * float(j) + (j % 3)) for j in range(40)]
            months.append((d, pairs))
        res = mc.geo_test(months, lambda d: months.index(next(m for m in months if m[0] == d)) % 3 == 0)
        self.assertEqual((res["high_months"], res["other_months"]), (4, 8))
        self.assertGreater(res["ic_high"], 0.9)
        self.assertLess(res["ic_other"], -0.9)


if __name__ == "__main__":
    unittest.main()
