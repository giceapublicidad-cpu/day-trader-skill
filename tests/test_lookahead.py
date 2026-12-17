"""Look-ahead check (lookahead.py): clean code passes, a planted look at the future is caught."""

import datetime
import random
import unittest

from _load import load

la = load("trader-timemachine", "lookahead")
ly, bl = la.ly, la.bl


def walk(n, seed, start=100.0, step=0.02):
    rnd = random.Random(seed)
    out, x = [], start
    for _ in range(n):
        x *= 1 + rnd.gauss(0.0005, step)
        out.append(x)
    return out


def bars(n, seed, d0=datetime.date(2024, 1, 1)):
    c = walk(n, seed)
    rnd = random.Random(seed + 1)
    return {"d": [d0 + datetime.timedelta(days=i) for i in range(n)], "o": [x * (1 + rnd.uniform(-0.005, 0.005)) for x in c],
            "h": [x * 1.01 for x in c], "l": [x * 0.99 for x in c], "c": c, "v": [1000.0 + i for i in range(n)]}


def monthly(n, seed, start=(2008, 1)):
    c = walk(n, seed, step=0.04)
    out = {}
    y, m = start
    for x in c:
        out[(y, m)] = x
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


class Layers(unittest.TestCase):
    def setUp(self):
        self.ctx = {k: bars(420, 10 + i) for i, k in enumerate(ly.CONTEXT)}
        self.series = {"ETH-USD": bars(420, 3)}

    def test_clean_layers_pass(self):
        r = la.check_crypto_layers(self.series, self.ctx, samples=6)
        self.assertEqual(r["checked"], 6)
        self.assertTrue(r["ok"], r["examples"])

    def test_a_centred_average_is_caught(self):
        orig = ly.sma
        try:
            ly.sma = lambda x, n: (orig(x, n)[n // 2:] + [None] * (n // 2)) if n == 50 else orig(x, n)
            r = la.check_crypto_layers(self.series, self.ctx, samples=6)
        finally:
            ly.sma = orig
        self.assertFalse(r["ok"])
        self.assertGreater(r["differences"], 0)


class BaseLayer(unittest.TestCase):
    def setUp(self):
        syms = bl.USD + bl.MXN_ASSETS + [bl.FX]
        self.px = {s: monthly(180, 50 + i) for i, s in enumerate(syms)}
        self.px[bl.FX] = {k: 20.0 for k in self.px[bl.FX]}

    def test_clean_study_passes(self):
        r = la.check_base(self.px, None, cuts=2)
        self.assertGreater(r["checked"], 0)
        self.assertTrue(r["ok"], r["examples"])

    def test_next_month_momentum_is_caught(self):
        orig = bl.trailing
        try:
            bl.trailing = lambda p, key, n=12: orig(p, bl.nxt(key), n) if bl.nxt(key) in p else orig(p, key, n)
            r = la.check_base(self.px, None, cuts=4)
        finally:
            bl.trailing = orig
        self.assertFalse(r["ok"])


class Others(unittest.TestCase):
    def test_insider_entry_after_filing(self):
        log = {"events": [{"symbol": "A", "filed": "2026-11-02", "entry": {"date": "2026-11-03"}},
                          {"symbol": "B", "filed": "2026-11-02", "entry": {"date": "2026-11-02"}},
                          {"symbol": "C", "filed": "2026-11-02", "entry": None}]}
        r = la.check_insider(log)
        self.assertEqual((r["checked"], r["differences"]), (2, 1))
        self.assertIn("B", r["examples"][0])

    def test_risk_parity_mix_for_next_month(self):
        rnd = random.Random(5)
        ms = ["%04d-%02d" % (2018 + i // 12, i % 12 + 1) for i in range(80)]
        vols = dict(zip(la.rpm.CATS, (0.002, 0.01, 0.03, 0.04)))
        cats = {c: {m: 0.004 + rnd.gauss(0, v) for m in ms} for c, v in vols.items()}
        groups = {"1-2": cats["Deuda"], "3": cats["Mixto / deuda larga"], "4": cats["Dólar/internacional"],
                  "4-5": cats["Renta variable"]}
        r = la.check_risk_parity({"fund_cats": cats, "fund_groups": groups}, cuts=2)
        self.assertGreater(r["checked"], 0)
        self.assertTrue(r["ok"], r["examples"])
        self.assertEqual(la.check_risk_parity({})["checked"], 0)

    def test_due_once_a_month_and_render(self):
        today = datetime.date(2026, 12, 16)
        self.assertTrue(la.due(None, today))
        self.assertFalse(la.due({"built": "2026-12-01", "problems": []}, today))
        self.assertTrue(la.due({"built": "2026-11-30", "problems": []}, today))
        self.assertTrue(la.due({"built": "2026-12-01", "problems": ["x"]}, today))
        doc = {"built": "2026-12-16", "problems": [], "checks": [la.result("insider_entry", 3, []),
                                                                la.result("base_layer", 2, ["x al cierre"])]}
        html = "".join(la.render(doc))
        self.assertIn("NO MIRA AL FUTURO", html)
        self.assertIn("USA DATOS DEL FUTURO", html)
        self.assertEqual(la.render(None), [])


if __name__ == "__main__":
    unittest.main()
