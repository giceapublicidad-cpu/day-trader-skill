import datetime
import gzip
import json
import os
import unittest

from _load import FIX, load

bk = load("trader-timemachine", "breakout")
D = datetime.date


def page():
    with gzip.open(os.path.join(FIX, "trader-breakout", "page-v1.json.gz"), "rt", encoding="utf-8") as fh:
        return json.load(fh)


def bars(rows):
    b = {k: [r[i] for r in rows] for i, k in enumerate("dohlcv")}
    b["d"] = [D(*map(int, x.split("-"))) for x in b["d"]]
    return b


class SameAsThePage(unittest.TestCase):
    """Synthetic prices run through the page's own JavaScript: the port must give the same answers."""

    @classmethod
    def setUpClass(cls):
        cls.cases = []
        for case in page():
            b = bars(case["bars"])
            cls.cases.append((case, b, [None] * 200 + [bk.signal(b, t) for t in range(200, len(b["c"]))]))

    def test_signals_and_atr(self):
        for case, _, sig in self.cases:
            for t in range(200, len(sig)):
                got = "".join(str(int(sig[t]["ok"][f])) for f in bk.FILTERS)
                self.assertEqual(got, case["signals"][t], t)
                self.assertAlmostEqual(sig[t]["atr"], case["atr"][t], places=8)

    def test_trades_of_every_variant(self):
        for n, (case, b, sig) in enumerate(self.cases):
            for (_, need), want in zip(bk.VARIANTS, case["trades"]):
                got = bk.trades(b, sig, need, funding=0.0 if n == 2 else bk.FUNDING_DAY)
                self.assertEqual([(x["entry"].isoformat(), x["exit"].isoformat()) for x in got], [tuple(w[:2]) for w in want])
                for x, w in zip(got, want):
                    self.assertAlmostEqual(x["r"], w[2], places=8)


class Rules(unittest.TestCase):
    def test_no_look_ahead(self):
        b = bars(page()[0]["bars"])
        cut = {k: v[:701] for k, v in b.items()}
        for t in range(400, 701, 25):
            self.assertEqual(bk.signal(b, t), bk.signal(cut, t))

    def test_half_at_2r_then_trailing_stop(self):
        b = bars([["2020-01-01", 100, 100, 100, 100, 1], ["2020-01-02", 100, 110, 95, 108, 1],
                  ["2020-01-03", 108, 131, 107, 125, 1], ["2020-01-04", 125, 141, 124, 140, 1],
                  ["2020-01-05", 140, 141, 120, 122, 1]])
        s = [{"ok": {"trigger": True}, "atr": 10.0}] + [None] * 4
        t = bk.trades(b, s, ["trigger"], side_cost=0, start=0)
        self.assertAlmostEqual(t[0]["r"], (0.5 * 30 + 0.5 * 25) / 15)

    def test_a_bar_that_touches_both_counts_the_stop(self):
        b = bars([["2020-01-01", 100, 100, 100, 100, 1], ["2020-01-02", 100, 140, 80, 120, 1], ["2020-01-03", 120, 121, 119, 120, 1]])
        t = bk.trades(b, [{"ok": {"trigger": True}, "atr": 10.0}, None, None], ["trigger"], side_cost=0, start=0)
        self.assertAlmostEqual(t[0]["r"], -1.0)

    def test_leverage_keeps_liquidation_twice_as_far_as_the_stop(self):
        self.assertEqual(bk.max_leverage(0.1056), 4)
        self.assertEqual(bk.max_leverage(0.01), 10)
        self.assertEqual(bk.max_leverage(0.6), 1)

    def test_few_trades_are_never_conclusive(self):
        ts = [{"entry": D(2020, 1 + i % 12, 1), "r": 2.0 + i % 2} for i in range(29)]
        self.assertTrue(bk.verdict(bk.summary(ts)).startswith("No concluyente"))

    def test_holdout_coins_are_new(self):
        self.assertEqual(set(bk.HOLDOUT) | set(x for x in bk.ASSETS if x.endswith("-USD")), set(bk.ly.UNIVERSE["crypto"]))
        self.assertFalse(set(bk.HOLDOUT) & set(bk.ASSETS))

    def test_difference_is_by_month(self):
        a = [{"entry": D(2020, m, 1), "r": 1.0 + (m % 2)} for m in range(1, 13)]
        b = [{"entry": D(2020, m, 1), "r": 0.0 + (m % 2)} for m in range(1, 13)]
        d = bk.difference(a, b)                      # the same months move both: the gap is exact
        self.assertAlmostEqual(d["avg_r"], 1.0)
        self.assertAlmostEqual(d["low"], 1.0)

    def test_holdout_does_not_pass_on_random_prices(self):
        doc = bk.holdout({"ADA-USD": bars(page()[0]["bars"]), "DOT-USD": bars(page()[1]["bars"])})
        self.assertFalse(doc["passed"])
        self.assertIn("NO PASA", bk.holdout_markdown(doc))

    def test_panel_comparison_splits_at_the_cut(self):
        def t(m, r, y=2024):
            return {"entry_date": D(y, m, 2), "signal_date": D(y, m, 1), "exit_date": D(y, m, 9), "R": r, "sym": "BTC-USD"}
        good = [t(m, 1.0 + 0.1 * (m % 3), y) for y in (2024, 2025, 2026) for m in range(1, 13)]
        flat = [t(m, 0.1 * (m % 3), y) for y in (2024, 2025, 2026) for m in range(1, 13)]
        strat = {"max_open_3": {"trades": good + [t(5, 9.0, 2020)]}, "top_quintile": {"trades": good}, "every_day": {"trades": flat}}
        doc = bk.compare_panel(strat, D(2024, 1, 1))
        self.assertEqual(doc["rows"][0]["rule"]["n"], 36)          # the 2020 trade is in the learning part
        self.assertAlmostEqual(doc["rows"][0]["difference"]["avg_r"], 1.0)
        self.assertTrue(doc["passed"])
        self.assertIn("SUPERA", bk.panel_markdown(doc))
        strat["max_open_3"] = {"trades": flat}
        self.assertFalse(bk.compare_panel(strat, D(2024, 1, 1))["passed"])

    def test_report_runs(self):
        doc = bk.study({"BTC-USD": bars(page()[0]["bars"]), "SPY": bars(page()[2]["bars"])})
        text = bk.markdown(doc, {"XRP-USD": "x"})
        self.assertIn("Solo gatillo", text)
        self.assertIn("XRP-USD", text)
        json.dumps(doc, default=bk._json)


if __name__ == "__main__":
    unittest.main()
