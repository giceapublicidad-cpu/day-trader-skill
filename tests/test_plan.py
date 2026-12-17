"""Savings plan with inflation and contributions (plan_panel.py)."""

import datetime
import json
import os
import shutil
import tempfile
import unittest

from _load import load, plain

pl = load("trader-timemachine", "plan_panel")


def months(n, start=(2010, 1)):
    y, m = start
    out = []
    for _ in range(n):
        out.append("%04d-%02d" % (y, m))
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def sie(inpc):
    rows = [{"fecha": "01/%s/%s" % (k[5:], k[:4]), "dato": "%.6f" % v} for k, v in sorted(inpc.items())]
    return json.dumps({"bmx": {"series": [{"idSerie": "SP1", "datos": rows}]}}).encode("utf-8")


class Arithmetic(unittest.TestCase):
    def test_grow_in_pesos_of_today(self):
        self.assertAlmostEqual(pl.grow([0.1], [0.1], 100.0, 0), 100.0)          # return = inflation: no gain
        self.assertAlmostEqual(pl.grow([0.0, 0.0], [0.0, 0.0], 0, 10.0), 20.0)
        # contribution at the start of the month earns that month
        self.assertAlmostEqual(pl.grow([0.01, 0.01], [0.0, 0.0], 0, 100.0), 100 * 1.01 * 1.01 + 100 * 1.01)
        self.assertLess(pl.grow([0.0] * 12, [0.004] * 12, 0, 1000.0), 12000.0)  # cash loses to inflation

    def test_inflation_from_the_index(self):
        infl = pl.monthly_inflation({"2026-01": 100.0, "2026-02": 101.0, "2026-03": 101.0})
        self.assertAlmostEqual(infl["2026-02"], 0.01)
        self.assertEqual(infl["2026-03"], 0.0)
        self.assertNotIn("2026-01", infl)
        self.assertAlmostEqual(pl.yearly_inflation({m: 0.01 for m in months(12)}, months(12)), round((1.01 ** 12 - 1) * 100, 2))

    def test_history_and_simulation(self):
        ms = months(72)
        infl = {m: 0.003 for m in ms}
        series = {"cetes": {m: 0.005 for m in ms}, "spy_pesos": {m: (0.03 if i % 3 else -0.04) for i, m in enumerate(ms)}}
        h = pl.history(series, infl, ms, (1, 5, 10))
        self.assertEqual([r["years"] for r in h], [1, 5])                     # 10 years: not enough months
        self.assertEqual(h[0]["put_monthly"], 12000)
        self.assertEqual(h[0]["start"], ms[-12])
        self.assertEqual(h[0]["options"]["cetes"]["monthly"], round(pl.grow([0.005] * 12, [0.003] * 12, 0, 1000.0)))
        mc = pl.simulate(series, infl, ms, (12, 36), sims=300)
        c = mc["cetes"]["12"]
        self.assertEqual(c["monthly"]["median"], c["monthly"]["p10"])          # no risk: every path the same
        self.assertEqual(c["monthly"]["lose_pct"], 0)
        self.assertNotIn("beat_pct", c)
        self.assertIn("beat_pct", mc["spy_pesos"]["36"])
        self.assertEqual(mc, pl.simulate(series, infl, ms, (12, 36), sims=300))  # seeded


class Inpc(unittest.TestCase):
    INPC = {m: 100.0 * 1.003 ** i for i, m in enumerate(months(40, (2023, 1)))}

    def test_parse_and_refresh_once_a_month(self):
        self.assertEqual(len(pl.parse_inpc(sie(self.INPC))), 40)
        with self.assertRaises(pl.SourceError):
            pl.parse_inpc(b"<html>")
        calls = []

        def get(today):
            calls.append(today)
            return sie(self.INPC)
        inpc, fetched, problem = pl.load_inpc(None, datetime.date(2026, 12, 16), get)
        self.assertEqual((len(inpc), fetched, problem), (40, "2026-12-16", None))
        prev = {"inpc": inpc, "inpc_fetched": fetched}
        pl.load_inpc(prev, datetime.date(2026, 12, 30), get)
        self.assertEqual(len(calls), 1)                                         # same month: stored series

    def test_keeps_the_stored_series_when_banxico_fails(self):
        def bad(today):
            raise pl.SourceError("Banxico INPC: HTTP 503")
        prev = {"inpc": self.INPC, "inpc_fetched": "2026-11-20"}
        inpc, fetched, problem = pl.load_inpc(prev, datetime.date(2026, 12, 16), bad)
        self.assertEqual((inpc, fetched), (self.INPC, "2026-11-20"))
        self.assertIn("503", problem)


class Page(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_build_and_render(self):
        ms = ["2009-03"] + months(60)
        curve = lambda r: [[m, (1 + r) ** i] for i, m in enumerate(ms)]
        base = {"curves": {"cetes": curve(0.005), "spy_pesos": curve(0.01), "naftrac": curve(0.004)}}
        with open(os.path.join(self.d, "base.json"), "w") as fh:
            json.dump(base, fh)
        inpc = {m: 100.0 * 1.003 ** i for i, m in enumerate(ms)}
        self.assertEqual(pl.main(["--site", self.d, "--now", "2026-12-16 23:00"], get=lambda t: sie(inpc)), 0)
        with open(os.path.join(self.d, "plan.json")) as fh:
            doc = json.load(fh)
        self.assertEqual(doc["options"]["from"], "2010-01")
        self.assertEqual(doc["inflation"]["last_month"], ms[-1])
        with open(os.path.join(self.d, "plan.html"), encoding="utf-8") as fh:
            t = plain(fh.read())
        for text in ("pesos de hoy", "Lo que pasó de verdad", "Le gana a CETES", "No es asesoría financiera",
                     "16 de diciembre de 2026"):
            self.assertIn(text, t)
        self.assertNotIn("\u2014", t)

    def test_no_inflation_no_tables(self):
        def bad(today):
            raise pl.SourceError("Banxico INPC: HTTP 401")
        pl.main(["--site", self.d, "--now", "2026-12-16 23:00"], get=bad)
        with open(os.path.join(self.d, "plan.html"), encoding="utf-8") as fh:
            t = fh.read()
        self.assertIn("HTTP 401", t)
        self.assertNotIn("Lo que pasó de verdad", t)


if __name__ == "__main__":
    unittest.main()
