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
        self.assertIsNone(ip.parse_form4(form4(code="S", ad="D")))           # a sale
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


if __name__ == "__main__":
    unittest.main()
