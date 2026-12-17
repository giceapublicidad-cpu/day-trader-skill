#!/usr/bin/env python3
"""The dividend page (dividendos.html): the Mexican dividend rule followed live, on paper.

    python3 dividend_panel.py --site trader/site       # writes dividendos.html and dividendos.json

The rule (dividends.py): buy a large BMV payer at the close of the last day with the right to a
regular dividend of at least 2 % of the price, sell 7 calendar days later (20 days is followed too,
for comparison). Two parts, rebuilt once a day (the page is redrawn on every run):

- a seasonal calendar: Mexican companies pay in about the same weeks every year, so each company's
  ex-dates of the last 3 years, moved to the coming year, give a window to watch; the exact date is
  in the company's notice (aviso de derechos) at the BMV. Yahoo has no announced dates.
- a paper ledger that starts on the first run and never fills the past: when Yahoo shows a new
  qualifying ex-date, the trade is recorded at the close before it (the dividend was public by then)
  and closed at the first close 7 and 20 days later, after commissions and taxes, against NAFTRAC
  and CETES over the same days.

dividendos.json keeps the ledger; the panel workflow restores it from the published branch.
Written for an iframe with sandbox="": no JavaScript. Not financial or tax advice.
"""

import argparse
import datetime
import importlib.util
import json
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("dp_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dv = _load("dividends")
db = _load("dashboard")
ly = dv.ly
scan = dv.scan

HOLD = 7                  # the rule's holding time, calendar days
ALSO = 20                 # followed as well, to compare
HOLDS = (HOLD, ALSO)
YEARS_BACK = 3            # ex-dates of the last 3 years make the seasonal window
HORIZON = 75              # days ahead shown in the calendar
HEADS_UP = 21             # days before a window opens: the Telegram heads-up
BACKTEST = {"yearly_pct": 11.2, "cetes_pct": 8.0, "worst_year_pct": 7.4, "worst_trade_pct": -7.9,
            "per_trade_pct": 1.23, "period": "2017-2025"}       # dividends.py, 7 days, 4 parts of the capital
MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


def fecha(d):
    if isinstance(d, str):
        d = datetime.date.fromisoformat(d)
    return "%d %s %d" % (d.day, MONTHS[d.month - 1], d.year)


def regular(divs):
    """{ex: amount} without extraordinary payments (dividends.py's rule)."""
    if not divs:
        return {}
    med = statistics.median(divs.values())
    return {d: a for d, a in divs.items() if a <= dv.SPECIAL * med}


def _shift(d, year):
    return datetime.date(year, d.month, min(d.day, 28))


def seasonal(sym, px, divs, today):
    """Windows in which this company usually goes ex-dividend, from its last YEARS_BACK years:
    [{"symbol", "from", "to", "past", "usual", "price", "yield_pct"}], nearest first."""
    u = dv.usual_payment(regular(divs), today)
    if not u or not px:
        return []
    price = px[-1][1]
    reg = regular(divs)
    past = sorted(d for d in reg if 0 < (today - d).days <= YEARS_BACK * 365 + 30)
    proj = []
    for d in past:
        for y in (today.year, today.year + 1):
            p = _shift(d, y)
            if -3 <= (p - today).days <= HORIZON + 15:
                proj.append((p, d))
    proj.sort()
    groups = []
    for p, d in proj:
        if groups and (p - groups[-1][-1][0]).days <= 20:
            groups[-1].append((p, d))
        else:
            groups.append([(p, d)])
    out = []
    for g in groups:
        start, end = g[0][0] - datetime.timedelta(days=5), g[-1][0] + datetime.timedelta(days=5)
        if (start - today).days > HORIZON or end < today:
            continue
        # already paid this season: an ex-date in the last 40 days near the window
        if any(0 <= (today - d).days <= 40 and abs((_shift(d, start.year) - g[0][0]).days) <= 30 for d in reg):
            continue
        out.append({"symbol": sym, "from": start.isoformat(), "to": end.isoformat(),
                    "past": sorted({d.isoformat() for _, d in g}), "usual": u["usual"], "price": price,
                    "yield_pct": 100 * u["usual"] / price, "per_year": u["per_year"]})
    return out


def _close_before(px, d):
    k = dv._at_or_after(px, d)
    k = len(px) if k is None else k
    return px[k - 1] if k > 0 else None


def _close_on_or_after(px, d):
    k = dv._at_or_after(px, d)
    return px[k] if k is not None else None


def _stocks(data):
    return [s for s in sorted(data) if dv.market(s) == "MX" and s not in dv.INDEX.values()]


def cetes_over(days, rate_pct):
    return 100 * ((1 + rate_pct / 100.0) ** (days / 365.0) - 1)


def update_ledger(led, data, today, cetes_pct):
    """Add the qualifying ex-dates since the ledger started and close the holds that are due."""
    since = datetime.date.fromisoformat(led["since"])
    trades = {t["id"]: t for t in led["trades"]}
    idx = data.get(dv.INDEX["MX"], ([], {}, None))[0]
    for sym in _stocks(data):
        px, divs, _ = data[sym]
        if not px:
            continue
        reg = regular(divs)
        for ex, amount in sorted(divs.items()):
            tid = "%s:%s" % (sym, ex.isoformat())
            if ex < since or tid in trades or ex not in reg:
                continue
            before = _close_before(px, ex)
            if not before:
                continue
            y = 100 * amount / before[1]
            if y < dv.RULE_MIN_YIELD:
                continue
            trades[tid] = {"id": tid, "symbol": sym, "ex": ex.isoformat(), "dividend": amount, "yield_pct": y,
                           "buy_date": before[0].isoformat(), "buy": before[1], "closed": {}}
        for t in trades.values():
            if t["symbol"] != sym:
                continue
            for h in HOLDS:
                key = str(h)
                if key in t["closed"]:
                    continue
                buy_d = datetime.date.fromisoformat(t["buy_date"])
                sell = _close_on_or_after(px, buy_d + datetime.timedelta(days=h))
                if not sell or sell[0] > today:
                    continue
                gain = sell[1] - t["buy"]
                net = (t["dividend"] * (1 - dv.TAX_DIV["MX"]) + gain * (1 - dv.TAX_GAIN)
                       - (t["buy"] + sell[1]) * dv.COMMISSION) / t["buy"]
                i0, i1 = _close_on_or_after(idx, buy_d), _close_on_or_after(idx, sell[0])
                naftrac = 100 * (i1[1] / i0[1] - 1) if i0 and i1 and i0[0] == buy_d else None
                t["closed"][key] = {"sell_date": sell[0].isoformat(), "sell": sell[1], "net_pct": 100 * net,
                                    "naftrac_pct": naftrac, "cetes_pct": cetes_over((sell[0] - buy_d).days, cetes_pct)}
    led["trades"] = sorted(trades.values(), key=lambda t: (t["buy_date"], t["symbol"]))
    return led


def totals(led, hold):
    done = [t["closed"][str(hold)] for t in led["trades"] if str(hold) in t["closed"]]
    if not done:
        return None
    g = 1.0
    for c in done:
        g *= 1 + c["net_pct"] / 100
    return {"trades": len(done), "mean_pct": sum(c["net_pct"] for c in done) / len(done),
            "wins": sum(1 for c in done if c["net_pct"] > 0), "compound_pct": 100 * (g - 1),
            "over_cetes_pct": sum(c["net_pct"] - c["cetes_pct"] for c in done) / len(done)}


def build(data, prev, today, cetes_pct=dv.CETES):
    led = {"since": today.isoformat(), "trades": []}
    if prev and prev.get("ledger", {}).get("since"):
        led = prev["ledger"]
    led = update_ledger(led, data, today, cetes_pct)
    cal = []
    for sym in _stocks(data):
        px, divs, _ = data[sym]
        cal += seasonal(sym, px, divs, today)
    cal.sort(key=lambda w: (w["from"], -w["yield_pct"]))
    return {"built_day": today.isoformat(), "calendar": cal, "ledger": led, "hold": HOLD, "also": ALSO,
            "min_yield": dv.RULE_MIN_YIELD, "cetes_pct": cetes_pct, "backtest": BACKTEST,
            "totals": {str(h): totals(led, h) for h in HOLDS}}


# ------------------------------------------------------------------ page (Spanish: the user reads it)

def _name(sym):
    return sym.replace(".MX", "")


def render(doc, now):
    e = db.e
    today = datetime.date.fromisoformat(doc["built_day"])
    bt = doc["backtest"]
    cal_rows = []
    for w in doc["calendar"]:
        start = datetime.date.fromisoformat(w["from"])
        days = (start - today).days
        ok = w["yield_pct"] >= doc["min_yield"]
        cal_rows.append(
            "<tr><td><b>%s</b><br><span class='sub'>%s</span></td><td>%s a %s<br><span class='sub'>%s</span></td>"
            "<td class='sub'>%s</td><td class='num'>%.2f<br><span class='sub'>%.1f %% del precio</span></td><td>%s</td></tr>"
            % (e(_name(w["symbol"])), db.chart_links(w["symbol"]), e(fecha(w["from"])), e(fecha(w["to"])),
               "ya abierta" if days <= 0 else "en %d días" % days, e(", ".join(fecha(p) for p in w["past"])),
               w["usual"], w["yield_pct"],
               "<span class='badge ok'>ENTRA</span>" if ok else "<span class='badge wait'>menor a %.0f %%</span>"
               % doc["min_yield"]))
    led = doc["ledger"]
    led_rows = []
    for t in reversed(led["trades"]):
        cells = []
        for h in (doc["hold"], doc["also"]):
            c = t["closed"].get(str(h))
            if c:
                cells.append("<td class='num %s'>%+.2f %%<br><span class='sub'>NAFTRAC %s · CETES %.2f %%</span></td>"
                             % ("up" if c["net_pct"] > c["cetes_pct"] else "down", c["net_pct"],
                                "-" if c["naftrac_pct"] is None else "%+.1f %%" % c["naftrac_pct"], c["cetes_pct"]))
            else:
                due = datetime.date.fromisoformat(t["buy_date"]) + datetime.timedelta(days=h)
                cells.append("<td><span class='badge wait'>ABIERTA</span><br><span class='sub'>cierra ~%s</span></td>"
                             % e(fecha(due)))
        led_rows.append("<tr><td><b>%s</b><br><span class='sub'>%s</span></td><td>%s<br><span class='sub'>dividendo %.2f "
                        "(%.1f %%)</span></td><td>%s<br><span class='sub'>%.2f</span></td>%s</tr>"
                        % (e(_name(t["symbol"])), db.chart_links(t["symbol"]), e(fecha(t["ex"])), t["dividend"],
                           t["yield_pct"], e(fecha(t["buy_date"])), t["buy"], "".join(cells)))
    tot = doc["totals"].get(str(doc["hold"]))
    if tot:
        summary = ("%d operaciones cerradas a %d días: %+.2f %% en promedio cada una, %d ganadoras, "
                   "%+.2f puntos sobre CETES por operación." % (tot["trades"], doc["hold"], tot["mean_pct"],
                                                               tot["wins"], tot["over_cetes_pct"]))
    else:
        summary = "Todavía no hay operaciones cerradas."
    body = [
        "<div class='tdash'><style>%s.tdash td:first-child{white-space:normal;min-width:110px}</style>" % db.CSS,
        "<p class='sub'><a href='index.html'>Panel cripto</a> · <a href='acciones.html'>Acciones: compras de directivos</a>"
        " · <a href='base.html'>Capa base</a> · <b>Dividendos</b> · <a href='fondos.html'>Fondos</a> · <a href='resumen.html'>Resumen para decidir</a> · <a href='glosario.html'>Glosario</a></p>",
        "<h1>Dividendos en México: calendario y registro en papel</h1>",
        "<div class='sub'>Actualizado %s · cierres hasta %s · se revisa una vez al día</div>"
        % (e(db.mx_time(now)), e(fecha(today - datetime.timedelta(days=1)))),
        "<div class='card'><b>La regla.</b> Comprar al cierre del último día con derecho a un dividendo ordinario de "
        "%.0f %% del precio o más (el día hábil antes de la fecha ex) y vender %d días después. En 10 años de prueba "
        "(%s), con el capital en 4 partes y el resto en CETES: <b>%.1f %% al año</b> contra %.1f %% de CETES; peor año "
        "%+.1f %%, peor operación %.1f %%. Ya descuenta comisión de 0.25 %% + IVA por operación, 10 %% de ISR al dividendo "
        "y 10 %% a la ganancia. También se sigue a %d días para comparar.</div>"
        % (doc["min_yield"], doc["hold"], e(bt["period"]), bt["yearly_pct"], bt["cetes_pct"], bt["worst_year_pct"],
           bt["worst_trade_pct"], doc["also"]),
        "<h2>Próximas ventanas (estimadas)</h2>",
        "<p class='sub'>Cuándo suele separar su dividendo cada emisora, según sus fechas ex de los últimos %d años. "
        "Es una estimación: la fecha exacta sale en su aviso de derechos (BMV o tu casa de bolsa). Recibes un aviso por "
        "Telegram %d días antes de cada ventana que ENTRA.</p>" % (YEARS_BACK, HEADS_UP),
        "<div class='card tbl'><table><tr><th>Emisora</th><th>Ventana</th><th>Fechas ex anteriores</th>"
        "<th>Dividendo habitual</th><th></th></tr>%s</table></div>"
        % ("".join(cal_rows) or "<tr><td colspan='5' class='sub'>Ninguna en los próximos %d días.</td></tr>" % HORIZON),
        "<h2>Registro en papel</h2>",
        "<p>%s</p><p class='sub'>Empezó el %s y solo cuenta dividendos desde entonces (no rellena el pasado). Cada "
        "operación se anota cuando la fecha ex aparece en los datos, al cierre del día anterior, y se cierra al primer "
        "cierre %d y %d días después. Verde: le ganó a CETES en los mismos días.</p>"
        % (e(summary), e(fecha(led["since"])), doc["hold"], doc["also"]),
        "<div class='card tbl'><table><tr><th>Emisora</th><th>Fecha ex</th><th>Compra (cierre)</th><th>%d días</th>"
        "<th>%d días</th></tr>%s</table></div>"
        % (doc["hold"], doc["also"], "".join(led_rows) or "<tr><td colspan='5' class='sub'>Sin operaciones todavía: "
           "la mayoría de los dividendos grandes en México se pagan de marzo a junio.</td></tr>"),
        "<p class='sub'>Investigación en papel con datos gratuitos de Yahoo Finanzas. No es asesoría financiera ni "
        "fiscal. Sin diferencial de compra-venta.</p></div>",
    ]
    return "\n".join(body)


def page(body):
    return db.ux.finish("<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' "
            "content='width=device-width,initial-scale=1'><meta name='robots' content='noindex,nofollow'>"
            "<meta http-equiv='refresh' content='3600'><title>Dividendos</title></head>"
            "<body style='margin:0'>%s</body></html>" % body)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Dividend page (dividendos.html).")
    ap.add_argument("--site", default="trader/site")
    ap.add_argument("--cache", default=ly.CACHE)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    now = scan.parse_now(a.now)
    today = now.date()
    jpath, hpath = os.path.join(a.site, "dividendos.json"), os.path.join(a.site, "dividendos.html")
    prev = None
    if os.path.exists(jpath):
        try:
            with open(jpath, encoding="utf-8") as fh:
                prev = json.load(fh)
        except (OSError, ValueError):
            prev = None
    os.makedirs(a.site, exist_ok=True)
    if prev and prev.get("built_day") == today.isoformat() and not a.force:
        with open(hpath, "w", encoding="utf-8") as fh:
            fh.write(page(render(prev, now)))
        print("dividendos.html redrawn from dividendos.json (%s)." % today, file=sys.stderr)
        return 0
    cetes = dv.CETES
    try:
        with open(os.path.join(a.site, "base.json"), encoding="utf-8") as fh:
            cetes = float(json.load(fh)["now"]["cetes_rate_pct"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    data = {}
    for sym in dv.MX + [dv.INDEX["MX"]]:
        try:
            data[sym] = dv.parse(dv.load(sym, a.cache, today))
        except (dv.DVError, scan.ScanError, ly.LYError) as ex:
            print("  %s: %s" % (sym, ex), file=sys.stderr)
    if len(data) < len(dv.MX) // 2:
        print("dividend_panel.py: too little data (%d symbols); the previous page stays." % len(data), file=sys.stderr)
        return 0
    doc = build(data, prev, today, cetes)
    with open(jpath, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, default=str)
    with open(hpath, "w", encoding="utf-8") as fh:
        fh.write(page(render(doc, now)))
    print("dividendos.html written: %d windows ahead, %d paper trades." % (len(doc["calendar"]), len(doc["ledger"]["trades"])),
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
