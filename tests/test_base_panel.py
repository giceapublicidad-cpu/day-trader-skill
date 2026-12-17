import datetime
import json
import os
import tempfile
import unittest

from _load import load, plain

bp = load("trader-timemachine", "base_panel")
nt = load("trader-timemachine", "notify")
tb = load("tests", "test_baselayer")


def doc():
    bl = bp.bl
    px = {a: tb.path(k, drift=0.006) for k, a in enumerate(bl.USD + bl.MXN_ASSETS)}
    px[bl.FX] = {k: 18.0 for k in tb.months()}
    d = bl.study(px, None)
    d["choice"] = bp.choice_key(d)
    return d


class Page(unittest.TestCase):
    def test_render_has_the_decision_assets_and_record(self):
        d = doc()
        html = plain(bp.page(bp.render(d, datetime.datetime(2026, 12, 2, 12, 0))))
        self.assertIn("La decisión del mes", html)
        self.assertIn("Tendencia en 4 activos", html)
        self.assertIn("Bolsa mexicana (NAFTRAC)", html)
        self.assertIn("<svg", html)
        self.assertIn("href='acciones.html'", html)
        self.assertNotIn("<script", html)                                 # the iframe runs no JavaScript
        self.assertIn(bp.month_es(d["now"]["month"]), html)

    def test_mix_and_due(self):
        self.assertEqual(bp.mix_es({"CETES": 0.75, "SPY": 0.25}), "75 % CETES · 25 % S&P 500 (SPY)")
        self.assertTrue(bp.due(None, datetime.date(2026, 12, 2)))
        self.assertFalse(bp.due({"now": {"month": "2026-12"}}, datetime.date(2026, 12, 20)))
        self.assertTrue(bp.due({"now": {"month": "2026-11"}}, datetime.date(2026, 12, 1)))
        built = {"now": {"month": "2026-12"}, "cetes_source": "approximation"}
        self.assertTrue(bp.due(built, datetime.date(2026, 12, 20), "banxico"))   # a token was added: rebuild
        self.assertFalse(bp.due(built, datetime.date(2026, 12, 20), "approximation"))

    def test_redraws_from_base_json_when_not_due(self):
        d = doc()
        d["built"] = "2026-12-02T12:00:00Z"
        d["cetes_source"] = "approximation"
        d["now"]["month"] = "2026-12"
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "base.json"), "w", encoding="utf-8") as fh:
                json.dump({k: d[k] for k in ("now", "base", "reference", "cetes", "curves", "built", "choice",
                                              "note", "cetes_source")}, fh, default=str)
            with open(os.path.join(tmp, "base.html"), "w", encoding="utf-8") as fh:
                fh.write("old page")
            os.environ.pop("BANXICO_TOKEN", None)
            bp.main(["--site", tmp, "--cache", tmp, "--now", "2026-12-20T15:00:00Z"])
            with open(os.path.join(tmp, "base.html"), encoding="utf-8") as fh:
                html = fh.read()
        self.assertIn("La decisión del mes", html)
        self.assertIn("es.tradingview.com/chart/?symbol=SPY", html)


class Alert(unittest.TestCase):
    def base(self, month, trend, dual):
        b = {"now": {"month": month, "trend_4": trend, "dual_momentum": dual}}
        b["choice"] = bp.choice_key(b)
        return b

    def test_only_when_the_decision_changes(self):
        nov = self.base("2026-11", {"SPY": 0.5, "CETES": 0.5}, {"SPY": 1.0})
        dec = self.base("2026-12", {"SPY": 0.25, "CETES": 0.75}, {"SPY": 1.0})
        same = self.base("2027-01", {"SPY": 0.25, "CETES": 0.75}, {"SPY": 1.0})
        first = nt.base_alert(nov, None)
        self.assertIn("noviembre de 2026", first)
        self.assertNotIn("antes", first)
        text = nt.base_alert(dec, {"choice": nov["choice"], "now": nov["now"]})
        self.assertIn("diciembre de 2026", text)
        self.assertIn("75 % CETES, 25 % S&P 500 (antes: 50 % CETES, 50 % S&P 500)", text)
        self.assertNotIn("Momentum dual: 100 % S&P 500 (antes", text)         # unchanged rule: no "antes"
        self.assertIsNone(nt.base_alert(same, {"choice": dec["choice"], "now": dec["now"]}))

    def test_run_sends_it_once(self):
        with tempfile.TemporaryDirectory() as d:
            site = os.path.join(d, "site")
            os.makedirs(site)
            with open(os.path.join(site, "base.json"), "w") as fh:
                json.dump(self.base("2026-12", {"CETES": 1.0}, {"EEM": 1.0}), fh)
            state = os.path.join(d, "state.json")
            with open(state, "w") as fh:
                json.dump({"sent": [], "last_summary": "2026-12-02"}, fh)
            said = []
            now = datetime.datetime(2026, 12, 2, 12, 0)
            nt.run(site, state, now, dry_run=True, say=said.append)
            self.assertTrue(any("CAPA BASE" in s for s in said))
            said.clear()
            nt.run(site, state, now, dry_run=True, say=said.append)
            self.assertFalse(any("CAPA BASE" in s for s in said))


if __name__ == "__main__":
    unittest.main()
