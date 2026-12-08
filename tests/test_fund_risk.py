import datetime
import unittest

from _load import load

fd = load("trader-timemachine", "funds")
fr = load("trader-timemachine", "fund_risk")
fp = load("trader-timemachine", "fund_panel")


def row(vol, dd5, fxcorr=None, y3=5.0, **kw):
    return dict(dict(vol=vol, dd5=dd5, dd=dd5, fxcorr=fxcorr, y3=y3), **kw)


def port(stocks):
    return {"kind": "completa", "holdings": [dict(grouped=False, bucket="Acciones y FIBRAs", emisora=k, pct=v)
                                             for k, v in stocks.items()]}


class Levels(unittest.TestCase):
    def test_price_takes_the_higher_of_volatility_and_drop(self):
        self.assertEqual(fr.risk(row(0.4, -0.5))["level"], 1)
        self.assertEqual(fr.risk(row(0.4, -4.0))["level"], 2)        # the drop decides
        self.assertEqual(fr.risk(row(5.0, -2.0))["level"], 3)        # the volatility decides
        self.assertEqual(fr.risk(row(14.0, -30.0))["level"], 4)
        self.assertEqual(fr.risk(row(14.0, -49.0))["level"], 5)
        self.assertEqual(fr.risk(row(20.0, -10.0))["level"], 5)

    def test_boundaries(self):
        self.assertEqual(fr.level_of(1.0, fr.VOL_CUTS, True), 2)     # volatility: "less than 1 %"
        self.assertEqual(fr.level_of(5.0, fr.DD_CUTS, False), 2)     # drop: "up to 5 %"

    def test_concentration_counts_only_single_stocks(self):
        x = fr.risk(row(14.0, -30.0), port({"A": 20, "B": 15, "C": 10, "D": 8, "E": 5}))
        self.assertEqual((x["level"], x["conc"]), (5, 53))
        self.assertEqual(fr.risk(row(14.0, -30.0), port({"A": 20, "B": 15}))["level"], 4)
        bonds = {"kind": "completa", "holdings": [dict(grouped=False, bucket="Deuda", emisora="BONOS", pct=90)]}
        self.assertEqual(fr.risk(row(0.5, -0.2), bonds)["level"], 1)
        self.assertIsNone(fr.stock_top4({"kind": "top10", "holdings": []}))

    def test_dollar_and_official_rating(self):
        self.assertEqual(fr.risk(row(2.0, -3.0, fxcorr=0.8))["level"], 3)
        self.assertEqual(fr.market_risk("Aaa-bf.mx/MRA4 (AAA/4)"), 4)
        self.assertEqual(fr.market_risk("HR AAA / 3CP"), 3)
        self.assertIsNone(fr.market_risk("No Aplica"))
        x = fr.risk(row(0.5, -0.5), rating="AAA/7")
        self.assertEqual((x["level"], x["official_level"]), (4, 4))
        self.assertEqual(fr.risk(row(5.0, -10.0), rating="Aaa-bf.mx/MRA2 (AAA/2)")["level"], 3)   # lower: ignored

    def test_short_history_is_marked(self):
        self.assertTrue(fr.risk(row(0.5, -0.5, y3=None))["short"])
        self.assertIsNone(fr.risk(row(None, -1)))


class Replica(unittest.TestCase):
    def test_basket_buy_and_hold(self):
        d = [datetime.date(2026, 1, i) for i in range(1, 4)]
        prices = {"A": [(d[0], 10.0), (d[1], 11.0), (d[2], 12.0)], "B": [(d[1], 5.0), (d[2], 5.0)]}
        idx = fr.basket({"A": 75, "B": 25}, prices)
        self.assertEqual(idx[0], (d[1], 1.0))                      # starts when every ETF has a price
        self.assertAlmostEqual(idx[1][1], 0.75 * 12 / 11 + 0.25)

    def test_costs_and_pesos(self):
        m = fr.net_of_trades({"y1": 10.0, "y3": 10.0}, 0.29)
        self.assertAlmostEqual(m["y1"], 100 * (1.10 * (1 - 0.0058) - 1), places=3)
        self.assertLess(m["y3"], 10.0)
        d = datetime.date(2026, 1, 1)
        self.assertEqual(fr.in_pesos([(d, 2.0)], "USD", {"USD": [(d, 20.0)]}), [(d, 40.0)])
        self.assertEqual(fr.in_pesos([(d, 2.0)], "XYZ", {}), [])

    def test_candidates_are_the_same_etf(self):
        c = fr.candidates("VUAA", {"rics": ["VUA1.DE", "VUAA.L"]}, None)
        self.assertEqual(c, ["VUAA.MX", "VUAA.L", "VUA1.DE"])

    def test_person_series(self):
        series = {"GBMTRVBO.MX": {"op": "GBM", "name": "GBMTRV BO", "m": {"y1": 1, "jump": 1}}}
        self.assertEqual(fr.person_series("GBMTRV", "GBM", {"acc": 2.0}, series), "GBMTRVBO.MX")
        self.assertIsNone(fr.person_series("SUR-RV", "Sura", {"acc_rule": "Serie BF2: ..."}, series))

    def test_conservative_series_and_bad_data(self):
        series = {"F A.MX": {"op": "GBM", "name": "F A", "m": {"y1": 18.0, "y3": 23.0, "jump": 3}},
                  "F BE.MX": {"op": "GBM", "name": "F BE", "m": {"y1": 15.0, "y3": 20.0, "jump": 3}},
                  "F BX.MX": {"op": "GBM", "name": "F BX", "m": {"y1": 1.0, "y3": 1.0, "jump": 97}}}
        self.assertEqual(fr.conservative("GBM", "F", series)[0], "F BE.MX")
        self.assertIsNone(fr.risk(row(0.5, -97.8, jump=97.8))["level"])


class Profiles(unittest.TestCase):
    def doc(self, last):
        rows = [dict(op="GBM", fund="A", rep="A BO.MX", vol=0.5, dd5=-0.5, dd=-0.5, y1=8.0, y3=9.0, last=100.0),
                dict(op="GBM", fund="B", rep="B BO.MX", vol=14.0, dd5=-30.0, dd=-30.0, y1=20.0, y3=15.0, last=50.0)]
        series = {"A BO.MX": {"op": "GBM", "name": "A BO", "m": {"last": last[0], "y1": 8.0, "y3": 9.0, "jump": 1}},
                  "B BO.MX": {"op": "GBM", "name": "B BO", "m": {"last": last[1], "y1": 20.0, "y3": 15.0, "jump": 1}}}
        return {"returns": {"rows": rows, "series": series}, "problems": []}

    def test_past_and_paper(self):
        doc = self.doc((100.0, 50.0))
        levels = fr.risk_all(doc)
        self.assertEqual({k: v["level"] for k, v in levels.items()}, {"GBM|A": 1, "GBM|B": 4})
        groups = fr.past_by_group(doc, levels)
        past = {x["name"]: x for x in fr.profiles_past(groups)}
        self.assertIsNone(past["Bajo"]["y1"])                       # no fund at level 3: not calculated
        self.assertAlmostEqual(past["Alto"]["y1"], 0.3 * 8 + 0.7 * 20)
        p1 = fr.paper(None, doc, levels, datetime.date(2026, 12, 8))
        self.assertEqual(p1["since"], "2026-12-08")
        self.assertEqual(p1["history"][-1]["profiles"]["Alto"], 0)
        later = self.doc((101.0, 55.0))
        p2 = fr.paper(p1, later, fr.risk_all(later), datetime.date(2027, 1, 10))
        self.assertEqual(p2["since"], "2026-12-08")                 # never restarts
        self.assertAlmostEqual(p2["history"][-1]["profiles"]["Alto"], 0.3 * 1 + 0.7 * 10)
        self.assertEqual(len(p2["history"]), 2)

    def test_page(self):
        doc = self.doc((100.0, 50.0))
        doc.update(built="2026-12-08", risk=fr.risk_all(doc), replicas=[], access=[], fee_rows=[])
        groups = fr.past_by_group(doc, doc["risk"])
        doc["profiles"] = {"groups": groups, "past": fr.profiles_past(groups)}
        doc["paper"] = fr.paper(None, doc, doc["risk"], datetime.date(2026, 12, 8))
        page = fp.render_profiles(doc, {"rate": 6.2, "y1": 6.5})
        self.assertIn("No es asesoría financiera", page)
        self.assertEqual(page.count("Material educativo."), 2)    # at the top and at the end
        self.assertIn("Nivel 4 (Alto): 1 fondos", page)
        self.assertNotIn("<script", page)

    def test_old_json_without_risk_is_rebuilt(self):
        self.assertTrue(fp.due({"built": "2026-12-08", "problems": []}, datetime.date(2026, 12, 9)))
        self.assertFalse(fp.due({"built": "2026-12-08", "problems": [], "risk": {}}, datetime.date(2026, 12, 9)))


if __name__ == "__main__":
    unittest.main()
