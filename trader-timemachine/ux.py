#!/usr/bin/env python3
"""Reading aids shared by every panel page (standard library only, no JavaScript: the pages run in a
sandboxed iframe).

1. Best of each comparison. A table opts in with invisible HTML comments that the page builders put
   in their header and first cells:

       best("12 meses")            <th> whose highest number wins
       best("Peor caída", "absmin")   the number closest to zero wins (drops, whatever their sign)
       best("Volatilidad", "min")     the lowest number wins
       best("12 meses", "maxvs")   cells read "profile / CETES": highest first number wins, and the
                                    cell is marked below CETES when its first number is lower
       REF                          in a row's first cell: the CETES row of that table; numbers
                                    under it in a "max" column are marked below CETES
       SKIP                         in a row's first cell: the row does not compete (doubtful data)
       rbest("CETES 28 días")      row mode: the highest number of each row among these columns wins
       rbest("CETES 28 días", ref=True)  ...and this column is the CETES reference for the row

   finish() reads those marks on the final page: the best cell of each column (or row) turns green
   and bold, cells below CETES get a light red background, and the table gets a one-line legend.
   A cell below CETES is never marked best. Ties are all marked. A column needs two numbers or more.
   Nothing is marked by name: only the numbers printed in the cells are compared.

2. Glossary. finish() links the terms of GLOSSARY to glosario.html#term with the definition in the
   link's title, so it shows on mouse-over (like an Excel comment) and opens the glossary on a phone.
   Terms are linked in every table header and the first time they appear in the rest of the page;
   never inside a link, <summary>, <title> or <style>.

    python3 ux.py --site trader/site       # writes glosario.html
"""

import argparse
import html
import os
import re
import sys

e = html.escape

_HOW = ("max", "min", "absmin", "maxvs")


def best(label, how="max"):
    if how not in _HOW:
        raise ValueError(how)
    return "<!--best:%s-->%s" % (how, label)


def rbest(label, ref=False):
    return "<!--rbest%s-->%s" % (":ref" if ref else "", label)


REF = "<!--ref-->"
SKIP = "<!--skip-->"

CSS = (".tdash td.best{color:var(--ok);background:var(--okbg);font-weight:700}"
       ".tdash td.best .sub{font-weight:400}.tdash td.below{background:var(--nobg)}"
       ".tdash caption{caption-side:top;text-align:left;font-size:12px;color:var(--mute);padding:0 0 6px}"
       ".tdash caption .lg{display:inline-block;padding:0 6px;border-radius:4px}"
       ".tdash caption .lg.best{color:var(--ok);background:var(--okbg);font-weight:700}"
       ".tdash caption .lg.below{background:var(--nobg);color:var(--ink)}"
       ".tdash a.g{color:inherit;text-decoration:underline dotted;text-underline-offset:3px;cursor:help}"
       ".tdash dl.gl dt{font-weight:700;margin-top:12px}.tdash dl.gl dd{margin:2px 0 0 0}"
       ".tdash dl.gl dt:target,.tdash dl.gl dt:target+dd{background:var(--waitbg)}")

# ---------------------------------------------------------------- numbers in a cell

_NUM = re.compile(r"[-+\u2212]?\$?\d[\d,]*(?:\.\d+)?")


def numbers(cell_html, notes=False):
    """The numbers of a cell's main text, as floats. Lines after the first <br> are left out, and so are
    the smaller notes in <span class='sub'> unless notes=True (a "profile / CETES" cell)."""
    t = cell_html if notes else re.sub(r"<span class='sub'>.*?</span>", " ", cell_html, flags=re.S)
    t = re.split(r"<br\s*/?>", t)[0]
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    if re.search(r"\bn/d\b|no encontrado", t) and not _NUM.search(t):
        return []
    out = []
    for m in _NUM.finditer(t):
        s = m.group(0).replace("\u2212", "-").replace("$", "").replace(",", "")
        try:
            out.append(float(s))
        except ValueError:
            pass
    return out


# ---------------------------------------------------------------- tables

_TABLE = re.compile(r"<table\b[^>]*>.*?</table>", re.S)
_ROW = re.compile(r"<tr\b[^>]*>.*?</tr>", re.S)
_CELL = re.compile(r"<(t[dh])\b([^>]*)>(.*?)</\1>", re.S)


def _add_class(attrs, cls):
    m = re.search(r"class=(['\"])(.*?)\1", attrs)
    if m:
        return attrs[:m.start()] + "class=%s%s %s%s" % (m.group(1), m.group(2), cls, m.group(1)) + attrs[m.end():]
    return attrs + " class='%s'" % cls


def _value(cell, how):
    ns = numbers(cell, how == "maxvs")
    if not ns:
        return None, None
    v = abs(ns[0]) if how == "absmin" else ns[0]
    vs = ns[1] if how == "maxvs" and len(ns) > 1 else None
    return v, vs


MAX_TIES = 3


def _pick(vals, how, out=()):
    """Indexes of the winning values among those not in `out` (cells below CETES). Ties are all
    winners, but more than MAX_TIES of them (many funds at "0 %") stand out from nothing."""
    allv = [(i, v) for i, v in vals if v is not None]
    ok = [(i, v) for i, v in allv if i not in out]
    if len(allv) < 2 or not ok:
        return set()
    target = min(v for _, v in ok) if how in ("min", "absmin") else max(v for _, v in ok)
    win = {i for i, v in ok if v == target}
    if len(win) == len(allv) or len(win) > MAX_TIES:
        return set()
    return win


def mark_table(t):
    """Marks one table; returns (new html, marked best?, marked below?)."""
    rows = _ROW.findall(t)
    head = None
    for r in rows:
        if "<th" in r:
            head = r
            break
    if head is None or "<!--best:" not in head and "<!--rbest" not in head:
        return t, False, False
    hcells = _CELL.findall(head)
    ncol = sum(int((re.search(r"colspan='?(\d+)", a) or [0, 1])[1]) for _, a, _ in hcells)
    cols, rcols, rref = {}, [], None
    for i, (_, _, c) in enumerate(hcells):
        m = re.search(r"<!--best:(\w+)-->", c)
        if m:
            cols[i] = m.group(1)
        m = re.search(r"<!--rbest(:ref)?-->", c)
        if m:
            rcols.append(i)
            if m.group(1):
                rref = i
    body = [r for r in rows if r is not head and "<th" not in r]
    grid = []                                     # (row html, cells) for rows with one cell per column
    for r in body:
        cells = _CELL.findall(r)
        if len(cells) == ncol and len(cells) == len(hcells) and "colspan" not in r:
            grid.append((r, cells))
    marks = {}                                    # (row index, col) -> set of classes
    got_best = got_below = False
    ref_row = None
    for ri, (r, cells) in enumerate(grid):
        if REF in cells[0][2]:
            ref_row = ri
    for col, how in cols.items():
        vals, below = [], set()
        ref_v = None
        if ref_row is not None and how == "max":
            ref_v = _value(grid[ref_row][1][col][2], how)[0]
        for ri, (r, cells) in enumerate(grid):
            v, vs = _value(cells[col][2], how)
            if v is None:
                continue
            if how == "maxvs" and vs is not None and v < vs:
                below.add(ri)
            if ref_v is not None and ri != ref_row and v < ref_v:
                below.add(ri)
            if SKIP in cells[0][2]:
                continue
            vals.append((ri, v))
        win = _pick(vals, how, below)
        for ri in below:
            marks.setdefault((ri, col), set()).add("below")
            got_below = True
        for ri in win:
            marks.setdefault((ri, col), set()).add("best")
            got_best = True
    if rcols:
        for ri, (r, cells) in enumerate(grid):
            if SKIP in cells[0][2]:
                continue
            vals = [(c, _value(cells[c][2], "max")[0]) for c in rcols]
            ref_v = dict(vals).get(rref) if rref is not None else None
            below = {c for c, v in vals if v is not None and ref_v is not None and c != rref and v < ref_v}
            for c in below:
                marks.setdefault((ri, c), set()).add("below")
                got_below = True
            for c in _pick(vals, "max", below):
                marks.setdefault((ri, c), set()).add("best")
                got_best = True
    if not marks:
        return t, False, False
    out = t
    for ri, (r, cells) in enumerate(grid):
        if not any((ri, c) in marks for c in range(len(cells))):
            continue
        k = [0]

        def cell(m, ri=ri):
            c = k[0]
            k[0] += 1
            cls = marks.get((ri, c))
            if not cls:
                return m.group(0)
            return "<%s%s>%s</%s>" % (m.group(1), _add_class(m.group(2), " ".join(sorted(cls))), m.group(3), m.group(1))
        out = out.replace(r, _CELL.sub(cell, r), 1)
    return out, got_best, got_below


def legend(got_best, got_below, rows=False):
    parts = []
    if got_best:
        parts.append("<span class='lg best'>verde</span> = lo mejor de cada %s según estos datos (cálculo)"
                     % ("renglón" if rows else "columna"))
    if got_below:
        parts.append("<span class='lg below'>rojo suave</span> = por debajo de CETES del mismo periodo")
    return "<caption>%s. No es una recomendación.</caption>" % "; ".join(parts)


def highlight(page):
    def one(m):
        t, b, w = mark_table(m.group(0))
        if not (b or w):
            return t
        i = t.index(">") + 1
        return t[:i] + legend(b, w, "<!--rbest" in t and "<!--best:" not in t) + t[i:]
    return _TABLE.sub(one, page)


# ---------------------------------------------------------------- glossary
# (slug, pattern, shown name, definition). Plain, general definitions; where the panel uses its own
# rule, the definition says how this panel does it.

GLOSSARY = [
    ("cetes", r"CETES", "CETES",
     "Certificados de la Tesorería de la Federación: deuda del gobierno de México a corto plazo. Aquí se usan los de "
     "28 días, con la tasa que publica Banxico, como referencia de lo que se gana casi sin riesgo."),
    ("volatilidad", r"[Vv]olatilidad", "Volatilidad",
     "Cuánto sube y baja el precio. Aquí es la desviación estándar de los rendimientos, llevada a un año. Más "
     "volatilidad significa más sobresaltos, no necesariamente más pérdida."),
    ("peor-caida", r"[Pp]eor caída", "Peor caída",
     "La mayor baja desde un máximo hasta el punto más bajo que siguió, en porcentaje. Es lo que habrías llegado a "
     "perder si compraste en el peor momento."),
    ("anualizado", r"anualizado", "Anualizado",
     "Un rendimiento de un periodo corto convertido a su equivalente en un año. Con 3 meses puede exagerar mucho: un "
     "trimestre bueno multiplicado a un año casi nunca se repite."),
    ("por-ano", r"por año", "Por año",
     "Rendimiento promedio compuesto de cada año del periodo: el que, repetido cada año, da el resultado total."),
    ("mediana", r"[Mm]ediana", "Mediana",
     "El valor de en medio al ordenar los resultados: la mitad quedó arriba y la mitad abajo. Los casos extremos "
     "le afectan menos que al promedio."),
    ("uno-de-cada-10", r"1 de cada 10", "1 de cada 10",
     "En las simulaciones, 1 de cada 10 historias terminó con esa cifra o menos (o más, según la columna). Da el "
     "rango de resultados malos y buenos, no solo el de en medio."),
    ("le-gana-a-cetes", r"Le gana a CETES", "Le gana a CETES",
     "Porcentaje de las simulaciones en que el resultado terminó arriba de CETES en el mismo plazo."),
    ("sharpe", r"Sharpe(?: anual)?", "Sharpe",
     "Rendimiento por encima de CETES dividido entre la volatilidad: cuánto se ganó de más por cada unidad de "
     "riesgo."),
    ("probabilidad-real", r"Probabilidad de que (?:la ventaja )?sea real", "Probabilidad de que sea real",
     "Sharpe probabilístico: qué tan probable es que la regla de verdad le gane a CETES y no haya sido suerte, "
     "según cuántos años hay de datos, las caídas raras y los meses extremos."),
    ("corregida", r"Corregida por (?:\d+ )?reglas(?: probadas)?|Sharpe deflactado", "Corregida por reglas probadas",
     "Sharpe deflactado: la misma probabilidad, descontando que se probaron varias reglas. Entre muchas pruebas "
     "alguna sale bien por suerte; esta corrección lo toma en cuenta."),
    ("anos-necesarios", r"Años necesarios", "Años necesarios",
     "(1.96 / Sharpe anual)²: los años de datos que harían falta para distinguir esa ventaja de la suerte con 95 % "
     "de confianza."),
    ("intervalo-95", r"intervalo de 95 %", "Intervalo de 95 %",
     "Rango donde estaría el valor verdadero con 95 % de confianza, dado cuántos datos hay. Si incluye el 50 %, la "
     "probabilidad de subir no se distingue de un volado."),
    ("z", r"(?<=[\s>(])z(?= -?\d| de \d)", "z",
     "Diferencia medida en errores estándar: cuántas veces más grande es que lo que daría la suerte. Con muchas "
     "pruebas a la vez, se pide 3 o más."),
    ("t", r"t de la diferencia", "t de la diferencia",
     "Prueba t: la diferencia promedio de cada mes dividida entre su error. De 2 en adelante es poco probable que "
     "la diferencia sea solo suerte."),
    ("fuera-de-muestra", r"[Ff]uera de muestra", "Fuera de muestra",
     "Probar una regla con datos que no se usaron para diseñarla. Es la prueba honesta: dentro de la muestra los "
     "resultados casi siempre se ven mejor."),
    ("monte-carlo", r"Monte Carlo", "Monte Carlo",
     "Muchas simulaciones para ver el rango de resultados posibles. Aquí son 10,000 historias armadas con pedazos de "
     "12 meses de la historia real, en el mismo orden para todas las opciones."),
    ("paridad-de-riesgo", r"[Pp]aridad de riesgo", "Paridad de riesgo",
     "Repartir el dinero para que cada parte (deuda, mixto, dólar, acciones) aporte el mismo riesgo, en vez de la "
     "misma cantidad. Lo menos volátil recibe más dinero."),
    ("rebalanceo", r"[Rr]ebalanceo", "Rebalanceo",
     "Regresar cada parte de la mezcla a su porcentaje original cada cierto tiempo (aquí, cada mes)."),
    ("correlacion", r"[Cc]orrelación", "Correlación",
     "Qué tanto se mueven juntos dos precios: 1 = igual, 0 = sin relación, −1 = al revés."),
    ("etf", r"ETFs?", "ETF",
     "Fondo que cotiza en bolsa como una acción. La mayoría replica un índice (por ejemplo el S&P 500) y cobra poco."),
    ("sic", r"SIC", "SIC",
     "Sistema Internacional de Cotizaciones de la Bolsa Mexicana: permite comprar desde México, en pesos, acciones "
     "y ETFs extranjeros."),
    ("fibra", r"FIBRAs?", "FIBRA",
     "Fideicomiso de inversión en bienes raíces que cotiza en la bolsa mexicana. Reparte la mayor parte de las "
     "rentas que cobra."),
    ("reporto", r"[Rr]eporto", "Reporto",
     "Préstamo de muy corto plazo (muchas veces de un día) con bonos del gobierno como garantía. Es la parte casi "
     "de efectivo de un fondo."),
    ("bondes", r"BONDES[DFG]?", "BONDES",
     "Bonos de Desarrollo del Gobierno Federal. Su interés se ajusta con la tasa de cada día, así que su precio se "
     "mueve poco cuando cambian las tasas."),
    ("bonos-m", r"BONOS(?= \d)", "BONOS (Bonos M)",
     "Deuda del gobierno de México a tasa fija y plazo largo. Su precio sube cuando bajan las tasas y baja cuando "
     "suben. El número es la fecha de vencimiento (AAMMDD)."),
    ("udibonos", r"UDIBONOS?", "UDIBONOS",
     "Deuda del gobierno de México en UDIS, una unidad que sube con la inflación: su valor sube con la inflación y "
     "además paga una tasa fija."),
    ("dici", r"DICI", "DICI",
     "Documento con Información Clave para la Inversión: la ficha oficial de cada fondo, con su objetivo, "
     "comisiones, series y calificación."),
    ("serie", r"series?", "Serie",
     "Un mismo fondo se vende en varias series (por ejemplo A, B, BF, BO) para distintos clientes y montos. "
     "Invierten en la misma cartera, pero cobran distinta comisión y por eso rinden distinto."),
    ("persona-fisica", r"[Pp]ersonas? físicas?", "Persona física",
     "Persona que invierte a su nombre, no una empresa. Algunas series de los fondos son solo para personas "
     "físicas."),
    ("comision", r"Comisión anual|Comisión del fondo", "Comisión anual",
     "Lo que cobra el fondo cada año, como porcentaje de lo invertido. Ya viene descontado del precio: los "
     "rendimientos que se muestran son netos de esta comisión."),
    ("calificacion", r"[Cc]alificación oficial|[Cc]alificación de riesgo de mercado", "Calificación oficial",
     "Nota de una calificadora (Moody's, Fitch, HR Ratings, S&P) en el documento del fondo: letras para el riesgo "
     "de crédito (AAA = el más bajo) y un número de 1 a 7 para el riesgo de mercado (1 = el más bajo)."),
    ("riesgo-1-a-5", r"Riesgo(?=<br><span class='sub'>1 a 5)", "Riesgo del 1 al 5",
     "Escala de este panel: el nivel más alto entre la volatilidad del último año y la peor caída de 5 años, "
     "ajustado por concentración, dólar y calificación oficial. Se explica en Perfiles."),
    ("deuda", r"Deuda(?= <span class='sub'>\(\d)", "Deuda (categoría)",
     "Fondos con volatilidad anual menor a 2.5 %: lo que más se parece a CETES."),
    ("mixto", r"Mixto / deuda larga", "Mixto / deuda larga",
     "Fondos con volatilidad entre 2.5 % y 8 %: mezclan deuda, acciones y ETFs, o tienen deuda de plazo largo."),
    ("dolar-internacional", r"Dólar/internacional", "Dólar/internacional",
     "Fondos que se mueven con el dólar (correlación mayor a 0.5 con USD/MXN): ganan en pesos cuando sube el dólar "
     "y pierden cuando baja."),
    ("renta-variable", r"Renta variable", "Renta variable",
     "Acciones de México o del extranjero. Aquí, fondos con volatilidad anual de 8 % o más."),
    ("replica", r"[Rr]éplica", "Réplica",
     "Cálculo: comprar directamente los mismos ETFs que tiene el fondo, con los pesos de su última cartera "
     "publicada, para comparar contra el fondo."),
    ("inpc", r"INPC", "INPC",
     "Índice Nacional de Precios al Consumidor: mide la inflación en México. Aquí se toma de Banxico."),
    ("pesos-de-hoy", r"pesos de hoy", "Pesos de hoy",
     "Cantidades corregidas por la inflación: lo que valdría ese dinero con los precios de hoy. Así se comparan "
     "cifras de años distintos."),
    ("naftrac", r"NAFTRAC", "NAFTRAC",
     "ETF que replica el índice S&P/BMV IPC, las acciones más grandes de la Bolsa Mexicana."),
    ("sp500", r"S&(?:amp;)?P 500", "S&P 500",
     "Índice de las 500 empresas más grandes de Estados Unidos. Aquí se mide con el ETF SPY, en pesos."),
    ("capa-base", r"Capa base", "Capa base",
     "Página de este panel con reglas sencillas de largo plazo (portafolio permanente, tendencia, momento dual), "
     "medidas en pesos contra CETES."),
    ("permanente", r"[Pp]ermanente", "Permanente",
     "Regla de la capa base: 25 % CETES, 25 % S&P 500 (SPY), 25 % bonos del Tesoro de EE. UU. a 7-10 años (IEF) y "
     "25 % oro (GLD), rebalanceo mensual."),
    ("tendencia", r"[Tt]endencia(?=[^<]{0,3}</(?:td|th|b)>| \(|:)", "Tendencia",
     "Regla de la capa base: 25 % en cada uno de SPY, IEF, GLD y DBC mientras esté arriba de su promedio de 10 "
     "meses; lo que no, en CETES."),
    ("momento-dual", r"[Mm]omento dual", "Momento dual",
     "Regla de la capa base: cada mes, el mejor de SPY, EFA, EEM y NAFTRAC por rendimiento de 12 meses en pesos, "
     "si le ganó a CETES en esos 12 meses; si no, CETES."),
    ("atr", r"ATR", "ATR",
     "Average True Range: el movimiento promedio de un día (máximo menos mínimo, contando los saltos entre un día y "
     "otro), aquí en porcentaje del precio."),
    ("rsi", r"RSI(?: 14)?", "RSI",
     "Índice de fuerza relativa de 14 días, de 0 a 100. Arriba de 70 se suele leer como sobrecompra y abajo de 30 "
     "como sobreventa."),
    ("media-200", r"(?:media|promedio) de 200 días", "Media de 200 días",
     "Promedio de los cierres de los últimos 200 días. Estar arriba se suele leer como tendencia de subida."),
    ("quintil", r"[Qq]uintil", "Quintil",
     "Las puntuaciones del pasado se ordenan y se dividen en 5 grupos iguales; el quintil dice en cuál cae la de "
     "hoy (1 = las más bajas, 5 = las más altas). El panel cripto solo confirma señales del quintil más alto."),
    ("stop", r"(?<![-\w])[Ss]top(?![-\w])", "Stop",
     "Precio de salida si la operación sale mal: limita la pérdida. Aquí, 1.5 veces el ATR debajo de la entrada."),
    ("r", r"(?<=\d)R(?!\w)", "R",
     "Lo que se arriesga en una operación, de la entrada al stop. +2R = ganó el doble de lo que arriesgaba; −1R = "
     "tocó el stop."),
    ("factor-de-beneficio", r"factor de beneficio", "Factor de beneficio",
     "Lo ganado en las operaciones ganadoras dividido entre lo perdido en las perdedoras. Más de 1 = ganó más de lo "
     "que perdió."),
    ("vela", r"vela diaria", "Vela diaria",
     "El resumen de precios de un día: apertura, máximo, mínimo y cierre. En cripto el día cierra a las 00:00 UTC "
     "(18:00 en Ciudad de México)."),
    ("fecha-ex", r"[Ff]echas? ex", "Fecha ex",
     "Primer día en que quien compra la acción ya no recibe el dividendo anunciado: hay que tenerla desde antes."),
    ("directivos", r"[Cc]ompras de directivos", "Compras de directivos",
     "Compras de acciones de su propia empresa que hacen consejeros y directivos con su dinero. En Estados Unidos "
     "las reportan a la SEC en el formulario 4, en 2 días hábiles."),
    ("sesiones", r"(?<!\w)ses\.|[Ss]esiones", "Sesiones",
     "Días en que abrió la bolsa (no cuentan fines de semana ni festivos)."),
    ("sec", r"(?<![\w/])SEC(?![\w/])", "SEC",
     "Comisión de Bolsa y Valores de Estados Unidos. Publica los reportes de las empresas en su sistema EDGAR."),
    ("banxico", r"Banxico", "Banxico",
     "Banco de México. De ahí salen la tasa de CETES (serie SF43936) y la inflación (INPC) que usa este panel."),
    ("fed", r"(?<!\w)Fed(?!\w)", "Fed",
     "Reserva Federal de Estados Unidos. Sus decisiones de tasas mueven al dólar y a los mercados."),
    ("isr", r"(?<!\w)ISR(?!\w)", "ISR",
     "Impuesto Sobre la Renta. Las cifras de este panel son antes de impuestos, salvo que se diga otra cosa."),
    ("iva", r"(?<!\w)IVA(?!\w)", "IVA",
     "Impuesto al Valor Agregado (16 % en general). Se cobra, por ejemplo, sobre las comisiones."),
    ("msci", r"MSCI", "MSCI",
     "Empresa que calcula índices de acciones (por ejemplo MSCI World o MSCI Emerging Markets); muchos ETFs los "
     "replican."),
]

_SKIP_IN = ("a", "summary", "title", "style", "script", "option", "caption", "h1", "svg", "button", "textarea")
# Whole words only; a pattern that starts with a lookbehind of its own (like "R" right after a number) sets
# its own start.
_GLOSS = [(s, re.compile((r"(?:%s)(?!\w)" if p.startswith("(?<=") else r"(?<!\w)(?:%s)(?!\w)") % p), name, d)
          for s, p, name, d in GLOSSARY]


def _link(slug, text, definition):
    return "<a class='g' href='glosario.html#%s' title='%s'>%s</a>" % (slug, e(definition, quote=True), text)


def gloss(page):
    """Links the glossary terms: every one in table headers, the first one elsewhere."""
    seen = set()
    parts = re.split(r"(<!--.*?-->|<[^>]+>)", page, flags=re.S)
    stack = []
    in_th = 0
    out = []
    i = 0
    while i < len(parts):
        tok = parts[i]
        if i % 2 == 1:                                         # a tag or a comment
            m = re.match(r"<(/?)([a-zA-Z0-9]+)", tok)
            if m:
                name = m.group(2).lower()
                if name == "th":
                    in_th += -1 if m.group(1) else 1
                elif name in _SKIP_IN:
                    if m.group(1):
                        if name in stack:
                            del stack[len(stack) - 1 - stack[::-1].index(name)]
                    else:
                        stack.append(name)
            out.append(tok)
            i += 1
            continue
        if stack or not tok.strip():
            out.append(tok)
            i += 1
            continue
        # A th header like "Riesgo<br><span class='sub'>1 a 5" needs the following tags to match;
        # those patterns only look ahead, so the text and the next few tokens are joined for matching.
        ahead = "".join(parts[i + 1:i + 6])
        text = tok
        spans = []
        for slug, rx, name, d in _GLOSS:
            if not in_th and slug in seen:
                continue
            for m in rx.finditer(text + ahead):
                if m.end() > len(text):
                    break
                if any(m.start() < b and a < m.end() for a, b, _ in spans):
                    continue
                spans.append((m.start(), m.end(), _link(slug, m.group(0), d)))
                if not in_th:
                    seen.add(slug)
                    break
        for a, b, rep in sorted(spans, reverse=True):
            text = text[:a] + rep + text[b:]
        out.append(text)
        i += 1
    return "".join(out)


def finish(page, glossary=True):
    """The last step of every page: CSS, best-of-column marks and glossary links."""
    page = highlight(page)
    if glossary:
        page = gloss(page)
    if "<style>" in page:
        page = page.replace("<style>", "<style>" + CSS, 1)
    return page


def glossary_page(base_css, nav=None):
    nav = NAV if nav is None else nav
    items = sorted(GLOSSARY, key=lambda g: g[2].lower())
    dl = "".join("<dt id='%s'>%s</dt><dd>%s</dd>" % (s, e(name), e(d)) for s, _, name, d in items)
    return ("<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' "
            "content='width=device-width,initial-scale=1'><meta name='robots' content='noindex,nofollow'>"
            "<title>Glosario</title></head><body style='margin:0'><div class='tdash'><style>%s</style>%s"
            "<h1>Glosario</h1><p class='sub'>Qué significa cada término o abreviatura de los paneles. En computadora, "
            "también aparece al pasar el cursor sobre las palabras subrayadas con puntos; en el celular, al tocarlas "
            "se abre esta página.</p><div class='card'><dl class='gl'>%s</dl></div>"
            "<p class='sub'>Material educativo con datos públicos. No es asesoría financiera ni recomendación de "
            "compra.</p></div></body></html>" % (base_css + CSS, nav, dl))


NAV = ("<p class='sub'><a href='resumen.html'>Resumen para decidir</a> · <a href='index.html'>Panel cripto</a> · "
       "<a href='acciones.html'>Acciones: compras de directivos</a> · <a href='base.html'>Capa base</a> · "
       "<a href='dividendos.html'>Dividendos</a> · <a href='fondos.html'>Fondos</a> · <a href='fichas.html'>Fichas por fondo</a> · <b>Glosario</b></p>")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Writes glosario.html.")
    ap.add_argument("--site", default="trader/site")
    a = ap.parse_args(argv)
    import importlib.util
    spec = importlib.util.spec_from_file_location("ux_dashboard", os.path.join(os.path.dirname(os.path.abspath(
        __file__)), "dashboard.py"))
    db = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(db)
    os.makedirs(a.site, exist_ok=True)
    with open(os.path.join(a.site, "glosario.html"), "w", encoding="utf-8") as fh:
        fh.write(glossary_page(db.CSS))
    print("glosario.html written: %d terms." % len(GLOSSARY), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
