#!/usr/bin/env python3
"""The base layer page (base.html): where to keep money in pesos this month. Standard library only.

    python3 base_panel.py --site trader/site            # writes base.html and base.json

Runs baselayer.py's study on Yahoo's monthly closes (no COT) and shows this month's decision of
the two rules (trend_4 and dual momentum), each asset's state, and the record of every rule
against CETES since 2009. The decision only changes once a month, so the page is rebuilt only when
a new month has closed (base.json keeps the month it was built for); --force rebuilds anyway.
If Yahoo fails, the previous page stays. Written for an iframe with sandbox="": no JavaScript.
"""

import argparse
import datetime
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("bp_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bl = _load("baselayer")
db = _load("dashboard")
ly = bl.ly
scan = bl.scan

NAMES = {"SPY": "S&P 500 (SPY)", "EFA": "Países desarrollados sin EE. UU. (EFA)", "EEM": "Mercados emergentes (EEM)",
         "NAFTRAC.MX": "Bolsa mexicana (NAFTRAC)", "IEF": "Bonos del Tesoro de EE. UU. 7-10 años (IEF)",
         "GLD": "Oro (GLD)", "DBC": "Materias primas, canasta (DBC)", "CETES": "CETES"}
RULES = {"trend_4": "Tendencia en 4 activos", "dual_momentum": "Momentum dual", "permanent": "Permanente",
         "inverse_vol": "Reparto por riesgo", "spy_pesos": "S&P 500 en pesos", "naftrac": "NAFTRAC",
         "cetes": "CETES"}
COLORS = {"trend_4": "#2f5bd3", "dual_momentum": "#c2410c", "spy_pesos": "#7c3aed", "cetes": "#6b6b66"}
MONTHS_ES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
             "noviembre", "diciembre"]


def month_es(ym):
    y, m = ym.split("-")
    return "%s de %s" % (MONTHS_ES[int(m) - 1], y)


def mix_es(w):
    """{asset: weight} -> '25 % S&P 500 (SPY) · 75 % CETES', largest first."""
    if not w:
        return "sin datos"
    order = sorted(w.items(), key=lambda x: (-x[1], x[0]))      # largest first; ties by name
    return " · ".join("%.0f %% %s" % (v * 100, NAMES.get(a, a)) for a, v in order)


def choice_key(doc):
    """A short text that changes only when a rule's decision changes."""
    n = doc["now"]
    return "|".join("%s=%s" % (r, ",".join("%s:%.2f" % (a, v) for a, v in sorted((n.get(r) or {}).items())))
                    for r in ("trend_4", "dual_momentum"))


def svg_lines(curves, names, w=1000, h=300):
    """Several growth curves (1 = start) on a log scale, as inline SVG, with a legend."""
    import math
    series = [(n, curves[n]) for n in names if len(curves.get(n) or []) >= 2]
    if not series:
        return ""
    xs = [k for k, _ in series[0][1]]
    lo = min(math.log(v) for _, s in series for _, v in s)
    hi = max(math.log(v) for _, s in series for _, v in s)
    span, pad = (hi - lo) or 1, 10

    def X(i):
        return pad + i / float(max(1, len(xs) - 1)) * (w - 2 * pad)

    def Y(v):
        return h - pad - 14 - (math.log(v) - lo) / span * (h - 2 * pad - 14)
    out = ['<svg viewBox="0 0 %d %d" class="curve" role="img" aria-label="Crecimiento de 1 peso">' % (w, h)]
    for n, s in series:
        idx = {k: i for i, k in enumerate(xs)}
        pts = " ".join("%.1f,%.1f" % (X(idx[k]), Y(v)) for k, v in s if k in idx)
        out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="2"%s/>'
                   % (pts, COLORS.get(n, "#999"), ' stroke-dasharray="4 3"' if n == "cetes" else ""))
    out.append('<text x="%d" y="%d" class="lbl">%s</text>' % (pad, h - 2, xs[0]))
    out.append('<text x="%d" y="%d" class="lbl" text-anchor="end">%s</text>' % (w - pad, h - 2, xs[-1]))
    out.append("</svg>")
    legend = " ".join("<span style='color:%s'>━ %s: 1 peso → %.2f</span>" % (COLORS.get(n, "#999"), RULES[n], s[-1][1])
                      for n, s in series)
    return "".join(out) + "<p class='sub'>%s (escala logarítmica, en pesos, después de comisiones). Peor año = peores 12 meses seguidos; &gt; CETES = veces que le ganó a CETES en 12 meses.</p>" % legend


def render(doc, now):
    e = db.e
    n = doc["now"]
    month = month_es(n["month"])
    rows = []
    for a, s in n["assets"].items():
        above = s["above_10m"]
        badge = ("<span class='badge ok'>SOBRE</span>" if above else "<span class='badge no'>BAJO</span>"
                 if above is not None else "<span class='badge wait'>n/d</span>")
        r12 = s["r12_mxn_pct"]
        rows.append("<tr><td>%s<br><span class='sub'>%s</span></td><td>%s</td><td class='num %s'>%s</td></tr>" % (
            e(NAMES[a]), db.chart_links(a), badge, "up" if (r12 or 0) > n["cetes_12m_pct"] else "down", db.pct(r12)))
    stat_rows = []
    for name in ("trend_4", "dual_momentum", "permanent", "inverse_vol", "spy_pesos", "naftrac"):
        s = doc["base"].get(name) or doc["reference"].get(name) or {}
        if "yearly_pct" not in s:
            continue
        stat_rows.append("<tr><td>%s</td><td class='num'>%.1f %%</td><td class='num down'>%.1f %%</td>"
                         "<td class='num'>%.1f %%</td><td class='num'>%.0f %%</td></tr>" % (
                             e(RULES[name]), s["yearly_pct"], s["worst_drop_pct"], s["worst_12m_pct"] or 0,
                             100 * (s["beat_cetes_12m"] or 0)))
    c = doc["cetes"]
    body = [
        "<div class='tdash'><style>%s.tdash td:first-child{white-space:normal;min-width:110px}</style>" % db.CSS,
        "<p class='sub'><a href='index.html'>Panel cripto</a> · <a href='acciones.html'>Acciones: compras de "
        "directivos</a> · <b>Capa base</b> · <a href='dividendos.html'>Dividendos</a> · <a href='fondos.html'>Fondos</a> · <a href='resumen.html'>Resumen para decidir</a> · <a href='glosario.html'>Glosario</a></p>",
        "<h1>Capa base: dónde tener el dinero en pesos</h1>",
        "<div class='sub'>Decisión para %s · con cierres hasta %s · generado %s · se actualiza una vez al mes</div>"
        % (e(month), e(month_es(n["data_through"])), e(db.mx_time(now))),
        "<h2>La decisión del mes</h2><div class='grid'>",
        "<div class='card'><p><b>Tendencia en 4 activos</b> <span class='badge ok'>la más tranquila</span></p>"
        "<p style='font-size:18px'><b>%s</b></p><p class='sub'>S&amp;P 500, bonos, oro y materias primas, 25 %% "
        "cada uno, solo mientras su precio está sobre su promedio de 10 meses; la parte que no, en CETES. Peor "
        "caída desde 2009: %.1f %%.</p></div>" % (e(mix_es(n.get("trend_4"))), doc["base"]["trend_4"]["worst_drop_pct"]),
        "<div class='card'><p><b>Momentum dual</b> <span class='badge wait'>más movida</span></p>"
        "<p style='font-size:18px'><b>%s</b></p><p class='sub'>Todo en la mejor bolsa de 12 meses en pesos (EE. UU., "
        "desarrollados, emergentes o México) si le ganó a CETES; si no, todo en CETES. Peor caída desde 2009: "
        "%.1f %%.</p></div>" % (e(mix_es(n.get("dual_momentum"))), doc["base"]["dual_momentum"]["worst_drop_pct"]),
        "</div>",
        "<div class='card warn'><b>Investigación en papel, no es una recomendación.</b> Ninguna de estas reglas le "
        "ganó a CETES con suficiente consistencia en la prueba (2009 a hoy): rindieron 2 a 4 puntos más al año, con "
        "caídas. Lo que más rindió fue simplemente tener el S&amp;P 500 en pesos (%.1f %% al año), con caídas de "
        "hasta %.1f %%. %s: hoy %.2f %% al año.</div>"
        % (doc["reference"]["spy_pesos"]["yearly_pct"], doc["reference"]["spy_pesos"]["worst_drop_pct"],
           "CETES a 28 días según Banxico (primera subasta del mes)" if doc.get("cetes_source") == "banxico" else
           "CETES es una aproximación (tasa objetivo de Banxico menos 0,10)", n["cetes_rate_pct"]),
        "<h2>Cada activo hoy</h2><div class='card tbl'><table><tr><th>Activo</th><th>Promedio 10 m</th><th>12 m en "
        "pesos</th></tr>%s</table><p class='sub'>Verde: le ganó a CETES en 12 meses "
        "(%.1f %%). El promedio de 10 meses se mide en dólares, salvo NAFTRAC.</p></div>"
        % ("".join(rows), n["cetes_12m_pct"]),
        "<h2>Cómo les fue desde %s</h2><div class='card'>%s<div class='tbl'><table><tr><th>Regla</th>"
        "<th><!--best:max-->Al año</th><th><!--best:absmin-->Peor caída</th><th><!--best:max-->Peor año</th>"
        "<th><!--best:max-->&gt; CETES</th></tr>%s"
        "<tr><td><!--ref-->CETES</td><td class='num'>%.1f %%</td><td class='num'>0 %%</td><td class='num'>-</td>"
        "<td class='num'>-</td></tr></table></div><p class='sub'>Comisiones de 0,30 %% por operación, precios con "
        "dividendos, convertido a pesos al tipo de cambio de cada mes. Sin impuestos.</p></div>"
        % (e(month_es(c["from"])), svg_lines(doc["curves"], ["trend_4", "dual_momentum", "spy_pesos", "cetes"]),
           "".join(stat_rows), c["yearly_pct"]),
        "<div class='card'><b>Cómo usarlo.</b><ul><li>Se decide con el cierre del mes y se aplica durante el mes "
        "siguiente; recibes un aviso por Telegram cuando la decisión cambia.</li><li>Si quieres pocos sustos: "
        "CETES más la tendencia en 4 activos. Si aguantas caídas de una cuarta parte: una porción en el S&amp;P "
        "500.</li><li>Todos los ETF están en el SIC (se compran en pesos desde una casa de bolsa mexicana).</li>"
        "<li>No es asesoría financiera.</li></ul></div></div>"]
    return "\n".join(body)


def page(body):
    return db.ux.finish("<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' "
            "content='width=device-width,initial-scale=1'><meta name='robots' content='noindex,nofollow'>"
            "<meta http-equiv='refresh' content='3600'><title>Capa base</title></head>"
            "<body style='margin:0'>%s</body></html>" % body)


def due(prev, today, source="approximation"):
    """True when a new month has closed since base.json was built, there is none, or the CETES
    source changed (a token was added or stopped working)."""
    if not prev or "now" not in prev:
        return True
    if prev.get("cetes_source", "approximation") != source:
        return True
    y, m = today.year, today.month
    return prev["now"].get("month") != "%d-%02d" % (y, m)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Base layer page (base.html).")
    ap.add_argument("--site", default="trader/site")
    ap.add_argument("--cache", default=ly.CACHE)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    now = scan.parse_now(a.now)
    today = scan.to_eastern(now).date()
    jpath, hpath = os.path.join(a.site, "base.json"), os.path.join(a.site, "base.html")
    prev = None
    if os.path.exists(jpath):
        try:
            with open(jpath, encoding="utf-8") as fh:
                prev = json.load(fh)
        except (OSError, ValueError):
            prev = None
    real = bl.load_cetes(a.cache, today)
    if not a.force and not due(prev, today, "banxico" if real else "approximation"):
        # The data stay as built this month; the page is drawn again so layout changes (like the chart
        # links) show up without waiting for the next month.
        try:
            built = datetime.datetime.strptime(prev["built"], "%Y-%m-%dT%H:%M:%SZ")
            html = page(render(prev, built))
        except (KeyError, TypeError, ValueError) as ex:
            print("base_panel.py: cannot redraw from base.json (%s); rebuilding." % ex, file=sys.stderr)
        else:
            with open(hpath, "w", encoding="utf-8") as fh:
                fh.write(html)
            print("base.html redrawn from base.json for %s." % prev["now"]["month"], file=sys.stderr)
            return 0
    try:
        doc = bl.study(bl.load_prices(a.cache, today), None, real)
    except (bl.BLError, ly.LYError, scan.ScanError, KeyError, ValueError) as ex:
        print("base_panel.py: %s; the previous page stays." % ex, file=sys.stderr)
        return 0
    doc["built"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    doc["choice"] = choice_key(doc)
    os.makedirs(a.site, exist_ok=True)
    with open(jpath, "w", encoding="utf-8") as fh:
        json.dump({k: doc[k] for k in ("now", "base", "reference", "cetes", "curves", "built", "choice", "note",
                                         "cetes_source")},
                  fh, indent=1, default=str)
    with open(hpath, "w", encoding="utf-8") as fh:
        fh.write(page(render(doc, now)))
    print("base.html written for %s: %s" % (doc["now"]["month"], doc["choice"]), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
