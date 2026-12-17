#!/usr/bin/env python3
"""A savings plan in pesos of today: inflation and monthly contributions (plan.html, plan.json).

What $1,000 a month, or $100,000 once, became or could become in each option the panel already measures,
after Mexican inflation (INPC, Banxico SIE series SP1):
  - what really happened, starting 1, 3, 5, 10 and 15 years ago (real history, month by month);
  - what could happen in 1, 3, 5 and 10 years: 10,000 paths of 12-month blocks of the real history, the same
    blocks for every option and for inflation (so a bad year for stocks keeps its own inflation).
The monthly contribution rises with inflation every month (it is the same in pesos of today); it goes in at
the start of the month. Results scale with the amount: $3,500 a month is 3.5 times the $1,000 table.

Options: CETES 28 days, the S&P 500 in pesos, NAFTRAC and the base rules (base.json, March 2009 on: total
return, 0.30 % per trade, no taxes), and the fund profiles (confidence.json, 2018 on, after the funds' fees).

    python3 plan_panel.py --site trader/site      # after base_panel.py and confidence.py

The INPC is read from Banxico's SIE API (BANXICO_TOKEN, the same token as the base layer) at most once a
month and kept in plan.json; if it cannot be read, the stored series is used. Standard library only.
Education, not financial advice.
"""

import argparse
import datetime
import importlib.util
import json
import os
import random
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("pl_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cf = _load("confidence")
sp = _load("summary_panel")
e, p = sp.e, sp.p
UA = "day-trader-skill research (stdlib)"
SIE = "https://www.banxico.org.mx/SieAPIRest/service/v1/series/SP1/datos/2008-01-01/%s"
OPTIONS = [("cetes", "CETES 28 días"), ("spy_pesos", "S&P 500 en pesos"), ("naftrac", "NAFTRAC"),
           ("permanent", "Capa base: permanente"), ("trend_4", "Capa base: tendencia"),
           ("dual_momentum", "Capa base: momento dual")]
PROFILES = [("Bajo", "Perfil Bajo"), ("Medio", "Perfil Medio"), ("Alto", "Perfil Alto")]
HORIZONS = (12, 36, 60, 120)
PROFILE_HORIZONS = (12, 36, 60)
BACK_YEARS = (1, 3, 5, 10, 15)
INITIAL = 100000.0
MONTHLY = 1000.0
SIMS = 10000
BLOCK = 12


class SourceError(Exception):
    pass


# ---------------------------------------------------------------- inflation

def sie_get(today, timeout=60):
    headers = {"User-Agent": UA, "Accept": "application/json"}
    token = os.environ.get("BANXICO_TOKEN", "").strip()
    if token:
        headers["Bmx-Token"] = token
    try:
        req = urllib.request.Request(SIE % today.isoformat(), headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as ex:
        raise SourceError("Banxico INPC: HTTP %d" % ex.code)
    except (urllib.error.URLError, OSError, ValueError) as ex:
        raise SourceError("Banxico INPC: %s" % getattr(ex, "reason", ex))


def parse_inpc(raw):
    """Banxico SIE JSON -> {'YYYY-MM': index}"""
    try:
        rows = json.loads(raw.decode("utf-8"))["bmx"]["series"][0]["datos"]
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise SourceError("Banxico INPC: unexpected answer")
    out = {}
    for x in rows:
        try:
            dd, mm, yy = x["fecha"].split("/")
            out["%s-%s" % (yy, mm)] = float(x["dato"])
        except (KeyError, ValueError):
            continue
    if len(out) < 24:
        raise SourceError("Banxico INPC: too few months")
    return out


def load_inpc(prev, today, get=sie_get):
    """-> (inpc, fetched date, problem). Fetched again in a new month, or when stored data is missing."""
    prev = prev or {}
    have = prev.get("inpc") or {}
    if have and (prev.get("inpc_fetched") or "")[:7] == today.isoformat()[:7]:
        return have, prev.get("inpc_fetched"), None
    try:
        return parse_inpc(get(today)), today.isoformat(), None
    except SourceError as ex:
        return have, prev.get("inpc_fetched"), str(ex)


def monthly_inflation(inpc):
    ms = sorted(inpc)
    return {b: inpc[b] / inpc[a] - 1 for a, b in zip(ms, ms[1:]) if inpc[a]}


# ---------------------------------------------------------------- arithmetic

def grow(rets, infl, initial=0.0, monthly=0.0):
    """Value in pesos of the start, after len(rets) months: the contribution (the same in real terms) goes in
    at the start of each month; each month earns its return less that month's inflation."""
    v = initial
    for r, i in zip(rets, infl):
        v = (v + monthly) * (1 + r) / (1 + i)
    return v


def history(series, infl, months, years=BACK_YEARS):
    """What really happened from `years` ago to the last month. -> [{years, start, put, option: {initial,
    monthly}}]"""
    out = []
    for y in years:
        n = 12 * y
        if n > len(months):
            continue
        ms = months[-n:]
        row = {"years": y, "start": ms[0], "end": ms[-1], "put_monthly": MONTHLY * n, "options": {}}
        for k, ser in series.items():
            rr, ii = [ser[m] for m in ms], [infl[m] for m in ms]
            row["options"][k] = {"initial": round(grow(rr, ii, INITIAL, 0)), "monthly": round(grow(rr, ii, 0, MONTHLY))}
        out.append(row)
    return out


def simulate(series, infl, months, horizons, sims=SIMS, block=BLOCK, seed=11, against="cetes"):
    """Block bootstrap, the same blocks for every option and for inflation. -> {option: {horizon: {...}}}"""
    rnd = random.Random(seed)
    L = len(months)
    if L < 2 * block:
        return {}
    out = {}
    for h in horizons:
        ends = {k: ([], []) for k in series}
        for _ in range(sims):
            path = []
            while len(path) < h:
                s = rnd.randrange(0, L - block + 1)
                path.extend(months[s:s + block])
            path = path[:h]
            ii = [infl[m] for m in path]
            for k, ser in series.items():
                rr = [ser[m] for m in path]
                ends[k][0].append(grow(rr, ii, INITIAL, 0))
                ends[k][1].append(grow(rr, ii, 0, MONTHLY))
        put = MONTHLY * h
        for k in series:
            a, b = ends[k]
            res = {"initial": {"median": round(cf.pct(a, 0.5)), "p10": round(cf.pct(a, 0.1)), "p90": round(cf.pct(a, 0.9)),
                               "lose_pct": round(100.0 * sum(1 for v in a if v < INITIAL) / sims)},
                   "monthly": {"median": round(cf.pct(b, 0.5)), "p10": round(cf.pct(b, 0.1)), "p90": round(cf.pct(b, 0.9)),
                               "lose_pct": round(100.0 * sum(1 for v in b if v < put) / sims), "put": put}}
            if k != against and against in series:
                res["beat_pct"] = round(100.0 * sum(1 for x, c in zip(b, ends[against][1]) if x > c) / sims)
            out.setdefault(k, {})[str(h)] = res
    return out


def yearly_inflation(infl, months):
    if not months:
        return None
    v = 1.0
    for m in months:
        v *= 1 + infl[m]
    return round((v ** (12.0 / len(months)) - 1) * 100, 2)


# ---------------------------------------------------------------- build

def build(prev, base, conf, today, get=sie_get, sims=SIMS):
    out = {"built": today.isoformat(), "problems": []}
    inpc, fetched, problem = load_inpc(prev, today, get)
    out["inpc"], out["inpc_fetched"] = inpc, fetched
    if problem:
        out["problems"].append(problem + (" (se usa la serie guardada)" if inpc else ""))
    if not inpc:
        return out
    infl = monthly_inflation(inpc)
    curves = (base or {}).get("curves") or {}
    R = {k: cf.monthly_returns(curves[k]) for k, _ in OPTIONS if k in curves}
    if "cetes" in R:
        months = sorted(m for m in R["cetes"] if m in infl and all(m in r for r in R.values()))
        out["inflation"] = {"last_month": max(inpc), "y1": yearly_inflation(infl, sorted(infl)[-12:]),
                            "since": months[0] if months else None,
                            "yearly_since": yearly_inflation(infl, months)}
        if len(months) >= 36:
            out["options"] = {"from": months[0], "to": months[-1], "history": history(R, infl, months),
                              "monte_carlo": simulate(R, infl, months, HORIZONS, sims),
                              "inflation_pct": yearly_inflation(infl, months)}
    prof = cf.profile_series((conf or {}).get("fund_groups") or {})
    if prof and "cetes" in R:
        ser = dict(prof, cetes=R["cetes"])
        if "spy_pesos" in R:
            ser["spy_pesos"] = R["spy_pesos"]
        months = sorted(m for m in set.intersection(*[set(v) for v in ser.values()]) if m in infl)
        if len(months) >= 36:
            out["profiles"] = {"from": months[0], "to": months[-1], "history": history(ser, infl, months, (1, 3, 5)),
                               "monte_carlo": simulate(ser, infl, months, PROFILE_HORIZONS, sims),
                               "inflation_pct": yearly_inflation(infl, months)}
    return out


# ---------------------------------------------------------------- page

def money(x):
    return "n/d" if x is None else "$" + format(int(round(x)), ",")


def anos(n):
    return "%d año%s" % (n, "" if n == 1 else "s")


def history_table(h, names):
    rows = []
    for r in h["history"]:
        cells = "".join("<td class='num'>%s</td>" % money(r["options"][k]["monthly"]) for k, _ in names
                        if k in r["options"])
        rows.append("<tr><td class='l'><b>Hace %s</b><br><span class='sub'>%s a %s</span></td><td class='num'>%s</td>%s</tr>"
                    % (anos(r["years"]), e(sp.mes(r["start"])), e(sp.mes(r["end"])), money(r["put_monthly"]), cells))
    keys = [k for k, _ in names if h["history"] and k in h["history"][0]["options"]]
    cols = [sp.ux.rbest(dict(names)[k], ref=(k == "cetes")) for k in keys]
    head = ["Empezando", "Lo que pusiste<br><span class='sub'>pesos de hoy</span>"] + cols
    rows2 = []
    for r in h["history"]:
        rows2.append("<tr><td class='l'><b>Hace %s</b></td><td class='num'>%s</td>%s</tr>" % (
            anos(r["years"]), money(INITIAL), "".join("<td class='num'>%s</td>" % money(r["options"][k]["initial"])
                                                     for k in keys)))
    return (sp.table(head, rows) + "<p class='sub'>Arriba: $1,000 al mes (en pesos de hoy). Abajo: $100,000 "
            "una sola vez al inicio.</p>" + sp.table(["Empezando", "Lo que pusiste"] + cols,
                                                     rows2))


def mc_tables(h, names, horizons):
    out = []
    keys = [k for k, _ in names if k in (h.get("monte_carlo") or {})]
    for n in horizons:
        rows, rows_i = [], []
        for k in keys:
            x = h["monte_carlo"][k].get(str(n))
            if not x:
                continue
            m, i = x["monthly"], x["initial"]
            ref = sp.ux.REF if k == "cetes" else ""
            rows.append("<tr><td class='l'>%s<b>%s</b></td><td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td>"
                        "<td class='num'>%d\u00a0%%</td><td class='num'>%s</td></tr>"
                        % (ref, e(dict(names)[k]), money(m["median"]), money(m["p10"]), money(m["p90"]), m["lose_pct"],
                           "%d\u00a0%%" % x["beat_pct"] if "beat_pct" in x else "referencia"))
            rows_i.append("<tr><td class='l'>%s<b>%s</b></td><td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td>"
                          "<td class='num'>%d\u00a0%%</td></tr>"
                          % (ref, e(dict(names)[k]), money(i["median"]), money(i["p10"]), money(i["p90"]), i["lose_pct"]))
        low = "1 de cada 10<br><span class='sub'>termina en esto o menos</span>"
        high = "1 de cada 10<br><span class='sub'>termina en esto o más</span>"
        b = sp.ux.best
        t1 = sp.table(["$1,000 al mes", b("Mediana"), b(low), b(high),
                       b("Termina con menos<br><span class='sub'>de lo que pusiste</span>", "min"), b("Le gana a CETES")], rows)
        t2 = sp.table(["$100,000 una vez", b("Mediana"), b(low), b(high),
                       b("Termina con menos<br><span class='sub'>de $100,000 de hoy</span>", "min")], rows_i)
        out.append("<details%s><summary>En %s: con $1,000 al mes pones %s en total (en pesos de hoy)</summary>%s%s"
                   "</details>" % (" open" if n in (60, 120) else "", anos(n // 12), money(MONTHLY * n), t1, t2))
    return "".join(out)


def render(doc, now_utc):
    local = now_utc + sp.MX_OFFSET
    inf = doc.get("inflation") or {}
    body = ["<h1>Plan con inflación y aportaciones</h1><p class='sub'>Todo en <b>pesos de hoy</b>: a cada mes se le "
            "descuenta la inflación del INPC (Banxico). Actualizado el %s (hora de Ciudad de México).</p>"
            % e(sp.fecha_y(local.date())), sp.DISCLAIMER]
    if doc.get("problems"):
        body.append("<div class='card warn'>No se pudo leer todo: %s.</div>" % e("; ".join(doc["problems"])))
    if inf:
        body.append("<div class='card'><b>Cómo usar esta página</b><ul>"
                    "<li>Las tablas son para <b>$1,000 al mes</b> y para <b>$100,000 una sola vez</b>. Para tu monto, "
                    "multiplica: con $3,500 al mes, multiplica la columna por 3.5. Si haces las dos cosas, suma las dos "
                    "(aproximado).</li>"
                    "<li>La aportación sube cada mes con la inflación (en pesos de hoy siempre es la misma) y entra al "
                    "inicio del mes.</li>"
                    "<li>Inflación: %s en los últimos 12 meses (a %s); %s por año desde %s (INPC general; la tuya "
                    "puede ser distinta).</li>"
                    "<li>\"Termina con menos de lo que pusiste\": aun con lo ganado, el dinero compra menos que lo "
                    "que aportaste.</li></ul></div>"
                    % (p(inf.get("y1"), 1), e(sp.mes(inf["last_month"])), p(inf.get("yearly_since"), 1),
                       e(sp.mes(inf["since"])) if inf.get("since") else "n/d"))
    o = doc.get("options")
    if o:
        body.append("<h2>1. Lo que pasó de verdad</h2><p class='sub'>Historia real, mes por mes, hasta %s. Cálculo con "
                    "precios con dividendos (base.json), 0.30 %% por operación y sin impuestos.</p>" % e(sp.mes(o["to"])))
        body.append(history_table(o, OPTIONS))
        body.append("<h2>2. Lo que podría pasar</h2><p class='sub'>10,000 historias armadas con pedazos de 12 meses de "
                    "%s a %s (con su propia inflación). Inflación promedio de ese periodo: %s por año. No es un "
                    "pronóstico: repite el pasado en otro orden.</p>" % (e(sp.mes(o["from"])), e(sp.mes(o["to"])),
                                                                         p(o.get("inflation_pct"), 1)))
        body.append(mc_tables(o, OPTIONS, HORIZONS))
    pr = doc.get("profiles")
    if pr:
        names = PROFILES + [("cetes", "CETES 28 días"), ("spy_pesos", "S&P 500 en pesos")]
        body.append("<h2>3. Perfiles de fondos</h2><p class='sub'>Con los precios de los fondos de %s a %s (todos los "
                    "fondos de cada nivel en partes iguales, después de comisiones; solo fondos que existen hoy). "
                    "Periodo más corto: CETES y el S&amp;P 500 se recalculan en los mismos meses para comparar. "
                    "Inflación promedio: %s por año. Ver <a href='perfiles.html'>Riesgo y perfiles</a>.</p>"
                    % (e(sp.mes(pr["from"])), e(sp.mes(pr["to"])), p(pr.get("inflation_pct"), 1)))
        body.append(history_table(pr, names))
        body.append(mc_tables(pr, names, PROFILE_HORIZONS))
    body.append("<h2>Límites</h2><div class='card'><ul>"
                "<li>La historia de las opciones empieza en marzo de 2009, justo después de la caída de 2008: eso "
                "favorece a las acciones. Un periodo que empiece antes de una crisis se vería peor.</li>"
                "<li>Impuestos: no incluidos (el ISR sobre intereses y ganancias reduce todos los resultados, y no por "
                "igual).</li><li>Comisiones: los fondos ya las traen en el precio; los ETFs, 0.30 % por operación; "
                "CETES sin comisión. Las aportaciones mensuales a ETFs pagan comisión al comprar y aquí no se cuenta "
                "en cada aportación.</li>"
                "<li>El S&amp;P 500 en pesos sube y baja también con el dólar.</li>"
                "<li>Ninguna regla de capa base pasó su prueba contra CETES; se muestran para comparar. Ver "
                "<a href='confianza.html'>¿Cuánto confiar?</a>.</li></ul></div>")
    body.append(sp.DISCLAIMER)
    return sp.shell("plan.html", "Plan con inflación y aportaciones", body)


def _read(site, name):
    try:
        with open(os.path.join(site, name), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def main(argv=None, get=sie_get):
    ap = argparse.ArgumentParser(description="Savings plan with inflation and contributions (plan.html).")
    ap.add_argument("--site", default="trader/site")
    ap.add_argument("--now", help="UTC time 'YYYY-MM-DD HH:MM' (tests)")
    a = ap.parse_args(argv)
    now = datetime.datetime.strptime(a.now, "%Y-%m-%d %H:%M") if a.now else datetime.datetime.utcnow()
    today = (now + sp.MX_OFFSET).date()
    doc = build(_read(a.site, "plan.json"), _read(a.site, "base.json"), _read(a.site, "confidence.json"), today, get)
    with open(os.path.join(a.site, "plan.json"), "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False)
    with open(os.path.join(a.site, "plan.html"), "w", encoding="utf-8") as fh:
        fh.write(render(doc, now))
    print("plan.html written%s." % ("; problems: " + "; ".join(doc["problems"]) if doc["problems"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
