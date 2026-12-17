#!/usr/bin/env python3
"""Odds of a move: how often each asset went up over a week, a month, three months and a year, how far it
usually moves (a range scaled to today's volatility, checked out of sample), how often it touched a level up
before a level down, and whether any simple signal changes those odds. Writes odds.json and
probabilidades.html. Standard library only.

    python3 odds.py --site trader/site              # rebuilt at most once a Mexico City day
    python3 odds.py --site trader/site --force

Data: daily open, high, low and close from Yahoo Finance's chart API, 10 years. Assets in pesos (S&P 500 and
gold) are the ETF prices (SPY, GLD) times USD/MXN of the same day (calculation). Crypto stays in dollars, as
in the crypto panel.

Methods (all on past data, nothing looks ahead):
  up        share of start days whose price was higher h calendar days later. The windows overlap, so the
            95 % interval uses the number of non-overlapping windows (span / h) as the sample size.
  range     daily volatility estimated as an exponentially weighted average (lambda 0.94) with data up to
            each day only. Each h-day move is divided by that volatility times the square root of the days
            in between; the 10th and 90th percentiles of those ratios, times today's volatility, give
            today's range for 8 cases in 10. Check: the percentiles from the first two thirds of the history
            are applied to the last third; the share of moves that landed inside is reported (target 80 %).
  touch     from every start day, which came first within 91 days: the high reaching +L % or the low
            reaching -L % (a day that reaches both is counted apart: the order inside the day is unknown).
  signals   above the 200-day average, and up over the last 12 months. Odds of going up 1 and 3 months
            later with and without the signal. "Changes the odds" needs |z| of 3 or more over the whole
            history (sample size as above) and the same sign in both halves; 2 signals x 2 horizons x every
            asset are tested at once, so a weaker bar would find something by chance.
  record    each build stores today's 1-month range for every asset; once a month has passed, the page shows
            how many real outcomes fell inside (target 8 in 10).
Not financial advice.
"""

import argparse
import datetime
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    import importlib.util
    spec = importlib.util.spec_from_file_location("od_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sp = _load("summary_panel")
fp, ux, db = sp.fp, sp.ux, sp.db
e, p = sp.e, fp.p

HORIZONS = [(7, "1 semana"), (30, "1 mes"), (91, "3 meses"), (365, "1 año")]
RANGE_H = [7, 30, 91]
TOUCH_DAYS = 91
LAMBDA = 0.94
Z_MIN = 3.0
LOG_H = 30
CRYPTO = ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "BNB-USD", "ADA-USD", "DOGE-USD", "AVAX-USD", "LINK-USD",
          "LTC-USD", "DOT-USD", "TRX-USD", "BCH-USD", "XLM-USD"]
# key, name, how to build, touch levels (percent)
PESOS = [("spy_pesos", "S&P 500 en pesos (SPY)", ("SPY", "MXN=X")), ("naftrac", "NAFTRAC (bolsa mexicana)", ("NAFTRAC.MX",)),
         ("usdmxn", "Dólar en pesos", ("MXN=X",)), ("gold_pesos", "Oro en pesos (GLD)", ("GLD", "MXN=X"))]
LEVELS = {"crypto": [10, 20, 30], "pesos": [3, 5, 10]}


class OddsError(Exception):
    pass


# ---------------------------------------------------------------- data

def yahoo_ohlc(sym, rng="10y"):
    """-> [(date, open, high, low, close)] for finished days with all four prices."""
    raw = sp.get("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=1d"
                 % (sp.urllib.request.quote(sym, safe=""), rng))
    try:
        res = json.loads(raw.decode("utf-8"))["chart"]["result"][0]
        q = res["indicators"]["quote"][0]
        out = []
        for t, o, h, l, c in zip(res.get("timestamp") or [], q["open"], q["high"], q["low"], q["close"]):
            if None in (o, h, l, c) or min(o, h, l, c) <= 0:
                continue
            d = (datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=t)).date().isoformat()
            if out and out[-1][0] == d:
                out[-1] = (d, o, h, l, c)
            else:
                out.append((d, o, h, l, c))
        return out
    except (ValueError, KeyError, IndexError, TypeError):
        raise OddsError("Yahoo: respuesta inesperada para %s" % sym)


def in_pesos(rows, fx):
    """Each price times USD/MXN of the same day (days without an exchange rate are dropped)."""
    rate = {d: c for d, _, _, _, c in fx}
    return [(d, o * rate[d], h * rate[d], l * rate[d], c * rate[d]) for d, o, h, l, c in rows if d in rate]


def load_series(fetch=yahoo_ohlc, names=None, sleep=None):
    """-> ({key: {"name", "kind", "rows"}}, problems). Yahoo answers HTTP 429 when asked too fast: a short pause
    between symbols and up to 3 retries, waiting longer each time."""
    import time
    sleep = sleep or time.sleep
    names = names or {}
    out, problems, cache = {}, [], {}

    def get(sym):
        if sym not in cache:
            for wait in (5, 15, 45, None):
                try:
                    cache[sym] = fetch(sym)
                    break
                except (OddsError, sp.SourceError) as ex:
                    if "429" not in str(ex) or wait is None:
                        raise
                    sleep(wait)
            sleep(1)
        return cache[sym]
    for sym in CRYPTO:
        try:
            out[sym] = {"name": names.get(sym, sym.replace("-USD", "")), "kind": "crypto", "rows": get(sym)}
        except (OddsError, sp.SourceError) as ex:
            problems.append("%s: %s" % (sym, ex))
    for key, name, parts in PESOS:
        try:
            rows = get(parts[0]) if len(parts) == 1 else in_pesos(get(parts[0]), get(parts[1]))
            out[key] = {"name": name, "kind": "pesos", "rows": rows}
        except (OddsError, sp.SourceError) as ex:
            problems.append("%s: %s" % (name, ex))
    return {k: v for k, v in out.items() if len(v["rows"]) > 400}, problems


# ---------------------------------------------------------------- statistics

def wilson(k, n, z=1.96):
    if n <= 0:
        return None, None
    ph = k / float(n)
    den = 1 + z * z / n
    mid = (ph + z * z / (2 * n)) / den
    half = z * math.sqrt(ph * (1 - ph) / n + z * z / (4 * n * n)) / den
    return max(0.0, mid - half), min(1.0, mid + half)


def ahead_index(dates, days):
    """For each i, the first j with dates[j] >= dates[i] + days (or None)."""
    ds = [datetime.date.fromisoformat(d) for d in dates]
    out, j = [], 0
    for i, d in enumerate(ds):
        target = d + datetime.timedelta(days=days)
        j = max(j, i + 1)
        while j < len(ds) and ds[j] < target:
            j += 1
        out.append(j if j < len(ds) else None)
    return out


def span_days(dates):
    return (datetime.date.fromisoformat(dates[-1]) - datetime.date.fromisoformat(dates[0])).days


def up_odds(closes, idx, span, h):
    pairs = [(i, j) for i, j in enumerate(idx) if j is not None]
    if not pairs:
        return None
    rets = sorted(closes[j] / closes[i] - 1 for i, j in pairs)
    k = sum(1 for r in rets if r > 0)
    n_eff = max(1, int((span - h) / h)) if span > h else 1
    lo, hi = wilson(k / float(len(pairs)) * n_eff, n_eff)
    return {"p_up": round(100.0 * k / len(pairs), 1), "ci": [round(100 * lo, 0), round(100 * hi, 0)],
            "median_pct": round(100 * rets[len(rets) // 2], 2), "windows": len(pairs), "n_eff": n_eff}


def ewma_vol(closes, lam=LAMBDA):
    """Daily volatility known at the close of each day (from returns up to that day)."""
    r = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    if len(r) < 30:
        return [None] * len(closes)
    var = sum(x * x for x in r[:30]) / 30.0
    out = [None] * 31
    for x in r[30:]:
        var = lam * var + (1 - lam) * x * x
        out.append(math.sqrt(var))
    return out


def quantile(xs, q):
    xs = sorted(xs)
    if not xs:
        return None
    pos = q * (len(xs) - 1)
    a = int(math.floor(pos))
    b = min(a + 1, len(xs) - 1)
    return xs[a] + (xs[b] - xs[a]) * (pos - a)


def range_odds(closes, idx, vol, h):
    """Today's 8-in-10 range for h days, and how often such a range held out of sample."""
    obs = []
    for i, j in enumerate(idx):
        if j is None or vol[i] is None or vol[i] <= 0 or i < 60:
            continue
        obs.append((i, math.log(closes[j] / closes[i]) / (vol[i] * math.sqrt(j - i)), j - i))
    if len(obs) < 300 or vol[-1] is None:
        return None
    cut = len(obs) * 2 // 3
    train = [z for _, z, _ in obs[:cut]]
    lo_t, hi_t = quantile(train, 0.10), quantile(train, 0.90)
    test = [z for _, z, _ in obs[cut:]]
    inside = sum(1 for z in test if lo_t <= z <= hi_t)
    allz = [z for _, z, _ in obs]
    lo, hi = quantile(allz, 0.10), quantile(allz, 0.90)
    steps = sorted(s for _, _, s in obs)[len(obs) // 2]
    s = vol[-1] * math.sqrt(steps)
    # the same check without the volatility scaling: fixed percentiles of the raw moves
    raw = [math.log(closes[j] / closes[i]) for i, _, _ in obs for j in [idx[i]]]
    rlo, rhi = quantile(raw[:cut], 0.10), quantile(raw[:cut], 0.90)
    raw_in = sum(1 for x in raw[cut:] if rlo <= x <= rhi)
    return {"lo_pct": round(100 * (math.exp(lo * s) - 1), 1), "hi_pct": round(100 * (math.exp(hi * s) - 1), 1),
            "lo_price": closes[-1] * math.exp(lo * s), "hi_price": closes[-1] * math.exp(hi * s),
            "oos_inside_pct": round(100.0 * inside / len(test), 1), "oos_n": len(test),
            "oos_raw_inside_pct": round(100.0 * raw_in / len(test), 1)}


def touch_odds(rows, levels, days=TOUCH_DAYS):
    """Which came first within `days`: high >= +L % or low <= -L % (both on one day counted apart)."""
    dates = [r[0] for r in rows]
    idx = ahead_index(dates, days)
    out = {}
    for L in levels:
        up = down = both = none = 0
        t_up, t_down = [], []
        for i, j in enumerate(idx):
            if j is None:
                break
            c = rows[i][4]
            top, bot = c * (1 + L / 100.0), c * (1 - L / 100.0)
            res = None
            for k in range(i + 1, j + 1):
                hu, hd = rows[k][2] >= top, rows[k][3] <= bot
                if hu and hd:
                    res = "both"
                elif hu:
                    res = "up"
                elif hd:
                    res = "down"
                if res:
                    d = (datetime.date.fromisoformat(rows[k][0]) - datetime.date.fromisoformat(rows[i][0])).days
                    if res == "up":
                        up += 1
                        t_up.append(d)
                    elif res == "down":
                        down += 1
                        t_down.append(d)
                    else:
                        both += 1
                    break
            if res is None:
                none += 1
        n = up + down + both + none
        if not n:
            continue
        out[str(L)] = {"up_pct": round(100.0 * up / n, 1), "down_pct": round(100.0 * down / n, 1),
                       "both_pct": round(100.0 * both / n, 1), "none_pct": round(100.0 * none / n, 1),
                       "up_days": sorted(t_up)[len(t_up) // 2] if t_up else None,
                       "down_days": sorted(t_down)[len(t_down) // 2] if t_down else None, "n": n}
    return out


def signal_states(rows):
    """-> {signal: [True/False/None per day]} known at each close."""
    closes = [r[4] for r in rows]
    dates = [r[0] for r in rows]
    sma = [None] * len(closes)
    run = 0.0
    for i, c in enumerate(closes):
        run += c
        if i >= 200:
            run -= closes[i - 200]
        if i >= 199:
            sma[i] = run / 200.0
    ds = [datetime.date.fromisoformat(d) for d in dates]
    mom, j = [None] * len(closes), 0
    for i, d in enumerate(ds):
        target = d - datetime.timedelta(days=365)
        while j < i and ds[j + 1] <= target:
            j += 1
        if ds[j] <= target and (d - ds[j]).days <= 372:
            mom[i] = closes[i] > closes[j]
    return {"sma200": [None if s is None else c > s for c, s in zip(closes, sma)], "mom12": mom}


SIGNALS = {"sma200": ("Arriba de su promedio de 200 días", "abajo"), "mom12": ("Subió en los últimos 12 meses", "no")}


def signal_test(closes, idx, state, span, h):
    """Odds of going up h days later with the signal on and off, the z of the difference (sample size =
    non-overlapping windows), and the sign in each half of the history."""
    def odds(lo, hi):
        on = [closes[j] > closes[i] for i, j in enumerate(idx[lo:hi], lo) if j is not None and state[i] is True]
        off = [closes[j] > closes[i] for i, j in enumerate(idx[lo:hi], lo) if j is not None and state[i] is False]
        return on, off

    def z(on, off, frac):
        if len(on) < 50 or len(off) < 50:
            return None, None, None
        a, b = sum(on) / float(len(on)), sum(off) / float(len(off))
        n_eff = max(2, int(frac * span / h))
        n_on = max(1, int(n_eff * len(on) / float(len(on) + len(off))))
        n_off = max(1, n_eff - n_on)
        pool = (sum(on) + sum(off)) / float(len(on) + len(off))
        se = math.sqrt(max(pool * (1 - pool), 1e-9) * (1.0 / n_on + 1.0 / n_off))
        return a, b, (a - b) / se
    n = len(closes)
    on, off = odds(0, n)
    a, b, zz = z(on, off, 1.0)
    if zz is None:
        return None
    half = n // 2
    signs = []
    for lo, hi in ((0, half), (half, n)):
        x = z(*odds(lo, hi), frac=0.5)
        signs.append(None if x[2] is None else (x[0] - x[1]))
    same = all(s is not None for s in signs) and (signs[0] > 0) == (signs[1] > 0) == (zz > 0)
    return {"on_pct": round(100 * a, 1), "off_pct": round(100 * b, 1), "z": round(zz, 2),
            "halves": [None if s is None else round(100 * s, 1) for s in signs],
            "changes": abs(zz) >= Z_MIN and same, "now": state[-1]}


def analyse(rows, kind):
    dates = [r[0] for r in rows]
    closes = [r[4] for r in rows]
    span = span_days(dates)
    vol = ewma_vol(closes)
    idxs = {h: ahead_index(dates, h) for h, _ in HORIZONS}
    out = {"from": dates[0], "to": dates[-1], "close": closes[-1],
           "up": {str(h): up_odds(closes, idxs[h], span, h) for h, _ in HORIZONS},
           "range": {str(h): range_odds(closes, idxs[h], vol, h) for h in RANGE_H},
           "touch": touch_odds(rows, LEVELS[kind]),
           "vol_now_pct": round(100 * vol[-1], 2) if vol[-1] else None,
           "vol_ratio": None, "signals": {}}
    known = [v for v in vol if v]
    if known and vol[-1]:
        out["vol_ratio"] = round(vol[-1] / (sum(known) / len(known)), 2)
    states = signal_states(rows)
    for s in SIGNALS:
        out["signals"][s] = {str(h): signal_test(closes, idxs[h], states[s], span, h) for h in (30, 91)}
    return out


# ---------------------------------------------------------------- forecast record

def record(log, doc, today):
    """Stores the latest 1-month range of each asset once per price date."""
    log = [x for x in log if x.get("date")]
    have = {(x["date"], x["key"]) for x in log}
    for k, a in doc["assets"].items():
        r = (a.get("range") or {}).get(str(LOG_H))
        if r and (a["to"], k) not in have:
            log.append({"date": a["to"], "key": k, "price": a["close"], "lo": r["lo_price"], "hi": r["hi_price"]})
    return log[-20000:]


def score_log(log, series):
    """Fills "outcome" (the first close at or after date + LOG_H days) on the entries that have one;
    -> {"matured", "inside"}."""
    for x in log:
        if "outcome" in x:
            continue
        rows = (series.get(x["key"]) or {}).get("rows") or []
        target = (datetime.date.fromisoformat(x["date"]) + datetime.timedelta(days=LOG_H)).isoformat()
        later = next((r for r in rows if r[0] >= target), None)
        if later:
            x["outcome"] = later[4]
    done = [x for x in log if "outcome" in x]
    return {"matured": len(done), "inside": sum(1 for x in done if x["lo"] <= x["outcome"] <= x["hi"])}


def build(fetch=yahoo_ohlc, prev=None, today=None, names=None, sleep=None):
    series, problems = load_series(fetch, names, sleep)
    if not series:
        raise OddsError("sin datos de ningún activo")
    doc = {"built": today.isoformat(), "problems": problems, "assets": {}}
    for k, s in series.items():
        a = analyse(s["rows"], s["kind"])
        a.update(name=s["name"], kind=s["kind"])
        doc["assets"][k] = a
    doc["log"] = record((prev or {}).get("log") or [], doc, today)
    doc["log_score"] = score_log(doc["log"], series)
    return doc


# ---------------------------------------------------------------- page

def money(x, kind):
    if x is None:
        return "n/d"
    if x >= 1000:
        s = format(int(round(x)), ",")
    elif x >= 1:
        s = "%.2f" % x
    else:
        s = "%.4f" % x
    return ("%s USD" if kind == "crypto" else "$%s") % s


def order(doc):
    ks = [k for k in doc["assets"] if doc["assets"][k]["kind"] == "pesos"]
    return ks + [k for k in CRYPTO if k in doc["assets"]]


def name_cell(a):
    return "<b>%s</b><br><span class='sub'>%s · desde %s</span>" % (
        e(a["name"]), "en pesos" if a["kind"] == "pesos" else "en dólares", e(sp.mes(a["from"][:7])))


def main_points(doc):
    A = doc["assets"]
    pts = []
    tests = [(k, s, h, t) for k, a in A.items() for s, by in a["signals"].items() for h, t in by.items() if t]
    hits = [(k, s, h, t) for k, s, h, t in tests if t["changes"]]
    if hits:
        pts.append("<b>Dirección:</b> de %d pruebas de señales, %d cambian la probabilidad de subir de forma "
                   "comprobada: %s." % (len(tests), len(hits), e("; ".join(
                       "%s, %s, a %s" % (A[k]["name"], SIGNALS[s][0].lower(), dict(HORIZONS)[int(h)])
                       for k, s, h, _ in hits))))
    else:
        pts.append("<b>Dirección:</b> ninguna de las %d pruebas de señales (promedio de 200 días y últimos 12 meses, "
                   "a 1 y 3 meses) cambia de forma comprobada la probabilidad de subir. Saber hacia dónde va el precio "
                   "en semanas o meses no es posible con estos datos." % len(tests))
    y = [(A[k]["up"].get("365") or {}).get("p_up") for k in A]
    y = [v for v in y if v is not None]
    if y:
        pts.append("<b>Plazo largo:</b> a 1 año, %d de %d activos subieron en más de 6 de cada 10 periodos. A más plazo, "
                   "la dirección pesa más que el ruido, pero con pocos años independientes (ver el intervalo)."
                   % (sum(1 for v in y if v > 60), len(y)))
    rs = [A[k]["range"].get("30") for k in A]
    rs = [r for r in rs if r]
    if rs:
        cov = sum(r["oos_inside_pct"] for r in rs) / len(rs)
        err = sum(abs(r["oos_inside_pct"] - 80) for r in rs) / len(rs)
        raw = sum(abs(r["oos_raw_inside_pct"] - 80) for r in rs) / len(rs)
        pts.append("<b>Hasta dónde:</b> el rango probable a 1 mes, ajustado a la volatilidad de cada día, acertó en "
                   "promedio en %s de los casos fuera de muestra (objetivo 80 %%), a %.0f puntos del objetivo por activo; "
                   "sin el ajuste quedaba a %.0f puntos (demasiado ancho o demasiado angosto según el activo). El tamaño "
                   "del movimiento sí se puede estimar; su dirección no." % (p(cov, 0), err, raw))
    return "<div class='card'><b>En pocas palabras</b> (cálculos con la historia de cada activo)<ul>%s</ul></div>" % \
        "".join("<li>%s</li>" % x for x in pts)


def render(doc, crypto_doc=None):
    A = doc["assets"]
    keys = order(doc)
    body = ["<h1>Probabilidades: qué tan seguido sube y hasta dónde se mueve</h1>",
            "<p class='sub'>Calculado el %s con precios diarios de Yahoo Finanzas de los últimos 10 años; se recalcula "
            "una vez al día. Todo es historia: dice qué pasó, no qué va a pasar.</p>" % e(sp.fecha_y(doc["built"])),
            fp.DISCLAIMER]
    if doc.get("problems"):
        body.append("<div class='card warn'><b>No se pudieron leer:</b> %s.</div>" % e("; ".join(doc["problems"])))
    body.append(main_points(doc))
    body.append("<p class='sub'>Páginas relacionadas: <a href='plan.html'>Plan con inflación</a> (contra CETES y la "
                "inflación) y <a href='confianza.html'>¿Cuánto confiar?</a> (si las reglas tienen ventaja).</p>")
    # 1. up
    trs = []
    for k in keys:
        a = A[k]
        cells = ""
        for h, _ in HORIZONS:
            u = a["up"].get(str(h))
            cells += ("<td class='num'>%s<br><span class='sub'>%s a %s · mediana %s</span></td>"
                      % (p(u["p_up"], 0), p(u["ci"][0], 0), p(u["ci"][1], 0), p(u["median_pct"], 1, True))
                      if u else "<td class='num'>n/d</td>")
        trs.append("<tr><td class='l'>%s</td>%s</tr>" % (name_cell(a), cells))
    body.append("<h2>1. ¿Qué tan seguido subió?</h2><p class='sub'>De todos los días de la historia, en cuántos el precio "
                "estaba más alto después de ese plazo. Abajo: el intervalo de 95 % (los periodos se enciman, así que se "
                "cuenta solo el número de periodos que no se enciman) y la mediana del cambio. 50 % = volado.</p>")
    body.append(sp.table(["Activo"] + [ux.best(t) for _, t in HORIZONS], trs))
    # 2. range
    trs = []
    for k in keys:
        a = A[k]
        cells = ""
        for h in RANGE_H:
            r = a["range"].get(str(h))
            cells += ("<td class='num'>%s a %s<br><span class='sub'>%s<br>a %s</span></td>"
                      % (p(r["lo_pct"], 1, True), p(r["hi_pct"], 1, True), money(r["lo_price"], a["kind"]),
                         money(r["hi_price"], a["kind"])) if r else "<td class='num'>n/d</td>")
        r30 = a["range"].get("30") or {}
        trs.append("<tr><td class='l'>%s</td><td class='num'>%s<br><span class='sub'>se mueve %s al día<br>%s lo "
                   "normal</span></td>%s<td class='num'>%s<br><span class='sub'>sin ajuste %s</span></td></tr>"
                   % (name_cell(a), money(a["close"], a["kind"]), p(a["vol_now_pct"], 1),
                      ("%.1f veces" % a["vol_ratio"]) if a.get("vol_ratio") else "n/d", cells,
                      p(r30.get("oos_inside_pct"), 0), p(r30.get("oos_raw_inside_pct"), 0)))
    body.append("<h2>2. ¿Hasta dónde se puede mover?</h2><p class='sub'>Rango donde terminó 8 de cada 10 veces, ajustado a "
                "la volatilidad de hoy (cálculo): cuando el precio está agitado el rango se abre, y cuando está tranquilo "
                "se cierra. Última columna: la prueba. Con los primeros dos tercios de la historia se armó el rango y se "
                "midió cuántas veces el último tercio cayó dentro; debería ser cerca de 80 %. No dice hacia qué lado.</p>")
    body.append(sp.table(["Activo", "Precio hoy"] + ["En %s<br><span class='sub'>8 de cada 10 veces</span>" % t
                                                     for h, t in HORIZONS if h in RANGE_H]
                         + ["Acertó a 1 mes<br><span class='sub'>fuera de muestra, objetivo 80 %</span>"], trs))
    # 3. touch
    for kind, title in (("pesos", "Activos en pesos"), ("crypto", "Criptomonedas")):
        ks = [k for k in keys if A[k]["kind"] == kind]
        if not ks:
            continue
        levels = LEVELS[kind]
        trs = []
        for k in ks:
            t = A[k]["touch"]
            cells = ""
            for L in levels:
                x = t.get(str(L))
                cells += ("<td class='num'>▲ %s · ▼ %s<br><span class='sub'>ninguno %s%s · típico ▲ %s / ▼ %s días</span></td>"
                          % (p(x["up_pct"], 0), p(x["down_pct"], 0), p(x["none_pct"], 0),
                             " · ambos el mismo día %s" % p(x["both_pct"], 0) if x["both_pct"] >= 0.5 else "",
                             x["up_days"] if x["up_days"] is not None else "n/d",
                             x["down_days"] if x["down_days"] is not None else "n/d") if x else "<td class='num'>n/d</td>")
            trs.append("<tr><td class='l'>%s</td>%s</tr>" % (name_cell(A[k]), cells))
        if kind == "pesos":
            body.append("<h2>3. ¿Qué toca primero: la subida o la bajada?</h2><p class='sub'>Desde cada día de la "
                        "historia, en los siguientes %d días: ▲ = el máximo del día llegó primero a +X %%, ▼ = el mínimo "
                        "llegó primero a −X %%, ninguno = no tocó ninguno. \"Típico\" = mediana de días hasta tocarlo. "
                        "Sirve para poner stops y objetivos realistas: si ▲ y ▼ son parecidos, el lado es un volado. Es "
                        "historia sin ajustar a la volatilidad de hoy (ver arriba cuántas veces su promedio está hoy).</p>"
                        % TOUCH_DAYS)
        body.append("<h3>%s</h3>" % e(title))
        body.append(sp.table(["Activo"] + ["±%d %%" % L for L in levels], trs))
    # 4. signals
    trs = []
    for k in keys:
        a = A[k]
        for s, (label, _) in SIGNALS.items():
            by = a["signals"].get(s) or {}
            if not any(by.values()):
                continue
            now = next((t["now"] for t in by.values() if t), None)
            cells, ok = "", False
            for h in ("30", "91"):
                t = by.get(h)
                if not t:
                    cells += "<td class='num'>n/d</td>"
                    continue
                ok = ok or t["changes"]
                cells += ("<td class='num'>%s con / %s sin<br><span class='sub'>z %.1f · mitades %s y %s</span></td>"
                          % (p(t["on_pct"], 0), p(t["off_pct"], 0), t["z"],
                             "%+.0f" % t["halves"][0] if t["halves"][0] is not None else "n/d",
                             "%+.0f puntos" % t["halves"][1] if t["halves"][1] is not None else "n/d"))
            trs.append("<tr><td class='l'>%s</td><td class='l'>%s</td><td class='l'>%s</td>%s<td class='l'>%s</td></tr>"
                       % (name_cell(a), e(label), "sí" if now else ("no" if now is False else "n/d"), cells,
                          sp.badge("ok", "CAMBIA LA PROBABILIDAD") if ok else sp.badge("wait", "NO CAMBIA")))
    body.append("<h2>4. ¿Las señales de hoy cambian algo?</h2><p class='sub'>Probabilidad de subir en 1 y 3 meses cuando "
                "la señal estaba encendida (con) y apagada (sin). Para decir que cambia: z de 3 o más en toda la "
                "historia y la misma dirección en la primera y la segunda mitad. La vara es alta porque se prueban "
                "muchas a la vez y alguna saldría bien por suerte. \"Mitades\" = diferencia con / sin en cada mitad, en puntos "
                "porcentuales.</p>")
    body.append(sp.table(["Activo", "Señal", "¿Hoy?", "En 1 mes", "En 3 meses", "Veredicto"], trs))
    if crypto_doc and crypto_doc.get("quintiles"):
        rows = []
        for q in crypto_doc["quintiles"]:
            o = q.get("oos") or {}
            if o.get("p_up") is None:
                continue
            ci = o.get("p_up_ci95") or [None, None]
            rows.append("<tr><td class='l'><b>%d</b>%s</td><td class='num'>%s<br><span class='sub'>%s a %s</span></td>"
                        "<td class='num'>%s</td></tr>"
                        % (q["quintile"], " (más alta)" if q["quintile"] == 5 else " (más baja)" if q["quintile"] == 1
                           else "", p(100 * o["p_up"], 0), p(100 * ci[0], 0) if ci[0] is not None else "n/d",
                           p(100 * ci[1], 0) if ci[1] is not None else "n/d", p(o.get("mean"), 1, True)))
        body.append("<h3>La puntuación del panel cripto</h3><p class='sub'>Del <a href='index.html'>Panel cripto</a>, "
                    "fuera de muestra desde %s: las señales del pasado ordenadas por su puntuación en 5 grupos, y cuántas "
                    "veces el precio estaba más alto 10 días después.</p>" % e(sp.fecha_y(crypto_doc.get("out_of_sample_from"))
                                                                                  if crypto_doc.get("out_of_sample_from") else "n/d"))
        body.append(sp.table(["Quintil", "Subió en 10 días<br><span class='sub'>intervalo de 95 %</span>",
                              "Cambio promedio"], rows))
        body.append("<p class='sub'>Sin resaltar: las diferencias entre grupos caben dentro de sus intervalos. La "
                    "puntuación no cambia la probabilidad de subir; el grupo más alto solo tuvo subidas más grandes "
                    "cuando subió.</p>")
    # 5. record
    sc = doc.get("log_score") or {}
    first = min((x["date"] for x in doc.get("log") or []), default=None)
    if sc.get("matured", 0) >= 20:
        txt = ("De %d rangos a 1 mes ya cumplidos, el precio real cayó dentro en %d (%s; objetivo 80 %%)."
               % (sc["matured"], sc["inside"], p(100.0 * sc["inside"] / sc["matured"], 0)))
    else:
        txt = ("Todavía no hay suficientes rangos cumplidos (%d; se muestra desde 20)." % sc.get("matured", 0))
    body.append("<h2>5. Registro: ¿acierta el rango?</h2><div class='card'>Cada día se guarda el rango a 1 mes de cada "
                "activo y, al pasar el mes, se revisa si el precio cayó dentro. Empezó el %s. No se rellena hacia atrás. "
                "%s</div>" % (e(sp.fecha_y(first)) if first else "hoy", txt))
    body.append("<h2>Límites</h2><div class='card'><ul>"
                "<li>Es historia de 10 años: un periodo distinto (una crisis, un cambio de tasas) puede dar otras "
                "cifras. El 8 de cada 10 deja 2 fuera, y esos 2 pueden ser grandes.</li>"
                "<li>Los activos en pesos usan el tipo de cambio de cierre de cada día (cálculo). Cripto, en dólares.</li>"
                "<li>Sin comisiones ni impuestos. No compara contra CETES: eso está en <a href='plan.html'>Plan con "
                "inflación</a> y <a href='confianza.html'>¿Cuánto confiar?</a>.</li>"
                "<li>Las acciones de EE. UU. y sus 49 señales técnicas se probaron aparte: ninguna predijo la dirección "
                "(estudio de técnicas, en SKILL.md).</li></ul></div>")
    body.append(fp.DISCLAIMER)
    return sp.shell("probabilidades.html", "Probabilidades", body)


# ---------------------------------------------------------------- main

def due(prev, today, force=False):
    return force or not prev or prev.get("built") != today.isoformat() or not prev.get("assets")


def main(argv=None, fetch=yahoo_ohlc, sleep=None):
    ap = argparse.ArgumentParser(description="Odds of a move (odds.json, probabilidades.html).")
    ap.add_argument("--site", default="trader/site")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--now", help="YYYY-MM-DD HH:MM in UTC")
    a = ap.parse_args(argv)
    now = datetime.datetime.strptime(a.now, "%Y-%m-%d %H:%M") if a.now else \
        datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    today = (now + sp.MX_OFFSET).date()
    os.makedirs(a.site, exist_ok=True)
    jpath = os.path.join(a.site, "odds.json")
    prev = None
    try:
        with open(jpath, encoding="utf-8") as fh:
            prev = json.load(fh)
    except (OSError, ValueError):
        prev = None
    crypto_doc = None
    try:
        with open(os.path.join(a.site, "dashboard.json"), encoding="utf-8") as fh:
            crypto_doc = json.load(fh)
    except (OSError, ValueError):
        pass
    doc = prev
    if due(prev, today, a.force):
        try:
            doc = build(fetch, prev, today, db.NAMES, sleep)
        except OddsError as ex:
            print("odds.py: %s; the previous page stays." % ex, file=sys.stderr)
        else:
            with open(jpath, "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False)
    if not doc:
        return 0
    with open(os.path.join(a.site, "probabilidades.html"), "w", encoding="utf-8") as fh:
        fh.write(render(doc, crypto_doc))
    print("probabilidades.html written (%s, %d assets)." % (doc["built"], len(doc["assets"])), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
