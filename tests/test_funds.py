import datetime
import json
import os
import shutil
import tempfile
import unittest

from _load import FIX, load

fd = load("trader-timemachine", "funds")
fp = load("trader-timemachine", "fund_panel")


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as fh:
        return fh.read()


class Portfolios(unittest.TestCase):
    """The parsers copy the published documents; a portfolio counts only if it adds up."""

    def test_gbm_portfolio_pdf(self):
        h, date = fd.parse_portfolio_pdf(fixture("funds_cartera_gbm_GBMTRV.txt"), True)
        self.assertEqual(date, "30 NOVIEMBRE, 2026")
        self.assertEqual(h[0]["emisora"], "VUAA")
        self.assertEqual(h[0]["pct"], 47.7)
        self.assertIn("TRACKS", h[0]["section"])
        self.assertTrue(fd.check(dict(kind="completa", holdings=h))["check"])

    def test_sura_portfolio_pdf(self):
        h, date = fd.parse_portfolio_pdf(fixture("funds_cartera_sura_SUR2050.txt"), False)
        self.assertEqual(date, "30-Nov-26")
        self.assertEqual((h[0]["emisora"], h[0]["serie"], h[0]["pct"]), ("SURGLOB", "BFF", 20.27))
        self.assertAlmostEqual(sum(x["pct"] for x in h), 100, delta=0.5)

    def test_valmex_page(self):
        h, date = fd.parse_valmex_portfolio(fixture("funds_cartera_valmex.html"))
        self.assertEqual(date, "30 de noviembre de 2026")
        self.assertTrue(h[0]["grouped"])                     # "OTROS" has no issuer
        self.assertEqual(h[1]["emisora"], "NGG")
        self.assertAlmostEqual(sum(x["pct"] for x in h), 100, delta=0.5)

    def test_bbva_top10(self):
        txt = fixture("funds_ficha_bbva_bbvarv.txt")
        rows, total = fd.bbva_top10(txt)
        self.assertEqual(len(rows), 10)
        self.assertEqual(rows[0], {"emisora": "GFNORTE", "desc": "Grupo Financiero Banorte", "pct": 11.5})
        self.assertEqual(total, 75.9)
        self.assertEqual(fd.bbva_fund_name(txt, "x"), "BBVARV")
        h = [dict(pct=r["pct"]) for r in rows]
        self.assertTrue(fd.check(dict(kind="top10", top10_total=total, holdings=h))["check"])

    def test_sheet_with_only_a_chart(self):
        self.assertEqual(fd.bbva_top10("Rendimientos\nnada"), (None, None))

    def test_a_portfolio_that_does_not_add_up_fails(self):
        self.assertFalse(fd.check(dict(kind="completa", holdings=[dict(pct=60.0), dict(pct=30.0)]))["check"])

    def test_buckets_and_overlap(self):
        a = dict(op="GBM", fund="A", date="d", kind="completa", src="u", holdings=[
            fd._hold("DIRECTO", "TRACKS EXTRANJEROS", "1ISP", "VUAA", "N", "", 1, 70.0, False),
            fd._hold("DIRECTO", "ACCIONES INDUSTRIALES", "1", "WALMEX", "*", "", 1, 20.0, False),
            fd._hold("REPORTO", None, "BI", "CETES", "270101", "", 1, 10.0, False)])
        b = dict(op="Valmex", fund="B", date="d", kind="completa", src="u", holdings=[
            fd._hold("DIRECTO", None, "1ISP", "VUAA", "N", "", 1, 60.0, False),
            fd._hold("DIRECTO", None, "ZZ", "X", "1", "", 1, 40.0, False)])
        out, pairs, codes = fd.analyze([a, b], [])
        self.assertEqual(out[0]["buckets"], {"ETFs": 70.0, "Acciones y FIBRAs": 20.0, "Reporto": 10.0})
        self.assertEqual(out[1]["buckets"], {"ETFs": 60.0, "Código ZZ": 40.0})   # code learned from GBM
        self.assertEqual(pairs[0]["overlap"], 60.0)
        self.assertEqual(pairs[0]["common"], ["VUAA"])

    def test_look_through_one_level(self):
        sub = dict(op="Sura", fund="SUB", date="d", kind="completa", src="u", holdings=[
            fd._hold("DIRECTO", "TRACKS EXTRANJEROS", "1ISP", "VT", "", "", 1, 50.0, False),
            fd._hold("DIRECTO", "BONOS", "M", "MBONO", "1", "", 1, 50.0, False)])
        top = dict(op="Sura", fund="TOP", date="d", kind="completa", src="u", holdings=[
            fd._hold("DIRECTO", "ACCIONES DE FONDOS DE INVERSIÓN", "52", "SUB", "BFF", "", 1, 100.0, False)])
        out, _, _ = fd.analyze([sub, top], [])
        self.assertEqual(out[1]["lookthrough"], {"ETFs": 50.0, "Deuda": 50.0})


class Fees(unittest.TestCase):
    def test_gbm_dici(self):
        t = fixture("funds_dici_gbm_GBMTRV.txt")
        self.assertEqual(fd.gbm_fees("GBMTRV", t), [dict(op="GBM", fund="GBMTRV", series="BO", total=2.0593,
                                                          buy=0.75, sell=0.75)])
        self.assertEqual(fd.gbm_rep(t), "BO")

    def test_sura_dici_and_series(self):
        t = fixture("funds_dici_sura_SUR-RV.txt")
        fees, rep = fd.sura_fees("SUR-RV", t)
        self.assertEqual([(x["series"], x["total"]) for x in fees], [("BF0", 0.9556), ("BF1", 3.1926)])
        self.assertEqual(rep, "BFE")
        ser = fd.sura_series("SUR-RV", t)
        self.assertEqual(ser[1]["series"], "BF1")
        self.assertEqual(ser[1]["adq"], "Personas Físicas")
        self.assertIn("$1'000,000.00", ser[1]["cond"])

    def test_valmex_ratios(self):
        v = fd.valmex_fees(fixture("funds_razones_valmex.txt"), "src")
        self.assertEqual((v[0]["fund"], v[0]["series"], v[0]["total"]), ("BX+0", "A", 0.8218))

    def test_etf_cost_maps(self):
        ish = fd.ishares_map(json.dumps({"1": {"localExchangeTicker": "MCHI", "aladdinFundTicker": "I-MCHI",
                                                "fees": {"r": 0.59}, "fundName": "iShares MSCI China ETF"},
                                          "2": {"localExchangeTicker": "NOFEE", "fees": {}}}))
        self.assertEqual(ish["MCHI"]["fee"], 0.59)
        self.assertNotIn("NOFEE", ish)
        vg = fd.vanguard_map({"data": {"funds": [{"profile": {
            "fundFullName": "Vanguard S&P 500 UCITS ETF", "identifiers": [],
            "listings": [{"identifiers": [{"altIdCode": "TIDM", "altIdValue": "VUAA"}, {"altIdCode": "RIC",
                                                                                         "altIdValue": "VUAA.L"}]}],
            "feesAndExpenses": {"feesAndExpensesType": [{"expenseType": [{"code": "ADJEXPRTPC", "value": 0.07}]}]}}}]}})
        self.assertEqual(vg, {"VUAA": {"name": "Vanguard S&P 500 UCITS ETF", "fee": 0.07, "src": "Vanguard México",
                                       "rics": ["VUAA.L"]}})

    def test_fee_rows_and_access(self):
        port = dict(op="GBM", fund="F", date="d", kind="completa", src="u", holdings=[
            fd._hold("DIRECTO", "TRACKS EXTRANJEROS", "1ISP", "VUAA", "N", "", 1, 80.0, False),
            fd._hold("DIRECTO", "TRACKS EXTRANJEROS", "1ISP", "ZZZ", "N", "", 1, 20.0, False)])
        an, _, codes = fd.analyze([port], [])
        fees = [dict(op="GBM", fund="F", series="BO", total=2.0, buy=0.75, sell=0.75),
                dict(op="GBM", fund="F", series="BE", total=1.0), dict(op="GBM", fund="F", series="X", total=0.0)]
        rows = fd.fee_rows(an, [port], fees, {"GBM|F": "BO"}, {"VUAA": {"name": "S&P", "fee": 0.07, "src": "V"}}, codes)
        r = rows[0]
        self.assertEqual((r["rep_fee"], r["min"], r["max"], r["etf_w"], r["etf_known"]), (2.0, 1.0, 2.0, 100.0, 80.0))
        self.assertAlmostEqual(r["etf_cost_on_known"], 0.07)
        self.assertIsNone(r["etf_items"]["ZZZ"]["fee"])            # unknown cost stays unknown
        acc = fd.access(rows, fees, [])[0]
        self.assertEqual(acc["acc"], 2.0)
        self.assertEqual(acc["acc_rule"], fd.GBM_RULE)
        self.assertEqual(acc["alts"], [["BE (plan personal de retiro)", 1.0]])
        self.assertEqual((acc["pf_min"], acc["pf_max"]), (2.0, 2.0))   # retirement series stay out of the range


class Returns(unittest.TestCase):
    def px(self, days, step):
        d0 = datetime.date(2020, 1, 1)
        return [(d0 + datetime.timedelta(days=i), 100 * (1 + step) ** i) for i in range(days)]

    def test_metrics_and_category(self):
        px = self.px(2000, 0.0002)
        m = fd.metrics(px, [(d, 20.0) for d, _ in px])
        self.assertAlmostEqual(m["y1"], 100 * (1.0002 ** 365 - 1), places=2)
        self.assertEqual(m["dd"], 0)
        self.assertEqual(fd.category(m), "Deuda")
        self.assertEqual(fd.category(dict(m, fxcorr=0.8)), "Dólar/internacional")
        self.assertEqual(fd.category(dict(m, vol=5)), "Mixto / deuda larga")
        self.assertEqual(fd.category(dict(m, vol=12)), "Renta variable")
        self.assertIsNone(fd.metrics(px[:10], []))

    def test_group_drops_stale_series_and_avoids_glitches(self):
        m = lambda start, end, jump, y1: dict(start=start, end=end, jump=jump, y1=y1, y3=None, y5=None, m3=None,
                                              dd=-1, vol=1, fxcorr=None)
        series = {"GBMF BO.MX": {"op": "GBM", "name": "GBMF BO", "m": m("2015-01-01", "2026-12-01", 40, 9)},
                  "GBMF BE.MX": {"op": "GBM", "name": "GBMF BE", "m": m("2016-01-01", "2026-12-01", 1, 8)},
                  "OLD BO.MX": {"op": "GBM", "name": "OLD BO", "m": m("2015-01-01", "2025-01-01", 1, 5)}}
        rows = fd.group(series, datetime.date(2026, 12, 8))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["rep"], "GBMF BE.MX")
        self.assertTrue(rows[0]["glitch"])
        self.assertEqual((rows[0]["y1min"], rows[0]["y1max"]), (8, 9))

    def test_operator_prefixes(self):
        self.assertTrue(fd.matches_operator("ST&ER-D B.MX", fd.PREFIXES["Santander"]))
        self.assertFalse(fd.matches_operator("GBMTRV BO", fd.PREFIXES["GBM"]))


def sample_doc():
    port = dict(op="GBM", fund="GBMTRV", date="30 NOVIEMBRE, 2026", kind="completa", src="https://x/c.pdf",
                holdings=[fd._hold("DIRECTO", "TRACKS EXTRANJEROS", "1ISP", "VUAA", "N", "", 1, 100.0, False)])
    row = dict(op="GBM", fund="GBMTRV", rep="GBMTRV BO.MX", n=2, cat="Renta variable", glitch=False, y1min=20,
               y1max=21, start="2018-01-01", end="2026-12-07", m3=30.0, y1=21.0, y3=18.5, y5=12.0, dd=-25.0,
               jump=4.0, vol=14.0, fxcorr=0.2)
    an, pairs, codes = fd.analyze([port], [row])
    fees = [dict(op="GBM", fund="GBMTRV", series="BO", total=2.0593, buy=0.75, sell=0.75, src="https://x/d.pdf")]
    etf = {"VUAA": {"name": "Vanguard S&P 500 UCITS ETF", "fee": 0.07, "src": "Vanguard México"}}
    fr = fd.fee_rows(an, [port], fees, {"GBM|GBMTRV": "BO"}, etf, codes)
    return {"built": "2026-12-08", "problems": ["carteras Valmex: HTTP 403"], "sources": {},
            "returns": {"series": {"GBMTRV BO.MX": {"fund": "GBMTRV"}}, "rows": [row],
                        "ref": {"usdmxn_y1_pct": 9.4, "usdmxn_m3_pct": 17.6, "fx_date": "2026-12-07"}},
            "portfolios": [port], "analysis": an, "pairs": pairs, "fees": fees, "etf": etf,
            "etf_names": {"VUAA": {"sym": "VUAA.L", "name": "Vanguard S&P 500"}}, "fee_rows": fr,
            "access": fd.access(fr, fees, []), "trade_pct": fd.TRADE_PCT}


class Pages(unittest.TestCase):
    def test_pages_render_in_spanish_with_sources(self):
        doc = sample_doc()
        ret = fp.render_returns(doc, {"rate": 6.2, "y1": 6.52})
        self.assertIn("GBMTRV", ret)
        self.assertIn("carteras Valmex: HTTP 403", ret)          # failures are shown, not hidden
        self.assertIn("No es asesoría financiera", ret)
        car = fp.render_portfolios(doc)
        self.assertIn("VUAA 100.0\u00a0%", car)
        self.assertIn("https://x/c.pdf", car)
        com = fp.render_fees(doc)
        self.assertIn("2.06\u00a0%", com)
        self.assertIn("0.07\u00a0%", com)
        self.assertIn(fd.GBM_RULE, com)
        # $100,000 x 2.0593 % x 1 year - 2 x 0.29 % = $1,479 (the calculation is labeled as one)
        self.assertIn("$1,479", com)
        for page in (ret, car, com):
            self.assertNotIn("<script", page)
            self.assertIn("href='dividendos.html'", page)
            self.assertIn("Fondos: ", page)

    def test_restored_sections(self):
        doc = sample_doc()
        rows = [dict(op="GBM", fund="D1", cat="Deuda", y1=9.0, y3=10.5, dd=-1.0, m3=8.0, n=1),
                dict(op="GBM", fund="D2", cat="Deuda", y1=7.5, y3=10.0, dd=-0.5, m3=40.0, n=3, y1min=6.0, y1max=9.5),
                dict(op="Sura", fund="RV", cat="Renta variable", y1=20.0, y3=15.0, dd=-30.0, m3=5.0, n=1)]
        main = "".join(fp.main_points(rows, {"y1": 6.8}))
        self.assertIn("Lo principal", main)
        self.assertIn("7.5\u00a0% a 9.0\u00a0% en 12 meses", main)      # the best debt funds, as computed
        self.assertIn("CETES en 12 meses: 6.80\u00a0%", main)
        self.assertIn("1 fondos", main)                                   # one fund with 30 % or more "annualized"
        self.assertIn("D2 de 6.0\u00a0% a 9.5\u00a0%", main)
        ops = fp.by_operator(rows)
        self.assertIn("D1 10.5\u00a0%", ops)
        self.assertIn("RV 15.0\u00a0%", ops)
        car = fp.render_portfolios(doc)
        self.assertIn("Comprobación", car)
        self.assertIn("href='comisiones.html'", car)
        com = fp.render_fees(doc)
        self.assertIn("Lo que dicen los documentos sobre las series", com)
        self.assertIn("Fondos con 60 % o más en ETFs", com)
        self.assertIn(fd.GBM_GUIDE, com)

    def test_rebuild_schedule(self):
        prev = {"built": "2026-12-08", "problems": [], "risk": {}}
        self.assertFalse(fp.due(prev, datetime.date(2026, 12, 20)))
        self.assertFalse(fp.due(prev, datetime.date(2027, 1, 5)))     # waits for the month's documents
        self.assertTrue(fp.due(prev, datetime.date(2027, 1, 10)))
        self.assertTrue(fp.due(dict(prev, problems=["x"]), datetime.date(2026, 12, 15)))
        self.assertTrue(fp.due(None, datetime.date(2026, 12, 8)))

    def test_main_redraws_without_network(self):
        site = tempfile.mkdtemp()
        try:
            with open(os.path.join(site, "fondos.json"), "w", encoding="utf-8") as fh:
                json.dump(dict(sample_doc(), problems=[], risk={}), fh)
            self.assertEqual(fp.main(["--site", site, "--today", "2026-12-20"]), 0)
            for name in ("fondos.html", "carteras.html", "comisiones.html"):
                self.assertTrue(os.path.exists(os.path.join(site, name)))
        finally:
            shutil.rmtree(site)


if __name__ == "__main__":
    unittest.main()
