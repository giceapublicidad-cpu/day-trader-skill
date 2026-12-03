import unittest

from _load import load

db = load("trader-timemachine", "dashboard")


class Links(unittest.TestCase):
    def test_symbols_map_to_tradingview_and_yahoo(self):
        cases = {"BTC-USD": ("BTCUSD", "BTC-USD"), "AAPL": ("AAPL", "AAPL"), "BRK.B": ("BRK.B", "BRK-B"),
                 "NAFTRAC.MX": ("BMV:NAFTRAC", "NAFTRAC.MX")}
        for sym, (tv, yh) in cases.items():
            html = db.chart_links(sym)
            self.assertIn("es.tradingview.com/chart/?symbol=%s'" % tv, html)
            self.assertIn("finance.yahoo.com/quote/%s/chart'" % yh, html)
            self.assertEqual(html.count("target='_blank'"), 2)
            self.assertEqual(html.count("rel='noopener noreferrer'"), 2)
            self.assertNotIn("<script", html)


if __name__ == "__main__":
    unittest.main()
