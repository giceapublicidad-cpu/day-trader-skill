import datetime
import os
import shutil
import tempfile
import unittest

from _load import load, plain

fp = load("trader-timemachine", "fund_panel")
fc = fp.fc


def H(pct, bucket=None, tipo="", emisora="", serie="", section=None, desc=None, block="DIRECTO", calif="", grouped=False):
    h = dict(pct=pct, bucket=bucket, tipo=tipo, emisora=emisora, serie=serie, section=section, block=block,
             calif=calif, grouped=grouped)
    if desc is not None:
        h["desc"] = desc
    return h


def metrics(y1, y3, dd=-1.0, vol=1.0, jump=1.0):
    return dict(start="2018-01-02", end="2026-12-11", y1=y1, y3=y3, y5=None, dd=dd, vol=vol, jump=jump, dd5=dd)


def row(op, fund, cat, y1, y3, dd=-1.0, vol=1.0, fxcorr=0.0):
    return dict(op=op, fund=fund, rep=fund + "A.MX", cat=cat, y1=y1, y3=y3, y5=None, dd=dd, vol=vol, fxcorr=fxcorr,
                n=1, m3=1.0, end="2026-12-11")


def sample():
    debt = {"op": "GBM", "fund": "DEUDA1", "kind": "completa", "date": "30 NOVIEMBRE, 2026", "src": "https://x/d.pdf",
            "check": True, "sum_pct": 100.0, "holdings": [
                H(40, "Deuda", "M", "BONOS", "361120", "BONOS ... TASA FIJA", calif="mxAAA"),
                H(20, "Deuda", "LF", "BONDESF", "280713", "BONDES F", calif="mxAAA"),
                H(10, "Deuda", "OTROS TIPO DE VALOR 91 - CERTIFICADOS BURSÁTILES DE EMPRESAS PRIVADAS", "ORBIA", "25",
                  "CERTIFICADOS BURSÁTILES DE EMPRESAS PRIVADAS", calif="AA(mex)"),
                H(10, "Deuda", "D2SP", "PEMEX", "27", "EUROBONOS (TIPO DE CAMBIO CIERRE)"),
                H(15, "Reporto", "IM", "BPAG28", "270101", None, block="REPORTO"),
                H(5, "Otros valores", "", "", "", "OTROS VALORES", grouped=True)]}
    fof = {"op": "GBM", "fund": "MIX1", "kind": "completa", "date": "30 NOVIEMBRE, 2026", "src": "https://x/m.pdf",
           "check": True, "sum_pct": 100.0, "holdings": [
               H(50, "Otros fondos", "51", "DEUDA1", "BO", "ACCIONES DE FONDOS DE INVERSIÓN EN INSTRUMENTOS DE DEUDA"),
               H(30, "Acciones y FIBRAs", "1", "GFNORTE", "O", "ACCIONES INDUSTRIALES"),
               H(20, "ETFs", "1ISP", "VOO", "*", "TRACKS EXTRANJEROS (TIPO DE CAMBIO CIERRE)")]}
    bbva = {"op": "BBVA", "fund": "BBVAX", "kind": "top10", "date": "ficha diciembre 2026", "src": "https://x/b.pdf",
            "check": True, "sum_pct": 80.0, "holdings": [
                H(30, None, emisora="BONOS 290301", desc="Bono Gubernamental México con vencimiento en 2029", block="TOP"),
                H(10, None, emisora="Efectivo", desc="Reporto", block="TOP"),
                H(10, None, emisora="GFNORTE", desc="Grupo Financiero Banorte", block="TOP"),
                H(10, None, emisora="BBVAUS", desc="Fondo BBVA de Acciones de EE.UU.", block="TOP"),
                H(10, None, emisora="IJPAX", desc="Acciones de Japón en pesos", block="TOP"),
                H(5, None, emisora="CBU7", desc="Bonos del Tesoro de EE.UU. en dólares", block="TOP"),
                H(5, None, emisora="AMX 0129", desc="América Movil", block="TOP")]}
    rows = [row("GBM", "DEUDA1", "Deuda", 7.0, 10.0), row("GBM", "MIX1", "Mixto / deuda larga", 9.0, 8.0, -5.0, 4.0),
            row("BBVA", "BBVAX", "Mixto / deuda larga", 8.0, 7.0, -6.0, 5.0),
            row("Valmex", "VALMXA", "Renta variable", 15.0, None, -12.0, 13.0, 0.1)]
    series = {"DEUDA1A.MX": {"op": "GBM", "name": "DEUDA1 A", "m": metrics(7.0, 10.0)},
              "DEUDA1BO.MX": {"op": "GBM", "name": "DEUDA1 BO", "m": metrics(6.5, 9.5)}}
    risk = {"GBM|DEUDA1": dict(level=1, why=["volatilidad 0.5 % → 1"], short=False, conc=0, rating="", dd=1.0),
            "GBM|MIX1": dict(level=3, why=["volatilidad 4 % → 3"], short=False, conc=0, rating="", dd=5.0),
            "BBVA|BBVAX": dict(level=3, why=["volatilidad 5 % → 3"], short=False, conc=0, rating="", dd=6.0),
            "Valmex|VALMXA": dict(level=4, why=["volatilidad 13 % → 4"], short=True, conc=0, rating="", dd=12.0)}
    ports = [debt, fof, bbva]
    analysis = [dict(op=o["op"], fund=o["fund"], kind=o["kind"], date=o["date"], src=o["src"], buckets={}, npos=6,
                     grouped_pct=0, top=[], top10=100.0, top10_total=None) for o in ports]
    return {"built": "2026-12-15", "problems": [], "returns": {"rows": rows, "series": series, "ref": {}},
            "portfolios": ports, "analysis": analysis, "risk": risk, "ratings": {"GBM|DEUDA1": "AAAf/S2"},
            "fees": [dict(op="GBM", fund="DEUDA1", series="BO", total=1.05, buy=None, sell=None, src="https://x/f.pdf")],
            "fee_rows": [], "access": [], "pairs": [{"a": ["GBM", "DEUDA1"], "b": ["GBM", "MIX1"], "overlap": 30.0,
                                                     "partial": False, "common": ["BONOS"]}],
            "etf_names": {}, "profiles": {}, "paper": {}, "replicas": []}


CETES = {"rate": 7.0, "y1": 6.8, "y3": 9.0, "y5": 9.2, "to": "2026-11"}


class Names(unittest.TestCase):
    def test_file_names_are_unique_and_plain(self):
        names = [("Santander", "ST&ER-1"), ("Santander", "ST&ERPB"), ("GBM", "GMP"), ("GBM", "GMP+"),
                 ("Banorte", "NTEGUB"), ("Banorte", "NTEGUB+"), ("BBVA", "B+EDUCA")]
        files = [fc.fname(*k) for k in names]
        self.assertEqual(len(set(files)), len(files))
        self.assertEqual(fc.fname("GBM", "GMP+"), "ficha-gbm-gmpmas.html")
        self.assertEqual(fc.fname("Santander", "ST&ER-1"), "ficha-santander-styer-1.html")
        self.assertIn("href='ficha-gbm-gmpmas.html'>GMP+</a>", fc.link("GBM", "GMP+"))


class Classification(unittest.TestCase):
    def test_codes_from_the_document(self):
        doc = sample()
        hs = doc["portfolios"][0]["holdings"]
        self.assertEqual([fc.classify(h) for h in hs], ["gob", "gob", "priv", "priv", "rep", "otros"])
        self.assertTrue(fc.foreign(hs[3]))                       # D2SP: in another currency
        self.assertFalse(fc.foreign(hs[0]))

    def test_bbva_fact_sheet_uses_issuer_and_description_only(self):
        doc = sample()
        shares = fc.known_shares(doc)
        hs = doc["portfolios"][2]["holdings"]
        self.assertEqual([fc.classify(h, shares) for h in hs], ["gob", "rep", "acc", "fondos", "accd", "bond", "nc"])
        self.assertTrue(fc.foreign(hs[5]))                       # "en dólares" in the description
        self.assertFalse(fc.foreign(hs[4]))                      # "en pesos": not marked

    def test_years_to_maturity_from_the_series(self):
        ref = datetime.date(2026, 12, 15)
        self.assertAlmostEqual(fc.maturity({"serie": "361120"}, ref), 9.93, places=2)
        self.assertAlmostEqual(fc.maturity({"emisora": "BONOS 290301", "serie": ""}, ref), 2.21, places=2)
        self.assertIsNone(fc.maturity({"serie": "25"}, ref))
        self.assertIsNone(fc.maturity({"serie": "991399"}, ref))

    def test_risk_facts(self):
        doc = sample()
        f = fc.risk_facts(doc["portfolios"][0], datetime.date(2026, 12, 15))
        self.assertEqual((f["fixed"], f["floating"], f["short"], f["credit"], f["fx"]), (40, 20, 15, 20, 10))
        self.assertAlmostEqual(f["years"], 9.93, places=2)
        self.assertEqual([h["emisora"] for h in f["credit_items"]], ["ORBIA", "PEMEX"])

    def test_top10_leaves_the_rest_undetailed(self):
        doc = sample()
        comp, rest = fc.composition(doc["portfolios"][2], fc.known_shares(doc))
        self.assertEqual(rest, 20)
        self.assertEqual(comp["gob"], 30)


class Cards(unittest.TestCase):
    def setUp(self):
        self.d = fc.Data(fp, sample(), CETES)

    def test_card_shows_risk_returns_portfolio_and_links(self):
        page = plain(fc.card(self.d, ("GBM", "DEUDA1")))
        self.assertIn("Riesgo 1 de 5", page)
        self.assertIn("href='perfiles.html#nivel-1'", page)
        self.assertIn("href='perfiles.html#perfil-bajo'", page)
        self.assertIn("href='fondos.html#cat-deuda'", page)
        self.assertIn("10.0\u00a0% por año, contra 9.0\u00a0% de CETES (1.0\u00a0% más; cálculo)", page)
        self.assertIn("40\u00a0% en bonos de gobierno a tasa fija", page)
        self.assertIn("a 9.9 años en promedio", page)
        self.assertIn("AAAf/S2", page)
        self.assertIn("https://x/d.pdf", page)
        self.assertIn("1.05\u00a0%", page)                              # the BO series fee from the DICI
        self.assertIn("href='ficha-gbm-mix1.html'", page)                # similar fund
        self.assertIn("No es asesoría financiera", page)
        self.assertNotIn("<script", page)
        self.assertNotIn("\u2014", page)

    def test_fund_of_funds_links_its_funds(self):
        page = fc.card(self.d, ("GBM", "MIX1"))
        self.assertIn("href='ficha-gbm-deuda1.html'>DEUDA1</a>", page)

    def test_missing_portfolio_says_why(self):
        page = fc.card(self.d, ("Valmex", "VALMXA"))
        self.assertIn("error 403", page)
        self.assertIn("Sin cartera: no se puede medir.", page)

    def test_index_lists_every_fund(self):
        page = fc.index(self.d)
        for k in self.d.funds:
            self.assertIn(fc.fname(*k), page)
        self.assertIn("1 sin cartera", page)


class Profiles(unittest.TestCase):
    def test_equal_weights_one_level_open_and_coverage(self):
        d = fc.Data(fp, sample(), CETES)
        comp, rest = d.comp_open(("GBM", "MIX1"))               # half of it is DEUDA1
        self.assertAlmostEqual(comp["gob"], 30.0)
        self.assertNotIn("fondos", comp)
        mixes = {m["name"]: m for m in fc.profile_mix(d)}
        bajo = mixes["Bajo"]                                     # 80 % levels 1-2 (DEUDA1), 20 % level 3 (MIX1, BBVAX)
        self.assertAlmostEqual(bajo["known"], 80 + 10 + 10 * 0.8)
        self.assertEqual(len(bajo["funds"]), 3)
        html = "".join(fc.render_profile_mix(d))
        self.assertIn("id='perfil-bajo'", html)
        self.assertIn("href='ficha-bbva-bbvax.html'", html)


class Pages(unittest.TestCase):
    def test_fund_tables_link_to_the_cards_and_write_removes_stale_ones(self):
        doc = sample()
        ret = fp.render_returns(doc, CETES)
        self.assertIn("href='ficha-gbm-deuda1.html'", ret)
        self.assertIn("id='cat-deuda'", ret)
        prof = fp.render_profiles(doc, CETES)
        self.assertIn("id='nivel-1'", prof)
        self.assertIn("id='composicion'", prof)
        site = tempfile.mkdtemp()
        try:
            open(os.path.join(site, "ficha-old-gone.html"), "w").close()
            self.assertEqual(fc.write(fp._me(), doc, CETES, site), 4)
            files = sorted(os.listdir(site))
            self.assertNotIn("ficha-old-gone.html", files)
            self.assertIn("fichas.html", files)
            self.assertIn("ficha-valmex-valmxa.html", files)
        finally:
            shutil.rmtree(site)


class Matching(unittest.TestCase):
    """Portfolios without a returns row: matched by key only, and the page says what Yahoo has."""

    def test_legal_names_resolve_to_the_document_name(self):
        fd = fp.fd
        known = {"FMSKIN", "GMP", "GMP+", "BBVARV", "BBVARVE"}
        self.assertEqual(fd.fund_name("FMSKINBO.MX", "Gbm 118, S.A. De C.V., Fondo De Inversion", known), "FMSKIN")
        self.assertEqual(fd.fund_name("GMP+BE.MX", "GBM Retorno Absoluto, S.A. DE C.V., F.I.R.V.", known), "GMP+")
        self.assertEqual(fd.fund_name("GMPBE.MX", "Gbm 115, S.A. De C.V.", known), "GMP")
        self.assertEqual(fd.fund_name("BBVARVE.MX", "BBVARV E", known), "BBVARV")          # Yahoo's own split wins
        self.assertEqual(fd.fund_name("BBVARVEB.MX", "Fondo BBVA Bancomer Eurotop S.A. de C.V.", known), "BBVARVE")
        self.assertEqual(fd.fund_name("NTEINT+E1S.MX", "Fondo Banorte 34, S.A. De C.V.", known), "NTEINT+E1S")
        self.assertEqual(fd.fund_name("XLONGSERIESNAME.MX", "Fondo X, S.A.", {"X"}), "XLONGSERIESNAME")
        self.assertEqual(fd.fund_name("GBMCASHA.MX", "GBM Liquidez En Dolares, S.A."), "GBM")   # old rule kept
        self.assertEqual(fd.series_fund("GMPBE.MX", {"name": "Gbm 115, S.A.", "fund": "GMP"}), "GMP")

    def test_the_reason_comes_from_the_search(self):
        doc = sample()
        doc["portfolios"].append(dict(doc["portfolios"][0], fund="FMSKIN"))
        doc["portfolios"].append(dict(doc["portfolios"][0], fund="GBMMOD"))
        doc["portfolios"].append(dict(doc["portfolios"][0], op="BBVA", fund="BBVARVE"))
        doc["returns"]["series"].update({
            "FMSKINBO.MX": {"op": "GBM", "name": "Gbm 118, S.A. De C.V.", "fund": "FMSKIN", "m": None},
            "BBVARVE.MX": {"op": "BBVA", "name": "BBVARV E", "fund": "BBVARV", "m": metrics(1.0, 2.0)}})
        d = fc.Data(fp, doc, CETES)
        why = dict(fc.unmatched(d))
        self.assertIn("lista 1 serie de este fondo (FMSKINBO), pero no publica sus precios", why[("GBM", "FMSKIN")])
        self.assertIn("no lista series con el nombre GBMMOD", why[("GBM", "GBMMOD")])
        self.assertIn("BBVARVE es la serie E de BBVARV", why[("BBVA", "BBVARVE")])
        self.assertEqual(fc.legal_name(d, ("GBM", "FMSKIN")), "Gbm 118, S.A. De C.V.")
        html = "".join(fc.render_unmatched(d))
        self.assertIn("href='ficha-gbm-fmskin.html'", html)
        self.assertIn("Gbm 118, S.A. De C.V.", fc.card(d, ("GBM", "FMSKIN")))
        self.assertIn("Carteras sin precios", fp.render_portfolios(doc))

    def test_old_data_without_fund_names_is_rebuilt(self):
        prev = {"built": "2026-12-15", "problems": [], "risk": {}, "returns": {"series": {"A.MX": {"name": "A B"}}}}
        self.assertTrue(fp.due(prev, datetime.date(2026, 12, 18)))
        prev["returns"]["series"]["A.MX"]["fund"] = "A"
        self.assertFalse(fp.due(prev, datetime.date(2026, 12, 18)))


if __name__ == "__main__":
    unittest.main()
