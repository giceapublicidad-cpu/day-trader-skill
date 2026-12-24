#!/usr/bin/env python3
"""The fund pages: fondos.html (returns), carteras.html (official portfolios), comisiones.html (fees
against the ETFs the funds hold), perfiles.html (risk 1 to 5 and example profiles) and, from fund_cards.py,
fichas.html with one ficha per fund. Data from funds.py, rebuilt once a month; redrawn on every run.

    python3 fund_panel.py --site trader/site          # writes the pages, the fichas and fondos.json

The month's rebuild starts on day REBUILD_DAY (the operators publish the previous month's portfolio in
the first days of the month). A source that fails keeps last month's data, and the page says so. If the
build had problems it is tried again after RETRY_DAYS. fondos.json is restored from the published branch
by the panel workflow. Written for an iframe with sandbox="": no JavaScript. Education, not advice: the
pages show what the documents say and label every calculation as one.
"""

import argparse
import datetime
import importlib.util
import json
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("fp_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fd = _load("funds")
fr = _load("fund_risk")
db = _load("dashboard")
fc = _load("fund_cards")
ux = db.ux
e = db.e

REBUILD_DAY = 10
RETRY_DAYS = 7
CATS = ["Deuda", "Mixto / deuda larga", "Dólar/internacional", "Renta variable"]
CAT_DESC = {
    "Deuda": "Volatilidad anual menor a 2.5 %. Lo que más se parece a CETES.",
    "Mixto / deuda larga": "Volatilidad entre 2.5 % y 8 %: fondos que mezclan deuda, acciones y ETFs, o deuda de "
                           "plazo largo. La clasificación es por cómo se mueve el precio; lo que tienen está en "
                           "Carteras.",
    "Dólar/internacional": "Se mueven con el dólar (correlación mayor a 0.5 con USD/MXN). Ganan en pesos cuando "
                           "sube el dólar y pierden cuando baja.",
    "Renta variable": "Acciones de México o del extranjero. Volatilidad de 8 % o más.",
}
MONTHS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre"]
PAGES = [("fondos.html", "Rendimientos"), ("carteras.html", "Carteras"), ("comisiones.html", "Comisiones"),
         ("perfiles.html", "Riesgo y perfiles"), ("fichas.html", "Fichas por fondo")]


def fecha(iso):
    if not iso:
        return "n/d"
    d = datetime.date.fromisoformat(iso[:10])
    return "%d de %s de %d" % (d.day, MONTHS[d.month - 1], d.year)


def p(x, d=1, sign=False):
    if x is None:
        return "n/d"
    if round(x, d) == 0:
        x = 0.0
    return (("%+." if sign else "%.") + str(d) + "f\u00a0%%") % x


def mes_txt(m):
    if not m:
        return "n/d"
    return "%s de %s" % (MONTHS[int(m[5:7]) - 1], m[:4])


def money(x):
    return "n/d" if x is None else "$" + format(int(round(x)), ",")


def nav(current):
    links = ["<a href='index.html'>Panel cripto</a>", "<a href='acciones.html'>Acciones: compras de directivos</a>",
             "<a href='base.html'>Capa base</a>", "<a href='dividendos.html'>Dividendos</a>", "<a href='resumen.html'>Resumen para decidir</a>",
             "<a href='glosario.html'>Glosario</a>"]
    funds = " / ".join("<b>%s</b>" % t if f == current else "<a href='%s'>%s</a>" % (f, t) for f, t in PAGES)
    return "<p class='sub'>%s · Fondos: %s</p>" % (" · ".join(links), funds)


def shell(current, title, body):
    return db.ux.finish("<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' "
            "content='width=device-width,initial-scale=1'><meta name='robots' content='noindex,nofollow'>"
            "<meta http-equiv='refresh' content='3600'><title>%s</title></head><body style='margin:0'>"
            "<div class='tdash'><style>%s.tdash td{vertical-align:top}.tdash .l{text-align:left;white-space:normal;min-width:110px}"
            ".tdash details{margin:8px 0}.tdash summary{cursor:pointer;font-weight:600}"
            ".tdash .warn{border-left:4px solid var(--wait)}</style>%s%s"
            "<p class='sub'>Material educativo con datos públicos. No es asesoría financiera ni recomendación de "
            "compra. Rendimientos pasados no garantizan los futuros.</p></div></body></html>"
            % (e(title), db.CSS, nav(current), "\n".join(body)))


def status(doc):
    lines = ["<div class='sub'>Datos del %s; se actualizan una vez al mes.</div>" % e(fecha(doc.get("built")))]
    if doc.get("problems"):
        lines.append("<div class='card warn'><b>Fuentes que no se pudieron leer en la última actualización</b> "
                     "(si había un dato del mes anterior, se conserva):<ul>%s</ul></div>"
                     % "".join("<li>%s</li>" % e(x) for x in doc["problems"]))
    return lines


def table(head, rows, empty="Sin datos."):
    return ("<div class='card tbl'><table><tr>%s</tr>%s</table></div>"
            % ("".join("<th>%s</th>" % h for h in head),
               "".join(rows) or "<tr><td colspan='%d' class='sub'>%s</td></tr>" % (len(head), e(empty))))


# ---------------------------------------------------------------- fondos.html

def _ret_cells(r):
    return "".join("<td class='num%s'>%s</td>" % (" down" if (r.get(k) or 0) < 0 else "", p(r.get(k)))
                   for k in ("m3", "y1", "y3", "y5", "dd", "vol"))


def _ret_row(r, first, lv=None):
    note = []
    if r.get("glitch"):
        note.append("saltos raros en los datos (más de 25 % en un día)")
    if r.get("y3") is None:
        note.append("historia corta")
    if r.get("n", 1) > 1 and r.get("y1min") is not None and r["y1max"] - r["y1min"] > 1.5:
        note.append("sus series van de %s a %s en 12 meses" % (p(r["y1min"]), p(r["y1max"])))
    x = (lv or {}).get("%s|%s" % (r["op"], r["fund"]))
    return ("<tr><td class='l'>%s%s</td><td class='l'><b>%s</b><br><span class='sub'>%s · %d serie%s</span></td>"
            "<td class='num'>%s</td>%s<td class='l sub'>%s</td></tr>"
            % (ux.SKIP if r.get("glitch") else "", e(first), fc.link(r["op"], r["fund"]), e(r["rep"]), r.get("n", 1), "s" if r.get("n", 1) > 1 else "",
               "<b>%d</b>" % x["level"] if x and x["level"] else "n/d", _ret_cells(r), e("; ".join(note))))


RET_HEAD = ["Fondo", "Riesgo<br><span class='sub'>1 a 5</span>", "3 meses<br><span class='sub'>anualizado</span>",
            ux.best("12 meses"), ux.best("3 años<br><span class='sub'>por año</span>"),
            ux.best("5 años<br><span class='sub'>por año</span>"), ux.best("Peor caída", "absmin"),
            ux.best("Volatilidad<br><span class='sub'>anual</span>", "min"), "Notas"]


def cetes_row(cetes):
    """The CETES reference row of the returns tables (empty when base.json is missing)."""
    if cetes.get("y1") is None:
        return []
    return ["<tr><td class='l'>%s<b>Referencia</b></td><td class='l'><b>CETES 28 días</b><br><span class='sub'>Banxico, "
            "sin comisiones</span></td><td class='num'>1</td><td class='num'></td><td class='num'>%s</td>"
            "<td class='num'>%s</td><td class='num'>%s</td><td class='num'></td><td class='num'></td>"
            "<td class='l sub'>referencia: cálculo con la tasa de cada mes de Banxico, 12, 36 y 60 meses hasta %s</td></tr>"
            % (ux.REF, p(cetes.get("y1")), p(cetes.get("y3")), p(cetes.get("y5")), e(mes_txt(cetes.get("to")) or "n/d"))]


def _by_3y(r):
    return -(r["y3"] if r.get("y3") is not None else (r.get("y1") if r.get("y1") is not None else -99) - 100)


def main_points(rows, cetes):
    """'Lo principal': statements computed from the table, so they stay true every month."""
    pts = []
    debt = sorted([r for r in rows if r["cat"] == "Deuda" and r.get("y1") is not None], key=lambda r: -r["y1"])[:5]
    debt3 = sorted([r for r in rows if r["cat"] == "Deuda" and r.get("y3") is not None], key=lambda r: -r["y3"])[:5]
    if debt:
        t = "<b>Deuda:</b> los 5 mejores fondos de deuda dieron %s a %s en 12 meses" % (p(debt[-1]["y1"]), p(debt[0]["y1"]))
        if debt3:
            t += " y %s a %s por año en 3 años" % (p(debt3[-1]["y3"]), p(debt3[0]["y3"]))
        if cetes.get("y1") is not None:
            t += " (CETES en 12 meses: %s)" % p(cetes["y1"], 2)
        pts.append(t + ".")
    hi = [r for r in rows if (r.get("y3") or 0) >= 12 and not r.get("glitch")]
    if hi:
        cats = ", ".join("%d %s" % (sum(1 for r in hi if r["cat"] == c), c.lower()) for c in CATS
                         if any(r["cat"] == c for r in hi))
        dds = sorted(r["dd"] for r in hi if r.get("dd") is not None)
        pts.append("<b>12 %% o más por año en 3 años:</b> %d fondos (%s); sus peores caídas van de %s a %s."
                   % (len(hi), e(cats), p(dds[-1], 0), p(dds[0], 0)) if dds else
                   "<b>12 %% o más por año en 3 años:</b> %d fondos (%s)." % (len(hi), e(cats)))
    m3 = [r for r in rows if (r.get("m3") or 0) >= 30]
    if m3:
        pts.append("<b>El anualizado de 3 meses engaña:</b> %d fondos muestran 30 %% o más \"anualizado\" con solo 3 "
                   "meses de datos. Una cifra alta anunciada con base en el último trimestre puede venir de este efecto."
                   % len(m3))
    usd = [r for r in rows if r["cat"] == "Dólar/internacional"]
    u1 = [r["y1"] for r in usd if r.get("y1") is not None]
    u5 = [r["y5"] for r in usd if r.get("y5") is not None]
    if u1 and u5:
        pts.append("<b>Fondos en dólares:</b> mediana de %s en 12 meses y de %s por año en 5 años, en pesos. Su "
                   "resultado depende sobre todo del tipo de cambio." % (p(fr.statistics.median(u1)), p(fr.statistics.median(u5))))
    spread = sorted([r for r in rows if r.get("n", 1) > 1 and r.get("y1min") is not None and not r.get("glitch")],
                    key=lambda r: -(r["y1max"] - r["y1min"]))[:3]
    if spread and spread[0]["y1max"] - spread[0]["y1min"] > 1:
        pts.append("<b>La serie importa:</b> dentro de un mismo fondo, las series (con distinta comisión) dieron "
                   "resultados distintos en 12 meses: %s. La comisión de cada serie está en Comisiones."
                   % e("; ".join("%s de %s a %s" % (r["fund"], p(r["y1min"]), p(r["y1max"])) for r in spread)))
    if not pts:
        return []
    return ["<div class='card'><b>Lo principal</b> (cálculos sobre la tabla de abajo)<ul>%s</ul></div>"
            % "".join("<li>%s</li>" % x for x in pts)]


def by_operator(rows):
    trs = []
    for op in fd.OPS:
        rs = [r for r in rows if r["op"] == op and not r.get("glitch")]
        if not rs:
            continue
        best = lambda xs, k: max([r for r in xs if r.get(k) is not None], key=lambda r: r[k], default=None)
        debt = [r for r in rs if r["cat"] == "Deuda"]
        d3, d1, a3 = best(debt, "y3"), best(debt, "y1"), best(rs, "y3")
        g = lambda r, k: "%s %s" % (e(r["fund"]), p(r[k])) if r else "n/d"
        trs.append("<tr><td class='l'>%s</td><td class='num'>%d</td><td class='l'>%s</td><td class='l'>%s</td>"
                   "<td class='l'>%s%s</td></tr>" % (e(op), len(rs), g(d3, "y3"), g(d1, "y1"), g(a3, "y3"),
                                                     " <span class='sub'>(peor caída %s)</span>" % p(a3["dd"], 0)
                                                     if a3 and a3.get("dd") is not None else ""))
    return table(["Operadora", "Fondos", "Mejor deuda<br><span class='sub'>3 años por año</span>",
                  "Mejor deuda<br><span class='sub'>12 meses</span>", "Mejor de todos<br><span class='sub'>3 años por año</span>"],
                 trs)


def render_returns(doc, cetes):
    R = doc["returns"]
    rows, ref = R["rows"], R.get("ref") or {}
    body = ["<h1>Fondos de inversión en México: rendimientos</h1>"] + status(doc)
    body.append("<p class='sub'>Precios diarios de Yahoo Finanzas de todas las series que publica para 9 operadoras "
                "(%d series, %d fondos). Rendimientos netos de la comisión de cada serie (ya está dentro del precio), "
                "antes de impuestos. Una fila por fondo: la serie con más historia.</p>"
                % (len(R.get("series") or {}), len(rows)))
    refs = []
    if cetes.get("rate") is not None:
        refs.append("CETES 28 días hoy: <b>%s</b>" % p(cetes["rate"], 2))
    if cetes.get("y1") is not None:
        refs.append("CETES en los últimos 12 meses: <b>%s</b>" % p(cetes["y1"], 2))
    if ref.get("usdmxn_y1_pct") is not None:
        refs.append("el dólar contra el peso: <b>%s</b> en 12 meses y %s en 3 meses (al %s)"
                    % (p(ref["usdmxn_y1_pct"], 1, True), p(ref["usdmxn_m3_pct"], 1, True), e(fecha(ref["fx_date"]))))
    if refs:
        body.append("<div class='card'><b>Referencias:</b> %s. Los movimientos del dólar inflan o reducen los "
                    "rendimientos recientes de los fondos en dólares.<br><span class='sub'>CETES: página Capa base "
                    "(Banxico). Dólar: Yahoo Finanzas.</span></div>" % "; ".join(refs))
    body += main_points(rows, cetes)
    # facts computed from the table
    facts = []
    for cat in CATS:
        rs = [r for r in rows if r["cat"] == cat]
        y1 = sorted([r for r in rs if r.get("y1") is not None], key=lambda r: -r["y1"])
        y3 = sorted([r for r in rs if r.get("y3") is not None], key=lambda r: -r["y3"])
        if not rs or not y1:
            continue
        txt = "<b>%s</b> (%d fondos): el mejor en 12 meses dio %s (%s)" % (e(cat), len(rs), p(y1[0]["y1"]), e(y1[0]["fund"]))
        if y3:
            txt += "; el mejor a 3 años, %s por año (%s, peor caída %s)" % (p(y3[0]["y3"]), e(y3[0]["fund"]),
                                                                          p(y3[0]["dd"], 0))
        facts.append("<li>%s.</li>" % txt)
    if facts:
        body.append("<div class='card'><b>Lo más alto de cada grupo</b> (cálculo sobre la tabla)<ul>%s</ul>"
                    "<span class='sub'>El anualizado de 3 meses puede engañar: un trimestre bueno multiplicado a un "
                    "año da cifras que casi nunca se repiten.</span></div>" % "".join(facts))
    for cat in CATS:
        rs = sorted([r for r in rows if r["cat"] == cat], key=_by_3y)
        body.append("<h2 id='%s'>%s <span class='sub'>(%d fondos)</span></h2><p class='sub'>%s Ordenado por rendimiento a 3 "
                    "años.</p>" % (fc.cat_id(cat), e(cat), len(rs), e(CAT_DESC[cat])))
        body.append(table(["Operadora"] + RET_HEAD, cetes_row(cetes) + [_ret_row(r, r["op"], doc.get("risk")) for r in rs]))
    body.append("<h2>Por operadora</h2>")
    body.append(by_operator(rows))
    for op in fd.OPS:
        rs = sorted([r for r in rows if r["op"] == op], key=lambda r: (CATS.index(r["cat"]), _by_3y(r)))
        if rs:
            body.append("<details><summary>%s: %d fondos</summary>%s</details>"
                        % (e(op), len(rs), table(["Tipo"] + RET_HEAD, cetes_row(cetes) + [_ret_row(r, r["cat"], doc.get("risk")) for r in rs])))
    missing = [op for op in fd.OPS if not any(r["op"] == op for r in rows)]
    body.append("<h2>Cómo leer esto</h2><div class='card'><ul>"
                "<li><b>Cobertura:</b> solo están los fondos que Yahoo publica con precio vigente (último precio de "
                "hace menos de %d días).%s</li>"
                "<li><b>Clasificación:</b> por cómo se mueve el precio (volatilidad del último año y relación con el "
                "dólar en 2 años), no por el nombre del fondo.</li>"
                "<li><b>Peor caída:</b> la mayor baja desde un máximo en toda la historia disponible (hasta 10 años).</li>"
                "<li><b>Saltos raros:</b> series con un movimiento de más de 25 %% en un día; suelen ser errores de "
                "datos o cambios de serie. No se usan como serie representativa si hay otra.</li>"
                "<li><b>Impuestos:</b> no están descontados.</li>"
                "<li>Ningún fondo puede prometer un rendimiento fijo.</li></ul></div>"
                % (fd.STALE_DAYS, (" Sin fondos de: %s." % e(", ".join(missing))) if missing else ""))
    return shell("fondos.html", "Fondos: rendimientos", body)


# ---------------------------------------------------------------- carteras.html

def _comp(o):
    if o["kind"] != "completa":
        return "<span class='sub'>solo 10 mayores</span>" if o["kind"] == "top10" else "<span class='sub'>sin tabla</span>"
    return "<br>".join("%s %s" % (e(k), p(v, 0)) for k, v in o["buckets"].items() if v >= 1)


def _tops(o, names, n=5):
    if not o["top"]:
        return "<span class='sub'>El documento solo trae una gráfica por tipo de activo.</span>"
    out = []
    for k, v in o["top"][:n]:
        nm = names.get(k)
        out.append("%s %s%s" % (e(k), p(v), " <span class='sub'>(%s)</span>" % e(nm["name"]) if nm else ""))
    return "<br>".join(out)


def _link(url):
    return "<a href='%s' target='_blank' rel='noopener'>abrir</a>" % e(url)


def debt_composition(doc):
    """Funds with half or more in debt: their debt by the section title printed in the document, and their largest
    debt positions with series and rating as printed."""
    ports = doc.get("portfolios") or []
    codes = fd.section_codes(ports)
    rets = {(o["op"], o["fund"]): o.get("ret") or {} for o in doc.get("analysis") or []}
    trs = []
    for f in sorted(ports, key=lambda f: (f["op"], f["fund"])):
        if f["kind"] != "completa":
            continue
        debt = [h for h in f["holdings"] if h.get("bucket") in ("Deuda", "Reporto")]
        tot = sum(h["pct"] for h in debt)
        if tot < 50:
            continue
        sec = {}
        for h in debt:
            name = h.get("section") or codes.get(h["tipo"]) or "tipo de valor %s" % h["tipo"]
            if h["block"] == "REPORTO":
                name += " (en reporto)"
            sec[name] = sec.get(name, 0) + h["pct"]
        big = sorted([h for h in debt if not h["grouped"]], key=lambda h: -h["pct"])[:4]
        r = rets.get((f["op"], f["fund"]), {})
        trs.append("<tr><td class='l'><b>%s</b><br><span class='sub'>%s · %s en deuda</span></td><td class='l'>%s</td>"
                   "<td class='l'>%s</td><td class='num'>%s</td><td class='num'>%s</td><td class='l'>%s</td></tr>"
                   % (fc.link(f["op"], f["fund"]), e(f["op"]), p(tot, 0),
                      "<br>".join("%s %s" % (e(k), p(v, 0)) for k, v in
                                  sorted(sec.items(), key=lambda kv: -kv[1]) if v >= 1),
                      "<br>".join("%s %s%s %s" % (e(h["emisora"]), e(h["serie"]),
                                                  " <span class='sub'>(%s)</span>" % e(h["calif"]) if h.get("calif") else "",
                                                  p(h["pct"])) for h in big) or "n/d",
                      p(r.get("y1")), p(r.get("y3")), _link(f["src"])))
    if not trs:
        return []
    return ["<h2>Composición de la deuda</h2><p class='sub'>Fondos con la mitad o más en deuda. Los tipos son los títulos de "
            "sección que trae cada documento (en Valmex, el título que GBM y Sura dan al mismo código). Las mayores "
            "posiciones van con su serie y la calificación tal como la escribe el documento. \"En reporto\" = valores "
            "recibidos en reporto.</p>",
            "<details><summary>Ver %d fondos</summary>%s</details>" % (len(trs), table(
                ["Fondo", "Por tipo de valor", "Mayores posiciones de deuda", "12 meses", "3 años", "Documento"], trs))]


def render_portfolios(doc):
    A, names = doc["analysis"], doc.get("etf_names") or {}
    full = [o for o in A if o["kind"] == "completa"]
    body = ["<h1>¿En qué invierten los fondos? Carteras oficiales</h1>"] + status(doc)
    body.append("<p class='sub'>Copiado de los documentos que publica cada operadora: cartera mensual (GBM, Sura, "
                "Valmex) y ficha técnica (BBVA, solo sus 10 mayores posiciones). Cada fondo enlaza a su documento. "
                "Solo se usa una cartera si sus renglones suman 100 % (en BBVA, el total que dice la ficha).</p>")
    ports = {(f["op"], f["fund"]): f for f in doc.get("portfolios") or []}
    cov = []
    for op, what in (("GBM", "Cartera mensual completa (PDF, gbmfondos.com.mx)"),
                     ("Sura", "Cartera mensual completa (PDF, suraim.com.mx)"),
                     ("Valmex", "Cartera mensual completa (página de cada fondo, operadoravalmex.mx)"),
                     ("BBVA", "Ficha técnica: 10 posiciones principales (PDF, portal.bbva.mx)")):
        xs = [o for o in A if o["op"] == op]
        dates = sorted({o["date"] for o in xs if o.get("date")})
        ok = sum(1 for o in xs if (ports.get((o["op"], o["fund"])) or {}).get("check"))
        if op == "BBVA":
            chk = "%d con las 10 posiciones iguales al total de la ficha; %d fichas solo traen gráfica" % (
                ok, sum(1 for o in xs if o["kind"] == "solo_grafica"))
        else:
            chk = "%d de %d suman 100 %%" % (ok, len(xs)) if xs else "n/d"
        cov.append("<tr><td class='l'>%s</td><td class='l'>%s</td><td class='num'>%d</td><td class='l sub'>%s</td>"
                   "<td class='l sub'>%s</td></tr>" % (op, what, len(xs), e(", ".join(dates[-2:])) or "n/d", e(chk)))
    cov.append("<tr><td class='l'>Banorte, Santander, Actinver, Scotia, Monex</td><td class='l' colspan='4'>No se "
               "leen: sus sitios no respondieron o rechazan las consultas automáticas (error 403). No se intenta "
               "saltar ese bloqueo; sus carteras se consultan a mano en sus páginas.</td></tr>")
    body.append("<h2>Qué se pudo leer</h2>" + table(["Operadora", "Documento", "Fondos", "Fecha del documento",
                                                     "Comprobación"], cov))
    body.append("<p class='sub'>Comprobación: la suma de todos los renglones leídos da el 100 % del documento (en BBVA, "
                "las 10 posiciones suman el total que dice la ficha). Una cartera que no cuadra no se usa.</p>")
    # facts computed from the data
    facts = []
    etfh = sorted([o for o in full if o["buckets"].get("ETFs", 0) >= 60], key=lambda o: -o["buckets"]["ETFs"])
    if full:
        facts.append("<li><b>%d de %d</b> fondos con cartera completa tienen 60 %% o más en ETFs%s.</li>"
                     % (len(etfh), len(full), (": " + e(", ".join(o["fund"] for o in etfh[:12])) +
                                                (" y otros" if len(etfh) > 12 else "")) if etfh else ""))
    fof = sorted([o for o in full if o["buckets"].get("Otros fondos", 0) >= 50], key=lambda o: -o["buckets"]["Otros fondos"])
    if fof:
        facts.append("<li><b>Fondos de fondos:</b> %d tienen la mitad o más en otros fondos (%s).</li>"
                     % (len(fof), e(", ".join(o["fund"] for o in fof[:10]))))
    opaque = sorted(full, key=lambda o: -o["grouped_pct"])[:6]
    if opaque and opaque[0]["grouped_pct"] >= 20:
        facts.append("<li><b>Parte sin detalle:</b> algunos documentos agrupan posiciones sin nombre de emisora. Los "
                     "que más: %s.</li>" % e(", ".join("%s %s" % (o["fund"], p(o["grouped_pct"], 0)) for o in opaque)))
    conc = sorted([o for o in full if o["buckets"].get("Acciones y FIBRAs", 0) >= 50],
                  key=lambda o: -sum(v for _, v in o["top"][:4]))[:5]
    if conc:
        facts.append("<li><b>Concentración en acciones:</b> %s (peso de sus 4 mayores posiciones).</li>"
                     % e(", ".join("%s %s" % (o["fund"], p(sum(v for _, v in o["top"][:4]), 0)) for o in conc)))
    if etfh:
        facts.append("<li><b>Pregunta que esto abre:</b> si un fondo es casi solo ETFs, conviene comparar su comisión "
                     "contra comprar esos ETFs directo. La comparación está en <a href='comisiones.html'>Comisiones</a> "
                     "y en <a href='perfiles.html'>Riesgo y perfiles</a>.</li>")
    cross = [x for x in doc.get("pairs") or [] if x["a"][0] != x["b"][0] and x["overlap"] >= 50]
    if cross:
        facts.append("<li><b>Distintas operadoras, casi la misma cartera:</b> %s.</li>" % e("; ".join(
            "%s (%s) y %s (%s) comparten %s (%s)" % (x["a"][1], x["a"][0], x["b"][1], x["b"][0], p(x["overlap"], 0),
                                                     ", ".join(x["common"][:4])) for x in cross[:4])))
    if doc.get("pairs"):
        top = doc["pairs"][0]
        facts.append("<li><b>Carteras casi iguales:</b> %d parejas comparten 50 %% o más; la más parecida: %s (%s) y %s "
                     "(%s), %s.</li>" % (sum(1 for x in doc["pairs"] if x["overlap"] >= 50), e(top["a"][1]),
                                         e(top["a"][0]), e(top["b"][1]), e(top["b"][0]), p(top["overlap"], 0)))
    if facts:
        body.append("<h2>Lo que muestran los documentos</h2><div class='card'><ul>%s</ul><span class='sub'>Conteos y "
                    "sumas hechos sobre los documentos de esta página.</span></div>" % "".join(facts))
    best = sorted([o for o in A if o.get("ret") and (o["ret"].get("y3") or 0) >= 12], key=lambda o: -o["ret"]["y3"])
    rows = []
    for o in best:
        lt = ""
        if o.get("lookthrough"):
            lt = ("<br><span class='sub'>Abriendo sus fondos un nivel (cálculo): %s</span>"
                  % e(", ".join("%s %s" % (k, p(v, 0)) for k, v in o["lookthrough"].items() if v >= 1)))
        rows.append("<tr><td class='l'><b>%s</b><br><span class='sub'>%s</span></td><td class='num'>%s</td>"
                    "<td class='num'>%s</td><td class='num'>%s</td><td class='l'>%s%s</td><td class='l'>%s</td>"
                    "<td class='l'>%s<br><span class='sub'>%s</span></td></tr>"
                    % (fc.link(o["op"], o["fund"]), e(o["op"]), p(o["ret"].get("y1")), p(o["ret"].get("y3")), p(o["ret"].get("dd"), 0),
                       _comp(o), lt, _tops(o, names), _link(o["src"]), e(o.get("date") or "")))
    body.append("<h2>Fondos con 12 % o más por año en 3 años, y su cartera</h2>")
    body.append(table(["Fondo", ux.best("12 meses"), ux.best("3 años<br><span class='sub'>por año</span>"),
                       ux.best("Peor caída", "absmin"), "Composición",
                       "Principales posiciones", "Documento"], rows))
    prs = []
    for x in doc.get("pairs") or []:
        if x["overlap"] < 50:
            continue
        prs.append("<tr><td class='l'>%s <span class='sub'>%s</span></td><td class='l'>%s <span class='sub'>%s</span>"
                   "</td><td class='num'>%s%s</td><td class='l'>%s</td></tr>"
                   % (fc.link(*x["a"]), e(x["a"][0]), fc.link(*x["b"]), e(x["b"][0]), p(x["overlap"], 0),
                      " <span class='sub'>(mínimo)</span>" if x["partial"] else "", e(", ".join(x["common"]))))
    body.append("<h2>Fondos que se parecen</h2><p class='sub'>Parecido (cálculo) = suma, inversión por inversión, del "
                "menor de los dos porcentajes en lo que tienen en común (acciones, ETFs y fondos con nombre). 100 % "
                "sería la misma cartera. En BBVA solo se conocen las 10 mayores posiciones, así que su parecido real "
                "puede ser mayor.</p>" + table(["Fondo A", "Fondo B", "Parecido", "En común (las mayores)"], prs,
                                               "Ninguna pareja de 50 % o más."))
    body += debt_composition(doc)
    body += fc.render_unmatched(fc.Data(_me(), doc, {}))
    body.append("<h2>Todos los fondos</h2>")
    for op in ("GBM", "Sura", "Valmex", "BBVA"):
        xs = sorted([o for o in A if o["op"] == op], key=lambda o: o["fund"])
        if not xs:
            continue
        rows = []
        for o in xs:
            r = o.get("ret") or {}
            pf = ports.get((o["op"], o["fund"])) or {}
            if o["kind"] == "completa":
                chk = "suma %s" % p(pf.get("sum_pct"), 2) if pf.get("sum_pct") is not None else "n/d"
            elif o["kind"] == "top10":
                chk = "10 mayores %s = total de la ficha %s" % (p(pf.get("sum_pct")), p(o.get("top10_total")))
            else:
                chk = "solo gráfica"
            rows.append("<tr><td class='l'><b>%s</b><br><span class='sub'>%s</span></td><td class='l'>%s</td>"
                        "<td class='l'>%s</td><td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td>"
                        "<td class='num'>%s</td><td class='l'>%s<br><span class='sub'>%s</span></td></tr>"
                        % (fc.link(o["op"], o["fund"]), e(chk), _comp(o), _tops(o, names), p(o["top10"], 0) if o["top"] else "n/d",
                           p(o["grouped_pct"], 0) if o["kind"] == "completa" else "n/d", p(r.get("y1")),
                           p(r.get("y3")), _link(o["src"]), e(o.get("date") or "")))
        body.append("<details><summary>%s: %d fondos</summary>%s</details>" % (e(op), len(xs), table(
            ["Fondo", "Composición", "Principales posiciones", "10 mayores", "Sin detalle", ux.best("12 meses"),
             ux.best("3 años"), "Documento"], rows)))
    body.append("<h2>Cómo se hizo</h2><div class='card'><ul>"
                "<li><b>Composición:</b> se agrupa con el título de sección que trae el propio documento (por ejemplo "
                "\"TRACKS EXTRANJEROS\" = ETFs). Valmex solo pone el código de tipo de valor; se usa el título que GBM y "
                "Sura dan a ese mismo código. Un código que no aparece en esos documentos se muestra como \"Código X\".</li>"
                "<li><b>Nombres de ETFs:</b> los documentos solo traen la clave. El nombre entre paréntesis es el que "
                "da Yahoo Finanzas para exactamente esa clave, solo si la registra como ETF o fondo con un único nombre.</li>"
                "<li><b>Abriendo un nivel:</b> cuando un fondo compra otro fondo de la misma operadora que también está "
                "aquí, se multiplica su peso por la cartera de ese fondo. Es una cuenta, no un dato publicado.</li>"
                "<li><b>Rendimientos:</b> de la página Rendimientos, solo cuando el nombre del fondo coincide.</li>"
                "<li>Las carteras cambian cada mes; esta es la última publicada.</li></ul></div>")
    return shell("carteras.html", "Fondos: carteras", body)


# ---------------------------------------------------------------- comisiones.html

GBM_SERIES_TEXT = ("una persona física con residencia en México y saldo menor a 800,000,000 queda en la serie <b>BO</b>. "
                   "Las series BO1 y BO2 piden saldos mayores a 800,000,000 y 1,000,000,000,001, como lo escribe la guía; "
                   "BOS requiere contratar servicios adicionales, que tienen su propio costo. Con plan personal de retiro "
                   "(PPR) corresponde BE.")


def series_rules(doc):
    """What the documents say about who buys each series: GBM's guide (copied), a Sura example from its DICI
    (the fund with the most persona física series that state an amount), Valmex's FI series."""
    items = ["<li><b>GBM</b> (%s): %s</li>" % (e(fd.GBM_GUIDE), GBM_SERIES_TEXT)]
    by = {}
    for x in doc.get("sura_series") or []:
        if x["adq"] == "Personas Físicas" and "$" in x["cond"]:
            by.setdefault(x["fund"], []).append(x)
    if by:
        fund = max(sorted(by), key=lambda k: len(by[k]))
        items.append("<li><b>Sura:</b> en varios fondos la serie depende de tu saldo en Sura. Ejemplo, %s según su DICI: "
                     "%s. Algunas series dicen \"sin monto mínimo\", pero el documento no explica quién puede "
                     "comprarlas; hay que preguntarle al distribuidor. Las series para planes personales de retiro "
                     "aparecen aparte.</li>" % (e(fund), e("; ".join("%s: %s" % (x["series"], fr_clean(x["cond"]))
                                                                    for x in by[fund][:4]))))
    items.append("<li><b>Valmex:</b> las series que terminan en FI son para personas físicas; cuál te toca depende de "
                 "los criterios de cada distribuidor (prospecto Valmex).</li>")
    return "<div class='card'><b>Lo que dicen los documentos sobre las series</b><ul>%s</ul></div>" % "".join(items)


def fr_clean(c):
    return fd._clean_cond(c)


def render_fees(doc):
    R = doc.get("fee_rows") or []
    X = {(a["op"], a["fund"]): a for a in doc.get("access") or []}
    trade = doc.get("trade_pct", fd.TRADE_PCT)
    body = ["<h1>¿Cuánto cuesta un fondo contra los ETFs que compra?</h1>"] + status(doc)
    body.append("<p class='sub'>Comisión anual total por serie copiada del Documento con Información Clave (DICI) de "
                "cada fondo (GBM y Sura) y de las Razones financieras mensuales de Valmex (índice de gastos totales). "
                "Costo anual de cada ETF copiado de las listas oficiales de Vanguard México e iShares/BlackRock México. "
                "BBVA no publica la comisión en las páginas que se leen.</p>")
    E = sorted([r for r in R if r["etf_w"] >= 60], key=lambda r: -((r["rep_fee"] if r["rep_fee"] is not None else r["max"]) or 0))
    facts = []
    for r in E[:6]:
        fee = r["rep_fee"] if r["rep_fee"] is not None else r["max"]
        if fee is None:
            continue
        facts.append("<li><b>%s</b> (%s): %s en ETFs. Comisión del fondo %s al año%s; costo de sus ETFs con dato %s "
                     "(cubre %s de la cartera).</li>"
                     % (e(r["fund"]), e(r["op"]), p(r["etf_w"], 0), p(fee, 2),
                        " (serie %s, la más representativa según el DICI)" % e(r["rep"]) if r["rep_fee"] is not None
                        else " (la serie más cara)", p(r["etf_cost_on_known"], 2), p(r["etf_known"], 0)))
    if E:
        top = E[0]
        fee = top["rep_fee"] if top["rep_fee"] is not None else top["max"]
        if fee is not None:
            facts.append("<li><b>Lo que pagas al fondo se suma al costo de los ETFs</b>, porque el costo de cada ETF ya "
                         "está descontado de su precio. Con %s al año (%s), sobre $100,000 son unos %s al año (cálculo)."
                         "</li>" % (p(fee, 2), e(top["fund"]), money(1000 * fee)))
        wide = sorted([r for r in R if r["min"] is not None and r["max"] is not None], key=lambda r: -(r["max"] - r["min"]))[:3]
        if wide:
            facts.append("<li><b>La serie importa:</b> dentro del mismo fondo la comisión anual cambia mucho: %s. Quién "
                         "puede comprar cada serie lo dice el DICI (ver abajo).</li>" % e("; ".join(
                             "%s de %s a %s" % (r["fund"], p(r["min"], 2), p(r["max"], 2)) for r in wide)))
    if facts:
        body.append("<div class='card'><b>Lo principal</b><ul>%s</ul><span class='sub'>Comprar los ETFs directo tiene "
                    "otros costos (casa de bolsa, tipo de cambio, impuestos) que hay que sumar antes de decidir.</span>"
                    "</div>" % "".join(facts))
    rows = []

    def diffs(f):
        return " · ".join(money(100000 * (f * n - 2 * trade) / 100) for n in (1, 5, 10))
    for r in E:
        x = X.get((r["op"], r["fund"])) or {}
        alts = "<br>".join("%s: <b>%s</b>" % (e(t), p(v, 2)) for t, v in x.get("alts") or []) or "n/d"
        if x.get("acc") is not None:
            d, fee_s, rule = diffs(x["acc"]), p(x["acc"], 2), e(x["acc_rule"])
        elif x.get("pf_min") is not None:
            d = "%s<br><span class='sub'>a</span><br>%s" % (diffs(x["pf_min"]), diffs(x["pf_max"]))
            fee_s = "%s a %s" % (p(x["pf_min"], 2), p(x["pf_max"], 2))
            rule = e(x.get("acc_rule") or "El documento no dice cuál serie toca; ver la lista")
        else:
            d, fee_s, rule = "n/d", "n/d", "no encontrado"
        rows.append("<tr><td class='l'><b>%s</b><br><span class='sub'>%s</span></td><td class='l sub'>%s</td>"
                    "<td class='num'><b>%s</b></td><td class='l sub'>%s</td><td class='num'>%s<br><span class='sub'>"
                    "cubre %s</span></td><td class='num'>%s</td></tr>"
                    % (fc.link(r["op"], r["fund"]), e(r["op"]), rule, fee_s, alts, p(r["etf_cost_on_known"], 2), p(r["etf_known"], 0), d))
    body.append("<h2>Si eres persona física en México</h2><p class='sub'>Qué serie corresponde según los documentos, "
                "en fondos con 60 %% o más en ETFs. Para comprar los ETFs directo se usa la comisión de la %s para "
                "GBM y GBM+: hasta 0.25 %% por operación más IVA = %s al comprar y otro tanto al vender. Otras casas "
                "de bolsa no se revisaron.</p>" % (e(fd.GBM_GUIDE), p(trade, 2)))
    body.append(table(["Fondo", "Serie que corresponde<br><span class='sub'>regla del documento</span>",
                       "Comisión anual", "Otras series para personas físicas", "Costo de sus ETFs",
                       "Diferencia acumulada sobre $100,000<br><span class='sub'>1 · 5 · 10 años (cálculo)</span>"],
                      rows))
    body.append("<p class='sub'>Diferencia acumulada (cálculo) = comisión anual del fondo × años × $100,000, menos "
                "comprar y vender los ETFs una vez (%s + %s). Sin interés compuesto. No incluye la comisión de compra y "
                "venta del fondo, rebalanceos, tipo de cambio ni impuestos.</p>" % (p(trade, 2), p(trade, 2)))
    body.append(series_rules(doc))
    trs = []
    for r in E:
        fee = r["rep_fee"]
        trs.append("<tr><td class='l'><b>%s</b><br><span class='sub'>%s</span></td><td class='num'>%s</td>"
                   "<td class='num'>%s</td><td class='num'>%s</td><td class='num'><b>%s</b>%s</td><td class='num'>%s a %s</td>"
                   "<td class='num'>%s</td><td class='num'>%s</td></tr>"
                   % (fc.link(r["op"], r["fund"]), e(r["op"]), p(r["etf_w"], 0), p(r["etf_cost_on_known"], 2), p(r["etf_known"], 0),
                      p(fee, 2), " <span class='sub'>(%s)</span>" % e(r["rep"]) if fee is not None and r["rep"] else "",
                      p(r["min"], 2), p(r["max"], 2), money(1000 * fee) if fee is not None else "n/d",
                      p((r.get("ret") or {}).get("y3"))))
    body.append("<h2>Fondos con 60 % o más en ETFs</h2><p class='sub'>Costo de sus ETFs = promedio ponderado del costo "
                "anual de los ETFs cuyo costo publica Vanguard o iShares; \"cubre\" dice qué parte de la cartera tiene ese "
                "dato. \"Serie más representativa\" es la que señala el DICI; Valmex no la indica. Diferencia al año "
                "(cálculo) = comisión del fondo × $100,000, sin contar los costos de comprar los ETFs directo.</p>")
    body.append(table(["Fondo", "En ETFs", ux.best("Costo de sus ETFs<br><span class='sub'>al año</span>", "min"), "Cubre",
                       ux.best("Comisión del fondo<br><span class='sub'>serie más representativa</span>", "min"),
                       "Rango entre series", "Diferencia al año<br><span class='sub'>sobre $100,000</span>",
                       ux.best("3 años<br><span class='sub'>por año</span>")],
                      trs))
    rows = []
    for r in E:
        it = sorted((r.get("etf_items") or {}).items(), key=lambda kv: -kv[1]["w"])
        det = "".join("<tr><td class='l'>%s</td><td class='num'>%s</td><td class='num'>%s</td><td class='l'>%s</td>"
                      "<td class='l sub'>%s</td></tr>" % (e(k), p(v["w"]), p(v["fee"], 2) if v["fee"] is not None
                                                          else "<span class='sub'>no encontrado</span>",
                                                          e(v["name"] or ""), e(v["src"] or ""))
                      for k, v in it if v["w"] >= 0.05)
        rows.append("<details><summary>%s (%s): %s en ETFs</summary>%s<span class='sub'>Cartera: %s</span></details>"
                    % (e(r["fund"]), e(r["op"]), p(r["etf_w"], 0), table(
                        ["ETF", "Peso en el fondo", "Costo anual", "Nombre según el emisor", "Fuente"], [det]),
                       _link(r["src"])))
    body.append("<h2>Los ETFs de cada fondo</h2>" + "".join(rows))
    rows = []
    for r in sorted(R, key=lambda r: -((r["rep_fee"] if r["rep_fee"] is not None else r["max"]) or 0)):
        rt = r.get("ret") or {}
        rows.append("<tr><td class='l'><b>%s</b> <span class='sub'>%s</span></td><td class='num'>%s</td>"
                    "<td class='num'>%s a %s</td><td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td>"
                    "<td class='l'>%s</td></tr>"
                    % (fc.link(r["op"], r["fund"]), e(r["op"]),
                       ("%s <span class='sub'>(%s)</span>" % (p(r["rep_fee"], 2), e(r["rep"]))) if r["rep_fee"] is not None
                       else "<span class='sub'>no indicada</span>", p(r["min"], 2), p(r["max"], 2),
                       ("%s / %s" % (p(r["buy"], 2), p(r["sell"], 2))) if r.get("buy") is not None else "n/d",
                       p(rt.get("y1")), p(rt.get("y3")), _link(r["fee_src"]) if r.get("fee_src") else ""))
    body.append("<h2>Comisiones de todos los fondos leídos</h2><p class='sub'>Comisión anual total que paga el fondo "
                "(se descuenta del precio). Ordenado de mayor a menor en la serie más representativa (la más cara en "
                "Valmex, que no la indica). Las series en 0.00 % no se usan para el rango.</p>")
    body.append(table(["Fondo", ux.best("Serie más representativa", "min"), "Rango entre series",
                       "Compra / venta<br><span class='sub'>hasta</span>", ux.best("12 meses"), ux.best("3 años"),
                       "Documento"], rows))
    body.append("<h2>Fuentes y límites</h2><div class='card'><ul>"
                "<li><b>GBM:</b> DICI de cada fondo; el total viene en pesos por cada $1,000 y aquí se muestra como "
                "porcentaje (÷10). Regla de series: %s.</li>"
                "<li><b>Sura:</b> DICI de cada fondo, tabla \"Comisiones pagadas por el fondo\", renglón Total; quién "
                "puede comprar cada serie, del encabezado de cada página del mismo DICI.</li>"
                "<li><b>Valmex:</b> Razones financieras del mes, índice de gastos totales por serie. Las series FI son "
                "para personas físicas.</li>"
                "<li><b>ETFs:</b> Vanguard México y iShares/BlackRock México. Los de otros emisores quedan como "
                "\"no encontrado\"; su costo no se estima.</li>"
                "<li><b>No medido:</b> comisión de la casa de bolsa al comprar ETFs, impuestos, tipo de cambio.</li>"
                "</ul></div>" % e(fd.GBM_RULE))
    return shell("comisiones.html", "Fondos: comisiones", body)


# ---------------------------------------------------------------- perfiles.html

DISCLAIMER = ("<div class='card warn'><b>Material educativo.</b> Datos públicos y cálculos explicados en esta página. "
              "No es asesoría financiera ni recomendación de compra o venta, y no considera tu situación personal. "
              "Rendimientos pasados no garantizan los futuros.</div>")


def _lv(n):
    return "<b>%d</b> <span class='sub'>%s</span>" % (n, e(fr.NAMES[n])) if n else "n/d"


def render_profiles(doc, cetes):
    levels = doc.get("risk") or {}
    series = doc["returns"].get("series") or {}
    rows, used = {}, {}
    for r in doc["returns"]["rows"]:
        k = "%s|%s" % (r["op"], r["fund"])
        sym, m = fr.conservative(r["op"], r["fund"], series)
        rows[k], used[k] = (m, sym) if m else (r, r["rep"])
    acc = {"%s|%s" % (a["op"], a["fund"]): a for a in doc.get("access") or []}
    fees = {"%s|%s" % (x["op"], x["fund"]): x for x in doc.get("fee_rows") or []}
    body = ["<h1>Riesgo del 1 al 5 y perfiles de ejemplo</h1>"] + status(doc) + [DISCLAIMER]
    body.append("<h2>Cómo se calcula el riesgo</h2><div class='card'><ol>"
                "<li><b>Por precio:</b> el nivel más alto entre la volatilidad del último año y la peor caída de los "
                "últimos 5 años (no se promedian).</li>"
                "<li><b>Concentración:</b> sube 1 nivel si las 4 acciones o FIBRAs más grandes pesan más de %d %% "
                "del fondo. Bonos de gobierno y ETFs no cuentan: no son una sola empresa. Solo con cartera completa.</li>"
                "<li><b>Dólar:</b> si el fondo se mueve con el dólar (correlación mayor a %.1f), el mínimo es 3.</li>"
                "<li><b>Calificación oficial:</b> si el documento del fondo trae una calificación de riesgo de mercado "
                "(escala oficial de 1 a 7, por ejemplo \"AAA/4\") y equivale a más riesgo, se usa esa. La equivalencia "
                "a esta escala es nuestra: 1→1, 2–3→2, 4–5→3, 6–7→4.</li>"
                "<li><b>Historia corta:</b> con menos de 3 años de precios se marca; ese periodo puede no incluir una "
                "crisis.</li></ol>" % (fr.CONC_PCT, fr.FX_CORR))
    cuts = []
    for n in range(1, 6):
        v = ("menos de %d %%" % fr.VOL_CUTS[0]) if n == 1 else ("%d %% a %d %%" % (fr.VOL_CUTS[n - 2], fr.VOL_CUTS[n - 1])
                                                               if n < 5 else "más de %d %%" % fr.VOL_CUTS[3])
        d = ("hasta %d %%" % fr.DD_CUTS[n - 1]) if n < 5 else "más de %d %%" % fr.DD_CUTS[3]
        cnt = sum(1 for x in levels.values() if x["level"] == n)
        cuts.append("<tr><td class='l'>%s</td><td class='l'>%s</td><td class='l'>%s</td><td class='num'>%d</td></tr>"
                    % (_lv(n), v, d, cnt))
    body.append(table(["Nivel", "Volatilidad anual", "Peor caída (5 años)", "Fondos"], cuts) + "</div>")
    # per level
    body.append("<h2>Fondos por nivel</h2><p class='sub'>Cada fondo tiene varias series con distinta comisión. Aquí "
                "se usa la serie con el <b>menor</b> rendimiento a 3 años que publica Yahoo (o a 12 meses si ninguna tiene "
                "3 años), para no presentar un fondo mejor de lo que le fue a alguna de sus series. Mediana = el valor de "
                "en medio de los fondos del nivel (cálculo). La comisión es la de la serie para persona física cuando el "
                "documento la indica.</p>")
    summ = []
    for n in range(1, 6):
        ks = [k for k, x in levels.items() if x["level"] == n]
        med = lambda key: fr.statistics.median([rows[k][key] for k in ks if rows[k].get(key) is not None]) \
            if any(rows[k].get(key) is not None for k in ks) else None
        summ.append("<tr><td class='l'>%s</td><td class='num'>%d</td><td class='num'>%s</td><td class='num'>%s</td>"
                    "<td class='num'>%s</td></tr>" % (_lv(n), len(ks), p(med("y1")), p(med("y3")), p(med("dd5"), 0)))
    body.append(table(["Nivel", "Fondos", "Mediana 12 meses", "Mediana 3 años<br><span class='sub'>por año</span>",
                       "Mediana peor caída"], summ))
    for n in range(1, 6):
        ks = sorted([k for k, x in levels.items() if x["level"] == n],
                    key=lambda k: -(rows[k]["y3"] if rows[k].get("y3") is not None else -99))
        trs = []
        for k in ks:
            r, x, a, f = rows[k], levels[k], acc.get(k) or {}, fees.get(k) or {}
            fee = a.get("acc") if a.get("acc") is not None else f.get("rep_fee")
            trs.append("<tr><td class='l'><b>%s</b><br><span class='sub'>%s · serie %s</span></td><td class='num'>%s</td>"
                       "<td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td><td class='l sub'>%s%s</td>"
                       "<td class='l sub'>%s</td></tr>"
                       % (fc.link(*k.split("|", 1)), e(k.split("|")[0]), e(used[k].replace(".MX", "")),
                          p(r.get("y1")), p(r.get("y3")), p(-x["dd"], 0), p(fee, 2),
                          e("; ".join(x["why"])), " · historia corta" if x["short"] else "", e(x["rating"] or "")))
        if trs:
            body.append("<details id='nivel-%d'><summary>Nivel %d (%s): %d fondos</summary>%s</details>" % (
                n, n, e(fr.NAMES[n]), len(trs), table(["Fondo", ux.best("12 meses"), ux.best("3 años"),
                                                    ux.best("Peor caída", "absmin"), ux.best("Comisión anual", "min"),
                                                    "Por qué este nivel", "Calificación oficial"], trs)))
    none = sorted(k for k, x in levels.items() if not x["level"])
    if none:
        body.append("<p class='sub'>Sin nivel por datos de precio dudosos: %s.</p>" % e(", ".join(
            k.replace("|", " ") for k in none)))
    # fund against its ETFs
    reps = doc.get("replicas") or []
    trs = []
    for x in sorted(reps, key=lambda x: -x["etf_w"]):
        fm, rm = x.get("fund_m") or {}, x.get("replica_m")
        k = "%s|%s" % (x["op"], x["fund"])
        if not rm:
            trs.append("<tr><td class='l'><b>%s</b><br><span class='sub'>%s</span></td><td class='l sub' colspan='7'>"
                       "Sin réplica: solo hay precios de ETFs que cubren %s de sus ETFs (faltan %s).</td></tr>"
                       % (fc.link(x["op"], x["fund"]), e(x["op"]), p(x["cover"], 0), e(", ".join(x["missing"][:8]))))
            continue
        cells = []
        for key in ("y1", "y3", "y5"):
            a, b = fm.get(key), rm.get(key)
            d = None if a is None or b is None else b - a
            cells.append("<td class='num'>%s<br>%s<br><span class='%s'>%s</span></td>"
                         % (p(a), p(b), "up" if (d or 0) > 0 else "down", p(d, 1, True) if d is not None else "n/d"))
        lv = (levels.get(k) or {}).get("level")
        trs.append("<tr><td class='l'><b>%s</b><br><span class='sub'>%s · serie %s</span></td><td class='num'>%s</td>"
                   "%s<td class='num'>%s<br>%s</td><td class='num'>%s<br>%s</td><td class='num'>%s<br>%s</td>"
                   "<td class='l sub'>%s</td></tr>"
                   % (fc.link(x["op"], x["fund"]), e(x["op"]), e((x.get("fund_series") or "n/d").replace(".MX", "")) +
                      (" (%s)" % e(x["fund_why"]) if x.get("fund_why") else "") +
                      ("<br>réplica desde %s" % e(fecha(x["replica_start"])) if x.get("replica_start") else ""),
                      p(x["cover"], 0), "".join(cells), p(fm.get("dd5"), 0), p(rm.get("dd5"), 0),
                      _lv(lv), _lv(x.get("replica_level")), p(x["fee"], 2), p(x["etf_cost"], 2),
                      e(", ".join("%s=%s" % (t, s) for t, s in sorted((x.get("symbols") or {}).items())))))
    body.append("<h2>El fondo contra comprar sus mismos ETFs</h2><p class='sub'>Cálculo para fondos con 60 %% o más en "
                "ETFs: los mismos ETFs con los pesos de su última cartera publicada, comprados y mantenidos, en pesos, "
                "menos comprar y vender una vez (%s + %s, Guía GBM). En cada celda: <b>fondo</b>, <b>réplica</b> y la "
                "diferencia (positiva = la réplica rindió más). Del fondo se usa la serie para persona física si Yahoo "
                "la publica; si no, la serie de menor rendimiento que publica. Límites: la cartera de hoy se aplica al pasado (el fondo pudo "
                "tener otra), no incluye impuestos ni el diferencial del tipo de cambio, y la réplica solo cubre los ETFs "
                "con precio.</p>" % (p(doc.get("trade_pct", fd.TRADE_PCT), 2), p(doc.get("trade_pct", fd.TRADE_PCT), 2)))
    body.append(table(["Fondo", "ETFs con precio", "12 meses<br><span class='sub'>fondo / réplica</span>",
                       "3 años por año", "5 años por año", "Peor caída", "Riesgo<br><span class='sub'>fondo / réplica</span>",
                       "Costo anual<br><span class='sub'>fondo / ETFs</span>", "Precios usados (Yahoo)"], trs,
                      "Sin fondos con 60 % o más en ETFs."))
    # profiles
    prof = doc.get("profiles") or {}
    trs = []
    for x in prof.get("past") or []:
        mix = ", ".join("%d %% en nivel%s %s" % (w, "es" if "-" in g else "", g.replace("-", " y ")) for g, w in x["mix"])
        trs.append("<tr><td class='l'><b>%s</b></td><td class='l'>%s</td><td class='num'>%s</td><td class='num'>%s</td>"
                   "<td class='num'>%s</td></tr>" % (e(x["name"]), e(mix), p(x["y1"]), p(x["y3"]), p(x["dd5"], 0)))
    body.append("<h2>Perfiles de ejemplo</h2><p class='sub'>Tres reglas fijas y públicas para ilustrar cómo cambia el "
                "resultado con el riesgo. Dentro de cada nivel se toman todos los fondos en partes iguales; no se elige "
                "ningún fondo. Lo que habría pasado es un cálculo con la mediana de cada nivel, con los fondos que existen "
                "hoy (los que cerraron no aparecen, lo que mejora los números) y la serie de menor rendimiento de cada "
                "fondo.</p>")
    if cetes.get("y1") is not None:
        trs.append("<tr><td class='l'>" + ux.REF + "<b>CETES 28 días</b></td><td class='l'>Mismo periodo, de Banxico, sin comisiones "
                   "(cálculo con la tasa de cada mes)</td><td class='num'>%s</td><td class='num'>%s</td><td class='num'>"
                   "0\u00a0%%</td></tr>" % (p(cetes.get("y1")), p(cetes.get("y3"))))
    ref = (" CETES 28 días hoy: %s. Los perfiles van hasta el último precio mensual de Yahoo; CETES hasta %s."
           % (p(cetes.get("rate"), 2), mes_txt(cetes.get("to"))) if cetes.get("rate") is not None else "")
    body.append(table(["Perfil", "Regla", ux.best("12 meses<br><span class='sub'>cálculo</span>"),
                       ux.best("3 años por año<br><span class='sub'>cálculo</span>"),
                       ux.best("Peor caída<br><span class='sub'>cálculo</span>", "absmin")],
                      trs) + "<p class='sub'>%s</p>" % e(ref.strip()))
    body += fc.render_profile_mix(fc.Data(_me(), doc, cetes))
    hist = cetes.get("history") or {}
    wins = hist.get("windows") or {}
    if wins:
        keys = sorted(wins, key=int)
        trs = ["<tr><td class='l'>%s<b>%s</b></td>%s</tr>" % (ux.REF if n == "CETES" else "", e(n), "".join(
            "<td class='num'>%s</td>" % p(wins[k].get(n)) for k in keys)) for n in [n for n, _ in fr.PROFILES] + ["CETES"]]
        heads = ["Perfil"] + [ux.best("%s<br><span class='sub'>%s a %s, por año</span>") % (
            "%d meses" % int(k) if int(k) < 100 else "Todo", e(mes_txt(wins[k]["start"])), e(mes_txt(wins[k]["end"])))
            for k in keys]
        mc = hist.get("monte_carlo") or {}
        body.append("<h3>Desde %s, contra CETES del mismo periodo</h3><p class='sub'>Cálculo con precios mensuales de "
                    "Yahoo de todos los fondos de cada nivel (en partes iguales, rebalanceo mensual; se cuenta un nivel "
                    "desde que tiene %d fondos con precio). CETES de Banxico. Le gana a CETES en 10 años (10,000 "
                    "historias armadas con pedazos de 12 meses de esta misma historia): %s. Detalle en "
                    "<a href='confianza.html'>¿Cuánto confiar?</a>.</p>"
                    % (e(mes_txt(hist.get("from"))), 3, e(", ".join(
                        "%s %d %%" % (n, (mc.get(n) or {}).get("120", {}).get("beat_pct", 0)) for n, _ in fr.PROFILES
                        if n in mc)) or "n/d"))
        body.append(table(heads, trs))
    body += render_risk_parity(cetes.get("risk_parity"))
    pp = doc.get("paper") or {}
    hist = pp.get("history") or []
    trs = ["<tr><td class='l'>%s</td>%s</tr>" % (e(fecha(h["date"])), "".join(
        "<td class='num'>%s</td>" % p(h["profiles"].get(n), 2, True) for n, _ in fr.PROFILES)) for h in reversed(hist)]
    body.append("<h3>Registro en papel</h3><p class='sub'>Empezó el %s con todos los fondos de cada nivel a su último "
                "precio, en partes iguales, y se valora una vez al mes con los precios nuevos. No rellena el pasado. "
                "Resultado acumulado desde el inicio, neto de las comisiones de los fondos (ya están en el precio), antes "
                "de impuestos.</p>" % e(fecha(pp.get("since"))))
    body.append(table(["Fecha"] + [ux.rbest(n) for n, _ in fr.PROFILES], trs, "Todavía sin registro."))
    body.append("<h2>Límites</h2><div class='card'><ul>"
                "<li>El nivel de riesgo describe cómo se movió el precio y lo que dicen los documentos; no predice el "
                "futuro.</li><li>Las estrategias son ejemplos con reglas fijas. Todavía no se ajustan por temporada, "
                "tasas, dólar ni geopolítica; eso se agregará solo con reglas que funcionen en pruebas.</li>"
                "<li>Impuestos: no incluidos. El trato fiscal de fondos y de ETFs del SIC es distinto; no se verificó en "
                "una fuente oficial.</li><li>Valmex y las operadoras que rechazan consultas automáticas tienen datos "
                "incompletos (ver arriba).</li></ul></div>" + DISCLAIMER)
    return shell("perfiles.html", "Fondos: riesgo y perfiles", body)


def render_risk_parity(rp):
    if not rp:
        return []
    out = ["<h3>Los mismos perfiles con paridad de riesgo (prueba fuera de muestra)</h3><p class='sub'>Hipótesis "
           "escrita antes de ver resultados: con la <b>misma volatilidad</b> que cada perfil fijo, repartir el riesgo "
           "en partes iguales entre las 4 categorías (deuda, mixto / deuda larga, dólar/internacional, renta "
           "variable) da más rendimiento y una peor caída menor, con t de la diferencia mensual de 2 o más. Cada mes, "
           "solo con los 36 meses anteriores: se calculan los pesos para que cada categoría aporte el mismo riesgo y "
           "la parte de esa mezcla (el resto en deuda) que iguala la volatilidad del perfil fijo; sin "
           "apalancamiento. Se aplica al mes siguiente. Cálculo con los mismos fondos que el registro en papel.</p>"]
    trs = []
    for n, x in rp["profiles"].items():
        ok = x["verdict"] == "WORKS"
        trs.append("<tr><td class='l'><b>%s</b></td><td class='num'>%s<br><span class='sub'>vol %s · caída %s</span></td>"
                   "<td class='num'>%s<br><span class='sub'>vol %s · caída %s</span></td><td class='num'>%s</td>"
                   "<td class='num'>%.2f</td><td class='l'><span class='badge %s'>%s</span></td></tr>"
                   % (e(n), p(x["rp"]["year_pct"], 2), p(x["rp"]["vol_pct"], 1), p(x["rp"]["drop_pct"], 1),
                      p(x["fixed"]["year_pct"], 2), p(x["fixed"]["vol_pct"], 1), p(x["fixed"]["drop_pct"], 1),
                      p(x["cetes_year_pct"], 2), x["t_vs_fixed"], "ok" if ok else "wait",
                      "FUNCIONA" if ok else "SIN VENTAJA COMPROBADA"))
    out.append(table(["Perfil", ux.rbest("Paridad de riesgo<br><span class='sub'>por año</span>"),
                      ux.rbest("Perfil fijo<br><span class='sub'>por año</span>"),
                      ux.rbest("CETES<br><span class='sub'>por año</span>", ref=True),
                      "t de la diferencia", "¿Pasó la prueba?"], trs))
    capped = [n for n, x in rp["profiles"].items() if x["reached_target_pct"] < 50]
    out.append("<p class='sub'>%s a %s (%d meses). Pesos promedio de la paridad de riesgo: %s.%s Ningún perfil, fijo o "
               "con paridad de riesgo, le ganó a CETES en este periodo.</p>"
               % (e(mes_txt(rp["from"])), e(mes_txt(rp["to"])), rp["months"],
                  e(", ".join("%s %s" % (c.lower(), p(100 * w, 0)) for c, w in rp["weights_avg"].items())),
                  e(" %s: la mezcla con paridad de riesgo es menos volátil que su objetivo y, sin apalancamiento, no lo "
                    "alcanza; por eso son la misma mezcla, con mucho menos riesgo que el perfil fijo." % " y ".join(capped))
                  if capped else ""))
    now = rp.get("now") or {}
    if now.get("profiles"):
        cats = list(now["weights"])
        trs = ["<tr><td class='l'><b>%s</b></td>%s</tr>" % (e(n), "".join(
            "<td class='num'>%s</td>" % p(100 * w[c], 0) for c in cats)) for n, w in now["profiles"].items()]
        out.append("<p class='sub'>Lo que diría la regla para el mes siguiente a %s (cálculo de la regla, no una "
                   "recomendación):</p>" % e(mes_txt(now["based_on"])))
        out.append(table(["Perfil"] + [e(c) for c in cats], trs))
    return out


# ---------------------------------------------------------------- main

def due(prev, today, force=False):
    if force or not prev or not prev.get("built") or "risk" not in prev:
        return True
    if any("fund" not in v for v in ((prev.get("returns") or {}).get("series") or {}).values()):
        return True                                  # built before series kept their fund name
    built = datetime.date.fromisoformat(prev["built"])
    if (built.year, built.month) != (today.year, today.month):
        return today.day >= REBUILD_DAY
    return bool(prev.get("problems")) and (today - built).days >= RETRY_DAYS


def cetes_ref(site):
    """CETES today and over the last 12 and 36 months (from base.json), and the profiles against CETES over the
    same months since 2018 (from confidence.json, when it exists)."""
    out = {}
    try:
        with open(os.path.join(site, "base.json"), encoding="utf-8") as fh:
            b = json.load(fh)
        n = b["now"]
        out = {"rate": n.get("cetes_rate_pct"), "y1": n.get("cetes_12m_pct")}
        c = (b.get("curves") or {}).get("cetes") or []
        if len(c) > 36:
            out["y3"] = round(100 * ((c[-1][1] / c[-37][1]) ** (1 / 3.0) - 1), 2)
            out["y3_from"], out["to"] = c[-37][0], c[-1][0]
        if len(c) > 60:
            out["y5"] = round(100 * ((c[-1][1] / c[-61][1]) ** (1 / 5.0) - 1), 2)
    except (OSError, ValueError, KeyError, TypeError, IndexError, ZeroDivisionError):
        pass
    try:
        with open(os.path.join(site, "confidence.json"), encoding="utf-8") as fh:
            conf = json.load(fh)
        out["history"] = conf.get("profiles") or None
        out["risk_parity"] = conf.get("risk_parity") or None
    except (OSError, ValueError, AttributeError):
        pass
    return out


def _me():
    """This module's names, for fund_cards (loaded by path, so it is not in sys.modules)."""
    return types.SimpleNamespace(**globals())


def write_pages(doc, site):
    cetes = cetes_ref(site)
    for name, text in (("fondos.html", render_returns(doc, cetes)), ("carteras.html", render_portfolios(doc)),
                       ("comisiones.html", render_fees(doc)), ("perfiles.html", render_profiles(doc, cetes))):
        with open(os.path.join(site, name), "w", encoding="utf-8") as fh:
            fh.write(text)
    fc.write(_me(), doc, cetes, site)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Fund pages (fondos.html, carteras.html, comisiones.html).")
    ap.add_argument("--site", default="trader/site")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--today")
    a = ap.parse_args(argv)
    today = datetime.date.fromisoformat(a.today) if a.today else datetime.datetime.now(datetime.timezone.utc).date()
    jpath = os.path.join(a.site, "fondos.json")
    os.makedirs(a.site, exist_ok=True)
    prev = None
    try:
        with open(jpath, encoding="utf-8") as fh:
            prev = json.load(fh)
    except (OSError, ValueError):
        prev = None
    if prev:
        write_pages(prev, a.site)                    # the pages exist even if the rebuild below is cut short
    if not due(prev, today, a.force):
        print("fund pages redrawn from fondos.json (%s)." % prev["built"], file=sys.stderr)
        return 0
    doc = fd.build(prev, today)
    fr.enrich(doc, prev, today, lambda m: print(m, file=sys.stderr))
    if not doc["returns"]["rows"] and not doc["portfolios"]:
        print("fund_panel.py: no data from any source; the previous pages stay.", file=sys.stderr)
        return 0
    with open(jpath, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False)
    write_pages(doc, a.site)
    print("fund pages written: %d funds with returns, %d portfolios, %d with fees; problems: %d"
          % (len(doc["returns"]["rows"]), len(doc["portfolios"]), len(doc["fee_rows"]), len(doc["problems"])),
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
