#!/usr/bin/env python3
"""One page per fund (ficha-<operator>-<fund>.html), an index of them (fichas.html) and what the example
profiles hold, for the fund pages. Everything comes from fondos.json (built by funds.py and fund_risk.py);
this module only reads it, classifies each position by the code the official document prints and adds up.

Called by fund_panel.write_pages, which passes itself in (fp) for the shared page helpers:

    fund_cards.write(fp, doc, cetes, site)

Classification of a position (a calculation, explained on every ficha):
  * the "tipo de valor" code the portfolio prints (GBM, Sura, Valmex); "OTROS TIPO DE VALOR 91 - ..." counts
    as code 91;
  * BBVA's fact sheets print only the issuer and a description: government bonds are recognised by their
    issuer prefix (BONOS, UDIBONO, CETES, BONDES) or a description "Gubernamental México", UMS by the word UMS,
    "Reporto" and "Fondo ..." by the description, shares and ETFs by an issuer that the other documents list
    as one (or a ticker Yahoo lists as an ETF), and a description that starts with "Acciones" or "Bonos" gets
    its own kind ("según la descripción"). Anything else stays "Sin clasificar": nothing is guessed.
Written for an iframe with sandbox="": no JavaScript. Education, not advice.
"""

import datetime
import html
import os
import re

e = html.escape

# Debt codes of the Mexican "tipo de valor" catalogue, as titled in the GBM and Sura portfolios.
GOV = {"BI", "M", "MP", "S", "LF", "LG", "LD", "IM", "IQ", "IS", "2U"}
GOV_FX = {"D1", "D1SP", "D4", "D4SP"}
PUBLIC = {"95", "90", "CD", "JI", "JISP"}
PRIVATE = {"91", "93", "94", "F", "D2", "D2SP", "D8", "97"}
FLOATING = {"LF", "LG", "LD", "IM", "IQ", "IS"}
FIXED = {"M", "MP", "S"}
SHORT = {"BI"}
GOV_PREFIX = (("BONOS", "M"), ("UDIBONO", "S"), ("CETES", "BI"), ("BONDESF", "LF"), ("BONDESG", "LG"),
              ("BONDESD", "LD"), ("BPAG28", "IM"), ("BPAG91", "IQ"), ("BPA182", "IS"))

KINDS = [
    ("gob", "Gobierno de México", "CETES, BONOS, UDIBONOS, BONDES y bonos del IPAB."),
    ("gobfx", "Gobiernos, en otra moneda", "Bonos del gobierno de México colocados en el extranjero (UMS) y bonos "
                                            "del Tesoro de EE. UU."),
    ("pub", "Paraestatales, estados y organismos", "CFE, PEMEX, estados y municipios, banca de desarrollo y "
                                                   "organismos multilaterales."),
    ("priv", "Empresas y bancos", "Deuda de empresas privadas y de bancos, de corto o largo plazo, en pesos o en "
                                  "otra moneda."),
    ("odeuda", "Otra deuda", "Deuda con un código distinto de los anteriores."),
    ("rep", "Reporto", "Préstamo de uno o pocos días con bonos de garantía (casi siempre de gobierno)."),
    ("acc", "Acciones y FIBRAs", "Acciones de empresas y fideicomisos inmobiliarios o de infraestructura."),
    ("etf", "ETFs", "Fondos que cotizan en bolsa; pueden tener acciones o bonos (ver sus nombres)."),
    ("fondos", "Otros fondos", "Acciones de otros fondos de inversión."),
    ("accd", "Acciones, según la descripción", "La ficha de BBVA la describe como acciones (por ejemplo \"Acciones de "
                                               "Japón\"); puede ser un ETF o un fondo."),
    ("bond", "Bonos, según la descripción", "La ficha de BBVA la describe como bonos (por ejemplo \"Bonos del Tesoro de "
                                            "EE. UU.\"); puede ser un ETF o un fondo."),
    ("efe", "Efectivo", "Cuentas de cheques."),
    ("otros", "Otros valores sin detalle", "Renglones que el documento agrupa sin decir qué son."),
    ("nc", "Sin clasificar", "El documento no dice el tipo de valor y no se pudo reconocer."),
]
KIND_NAME = {k: n for k, n, _ in KINDS}
DEBT = ("gob", "gobfx", "pub", "priv", "odeuda", "rep", "bond")


# ---------------------------------------------------------------- names and links

def slug(text):
    t = text.lower().replace("+", "mas").replace("&", "y")
    for a, b in (("á", "a"), ("é", "e"), ("í", "i"), ("ó", "o"), ("ú", "u"), ("ñ", "n")):
        t = t.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")


def fname(op, fund):
    return "ficha-%s-%s.html" % (slug(op), slug(fund))


def link(op, fund, text=None):
    return "<a href='%s'>%s</a>" % (fname(op, fund), e(text if text is not None else fund))


def all_funds(doc):
    """(operator, fund) of every fund with prices or with a portfolio, sorted."""
    keys = {(r["op"], r["fund"]) for r in (doc.get("returns") or {}).get("rows") or []}
    keys |= {(o["op"], o["fund"]) for o in doc.get("analysis") or []}
    keys |= {(o["op"], o["fund"]) for o in doc.get("portfolios") or []}
    return sorted(keys)


def cat_id(cat):
    return "cat-" + slug(cat)


# ---------------------------------------------------------------- classification

def code_of(h):
    t = (h.get("tipo") or "").strip()
    m = re.match(r"OTROS TIPO DE VALOR (\S+)", t)
    return m.group(1) if m else t


def known_as(doc, bucket):
    """Issuers the documents with a 'tipo de valor' list under bucket, for BBVA's fact sheets that do not."""
    out = set()
    for f in doc.get("portfolios") or []:
        for h in f.get("holdings") or []:
            if h.get("bucket") == bucket and h.get("emisora"):
                out.add(h["emisora"].upper())
    return out


def known_shares(doc):
    return known_as(doc, "Acciones y FIBRAs")


def classify(h, shares=(), etfs=()):
    """The kind of one position (see the module docstring)."""
    b, c, sec = h.get("bucket"), code_of(h), (h.get("section") or "").upper()
    if h.get("block") == "REPORTO" or b == "Reporto":
        return "rep"
    if b == "Acciones y FIBRAs":
        return "acc"
    if b == "ETFs":
        return "etf"
    if b == "Otros fondos":
        return "fondos"
    if b == "Efectivo":
        return "efe"
    if b == "Otros valores":
        return "otros"
    if b == "Deuda":
        if c in GOV:
            return "gob"
        if c in GOV_FX:
            return "gobfx"
        if c in PUBLIC:
            return "pub"
        if c in PRIVATE:
            return "priv"
        return "odeuda"
    if b:                                   # "Código X": a code no document titles
        return "nc"
    # BBVA fact sheet: issuer and description only
    em = (h.get("emisora") or "").strip().upper()
    desc = (h.get("desc") or "").strip().lower()
    first = em.split(" ")[0] if em else ""
    words = " %s %s " % (em.lower(), desc)
    if any(first == p for p, _ in GOV_PREFIX) or "gubernamental méxico" in desc:
        return "gob"
    if " ums " in words:
        return "gobfx"
    if desc == "reporto" or em == "REPORTO":
        return "rep"
    if desc.startswith("fondo "):
        return "fondos"
    if em in etfs:
        return "etf"
    if em in shares:
        return "acc"
    if desc.startswith("acciones"):
        return "accd"
    if desc.startswith("bonos"):
        return "bond"
    return "nc"


def gov_code(h):
    """The catalogue code of a government position (BBVA: from the issuer prefix)."""
    c = code_of(h)
    if c:
        return c
    first = (h.get("emisora") or "").strip().upper().split(" ")[0]
    return dict(GOV_PREFIX).get(first, "")


def foreign(h):
    """True when the document says the position is in another currency or listed abroad (BBVA: its description
    says "en dólares", "en euros" or "UMS")."""
    c, sec = code_of(h), (h.get("section") or "").upper()
    if c.endswith("SP") or c in ("D1", "D2", "D4", "D8", "CHD", "1I"):
        return True
    words = " %s %s " % ((h.get("emisora") or "").lower(), (h.get("desc") or "").lower())
    if not h.get("bucket") and (" ums " in words or "en dólares" in words or "en euros" in words):
        return True
    return any(w in sec for w in ("TIPO DE CAMBIO", "SISTEMA INTERNACIONAL", "EXTRANJER", "DÓLARES", "DOLARES"))


def maturity(h, ref):
    """Years from ref to the maturity printed as YYMMDD in the series (BBVA: after the issuer), or None."""
    s = (h.get("serie") or "").strip()
    if not re.fullmatch(r"\d{6}", s):
        parts = (h.get("emisora") or "").split()
        s = parts[1] if len(parts) == 2 and re.fullmatch(r"\d{6}", parts[1]) else ""
    if not s:
        return None
    try:
        d = datetime.date(2000 + int(s[:2]), int(s[2:4]), int(s[4:]))
    except ValueError:
        return None
    y = (d - ref).days / 365.25
    return y if y > 0 else None


def composition(port, shares=(), etfs=()):
    """{kind: pct of the fund} of one portfolio, and the pct the document does not detail (top 10 only)."""
    out = {}
    for h in port.get("holdings") or []:
        k = classify(h, shares, etfs)
        out[k] = out.get(k, 0) + (h.get("pct") or 0)
    known = sum(out.values())
    rest = max(0.0, 100 - known) if port.get("kind") == "top10" else 0.0
    return out, rest


def risk_facts(port, ref, shares=(), etfs=()):
    """The numbers behind the risk types of one portfolio (all calculations on the document)."""
    hs = port.get("holdings") or []
    f = {"fixed": 0.0, "floating": 0.0, "short": 0.0, "years_w": 0.0, "years_pct": 0.0, "long10": 0.0,
         "credit": 0.0, "credit_items": [], "fx": 0.0, "equity_items": [], "etf_items": [], "fund_items": []}
    for h in hs:
        k, pct = classify(h, shares, etfs), h.get("pct") or 0
        if k == "gob" or (k == "rep"):
            c = gov_code(h) if k == "gob" else ""
            if k == "rep" or c in SHORT:
                f["short"] += pct
            elif c in FLOATING:
                f["floating"] += pct
            elif c in FIXED:
                f["fixed"] += pct
                y = maturity(h, ref)
                if y is not None:
                    f["years_w"] += y * pct
                    f["years_pct"] += pct
                    if y > 10:
                        f["long10"] += pct
        if k in ("pub", "priv"):
            f["credit"] += pct
            if h.get("emisora") and not h.get("grouped"):
                f["credit_items"].append(h)
        if k in ("acc", "accd"):
            f["equity_items"].append(h)
        if k == "etf":
            f["etf_items"].append(h)
        if k == "fondos":
            f["fund_items"].append(h)
        if foreign(h):
            f["fx"] += pct
    f["years"] = f["years_w"] / f["years_pct"] if f["years_pct"] else None
    big = sorted([h for h in hs if not h.get("grouped")], key=lambda h: -(h.get("pct") or 0))
    f["largest"] = big[0] if big else None
    return f


# ---------------------------------------------------------------- the data of one fund

class Data(object):
    """Indexes of fondos.json used by every ficha, built once."""

    def __init__(self, fp, doc, cetes):
        self.fp, self.doc, self.cetes = fp, doc, cetes or {}
        R = doc.get("returns") or {}
        self.rows = {(r["op"], r["fund"]): r for r in R.get("rows") or []}
        self.series = R.get("series") or {}
        self.ports = {(o["op"], o["fund"]): o for o in doc.get("portfolios") or []}
        self.analysis = {(o["op"], o["fund"]): o for o in doc.get("analysis") or []}
        self.risk = doc.get("risk") or {}
        self.ratings = doc.get("ratings") or {}
        self.fee_rows = {(x["op"], x["fund"]): x for x in doc.get("fee_rows") or []}
        self.access = {(x["op"], x["fund"]): x for x in doc.get("access") or []}
        self.fees = {}
        for x in doc.get("fees") or []:
            self.fees.setdefault((x["op"], x["fund"]), []).append(x)
        self.names = doc.get("etf_names") or {}
        self.shares = known_shares(doc)
        self.etfs = set(k.upper() for k in self.names) | known_as(doc, "ETFs")
        self.funds = all_funds(doc)
        self.keys = set(self.funds)
        try:
            self.ref = datetime.date.fromisoformat((doc.get("built") or "")[:10])
        except ValueError:
            self.ref = datetime.date.today()

    def level(self, key):
        x = self.risk.get("%s|%s" % key) or {}
        return x.get("level")

    def comp(self, key):
        o = self.ports.get(key)
        if not o or o.get("kind") == "solo_grafica" or not o.get("holdings"):
            return None, None
        return composition(o, self.shares, self.etfs)

    def comp_open(self, key):
        """comp() with each holding in another fund of the same operator replaced by that fund's own composition
        (one level, as in carteras.html); a fund without a portfolio stays "Otros fondos"."""
        comp, rest = self.comp(key)
        if comp is None:
            return None, None
        out = dict(comp)
        for h in self.ports[key].get("holdings") or []:
            inner = (key[0], h.get("emisora") or "")
            if classify(h, self.shares, self.etfs) != "fondos" or inner == key:
                continue
            ic, irest = self.comp(inner)
            if not ic:
                continue
            w = (h.get("pct") or 0) / 100.0
            out["fondos"] = out.get("fondos", 0) - w * 100
            for k, v in ic.items():
                out[k] = out.get(k, 0) + w * v
            if irest:
                rest += w * irest
        out = {k: v for k, v in out.items() if abs(v) > 1e-9}
        return out, rest

    def fx_open(self, key):
        """The share in another currency, opening funds of the same operator one level like comp_open."""
        o = self.ports[key]
        fx = risk_facts(o, self.ref, self.shares, self.etfs)["fx"]
        for h in o.get("holdings") or []:
            inner = (key[0], h.get("emisora") or "")
            if classify(h, self.shares, self.etfs) == "fondos" and inner != key and self.comp(inner)[0]:
                fx += (h.get("pct") or 0) / 100.0 * risk_facts(self.ports[inner], self.ref, self.shares, self.etfs)["fx"]
        return fx

    def fund_series(self, key):
        op, fund = key
        fd = self.fp.fd
        return sorted(((s, v) for s, v in self.series.items() if v.get("op") == op and
                       fd.series_fund(s, v) == fund), key=lambda sv: sv[0])


def legal_name(d, key):
    """The fund's legal name as Yahoo writes it (series named like "Gbm 118, S.A. de C.V., ..."), or None."""
    for _, v in d.fund_series(key):
        n = v.get("name") or ""
        if "," in n or len(n.split()) > 2:
            return n
    return None


def no_prices_reason(d, key):
    """Why a fund has no row in the returns table, from what the Yahoo search returned."""
    ss = d.fund_series(key)
    fd = d.fp.fd
    other = sorted("%s es la serie %s de %s" % (s.replace(".MX", ""), (v.get("name") or "").split()[-1], fd.series_fund(s, v))
                   for s, v in d.series.items() if v.get("op") == key[0] and s.upper().startswith(key[1].upper())
                   and fd.series_fund(s, v) != key[1] and len((v.get("name") or "").split()) == 2)
    note = (" Ojo: según Yahoo, %s (otro fondo)." % "; ".join(other[:3])) if other else ""
    if not ss:
        return ("Yahoo Finanzas no lista series con el nombre %s; puede cotizar con otra clave que no se puede "
                "confirmar con los datos que hay.%s" % (key[1], note))
    priced = [(s, v["m"]) for s, v in ss if v.get("m")]
    names = ", ".join(s.replace(".MX", "") for s, _ in ss[:8]) + (" y otras" if len(ss) > 8 else "")
    if not priced:
        return ("Yahoo Finanzas lista %d serie%s de este fondo (%s), pero no publica sus precios.%s"
                % (len(ss), "s" if len(ss) > 1 else "", names, note))
    last = max(m["end"] for _, m in priced)
    return ("Yahoo Finanzas lista %d serie%s (%s); su último precio es del %s, demasiado viejo para la tabla de "
            "rendimientos." % (len(ss), "s" if len(ss) > 1 else "", names, d.fp.fecha(last)))


def unmatched(d):
    """Portfolios whose fund has no row in the returns table, with the reason."""
    return [(k, no_prices_reason(d, k)) for k in sorted(d.ports) if k not in d.rows]


def render_unmatched(d):
    fp = d.fp
    xs = unmatched(d)
    if not xs:
        return []
    trs = ["<tr><td class='l'><b>%s</b><br><span class='sub'>%s</span></td><td class='l sub'>%s</td>"
           "<td class='l'>%s</td></tr>" % (link(*k), e(k[0]), e(legal_name(d, k) or "n/d"), e(why)) for k, why in xs]
    return ["<h2>Carteras sin precios</h2><p class='sub'>Fondos con cartera publicada que no aparecen en Rendimientos. Se "
            "buscó cada nombre en Yahoo Finanzas; un fondo se empareja solo por su clave (la de la serie, o la del "
            "documento al inicio de la clave de Yahoo cuando Yahoo da el nombre legal). No se emparejan fondos por "
            "parecido de nombre.</p>",
            fp.table(["Fondo", "Nombre legal según Yahoo", "Qué se encontró"], trs)]


def no_portfolio_reason(d, key):
    op = key[0]
    o = d.ports.get(key)
    if o and o.get("kind") == "solo_grafica":
        return ("La ficha técnica de BBVA de este fondo solo trae una gráfica por tipo de activo, sin tabla; los "
                "porcentajes no se copian de una imagen.")
    if op == "Valmex":
        return ("No encontrada: el sitio de Valmex rechaza las consultas automáticas (error 403) y no se intenta saltar "
                "ese bloqueo. La cartera se consulta a mano en operadoravalmex.mx.")
    if op in ("Banorte", "Santander", "Actinver", "Scotia", "Monex"):
        return ("No encontrada: las carteras de %s no se leen (su sitio no respondió o rechaza las consultas "
                "automáticas). Se consulta a mano en la página de la operadora." % op)
    return ("No encontrada: en los documentos que se leyeron de %s no hay una cartera con el nombre %s que cuadre "
            "al 100 %%." % (op, key[1]))


# ---------------------------------------------------------------- one ficha

def _p(fp, x, d=1, sign=False):
    return fp.p(x, d, sign)


def profiles_of(fr, level):
    """[(profile, group, weight)] of the example profiles whose rule takes this risk level."""
    out = []
    groups = fr.group_of(level) if level else []
    for name, mix in fr.PROFILES:
        for g, w in mix:
            if g in groups:
                out.append((name, g, w))
    return out


def _group_txt(g):
    return ("niveles %s" % g.replace("-", " y ")) if "-" in g else "nivel %s" % g


def summary(d, key):
    fp, fr = d.fp, d.fp.fr
    r = d.rows.get(key) or {}
    x = d.risk.get("%s|%s" % key) or {}
    a = d.analysis.get(key) or {}
    pts = []
    if r.get("cat"):
        pts.append("<li><b>Categoría:</b> <a href='fondos.html#%s'>%s</a>. %s</li>"
                   % (cat_id(r["cat"]), e(r["cat"]), e(fp.CAT_DESC.get(r["cat"], ""))))
    if x.get("level"):
        pts.append("<li><b>Riesgo %d de 5</b> (%s): %s%s. <a href='perfiles.html#nivel-%d'>Ver los fondos de este "
                   "nivel</a>.</li>" % (x["level"], e(fr.NAMES[x["level"]]), e("; ".join(x.get("why") or [])),
                                         "; historia corta (menos de 3 años)" if x.get("short") else "", x["level"]))
    elif x:
        pts.append("<li><b>Riesgo:</b> sin nivel por datos de precio dudosos.</li>")
    rating = d.ratings.get("%s|%s" % key)
    if rating and rating != "N/A":
        pts.append("<li><b>Calificación oficial</b> (como la escribe el documento): %s.</li>" % e(rating))
    prof = profiles_of(fr, x.get("level"))
    if prof:
        pts.append("<li><b>Perfiles de ejemplo que lo incluyen:</b> %s.</li>" % "; ".join(
            "<a href='perfiles.html#perfil-%s'>%s</a> (%d %% repartido en partes iguales entre los fondos de %s)"
            % (slug(n), e(n), w, e(_group_txt(g))) for n, g, w in prof))
    c3 = d.cetes.get("y3")
    if r.get("y3") is not None and c3 is not None:
        diff = r["y3"] - c3
        pts.append("<li><b>3 años:</b> %s por año, contra %s de CETES (%s; cálculo).</li>"
                   % (_p(fp, r["y3"]), _p(fp, c3), "%s más" % _p(fp, diff) if diff > 0 else "%s menos" % _p(fp, -diff)))
    elif r.get("y1") is not None and d.cetes.get("y1") is not None:
        pts.append("<li><b>12 meses:</b> %s, contra %s de CETES (cálculo).</li>" % (_p(fp, r["y1"]), _p(fp, d.cetes["y1"])))
    comp, rest = d.comp(key)
    if comp:
        top = sorted(comp.items(), key=lambda kv: -kv[1])[:3]
        pts.append("<li><b>Lo que más tiene</b> (cálculo sobre la cartera de %s): %s%s.</li>"
                   % (e(a.get("date") or (d.ports.get(key) or {}).get("date") or "n/d"),
                      ", ".join("%s %s" % (e(KIND_NAME[k]), _p(fp, v, 0)) for k, v in top),
                      "; el documento no detalla %s" % _p(fp, rest, 0) if rest >= 1 else ""))
    if not r:
        pts.append("<li><b>Precios:</b> %s Sin precios no hay rendimientos ni nivel de riesgo.</li>" % e(no_prices_reason(d, key)))
    return "<div class='card'><b>En pocas palabras</b><ul>%s</ul></div>" % "".join(pts)


def returns_block(d, key):
    fp, ux = d.fp, d.fp.ux
    r = d.rows.get(key)
    if not r:
        return []
    cells = "".join("<td class='num%s'>%s</td>" % (" down" if (r.get(k) or 0) < 0 else "", _p(fp, r.get(k)))
                    for k in ("y1", "y3", "y5", "dd", "vol"))
    rows = ["<tr><td class='l'><b>%s</b><br><span class='sub'>serie %s</span></td>%s</tr>"
            % (e(key[1]), e(r.get("rep", "").replace(".MX", "")), cells)]
    c = d.cetes
    if c.get("y1") is not None:
        rows.append("<tr><td class='l'>%s<b>CETES 28 días</b><br><span class='sub'>Banxico, sin comisiones</span></td>"
                    "<td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td><td class='num'></td>"
                    "<td class='num'></td></tr>" % (ux.REF, _p(fp, c.get("y1")), _p(fp, c.get("y3")), _p(fp, c.get("y5"))))
    out = ["<h2>Rendimiento contra CETES</h2><p class='sub'>Precios diarios de Yahoo Finanzas de la serie con más "
           "historia, netos de la comisión de esa serie, antes de impuestos. CETES: cálculo con la tasa de cada mes de "
           "Banxico, 12, 36 y 60 meses hasta %s. Datos del %s.</p>" % (e(fp.mes_txt(c.get("to"))), e(r.get("end") or "n/d")),
           fp.table(["", ux.best("12 meses"), ux.best("3 años<br><span class='sub'>por año</span>"),
                     ux.best("5 años<br><span class='sub'>por año</span>"), ux.best("Peor caída", "absmin"),
                     ux.best("Volatilidad<br><span class='sub'>anual</span>", "min")], rows)]
    ss = d.fund_series(key)
    fees = {x["series"]: x for x in d.fees.get(key) or []}
    if ss:
        trs = []
        for s, v in ss:
            m = v.get("m") or {}
            code = (v.get("name") or "").split()[-1] if len((v.get("name") or "").split()) > 1 else ""
            fee = fees.get(code)
            trs.append("<tr><td class='l'>%s%s<br><span class='sub'>%s</span></td><td class='num'>%s</td>"
                       "<td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td>"
                       "<td class='l sub'>%s</td></tr>"
                       % (ux.SKIP if (m.get("jump") or 0) >= 25 else "", e(s.replace(".MX", "")), e(v.get("name") or ""),
                          _p(fp, m.get("y1")), _p(fp, m.get("y3")), _p(fp, m.get("y5")), _p(fp, m.get("dd")),
                          _p(fp, fee["total"], 2) if fee else "n/d",
                          "saltos raros en los datos" if (m.get("jump") or 0) >= 25 else
                          ("desde %s" % e(m.get("start") or "n/d"))))
        out.append("<details><summary>%s en Yahoo</summary>%s<p class='sub'>Cada serie es para un tipo de "
                   "cliente y cobra una comisión distinta (la comisión sale del DICI cuando el nombre de la serie "
                   "coincide; si no, n/d).</p></details>"
                   % ("Su serie" if len(ss) == 1 else "Sus %d series" % len(ss), fp.table(["Serie", ux.best("12 meses"), ux.best("3 años"), ux.best("5 años"),
                                         ux.best("Peor caída", "absmin"), ux.best("Comisión anual", "min"), "Notas"], trs)))
    return out


def risk_block(d, key):
    """Interest rates, credit, shares, the dollar and concentration: what the portfolio and the prices show."""
    fp = d.fp
    p = lambda x, n=1: _p(fp, x, n)
    r = d.rows.get(key) or {}
    x = d.risk.get("%s|%s" % key) or {}
    o = d.ports.get(key)
    a = d.analysis.get(key) or {}
    comp, rest = d.comp(key)
    have = comp is not None
    f = risk_facts(o, d.ref, d.shares, d.etfs) if have else None
    trs = []
    miss = "<span class='sub'>Sin cartera: no se puede medir.</span>"

    def row(name, what, means):
        trs.append("<tr><td class='l'><b>%s</b></td><td class='l'>%s</td><td class='l sub'>%s</td></tr>" % (name, what, means))

    if have:
        debt = sum(comp.get(k, 0) for k in DEBT)
        parts = []
        if f["fixed"]:
            parts.append("%s en bonos de gobierno a tasa fija (BONOS y UDIBONOS)%s" % (
                p(f["fixed"], 0), ", a %.1f años en promedio hasta su vencimiento" % f["years"] if f["years"] else ""))
        if f["long10"] >= 1:
            parts.append("%s vence en más de 10 años" % p(f["long10"], 0))
        if f["floating"]:
            parts.append("%s a tasa variable (BONDES, IPAB)" % p(f["floating"], 0))
        if f["short"]:
            parts.append("%s en CETES y reporto (plazo corto)" % p(f["short"], 0))
        what = ("; ".join(parts) or "Sin bonos de gobierno en la cartera") + (
            ". Deuda en total: %s." % p(debt, 0) if debt else ".")
    else:
        what = miss
    row("Tasas de interés", what, "Si las tasas suben, el precio de un bono a tasa fija baja, y más entre más años le "
        "falten para vencer. La tasa variable y el plazo corto casi no tienen este riesgo.")
    if have:
        rated = sorted(f["credit_items"], key=lambda h: -(h.get("pct") or 0))
        cal = sorted({h.get("calif") for h in rated if h.get("calif")})
        what = ("%s en deuda de empresas, bancos, paraestatales o estados%s" % (
            p(f["credit"], 0), "; calificaciones que imprime el documento: %s" % e(", ".join(cal[:8])) if cal else "")
                if f["credit"] else "Sin deuda de empresas ni paraestatales en la cartera.")
        if rated:
            what += "<br><span class='sub'>Las mayores: %s</span>" % e(", ".join(
                "%s %s %s" % (h.get("emisora"), h.get("serie") or "", p(h.get("pct"))) for h in rated[:4]))
    else:
        what = miss
    rating = d.ratings.get("%s|%s" % key)
    if rating and rating != "N/A":
        what += "<br><span class='sub'>Calificación oficial del fondo: %s</span>" % e(rating)
    row("Crédito", what, "Que quien emitió la deuda no pague completo o a tiempo. El gobierno federal en pesos se "
        "considera el de menor riesgo en México; la calificación (AAA es la más alta) es la opinión de una agencia.")
    if have:
        eq = sorted(f["equity_items"], key=lambda h: -(h.get("pct") or 0))
        what = "%s en acciones y FIBRAs" % p(comp.get("acc", 0) + comp.get("accd", 0), 0)
        if eq:
            what += " (mayores: %s)" % e(", ".join("%s %s" % (h.get("emisora"), p(h.get("pct"))) for h in eq[:4]))
        if comp.get("etf"):
            et = sorted(f["etf_items"], key=lambda h: -(h.get("pct") or 0))
            what += "; %s en ETFs: %s" % (p(comp["etf"], 0), e(", ".join(
                "%s %s%s" % (h.get("emisora"), p(h.get("pct")),
                             " (%s)" % d.names[h["emisora"]]["name"] if isinstance(d.names.get(h.get("emisora")), dict)
                             and d.names[h["emisora"]].get("name") else "") for h in et[:4])))
        if comp.get("fondos"):
            what += "; %s en otros fondos" % p(comp["fondos"], 0)
    else:
        what = miss
    if r.get("vol") is not None:
        what += "<br><span class='sub'>Volatilidad de su precio en el último año: %s; peor caída: %s.</span>" % (
            p(r["vol"]), p(r.get("dd")))
    row("Acciones", what, "El precio de las acciones sube y baja mucho más que la deuda; a cambio, a plazos largos "
        "suele rendir más. Un ETF puede tener acciones o bonos: su nombre lo dice.")
    parts = []
    if have and f["fx"]:
        parts.append("%s de la cartera está en otra moneda o en el extranjero, según el documento" % p(f["fx"], 0))
    elif have:
        parts.append("La cartera no marca posiciones en otra moneda")
    if r.get("fxcorr") is not None:
        parts.append("correlación de su precio con el dólar en 2 años: %.2f%s" % (
            r["fxcorr"], " (se mueve con el dólar)" if r["fxcorr"] > fp.fr.FX_CORR else ""))
    row("Dólar", ("; ".join(parts) + ".") if parts else miss,
        "Si el peso se fortalece, lo que está en dólares vale menos pesos, y al revés. Correlación cerca de 1 = el "
        "precio sigue al dólar; cerca de 0 = no.")
    if have:
        big = f["largest"]
        what = "Las 10 mayores posiciones: %s%s" % (p(a.get("top10") if a.get("top10") is not None else None, 0),
                                                     "; la mayor, %s %s %s" % (e(big.get("emisora") or ""), e(big.get("serie") or ""),
                                                                               p(big.get("pct"))) if big else "")
        if o.get("kind") == "completa":
            what += "; %d posiciones con nombre" % (a.get("npos") or 0)
            if (a.get("grouped_pct") or 0) >= 1:
                what += "; %s agrupado sin nombre de emisora" % p(a["grouped_pct"], 0)
        if x.get("conc"):
            what += ". <b>Sube 1 nivel de riesgo</b>: sus 4 acciones o FIBRAs más grandes pesan más de %d %%" % fp.fr.CONC_PCT
        what += "."
    else:
        what = miss
    row("Concentración", what, "Entre menos posiciones y más pesa cada una, más depende el fondo de pocas empresas. "
        "Bonos de gobierno y ETFs no cuentan como una sola empresa.")
    return ["<h2>Tipos de riesgo</h2><p class='sub'>Cálculo sobre la última cartera publicada y los precios de Yahoo. "
            "Los tipos de valor se toman del código que imprime el documento; los años hasta el vencimiento, de la "
            "serie de cada bono (AAMMDD) contados desde el %s. Describe lo que hay hoy, no predice.</p>"
            % e(fp.fecha(d.doc.get("built"))),
            fp.table(["Riesgo", "Lo que muestra este fondo", "Qué significa"], trs)]


def composition_block(d, key):
    fp, ux = d.fp, d.fp.ux
    o = d.ports.get(key)
    comp, rest = d.comp(key)
    if comp is None:
        return ["<h2>Cartera</h2><div class='card warn'>%s</div>" % e(no_portfolio_reason(d, key))]
    a = d.analysis.get(key) or {}
    trs = ["<tr><td class='l'>%s</td><td class='num'>%s</td><td class='l sub'>%s</td></tr>"
           % (e(n), _p(fp, comp[k]), e(desc)) for k, n, desc in KINDS if comp.get(k, 0) >= 0.05]
    if rest >= 0.05:
        trs.append("<tr><td class='l'>Fuera de las 10 mayores</td><td class='num'>%s</td><td class='l sub'>La ficha "
                   "técnica solo publica las 10 mayores posiciones.</td></tr>" % _p(fp, rest))
    out = ["<h2>Cartera</h2><p class='sub'>Documento de %s: %s · fecha: %s · %s.</p>"
           % (e(key[0]), fp._link(o["src"]), e(o.get("date") or "n/d"),
              "cartera completa" if o.get("kind") == "completa" else "solo las 10 mayores posiciones"),
           fp.table(["Tipo (cálculo)", "Del fondo", "Qué es"], trs)]
    if a.get("lookthrough"):
        out.append("<p class='sub'>Abriendo sus fondos un nivel (cálculo): %s.</p>" % e(", ".join(
            "%s %s" % (k, _p(fp, v, 0)) for k, v in a["lookthrough"].items() if v >= 1)))
    hs = sorted([h for h in o.get("holdings") or [] if not h.get("grouped")], key=lambda h: -(h.get("pct") or 0))[:10]
    trs = []
    for h in hs:
        em = h.get("emisora") or ""
        k = classify(h, d.shares, d.etfs)
        own = (key[0], em) if k == "fondos" and (key[0], em) in d.keys else None
        nm = d.names.get(em) if k == "etf" else None
        trs.append("<tr><td class='l'><b>%s</b>%s</td><td class='l'>%s</td><td class='l sub'>%s</td><td class='l'>%s</td>"
                   "<td class='num'>%s</td></tr>"
                   % (link(own[0], own[1]) if own else e(em),
                      "<br><span class='sub'>%s</span>" % e(h.get("desc") or (nm or {}).get("name") or "")
                      if h.get("desc") or isinstance(nm, dict) and nm.get("name") else "",
                      e(h.get("serie") or ""), e(h.get("section") or KIND_NAME[k]), e(h.get("calif") or ""),
                      _p(fp, h.get("pct"), 2)))
    out.append("<h3>Las 10 mayores posiciones</h3>" + fp.table(
        ["Emisora", "Serie", "Tipo de valor<br><span class='sub'>como lo titula el documento</span>",
         "Calificación", "Del fondo"], trs))
    return out



def fees_block(d, key):
    fp = d.fp
    fr_ = d.fee_rows.get(key)
    ac = d.access.get(key) or {}
    if not fr_ and not d.fees.get(key):
        return ["<h2>Comisiones</h2><p class='sub'>No encontrado: la comisión de este fondo no está en los documentos "
                "que se leen (DICI de GBM y Sura, razones financieras de Valmex).</p>"]
    pts = []
    if fr_:
        if fr_.get("rep_fee") is not None:
            pts.append("<li>Serie más representativa según el DICI: <b>%s</b>, %s al año.</li>"
                       % (e(fr_.get("rep") or "n/d"), _p(fp, fr_["rep_fee"], 2)))
        if fr_.get("min") is not None:
            pts.append("<li>Entre sus %d series, de %s a %s al año.</li>"
                       % (fr_.get("nser") or 0, _p(fp, fr_["min"], 2), _p(fp, fr_["max"], 2)))
        if fr_.get("buy") is not None:
            pts.append("<li>Comisión por comprar / vender: hasta %s / %s.</li>" % (_p(fp, fr_["buy"], 2), _p(fp, fr_.get("sell"), 2)))
    if ac.get("acc") is not None:
        pts.append("<li>Persona física en México: <b>%s</b> al año. %s</li>" % (_p(fp, ac["acc"], 2), e(ac.get("acc_rule") or "")))
    elif ac.get("pf_min") is not None:
        pts.append("<li>Series para persona física: de %s a %s al año. %s</li>"
                   % (_p(fp, ac["pf_min"], 2), _p(fp, ac["pf_max"], 2), e(ac.get("acc_rule") or "El documento no dice cuál toca.")))
    src = (fr_ or {}).get("fee_src") or ((d.fees.get(key) or [{}])[0].get("src"))
    trs = ["<tr><td class='l'>%s</td><td class='num'>%s</td><td class='num'>%s</td></tr>"
           % (e(x["series"]), _p(fp, x.get("total"), 2),
              "%s / %s" % (_p(fp, x["buy"], 2), _p(fp, x.get("sell"), 2)) if x.get("buy") is not None else "n/d")
           for x in sorted(d.fees.get(key) or [], key=lambda x: (x.get("total") is None, x.get("total")))]
    out = ["<h2>Comisiones</h2><div class='card'><ul>%s</ul><span class='sub'>La comisión anual ya está descontada del "
           "precio. Documento: %s. Más en <a href='comisiones.html'>Comisiones</a>.</span></div>"
           % ("".join(pts) or "<li>n/d</li>", fp._link(src) if src else "n/d")]
    if trs:
        out.append("<details><summary>Comisión de cada serie</summary>%s</details>" % fp.table(
            ["Serie", fp.ux.best("Comisión anual", "min"), "Compra / venta<br><span class='sub'>hasta</span>"], trs))
    return out


def similar_block(d, key):
    fp = d.fp
    trs = []
    for x in d.doc.get("pairs") or []:
        a, b = tuple(x["a"]), tuple(x["b"])
        if key not in (a, b) or x["overlap"] < 20:
            continue
        other = b if a == key else a
        trs.append("<tr><td class='l'>%s <span class='sub'>%s</span></td><td class='num'>%s%s</td><td class='l'>%s</td></tr>"
                   % (link(*other) if other in d.keys else e(other[1]), e(other[0]), _p(fp, x["overlap"], 0),
                      " <span class='sub'>(mínimo)</span>" if x.get("partial") else "", e(", ".join(x.get("common")[:6]))))
    if not trs:
        return []
    return ["<h2>Fondos con cartera parecida</h2><p class='sub'>Parecido (cálculo) = suma, inversión por inversión, del "
            "menor de los dos porcentajes en lo que tienen en común. 100 % sería la misma cartera.</p>",
            fp.table(["Fondo", "Parecido", "En común (las mayores)"], trs[:8])]


def card(d, key):
    fp = d.fp
    op, fund = key
    body = ["<p class='sub'><a href='fichas.html'>Todas las fichas</a> · <a href='fichas.html#op-%s'>Fondos de %s</a></p>"
            % (slug(op), e(op)),
            "<h1>%s <span class='sub'>%s</span></h1>" % (e(fund), e(op))]
    if legal_name(d, key):
        body.append("<p class='sub'>Nombre legal según Yahoo Finanzas: %s</p>" % e(legal_name(d, key)))
    body += fp.status(d.doc)
    body.append(summary(d, key))
    body += returns_block(d, key)
    body += risk_block(d, key)
    body += composition_block(d, key)
    body += fees_block(d, key)
    body += similar_block(d, key)
    body.append(fp.DISCLAIMER)
    return fp.shell("", "%s (%s): ficha del fondo" % (fund, op), body)


# ---------------------------------------------------------------- index

def index(d):
    fp, ux = d.fp, d.fp.ux
    body = ["<h1>Fichas por fondo</h1>"] + fp.status(d.doc)
    full = sum(1 for k in d.funds if (d.ports.get(k) or {}).get("kind") == "completa")
    top = sum(1 for k in d.funds if (d.ports.get(k) or {}).get("kind") == "top10")
    body.append("<p class='sub'>Una página por fondo con su rendimiento contra CETES, nivel de riesgo y por qué, tipos de "
                "riesgo (tasas, crédito, acciones, dólar, concentración), cartera, comisiones y fondos parecidos. %d "
                "fondos: %d con cartera completa, %d con sus 10 mayores posiciones y %d sin cartera (cada ficha dice por "
                "qué). Las tablas de abajo mezclan categorías, así que no se resalta \"lo mejor\": para comparar, usa "
                "<a href='fondos.html'>Rendimientos</a> (por categoría) o <a href='perfiles.html'>Riesgo y perfiles</a> "
                "(por nivel).</p>" % (len(d.funds), full, top, len(d.funds) - full - top))
    body.append("<p class='sub'>Operadoras: %s</p>" % " · ".join(
        "<a href='#op-%s'>%s</a>" % (slug(op), e(op)) for op in fp.fd.OPS if any(k[0] == op for k in d.funds)))
    for op in fp.fd.OPS:
        ks = [k for k in d.funds if k[0] == op]
        if not ks:
            continue
        trs = []
        for k in sorted(ks, key=lambda k: k[1]):
            r = d.rows.get(k) or {}
            o = d.ports.get(k) or {}
            lv = d.level(k)
            fee = (d.access.get(k) or {}).get("acc")
            if fee is None:
                fee = (d.fee_rows.get(k) or {}).get("rep_fee")
            trs.append("<tr><td class='l'><b>%s</b></td><td class='l'>%s</td><td class='num'>%s</td><td class='num'>%s</td>"
                       "<td class='num'>%s</td><td class='num'>%s</td><td class='l sub'>%s</td></tr>"
                       % (link(*k), e(r.get("cat") or "n/d"), "<b>%d</b>" % lv if lv else "n/d", _p(fp, r.get("y1")),
                          _p(fp, r.get("y3")), _p(fp, fee, 2),
                          {"completa": "completa", "top10": "10 mayores", "solo_grafica": "solo gráfica"}.get(
                              o.get("kind"), "no encontrada")))
        body.append("<h2 id='op-%s'>%s <span class='sub'>(%d fondos)</span></h2>" % (slug(op), e(op), len(ks)))
        body.append(fp.table(["Fondo", "Categoría", "Riesgo<br><span class='sub'>1 a 5</span>", "12 meses",
                              "3 años<br><span class='sub'>por año</span>", "Comisión anual", "Cartera"], trs))
    body.append(fp.DISCLAIMER)
    return fp.shell("fichas.html", "Fondos: fichas", body)


# ---------------------------------------------------------------- profiles

def profile_mix(d):
    """For each example profile: {kind: pct of the part with a known portfolio}, the share of the profile that
    has one, the fx share and the funds behind it. Within each group every fund weighs the same (fund_risk)."""
    fr = d.fp.fr
    by_level = {}
    for k in d.funds:
        lv = d.level(k)
        if lv:
            by_level.setdefault(lv, []).append(k)
    out = []
    for name, mix in fr.PROFILES:
        tot, known, fx, funds = {}, 0.0, 0.0, []
        for g, w in mix:
            ks = [k for lv in fr.GROUPS[g] for k in by_level.get(lv, [])]
            if not ks:
                continue
            each = w / float(len(ks))
            for k in ks:
                comp, rest = d.comp_open(k)
                funds.append((k, g, each, comp is not None))
                if comp is None:
                    continue
                for kind, v in comp.items():
                    tot[kind] = tot.get(kind, 0) + each * v / 100.0
                known += each * (100 - rest) / 100.0
                fx += each * d.fx_open(k) / 100.0
        shares = {k: 100 * v / known for k, v in tot.items()} if known else {}
        out.append({"name": name, "mix": mix, "kinds": shares, "known": known,
                    "fx": 100 * fx / known if known else None, "funds": funds})
    return out


def render_profile_mix(d):
    fp = d.fp
    mixes = profile_mix(d)
    if not any(m["known"] for m in mixes):
        return []
    kinds = [k for k, _, _ in KINDS if any(m["kinds"].get(k, 0) >= 0.5 for m in mixes)]
    trs = ["<tr><td class='l'>%s</td>%s</tr>" % (e(KIND_NAME[k]), "".join(
        "<td class='num'>%s</td>" % _p(fp, m["kinds"].get(k, 0), 0) if m["known"] else "<td class='num'>n/d</td>" for m in mixes))
        for k in kinds]
    trs.append("<tr><td class='l'><b>Deuda en total</b></td>%s</tr>" % "".join(
        "<td class='num'><b>%s</b></td>" % _p(fp, sum(m["kinds"].get(k, 0) for k in DEBT), 0) for m in mixes))
    trs.append("<tr><td class='l'>En otra moneda o en el extranjero<br><span class='sub'>ya incluido arriba</span></td>%s</tr>"
               % "".join("<td class='num'>%s</td>" % _p(fp, m["fx"], 0) for m in mixes))
    trs.append("<tr><td class='l sub'>Parte del perfil con cartera conocida</td>%s</tr>" % "".join(
        "<td class='num sub'>%s</td>" % _p(fp, m["known"], 0) for m in mixes))
    out = ["<h2 id='composicion'>¿Qué hay dentro de cada perfil?</h2><p class='sub'>Cálculo: cada perfil reparte su peso "
           "entre los niveles de riesgo y, dentro de cada nivel, en partes iguales entre todos sus fondos; aquí se suma la "
           "última cartera publicada de cada fondo con ese mismo peso; un fondo que compra otro fondo de la misma "
           "operadora con cartera conocida se abre un nivel (se usa la cartera de ese otro fondo). Solo cuentan los fondos con cartera (completa o sus "
           "10 mayores posiciones): los porcentajes son de esa parte, y la última fila dice qué tanto del perfil es. "
           "La clasificación es la de las fichas.</p>",
           fp.table(["Tipo"] + ["<a href='#perfil-%s'>%s</a>" % (slug(m["name"]), e(m["name"])) for m in mixes], trs)]
    for m in mixes:
        groups = []
        for g, w in m["mix"]:
            fs = sorted([x for x in m["funds"] if x[1] == g], key=lambda x: (x[0][0], x[0][1]))
            if not fs:
                continue
            groups.append("<p><b>%d %% en %s</b> <span class='sub'>(%d fondos, %s cada uno; con cartera: %d)</span><br>%s</p>"
                          % (w, e(_group_txt(g)), len(fs), _p(fp, fs[0][2], 2), sum(1 for x in fs if x[3]),
                             ", ".join("%s <span class='sub'>%s</span>" % (link(*x[0]), e(x[0][0])) for x in fs)))
        out.append("<details id='perfil-%s'><summary>Perfil %s: sus %d fondos, cada uno con su ficha</summary>%s</details>"
                   % (slug(m["name"]), e(m["name"]), len(m["funds"]), "".join(groups)))
    return out


# ---------------------------------------------------------------- write

def write(fp, doc, cetes, site):
    """Writes fichas.html and one ficha per fund; removes fichas of funds that are gone. Returns the count."""
    d = Data(fp, doc, cetes)
    names = set()
    for key in d.funds:
        n = fname(*key)
        names.add(n)
        with open(os.path.join(site, n), "w", encoding="utf-8") as fh:
            fh.write(card(d, key))
    for n in os.listdir(site):
        if n.startswith("ficha-") and n.endswith(".html") and n not in names:
            os.remove(os.path.join(site, n))
    with open(os.path.join(site, "fichas.html"), "w", encoding="utf-8") as fh:
        fh.write(index(d))
    return len(names)
