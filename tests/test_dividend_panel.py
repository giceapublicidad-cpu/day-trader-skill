import datetime
import json
import os
import tempfile
import unittest

from _load import load

dp = load("trader-timemachine", "dividend_panel")
nt = load("trader-timemachine", "notify")
D = datetime.date


def series(start, end, price=100.0, drops=None):
    out, d, p = [], start, price
    while d <= end:
        if d.weekday() < 5:
            p -= (drops or {}).get(d, 0.0)
            out.append((d, p))
        d += datetime.timedelta(days=1)
    return out


class Calendar(unittest.TestCase):
    def test_window_from_past_ex_dates(self):
        divs = {D(2024, 4, 15): 3.0, D(2025, 4, 21): 3.0, D(2025, 10, 6): 3.0}
        px = series(D(2023, 1, 2), D(2026, 3, 27))
        w = dp.seasonal("AAA.MX", px, divs, D(2026, 3, 28))
        self.assertEqual(len(w), 1)
        self.assertEqual(w[0]["from"], "2026-04-10")                      # 5 days before the earliest
        self.assertEqual(w[0]["to"], "2026-04-26")
        self.assertAlmostEqual(w[0]["yield_pct"], 3.0)
        paid = dict(divs)
        paid[D(2026, 4, 14)] = 3.0                                        # already paid this season
        self.assertEqual(dp.seasonal("AAA.MX", px, paid, D(2026, 4, 20)), [])


class Ledger(unittest.TestCase):
    def data(self, end):
        ex = D(2026, 4, 15)
        px = series(D(2016, 1, 4), end, drops={ex: 2.0})                  # a 3 % dividend, the price drops 2
        idx = series(D(2016, 1, 4), end)
        return {"AAA.MX": (px, {D(2025, 4, 15): 3.0, ex: 3.0}, "MXN"), "NAFTRAC.MX": (idx, {}, "MXN")}

    def test_opens_at_the_close_before_and_closes_later(self):
        led = {"since": "2026-03-01", "trades": []}
        led = dp.update_ledger(led, self.data(D(2026, 4, 16)), D(2026, 4, 16), 7.0)
        t = led["trades"][0]
        self.assertEqual((t["buy_date"], t["buy"]), ("2026-04-14", 100.0))
        self.assertEqual(t["closed"], {})
        led = dp.update_ledger(led, self.data(D(2026, 5, 20)), D(2026, 5, 20), 7.0)
        c = led["trades"][0]["closed"]["7"]
        self.assertEqual(c["sell_date"], "2026-04-21")
        expected = (3.0 * 0.9 - 2.0 * 0.9 - (100 + 98) * 0.0025 * 1.16) / 100
        self.assertAlmostEqual(c["net_pct"], 100 * expected)
        self.assertAlmostEqual(c["naftrac_pct"], 0.0)
        self.assertIn("20", led["trades"][0]["closed"])

    def test_never_fills_the_past(self):
        led = dp.update_ledger({"since": "2026-05-01", "trades": []}, self.data(D(2026, 5, 20)), D(2026, 5, 20), 7.0)
        self.assertEqual(led["trades"], [])


class PageAndAlerts(unittest.TestCase):
    def test_page_and_alerts_once(self):
        end = D(2026, 5, 20)
        data = Ledger().data(end)
        doc = dp.build(data, {"ledger": {"since": "2026-03-01", "trades": []}}, end)
        html = dp.page(dp.render(doc, datetime.datetime(2026, 5, 20, 12, 0)))
        self.assertIn("Registro en papel", html)
        self.assertIn("href='base.html'", html)
        self.assertNotIn("<script", html)
        keys = [k for k, _ in nt.dividend_alerts(doc, end)]
        self.assertIn("div:open:AAA.MX:2026-04-15", keys)
        self.assertIn("div:close:AAA.MX:2026-04-15:7", keys)
        with tempfile.TemporaryDirectory() as d:
            site = os.path.join(d, "site")
            os.makedirs(site)
            with open(os.path.join(site, "dividendos.json"), "w") as fh:
                json.dump(doc, fh)
            state = os.path.join(d, "state.json")
            with open(state, "w") as fh:
                json.dump({"sent": [], "last_summary": "2026-05-20"}, fh)
            said = []
            now = datetime.datetime(2026, 5, 20, 12, 0)
            nt.run(site, state, now, dry_run=True, say=said.append)
            self.assertTrue(any("PAPEL · CERRADA" in s for s in said))
            said.clear()
            nt.run(site, state, now, dry_run=True, say=said.append)
            self.assertFalse(any("PAPEL" in s for s in said))

    def test_heads_up_only_for_large_payers_close_by(self):
        doc = {"min_yield": 2.0, "hold": 7, "also": 20, "ledger": {"trades": []}, "calendar": [
            {"symbol": "BIG.MX", "from": "2026-12-10", "to": "2026-12-20", "past": ["2025-12-15"], "usual": 3.0,
             "price": 100.0, "yield_pct": 3.0},
            {"symbol": "SMALL.MX", "from": "2026-12-10", "to": "2026-12-20", "past": ["2025-12-15"], "usual": 0.5,
             "price": 100.0, "yield_pct": 0.5},
            {"symbol": "FAR.MX", "from": "2027-02-10", "to": "2027-02-20", "past": ["2026-02-15"], "usual": 3.0,
             "price": 100.0, "yield_pct": 3.0}]}
        keys = [k for k, _ in nt.dividend_alerts(doc, D(2026, 12, 5))]
        self.assertEqual(keys, ["div:season:BIG.MX:2026-12-10"])


if __name__ == "__main__":
    unittest.main()
