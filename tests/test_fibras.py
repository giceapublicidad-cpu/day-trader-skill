import datetime
import random
import unittest

from _load import load

fb = load("trader-timemachine", "fibras")
D = datetime.date


def market(drop, seed=1, n=2400, sd=0.004, pay=2.5, names=3):
    """FIBRAs that pay `pay` every 91 days and fall `drop` times the payment on the ex-date; flat otherwise."""
    r = random.Random(seed)
    ds = [D(2017, 1, 2) + datetime.timedelta(days=i) for i in range(n)]
    data = {fb.INDEX: ([(d, 50.0) for d in ds], {}, "MXN")}
    for k in range(names):
        p, px, divs = 100.0, [], {}
        for i, d in enumerate(ds):
            if i % 91 == 60 + k:
                divs[d] = pay
                p -= drop * pay
            px.append((d, p * (1 + r.gauss(0, sd))))
            p = p + (drop * pay / 91)
        data["F%d.MX" % k] = (px, divs, "MXN")
    return data


class Fibras(unittest.TestCase):
    def test_none_was_in_the_first_study(self):
        self.assertFalse(set(fb.FIBRAS) & set(fb.dv.MX))
        self.assertEqual(len(fb.FIBRAS), len(set(fb.FIBRAS)))

    def test_one_trade_by_hand(self):
        c = fb.dv.COMMISSION
        self.assertAlmostEqual(fb.net_of(100.0, 99.0, 3.0, 0.30), (-1 + 2.1 - 199 * c) / 100)
        self.assertAlmostEqual(fb.net_of(100.0, 99.0, 3.0, 0.0), (-1 + 3 - 199 * c) / 100)

    def test_same_trades_as_the_rule(self):
        data = market(0.5)
        rows = fb.trades(data)
        want = [t for s in data if s != fb.INDEX for t in fb.dv.history(data[s][0], data[s][1], data[fb.INDEX][0], "MX", 20)]
        self.assertEqual(len(rows), len(want))
        self.assertTrue(all(abs(r["div"] - 2.5) < 1e-9 for r in rows))

    def test_a_small_fall_passes_and_a_full_fall_does_not(self):
        self.assertEqual(fb.study(market(0.1))["verdict"], "PASA")
        self.assertEqual(fb.study(market(1.0))["verdict"], "NO PASA")

    def test_tax_can_decide(self):
        self.assertEqual(fb.study(market(0.65))["verdict"], "DEPENDE DE IMPUESTOS")

    def test_small_payments_do_not_enter_the_rule(self):
        doc = fb.study(market(0.1, pay=1.5))
        self.assertEqual(doc["rule"]["all_taxed"]["n"], 0)
        self.assertEqual(doc["verdict"], "NO PASA")
        self.assertIn("muy pocas operaciones", fb.markdown(doc))

    def test_payments_of_one_month_count_once(self):
        rows = [{"ex": D(2020, m, 5)} for m in (1, 2, 3, 4)]
        v = [0.01, 0.03, 0.02, 0.02]
        one, many = fb.grouped(v, rows), fb.grouped(v * 5, rows * 5)
        self.assertEqual(many["months"], 4)
        self.assertAlmostEqual(one["t"], many["t"])


if __name__ == "__main__":
    unittest.main()
