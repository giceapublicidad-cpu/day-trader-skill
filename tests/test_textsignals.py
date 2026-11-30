import datetime
import math
import random
import unittest

from _load import load

tx = load("trader-timemachine", "textsignals")
D = datetime.date


def report(extra, n=3000):
    """A fake 10-K: filler content words plus the given text."""
    filler = " ".join("operations%d" % (k % 50) for k in range(n))
    filler = " ".join(w.rstrip("0123456789") + "x" * (k % 7) for k, w in enumerate(filler.split()))
    return "<html><body><ix:header>secret hidden numbers</ix:header><p>%s</p><p>%s</p></body></html>" % (filler, extra)


class Text(unittest.TestCase):
    def test_html_and_hidden_xbrl_are_dropped(self):
        w = tx.to_words("<div><ix:header>HIDDEN</ix:header><b>Strong&nbsp;Demand</b> in <i>China</i></div>")
        self.assertEqual(w, ["strong", "demand", "in", "china"])

    def test_features_count_what_was_planned(self):
        f, cnt = tx.features(tx.to_words(report("strong demand and record demand; new products; china tariffs; "
                                                "strong success; loss")))
        n = f["words"]
        self.assertAlmostEqual(f["demand"], 2 * 10000.0 / n, places=2)
        self.assertAlmostEqual(f["low_geo_exposure"], -2 * 10000.0 / n, places=2)
        self.assertAlmostEqual(f["innovation"], 1 * 10000.0 / n, places=2)
        self.assertAlmostEqual(f["tone"], (4 - 1) * 100.0 / n, places=3)     # strong x2, record, success; loss
        self.assertNotIn("similarity", f)                                    # no previous report
        self.assertNotIn("and", cnt)                                         # words of 3 letters or less are not content
        self.assertIn("demand", cnt)
        self.assertEqual(tx.features(["word"] * 100)[0], {"words": 100})     # too short to judge

    def test_similarity_and_changes_against_the_previous_report(self):
        a, ca = tx.features(tx.to_words(report("strong demand")))
        prev = {"cnt": ca, "demand": a["demand"], "geo": a["_geo"]}
        same, _ = tx.features(tx.to_words(report("strong demand")), prev)
        self.assertAlmostEqual(same["similarity"], 1.0)
        self.assertEqual(same["demand_change"], 0.0)
        new_words = " ".join("restructured%d" % k for k in range(1500))
        diff, _ = tx.features(tx.to_words(report("tariffs " + new_words.replace("0", "a").replace("1", "b"))), prev)
        self.assertLess(diff["similarity"], 0.99)
        self.assertLess(diff["demand_change"], 0)
        self.assertLess(diff["low_geo_change"], 0)

    def test_cosine(self):
        self.assertAlmostEqual(tx.cosine({"a": 1, "b": 1}, {"a": 1, "b": 1}), 1.0)
        self.assertEqual(tx.cosine({"a": 1}, {"b": 1}), 0.0)
        self.assertEqual(tx.cosine({}, {"a": 1}), 0.0)


def daily(n, seed, start=D(2015, 1, 5)):
    rnd = random.Random(seed)
    ds, d, c, x = [], start, [], 50.0
    while len(ds) < n:
        if d.weekday() < 5:
            ds.append(d)
            x *= math.exp(rnd.gauss(0.0003, 0.015))
            c.append(x)
        d += datetime.timedelta(days=1)
    return {"d": ds, "o": list(c), "h": c, "l": c, "c": c, "v": [1e6] * n}


class Panel(unittest.TestCase):
    def test_point_in_time_and_age_limit(self):
        b = daily(1500, 1)
        filings = {"2016-03-01": {"tone": 1.0}, "2017-03-01": {"tone": 2.0}}
        p = tx.text_panel(b, filings)
        self.assertEqual(p[(2017, 2)]["f"]["tone"], 1.0)           # the 2017 report is not out yet
        self.assertEqual(p[(2017, 3)]["f"]["tone"], 2.0)
        self.assertIsNone(p[(2018, 6)]["f"]["tone"])               # more than 400 days old
        self.assertEqual(set(p[(2017, 3)]["f"]), set(tx.TEXT))


class Run(unittest.TestCase):
    def test_a_planted_text_factor_is_found(self):
        rnd = random.Random(5)
        series = {}
        for k in range(80):
            b = daily(1500, 100 + k)
            q = rnd.random()
            b["c"] = [x * math.exp(0.002 * q * i) for i, x in enumerate(b["c"])]   # more "demand", steadier rise
            filings = {"%d-02-15" % y: {"demand": q + rnd.gauss(0, 0.05)} for y in range(2015, 2021)}
            series["S%02d" % k] = tx.text_panel(b, filings)
        spy = daily(1500, 999)
        doc = tx.fd.run(series, spy, 80, names=tx.TEXT)
        self.assertEqual(doc["names"], tx.TEXT)
        self.assertGreater(doc["factors"]["demand"]["in"]["t"], 3)
        self.assertGreater(doc["weights"]["demand"], 0)
        self.assertEqual(doc["weights"]["tone"], 0.0)              # never known: no weight


if __name__ == "__main__":
    unittest.main()
