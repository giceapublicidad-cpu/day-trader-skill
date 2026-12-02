import datetime
import io
import unittest
import zipfile

from _load import load

fu = load("trader-timemachine", "funding")
D = datetime.date


def coin(days=60, rate=0.0001, start=D(2023, 1, 1), basis=0.0, negative_from=None):
    """Spot flat at 100, the perpetual at 100 + basis, three funding payments a day."""
    c = {"funding": {}, "spot": {}, "perp": {}}
    for k in range(days):
        d = start + datetime.timedelta(days=k)
        r = -rate if negative_from is not None and k >= negative_from else rate
        c["funding"][d] = 3 * r
        c["spot"][d] = 100.0
        c["perp"][d] = 100.0 + basis * k
    return c


class Basics(unittest.TestCase):
    def test_microseconds_and_zip_rows(self):
        self.assertEqual(fu._day(1740787200000), D(2025, 3, 1))
        self.assertEqual(fu._day(1740787200000000), D(2025, 3, 1))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("x.csv", "calc_time,funding_interval_hours,last_funding_rate\n1704067200000,8,0.0003\n")
        self.assertEqual(fu.rows_of(buf.getvalue()), [["1704067200000", "8", "0.0003"]])

    def test_daily_carry(self):
        ret, trail = fu.daily_carry(coin(rate=0.0001, basis=0.01))
        d = D(2023, 1, 10)
        self.assertAlmostEqual(ret[d], 0.0003 - (100.09 / 100.08 - 1))     # funding minus the perpetual's rise
        self.assertAlmostEqual(trail[d], 0.0003 * 365)
        self.assertNotIn(D(2023, 1, 3), trail)                           # not 7 days yet


class Rules(unittest.TestCase):
    def test_always_collects_half_the_funding_after_fees(self):
        carry = {c: fu.daily_carry(coin(days=400, rate=0.0001)) for c in ("BTC", "ETH")}
        out = fu.run_rule(carry, "always_btc_eth", ["BTC", "ETH"])
        rs = [r for _, r, w in out if w]
        self.assertAlmostEqual(rs[-1], 0.0003 / 2)                       # capital = 2 x notional
        self.assertAlmostEqual(rs[0], (0.0003 - fu.FEE_ROUND_TRIP / 2) / 2)   # the entry fee on the first day in

    def test_switch_leaves_when_funding_turns_negative(self):
        carry = {"BTC": fu.daily_carry(coin(days=120, rate=0.0002, negative_from=60)),
                 "ETH": fu.daily_carry(coin(days=120, rate=0.0))}
        out = fu.run_rule(carry, "switch_btc_eth", ["BTC", "ETH"])
        held = {d: w for d, _, w in out}
        self.assertIn("BTC", held[D(2023, 1, 20)])
        self.assertNotIn("ETH", held[D(2023, 1, 20)])                    # 0 % a year: never enters
        self.assertNotIn("BTC", held[D(2023, 4, 25)])                    # the 7-day average turned negative

    def test_study_and_report(self):
        carry = {c: fu.daily_carry(coin(days=500, rate=0.0001 * (k + 1))) for k, c in enumerate(fu.COINS)}
        doc = fu.study(carry, fu.COINS)
        self.assertGreater(doc["rules"]["always_btc_eth"]["yield_pct"], 5)
        self.assertEqual(set(doc["rules"]["top3_rotation"]["latest"]), {"TRX", "BCH", "DOT"})
        text = "\n".join(fu.report(doc))
        self.assertIn("always_btc_eth", text)
        self.assertIn("not financial advice", text)


if __name__ == "__main__":
    unittest.main()
