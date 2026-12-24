#!/usr/bin/env python3
"""Crypto dashboard for trader-timemachine: one self-contained HTML page (no external files, works
without JavaScript) to paste into any web page, plus the same data as JSON. Standard library only.

    python3 dashboard.py                       # -> trader/dashboard.html and trader/dashboard.json
    python3 dashboard.py --risk 0.5 --max-open 3
    python3 dashboard.py --offline DIR --now "2026-11-29 20:00"

What it does, each time it runs:
  1. Reads 10 years of daily bars for the crypto list in layers.py and the context series.
  2. Learns the layer weights on the first two thirds of the dates (layers.run_backtest) and keeps
     the score's quintile thresholds.
  3. Tests the exact trade it proposes on the last third (layers.run_strategy): a signal when the
     score is in the top quintile, entry at the next open, stop 1.5 ATR, target 3 ATR (2:1), out
     after 10 sessions otherwise, at most --max-open positions at once, strongest score first.
  4. Today's layers, score, measured probability and plan for every coin, ranked.
The page says, in Spanish, what the numbers mean and what they cannot promise.
Not financial advice.
"""

import argparse
import datetime
import html
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("db_layers", os.path.join(HERE, "layers.py"))
ly = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ly)
_spec = importlib.util.spec_from_file_location("db_ux", os.path.join(HERE, "ux.py"))
ux = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ux)

STOP_ATR, TARGET_ATR, MAX_HOLD = 1.5, 3.0, 10
NAMES = {"BTC-USD": "Bitcoin", "ETH-USD": "Ethereum", "SOL-USD": "Solana", "XRP-USD": "XRP", "BNB-USD": "BNB",
         "ADA-USD": "Cardano", "DOGE-USD": "Dogecoin", "AVAX-USD": "Avalanche", "LINK-USD": "Chainlink",
         "LTC-USD": "Litecoin", "DOT-USD": "Polkadot", "TRX-USD": "TRON", "BCH-USD": "Bitcoin Cash",
         "XLM-USD": "Stellar"}
LAYER_ES = {"structure": "Estructura (máximos y mínimos)", "timeframes": "Varias temporalidades (20/50/200)",
            "ichimoku": "Ichimoku", "averages": "Medias móviles (EMA20 > EMA50 > SMA200)",
            "volume": "Volumen (OBV)", "price_action": "Acción del precio (cierre fuerte)", "rsi": "RSI 14",
            "macd": "MACD", "adx": "ADX (fuerza de tendencia)", "cci": "CCI 20",
            "macro": "Macro (dólar y bono a 10 años)", "correlation": "Correlación con bitcoin",
            "sentiment": "Sentimiento (VIX)", "rel_strength": "Fuerza relativa vs bitcoin",
            "levels": "Niveles 60 días / Fibonacci", "smc": "Smart Money (ruptura de estructura)",
            "seasonality": "Estacionalidad del mes"}


# ---------------------------------------------------------------- data

def buy_and_hold(b, start):
    """Bitcoin bought on `start` and held: return and worst drop, for context."""
    idx = [i for i, d in enumerate(b["d"]) if d >= start]
    if not idx:
        return None
    c = [b["c"][i] for i in idx]
    peak, dd = c[0], 0.0
    for x in c:
        peak = max(peak, x)
        dd = min(dd, x / peak - 1)
    return {"from": b["d"][idx[0]], "return_pct": round((c[-1] / c[0] - 1) * 100, 1), "max_drawdown_pct": round(dd * 100, 1)}


def coin_context(b):
    """Moves over 1, 7 and 30 days, distance to the 200-day average, ATR as a share of price, RSI."""
    c = b["c"]
    p = ly.prepare(b)
    i = len(c) - 1

    def chg(n):
        return round((c[i] / c[i - n] - 1) * 100, 2) if i >= n else None
    s200 = p["s200"][i]
    return {"chg_1d": chg(1), "chg_7d": chg(7), "chg_30d": chg(30),
            "vs_sma200_pct": round((c[i] / s200 - 1) * 100, 1) if s200 else None,
            "atr_pct": round(p["atr"][i] / c[i] * 100, 2) if p["atr"][i] else None,
            "rsi": round(p["rsi"][i], 1) if p["rsi"][i] is not None else None}


def data_check(series, now):
    """Is every coin's last bar the last FINISHED crypto day (the day before, in UTC)? -> {"expected",
    "behind": {symbol: last date}, "yahoo_empty": [dates Yahoo listed without a close]} (behind empty = fine)."""
    expected = (now.date() - datetime.timedelta(days=1)) if hasattr(now, "date") else None
    behind, empty, filled = {}, set(), {}
    for s, b in sorted(series.items()):
        if not b.get("d"):
            continue
        if b.get("filled"):
            filled[s] = [d.isoformat() for d in b["filled"]]
        if expected and b["d"][-1] < expected:
            behind[s] = b["d"][-1].isoformat()
            empty.update(d.isoformat() for d in b.get("empty_after") or [])
    return {"expected": expected.isoformat() if expected else None, "behind": behind, "yahoo_empty": sorted(empty),
            "filled": filled}


def filled_note(chk, total):
    """Spanish note when a day Yahoo left empty was rebuilt from its 1-hour bars, or None."""
    f = (chk or {}).get("filled") or {}
    if not f:
        return None
    days = sorted({d for ds in f.values() for d in ds})
    who = "todas las criptomonedas" if len(f) >= total else "%d de %d criptomonedas" % (len(f), total)
    return ("Yahoo Finance publicó vacía la vela diaria del %s para %s; se reconstruyó con sus velas de 1 hora de ese "
            "día (apertura, máximo, mínimo y cierre de esas 24 horas; el volumen, ajustado con la proporción de los días "
            "anteriores: cálculo)." % (", ".join(days), who))


def data_note(chk, total):
    """Spanish warning for the page and the alerts, or None when the data is up to date."""
    if not chk or not chk.get("behind"):
        return None
    exp = chk["expected"]
    syms = sorted(chk["behind"])
    names = ", ".join(x.replace("-USD", "") for x in syms[:8]) + ("..." if len(syms) > 8 else "")
    last = min(chk["behind"].values())
    who = "todas las criptomonedas" if len(syms) >= total else "%d de %d criptomonedas (%s)" % (len(syms), total, names)
    if exp in (chk.get("yahoo_empty") or []):
        why = "Yahoo Finance publicó la vela del %s vacía, sin precio de cierre," % exp
    else:
        why = "Yahoo Finance todavía no publica la vela del %s" % exp
    return ("%s para %s. Las señales usan el último cierre completo (%s); el panel no inventa el dato que falta y se "
            "pondrá al día solo cuando Yahoo lo complete." % (why, who, last))


def build(get, now, risk_pct=0.5, max_open=3):
    ctx = ly.load_context(lambda s: get(s, "10y"))
    series, failed = {}, {}
    for s in ly.UNIVERSE["crypto"]:
        try:
            series[s] = get(s, "10y")
        except (ly.LYError, ly.scan.ScanError) as e:
            failed[s] = str(e)
    doc = ly.run_backtest(series, ctx, MAX_HOLD, ["crypto"])
    g = doc["classes"]["crypto"]
    cut = doc["out_of_sample_from"]
    strat = ly.run_strategy(series, ctx, g["weights"], g["thresholds"], cut, STOP_ATR, TARGET_ATR, MAX_HOLD, (max_open,))
    key = "max_open_%d" % max_open
    model = {"horizon": MAX_HOLD, "classes": {"crypto": {"weights": g["weights"], "thresholds": g["thresholds"],
                                                         "quintiles": g["quintiles"], "validated": g["validated"]}}}
    coins = []
    for s in sorted(series):
        try:
            r = ly.analyse_now(s, series[s], ctx, model)
        except ly.LYError as e:
            failed[s] = str(e)
            continue
        r["name"] = NAMES.get(s, s)
        r["context"] = coin_context(series[s])
        risk = r["plan"]["entry"] - r["plan"]["stop"]
        r["plan"]["risk_pct_of_price"] = round(risk / r["plan"]["entry"] * 100, 2)
        coins.append(r)
    coins.sort(key=lambda r: -(r.get("score") if r.get("score") is not None else -9))
    confirm = [r for r in coins if r["verdict"] == "CONFIRM"]
    for k, r in enumerate(confirm):
        r["slot"] = k < max_open
    btc = series.get("BTC-USD")
    last = max(r["date"] for r in coins) if coins else None
    s = strat[key]
    return {
        "created_at": now.strftime("%Y-%m-%d %H:%M UTC"), "data_through": last, "risk_pct": risk_pct,
        "max_open": max_open, "rules": strat["rules"], "validated": g["validated"],
        "score_ic_oos": g.get("score_ic_oos"), "out_of_sample_from": cut, "from": doc["from"],
        "weights": g["weights"], "quintiles": g["quintiles"],
        "strategy": {"oos": s["oos"], "in": s["in"], "uncapped_oos": strat["top_quintile"]["oos"],
                     "every_day_oos": strat["every_day"]["oos"],
                     "recent": [{k2: (str(v) if isinstance(v, datetime.date) else v) for k2, v in t.items()}
                                for t in sorted(s["trades"], key=lambda t: t["signal_date"])[-12:]]},
        "btc_hold_oos": buy_and_hold(btc, cut) if btc else None,
        "btc_trend": {"above_50": bool(ctx["btc"].c[-1] > (ctx["btc"].s50[-1] or 0)),
                      "price": round(ctx["btc"].c[-1], 2)},
        "coins": coins, "confirm": [r["symbol"] for r in confirm], "failed": failed,
        "data_check": data_check(series, now),
    }


# ---------------------------------------------------------------- html

MX_OFFSET = datetime.timedelta(hours=-6)        # Mexico City: UTC-6 all year (no daylight saving since 2022)


def mx_time(utc):
    """A UTC datetime, or the 'YYYY-MM-DD HH:MM UTC' text the pages store, in Mexico City time."""
    if isinstance(utc, str):
        try:
            utc = datetime.datetime.strptime(utc, "%Y-%m-%d %H:%M UTC")
        except ValueError:
            return utc
    return (utc.replace(tzinfo=None) + MX_OFFSET).strftime("%Y-%m-%d %H:%M") + " (hora de Ciudad de México)"


def e(x):
    return html.escape(str(x))


def money(x):
    if x is None:
        return "n/d"
    if x >= 1000:
        return "{:,.0f}".format(x)
    if x >= 1:
        return "{:,.2f}".format(x)
    return "{:.4f}".format(x)


def pct(x, sign=True):
    return "n/d" if x is None else (("%+.1f %%" if sign else "%.1f %%") % x)


def svg_curve(curve, w=640, h=160, cut=None):
    """Cumulative R over time as an inline SVG line."""
    if len(curve) < 2:
        return ""
    ds = [datetime.date.fromisoformat(str(d)) if not isinstance(d, datetime.date) else d for d, _ in curve]
    ys = [y for _, y in curve]
    x0, x1 = ds[0].toordinal(), ds[-1].toordinal()
    lo, hi = min(ys + [0]), max(ys + [0])
    span = (hi - lo) or 1
    pad = 8

    def X(d):
        return pad + (d.toordinal() - x0) / float(max(1, x1 - x0)) * (w - 2 * pad)

    def Y(v):
        return h - pad - (v - lo) / span * (h - 2 * pad)
    pts = " ".join("%.1f,%.1f" % (X(d), Y(v)) for d, v in zip(ds, ys))
    zero = Y(0)
    out = ['<svg viewBox="0 0 %d %d" class="curve" role="img" aria-label="Ganancia acumulada en R">' % (w, h),
           '<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" class="zero"/>' % (pad, zero, w - pad, zero),
           '<polyline points="%s" class="line"/>' % pts]
    out.append('<text x="%d" y="14" class="lbl">%+.1fR</text>' % (pad, hi))
    out.append('<text x="%d" y="%d" class="lbl">%s</text>' % (pad, h - 2, ds[0].isoformat()))
    out.append('<text x="%d" y="%d" class="lbl" text-anchor="end">%s: %+.1fR</text>' % (w - pad, h - 2,
                                                                                    ds[-1].isoformat(), ys[-1]))
    out.append("</svg>")
    return "".join(out)


VERDICT_ES = {"CONFIRM": ("CONFIRMAR", "ok"), "WAIT": ("ESPERAR", "wait"), "REJECT": ("RECHAZAR", "no")}
VOTE = {1: ("▲", "up"), -1: ("▼", "down"), 0: ("•", "flat"), None: ("n/d", "na")}

CSS = """
.tdash{--bg:#f7f7f5;--card:#fff;--ink:#1c1c1a;--mute:#6b6b66;--line:#e4e4df;--ok:#137a3e;--okbg:#e3f4ea;
--wait:#8a6100;--waitbg:#fbf1d9;--no:#b42318;--nobg:#fbe5e2;--acc:#2f5bd3;
font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;color:var(--ink);
background:var(--bg);padding:16px;max-width:1100px;margin:0 auto;box-sizing:border-box}
@media (prefers-color-scheme:dark){.tdash{--bg:#151513;--card:#1f1f1c;--ink:#ecece8;--mute:#a3a39c;--line:#33332f;
--ok:#5fd08a;--okbg:#173524;--wait:#e8c15c;--waitbg:#3a2f12;--no:#ff8a7a;--nobg:#3e1c18;--acc:#8fb0ff}}
.tdash *{box-sizing:border-box}.tdash h1{font-size:22px;margin:0 0 4px}.tdash h2{font-size:17px;margin:24px 0 8px}
.tdash .sub{color:var(--mute);font-size:13px}.tdash .card{background:var(--card);border:1px solid var(--line);
border-radius:10px;padding:14px;margin:10px 0}.tdash .grid{display:grid;gap:10px;
grid-template-columns:repeat(auto-fit,minmax(160px,1fr))}.tdash .kpi b{display:block;font-size:20px}
.tdash .kpi span{color:var(--mute);font-size:12px}.tdash .badge{display:inline-block;padding:2px 8px;
border-radius:999px;font-size:12px;font-weight:700;letter-spacing:.02em}.tdash .ok{color:var(--ok);background:var(--okbg)}
.tdash .wait{color:var(--wait);background:var(--waitbg)}.tdash .no{color:var(--no);background:var(--nobg)}
.tdash .tbl{width:100%;overflow-x:auto}.tdash table{border-collapse:collapse;width:100%;font-size:13px}
.tdash th,.tdash td{text-align:left;padding:7px 6px;border-bottom:1px solid var(--line);white-space:nowrap}
.tdash th{color:var(--mute);font-weight:600}.tdash td.num{text-align:right;font-variant-numeric:tabular-nums}
.tdash .up{color:var(--ok)}.tdash .down{color:var(--no)}.tdash .flat,.tdash .na{color:var(--mute)}
.tdash details{background:var(--card);border:1px solid var(--line);border-radius:10px;margin:8px 0;padding:10px 14px}
.tdash summary{cursor:pointer;font-weight:600}.tdash .curve{width:100%;height:auto;display:block}
.tdash .curve .line{fill:none;stroke:var(--acc);stroke-width:2}.tdash .curve .zero{stroke:var(--line);stroke-width:1}
.tdash .curve .lbl{fill:var(--mute);font-size:11px}.tdash .warn{border-left:4px solid var(--wait)}
.tdash ul{margin:6px 0;padding-left:20px}.tdash .calc input{width:120px;padding:4px;border:1px solid var(--line);
border-radius:6px;background:var(--bg);color:var(--ink)}
"""


def chart_links(sym):
    """Links to a live chart (TradingView, in Spanish) and Yahoo for a Yahoo symbol: BTC-USD, AAPL,
    BRK.B or NAFTRAC.MX. They open in a new tab: the Xatue iframe needs sandbox="allow-popups
    allow-popups-to-escape-sandbox" for that (no scripts are allowed either way)."""
    import urllib.parse
    s = sym.upper()
    if s.endswith(".MX"):
        tv = "BMV:" + s[:-3]
    elif s.endswith("-USD"):
        tv = s[:-4] + "USD"                          # BTC-USD -> BTCUSD
    else:
        tv = s
    yahoo = s.replace(".", "-") if not s.endswith(".MX") else s
    q = urllib.parse.quote
    return ("<a href='https://es.tradingview.com/chart/?symbol=%s' target='_blank' rel='noopener noreferrer'>"
            "📈 Gráfico</a> · <a href='https://finance.yahoo.com/quote/%s/chart' target='_blank' "
            "rel='noopener noreferrer'>Yahoo</a>" % (q(tv, safe=":"), q(yahoo, safe="")))


def coin_row(r, risk_pct):
    v, cls = VERDICT_ES[r["verdict"]]
    m = r.get("measured") or {}
    p = r["plan"]
    pu = "n/d"
    if m.get("p_up") is not None:
        c = m.get("p_up_ci95") or (None, None)
        pu = "%.0f %%" % (100 * m["p_up"]) + (" [%.0f-%.0f]" % (100 * c[0], 100 * c[1]) if c[0] is not None else "")
    slot = ""
    if r["verdict"] == "CONFIRM":
        slot = " (dentro del límite)" if r.get("slot") else " (fuera del límite de posiciones)"
    return ("<tr><td><b>%s</b><br><span class='sub'>%s · %s</span></td>"
            "<td><span class='badge %s'>%s</span>%s</td>"
            "<td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td>"
            "<td class='num'>%s</td><td class='num'>%s</td><td class='num'>%s</td><td class='num'>%d▲ %d▼</td></tr>"
            % (e(r["name"]), e(r["symbol"]), chart_links(r["symbol"]), cls, v, e(slot),
               "%+.2f" % r["score"] if r.get("score") is not None else "n/d",
               r.get("quintile") or "n/d", pu, pct(m.get("mean_return")),
               money(p["entry"]), money(p["stop"]), money(p["target"]), r["bullish"], r["bearish"]))


def coin_detail(r, weights, risk_pct):
    c = r["context"]
    p = r["plan"]
    rows = []
    for k in ly.LAYERS:
        sym, cl = VOTE[r["layers"].get(k)]
        w = weights.get(k) or 0
        rows.append("<tr><td>%s</td><td class='%s'>%s</td><td class='num'>%s</td></tr>"
                    % (e(LAYER_ES[k]), cl, sym, ("%+.3f" % w) if w else "sin peso"))
    risk = p["entry"] - p["stop"]
    ex = []
    for cap in (1000, 10000):
        units = cap * risk_pct / 100.0 / risk if risk > 0 else 0
        ex.append("con %s USD: arriesgar %s USD = %s unidades (%s USD invertidos)"
                  % ("{:,}".format(cap), money(cap * risk_pct / 100.0), "{:.6g}".format(units), money(units * p["entry"])))
    return ("<details><summary>%s (%s): %s</summary>"
            "<div class='grid' style='margin-top:8px'>"
            "<div class='kpi'><b>%s</b><span>cierre %s</span></div>"
            "<div class='kpi'><b>%s / %s / %s</b><span>1 día / 7 días / 30 días</span></div>"
            "<div class='kpi'><b>%s</b><span>vs media de 200 días</span></div>"
            "<div class='kpi'><b>%s</b><span>volatilidad diaria (ATR)</span></div>"
            "<div class='kpi'><b>%s</b><span>RSI 14</span></div></div>"
            "<p>%s</p>"
            "<p><b>Plan:</b> entrada %s, stop %s (-%s %%), objetivo %s, ratio 1:2, salida a los %d días si no toca "
            "ninguno.<br><b>Tamaño con riesgo %.2f %% de tu capital:</b> %s; %s.</p>"
            "<div class='tbl'><table><tr><th>Capa</th><th>Voto</th><th>Peso aprendido</th></tr>%s</table></div>"
            "<p class='sub'>%s</p></details>"
            % (e(r["name"]), e(r["symbol"]), VERDICT_ES[r["verdict"]][0], money(r["close"]), e(r["date"]),
               pct(c["chg_1d"]), pct(c["chg_7d"]), pct(c["chg_30d"]), pct(c["vs_sma200_pct"]), pct(c["atr_pct"], False),
               c["rsi"] if c["rsi"] is not None else "n/d", chart_links(r["symbol"]), money(p["entry"]), money(p["stop"]),
               p["risk_pct_of_price"], money(p["target"]), MAX_HOLD, risk_pct, ex[0], ex[1], "".join(rows),
               e(r["why"])))


def render(d):
    s, ins = d["strategy"]["oos"], d["strategy"]["in"]
    unc, every = d["strategy"]["uncapped_oos"], d["strategy"]["every_day_oos"]
    bh = d.get("btc_hold_oos") or {}
    n_conf = len(d["confirm"])
    risk = d["risk_pct"]
    head = ("Hoy hay <b>%d señal%s CONFIRMAR</b>%s." % (n_conf, "" if n_conf == 1 else "es",
                                                       " (se toman como máximo %d a la vez, las de mayor puntuación)"
                                                       % d["max_open"] if n_conf > d["max_open"] else "")
            if n_conf else "Hoy <b>no hay ninguna señal CONFIRMAR</b>. No operar también es una decisión.")
    wci = s.get("win_ci95") or (0, 0)
    rci = s.get("avg_R_ci95") or (0, 0)
    years = max(0.5, (datetime.date.fromisoformat(str(d["data_through"])) -
                      datetime.date.fromisoformat(str(d["out_of_sample_from"]))).days / 365.25)
    recent = "".join("<tr><td>%s</td><td>%s</td><td>%s</td><td class='num'>%s</td><td class='num %s'>%+.2fR</td></tr>"
                     % (e(t["sym"]), e(t["signal_date"]), e(t["exit_date"]),
                        {"target": "objetivo", "stop": "stop", "time": "10 días"}[t["outcome"]],
                        "up" if t["R"] > 0 else "down", t["R"]) for t in reversed(d["strategy"]["recent"]))
    out = ["<div class='tdash'><style>%s</style>" % CSS,
           "<p class='sub'><b>Panel cripto</b> · <a href='acciones.html'>Acciones: compras de directivos</a> · <a href='base.html'>Capa base</a> · <a href='dividendos.html'>Dividendos</a> · <a href='fondos.html'>Fondos</a> · <a href='resumen.html'>Resumen para decidir</a> · <a href='glosario.html'>Glosario</a></p>",
           "<h1>Panel cripto: capas y señales</h1>",
           "<div class='sub'>Generado %s · datos hasta %s (la vela diaria cierra a las 18:00 de Ciudad de México; "
           "las señales cambian una vez al día, las demás actualizaciones refrescan precios) · 14 criptomonedas · velas "
           "diarias de Yahoo Finance</div>"
           % (e(mx_time(d["created_at"])), e(d["data_through"])),
           ("<div class='card warn'><b>Datos atrasados.</b> %s</div>" % e(data_note(d.get("data_check"), len(d["coins"])))
            if data_note(d.get("data_check"), len(d["coins"])) else ""),
           ("<div class='card'><b>Dato reconstruido.</b> %s</div>" % e(filled_note(d.get("data_check"), len(d["coins"])))
            if filled_note(d.get("data_check"), len(d["coins"])) else ""),
           "<div class='card'>%s Bitcoin está %s de su media de 50 días (%s USD).</div>"
           % (head, "por encima" if d["btc_trend"]["above_50"] else "por debajo", money(d["btc_trend"]["price"])),
           "<h2>Señales de hoy</h2><div class='card tbl'><table><tr><th>Activo</th><th>Veredicto</th><th>Puntuación</th>"
           "<th>Quintil</th><th>Subió en 10 días*</th><th>Media 10 días*</th><th>Entrada</th><th>Stop</th>"
           "<th>Objetivo</th><th>Capas</th></tr>%s</table>"
           "<p class='sub'>* En el periodo de validación (desde %s), con esa misma puntuación (quintil). Entre corchetes, "
           "el margen de error al 95 %%. CONFIRMAR = quintil 5 (el 20 %% más alto); RECHAZAR = quintil 1.</p></div>"
           % ("".join(coin_row(r, risk) for r in d["coins"]), e(d["out_of_sample_from"])),
           "<h2>Detalle por activo</h2>",
           "".join(coin_detail(r, d["weights"], risk) for r in d["coins"]),
           "<h2>¿Funciona esta estrategia? Resultado en el periodo de validación</h2>",
           "<div class='card'><p>Regla probada: entrar en la apertura siguiente cuando la puntuación está en el quintil 5; "
           "stop a %.1f ATR, objetivo a %.1f ATR (1:2), salida a los %d días; como máximo <b>%d posiciones a la vez</b>. "
           "Los pesos se aprendieron solo con datos anteriores a %s; todo lo de abajo es posterior.</p>"
           % (STOP_ATR, TARGET_ATR, MAX_HOLD, d["max_open"], e(d["out_of_sample_from"])),
           "<div class='grid'>"
           "<div class='kpi'><b>%d</b><span>operaciones (~%.0f al año)</span></div>"
           "<div class='kpi'><b>%.0f %%</b><span>ganadoras [%.0f-%.0f %%]</span></div>"
           "<div class='kpi'><b>%+.2fR</b><span>media por operación [%+.2f a %+.2f]</span></div>"
           "<div class='kpi'><b>%s</b><span>factor de beneficio (ganado / perdido)</span></div>"
           "<div class='kpi'><b>%+.1fR</b><span>peor racha (caída máxima)</span></div>"
           "<div class='kpi'><b>%+.1fR</b><span>total; con %.2f %% por operación ≈ %+.0f %%</span></div></div>"
           % (s["n"], s["n"] / years, 100 * s["win"], 100 * wci[0], 100 * wci[1], s["avg_R"], rci[0], rci[1],
              s.get("profit_factor"), s["max_drawdown_R"], s["total_R"], risk, s["total_R"] * risk),
           svg_curve(s.get("curve") or []),
           "<p class='sub'>Línea: ganancia acumulada en R (1R = lo que arriesgas por operación). Con %.2f %% de riesgo por "
           "operación, la peor racha habría sido de unos %.0f %% del capital.</p></div>"
           % (risk, s["max_drawdown_R"] * risk),
           "<div class='card'><b>Para comparar, en el mismo periodo:</b><ul>"
           "<li>Sin límite de posiciones: %d operaciones, media %+.2fR, pero peor racha <b>%+.1fR</b>: las cripto se "
           "mueven juntas y las pérdidas llegan a la vez. Por eso el límite.</li>"
           "<li>Las mismas salidas entrando <i>cualquier</i> día (sin puntuación): media %+.2fR. Lo que aporta la "
           "puntuación es la diferencia.</li>"
           "<li>Comprar bitcoin y mantener desde %s: %s, con una caída máxima de %s.</li></ul>"
           "<p class='sub'>En el periodo de aprendizaje la misma regla dio %d operaciones, %.0f %% ganadoras, media "
           "%+.2fR. Que en validación dé menos es lo normal.</p></div>"
           % (unc["n"], unc["avg_R"], unc["max_drawdown_R"], every["avg_R"], e(bh.get("from", "")),
              pct(bh.get("return_pct")), pct(bh.get("max_drawdown_pct")), ins["n"], 100 * ins["win"], ins["avg_R"]),
           "<h2>Últimas operaciones de la regla (validación)</h2><div class='card tbl'><table><tr><th>Activo</th>"
           "<th>Señal</th><th>Salida</th><th>Por</th><th>Resultado</th></tr>%s</table></div>" % recent,
           "<h2>Antes de entrar: lista de comprobación</h2><div class='card'><ul>"
           "<li>¿El veredicto es CONFIRMAR y está <i>dentro del límite</i> de %d posiciones? Si ya tienes %d abiertas, no entres.</li>"
           "<li>¿El precio actual sigue cerca de la entrada? Si ya subió más de la mitad del camino al objetivo, el ratio ya no es 1:2.</li>"
           "<li>Coloca el stop y el objetivo <b>al entrar</b>, no después. Sal a los %d días si no tocó ninguno.</li>"
           "<li>Tamaño: arriesga como máximo %.2f %% de tu capital (la fórmula está en cada activo).</li>"
           "<li>Revisa noticias del activo (hackeos, regulación, listados). El panel no las ve.</li>"
           "<li>Prueba primero en simulado o con importes pequeños. Ganar aquí significa ganar en el conjunto, "
           "perdiendo más de la mitad de las veces.</li></ul></div>"
           % (d["max_open"], d["max_open"], MAX_HOLD, risk),
           "<div class='card warn'><b>Límites honestos.</b> Resultados medidos en el pasado con datos gratuitos y no "
           "oficiales; las 14 monedas son las que siguen existiendo hoy (eso favorece al pasado). La ventaja medida es "
           "pequeña y su margen de error roza el cero: puede desaparecer. Una racha de varias pérdidas seguidas es "
           "normal. No es asesoría financiera.</div>",
           "<p class='sub'>Puntuación validada: %s (correlación con el movimiento siguiente %+.3f, t %.1f). Desde %s. "
           "Herramienta: day-trader-skill / trader-timemachine.</p></div>"
           % ("sí" if d["validated"] else "NO", (d.get("score_ic_oos") or {}).get("ic") or 0,
              (d.get("score_ic_oos") or {}).get("t") or 0, e(d["from"]))]
    return "\n".join(out)


def page(body):
    """The full page. noindex keeps it out of search engines; the refresh reloads an open tab every
    hour so a page left open picks up the 4-hourly updates."""
    return ux.finish("<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' "
                     "content='width=device-width,initial-scale=1'><meta name='robots' content='noindex,nofollow'>"
                     "<meta http-equiv='refresh' content='3600'><title>Panel cripto</title></head>"
                     "<body style='margin:0'>%s</body></html>" % body)


def write_site(folder, body, data):
    """A static site for GitHub Pages: index.html, dashboard.json, robots.txt (no search engines)
    and .nojekyll (serve the files as they are)."""
    os.makedirs(folder, exist_ok=True)
    files = {"index.html": page(body), "dashboard.json": json.dumps(data, indent=1, default=str, ensure_ascii=False),
             "robots.txt": "User-agent: *\nDisallow: /", ".nojekyll": ""}
    for name, text in files.items():
        with open(os.path.join(folder, name), "w", encoding="utf-8") as fh:
            fh.write(text + ("\n" if text else ""))
    return sorted(files)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Crypto dashboard (trader-timemachine): HTML + JSON.")
    ap.add_argument("--out", default="trader/dashboard.html")
    ap.add_argument("--json-out", default="trader/dashboard.json")
    ap.add_argument("--fragment", default="trader/dashboard-fragment.html",
                    help="the same page without <html>/<head>, to paste inside another page")
    ap.add_argument("--site", metavar="DIR", help="also write a static site (index.html, dashboard.json, "
                                                  "robots.txt) for GitHub Pages")
    ap.add_argument("--risk", type=float, default=0.5, help="percent of capital risked per trade (0.5)")
    ap.add_argument("--max-open", type=int, default=3)
    ap.add_argument("--cache", default=ly.CACHE)
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--offline", metavar="DIR")
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    now = ly.scan.parse_now(a.now)
    get = ly._getter(a, now)
    try:
        d = build(get, now, a.risk, a.max_open)
    except (ly.LYError, ly.scan.ScanError) as ex:
        print("dashboard.py: %s" % ex, file=sys.stderr)
        return 1
    body = render(d)
    for path, text in ((a.out, page(body)), (a.fragment, body),
                       (a.json_out, json.dumps(d, indent=1, default=str, ensure_ascii=False))):
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    if a.site:
        write_site(a.site, body, d)
    print("Wrote %s, %s and %s. Signals today: %s." % (a.out, a.fragment, a.json_out,
                                                         ", ".join(d["confirm"]) or "none"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
