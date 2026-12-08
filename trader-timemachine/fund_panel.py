#!/usr/bin/env python3
"""The fund pages: fondos.html (returns), carteras.html (official portfolios) and comisiones.html (fees
against the ETFs the funds hold). Data from funds.py, rebuilt once a month; redrawn on every run.

    python3 fund_panel.py --site trader/site          # writes the three pages and fondos.json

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

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("fp_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fd = _load("funds")
db = _load("dashboard")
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
PAGES = [("fondos.html", "Rendimientos"), ("carteras.html", "Carteras"), ("comisiones.html", "Comisiones")]


def fecha(iso):
    if not iso:
        return "n/d"
    d = datetime.date.fromisoformat(iso[:10])
    return "%d de %s de %d" % (d.day, MONTHS[d.month - 1], d.year)


def p(x, d=1, sign=False):
    if x is None:
        return "n/d"
    return (("%+." if sign else "%.") + str(d) + "f\u00a0%%") % x


def money(x):
    return "n/d" if x is None else "$" + format(int(round(x)), ",")


def nav(current):
    links = ["<a href='index.html'>Panel cripto</a>", "<a href='acciones.html'>Acciones: compras de directivos</a>",
             "<a href='base.html'>Capa base</a>", "<a href='dividendos.html'>Dividendos</a>"]
    funds = " / ".join("<b>%s</b>" % t if f == current else "<a href='%s'>%s</a>" % (f, t) for f, t in PAGES)
    return "<p class='sub'>%s · Fondos: %s</p>" % (" · ".join(links), funds)


def shell(current, title, body):
    return ("<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' "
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


def _ret_row(r, first):
    note = []
    if r.get("glitch"):
        note.append("saltos raros en los datos (más de 25 % en un día)")
    if r.get("y3") is None:
        note.append("historia corta")
    if r.get("n", 1) > 1 and r.get("y1min") is not None and r["y1max"] - r["y1min"] > 1.5:
        note.append("sus series van de %s a %s en 12 meses" % (p(r["y1min"]), p(r["y1max"])))
    return ("<tr><td class='l'>%s</td><td class='l'><b>%s</b><br><span class='sub'>%s · %d serie%s</span></td>%s"
            "<td class='l sub'>%s</td></tr>" % (e(first), e(r["fund"]), e(r["rep"]), r.get("n", 1),
                                                 "s" if r.get("n", 1) > 1 else "", _ret_cells(r), e("; ".join(note))))


RET_HEAD = ["Fondo", "3 meses<br><span class='sub'>anualizado</span>", "12 meses",
            "3 años<br><span class='sub'>por año</span>", "5 años<br><span class='sub'>por año</span>", "Peor caída",
            "Volatilidad<br><span class='sub'>anual</span>", "Notas"]


def _by_3y(r):
    return -(r["y3"] if r.get("y3") is not None else (r.get("y1") if r.get("y1") is not None else -99) - 100)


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
        body.append("<h2>%s <span class='sub'>(%d fondos)</span></h2><p class='sub'>%s Ordenado por rendimiento a 3 "
                    "años.</p>" % (e(cat), len(rs), e(CAT_DESC[cat])))
        body.append(table(["Operadora"] + RET_HEAD, [_ret_row(r, r["op"]) for r in rs]))
    body.append("<h2>Por operadora</h2>")
    for op in fd.OPS:
        rs = sorted([r for r in rows if r["op"] == op], key=lambda r: (CATS.index(r["cat"]), _by_3y(r)))
        if rs:
            body.append("<details><summary>%s: %d fondos</summary>%s</details>"
                        % (e(op), len(rs), table(["Tipo"] + RET_HEAD, [_ret_row(r, r["cat"]) for r in rs])))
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


def render_portfolios(doc):
    A, names = doc["analysis"], doc.get("etf_names") or {}
    full = [o for o in A if o["kind"] == "completa"]
    body = ["<h1>¿En qué invierten los fondos? Carteras oficiales</h1>"] + status(doc)
    body.append("<p class='sub'>Copiado de los documentos que publica cada operadora: cartera mensual (GBM, Sura, "
                "Valmex) y ficha técnica (BBVA, solo sus 10 mayores posiciones). Cada fondo enlaza a su documento. "
                "Solo se usa una cartera si sus renglones suman 100 % (en BBVA, el total que dice la ficha).</p>")
    cov = []
    for op, what in (("GBM", "Cartera mensual completa (PDF, gbmfondos.com.mx)"),
                     ("Sura", "Cartera mensual completa (PDF, suraim.com.mx)"),
                     ("Valmex", "Cartera mensual completa (página de cada fondo, operadoravalmex.mx)"),
                     ("BBVA", "Ficha técnica: 10 posiciones principales (PDF, portal.bbva.mx)")):
        xs = [o for o in A if o["op"] == op]
        dates = sorted({o["date"] for o in xs if o.get("date")})
        cov.append("<tr><td class='l'>%s</td><td class='l'>%s</td><td class='num'>%d</td><td class='l sub'>%s</td></tr>"
                   % (op, what, len(xs), e(", ".join(dates[-2:])) or "n/d"))
    cov.append("<tr><td class='l'>Banorte, Santander, Actinver, Scotia, Monex</td><td class='l' colspan='3'>No se "
               "leen: sus sitios no respondieron o rechazan las consultas automáticas (error 403). No se intenta "
               "saltar ese bloqueo; sus carteras se consultan a mano en sus páginas.</td></tr>")
    body.append("<h2>Qué se pudo leer</h2>" + table(["Operadora", "Documento", "Fondos", "Fecha del documento"], cov))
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
                    % (e(o["fund"]), e(o["op"]), p(o["ret"].get("y1")), p(o["ret"].get("y3")), p(o["ret"].get("dd"), 0),
                       _comp(o), lt, _tops(o, names), _link(o["src"]), e(o.get("date") or "")))
    body.append("<h2>Fondos con 12 % o más por año en 3 años, y su cartera</h2>")
    body.append(table(["Fondo", "12 meses", "3 años<br><span class='sub'>por año</span>", "Peor caída", "Composición",
                       "Principales posiciones", "Documento"], rows))
    prs = []
    for x in doc.get("pairs") or []:
        if x["overlap"] < 50:
            continue
        prs.append("<tr><td class='l'>%s <span class='sub'>%s</span></td><td class='l'>%s <span class='sub'>%s</span>"
                   "</td><td class='num'>%s%s</td><td class='l'>%s</td></tr>"
                   % (e(x["a"][1]), e(x["a"][0]), e(x["b"][1]), e(x["b"][0]), p(x["overlap"], 0),
                      " <span class='sub'>(mínimo)</span>" if x["partial"] else "", e(", ".join(x["common"]))))
    body.append("<h2>Fondos que se parecen</h2><p class='sub'>Parecido (cálculo) = suma, inversión por inversión, del "
                "menor de los dos porcentajes en lo que tienen en común (acciones, ETFs y fondos con nombre). 100 % "
                "sería la misma cartera. En BBVA solo se conocen las 10 mayores posiciones, así que su parecido real "
                "puede ser mayor.</p>" + table(["Fondo A", "Fondo B", "Parecido", "En común (las mayores)"], prs,
                                               "Ninguna pareja de 50 % o más."))
    body.append("<h2>Todos los fondos</h2>")
    for op in ("GBM", "Sura", "Valmex", "BBVA"):
        xs = sorted([o for o in A if o["op"] == op], key=lambda o: o["fund"])
        if not xs:
            continue
        rows = []
        for o in xs:
            r = o.get("ret") or {}
            rows.append("<tr><td class='l'><b>%s</b></td><td class='l'>%s</td><td class='l'>%s</td><td class='num'>%s"
                        "</td><td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td><td class='l'>%s</td>"
                        "</tr>" % (e(o["fund"]), _comp(o), _tops(o, names), p(o["top10"], 0) if o["top"] else "n/d",
                                   p(o["grouped_pct"], 0) if o["kind"] == "completa" else "n/d", p(r.get("y1")),
                                   p(r.get("y3")), _link(o["src"])))
        body.append("<details><summary>%s: %d fondos</summary>%s</details>" % (e(op), len(xs), table(
            ["Fondo", "Composición", "Principales posiciones", "10 mayores", "Sin detalle", "12 meses", "3 años",
             "Documento"], rows)))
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
    if facts:
        body.append("<div class='card'><b>Fondos que son casi solo ETFs</b><ul>%s</ul><span class='sub'>El costo de "
                    "cada ETF ya está descontado de su precio; la comisión del fondo se cobra además. Comprar los ETFs "
                    "directo tiene otros costos (casa de bolsa, tipo de cambio, impuestos) que hay que sumar.</span></div>"
                    % "".join(facts))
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
                    % (e(r["fund"]), e(r["op"]), rule, fee_s, alts, p(r["etf_cost_on_known"], 2), p(r["etf_known"], 0), d))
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
                    % (e(r["fund"]), e(r["op"]),
                       ("%s <span class='sub'>(%s)</span>" % (p(r["rep_fee"], 2), e(r["rep"]))) if r["rep_fee"] is not None
                       else "<span class='sub'>no indicada</span>", p(r["min"], 2), p(r["max"], 2),
                       ("%s / %s" % (p(r["buy"], 2), p(r["sell"], 2))) if r.get("buy") is not None else "n/d",
                       p(rt.get("y1")), p(rt.get("y3")), _link(r["fee_src"]) if r.get("fee_src") else ""))
    body.append("<h2>Comisiones de todos los fondos leídos</h2><p class='sub'>Comisión anual total que paga el fondo "
                "(se descuenta del precio). Ordenado de mayor a menor en la serie más representativa (la más cara en "
                "Valmex, que no la indica). Las series en 0.00 % no se usan para el rango.</p>")
    body.append(table(["Fondo", "Serie más representativa", "Rango entre series",
                       "Compra / venta<br><span class='sub'>hasta</span>", "12 meses", "3 años", "Documento"], rows))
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


# ---------------------------------------------------------------- main

def due(prev, today, force=False):
    if force or not prev or not prev.get("built"):
        return True
    built = datetime.date.fromisoformat(prev["built"])
    if (built.year, built.month) != (today.year, today.month):
        return today.day >= REBUILD_DAY
    return bool(prev.get("problems")) and (today - built).days >= RETRY_DAYS


def cetes_ref(site):
    try:
        with open(os.path.join(site, "base.json"), encoding="utf-8") as fh:
            n = json.load(fh)["now"]
        return {"rate": n.get("cetes_rate_pct"), "y1": n.get("cetes_12m_pct")}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def write_pages(doc, site):
    cetes = cetes_ref(site)
    for name, text in (("fondos.html", render_returns(doc, cetes)), ("carteras.html", render_portfolios(doc)),
                       ("comisiones.html", render_fees(doc))):
        with open(os.path.join(site, name), "w", encoding="utf-8") as fh:
            fh.write(text)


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
