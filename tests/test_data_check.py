"""A daily candle that Yahoo lists without a close: kept out of the data, and said on the pages and alerts."""

import datetime
import json
import unittest

from _load import load

ly = load("trader-timemachine", "layers")
db = load("trader-timemachine", "dashboard")
nt = load("trader-timemachine", "notify")
sp = load("trader-timemachine", "summary_panel")


def chart(closes, start):
    """A crypto chart: one bar a day at 00:00 UTC; None = a day Yahoo listed without a price."""
    ts, q = [], {"open": [], "high": [], "low": [], "close": [], "volume": []}
    for k, c in enumerate(closes):
        d = start + datetime.timedelta(days=k)
        ts.append(int((datetime.datetime(d.year, d.month, d.day) - datetime.datetime(1970, 1, 1)).total_seconds()))
        for f in ("open", "high", "low", "close"):
            q[f].append(c)
        q["volume"].append(None if c is None else 1.0)
    return json.dumps({"chart": {"result": [{"meta": {"gmtoffset": 0, "dataGranularity": "1d"}, "timestamp": ts,
                                             "indicators": {"quote": [q]}}]}})


NOW = datetime.datetime(2026, 12, 16, 0, 34)          # just after the crypto day of Dec 15 closed


class EmptyCandle(unittest.TestCase):
    def test_bars_list_finished_days_without_a_close(self):
        b = ly.bars_from_chart(chart([1.0, 2.0, 3.0, None, 4.0], datetime.date(2026, 12, 12)), "BTC-USD", NOW)
        self.assertEqual(b["d"][-1], datetime.date(2026, 12, 14))             # Dec 16 is still moving
        self.assertEqual(b["empty_after"], [datetime.date(2026, 12, 15)])
        ok = ly.bars_from_chart(chart([1.0, 2.0, 3.0, 3.5, 4.0], datetime.date(2026, 12, 12)), "BTC-USD", NOW)
        self.assertEqual(ok["d"][-1], datetime.date(2026, 12, 15))
        self.assertEqual(ok["empty_after"], [])

    def test_check_and_note(self):
        late = ly.bars_from_chart(chart([1.0, 2.0, 3.0, None, 4.0], datetime.date(2026, 12, 12)), "BTC-USD", NOW)
        fine = ly.bars_from_chart(chart([1.0, 2.0, 3.0, 3.5, 4.0], datetime.date(2026, 12, 12)), "ETH-USD", NOW)
        chk = db.data_check({"BTC-USD": late, "ETH-USD": fine}, NOW)
        self.assertEqual(chk, {"expected": "2026-12-15", "behind": {"BTC-USD": "2026-12-14"},
                               "yahoo_empty": ["2026-12-15"]})
        note = db.data_note(chk, 14)
        self.assertIn("vela del 2026-12-15 vacía", note)
        self.assertIn("1 de 14 criptomonedas (BTC)", note)
        self.assertIn("(2026-12-14)", note)
        self.assertIsNone(db.data_note(db.data_check({"ETH-USD": fine}, NOW), 14))
        missing = db.data_check({"BTC-USD": dict(late, empty_after=[])}, NOW)
        self.assertIn("todavía no publica", db.data_note(missing, 1))
        self.assertIn("todas las criptomonedas", db.data_note(missing, 1))

    def test_alert_summary_and_decision_page_say_it(self):
        chk = {"expected": "2026-12-15", "behind": {"BTC-USD": "2026-12-14"}, "yahoo_empty": ["2026-12-15"]}
        dash = {"coins": [{"symbol": "BTC-USD", "verdict": "WAIT"}], "data_check": chk}
        t = nt.summary_text(dash, None, NOW)
        self.assertIn("Datos atrasados: Yahoo publicó vacía la vela del 2026-12-15 para 1 de 1", t)
        page = sp.render_summary({"dashboard": dash}, {}, {}, {}, [], NOW)
        self.assertIn("Datos atrasados:", page)
        self.assertNotIn("Datos atrasados", nt.summary_text(dict(dash, data_check={"behind": {}}), None, NOW))


if __name__ == "__main__":
    unittest.main()
