"""Confidence tests (confidence.py) and the decision summary / journal (summary_panel.py)."""

import datetime
import json
import math
import os
import random
import shutil
import tempfile
import unittest

from _load import load, plain

cf = load("trader-timemachine", "confidence")
sp = load("trader-timemachine", "summary_panel")


def curve(rets, start=(2010, 1)):
    y, m = start
    v, out = 1.0, []
    for r in rets:
        v *= 1 + r
        out.append(["%04d-%02d" % (y, m), v])
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


class Statistics(unittest.TestCase):
    def test_psr_is_half_at_zero_mean_and_high_for_a_steady_edge(self):
        x = [0.01, -0.01] * 50
        p, sr = cf.psr(x)
        self.assertAlmostEqual(p, 0.5, places=6)
        rnd = random.Random(1)
        y = [0.01 + rnd.gauss(0, 0.01) for _ in range(120)]
        self.assertGreater(cf.psr(y)[0], 0.99)

    def test_years_needed_follow_the_sharpe(self):
        rnd = random.Random(2)
        x = [0.005 + rnd.gauss(0, 0.02) for _ in range(240)]
        r = cf.luck_test(x, 12)
        sr = r["mean"] / cf.moments(x)[1]
        self.assertAlmostEqual(r["need_years"], round((1.96 / sr) ** 2 / 12, 1))
        self.assertEqual(r["years"], 20.0)

    def test_no_edge_means_no_years_needed(self):
        self.assertIsNone(cf.luck_test([-0.01, 0.0, -0.02, 0.01, -0.01], 12)["need_years"])

    def test_deflated_benchmark_grows_with_the_spread_of_the_tries(self):
        self.assertEqual(cf.expected_max_sharpe([0.1]), 0.0)
        a = cf.expected_max_sharpe([0.1, 0.12, 0.11, 0.09])
        b = cf.expected_max_sharpe([0.0, 0.3, 0.1, 0.2])
        self.assertGreater(b, a)
        self.assertGreater(a, 0)

    def test_deflated_sharpe_is_below_the_plain_one(self):
        rnd = random.Random(3)
        x = [0.004 + rnd.gauss(0, 0.02) for _ in range(200)]
        r = cf.luck_test(x, 12, [0.05, 0.2, 0.1, 0.15])
        self.assertLess(r["dsr_pct"], r["psr_pct"])
        self.assertEqual(r["trials"], 4)

    def test_max_drop(self):
        self.assertAlmostEqual(cf.max_drop([0.1, -0.5, 0.2]), -0.5)
        self.assertEqual(cf.max_drop([0.01, 0.02]), 0.0)


class MonteCarlo(unittest.TestCase):
    def test_same_blocks_for_all_and_seeded(self):
        months = ["m%03d" % i for i in range(60)]
        s = {"cetes": {m: 0.005 for m in months}, "a": {m: 0.01 for m in months},
             "b": {m: 0.0 for m in months}}
        r = cf.block_monte_carlo(s, months, horizons=(12, 36), sims=200)
        self.assertEqual(r["a"]["12"]["beat_pct"], 100)
        self.assertEqual(r["b"]["36"]["beat_pct"], 0)
        self.assertNotIn("cetes", r)
        self.assertEqual(r, cf.block_monte_carlo(s, months, horizons=(12, 36), sims=200))

    def test_too_short_history_gives_nothing(self):
        months = ["m%d" % i for i in range(10)]
        self.assertEqual(cf.block_monte_carlo({"cetes": {m: 0 for m in months}}, months), {})

    def test_shuffle_finds_clustered_losses(self):
        trades = [1.0] * 50 + [-1.0] * 20 + [1.0] * 30
        r = cf.shuffle_test(trades, 50, sims=500)
        self.assertEqual(r["real_run_R"], -20.0)
        self.assertGreater(r["real_worse_than_pct"], 95)
        self.assertGreater(r["median_run_R"], -20)
        self.assertEqual(r["year_trades"], 50)


class Strategies(unittest.TestCase):
    def test_base_tests_on_curves(self):
        rnd = random.Random(4)
        n = 60
        base = {"curves": {"cetes": curve([0.005] * n), "trend_4": curve([0.006 + rnd.gauss(0, 0.01) for _ in range(n)]),
                           "permanent": curve([0.005 + rnd.gauss(0, 0.01) for _ in range(n)]),
                           "spy_pesos": curve([0.01 + rnd.gauss(0, 0.04) for _ in range(n)])}}
        r = cf.base_tests(base, sims=100)
        self.assertEqual(r["from"], "2010-02")
        self.assertIn("dsr_pct", r["luck"]["trend_4"])
        self.assertNotIn("dsr_pct", r["luck"]["spy_pesos"])
        self.assertIn("120", r["monte_carlo"]["trend_4"])

    def test_crypto_trades_from_the_cumulative_curve(self):
        d0 = datetime.date(2024, 1, 1)
        vals, c = [], 0.0
        for i in range(40):
            c += 1.0 if i % 3 else -1.0
            vals.append([(d0 + datetime.timedelta(days=9 * i)).isoformat(), c])
        r = cf.crypto_tests({"strategy": {"oos": {"curve": vals}}}, sims=100)
        self.assertEqual(r["luck"]["n"], 40)
        self.assertAlmostEqual(r["per_year"], round(40 / (351 / 365.25), 1))

    def test_insider_live(self):
        log = {"days_read": ["2026-11-02"] * 10, "events": [{"out": {"20": {"excess": v}}} for v in (2, -1, 3, 0.5)]}
        r = cf.insider_live(log)
        self.assertEqual(r["n"], 4)
        self.assertEqual(r["beat_pct"], 75)
        self.assertEqual(r["since"], "2026-11-02")

    def test_group_series_skips_glitches_and_thin_months(self):
        start = {"1-2": {"A": 1, "B": 1, "C": 1}}
        prices = {"A": {"2019-01": 1, "2019-02": 1.01, "2019-03": 2.0},
                  "B": {"2019-01": 1, "2019-02": 1.02, "2019-03": 1.03},
                  "C": {"2019-01": 1, "2019-02": 1.03, "2019-03": 1.04}}
        g = cf.group_series(start, prices, "2019-12")
        self.assertAlmostEqual(g["1-2"]["2019-02"], 0.02)
        self.assertNotIn("2019-03", g["1-2"])              # A jumped 98 %: only two funds left

    def test_profiles_and_windows_against_the_same_months(self):
        months = ["%04d-%02d" % (2018 + i // 12, i % 12 + 1) for i in range(48)]
        groups = {g: {m: r for m in months} for g, r in (("1-2", 0.004), ("3", 0.006), ("4", 0.008), ("4-5", 0.01))}
        prof = cf.profile_series(groups)
        self.assertAlmostEqual(prof["Bajo"][months[0]], 0.8 * 0.004 + 0.2 * 0.006)
        r = cf.profile_tests(prof, {m: 0.005 for m in months}, sims=100)
        w = r["windows"]["12"]
        self.assertAlmostEqual(w["CETES"], round((1.005 ** 12 - 1) * 100, 2))
        self.assertEqual(w["start"], months[-12])
        self.assertLessEqual({"12", "36", "48"}, set(r["windows"]))
        self.assertEqual(r["windows"]["48"]["start"], months[0])


class Calendar(unittest.TestCase):
    FED = ("<h4>2027 FOMC Meetings</h4><div class='fomc-meeting__month col'><strong>January</strong></div>"
           "<div class='fomc-meeting__date col'>26-27</div><div class='fomc-meeting__month'><strong>March</strong></div>"
           "<div class='fomc-meeting__date'>16-17*</div><div class='fomc-meeting__month'><strong>August</strong></div>"
           "<div class='fomc-meeting__date'>22 (notation vote)</div>")

    def test_fed(self):
        self.assertEqual(sp.parse_fed(self.FED), [("2027-01-27", "26-27"), ("2027-03-17", "16-17")])

    def test_banxico_calendar_column_and_footnotes(self):
        text = ("Calendario 2026\n"
                "                            Anuncios de        Minutas\n"
                "Febrero                           5                 19\n"
                "Diciembre                         175               31\n")
        self.assertEqual(sp.parse_banxico_calendar(text), ["2026-02-05", "2026-12-17"])
        self.assertEqual(sp.parse_banxico_calendar("sin calendario"), [])

    def test_banxico_page(self):
        raw = ("<a href=\"/politica-monetaria/d/x.pdf\">calendario de decisiones de pol&iacute;tica monetaria</a>"
               "<td>05/11/26</td><td>El objetivo para la Tasa de Inter&eacute;s Interbancaria a 1 d&iacute;a "
               "(tasa objetivo) disminuye en 25 puntos base</td>").encode("latin-1")
        url, last = sp.parse_banxico_page(raw)
        self.assertEqual(url, "https://www.banxico.org.mx/politica-monetaria/d/x.pdf")
        self.assertEqual(last[0], "2026-11-05")
        self.assertTrue(last[1].endswith("25 puntos base"))

    def test_calendar_keeps_what_it_had_when_a_source_fails(self):
        def bad(url):
            raise sp.SourceError("HTTP 503")
        prev = {"fetched": "2026-11-01", "fed": [["2027-01-27", "26-27"]], "banxico": ["2026-12-17"]}
        out = sp.fetch_calendar(prev, datetime.date(2026, 12, 15), bad)
        self.assertEqual(out["fed"], prev["fed"])
        self.assertEqual(out["banxico"], prev["banxico"])
        self.assertEqual(len(out["problems"]), 2)
        ok = {"fetched": "2026-12-02", "problems": [], "fed": []}
        self.assertIs(sp.fetch_calendar(ok, datetime.date(2026, 12, 15), bad), ok)


class Journal(unittest.TestCase):
    PX0 = {"SPY": 100.0, "EEM": 50.0, "NAFTRAC.MX": 60.0, "MXN=X": 20.0}

    def entry(self, day, spy, fx, verdict="WAIT", close=100.0):
        px = dict(self.PX0, SPY=spy, **{"MXN=X": fx})
        return {"date": day, "cetes": 7.3, "px": px,
                "calls": {"trend_4": {"CETES": 0.75, "SPY": 0.25}, "spy_pesos": {"SPY": 1.0}},
                "coins": {"BTC": {"verdict": verdict, "close": close}}}

    def test_mix_return_in_pesos_with_cetes(self):
        r = sp.mix_return({"CETES": 0.5, "SPY": 0.5}, self.PX0, dict(self.PX0, SPY=110.0, **{"MXN=X": 22.0}), 7.3, 365)
        self.assertAlmostEqual(r, 0.5 * 0.073 + 0.5 * (1.1 * 1.1 - 1))
        self.assertIsNone(sp.mix_return({"GLD": 1.0}, self.PX0, self.PX0, 7.3, 30))
        self.assertAlmostEqual(sp.mix_return({"NAFTRAC.MX": 1.0}, self.PX0, dict(self.PX0, **{"NAFTRAC.MX": 66.0}), 7, 30), 0.1)

    def test_one_entry_per_day_and_scoring(self):
        j = {}
        j = sp.add_entry(j, self.entry("2026-01-01", 100, 20, "CONFIRM", 100))
        j = sp.add_entry(j, self.entry("2026-01-01", 101, 20, "CONFIRM", 100))     # same day replaces
        self.assertEqual(len(j["entries"]), 1)
        self.assertEqual(j["entries"][0]["px"]["SPY"], 101)
        j = sp.add_entry(j, self.entry("2026-01-12", 103, 20, "WAIT", 110))
        j = sp.add_entry(j, self.entry("2026-02-02", 111.1, 20, "WAIT", 90))
        s = sp.score(j)
        spy = s["calls"]["spy_pesos"]["1 mes"]
        self.assertEqual(spy["n"], 1)                     # only the first entry has a day 30+ days later
        self.assertAlmostEqual(spy["mean_excess_pct"], round(100 * (0.1 - 0.073 * 32 / 365), 2))
        self.assertNotIn("3 meses", s["calls"]["spy_pesos"])
        self.assertEqual(s["crypto"]["n_confirm"], 1)
        self.assertAlmostEqual(s["crypto"]["confirm_mean_pct"], 10.0)

    def test_week_changes(self):
        j = sp.add_entry({}, self.entry("2026-01-01", 100, 20, "WAIT"))
        later = self.entry("2026-01-09", 100, 20, "CONFIRM")
        later["calls"]["trend_4"] = {"SPY": 1.0}
        j = sp.add_entry(j, later)
        since, ch = sp.week_changes(j, datetime.date(2026, 1, 9))
        self.assertEqual(since, "2026-01-01")
        self.assertEqual(len(ch), 2)
        self.assertIn("de esperar a confirmar", ch[1])
        self.assertEqual(sp.week_changes(j, datetime.date(2026, 1, 5)), (None, []))


class Pages(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_pages_render_with_almost_no_data_and_without_network(self):
        rc = sp.main(["--site", self.d, "--now", "2026-12-15 21:30", "--offline"])
        self.assertEqual(rc, 0)
        for name in ("resumen.html", "confianza.html", "journal.json", "glosario.html"):
            self.assertTrue(os.path.exists(os.path.join(self.d, name)))
        with open(os.path.join(self.d, "resumen.html"), encoding="utf-8") as fh:
            t = fh.read()
        self.assertIn("15 de diciembre de 2026 a las 15:30", t)       # Mexico City time
        self.assertIn("No es asesoría financiera", t)
        self.assertNotIn("\u2014", t)

    def test_summary_with_rules_and_confidence(self):
        docs = {"base": {"now": {"cetes_rate_pct": 6.5, "cetes_12m_pct": 6.8, "trend_4": {"CETES": 0.75, "SPY": 0.25},
                                 "dual_momentum": {"EEM": 1.0}, "assets": {"EEM": {"above_10m": False}}},
                         "base": {"trend_4": {"verdict": "NO EDGE", "yearly_pct": 8.3, "worst_drop_pct": -9}},
                         "reference": {}},
                "dashboard": {"coins": [{"symbol": "BTC", "verdict": "WAIT", "close": 1}], "risk_pct": 0.5,
                              "strategy": {"oos": {"n": 271, "avg_R": 0.12}}}}
        conf = {"base": {"luck": {"trend_4": {"years": 17.7, "need_years": 42.5}},
                         "monte_carlo": {"trend_4": {"12": {"beat_pct": 64}, "120": {"beat_pct": 82}}}},
                "crypto": {"shuffle": {"p1_run_R": -26.1, "year_loss_pct": 18}}}
        t = plain(sp.render_summary(docs, conf, {}, {}, [], datetime.datetime(2026, 12, 15, 21, 30)))
        self.assertIn("17.7 de 42", t)
        self.assertIn("64 % / 82 %", t)
        self.assertIn("-26.1R", t)
        self.assertIn("-13 %", t)                    # -26.1R at 0.5 % a trade
        self.assertIn("no coinciden", t)


if __name__ == "__main__":
    unittest.main()
