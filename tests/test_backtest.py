import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, FIX

bt = load("trader-timemachine", "backtest")
TSLA_DIR = os.path.join(FIX, "trader-timemachine")   # TSLA-60d5m.json.gz: 60 days of TSLA 5-minute bars


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = bt.main(argv)
    return code, out.getvalue(), err.getvalue()


def daily_chart(sym, closes, start=datetime.date(2024, 1, 2)):
    """A Yahoo v8 daily chart: one bar a weekday at 9:30 New York (14:30 UTC), open = previous close."""
    ts, d = [], start
    while len(ts) < len(closes):
        if d.weekday() < 5:
            ts.append(int(datetime.datetime(d.year, d.month, d.day, 14, 30,
                                            tzinfo=datetime.timezone.utc).timestamp()))
        d += datetime.timedelta(days=1)
    opens = [closes[0]] + closes[:-1]
    q = {"open": opens, "high": [max(o, c) + 0.5 for o, c in zip(opens, closes)],
         "low": [min(o, c) - 0.5 for o, c in zip(opens, closes)], "close": closes, "volume": [1000000] * len(closes)}
    return json.dumps({"chart": {"result": [{"meta": {"symbol": sym}, "timestamp": ts,
                                             "indicators": {"quote": [q]}}], "error": None}})


NOW = bt.scan.parse_now("2026-11-27 18:00")


class Stats(unittest.TestCase):
    def test_summary(self):
        s = bt.summary([1.0, -1.0, 2.0, 2.0])
        self.assertEqual((s["n"], s["mean"], s["median"], s["win"]), (4, 1.0, 1.5, 0.75))
        self.assertEqual(s["win_ci95"], bt.tm.wilson(3, 4))
        lo, hi = s["mean_ci95"]
        self.assertTrue(lo < 1.0 < hi)
        self.assertEqual(bt.summary([]), {"n": 0})
        self.assertIsNone(bt.summary([0.5])["mean_ci95"])

    def test_judge_needs_both_parts(self):
        good = {"n": 100, "mean_ci95": (0.5, 1.5)}
        flat = {"n": 100, "mean_ci95": (-0.5, 0.5)}
        bad = {"n": 100, "mean_ci95": (-1.5, -0.5)}
        few = {"n": 10, "mean_ci95": (5.0, 6.0)}
        self.assertEqual(bt.judge(good, good), "edge")
        self.assertEqual(bt.judge(good, flat), "only earlier")
        self.assertEqual(bt.judge(flat, good), "only recent")
        self.assertEqual(bt.judge(flat, flat), "no proven edge")
        self.assertEqual(bt.judge(flat, bad), "worse")
        self.assertEqual(bt.judge(good, few), "too few trades")
        # against a baseline: +1 % beats nothing when buying any day made +2 %
        self.assertEqual(bt.judge(good, good, 2.0, 2.0), "worse")

    def test_split_date_is_the_start_of_the_last_third(self):
        ds = [datetime.date(2026, 1, 1) + datetime.timedelta(days=i) for i in range(9)]
        self.assertEqual(bt.split_date(ds), ds[6])
        self.assertIsNone(bt.split_date([]))


class Daily(unittest.TestCase):
    def test_a_steady_climb_fires_breakouts_once_per_holding_period(self):
        closes = [100.0 + i for i in range(200)]          # a new 20-day closing high every day
        bars = bt.daily_bars(daily_chart("UP", closes), "UP", NOW)
        self.assertEqual(len(bars), 200)
        market = bt.market_by_date(bars)
        tr, base = bt.daily_trades(bars, market, (5, 10), 0.10)
        brk = tr["breakout_20d"][10]
        # one trade at a time: entries every 11 sessions (signal, then 10 sessions held)
        self.assertEqual(len(brk), len(range(bt.WINDOW - 1, 200 - 10)[::11]))
        first = brk[0]
        i = bt.WINDOW - 1
        self.assertAlmostEqual(first["ret"], (closes[i + 10] / closes[i] - 1) * 100 - 0.10)   # open = prior close
        self.assertEqual(first["rs20"], 0.0)               # the stock is its own benchmark here
        self.assertEqual(first["trend"], "up")
        self.assertEqual(len(base[5]), 200 - bt.WINDOW - 4)
        self.assertEqual(tr["oversold"][10], [])

    def test_run_daily_end_to_end(self):
        up = [100.0 + i * 0.5 for i in range(300)]
        zig = [100.0 + (5 if i % 7 < 3 else -5) + i * 0.1 for i in range(300)]
        doc = bt.run_daily({"UP": daily_chart("UP", up), "ZIG": daily_chart("ZIG", zig)},
                           daily_chart("SPY", up), NOW, horizon=10, cost_pct=0.10)
        self.assertEqual(doc["symbols"], 2)
        self.assertEqual(doc["horizon"], 10)
        self.assertEqual([r["setup"] for r in doc["setups"]], [k for k, _ in bt.scan.SETUPS])
        self.assertIn(doc["setups"][0]["verdict"], ("edge", "only earlier", "only recent", "no proven edge",
                                                    "worse", "too few trades"))
        self.assertGreater(doc["baseline"]["n"], 0)
        text = "\n".join(bt.report_daily(doc))
        for line in ("Daily setups backtest: 2 stocks", "Baseline, buying every day", "first 2/3",
                     "survivorship bias", "Not financial advice"):
            self.assertIn(line, text)

    def test_bad_horizon_and_short_history(self):
        with self.assertRaises(bt.BTError):
            bt.run_daily({}, daily_chart("SPY", [100.0] * 300), NOW, horizon=7)
        with self.assertRaises(bt.BTError):
            bt.run_daily({"A": daily_chart("A", [100.0] * 300)}, daily_chart("SPY", [100.0] * 50), NOW)
        doc = bt.run_daily({"A": daily_chart("A", [100.0] * 300), "B": daily_chart("B", [100.0] * 40)},
                           daily_chart("SPY", [100.0] * 300), NOW)
        self.assertIn("B", doc["skipped"])


class Orb(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = bt.run_orb({"TSLA": bt.fetch("TSLA", "60d", "5m", offline=TSLA_DIR)},
                             bt.scan.parse_now("2026-10-19 16:30"))

    def test_tsla_60_days(self):
        d = self.doc
        self.assertEqual((d["symbols"], d["sessions"]), (1, 59))
        allf = d["filters"][0]
        self.assertEqual(allf["filter"], "all")
        # the Time Machine's own history replay of the same rule found 33 trades (13 target, 15 stop, 5 neither)
        # up to 4:00 PM; here entries stop at 3:30 and exits at 3:55, so the count is close but not equal
        self.assertTrue(28 <= allf["all"]["n"] <= 33, allf["all"]["n"])
        self.assertEqual(allf["target"] + allf["stop"] + allf["close"], allf["all"]["n"])
        self.assertEqual(d["filters"][2]["filter"], "vwap")
        self.assertLessEqual(d["filters"][1]["all"].get("n", 0), allf["all"]["n"])

    def test_costs_lower_every_trade(self):
        free = bt.run_orb({"TSLA": bt.fetch("TSLA", "60d", "5m", offline=TSLA_DIR)},
                          bt.scan.parse_now("2026-10-19 16:30"), cost=0.0)
        self.assertLess(self.doc["filters"][0]["all"]["mean"], free["filters"][0]["all"]["mean"])

    def test_the_report(self):
        text = "\n".join(bt.report_orb(self.doc))
        for line in ("Opening-range breakout backtest: 1 stocks, 59 sessions", "every breakout",
                     "breakout bar volume >= 1.5x", "in BOTH parts", "Not financial advice"):
            self.assertIn(line, text)


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_orb_offline_with_write(self):
        out = os.path.join(self.tmp, "bt.json")
        code, text, err = run(["orb", "--symbols", "TSLA,ZZZZ", "--offline", TSLA_DIR, "--now", "2026-10-19 16:30",
                               "--write", out])
        self.assertEqual(code, 0, err)
        self.assertIn("every breakout", text)
        self.assertIn("No data for 1 symbol(s): ZZZZ.", text)
        with open(out) as fh:
            self.assertEqual(json.load(fh)["mode"], "orb")

    def test_daily_offline(self):
        for sym, closes in (("SPY", [100.0 + i * 0.3 for i in range(300)]),
                            ("AAA", [100.0 + i * 0.5 for i in range(300)])):
            with open(os.path.join(self.tmp, "%s-5y1d.json" % sym), "w") as fh:
                fh.write(daily_chart(sym, closes))
        code, text, err = run(["daily", "--symbols", "AAA", "--offline", self.tmp, "--now", "2026-11-27 18:00",
                               "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(text)["symbols"], 1)

    def test_errors_are_one_plain_line(self):
        code, text, err = run(["daily", "--symbols", "AAA", "--offline", self.tmp, "--now", "2026-11-27 18:00"])
        self.assertEqual(code, 1)
        self.assertTrue(err.strip().splitlines()[-1].startswith("backtest.py: could not get SPY"), err)

    def test_default_list(self):
        self.assertGreaterEqual(len(bt.DEFAULT_SYMBOLS), 100)
        self.assertEqual(len(set(bt.DEFAULT_SYMBOLS)), len(bt.DEFAULT_SYMBOLS))
        self.assertNotIn("SPY", bt.DEFAULT_SYMBOLS)


if __name__ == "__main__":
    unittest.main()
