"""odds.py: odds of a move, ranges, touches, signals and the forecast record (no network)."""

import datetime
import json
import math
import os
import random
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _load import load, plain  # noqa: E402

od = load("trader-timemachine", "odds")


def walk(n=1500, drift=0.0003, vol=0.02, seed=1, start="2020-01-01", weekdays=False):
    rnd = random.Random(seed)
    d = datetime.date.fromisoformat(start)
    c = 100.0
    rows = []
    while len(rows) < n:
        if not (weekdays and d.weekday() >= 5):
            o = c
            c = c * math.exp(drift + vol * rnd.gauss(0, 1))
            rows.append((d.isoformat(), o, max(o, c) * 1.005, min(o, c) * 0.995, c))
        d += datetime.timedelta(days=1)
    return rows


def fake_fetch(sym, rng="10y"):
    if sym == "MXN=X":
        return walk(2500, drift=0, vol=0.005, seed=7, weekdays=True, start="2017-01-02")
    return walk(2500, seed=sum(map(ord, sym)), weekdays=not sym.endswith("-USD"), start="2017-01-02")


class Basics(unittest.TestCase):
    def test_wilson(self):
        lo, hi = od.wilson(50, 100)
        self.assertLess(lo, 0.5)
        self.assertGreater(hi, 0.5)
        self.assertEqual(od.wilson(0, 0), (None, None))

    def test_ahead_index(self):
        dates = ["2026-01-01", "2026-01-02", "2026-01-05", "2026-01-09"]
        self.assertEqual(od.ahead_index(dates, 3), [2, 2, 3, None])

    def test_volatility_does_not_look_ahead(self):
        rows = walk(400)
        a = od.ewma_vol([r[4] for r in rows])
        changed = [r[4] for r in rows[:300]] + [r[4] * 3 for r in rows[300:]]
        b = od.ewma_vol(changed)
        self.assertEqual(a[:300], b[:300])

    def test_up_odds_of_a_rising_line(self):
        closes = [100 * 1.001 ** i for i in range(800)]
        dates = [(datetime.date(2020, 1, 1) + datetime.timedelta(days=i)).isoformat() for i in range(800)]
        u = od.up_odds(closes, od.ahead_index(dates, 30), 799, 30)
        self.assertEqual(u["p_up"], 100.0)
        self.assertEqual(u["n_eff"], 25)

    def test_range_covers_about_eight_in_ten(self):
        rows = walk(2500, vol=0.03)
        closes = [r[4] for r in rows]
        r = od.range_odds(closes, od.ahead_index([x[0] for x in rows], 30), od.ewma_vol(closes), 30)
        self.assertGreater(r["oos_inside_pct"], 65)
        self.assertLess(r["oos_inside_pct"], 95)
        self.assertLess(r["lo_price"], closes[-1])
        self.assertGreater(r["hi_price"], closes[-1])

    def test_touch(self):
        base = [("2026-01-%02d" % (i + 1), 100, 101, 99, 100) for i in range(5)]
        up = base[:1] + [("2026-01-02", 100, 111, 99, 105)] + base[2:]
        t = od.touch_odds(up + [("2026-06-01", 100, 100, 100, 100)], [10], days=10)
        self.assertGreater(t["10"]["up_pct"], 0)
        self.assertEqual(t["10"]["up_days"], 1)
        both = base[:1] + [("2026-01-02", 100, 111, 89, 100)] + base[2:]
        t = od.touch_odds(both + [("2026-06-01", 100, 100, 100, 100)], [10], days=10)
        self.assertGreater(t["10"]["both_pct"], 0)
        self.assertEqual(t["10"]["up_pct"], 0)

    def test_a_planted_signal_is_found_and_noise_is_not(self):
        rows = walk(3000, vol=0.01, seed=5)
        closes = [r[4] for r in rows]
        dates = [r[0] for r in rows]
        idx = od.ahead_index(dates, 30)
        span = od.span_days(dates)
        noise = [random.Random(i).random() > 0.5 for i in range(len(rows))]
        t = od.signal_test(closes, idx, noise, span, 30)
        self.assertFalse(t["changes"])
        # a signal that knows the next 30 days (look-ahead on purpose) must be found
        leak = [None if j is None else closes[j] > closes[i] for i, j in enumerate(idx)]
        t = od.signal_test(closes, idx, leak, span, 30)
        self.assertTrue(t["changes"])
        self.assertGreater(t["on_pct"], 90)


class Record(unittest.TestCase):
    def test_record_and_score(self):
        doc = {"assets": {"BTC-USD": {"to": "2026-01-01", "close": 100, "range": {"30": {"lo_price": 90, "hi_price": 110}}}}}
        log = od.record([], doc, None)
        log = od.record(log, doc, None)                       # once per price date
        self.assertEqual(len(log), 1)
        series = {"BTC-USD": {"rows": [("2026-01-30", 0, 0, 0, 120), ("2026-01-31", 0, 0, 0, 105)]}}
        self.assertEqual(od.score_log(log, series), {"matured": 1, "inside": 1})
        self.assertEqual(log[0]["outcome"], 105)


class Page(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_main_builds_once_a_day_and_draws_the_page(self):
        calls = []

        def fetch(sym, rng="10y"):
            calls.append(sym)
            return fake_fetch(sym)
        self.assertEqual(od.main(["--site", self.d, "--now", "2026-12-17 03:00"], fetch=fetch, sleep=lambda s: None), 0)
        n = len(calls)
        self.assertEqual(n, len(od.CRYPTO) + 4)               # SPY, GLD, NAFTRAC, MXN once each
        with open(os.path.join(self.d, "odds.json"), encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(doc["built"], "2026-12-16")           # Mexico City day
        self.assertEqual(len(doc["assets"]), 18)
        self.assertEqual(len(doc["log"]), 18)
        od.main(["--site", self.d, "--now", "2026-12-17 05:00"], fetch=fetch, sleep=lambda s: None)
        self.assertEqual(len(calls), n)                       # same day: redrawn, not rebuilt
        with open(os.path.join(self.d, "probabilidades.html"), encoding="utf-8") as fh:
            t = plain(fh.read())
        for text in ("¿Qué tan seguido subió?", "¿Hasta dónde se puede mover?", "¿Qué toca primero",
                     "¿Las señales de hoy cambian algo?", "No es asesoría financiera", "S&amp;P 500 en pesos"):
            self.assertIn(text, t)
        self.assertNotIn("%%", t)
        self.assertNotIn("\u2014", t)
        self.assertNotIn("<script", t)

    def test_rate_limit_is_retried(self):
        waits, tries = [], {"n": 0}

        def fetch(sym, rng="10y"):
            if sym == "BTC-USD" and tries["n"] < 2:
                tries["n"] += 1
                raise od.sp.SourceError("HTTP 429")
            return fake_fetch(sym)
        series, problems = od.load_series(fetch, sleep=waits.append)
        self.assertIn("BTC-USD", series)
        self.assertEqual(problems, [])
        self.assertIn(5, waits)
        self.assertIn(15, waits)

    def test_no_data_keeps_the_previous_page(self):
        def fetch(sym, rng="10y"):
            raise od.sp.SourceError("HTTP 500")
        self.assertEqual(od.main(["--site", self.d, "--now", "2026-12-17 03:00"], fetch=fetch, sleep=lambda s: None), 0)
        self.assertFalse(os.path.exists(os.path.join(self.d, "probabilidades.html")))


if __name__ == "__main__":
    unittest.main()
