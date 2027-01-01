import datetime
import unittest

from _load import load

ip = load("trader-timemachine", "insider_panel")
D = datetime.date

INDEX = """Description:           Daily Index of EDGAR Dissemination Feed by Form Type
Form Type   Company Name                                                  CIK         Date Filed  File Name
---------------------------------------------------------------------------------------------------------------
3                Somebody                                                      111         20261125    edgar/data/111/0000000000-26-000001.txt
4                10X Fund, L.P.                                                1453356     20261125    edgar/data/1453356/0001493152-26-054288.txt
4                Big Corp Inc.                                                 320193      20261125    edgar/data/320193/0000320193-26-000099.txt
4/A              Big Corp Inc.                                                 320193      20261125    edgar/data/320193/0000320193-26-000100.txt
"""


def form4(code="P", ad="A", shares="1000", price="50", title="Chief Executive Officer", officer="1", director="0",
          doc_type="4", symbol="BIG"):
    return """<SEC-DOCUMENT>junk<XML>
<ownershipDocument>
 <documentType>%s</documentType>
 <issuer><issuerCik>0000320193</issuerCik><issuerName>Big Corp Inc.</issuerName>
  <issuerTradingSymbol>%s</issuerTradingSymbol></issuer>
 <reportingOwner>
  <reportingOwnerId><rptOwnerCik>0000999</rptOwnerCik><rptOwnerName>Doe Jane</rptOwnerName></reportingOwnerId>
  <reportingOwnerRelationship><isDirector>%s</isDirector><isOfficer>%s</isOfficer>
   <officerTitle>%s</officerTitle></reportingOwnerRelationship>
 </reportingOwner>
 <aff10b5One>0</aff10b5One>
 <nonDerivativeTable>
  <nonDerivativeTransaction>
   <transactionCoding><transactionCode>%s</transactionCode></transactionCoding>
   <transactionAmounts>
    <transactionShares><value>%s</value></transactionShares>
    <transactionPricePerShare><value>%s</value></transactionPricePerShare>
    <transactionAcquiredDisposedCode><value>%s</value></transactionAcquiredDisposedCode>
   </transactionAmounts>
  </nonDerivativeTransaction>
 </nonDerivativeTable>
</ownershipDocument></XML></SEC-DOCUMENT>""" % (doc_type, symbol, director, officer, title, code, shares, price, ad)


class Parse(unittest.TestCase):
    def test_index_keeps_form_4_only(self):
        rows = ip.parse_index(INDEX)
        self.assertEqual(rows, [("4", 1453356, "edgar/data/1453356/0001493152-26-054288.txt"),
                                ("4", 320193, "edgar/data/320193/0000320193-26-000099.txt")])

    def test_form4_purchase(self):
        p = ip.parse_form4(form4())
        self.assertEqual((p["symbol"], p["value"], p["price"], p["plan"]), ("BIG", 50000.0, 50.0, False))
        self.assertEqual(p["owners"], [("0000999", "Doe Jane", "ceo_cfo")])

    def test_form4_not_a_purchase(self):
        sale = ip.parse_form4(form4(code="S", ad="D"))                     # a sale: kept as context
        self.assertEqual((sale["value"], sale["sale_value"], sale["price"]), (0.0, 50000.0, None))
        self.assertIsNone(ip.parse_form4(form4(code="M")))                   # an option exercise
        self.assertIsNone(ip.parse_form4(form4(price="0")))                  # no price: a grant
        self.assertIsNone(ip.parse_form4(form4(doc_type="3")))
        self.assertIsNone(ip.parse_form4("no xml here"))
        self.assertIsNone(ip.parse_form4(form4(shares="1e12")))              # a typo worth trillions

    def test_roles(self):
        self.assertEqual(ip.parse_form4(form4(title="EVP", officer="1"))["owners"][0][2], "officer")
        self.assertEqual(ip.parse_form4(form4(title="", officer="0", director="1"))["owners"][0][2], "director")
        self.assertEqual(ip.parse_form4(form4(title="", officer="0"))["owners"][0][2], "owner")
        self.assertEqual(ip.parse_form4(form4(title="Director of Procurement"))["owners"][0][2], "officer")


class Log(unittest.TestCase):
    def log(self):
        L = ip.new_log()
        L["pool"] = {"date": "2026-11-20", "symbols": {"BIG": 320193}}
        return L

    def test_one_event_per_stock_and_day_inside_the_pool(self):
        L = self.log()
        p1 = dict(ip.parse_form4(form4()), filed="2026-11-25", file="f1")
        p2 = dict(ip.parse_form4(form4(title="", officer="0", director="1")), filed="2026-11-25", file="f2")
        p2["owners"] = [("0000888", "Roe John", "director")]
        out = dict(ip.parse_form4(form4(symbol="TINY")), filed="2026-11-25", file="f3")
        self.assertEqual(ip.add_events(L, [p1, p2, p1, out]), 1)
        e = L["events"][0]
        self.assertEqual((e["symbol"], e["value"], len(e["insiders"]), e["filings"]), ("BIG", 100000.0, 2, ["f1", "f2"]))
        self.assertEqual(ip.add_events(L, [p1]), 0)                          # already there

    def test_sales_are_context_apart_from_purchases(self):
        L = ip.new_log()
        L["pool"]["symbols"] = {"BIG": 320193}
        buy = dict(ip.parse_form4(form4()), filed="2026-11-25", file="f1")
        sale = dict(ip.parse_form4(form4(code="S", ad="D", shares="40000", title="", officer="0", director="1")),
                    filed="2026-11-26", file="f2")
        plan = dict(ip.parse_form4(form4(code="S", ad="D", shares="1000").replace(
            "<aff10b5One>0</aff10b5One>", "<aff10b5One>1</aff10b5One>")), filed="2026-11-26", file="f3")
        self.assertEqual(ip.add_events(L, [buy, sale, plan]), 1)              # the sales are not purchases
        self.assertEqual(ip.add_sales(L, [buy, sale, plan, sale], D(2026, 11, 27)), 1)
        self.assertEqual(L["sales_since"], "2026-11-25")
        row = L["sales"][0]
        self.assertEqual((row["voluntary"], row["plan"], row["sellers"]), (2000000.0, 50000.0, [["Doe Jane", "director"]]))
        a = ip.activity(L, D(2026, 11, 27))["BIG"]
        self.assertEqual((a["buy_value"], a["sales_value"], a["plan_value"]), (50000.0, 2000000.0, 50000.0))
        self.assertEqual(ip.balance(a), "más ventas")
        html = ip.render(L, datetime.datetime(2026, 11, 27, 12, 0))
        self.assertIn("Compras y ventas juntas", html)
        self.assertIn("Es contexto, no una señal", html)
        self.assertIn("2,000,000", html)
        ip.add_sales(L, [], D(2027, 6, 1))                                  # old rows are dropped
        self.assertEqual(L["sales"], [])

    def test_page_before_any_sale_is_read(self):
        L = ip.new_log()
        self.assertIn("se empiezan a registrar", ip.render(L, datetime.datetime(2026, 11, 27, 12, 0)))

    def test_settle_against_spy(self):
        L = self.log()
        ip.add_events(L, [dict(ip.parse_form4(form4()), filed="2026-01-02", file="f1")])
        d0 = D(2026, 1, 2)
        ds = [d0 + datetime.timedelta(days=k) for k in range(120)]
        ds = [d for d in ds if d.weekday() < 5]
        n = len(ds)
        stock = {"d": ds, "o": [100.0] * n, "c": [100.0 + k for k in range(n)]}
        spy = {"d": ds, "o": [100.0] * n, "c": [100.0 + k / 2.0 for k in range(n)]}
        ip.settle(L, lambda s: stock, spy, ds[-1])
        e = L["events"][0]
        self.assertEqual(e["entry"], {"date": ds[1].isoformat(), "price": 100.0})
        o = e["out"]["20"]
        self.assertEqual((o["ret"], o["spy"]), (20.0, 10.0))
        self.assertAlmostEqual(o["excess"], 20.0 - 10.0 - ip.COST_PCT)
        self.assertIn("60", e["out"])
        r = ip.record(L, 20)
        self.assertEqual((r["n"], r["beat"]), (1, 1.0))
        self.assertEqual(ip.record(ip.new_log(), 20), {"n": 0})

    def test_page(self):
        L = self.log()
        ip.add_events(L, [dict(ip.parse_form4(form4()), filed="2026-11-25", file="f1")])
        L["days_read"] = ["2026-11-25"]
        html = ip.page(ip.render(L, datetime.datetime(2026, 11, 29, 20, 0)))
        for text in ("Compras de directivos", "BIG", "CEO/CFO", "pendiente", "En observación", "noindex",
                     "index.html", "No es asesoría financiera"):
            self.assertIn(text, html)
        self.assertNotIn("<script", html)

    def test_business_days(self):
        self.assertEqual(ip.business_days(D(2026, 11, 27), D(2026, 11, 30)), [D(2026, 11, 27), D(2026, 11, 30)])



class Improvements(unittest.TestCase):
    def bars(self, closes, start=D(2025, 1, 1)):
        ds, d = [], start
        while len(ds) < len(closes):
            if d.weekday() < 5:
                ds.append(d)
            d += datetime.timedelta(days=1)
        return {"d": ds, "o": list(closes), "c": list(closes)}

    def test_market_context(self):
        up = self.bars([100.0 * 1.001 ** k for k in range(500)])
        m = ip.market_context(up, {"c": [12.0]})
        self.assertEqual((m["trend"], m["vix"], m["vix_level"]), ("up", 12.0, "calm"))
        self.assertGreater(m["y1_pct"], 0)
        self.assertEqual(m["y1_drawdown_pct"], 0.0)
        last = up["d"][-1]
        first_of_year = next(k for k, d in enumerate(up["d"]) if d.year == last.year)
        self.assertAlmostEqual(m["ytd_pct"], round((up["c"][-1] / up["c"][first_of_year - 1] - 1) * 100, 2))
        down = self.bars([100.0 * 0.999 ** k for k in range(500)])
        m = ip.market_context(down, None)
        self.assertEqual(m["trend"], "down")
        self.assertNotIn("vix", m)
        self.assertLess(m["y1_drawdown_pct"], -20)

    def test_highlight_and_curve(self):
        x = {"value": 2e6, "insiders": [["A", "ceo_cfo"], ["B", "director"]]}
        self.assertEqual(ip.highlight(x), ["1M+", "2 directivos", "CEO/CFO"])
        self.assertEqual(ip.highlight({"value": 5e4, "insiders": [["A", "director"]]}), [])
        L = ip.new_log()
        L["events"] = [{"out": {"20": {"date": "2026-02-01", "excess": 2.0}}},
                       {"out": {"20": {"date": "2026-01-15", "excess": -1.0}}}, {"out": {}}]
        self.assertEqual(ip.curve(L, 20), [("2026-01-15", -1.0), ("2026-02-01", 1.0)])
        self.assertEqual(ip.curve(L, 60), [])

    def test_page_with_everything(self):
        L = ip.new_log()
        L["pool"] = {"date": "2026-11-20", "symbols": {"BIG": 1, "SMALLBUY": 2}}
        big = dict(ip.parse_form4(form4(shares="40000")), filed="2026-11-25", file="f1")
        small = dict(ip.parse_form4(form4(symbol="SMALLBUY", title="", officer="0", director="1")),
                     filed="2026-11-25", file="f2")
        ip.add_events(L, [big, small])
        L["events"][0]["out"] = {"20": {"date": "2026-11-26", "ret": 1, "spy": 0, "excess": 0.9}}
        L["events"][1]["out"] = {"20": {"date": "2026-11-27", "ret": 1, "spy": 0, "excess": -0.4}}
        L["days_read"] = ["2026-11-25"]
        L["market"] = {"date": "2026-11-27", "spy": 700.0, "sma50": 710.0, "sma200": 690.0, "trend": "mixed",
                       "ytd_pct": 5.0, "y1_pct": 6.0, "y1_drawdown_pct": -9.0, "vix": 22.0, "vix_level": "nervous"}
        html = ip.page(ip.render(L, datetime.datetime(2026, 11, 29, 20, 0)))
        for text in ("El mercado hoy", "MIXTO", "nervioso", "+5.0 %", "Compras de los últimos 45 días (2)", "1M+",
                     "CEO/CFO", "<svg", "A 20 sesiones", "⭐ Destacadas: 1 compra", "🕐 Más recientes: 2 compras",
                     "💰 Mayor importe", "Solo CEO/CFO: 1 compra", "1 % en 3 meses"):
            self.assertIn(text, html)
        self.assertNotIn("%%", html)
        self.assertNotIn("<script", html)                 # sorting works inside the sandboxed iframe

        def pane(k):
            return html.split("id='p-%s'>" % k)[1].split("</table>")[0]
        self.assertIn("BIG", pane("top"))
        self.assertNotIn("SMALLBUY", pane("top"))          # an ordinary purchase is not highlighted
        big = pane("big")
        self.assertLess(big.index("<b>BIG</b>"), big.index("<b>SMALLBUY</b>"))   # largest first
        self.assertIn("checked", html.split("id='v-top'")[1][:10])               # Destacadas is the default


class Geopolitics(unittest.TestCase):
    def G(self, last_days_high):
        mc = ip._mc()
        days = [D(2022, 1, 1) + datetime.timedelta(days=k) for k in range(1500)]
        g = {d: 100.0 for d in days}
        for d in days[-last_days_high:]:
            g[d] = 400.0
        return {"gpr": mc.Daily(g), "act": mc.Daily(g), "threat": mc.Daily(g)}, days

    def test_status_and_tags(self):
        G, days = self.G(40)
        st = ip.gpr_status(G, days[-1] + datetime.timedelta(days=1))
        self.assertTrue(st["high"])
        self.assertEqual(st["gpr30"], 400.0)
        self.assertEqual(st["date"], days[-1].isoformat())
        calm, days2 = self.G(0)
        self.assertFalse(ip.gpr_status(calm, days2[-1])["high"])
        L = ip.new_log()
        L["events"] = [{"filed": days[-1].isoformat(), "out": {"60": {"excess": -2.0, "date": "x"}}},
                       {"filed": days[1000].isoformat(), "out": {"60": {"excess": 1.0, "date": "y"}}}]
        ip.tag_geo(L, G)
        self.assertEqual([e["gpr_high"] for e in L["events"]], [True, False])
        self.assertEqual(ip.record_by(L, 60, True), {"n": 1, "mean": -2.0})
        self.assertEqual(ip.record_by(L, 20, True), {"n": 0, "mean": None})

    def test_page_warns_when_high(self):
        L = ip.new_log()
        L["geo"] = {"date": "2026-11-29", "gpr30": 250.0, "pct3y": 0.95, "high": True, "threat_spike": True,
                    "act_spike": False}
        html = ip.page(ip.render(L, datetime.datetime(2026, 11, 30, 12, 0)))
        for text in ("Riesgo geopolítico", "ALTO", "7 de 8 episodios", "Pico de amenazas", "¿Se cumple la pista"):
            self.assertIn(text, html)
        L["geo"]["high"] = False
        self.assertIn("NORMAL", ip.page(ip.render(L, datetime.datetime(2026, 11, 30, 12, 0))))

if __name__ == "__main__":
    unittest.main()
