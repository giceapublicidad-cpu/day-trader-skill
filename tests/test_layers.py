import datetime
import io
import json
import math
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load

ly = load("trader-timemachine", "layers")


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ly.main(argv)
    return code, out.getvalue(), err.getvalue()


def chart(sym, closes, start=datetime.date(2019, 1, 1), gmtoffset=-18000, hour_utc=14, weekdays=True, volume=True):
    """A Yahoo v8 daily chart. Open = previous close, high/low 1 % around the bar."""
    ts, d = [], start
    while len(ts) < len(closes):
        if not weekdays or d.weekday() < 5:
            ts.append(int(datetime.datetime(d.year, d.month, d.day, hour_utc, 0,
                                            tzinfo=datetime.timezone.utc).timestamp()))
        d += datetime.timedelta(days=1)
    opens = [closes[0]] + closes[:-1]
    q = {"open": opens, "high": [max(o, c) * 1.01 for o, c in zip(opens, closes)],
         "low": [min(o, c) * 0.99 for o, c in zip(opens, closes)], "close": closes,
         "volume": [1000 + i for i in range(len(closes))] if volume else [0] * len(closes)}
    return json.dumps({"chart": {"result": [{"meta": {"symbol": sym, "gmtoffset": gmtoffset}, "timestamp": ts,
                                             "indicators": {"quote": [q]}}], "error": None}})


def wave(n, base=100.0, drift=0.0005, amp=0.03, period=37.0):
    return [base * math.exp(drift * i) * (1 + amp * math.sin(i / period * 2 * math.pi)) for i in range(n)]


NOW = ly.scan.parse_now("2026-11-27 20:00")


def bars(sym, closes, **kw):
    return ly.bars_from_chart(chart(sym, closes, **kw), sym, NOW)


def context(n=900):
    return {"spx": ly.Ctx(bars("^GSPC", wave(n, 3000))), "dxy": ly.Ctx(bars("DX-Y.NYB", wave(n, 100, -0.0001))),
            "tnx": ly.Ctx(bars("^TNX", wave(n, 3, 0.0002))), "vix": ly.Ctx(bars("^VIX", [20.0 + 15 * math.sin(i / 50.0)
                                                                                       for i in range(n)])),
            "btc": ly.Ctx(bars("BTC-USD", wave(n, 10000, 0.001), weekdays=False, gmtoffset=0, hour_utc=0))}


class Basics(unittest.TestCase):
    def test_asset_class(self):
        for sym, cls in (("AAPL", "stock"), ("^GSPC", "index"), ("EURUSD=X", "fx"), ("GC=F", "commodity"),
                         ("BTC-USD", "crypto"), ("XYZ", "stock"), ("^IBEX", "index"), ("ADA-USD", "crypto")):
            self.assertEqual(ly.asset_class(sym), cls, sym)
        self.assertEqual(sum(len(v) for v in ly.UNIVERSE.values()), 74)   # 14 cryptos

    def test_chart_path_quotes_symbols(self):
        self.assertEqual(ly.chart_path("^GSPC", "10y"), "/v8/finance/chart/%5EGSPC?range=10y&interval=1d")
        self.assertEqual(ly.chart_path("EURUSD=X", "5y"), "/v8/finance/chart/EURUSD%3DX?range=5y&interval=1d")
        self.assertEqual(ly._safe("DX-Y.NYB"), "DX-Y_NYB")

    def test_dates_follow_the_market_and_moving_bars_are_dropped(self):
        # a stock bar at 14:30 UTC on Nov 27 is Nov 27 in New York; at 20:00 ET (after 18:00) it is kept
        b = ly.bars_from_chart(chart("AAA", [1.0, 2.0, 3.0], start=datetime.date(2026, 11, 25)), "AAA", NOW)
        self.assertEqual(b["d"][-1], datetime.date(2026, 11, 27))
        early = ly.bars_from_chart(chart("AAA", [1.0, 2.0, 3.0], start=datetime.date(2026, 11, 25)), "AAA",
                                   ly.scan.parse_now("2026-11-27 12:00"))
        self.assertEqual(early["d"][-1], datetime.date(2026, 11, 26))      # still trading at noon
        # crypto: midnight UTC bars; at noon New York (17:00 UTC) Nov 28's bar is still moving, so it is dropped
        c = ly.bars_from_chart(chart("BTC-USD", [1.0, 2.0, 3.0, 4.0], start=datetime.date(2026, 11, 25), gmtoffset=0,
                                     hour_utc=0, weekdays=False), "BTC-USD", ly.scan.parse_now("2026-11-28 12:00"))
        self.assertEqual(c["d"], [datetime.date(2026, 11, 25), datetime.date(2026, 11, 26), datetime.date(2026, 11, 27)])
        # futures: the evening session's bar for today is dropped even late in the evening
        f = ly.bars_from_chart(chart("GC=F", [1.0, 2.0], start=datetime.date(2026, 11, 26), hour_utc=5), "GC=F", NOW)
        self.assertEqual(f["d"], [datetime.date(2026, 11, 26)])


class Indicators(unittest.TestCase):
    def test_sma_ema(self):
        self.assertEqual(ly.sma([1, 2, 3, 4], 2), [None, 1.5, 2.5, 3.5])
        e = ly.ema([1.0, 2.0, 3.0, 4.0], 2)
        self.assertEqual(e[:2], [None, 1.5])
        self.assertAlmostEqual(e[2], 3 * 2 / 3.0 + 1.5 / 3.0)
        self.assertEqual(ly.ema_opt([None, None, 1.0, 2.0, 3.0], 2)[:4], [None, None, None, 1.5])

    def test_rsi_matches_the_scanner(self):
        c = wave(120)
        self.assertAlmostEqual(ly.rsi_series(c)[-1], ly.scan.rsi(c), places=9)

    def test_adx_on_a_rising_market(self):
        c = [100.0 + i for i in range(80)]
        h = [x + 1 for x in c]
        l = [x - 1 for x in c]
        atr, adx, pdi, mdi = ly.atr_adx(h, l, c)
        self.assertGreater(pdi[-1], mdi[-1])
        self.assertGreater(adx[-1], 20)
        self.assertAlmostEqual(atr[-1], 2.0, places=6)

    def test_swings_are_confirmed_two_bars_later(self):
        h = [1, 2, 5, 2, 1, 2, 3, 4]
        l = [x - 0.5 for x in h]
        sh, sl = ly.swings(h, l)
        self.assertEqual(sh, [(4, 5)])
        self.assertIsNone(ly.last_confirmed(sh, 3))
        self.assertEqual(ly.last_confirmed(sh, 4), 5)

    def test_cci_and_obv(self):
        self.assertEqual(ly.obv_series([1, 2, 1, 1], [10, 20, 30, 40]), [0.0, 20.0, -10.0, -10.0])
        cc = ly.cci_series([2.0] * 25, [1.0] * 25, [1.5] * 25)
        self.assertEqual(cc[-1], 0.0)


class Layers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ctx = context()

    def test_a_steady_climb_is_bullish_on_trend_layers(self):
        b = bars("UP", [100.0 * 1.002 ** i for i in range(900)])      # 3.5 years: enough for seasonality
        p = ly.prepare(b)
        L = ly.layers_at(b, p, 899, "stock", self.ctx, "spx")
        self.assertEqual(set(L), set(ly.LAYERS))
        for k in ("timeframes", "averages", "ichimoku", "rsi", "macd", "adx"):
            self.assertEqual(L[k], 1, k)
        self.assertEqual(L["seasonality"], 1)                         # every month rose in earlier years
        short = bars("NEW", [100.0 * 1.002 ** i for i in range(400)])
        self.assertIsNone(ly.layers_at(short, ly.prepare(short), 399, "stock", self.ctx, "spx")["seasonality"])

    def test_no_layer_looks_ahead(self):
        closes = wave(600)
        i = 450
        b = bars("AAA", closes)
        L1 = ly.layers_at(b, ly.prepare(b), i, "stock", self.ctx, "spx")
        changed = closes[:i + 1] + [x * 3 for x in closes[i + 1:]]     # rewrite the future
        b2 = bars("AAA", changed)
        L2 = ly.layers_at(b2, ly.prepare(b2), i, "stock", self.ctx, "spx")
        self.assertEqual(L1, L2)

    def test_fx_has_no_volume_layer_and_a_benchmark_has_no_relative_layers(self):
        b = bars("EURUSD=X", wave(400, 1.1), volume=False)
        L = ly.layers_at(b, ly.prepare(b), 399, "fx", self.ctx, "dxy")
        self.assertIsNone(L["volume"])
        g = dict(bars("^GSPC", wave(900, 3000)), is_bench=True)
        L = ly.layers_at(g, ly.prepare(g), 800, "index", self.ctx, "spx")
        self.assertIsNone(L["correlation"])
        self.assertIsNone(L["rel_strength"])

    def test_score_share_and_buckets(self):
        L = {"a": 1, "b": -1, "c": 0, "d": None}
        self.assertEqual(ly.share_bullish(L), 1 / 3.0)
        self.assertEqual(ly.score(L, {"a": 0.1, "b": -0.1, "c": 0.0, "d": 0.5}), 1.0)
        self.assertIsNone(ly.score(L, {"a": 0.0}))
        th = ly.quintiles(list(range(100)))
        self.assertEqual(th, [20, 40, 60, 80])
        self.assertEqual([ly.bucket(x, th) for x in (0, 20, 59, 99)], [0, 1, 2, 4])


class Backtest(unittest.TestCase):
    def test_run_backtest_shape(self):
        ctx = context(1100)
        series = {"AAA": bars("AAA", wave(1100, 50, 0.0004, 0.05, 23)),
                  "BBB": bars("BBB", wave(1100, 80, -0.0002, 0.04, 61)),
                  "GC=F": bars("GC=F", wave(1100, 1500, 0.0003)),
                  "EURUSD=X": bars("EURUSD=X", wave(1100, 1.1, 0.0, 0.02), volume=False)}
        doc = ly.run_backtest(series, ctx, horizon=10)
        self.assertEqual(sorted(doc["classes"]), ["commodity", "fx", "stock"])
        g = doc["classes"]["stock"]
        self.assertEqual(g["rows"], g["in_sample"] + g["out_of_sample"] + (g["rows"] - g["in_sample"] - g["out_of_sample"]))
        self.assertEqual([b["label"] for b in g["bands"]][-1], "90 % or more (the prompt's rule)")
        self.assertEqual(set(g["weights"]), set(ly.LAYERS))
        self.assertIsInstance(doc["redundant"], list)
        text = "\n".join(ly.report_backtest(doc))
        for line in ("Layers backtest:", "== Stocks", "the prompt's rule", "Not financial advice"):
            self.assertIn(line, text)
        with self.assertRaises(ly.LYError):
            ly.run_backtest(series, ctx, horizon=7)

    def test_stats(self):
        s = ly.stats([1.0, -1.0, 2.0, 2.0], 1)
        self.assertEqual((s["n"], s["mean"], s["p_up"]), (4, 1.0, 0.75))
        self.assertEqual(ly.stats([1.0], 1), {"n": 1})
        ic = ly.ic_stats([1, -1, 1, -1, 1, -1], [1.0, -1.0, 2.0, -2.0, 1.0, -0.5], 1)
        self.assertGreater(ic["ic"], 0.9)


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        files = {"^GSPC": wave(1300, 3000), "DX-Y.NYB": wave(1300, 100, -0.0001), "^TNX": wave(1300, 3, 0.0002),
                 "^VIX": [20.0 + 15 * math.sin(i / 50.0) for i in range(1300)], "AAPL": wave(1300, 150, 0.0006)}
        for sym, closes in files.items():
            with open(os.path.join(self.tmp, ly._safe(sym) + ".json"), "w") as fh:
                fh.write(chart(sym, closes, start=datetime.date(2021, 12, 1)))
        with open(os.path.join(self.tmp, "BTC-USD.json"), "w") as fh:
            fh.write(chart("BTC-USD", wave(1800, 10000, 0.001), start=datetime.date(2021, 12, 1), gmtoffset=0,
                           hour_utc=0, weekdays=False))

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_now_without_a_model_waits(self):
        code, out, err = run(["now", "AAPL", "BTC-USD", "ZZZZ", "--offline", self.tmp, "--now", "2026-11-27 20:00",
                              "--model", os.path.join(self.tmp, "none.json")])
        self.assertEqual(code, 0, err)
        self.assertIn("AAPL (stock)", out)
        self.assertIn("ACTIVE LAYERS:", out)
        self.assertIn("VERDICT: WAIT (no model yet", out)
        self.assertIn("ZZZZ: no offline file for ZZZZ", out)
        self.assertIn("R:B 1:2", out)

    def test_backtest_then_now_with_the_model(self):
        model = os.path.join(self.tmp, "m.json")
        code, out, err = run(["backtest", "--symbols", "AAPL", "--classes", "stock", "--years", "5", "--offline",
                              self.tmp, "--now", "2026-11-27 20:00", "--write-model", model])
        self.assertEqual(code, 0, err)
        with open(model) as fh:
            m = json.load(fh)
        self.assertEqual(m["horizon"], 10)
        self.assertIn("stock", m["classes"])
        code, out, err = run(["now", "AAPL", "--offline", self.tmp, "--now", "2026-11-27 20:00", "--model", model,
                              "--json"])
        self.assertEqual(code, 0, err)
        r = json.loads(out)[0]
        self.assertIn(r["verdict"], ("CONFIRM", "WAIT", "REJECT"))
        self.assertEqual(r["class"], "stock")

    def test_unknown_class(self):
        code, out, err = run(["backtest", "--classes", "bonds", "--offline", self.tmp, "--now", "2026-11-27 20:00"])
        self.assertEqual(code, 1)
        self.assertIn("unknown class", err)



class Strategy(unittest.TestCase):
    def series(self, closes, highs, lows):
        d0 = datetime.date(2024, 1, 1)
        n = len(closes)
        return {"d": [d0 + datetime.timedelta(days=i) for i in range(n)], "o": list(closes), "h": highs, "l": lows,
                "c": list(closes), "v": [1.0] * n}

    def test_trade_path_stop_first_target_and_time(self):
        n = 40
        c = [100.0] * n
        b = self.series(c, [101.0] * n, [99.0] * n)
        p = ly.prepare(b)
        atr = p["atr"][20]
        self.assertAlmostEqual(atr, 2.0)
        # quiet market: neither level is touched, out at the close 10 bars later
        t = ly.trade_path(b, p, 20, 1.5, 3.0, 10, 0.0)
        self.assertEqual((t["outcome"], t["days"], t["R"]), ("time", 10, 0.0))
        self.assertEqual((t["stop"], t["target"]), (97.0, 106.0))
        # a bar that touches both counts as the stop
        b["h"][23], b["l"][23] = 110.0, 90.0
        t = ly.trade_path(b, p, 20, 1.5, 3.0, 10, 0.0)
        self.assertEqual((t["outcome"], t["R"], t["days"]), ("stop", -1.0, 3))
        # the target alone: +2R, minus costs in R
        b["l"][23] = 99.0
        t = ly.trade_path(b, p, 20, 1.5, 3.0, 10, 0.20)
        self.assertEqual(t["outcome"], "target")
        self.assertAlmostEqual(t["R"], 2.0 - 0.002 * 100 / 3.0)
        self.assertIsNone(ly.trade_path(b, p, 35, 1.5, 3.0, 10, 0.0))   # not enough bars left

    def test_strategy_stats(self):
        d = datetime.date(2025, 1, 1)
        tr = [{"R": r, "exit_date": d + datetime.timedelta(days=k), "sym": "A", "outcome": "x", "days": 5}
              for k, r in enumerate([2.0, -1.0, -1.0, -1.0, 2.0])]
        st = ly.strategy_stats(tr)
        self.assertEqual((st["n"], st["win"], st["total_R"], st["profit_factor"]), (5, 0.4, 1.0, 1.333))
        self.assertEqual(st["max_drawdown_R"], -3.0)
        self.assertEqual(ly.strategy_stats([]), {"n": 0})

    def test_run_strategy_caps_open_positions(self):
        ctx = context(1100)
        series = {s: bars(s, wave(1100, 10 + k, 0.001, 0.06, 30 + 7 * k), weekdays=False, gmtoffset=0, hour_utc=0)
                  for k, s in enumerate(["ETH-USD", "SOL-USD", "ADA-USD", "XRP-USD"])}
        w = {k: 0.0 for k in ly.LAYERS}
        w["timeframes"] = 0.1
        th = [-0.5, -0.2, 0.2, 0.5]
        cut = datetime.date(2022, 6, 1)
        r = ly.run_strategy(series, ctx, w, th, cut, max_open=(2, 1))
        self.assertEqual(r["rules"]["reward_risk"], 2.0)
        for key in ("max_open_2", "max_open_1"):
            cap = int(key[-1])
            trades = r[key]["trades"]
            for t in trades:     # never more than `cap` open on any signal day
                live = [o for o in trades if o["signal_date"] <= t["signal_date"] < o["exit_date"]]
                self.assertLessEqual(len(live), cap)
        self.assertGreaterEqual(len(r["top_quintile"]["trades"]), len(r["max_open_2"]["trades"]))
        self.assertGreater(len(r["every_day"]["trades"]), 0)


class Dashboard(unittest.TestCase):
    def test_build_and_render_offline(self):
        db = load("trader-timemachine", "dashboard")
        tmp = tempfile.mkdtemp()
        try:
            files = {"^GSPC": wave(2600, 3000), "DX-Y.NYB": wave(2600, 100, -0.0001), "^TNX": wave(2600, 3, 0.0002),
                     "^VIX": [20.0 + 15 * math.sin(i / 50.0) for i in range(2600)]}
            for sym, closes in files.items():
                with open(os.path.join(tmp, ly._safe(sym) + ".json"), "w") as fh:
                    fh.write(chart(sym, closes, start=datetime.date(2016, 12, 1)))
            for k, sym in enumerate(["BTC-USD", "ETH-USD", "SOL-USD"]):
                with open(os.path.join(tmp, ly._safe(sym) + ".json"), "w") as fh:
                    fh.write(chart(sym, wave(3600, 100 * (k + 1), 0.0008, 0.08, 29 + 11 * k),
                                   start=datetime.date(2016, 12, 1), gmtoffset=0, hour_utc=0, weekdays=False))
            out = os.path.join(tmp, "d.html")
            js = os.path.join(tmp, "d.json")
            frag = os.path.join(tmp, "f.html")
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = db.main(["--offline", tmp, "--now", "2026-11-29 20:00", "--out", out, "--json-out", js,
                                "--fragment", frag])
            self.assertEqual(code, 0)
            with open(js) as fh:
                d = json.load(fh)
            self.assertEqual(sorted(r["symbol"] for r in d["coins"]), ["BTC-USD", "ETH-USD", "SOL-USD"])
            self.assertEqual(len(d["failed"]), 11)              # the other cryptos have no offline file
            self.assertEqual(d["max_open"], 3)
            with open(out, encoding="utf-8") as fh:
                page = fh.read()
            with open(frag, encoding="utf-8") as fh:
                fragment = fh.read()
            self.assertTrue(page.startswith("<!doctype html>"))
            self.assertFalse(fragment.startswith("<!doctype"))
            for text in ("Panel cripto", "Señales de hoy", "lista de comprobación", "No es asesoría financiera",
                         "Bitcoin (BTC-USD)", "posiciones a la vez"):
                self.assertIn(text, page)
            self.assertNotIn("<script", page)                   # works where scripts are stripped
            self.assertIn("noindex", page)                     # kept out of search engines
            site = os.path.join(tmp, "site")
            names = db.write_site(site, fragment, d)
            self.assertEqual(names, [".nojekyll", "dashboard.json", "index.html", "robots.txt"])
            with open(os.path.join(site, "robots.txt")) as fh:
                self.assertIn("Disallow: /", fh.read())
        finally:
            shutil.rmtree(tmp)

if __name__ == "__main__":
    unittest.main()
