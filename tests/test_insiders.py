import datetime
import io
import math
import random
import unittest
import zipfile

from _load import load

ins = load("trader-timemachine", "insiders")
D = datetime.date


def tsv(header, rows):
    return "\t".join(header) + "\n" + "".join("\t".join(r) + "\n" for r in rows)


def sec_zip(subs, owners, trans):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("SUBMISSION.tsv", tsv(["ACCESSION_NUMBER", "FILING_DATE", "DOCUMENT_TYPE", "ISSUERTRADINGSYMBOL",
                                           "AFF10B5ONE", "ISSUERCIK"], [r + ["0000320193"] for r in subs]))
        z.writestr("REPORTINGOWNER.tsv", tsv(["ACCESSION_NUMBER", "RPTOWNERCIK", "RPTOWNER_RELATIONSHIP",
                                              "RPTOWNER_TITLE"], owners))
        z.writestr("NONDERIV_TRANS.tsv", tsv(["ACCESSION_NUMBER", "TRANS_CODE", "TRANS_ACQUIRED_DISP_CD",
                                              "TRANS_SHARES", "TRANS_PRICEPERSHARE"], trans))
    return buf.getvalue()


class ReadZip(unittest.TestCase):
    def test_purchases_sales_roles_plans_and_typos(self):
        raw = sec_zip(
            [["A1", "15-JAN-2024", "4", "ABC", "0"], ["A2", "16-JAN-2024", "4", "ABC", "1"],
             ["A3", "17-JAN-2024", "4", "XYZ", "0"], ["A4", "17-JAN-2024", "3", "XYZ", "0"],
             ["A5", "18-JAN-2024", "4", "BAD", "0"]],
            [["A1", "111", "Director,Officer", "Chief Executive Officer"], ["A2", "222", "Officer", "VP Sales"],
             ["A3", "333", "Director", ""], ["A5", "555", "Director", ""]],
            [["A1", "P", "A", "1000", "50"], ["A1", "P", "A", "1000", "52"],      # two lots, one filing
             ["A2", "S", "D", "20000", "60"],                                     # a sale under a 10b5-1 plan
             ["A3", "M", "A", "500", "10"],                                       # an option exercise: ignored
             ["A3", "P", "A", "100", "0"],                                        # no price: ignored
             ["A4", "P", "A", "100", "10"],                                       # a Form 3: ignored
             ["A5", "P", "A", "1e12", "10000"]])                                  # a typo worth 10^16: ignored
        rows = sorted(ins.read_zip(raw))
        self.assertEqual(rows, [["ABC", "2024-01-15", "P", 102000.0, "111", "ceo_cfo", False, 51.0, 320193],
                                ["ABC", "2024-01-16", "S", 1200000.0, "222", "officer", True, 60.0, 320193]])


class Events(unittest.TestCase):
    def test_signals_and_clusters(self):
        t = [["ABC", "2024-01-02", "P", 50000, "1", "director", False],
             ["ABC", "2024-01-10", "P", 20000, "2", "officer", False],
             ["ABC", "2024-01-20", "P", 150000, "3", "ceo_cfo", False],
             ["ABC", "2024-03-01", "P", 1000, "4", "owner", False],           # 40 days on: no cluster
             ["XYZ", "2024-02-01", "S", 3e6, "7", "officer", False],
             ["XYZ", "2024-02-02", "S", 9e6, "8", "officer", True],           # plan sale: not counted
             ["XYZ", "2024-02-05", "S", 5e5, "9", "director", False]]
        ev = ins.events(t)
        self.assertEqual(ev[("ABC", D(2024, 1, 2))], {"any_purchase", "director_purchase"})
        self.assertEqual(ev[("ABC", D(2024, 1, 20))], {"any_purchase", "purchase_over_100k", "ceo_cfo_purchase",
                                                        "cluster_3_insiders"})
        self.assertEqual(ev[("ABC", D(2024, 3, 1))], {"any_purchase"})
        self.assertEqual(ev[("XYZ", D(2024, 2, 1))], {"sale_over_1m"})
        self.assertNotIn(("XYZ", D(2024, 2, 2)), ev)
        self.assertNotIn(("XYZ", D(2024, 2, 5)), ev)     # under $1M and only 2 sellers outside a plan: no signal

    def test_quarters(self):
        self.assertEqual(ins.quarters(2025, D(2025, 7, 15))[-1], (2025, 2))
        self.assertEqual(len(ins.quarters(2016, D(2016, 12, 31))), 4)


def daily(closes, start=D(2016, 1, 4), vol=1e6):
    d, ds = start, []
    while len(ds) < len(closes):
        if d.weekday() < 5:
            ds.append(d)
        d += datetime.timedelta(days=1)
    return {"d": ds, "o": [closes[0]] + closes[:-1], "h": closes, "l": closes, "c": list(closes),
            "v": [vol] * len(closes)}


class Study(unittest.TestCase):
    def test_a_planted_insider_edge_is_found_and_costs_count(self):
        rnd = random.Random(1)
        series, ev = {}, {}
        for k in range(60):
            x, c = 20.0, []
            for _ in range(1200):
                x *= math.exp(rnd.gauss(0.0002, 0.02))
                c.append(x)
            b = daily(c, vol=1e7)                       # $100 million a day or more: always large
            for m in range(100, 1100, 60):
                if k < 20:                             # in 20 stocks, a purchase is followed by a 4 % rise
                    for j in range(m + 1, m + 21):
                        b["c"][j] *= 1.04 ** ((j - m) / 20.0)
                    ev[("S%02d" % k, b["d"][m])] = {"any_purchase"}
            series["S%02d" % k] = b
        doc = ins.study(series, ev, horizon=20)
        r = doc["signals"]["any_purchase"]["large"]["by_h"]["20"]
        self.assertGreater(r["mean"], 2.0)
        self.assertGreater(r["t"], 3)
        self.assertEqual(doc["signals"]["any_purchase"]["small"]["fired"], 0)
        text = "\n".join(ins.report(doc))
        self.assertIn("LARGE stocks", text)
        self.assertIn("survivorship bias", text)


if __name__ == "__main__":
    unittest.main()
