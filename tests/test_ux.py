"""ux.py: best-of-column marks, below-CETES marks and glossary links (no network)."""

import os
import re
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _load import load  # noqa: E402

ux = load("trader-timemachine", "ux")


def table(head, rows):
    return "<table><tr>%s</tr>%s</table>" % ("".join("<th>%s</th>" % h for h in head), "".join(
        "<tr>%s</tr>" % "".join("<td class='num'>%s</td>" % c for c in r) for r in rows))


def classes(page):
    """{(row, col): classes} of the body cells."""
    out = {}
    rows = [r for r in re.findall(r"<tr\b.*?</tr>", page, re.S) if "<th" not in r]
    for i, r in enumerate(rows):
        for j, (attrs, _) in enumerate(re.findall(r"<td\b([^>]*)>(.*?)</td>", r, re.S)):
            m = re.search(r"class='([^']*)'", attrs)
            cls = set(m.group(1).split()) - {"num"} if m else set()
            if cls:
                out[(i, j)] = cls
    return out


class Best(unittest.TestCase):
    def test_each_direction(self):
        t = table(["Fondo", ux.best("12 meses"), ux.best("Peor caída", "absmin"), ux.best("Volatilidad", "min"), "Notas"],
                  [["A", "7.0 %", "-12 %", "3.0 %", "x 99"], ["B", "9.5 %", "-3 %", "5.0 %", ""],
                   ["C", "n/d", "-20 %", "1.5 %", ""]])
        c = classes(ux.highlight(t))
        self.assertEqual(c, {(1, 1): {"best"}, (1, 2): {"best"}, (2, 3): {"best"}})
        self.assertIn("<caption>", ux.highlight(t))
        self.assertIn("No es una recomendación", ux.highlight(t))

    def test_unmarked_tables_stay_the_same(self):
        t = table(["Fondo", "12 meses"], [["A", "7 %"], ["B", "9 %"]])
        self.assertEqual(ux.highlight(t), t)

    def test_money_signs_and_unicode_minus(self):
        t = table(["Opción", ux.best("Mediana")], [["A", "$1,200,000"], ["B", "$950,000"], ["C", "\u22125 %"]])
        self.assertEqual(classes(ux.highlight(t)), {(0, 1): {"best"}})

    def test_cetes_reference_row(self):
        t = table(["Perfil", ux.best("12 meses"), ux.best("Peor caída", "absmin")],
                  [["Bajo", "5.1 %", "-1 %"], ["Alto", "8.1 %", "-14 %"], [ux.REF + "CETES", "6.8 %", "0 %"]])
        c = classes(ux.highlight(t))
        self.assertEqual(c[(0, 1)], {"below"})
        self.assertEqual(c[(1, 1)], {"best"})
        self.assertEqual(c[(2, 2)], {"best"})                   # CETES never dropped
        self.assertNotIn((0, 2), c)                             # drops are not compared with CETES
        self.assertIn("rojo suave", ux.highlight(t))

    def test_cetes_is_best_when_it_beats_everyone(self):
        t = table(["Perfil", ux.best("60 meses")], [["Bajo", "7.1 %"], ["Alto", "5.2 %"], [ux.REF + "CETES", "9.2 %"]])
        self.assertEqual(classes(ux.highlight(t)), {(0, 1): {"below"}, (1, 1): {"below"}, (2, 1): {"best"}})

    def test_profile_over_cetes_in_one_cell(self):
        t = table(["Perfil", ux.best("12 meses", "maxvs")],
                  [["Bajo", "5.1 % <span class='sub'>/ 6.8 %</span>"], ["Alto", "8.1 % <span class='sub'>/ 6.8 %</span>"],
                   ["Medio", "6.0 % <span class='sub'>/ 6.8 %</span>"]])
        self.assertEqual(classes(ux.highlight(t)), {(0, 1): {"below"}, (1, 1): {"best"}, (2, 1): {"below"}})

    def test_nothing_best_when_all_lose_to_cetes_in_their_own_cell(self):
        t = table(["Perfil", ux.best("Todo", "maxvs")], [["Bajo", "5.8 % / 8.0 %"], ["Alto", "4.9 % / 8.0 %"]])
        self.assertEqual(classes(ux.highlight(t)), {(0, 1): {"below"}, (1, 1): {"below"}})

    def test_ties(self):
        t = table(["Fondo", ux.best("Peor caída", "absmin")], [["A", "0 %"], ["B", "0 %"], ["C", "-2 %"]])
        self.assertEqual(classes(ux.highlight(t)), {(0, 1): {"best"}, (1, 1): {"best"}})
        many = table(["Fondo", ux.best("Peor caída", "absmin")], [[str(i), "0 %"] for i in range(5)] + [["Z", "-3 %"]])
        self.assertEqual(classes(ux.highlight(many)), {})        # 5 funds at 0 %: nothing stands out
        same = table(["Fondo", ux.best("12 meses")], [["A", "5 %"], ["B", "5 %"]])
        self.assertEqual(classes(ux.highlight(same)), {})

    def test_doubtful_rows_do_not_compete(self):
        t = table(["Fondo", ux.best("12 meses")], [[ux.SKIP + "A", "300 %"], ["B", "9 %"], ["C", "8 %"]])
        self.assertEqual(classes(ux.highlight(t)), {(1, 1): {"best"}})

    def test_one_number_is_not_a_comparison(self):
        t = table(["Fondo", ux.best("12 meses")], [["A", "9 %"], ["B", "n/d"]])
        self.assertEqual(classes(ux.highlight(t)), {})

    def test_rows_with_colspan_are_left_alone(self):
        t = ("<table><tr><th>Fondo</th><th>%s</th><th>x</th></tr><tr><td>A</td><td colspan='2'>Sin réplica 99 %%</td></tr>"
             "<tr><td>B</td><td>5 %%</td><td></td></tr><tr><td>C</td><td>6 %%</td><td></td></tr></table>" % ux.best("12 meses"))
        c = classes(ux.highlight(t))
        self.assertEqual(c, {(2, 1): {"best"}})

    def test_row_mode_with_cetes_column(self):
        t = table(["Empezando", "Lo que pusiste", ux.rbest("CETES", ref=True), ux.rbest("S&P 500"), ux.rbest("NAFTRAC")],
                  [["Hace 1 año", "$12,000", "$12,500", "$13,340", "$11,995"],
                   ["Hace 5 años", "$60,000", "$70,000", "$65,000", "$66,000"]])
        page = ux.highlight(t)
        c = classes(page)
        self.assertEqual(c[(0, 3)], {"best"})
        self.assertEqual(c[(0, 4)], {"below"})
        self.assertEqual(c[(1, 2)], {"best"})
        self.assertEqual(c[(1, 3)], {"below"})
        self.assertNotIn((0, 1), c)                             # "lo que pusiste" does not compete
        self.assertIn("de cada renglón", page)

    def test_existing_classes_are_kept(self):
        t = ("<table><tr><th>R</th><th>%s</th></tr><tr><td>A</td><td class='num down'>-1 %%</td></tr>"
             "<tr><td>B</td><td class='num down'>-9 %%</td></tr></table>" % ux.best("Peor caída", "absmin"))
        self.assertIn("class='num down best'", ux.highlight(t))


class Glossary(unittest.TestCase):
    def test_links_in_headers_and_the_first_time_in_text(self):
        page = ("<div class='tdash'><style>x</style><p>La volatilidad y otra volatilidad.</p>"
                "<table><tr><th>Volatilidad</th><th>Peor caída</th></tr></table>"
                "<table><tr><th>Volatilidad</th></tr></table></div>")
        out = ux.finish(page)
        self.assertEqual(out.count("href='glosario.html#volatilidad'"), 3)   # 1 in text + 2 headers
        self.assertIn("otra volatilidad", out)
        self.assertIn("href='glosario.html#peor-caida'", out)
        self.assertIn("title='Cuánto sube y baja", out)
        self.assertIn(ux.CSS, out)

    def test_never_inside_links_summaries_titles_or_charts(self):
        page = ("<title>CETES</title><a href='x'>CETES</a><details><summary>CETES</summary></details>"
                "<svg><text>CETES</text></svg><caption>CETES</caption><p>CETES</p>")
        out = ux.gloss(page)
        self.assertEqual(out.count("class='g'"), 1)
        self.assertTrue(out.endswith("<p><a class='g' href='glosario.html#cetes' title='%s'>CETES</a></p>"
                                     % ux.html.escape(dict((g[0], g[3]) for g in ux.GLOSSARY)["cetes"], quote=True)))

    def test_whole_words_and_context(self):
        out = ux.gloss("<p>ACETESX, ETFs del SIC, BONOS 290531, +0.12R, BONOS del gobierno.</p>")
        self.assertNotIn("#cetes", out)
        self.assertIn(">ETFs</a>", out)
        self.assertIn(">SIC</a>", out)
        self.assertIn(">BONOS</a> 290531", out)
        self.assertIn("0.12<a class='g' href='glosario.html#r'", out)
        risk = ux.gloss("<table><tr><th>Riesgo<br><span class='sub'>1 a 5</span></th></tr></table><p>Riesgo alto</p>")
        self.assertEqual(risk.count("#riesgo-1-a-5"), 1)

    def test_glossary_page(self):
        page = ux.glossary_page("")
        slugs = [g[0] for g in ux.GLOSSARY]
        self.assertEqual(len(slugs), len(set(slugs)))
        for s in slugs:
            self.assertIn("<dt id='%s'>" % s, page)
        self.assertIn("No es asesoría financiera", page)
        self.assertNotIn("\u2014", page)
        self.assertNotIn("<script", page)

    def test_main_writes_the_page(self):
        d = tempfile.mkdtemp()
        try:
            self.assertEqual(ux.main(["--site", d]), 0)
            self.assertTrue(os.path.exists(os.path.join(d, "glosario.html")))
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
