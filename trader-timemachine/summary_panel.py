#!/usr/bin/env python3
"""The decision summary (resumen.html), the confidence page (confianza.html) and the decision journal.

resumen.html puts on one screen what the other pages say today: the environment (CETES, the peso, the S&P
500, the VIX, geopolitical risk, bitcoin), what each rule says and whether it passed its test (with the
years of data it has against the years it would need, and its chance of ending above CETES), the fund
profiles against CETES over the SAME period, what changed since last week (from the journal), the coming
dates (Banxico and the Fed from their official calendars, dividend windows) and a checklist.

confianza.html shows the tests of confidence.py in full and the journal's scores.

The journal (journal.json on the panel branch) stores once per Mexico City day what each rule said and
the prices needed to score it, and scores each day 1 and 3 months later against CETES over the same days.
It starts on its first run and is never filled backwards.

    python3 summary_panel.py --site trader/site       # after the other pages and confidence.py

Standard library only; no JavaScript (the pages run in a sandboxed iframe). Education, not advice.
"""

import argparse
import datetime
import html
import importlib.util
import json
import os
import re
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("sp_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fp = _load("fund_panel")
db = fp.db
ux = fp.ux
e, p = fp.e, fp.p
UA = "day-trader-skill research (stdlib)"
MX_OFFSET = datetime.timedelta(hours=-6)          # Mexico City, no daylight saving time since 2022
JOURNAL_SYMS = ["SPY", "EFA", "EEM", "IEF", "GLD", "DBC", "NAFTRAC.MX", "MXN=X"]
WINDOWS = ((30, "1 mes"), (91, "3 meses"))
CRYPTO_WINDOW = 10                                 # the crypto plan holds at most 10 days
KEEP_DAYS = 800
FED_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
BANXICO_URL = ("https://www.banxico.org.mx/publicaciones-y-prensa/anuncios-de-las-decisiones-de-politica-monetaria/"
               "anuncios-politica-monetaria-t.html")
MESES = fp.MONTHS
EN_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
             "november", "december"]
ES_MONTHS = [m.capitalize() for m in MESES]
NAMES = {"permanent": "Capa base: permanente", "dual_momentum": "Capa base: momento dual",
         "trend_4": "Capa base: tendencia", "inverse_vol": "Capa base: volatilidad inversa",
         "spy_pesos": "S&P 500 en pesos (mantener)", "naftrac": "NAFTRAC (mantener)"}
PAGES = [("resumen.html", "Resumen para decidir"), ("confianza.html", "¿Cuánto confiar?"),
         ("plan.html", "Plan con inflación"), ("probabilidades.html", "Probabilidades")]


class SourceError(Exception):
    pass


def get(url, timeout=60):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as ex:
        raise SourceError("HTTP %d" % ex.code)
    except (urllib.error.URLError, OSError, ValueError) as ex:
        raise SourceError(str(getattr(ex, "reason", ex)))


def fecha(d):
    if isinstance(d, str):
        d = datetime.date.fromisoformat(d[:10])
    return "%d de %s" % (d.day, MESES[d.month - 1])


def fecha_y(d):
    if isinstance(d, str):
        d = datetime.date.fromisoformat(d[:10])
    return "%d de %s de %d" % (d.day, MESES[d.month - 1], d.year)


def mes(m):
    y, mo = m.split("-")
    return "%s %s" % (MESES[int(mo) - 1], y)


def badge(kind, text):
    return "<span class='badge %s'>%s</span>" % (kind, e(text))


def table(head, rows, empty="Sin datos."):
    return fp.table(head, rows, empty)


# ---------------------------------------------------------------- prices

def yahoo_daily(sym, rng="1y"):
    raw = get("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=1d"
              % (urllib.request.quote(sym, safe=""), rng))
    try:
        res = json.loads(raw.decode("utf-8"))["chart"]["result"][0]
        out = []
        for t, c in zip(res.get("timestamp") or [], res["indicators"]["quote"][0]["close"]):
            if c:
                out.append(((datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=t)).date().isoformat(), c))
        return out
    except (ValueError, KeyError, IndexError, TypeError):
        raise SourceError("Yahoo: unexpected answer for %s" % sym)


def fetch_prices(fetch=yahoo_daily):
    """-> ({symbol: last close}, USD/MXN history [(date, close)], problems)"""
    px, fx, problems = {}, [], []
    for s in JOURNAL_SYMS:
        try:
            rows = fetch(s, "1y" if s == "MXN=X" else "1mo")
        except SourceError as ex:
            problems.append("precio %s: %s" % (s, ex))
            continue
        if rows:
            px[s] = rows[-1][1]
            if s == "MXN=X":
                fx = rows
    return px, fx, problems


# ---------------------------------------------------------------- official calendars

def parse_fed(text):
    """federalreserve.gov FOMC calendar -> [(last meeting day ISO, 'd-d month')]"""
    out = []
    parts = re.split(r"(\d{4}) FOMC Meetings", text)
    for i in range(1, len(parts) - 1, 2):
        year = int(parts[i])
        for mon, days in re.findall(r"fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>.*?fomc-meeting__date[^>]*>"
                                    r"([^<]+)<", parts[i + 1], re.S):
            mon = mon.strip().lower().split("/")[-1]
            nums = re.findall(r"\d+", days)
            m = [k for k, name in enumerate(EN_MONTHS) if name.startswith(mon[:3])]
            if not nums or not m or "notation" in days.lower():
                continue
            try:
                d = datetime.date(year, m[0] + 1, int(nums[-1]))
            except ValueError:
                continue
            out.append((d.isoformat(), days.strip().rstrip("*")))
    return sorted(set(out))


def parse_banxico_page(raw):
    """-> (calendar PDF url or None, last decision (ISO date, text) or None)"""
    t = raw.decode("utf-8", "replace") if b"charset=utf-8" in raw[:2000].lower() else raw.decode("latin-1")
    t = html.unescape(t)
    link = re.search(r'href="([^"]+\.pdf)"[^>]*>\s*calendario de decisiones', t, re.I)
    url = None
    if link:
        url = link.group(1)
        if url.startswith("/"):
            url = "https://www.banxico.org.mx" + url
    txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t))
    last = None
    m = re.search(r"(\d\d)/(\d\d)/(\d\d) (El objetivo para la Tasa de Inter.s Interbancaria a 1 d.a \(tasa objetivo\) "
                  r"(?:disminuye|aumenta|se mantiene)[^.]*?(?:puntos base|por ciento|%))", txt)
    if m:
        last = ("20%s-%s-%s" % (m.group(3), m.group(2), m.group(1)), m.group(4).strip())
    return url, last


def parse_banxico_calendar(text):
    """pdftotext -layout of Banxico's yearly calendar -> [ISO dates of the monetary policy announcements].
    The announcements are the first numeric column under 'Anuncios de'; a footnote mark sticks to its day
    ('175' = day 17, note 5)."""
    y = re.search(r"Calendario (\d{4})", text)
    if not y:
        return []
    year = int(y.group(1))
    col = None
    out = []
    for line in text.splitlines():
        if col is None:
            if "Anuncios de" in line:
                col = line.index("Anuncios de")
            continue
        m = re.match(r"\s*(%s)\b" % "|".join(ES_MONTHS), line)
        if not m:
            continue
        month = ES_MONTHS.index(m.group(1)) + 1
        for n in re.finditer(r"\d+", line[m.end():]):
            pos = m.end() + n.start()
            if col - 2 <= pos <= col + 14:
                v = n.group(0)
                day = int(v) if int(v) <= 31 else int(v[:-1])
                try:
                    out.append(datetime.date(year, month, day).isoformat())
                except ValueError:
                    pass
                break
    return sorted(set(out))


def banxico_dates(text):
    return parse_banxico_calendar(text)


def fetch_calendar(prev, today, get_=get, pdf_text=None):
    """Refreshed once a month (and while it has problems); keeps what it had when a source fails."""
    prev = prev or {}
    if prev.get("fetched", "")[:7] == today.isoformat()[:7] and not prev.get("problems"):
        return prev
    out = {"fetched": today.isoformat(), "problems": [], "fed": prev.get("fed") or [],
           "banxico": prev.get("banxico") or [], "banxico_last": prev.get("banxico_last")}
    try:
        fed = parse_fed(get_(FED_URL).decode("utf-8", "replace"))
        fed = [x for x in fed if x[0] >= (today - datetime.timedelta(days=400)).isoformat()]
        if fed:
            out["fed"] = fed
        else:
            out["problems"].append("Fed: no se encontraron fechas")
    except SourceError as ex:
        out["problems"].append("Fed: %s" % ex)
    try:
        url, last = parse_banxico_page(get_(BANXICO_URL))
        if last:
            out["banxico_last"] = last
        if url:
            if pdf_text is None:
                pdf_text = fp.fd.pdf_text
            dates = banxico_dates(pdf_text(get_(url)))
            if dates:
                out["banxico"] = sorted(set(out["banxico"]) | set(dates))
                out["banxico_url"] = url
            else:
                out["problems"].append("Banxico: no se pudieron leer las fechas del calendario")
        else:
            out["problems"].append("Banxico: no se encontró el calendario")
    except (SourceError, fp.fd.FundsError) as ex:
        out["problems"].append("Banxico: %s" % ex)
    return out


# ---------------------------------------------------------------- journal

def mix_of(base_now, key):
    return {k: float(v) for k, v in ((base_now or {}).get(key) or {}).items()}


def journal_entry(day, docs, px):
    dash = docs.get("dashboard") or {}
    base_now = (docs.get("base") or {}).get("now") or {}
    coins = dash.get("coins") or []
    return {"date": day.isoformat(), "cetes": base_now.get("cetes_rate_pct"), "px": px,
            "calls": {"trend_4": mix_of(base_now, "trend_4"), "dual_momentum": mix_of(base_now, "dual_momentum"),
                      "spy_pesos": {"SPY": 1.0}},
            "coins": {c["symbol"]: {"verdict": c.get("verdict"), "close": c.get("close")} for c in coins}}


def add_entry(journal, entry):
    """One entry per day: a later run the same day replaces it. Old entries beyond KEEP_DAYS are dropped."""
    j = dict(journal or {})
    es = [x for x in j.get("entries") or [] if x["date"] != entry["date"]]
    es.append(entry)
    es.sort(key=lambda x: x["date"])
    cut = (datetime.date.fromisoformat(entry["date"]) - datetime.timedelta(days=KEEP_DAYS)).isoformat()
    j["entries"] = [x for x in es if x["date"] >= cut]
    j.setdefault("since", j["entries"][0]["date"])
    return j


def mix_return(mix, px0, px1, cetes, days):
    """Return in pesos of a mix between two journal days; CETES accrues its rate. None if a price is missing."""
    tot = 0.0
    for k, w in mix.items():
        if k == "CETES":
            r = (cetes or 0) / 100.0 * days / 365.0
        else:
            a, b = px0.get(k), px1.get(k)
            if not a or not b:
                return None
            r = b / a - 1
            if not k.endswith(".MX"):
                f0, f1 = px0.get("MXN=X"), px1.get("MXN=X")
                if not f0 or not f1:
                    return None
                r = (1 + r) * (f1 / f0) - 1
        tot += w * r
    return tot


def later(entries, i, days):
    d = datetime.date.fromisoformat(entries[i]["date"]) + datetime.timedelta(days=days)
    for x in entries[i + 1:]:
        if datetime.date.fromisoformat(x["date"]) >= d:
            return x
    return None


def score(journal):
    """-> {call: {window label: {n, mean_excess_pct, beat_pct}}} and the crypto confirmations scored at 10 days."""
    es = (journal or {}).get("entries") or []
    out = {}
    for days, label in WINDOWS:
        for i, x in enumerate(es):
            y = later(es, i, days)
            if not y:
                continue
            span = (datetime.date.fromisoformat(y["date"]) - datetime.date.fromisoformat(x["date"])).days
            cetes = (x.get("cetes") or 0) / 100.0 * span / 365.0
            for call, mix in (x.get("calls") or {}).items():
                r = mix_return(mix, x.get("px") or {}, y.get("px") or {}, x.get("cetes"), span)
                if r is None:
                    continue
                out.setdefault(call, {}).setdefault(label, []).append(r - cetes)
    res = {}
    for call, by in out.items():
        for label, xs in by.items():
            res.setdefault(call, {})[label] = {"n": len(xs), "mean_excess_pct": round(100 * sum(xs) / len(xs), 2),
                                               "beat_pct": round(100.0 * sum(1 for v in xs if v > 0) / len(xs))}
    conf, allc = [], []
    for i, x in enumerate(es):
        y = later(es, i, CRYPTO_WINDOW)
        if not y:
            continue
        for s, c in (x.get("coins") or {}).items():
            c1 = (y.get("coins") or {}).get(s)
            if c.get("close") and c1 and c1.get("close"):
                r = c1["close"] / c["close"] - 1
                allc.append(r)
                if c.get("verdict") == "CONFIRM":
                    conf.append(r)
    crypto = {"n_confirm": len(conf), "n_all": len(allc),
              "confirm_mean_pct": round(100 * sum(conf) / len(conf), 2) if conf else None,
              "all_mean_pct": round(100 * sum(allc) / len(allc), 2) if allc else None}
    return {"calls": res, "crypto": crypto, "entries": len(es), "since": (journal or {}).get("since")}


def week_changes(journal, today):
    """Differences against the latest entry 7 or more days old."""
    es = (journal or {}).get("entries") or []
    if not es:
        return None, []
    cut = (today - datetime.timedelta(days=7)).isoformat()
    old = [x for x in es if x["date"] <= cut]
    if not old:
        return None, []
    a, b = old[-1], es[-1]
    ch = []
    for call in ("trend_4", "dual_momentum"):
        if (a.get("calls") or {}).get(call) != (b.get("calls") or {}).get(call):
            ch.append("%s: antes %s; ahora %s." % (NAMES[call], mix_txt(a["calls"].get(call)), mix_txt(b["calls"].get(call))))
    for s, c in sorted((b.get("coins") or {}).items()):
        o = (a.get("coins") or {}).get(s)
        if o and o.get("verdict") != c.get("verdict"):
            ch.append("%s: de %s a %s." % (s, VERDICT.get(o.get("verdict"), o.get("verdict")),
                                          VERDICT.get(c.get("verdict"), c.get("verdict"))))
    return a["date"], ch


VERDICT = {"CONFIRM": "confirmar", "WAIT": "esperar", "REJECT": "rechazar"}


def mix_txt(t):
    if not t:
        return "n/d"
    return ", ".join("%s %s" % (k.replace(".MX", ""), p(100 * v, 0)) for k, v in sorted(t.items(), key=lambda kv: -kv[1]))


# ---------------------------------------------------------------- pages

def nav(current):
    links = ["<a href='index.html'>Panel cripto</a>", "<a href='acciones.html'>Acciones: compras de directivos</a>",
             "<a href='base.html'>Capa base</a>", "<a href='dividendos.html'>Dividendos</a>",
             "<a href='fondos.html'>Fondos</a>", "<a href='fichas.html'>Fichas por fondo</a>",
             "<a href='glosario.html'>Glosario</a>"]
    own = " / ".join("<b>%s</b>" % t if f == current else "<a href='%s'>%s</a>" % (f, e(t)) for f, t in PAGES)
    return "<p class='sub'>%s · %s</p>" % (own, " · ".join(links))


def shell(current, title, body):
    return fp.db.ux.finish("<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' "
            "content='width=device-width,initial-scale=1'><meta name='robots' content='noindex,nofollow'>"
            "<meta http-equiv='refresh' content='3600'><title>%s</title></head><body style='margin:0'>"
            "<div class='tdash'><style>%s.tdash td{vertical-align:top}.tdash .l{text-align:left;white-space:normal;min-width:110px}"
            ".tdash .warn{border-left:4px solid var(--wait)}</style>%s%s"
            "<p class='sub'>Material educativo con datos públicos. No es asesoría financiera ni recomendación de "
            "compra. Rendimientos pasados no garantizan los futuros.</p></div></body></html>"
            % (e(title), db.CSS, nav(current), "\n".join(body)))


DISCLAIMER = fp.DISCLAIMER


def kpi(title, value, note, b=None):
    return ("<div class='card kpi'><span>%s</span><b>%s</b>%s<div class='sub'>%s</div></div>"
            % (e(title), value, (" " + b) if b else "", note))


def verdict_badge(v):
    return badge("ok", "FUNCIONA") if str(v).startswith("WORKS") else badge("wait", "SIN VENTAJA COMPROBADA")


def years_txt(luck):
    if not luck:
        return "n/d"
    need = luck.get("need_years")
    return "%s de %s" % (("%.1f" % luck["years"]).replace(".0", ""),
                         ("%.0f" % need) if need is not None else "más de 100")


def beat_txt(mc):
    if not mc:
        return "n/d"
    a, b = mc.get("12"), mc.get("120")
    return "%s / %s" % ("%d %%" % a["beat_pct"] if a else "n/d", "%d %%" % b["beat_pct"] if b else "n/d")


def fx_changes(fx):
    if len(fx) < 30:
        return None
    last = fx[-1][1]
    def back(days):
        d = (datetime.date.fromisoformat(fx[-1][0]) - datetime.timedelta(days=days)).isoformat()
        old = [c for t, c in fx if t <= d]
        return 100 * (last / old[-1] - 1) if old else None
    return {"last": last, "w": back(7), "m": back(30), "y": back(365)}


def render_summary(docs, conf, journal, cal, fx, now_utc):
    dash = docs.get("dashboard") or {}
    base = docs.get("base") or {}
    ins = docs.get("insider") or {}
    div = docs.get("dividendos") or {}
    fon = docs.get("fondos") or {}
    conf = conf or {}
    local = now_utc + MX_OFFSET
    today = local.date()
    bnow = base.get("now") or {}
    t4, dm = mix_of(bnow, "trend_4"), mix_of(bnow, "dual_momentum")
    coins = dash.get("coins") or []
    confirm = [c for c in coins if c.get("verdict") == "CONFIRM"]
    wait = [c for c in coins if c.get("verdict") == "WAIT"]
    rej = [c for c in coins if c.get("verdict") == "REJECT"]
    mk = ins.get("market") or {}
    geo = ins.get("geo") or {}
    btc = dash.get("btc_trend") or {}
    fxc = fx_changes(fx or [])
    bt = (conf.get("base") or {})
    luck = bt.get("luck") or {}
    mc = bt.get("monte_carlo") or {}
    cr = conf.get("crypto") or {}
    body = ["<h1>Resumen para decidir</h1><p class='sub'>Actualizado el %s a las %s (hora de Ciudad de México). Junta lo "
            "más importante de todas las páginas del panel. Las señales cripto cambian una vez al día, después de las "
            "18:00; las demás actualizaciones refrescan precios.</p>" % (fecha_y(today), local.strftime("%H:%M")), DISCLAIMER]
    # in a few words, every sentence computed
    heads = []
    note = db.data_note(dash.get("data_check"), len(coins)) if coins else None
    if note:
        heads.append("<b>Datos atrasados:</b> " + e(note))
    fnote = db.filled_note(dash.get("data_check"), len(coins)) if coins else None
    if fnote:
        heads.append("<b>Dato reconstruido:</b> " + e(fnote))
    heads.append("Cripto: %d entradas confirmadas hoy de %d monedas." % (len(confirm), len(coins)) if confirm else
                 "Cripto: ninguna entrada confirmada hoy (%d monedas revisadas)." % len(coins))
    if t4 and dm:
        heads.append("Las dos reglas de capa base %s: tendencia dice %s; momento dual dice %s. Ninguna de las dos pasó "
                     "la prueba contra CETES." % ("<b>no coinciden</b>" if set(t4) != set(dm) else "coinciden",
                                                  e(mix_txt(t4)), e(mix_txt(dm))))
    if mk:
        heads.append("S&amp;P 500 %s; VIX en %.1f." % ("por debajo de sus medias de 50 y 200 días" if mk.get("trend") == "down"
                                                      else "en tendencia al alza" if mk.get("trend") == "up" else "sin tendencia clara",
                                                      mk.get("vix") or 0))
    if fxc and fxc.get("m") is not None:
        heads.append("Dólar en %.2f pesos, %s en un mes." % (fxc["last"], p(fxc["m"], 1, True)))
    body.append("<div class='card'><b>En pocas palabras</b> <span class='sub'>(calculado con los datos de abajo)</span>"
                "<ul>%s</ul></div>" % "".join("<li>%s</li>" % h for h in heads))
    # 1. environment
    cards = []
    if bnow.get("cetes_rate_pct") is not None:
        cards.append(kpi("CETES 28 días", p(bnow["cetes_rate_pct"], 2), "12 meses: %s · Banxico" % p(bnow.get("cetes_12m_pct"), 2),
                         badge("ok", "REFERENCIA")))
    if fxc:
        cards.append(kpi("Dólar en pesos", "%.2f" % fxc["last"], "semana %s · mes %s · 12 meses %s · Yahoo"
                         % (p(fxc["w"], 1, True), p(fxc["m"], 1, True), p(fxc["y"], 1, True)),
                         badge("wait", "PESO MÁS DÉBIL") if (fxc["m"] or 0) > 2 else
                         badge("ok", "PESO MÁS FUERTE") if (fxc["m"] or 0) < -2 else badge("ok", "ESTABLE")))
    if mk:
        cards.append(kpi("S&P 500 (SPY)", "%.2f" % mk["spy"], "12 meses %s · caída desde el máximo %s"
                         % (p(mk.get("y1_pct"), 1, True), p(mk.get("y1_drawdown_pct"), 1)),
                         badge("no", "A LA BAJA") if mk.get("trend") == "down" else badge("ok", "AL ALZA")
                         if mk.get("trend") == "up" else badge("wait", "MIXTO")))
        vix = mk.get("vix") or 0
        cards.append(kpi("VIX (miedo)", "%.1f" % vix, "menos de 20 = calma; más de 30 = pánico",
                         badge("no", "PÁNICO") if vix >= 30 else badge("wait", "NERVIOSO") if vix >= 20 else badge("ok", "CALMA")))
    if geo:
        cards.append(kpi("Riesgo geopolítico", "%.0f" % geo["gpr30"], "por encima del %.0f %% de los últimos 3 años"
                         % (100 * (geo.get("pct3y") or 0)), badge("no", "ALTO") if geo.get("high") else badge("ok", "NORMAL")))
    if btc.get("price"):
        cards.append(kpi("Bitcoin", "%s USD" % format(int(round(btc["price"])), ","), "contra su media de 50 días",
                         badge("ok", "ARRIBA") if btc.get("above_50") else badge("no", "ABAJO")))
    body.append("<h2>1. Entorno</h2><div class='grid'>%s</div>" % "".join(cards))
    # 2. rules
    B = base.get("base") or {}
    R = base.get("reference") or {}
    rows = []
    def rule_row(name, today_txt, verdict, study, key, link):
        rows.append("<tr><td class='l'><b>%s</b></td><td class='l'>%s</td><td class='l'>%s<br><span class='sub'>%s</span></td>"
                    "<td class='num'>%s</td><td class='num'>%s</td><td class='l'>%s</td></tr>"
                    % (e(name), today_txt, verdict, study, years_txt(luck.get(key)) if key else "n/d",
                       beat_txt(mc.get(key)) if key else "n/d", link))
    if "trend_4" in B:
        rule_row(NAMES["trend_4"], e(mix_txt(t4)), verdict_badge(B["trend_4"]["verdict"]),
                 "%s al año, peor caída %s" % (p(B["trend_4"]["yearly_pct"]), p(B["trend_4"]["worst_drop_pct"], 0)),
                 "trend_4", "<a href='base.html'>Capa base</a>")
    if "dual_momentum" in B:
        assets = bnow.get("assets") or {}
        extra = "; ".join("%s %s de su media de 10 meses" % (k, "arriba" if assets[k].get("above_10m") else "abajo")
                          for k in dm if k in assets)
        rule_row(NAMES["dual_momentum"], e(mix_txt(dm)) + ("<br><span class='sub'>%s</span>" % e(extra) if extra else ""),
                 verdict_badge(B["dual_momentum"]["verdict"]), "%s al año, peor caída %s"
                 % (p(B["dual_momentum"]["yearly_pct"]), p(B["dual_momentum"]["worst_drop_pct"], 0)),
                 "dual_momentum", "<a href='base.html'>Capa base</a>")
    if "spy_pesos" in R:
        spy = (bnow.get("assets") or {}).get("SPY") or {}
        rule_row(NAMES["spy_pesos"], "Mensual: %s de su media de 10 meses.%s" % (
            "arriba" if spy.get("above_10m") else "abajo",
            " Diario: por debajo de sus medias de 50 y 200 días." if mk.get("trend") == "down" else ""),
            verdict_badge(R["spy_pesos"]["verdict"]), "%s al año, peor caída %s"
            % (p(R["spy_pesos"]["yearly_pct"]), p(R["spy_pesos"]["worst_drop_pct"], 0)), "spy_pesos",
            "<a href='base.html'>Capa base</a>")
    if coins:
        s = (dash.get("strategy") or {}).get("oos") or {}
        cl = cr.get("luck") or {}
        sh = cr.get("shuffle") or {}
        risk = dash.get("risk_pct") or 0.5
        rows.append("<tr><td class='l'><b>Cripto (%d monedas)</b></td><td class='l'>%d confirmadas, %d esperar, %d rechazar"
                    "%s</td><td class='l'>%s<br><span class='sub'>%s operaciones fuera de muestra, %+.2fR por operación"
                    "</span></td><td class='num'>%s</td><td class='num'>%s</td><td class='l'><a href='index.html'>Panel "
                    "cripto</a></td></tr>"
                    % (len(coins), len(confirm), len(wait), len(rej),
                       "<br><span class='sub'>Mala racha esperada (1 de cada 100): %sR, con %s por operación = %s</span>"
                       % (sh["p1_run_R"], p(risk, 1), p(sh["p1_run_R"] * risk, 0)) if sh else "",
                       badge("ok", "SEÑAL VALIDADA") if dash.get("validated") else badge("wait", "NO VALIDADA"),
                       s.get("n", "n/d"), s.get("avg_R") or 0, years_txt(cl) if cl else "n/d",
                       "%d %% pierde un año" % sh["year_loss_pct"] if sh else "n/d"))
    week_ago = (today - datetime.timedelta(days=7)).isoformat()
    buys = sorted([x for x in ins.get("events") or [] if x.get("filed", "") >= week_ago], key=lambda x: -x.get("value", 0))
    il = conf.get("insider") or {}
    rows.append("<tr><td class='l'><b>Compras de directivos</b><br><span class='sub'>empresas grandes</span></td>"
                "<td class='l'>%d compras en los últimos 7 días%s</td><td class='l'>%s<br><span class='sub'>estudio 2017 a "
                "2026: +0.52 %% sobre el mercado en 20 sesiones</span></td><td class='num'>%s</td><td class='num'>n/d</td>"
                "<td class='l'><a href='acciones.html'>Acciones</a></td></tr>"
                % (len(buys), ": " + e(", ".join(x["symbol"] for x in buys[:6])) if buys else "", badge("ok", "FUNCIONA"),
                   "en vivo: %d de ~%d compras" % (il["n"], il["need_events"]) if il.get("need_events") else "n/d"))
    cal_div = div.get("calendar") or []
    soon = [c for c in cal_div if c["from"] <= (today + datetime.timedelta(days=45)).isoformat() and c["to"] >= today.isoformat()]
    minimum = div.get("min_yield", 2.0)
    big = [c for c in soon if c["yield_pct"] >= minimum]
    openl = [t for t in (div.get("ledger") or {}).get("trades") or [] if not t.get("closed")]
    if div:
        top = max(soon, key=lambda c: c["yield_pct"]) if soon else None
        bk = div.get("backtest") or {}
        rows.append("<tr><td class='l'><b>Dividendos México (2 %% o más)</b></td><td class='l'>%s<br><span class='sub'>"
                    "Práctica: %d abierta%s</span></td><td class='l'>%s<br><span class='sub'>estudio 2017 a 2025: %s al año "
                    "contra CETES %s</span></td><td class='num'>n/d</td><td class='num'>n/d</td><td class='l'><a href="
                    "'dividendos.html'>Dividendos</a></td></tr>"
                    % ("%d ventanas que califican en 45 días" % len(big) if big else
                       "Ninguna ventana en 45 días llega al %s (la mayor: %s, %s)" % (
                           p(minimum, 0), e(top["symbol"].replace(".MX", "")), p(top["yield_pct"], 1)) if top
                       else "Sin ventanas en 45 días", len(openl),
                       " (%s)" % e(", ".join(t["symbol"].replace(".MX", "") for t in openl)) if openl else "",
                       badge("wait", "CANDIDATA EN PAPEL"), p(bk.get("yearly_pct")), p(bk.get("cetes_pct"))))
    body.append("<h2>2. Qué dicen las reglas hoy</h2><p class='sub'>\"Funciona\" = pasó la prueba fuera de muestra en su "
                "estudio. \"Años con datos / necesarios\" = cuántos años de historia hay y cuántos harían falta para "
                "distinguir su ventaja de la suerte con 95 % de confianza. \"Le gana a CETES\" = en cuántas de 10,000 "
                "historias simuladas termina arriba de CETES a 1 año / 10 años. Detalle en <a href='confianza.html'>"
                "¿Cuánto confiar?</a></p>")
    body.append(table(["Regla", "Hoy", "¿Pasó la prueba?", "Años con datos<br><span class='sub'>de los necesarios</span>",
                       ux.best("Le gana a CETES<br><span class='sub'>1 año / 10 años</span>"), "Detalle"], rows))
    # 3. profiles against CETES over the same months
    pr = conf.get("profiles") or {}
    wins = pr.get("windows") or {}
    paper = fon.get("paper") or {}
    last = (paper.get("history") or [{}])[-1]
    prows = []
    for name, mix in ((x["name"], x["mix"]) for x in (fon.get("profiles") or {}).get("past") or []):
        def w(n):
            x = wins.get(n) or {}
            return "%s <span class='sub'>/ %s</span>" % (p(x.get(name)), p(x.get("CETES"))) if x else "n/d"
        longest = max(wins, key=lambda k: int(k)) if wins else None
        prows.append("<tr><td class='l'><b>%s</b></td><td class='l'>%s</td><td class='num'>%s</td><td class='num'>%s</td>"
                     "<td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td></tr>"
                     % (e(name), e(", ".join("%d %% en riesgo %s" % (v, g.replace("-", " y ")) for g, v in mix)),
                        w("12"), w("36"), w(longest) if longest else "n/d",
                        beat_txt((pr.get("monte_carlo") or {}).get(name)),
                        p((last.get("profiles") or {}).get(name), 2, True)))
    longest = max(wins, key=lambda k: int(k)) if wins else None
    body.append("<h2>3. Perfiles de fondos contra CETES del mismo periodo</h2><p class='sub'>Cada perfil toma todos los "
                "fondos de sus niveles de riesgo en partes iguales (precios de Yahoo, la serie de menor rendimiento de "
                "cada fondo, después de comisiones). CETES del mismo periodo, de Banxico, sin comisiones; el efecto del "
                "ISR no está medido en ninguno de los dos. Solo fondos que existen hoy. Detalle en <a href='perfiles.html'>"
                "Riesgo y perfiles</a>.</p>")
    body.append(table(["Perfil", "Mezcla", ux.best("12 meses<br><span class='sub'>perfil / CETES</span>", "maxvs"),
                       ux.best("3 años por año<br><span class='sub'>perfil / CETES</span>", "maxvs"),
                       ux.best(("Desde %s por año<br><span class='sub'>perfil / CETES</span>" % e(mes(wins[longest]["start"])))
                               if longest else "Periodo largo", "maxvs"),
                       ux.best("Le gana a CETES<br><span class='sub'>1 año / 10 años</span>"),
                       ux.best("Práctica<br><span class='sub'>desde %s</span>" % e(fecha(paper["since"]))
                               if paper.get("since") else "Práctica")],
                      prows, "Sin datos de fondos todavía."))
    # 4. what changed
    since, ch = week_changes(journal, today)
    items = []
    if fxc and fxc.get("w") is not None:
        items.append("Dólar: %s en la semana." % p(fxc["w"], 1, True))
    if buys:
        items.append("Compras de directivos registradas en 7 días: %s." % e(", ".join(
            "%s ($%s)" % (x["symbol"], format(int(round(x.get("value", 0))), ",")) for x in buys[:6])))
    if since:
        items += [e(x) for x in ch] or ["Sin cambios en las reglas de capa base ni en los veredictos cripto desde el %s."
                                        % fecha(since)]
    else:
        start = (journal or {}).get("since") or today.isoformat()
        items.append("El diario de decisiones empezó el %s; la comparación con la semana anterior (reglas y veredictos) "
                     "aparece a partir del %s." % (fecha(start), fecha(datetime.date.fromisoformat(start) + datetime.timedelta(days=7))))
    body.append("<h2>4. Qué cambió esta semana</h2><div class='card'><ul>%s</ul></div>" % "".join("<li>%s</li>" % x for x in items))
    # 5. dates
    ev = []
    for d, days in (cal or {}).get("fed") or []:
        if d >= today.isoformat():
            ev.append((d, "La Fed anuncia su decisión de tasa (reunión %s)" % days, "Calendario oficial de la Reserva Federal."))
    bl = (cal or {}).get("banxico_last")
    for d in (cal or {}).get("banxico") or []:
        if d >= today.isoformat():
            ev.append((d, "Banxico anuncia su decisión de tasa (13:00)", "Calendario oficial de Banxico."
                       + (" Última decisión, %s: %s." % (fecha_y(bl[0]), bl[1]) if bl else "")))
    ev = sorted(ev)[:4]
    for c in big:
        ev.append((c["from"], "Dividendo de %s: ventana del %s al %s" % (c["symbol"].replace(".MX", ""), fecha(c["from"]), fecha(c["to"])),
                   "Pago usual %s del precio." % p(c["yield_pct"], 1)))
    small = [c for c in soon if c["yield_pct"] < minimum]
    if small:
        ev.append((min(c["from"] for c in small), "%d ventanas de dividendos en 45 días; ninguna llega al %s de la regla"
                   % (len(small), p(minimum, 0)), ", ".join("%s %s (%s)" % (c["symbol"].replace(".MX", ""), fecha(c["from"]),
                                                                          p(c["yield_pct"], 1)) for c in small)))
    drows = ["<tr><td class='l'>%s</td><td class='l'><b>%s</b><br><span class='sub'>%s</span></td></tr>"
             % (e(fecha(d) + (" (en curso)" if d < today.isoformat() else "")), e(w_), e(n_)) for d, w_, n_ in sorted(ev)]
    probs = (cal or {}).get("problems") or []
    body.append("<h2>5. Próximas fechas</h2>" + table(["Fecha", "Qué pasa"], drows, "Sin fechas encontradas.")
                + ("<p class='sub'>No se pudo leer: %s.</p>" % e("; ".join(probs)) if probs else ""))
    # 6. checklist
    past = (fon.get("profiles") or {}).get("past") or []
    spy_dd = (R.get("spy_pesos") or {}).get("worst_drop_pct")
    body.append("<h2>6. Antes de decidir</h2><div class='card'><ul>"
                "<li><b>¿Cuándo necesitas el dinero?</b> Si es en menos de 1 año, CETES es la comparación base. Cuánto "
                "podría ser en pesos de hoy, con inflación y aportaciones: <a href='plan.html'>Plan con inflación</a>.</li>"
                "<li><b>¿Aguantarías la caída sin vender?</b> %s</li>"
                "<li><b>¿La regla pasó la prueba y tiene años suficientes?</b> Ver la sección 2.</li>"
                "<li><b>¿Cuánto cuesta?</b> La comisión del fondo se paga cada año: ver <a href='comisiones.html'>Comisiones</a>.</li>"
                "<li><b>Impuestos y tipo de cambio:</b> lo que está en dólares sube o baja con el peso%s.</li>"
                "<li><b>Primero en papel:</b> anotar la decisión y la regla que la apoya, y compararla con CETES "
                "(el diario de <a href='confianza.html'>¿Cuánto confiar?</a> lo hace para las reglas del panel).</li></ul></div>"
                % ("En 5 años, el perfil %s cayó hasta %s y el %s hasta %s%s." % (
                    e(past[0]["name"]), p(past[0]["dd5"], 0), e(past[-1]["name"]), p(past[-1]["dd5"], 0),
                    "; el S&amp;P 500 en pesos llegó a caer %s" % p(spy_dd, 0) if spy_dd is not None else "")
                   if past else "Ver la peor caída de cada perfil.", " (hoy %s en 12 meses)" % p(fxc["y"], 1, True)
                   if fxc and fxc.get("y") is not None else ""))
    body.append(DISCLAIMER)
    return shell("resumen.html", "Resumen para decidir", body)


def lookahead_section(doc):
    if not doc:
        return []
    return _load("lookahead").render(doc)


def render_confidence(docs, conf, journal):
    conf = conf or {}
    body = ["<h1>¿Cuánto confiar en cada regla?</h1><p class='sub'>Tres pruebas sobre los datos que el panel ya publica. "
            "Calculadas el %s.</p>" % e(fecha_y(conf["built"])) if conf.get("built") else "<h1>¿Cuánto confiar?</h1>",
            DISCLAIMER]
    if conf.get("problems"):
        body.append("<div class='card warn'>No se pudo calcular todo: %s.</div>" % e("; ".join(conf["problems"])))
    body.append("<div class='card'><b>Cómo se lee</b><ul>"
                "<li><b>Probabilidad de que la ventaja sea real</b> (Sharpe probabilístico): qué tan probable es que la "
                "regla le gane a CETES por algo más que suerte, tomando en cuenta caídas raras y meses extremos.</li>"
                "<li><b>Corregida por reglas probadas</b> (Sharpe deflactado): lo mismo, descontando que se probaron varias "
                "reglas a la vez y se mira la mejor.</li>"
                "<li><b>Años necesarios</b>: (1.96 / Sharpe anual)², los años de datos que harían falta para distinguir "
                "una ventaja de ese tamaño con 95 % de confianza.</li>"
                "<li><b>Monte Carlo</b>: 10,000 historias armadas con pedazos de 12 meses de la historia real (los mismos "
                "meses para la regla y para CETES).</li></ul></div>")
    bt = conf.get("base") or {}
    luck, mc = bt.get("luck") or {}, bt.get("monte_carlo") or {}
    rows = []
    for k in ("spy_pesos", "permanent", "inverse_vol", "dual_momentum", "trend_4", "naftrac"):
        l = luck.get(k)
        if not l:
            continue
        m = mc.get(k) or {}
        rows.append("<tr><td class='l'><b>%s</b></td><td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td>"
                    "<td class='num'>%s</td><td class='num'>%s</td>%s<td class='num'>%s</td></tr>"
                    % (e(NAMES[k]), "%.1f" % l["years"], "%.2f" % l["sharpe_year"], p(l["psr_pct"], 0),
                       p(l["dsr_pct"], 0) if l.get("dsr_pct") is not None else "n/a",
                       "%.0f" % l["need_years"] if l.get("need_years") is not None else "más de 100",
                       "".join("<td class='num'>%s</td>" % ("%d %%" % m[h]["beat_pct"] if h in m else "n/d")
                               for h in ("12", "36", "120")),
                       p((m.get("120") or {}).get("drop_p5_pct"), 0)))
    if rows:
        body.append("<h2>Capa base y referencias (contra CETES, %s a %s)</h2>" % (e(mes(bt["from"])), e(mes(bt["to"]))))
        body.append(table(["Regla", "Años con datos", ux.best("Sharpe anual<br><span class='sub'>sobre CETES</span>"),
                           ux.best("Probabilidad de que sea real"), ux.best("Corregida por 4 reglas"), "Años necesarios",
                           ux.best("Le gana a CETES<br><span class='sub'>1 año</span>"), ux.best("3 años"),
                           ux.best("10 años"),
                           ux.best("Peor caída en 10 años<br><span class='sub'>5 % de los casos</span>", "absmin")], rows))
    cr = conf.get("crypto") or {}
    if cr:
        l, sh = cr.get("luck") or {}, cr.get("shuffle") or {}
        risk = (docs.get("dashboard") or {}).get("risk_pct") or 0.5
        body.append("<h2>Estrategia cripto (fuera de muestra, %s a %s, unas %.0f operaciones al año)</h2><div class='card'><ul>"
                    "<li>%d operaciones, %+.2fR en promedio; probabilidad de que la ganancia sea real: %s. Lleva %.1f de "
                    "los %s años que harían falta.</li>"
                    "<li>Peor racha real: %sR. Barajando el orden de las operaciones 10,000 veces: mediana %sR; 1 de cada 20 "
                    "órdenes llega a %sR y 1 de cada 100 a %sR. La racha real fue peor que el %d %% de los órdenes al azar: "
                    "las pérdidas llegan juntas porque las criptomonedas caen al mismo tiempo.</li>"
                    "<li>Con %s de riesgo por operación, una racha de %sR es una caída de unos %s del capital "
                    "(cálculo).</li>"
                    "<li>Un año de %d operaciones (remuestreado): mediana %+.1fR; %d %% de probabilidad de terminar el año "
                    "en pérdida; 1 de cada 20 años termina en %+.1fR o peor.</li></ul></div>"
                    % (e(fecha_y(cr["from"])), e(fecha_y(cr["to"])), cr["per_year"], l.get("n", 0), l.get("mean", 0),
                       p(l.get("psr_pct"), 0), l.get("years", 0),
                       "%.1f" % l["need_years"] if l.get("need_years") is not None else "más de 100",
                       sh["real_run_R"], sh["median_run_R"], sh["p5_run_R"], sh["p1_run_R"], sh["real_worse_than_pct"],
                       p(risk, 1), sh["p1_run_R"], p(sh["p1_run_R"] * risk, 0), sh["year_trades"], sh["year_median_R"],
                       sh["year_loss_pct"], sh["year_p5_R"]))
    pr = conf.get("profiles") or {}
    if pr:
        rows = []
        for name in ("Bajo", "Medio", "Alto"):
            l = (pr.get("luck") or {}).get(name) or {}
            m = (pr.get("monte_carlo") or {}).get(name) or {}
            rows.append("<tr><td class='l'><b>%s</b></td>%s%s<td class='num'>%s</td></tr>"
                        % (e(name), "".join("<td class='num'>%s <span class='sub'>/ %s</span></td>"
                                            % (p(w.get(name)), p(w.get("CETES"))) for _, w in
                                            sorted((pr.get("windows") or {}).items(), key=lambda kv: int(kv[0]))),
                           "".join("<td class='num'>%s</td>" % ("%d %%" % m[h]["beat_pct"] if h in m else "n/d")
                                   for h in ("12", "120")), p((m.get("120") or {}).get("drop_p5_pct"), 0)))
        heads = ["Perfil"] + [ux.best("%s<br><span class='sub'>perfil / CETES, por año</span>", "maxvs") % e(
            "Últimos %d meses" % int(k) if int(k) < 100 else "Desde " + mes(w["start"]))
            for k, w in sorted((pr.get("windows") or {}).items(), key=lambda kv: int(kv[0]))]
        body.append("<h2>Perfiles de fondos (%s a %s)</h2><p class='sub'>Todos los fondos de cada nivel en partes iguales, "
                    "rebalanceados cada mes; precios de Yahoo después de comisiones; CETES de Banxico sin comisiones. Solo "
                    "fondos que existen hoy.</p>" % (e(mes(pr["from"])), e(mes(pr["to"]))))
        body.append(table(heads + [ux.best("Le gana a CETES<br><span class='sub'>1 año</span>"), ux.best("10 años"),
                                   ux.best("Peor caída en 10 años<br><span class='sub'>5 % de los casos</span>", "absmin")],
                          rows))
    body += fp.render_risk_parity(conf.get("risk_parity"))
    body += lookahead_section(docs.get("lookahead"))
    il = conf.get("insider") or {}
    if il.get("n", 0) >= 3:
        body.append("<h2>Compras de directivos, en vivo</h2><div class='card'>Desde el %s: %d compras ya cumplieron 20 "
                    "sesiones. En promedio %s sobre el S&amp;P 500; %d %% le ganaron (t %.2f). Para distinguir el +0.52 %% "
                    "del estudio con esta dispersión harían falta unas %s compras (~%s años al ritmo actual).</div>"
                    % (e(fecha_y(il["since"])), il["n"], p(il["mean_pct"], 2, True), il["beat_pct"], il["t"] or 0,
                       format(il["need_events"], ","), il["need_years"]))
    sc = score(journal)
    rows = []
    for call in ("trend_4", "dual_momentum", "spy_pesos"):
        by = (sc["calls"] or {}).get(call) or {}
        rows.append("<tr><td class='l'><b>%s</b></td>%s</tr>" % (e(NAMES[call]), "".join(
            "<td class='num'>%s</td>" % ("%s <span class='sub'>(%d días, %d %% arriba)</span>"
                                        % (p(by[l]["mean_excess_pct"], 2, True), by[l]["n"], by[l]["beat_pct"])
                                        if l in by else "todavía no") for _, l in WINDOWS)))
    c = sc["crypto"]
    body.append("<h2>Diario de decisiones</h2><p class='sub'>Cada día se guarda lo que dice cada regla y los precios; a "
                "1 y 3 meses se compara el resultado (en pesos) contra CETES de esos mismos días. Empezó el %s (%d %s "
                "guardado%s). No se rellena hacia atrás.</p>" % (e(fecha_y(sc["since"])) if sc.get("since") else "hoy",
                                                                 sc["entries"], "día" if sc["entries"] == 1 else "días",
                                                                 "" if sc["entries"] == 1 else "s"))
    body.append(table(["Regla", ux.best("A 1 mes<br><span class='sub'>sobre CETES</span>"),
                       ux.best("A 3 meses<br><span class='sub'>sobre CETES</span>")], rows))
    body.append("<p class='sub'>Cripto a 10 días: %s</p>" % (
        "las confirmadas %s (%d); todas las monedas %s (%d)." % (p(c["confirm_mean_pct"], 2, True), c["n_confirm"],
                                                                 p(c["all_mean_pct"], 2, True), c["n_all"])
        if c["n_all"] else "todavía no hay días con 10 días de resultado."))
    body.append(DISCLAIMER)
    return shell("confianza.html", "¿Cuánto confiar?", body)


# ---------------------------------------------------------------- main

def _read(site, name):
    try:
        with open(os.path.join(site, name), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def main(argv=None, fetch=yahoo_daily, get_=get):
    ap = argparse.ArgumentParser(description="Decision summary, confidence page and decision journal.")
    ap.add_argument("--site", default="trader/site")
    ap.add_argument("--now", help="UTC time 'YYYY-MM-DD HH:MM' (tests)")
    ap.add_argument("--offline", action="store_true", help="no network: no prices, no calendar refresh")
    a = ap.parse_args(argv)
    now = (datetime.datetime.strptime(a.now, "%Y-%m-%d %H:%M") if a.now else datetime.datetime.utcnow())
    today = (now + MX_OFFSET).date()
    docs = {"dashboard": _read(a.site, "dashboard.json"), "base": _read(a.site, "base.json"),
            "insider": _read(a.site, "insider-log.json"), "dividendos": _read(a.site, "dividendos.json"),
            "fondos": _read(a.site, "fondos.json"), "lookahead": _read(a.site, "lookahead.json")}
    conf = _read(a.site, "confidence.json")
    journal = _read(a.site, "journal.json") or {}
    problems = []
    if a.offline:
        px, fx = {}, journal.get("fx") or []
    else:
        px, fx, problems = fetch_prices(fetch)
        if not fx:
            fx = journal.get("fx") or []
        journal["calendar"] = fetch_calendar(journal.get("calendar"), today, get_)
    if px and len(px) == len(JOURNAL_SYMS):                # a day with a missing price is not stored
        journal = add_entry(journal, journal_entry(today, docs, px))
    journal["fx"] = fx[-400:]
    journal["problems"] = problems
    with open(os.path.join(a.site, "journal.json"), "w", encoding="utf-8") as fh:
        json.dump(journal, fh, ensure_ascii=False)
    if docs["fondos"] and (docs["fondos"].get("returns") or {}).get("rows"):
        fp.write_pages(docs["fondos"], a.site)       # perfiles.html again, now with this run's confidence.json
    with open(os.path.join(a.site, "resumen.html"), "w", encoding="utf-8") as fh:
        fh.write(render_summary(docs, conf, journal, journal.get("calendar"), fx, now))
    with open(os.path.join(a.site, "confianza.html"), "w", encoding="utf-8") as fh:
        fh.write(render_confidence(docs, conf, journal))
    with open(os.path.join(a.site, "glosario.html"), "w", encoding="utf-8") as fh:
        fh.write(fp.db.ux.glossary_page(fp.db.CSS))
    print("resumen.html, confianza.html and glosario.html written; journal %d days%s."
          % (len(journal.get("entries") or []), "; problems: " + "; ".join(problems) if problems else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
