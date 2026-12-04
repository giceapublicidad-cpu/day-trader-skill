import datetime
import unittest

from _load import load

dv = load("trader-timemachine", "dividends")
D = datetime.date


def series(start, n, price=100.0, drops=None):
    """Weekday closes, flat at `price`, minus `drops[date]` from that date on."""
    out, d, p = [], start, price
    while len(out) < n:
        if d.weekday() < 5:
            p -= (drops or {}).get(d, 0.0)
            out.append((d, p))
        d += datetime.timedelta(days=1)
    return out


class Paper(unittest.TestCase):
    def test_costs_per_share(self):
        p = dv.on_paper(100.0, 3.0, "MX", 20)
        self.assertAlmostEqual(p["commission"], 100 * 0.0025 * 1.16 * 2)
        self.assertAlmostEqual(p["tax"], 0.30)
        self.assertAlmostEqual(p["net"], 3.0 - 0.30 - 0.58)
        self.assertAlmostEqual(p["annual_pct"], 100 * ((1 + 0.0212) ** (365 / 20.0) - 1))
        us = dv.on_paper(100.0, 0.5, "US", 20)
        self.assertAlmostEqual(us["tax"], 0.10)                          # 10 % US + 10 % Mexico
        self.assertLess(us["net"], 0)
        self.assertAlmostEqual(us["breakeven_yield_pct"], 100 * 0.0058 / 0.8)
        self.assertEqual(dv.judge(us, 20), "pierde")
        self.assertEqual(dv.judge(p, 20), "más que CETES")

    def test_usual_payment_ignores_an_extraordinary_one(self):
        divs = {D(2026, 3, 2): 1.0, D(2026, 6, 1): 1.0, D(2026, 9, 1): 5.0, D(2024, 1, 2): 9.0}
        u = dv.usual_payment(divs, D(2026, 12, 1))
        self.assertEqual(u["per_year"], 3)
        self.assertEqual(u["usual"], 1.0)
        self.assertTrue(u["special"])
        self.assertAlmostEqual(u["ttm"], 7.0)


class History(unittest.TestCase):
    def test_buy_before_the_ex_date_and_count_the_drop(self):
        ex = D(2025, 3, 10)                                               # a Monday
        px = series(D(2025, 1, 1), 120, drops={ex: 2.0})                  # the price drops the whole dividend
        idx = series(D(2025, 1, 1), 120)
        t = dv.history(px, {ex: 2.0}, idx, "MX", 20)[0]
        self.assertEqual(t["buy"], "2025-03-07")                          # the Friday before
        self.assertAlmostEqual(t["drop"], 1.0)
        expected = (2.0 * 0.9 - 2.0 * 0.9 - (100 + 98) * dv.COMMISSION) / 100
        self.assertAlmostEqual(t["net"], expected)                        # dividend and price loss cancel, minus costs
        self.assertAlmostEqual(t["excess"], expected)                     # the index did not move

    def test_study_and_report(self):
        start = D(2016, 1, 4)
        exs = [D(y, 5, 2) for y in range(2017, 2026)]
        exs = [d + datetime.timedelta(days=(7 - d.weekday()) % 7) for d in exs]   # next Monday
        px = series(start, 2700, drops={d: 0.5 for d in exs})            # drops a quarter of a 2.0 dividend
        idx = series(start, 2700)
        data = {"AAA.MX": (px, {d: 2.0 for d in exs}, "MXN"), "NAFTRAC.MX": (idx, {}, "MXN"),
                "SPY": (idx, {}, "USD"), "KO": (idx, {}, "USD")}
        doc = dv.study(data, D(2026, 1, 15), 20)
        row = [r for r in doc["rows"] if r["symbol"] == "AAA.MX"][0]
        self.assertGreater(row["history"]["excess_mean_pct"], 0)
        self.assertAlmostEqual(row["history"]["drop_median"], 0.25)
        self.assertFalse([r for r in doc["rows"] if r["symbol"] == "KO"][0]["pays"])
        self.assertGreater(doc["rules"]["MX"]["yearly_pct"], doc["rules"]["MX"]["cetes_yearly_pct"])
        text = "\n".join(dv.report(doc))
        self.assertIn("Regla MX", text)
        html = dv.page(doc)
        self.assertIn("Lo que de verdad rinde al año", html)
        self.assertNotIn("<script", html)


if __name__ == "__main__":
    unittest.main()
