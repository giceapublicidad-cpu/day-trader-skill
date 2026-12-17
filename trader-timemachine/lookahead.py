#!/usr/bin/env python3
"""Look-ahead check: does any rule on the panel use data it could not have had on the day it decided?

The test is empirical (the idea of freqtrade's lookahead analysis, reimplemented): run the same code again with
the data CUT at an earlier date, and compare what it decided up to that date. If the full data and the cut data
give a different answer for a day before the cut, the rule looked at the future. Checks:

  crypto_layers   the 17 layers of each coin on sampled days, with every price after that day deleted
                  (the coin's and the context's: S&P 500, dollar index, 10-year yield, VIX, bitcoin)
  crypto_model    the learned weights and quintile thresholds, with every row from the out-of-sample
                  period deleted (they must come from the first two thirds only)
  crypto_trades   the strategy's trades (max 3 open), re-run on data cut at several dates: every trade
                  signalled at least 15 days before the cut must be identical
  base_layer      the trend and dual-momentum decision at the close of a month with every price, against the
                  "next month" decision of baselayer.study run on prices cut at that month
  risk_parity     the risk-parity mix for the month after a cut, with every month and with the data cut
  insider_entry   every purchase in the live log enters after the day it was filed (next open)

    python3 lookahead.py --site trader/site       # writes lookahead.json (once a month; --force to redo)

Standard library only. A difference is reported with the day and the values; nothing is corrected silently.
"""

import argparse
import datetime
import importlib.util
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("la_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ly = _load("layers")
bl = _load("baselayer")
db = _load("dashboard")
rpm = _load("riskparity")
cf = _load("confidence")
SAMPLES = 12            # days per coin for crypto_layers
CUTS = 4                # cut dates per check
GAP_DAYS = 15           # crypto_trades: a trade must be signalled this long before the cut to be compared
NAMES = {"crypto_layers": "Cripto: las 17 capas de cada moneda",
         "crypto_model": "Cripto: pesos y umbrales aprendidos",
         "crypto_trades": "Cripto: operaciones de la estrategia",
         "base_layer": "Capa base: resultados mes a mes",
         "risk_parity": "Perfiles con paridad de riesgo",
         "insider_entry": "Compras de directivos: precio de entrada"}
WHAT = {"crypto_layers": "Cada capa en días al azar, borrando todos los precios posteriores a ese día (de la "
                         "moneda y del contexto).",
        "crypto_model": "Los pesos y umbrales, borrando todo el periodo fuera de muestra.",
        "crypto_trades": "Las operaciones, repitiendo la estrategia con los datos cortados en varias fechas.",
        "base_layer": "La decisión de tendencia y de momento dual al cierre de varios meses, contra la misma "
                      "decisión con los precios cortados en ese mes.",
        "risk_parity": "La mezcla de cada perfil para el mes siguiente, contra la misma mezcla con los datos "
                       "cortados.",
        "insider_entry": "Que cada compra entre en la apertura de un día posterior a su publicación."}


def cut_bars(b, d):
    n = sum(1 for x in b["d"] if x <= d)
    return {k: (v[:n] if isinstance(v, list) else v) for k, v in b.items()}


def result(key, checked, diffs):
    return {"key": key, "checked": checked, "differences": len(diffs), "examples": diffs[:5],
            "ok": not diffs and checked > 0}


def check_crypto_layers(series, ctx_bars, samples=SAMPLES, seed=3):
    rnd = random.Random(seed)
    full_ctx = {k: ly.Ctx(v) for k, v in ctx_bars.items()}
    diffs, checked = [], 0
    for sym, b in sorted(series.items()):
        cls = ly.asset_class(sym)
        if len(b["c"]) <= ly.WARMUP + 1:
            continue
        own = ly.CONTEXT[ly.BENCH[cls]] == sym.upper()
        bb = dict(b, is_bench=own)
        p = ly.prepare(bb)
        days = sorted(set(rnd.sample(range(ly.WARMUP, len(b["c"])), min(samples, len(b["c"]) - ly.WARMUP))))
        for i in days:
            d = b["d"][i]
            try:
                full = ly.layers_at(bb, p, i, cls, full_ctx, ly.BENCH[cls])
            except (TypeError, ValueError, IndexError, ZeroDivisionError):
                continue                              # not computable even with every price: not a test case
            tb = dict(cut_bars(b, d), is_bench=own)
            tctx = {k: ly.Ctx(cut_bars(v, d)) for k, v in ctx_bars.items()}
            checked += 1
            try:
                part = ly.layers_at(tb, ly.prepare(tb), len(tb["c"]) - 1, cls, tctx, ly.BENCH[cls])
            except (TypeError, ValueError, IndexError, ZeroDivisionError) as ex:
                # with only the past the calculation breaks: it needed a later value
                diffs.append("%s %s: con los datos cortados no se puede calcular (%s)" % (sym, d, ex))
                continue
            bad = sorted(k for k in full if full[k] != part.get(k))
            if bad:
                diffs.append("%s %s: %s" % (sym, d, ", ".join("%s %s vs %s" % (k, full[k], part.get(k)) for k in bad)))
    return result("crypto_layers", checked, diffs)


def crypto_rows(series, ctx, horizon=db.MAX_HOLD):
    rows = []
    for sym in sorted(series):
        cls = ly.asset_class(sym)
        b = series[sym]
        if len(b["c"]) < ly.WARMUP + horizon + 60:
            continue
        rs = ly.asset_rows(sym, dict(b, is_bench=(ly.CONTEXT[ly.BENCH[cls]] == sym.upper())), ctx, horizon)
        for r in rs:
            r["share"] = ly.share_bullish(r["L"])
        rows.extend(rs)
    return rows


def check_crypto_model(rows, horizon=db.MAX_HOLD):
    if not rows:
        return result("crypto_model", 0, []), None
    cut = ly.tm_split([r["d"] for r in rows])
    full = ly.analyse(rows, horizon, cut)
    part = ly.analyse([r for r in rows if r["d"] < cut], horizon, cut)
    diffs = []
    for k in sorted(full["weights"]):
        if full["weights"][k] != part["weights"].get(k):
            diffs.append("peso %s: %s vs %s" % (k, full["weights"][k], part["weights"].get(k)))
    if full["thresholds"] != part["thresholds"]:
        diffs.append("umbrales: %s vs %s" % (full["thresholds"], part["thresholds"]))
    return result("crypto_model", len(full["weights"]) + 1, diffs), (full, cut)


def trade_key(t):
    return (t["sym"], str(t["signal_date"]), str(t["entry_date"]), str(t["exit_date"]), round(t["R"], 6))


def check_crypto_trades(series, ctx_bars, weights, thresholds, cut, cuts=CUTS, max_open=3):
    ctx = {k: ly.Ctx(v) for k, v in ctx_bars.items()}
    run = lambda s, c: ly.run_strategy(s, c, weights, thresholds, cut, db.STOP_ATR, db.TARGET_ATR, db.MAX_HOLD,
                                       (max_open,))["max_open_%d" % max_open]["trades"]
    full = run(series, ctx)
    days = sorted(set(d for b in series.values() for d in b["d"] if d >= cut))
    diffs, checked = [], 0
    for k in range(1, cuts + 1):
        if not days:
            break
        t_cut = days[int(len(days) * k / (cuts + 1.0))]
        s2 = {s: cut_bars(b, t_cut) for s, b in series.items()}
        c2 = {k2: ly.Ctx(cut_bars(v, t_cut)) for k2, v in ctx_bars.items()}
        limit = t_cut - datetime.timedelta(days=GAP_DAYS)
        a = sorted(trade_key(t) for t in full if t["signal_date"] <= limit)
        b2 = sorted(trade_key(t) for t in run(s2, c2) if t["signal_date"] <= limit)
        checked += len(a)
        if a != b2:
            only_a, only_b = sorted(set(a) - set(b2)), sorted(set(b2) - set(a))
            diffs.append("corte %s: %d operaciones solo con todos los datos (%s), %d solo con los datos cortados (%s)"
                         % (t_cut, len(only_a), "; ".join(" ".join(map(str, x[:3])) for x in only_a[:2]),
                            len(only_b), "; ".join(" ".join(map(str, x[:3])) for x in only_b[:2])))
    return result("crypto_trades", checked, diffs)


def check_base(px, real_cetes, cuts=CUTS):
    """The decision a rule takes at the close of month T with every price, against the decision of the same
    study run with the prices cut at T (its "decision for next month")."""
    rec = {}
    bl.study(px, None, real_cetes, rec)
    months = sorted(px[bl.FX])
    diffs, checked = [], 0
    for k in range(1, cuts * 3 + 1):
        t_cut = months[int(len(months) * (0.4 + 0.55 * k / (cuts * 3 + 1.0)))]
        p2 = {s: {m: v for m, v in d.items() if m <= t_cut} for s, d in px.items()}
        part = bl.study(p2, None, real_cetes)
        last = tuple(int(x) for x in part["now"]["data_through"].split("-"))
        for name in ("dual_momentum", "trend_4"):
            full_w = rec[name].get(last)
            if full_w is None:
                continue
            checked += 1
            if not same(full_w, part["now"][name]):
                diffs.append("%s al cierre de %d-%02d: %s con todos los datos, %s con los datos cortados"
                             % (name, last[0], last[1], full_w, part["now"][name]))
    return result("base_layer", checked, diffs)


def same(a, b):
    a, b = a or {}, b or {}
    return set(a) == set(b) and all(abs(a[k] - b[k]) < 1e-9 for k in a)


def check_risk_parity(conf, cuts=CUTS):
    """The mix for the month after T with every month, against the "next month" mix of a run cut at T."""
    conf = conf or {}
    cats = conf.get("fund_cats") or {}
    prof = cf.profile_series(conf.get("fund_groups") or {})
    if not cats or not prof:
        return result("risk_parity", 0, [])
    zero = {m: 0.0 for c in cats.values() for m in c}
    full = rpm.walk_forward(cats, prof, zero)
    if not full:
        return result("risk_parity", 0, [])
    months = full["months_list"]
    diffs, checked = [], 0
    for k in range(1, cuts * 3 + 1):
        i = int(len(months) * k / (cuts * 3 + 1.0))
        t_cut, nxt_m = months[i - 1], months[i]
        c2 = {c: {m: v for m, v in s.items() if m <= t_cut} for c, s in cats.items()}
        p2 = {n: {m: v for m, v in s.items() if m <= t_cut} for n, s in prof.items()}
        part = rpm.walk_forward(c2, p2, {m: 0.0 for m in zero if m <= t_cut})
        if not part:
            continue
        for n, w in part["now"]["profiles"].items():
            checked += 1
            fw = full["mixes"][nxt_m][n]
            pw = [w[c] for c in rpm.CATS]
            if any(abs(x - y) > 2e-3 for x, y in zip(fw, pw)):
                diffs.append("%s, mezcla para %s: %s vs %s" % (n, nxt_m, fw, pw))
    return result("risk_parity", checked, diffs)


def check_insider(log):
    diffs, checked = [], 0
    for e in (log or {}).get("events") or []:
        ent = e.get("entry")
        if not ent or not ent.get("date"):
            continue
        checked += 1
        if ent["date"] <= e["filed"]:
            diffs.append("%s publicada %s, entrada %s" % (e["symbol"], e["filed"], ent["date"]))
    return result("insider_entry", checked, diffs)


def build(get, site_docs, today, now, real_cetes=None, prices=None, log=print):
    out = {"built": today.isoformat(), "checks": [], "problems": []}

    def safe(name, fn):
        try:
            out["checks"].append(fn())
        except Exception as ex:                       # a check that cannot run is reported, not hidden
            out["problems"].append("%s: %s" % (NAMES.get(name, name), ex))
    ctx_bars, series = None, None
    try:
        ctx_bars = {k: get(s, "10y") for k, s in ly.CONTEXT.items()}
        series = {s: get(s, "10y") for s in ly.UNIVERSE["crypto"]}
    except (ly.LYError, ly.scan.ScanError) as ex:
        out["problems"].append("precios cripto: %s" % ex)
    if series:
        safe("crypto_layers", lambda: check_crypto_layers(series, ctx_bars))
        log("lookahead: crypto rows")
        rows = crypto_rows(series, {k: ly.Ctx(v) for k, v in ctx_bars.items()})
        res, model = check_crypto_model(rows)
        out["checks"].append(res)
        if model and model[0]["thresholds"]:
            safe("crypto_trades", lambda: check_crypto_trades(series, ctx_bars, model[0]["weights"],
                                                              model[0]["thresholds"], model[1]))
    if prices:
        safe("base_layer", lambda: check_base(prices, real_cetes))
    safe("risk_parity", lambda: check_risk_parity(site_docs.get("confidence")))
    safe("insider_entry", lambda: check_insider(site_docs.get("insider")))
    out["ok"] = all(c["ok"] or c["checked"] == 0 for c in out["checks"]) and not out["problems"]
    return out


def due(prev, today, force=False):
    return force or not prev or (prev.get("built") or "")[:7] != today.isoformat()[:7] or bool(prev.get("problems"))


def render(doc):
    """HTML section for confianza.html."""
    if not doc or not doc.get("checks"):
        return []
    rows = []
    for c in doc["checks"]:
        if c["checked"] == 0:
            badge = "<span class='badge wait'>SIN DATOS</span>"
        elif c["ok"]:
            badge = "<span class='badge ok'>NO MIRA AL FUTURO</span>"
        else:
            badge = "<span class='badge no'>USA DATOS DEL FUTURO</span>"
        rows.append("<tr><td class='l'><b>%s</b></td><td class='l'>%s%s</td><td class='num'>%s</td><td class='num'>%d</td>"
                    "<td class='l'>%s</td></tr>"
                    % (db.e(NAMES.get(c["key"], c["key"])), db.e(WHAT.get(c["key"], "")),
                       "<br><span class='sub'>%s</span>" % db.e("; ".join(c["examples"])) if c["examples"] else "",
                       format(c["checked"], ","), c["differences"], badge))
    head = ("<h2>Revisión de mirar al futuro</h2><p class='sub'>¿Alguna regla usó datos que no existían el día en que "
            "decidió? Se repite cada cálculo con los datos cortados en una fecha anterior y se compara con el "
            "resultado usando todos los datos: si cambia algo antes del corte, la regla miró al futuro. Revisado el %s "
            "(una vez al mes).</p>" % db.e(doc["built"]))
    table = ("<div class='card tbl'><table><tr><th>Qué</th><th>Cómo</th><th>Casos revisados</th><th>Diferencias</th>"
             "<th>Resultado</th></tr>%s</table></div>" % "".join(rows))
    probs = ("<p class='sub'>No se pudo revisar: %s.</p>" % db.e("; ".join(doc["problems"]))) if doc.get("problems") else ""
    return [head + table + probs]


def _read(site, name):
    try:
        with open(os.path.join(site, name), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="Look-ahead check of the panel's rules (lookahead.json).")
    ap.add_argument("--site", default="trader/site")
    ap.add_argument("--cache", default=ly.CACHE)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    now = ly.scan.parse_now(a.now)
    today = ly.scan.to_eastern(now).date()
    path = os.path.join(a.site, "lookahead.json")
    prev = _read(a.site, "lookahead.json")
    if not due(prev, today, a.force):
        print("lookahead.json is from %s; next check next month." % prev["built"])
        return 0
    get = ly._getter(argparse.Namespace(no_cache=False, cache=a.cache, offline=None), now)
    docs = {"confidence": _read(a.site, "confidence.json"), "insider": _read(a.site, "insider-log.json")}
    prices = real = None
    try:
        prices = bl.load_prices(a.cache, today)
        real = bl.load_cetes(a.cache, today)
    except Exception as ex:                           # Yahoo or Banxico down: the other checks still run
        print("lookahead: base layer prices: %s" % ex, file=sys.stderr)
    doc = build(get, docs, today, now, real, prices, log=lambda m: print(m, file=sys.stderr))
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, default=str)
    bad = [c for c in doc["checks"] if not c["ok"] and c["checked"]]
    for c in bad:
        print("::warning title=Mirar al futuro::%s: %d differences" % (NAMES.get(c["key"], c["key"]), c["differences"]))
    print("lookahead.json written: %s." % ", ".join("%s %d/%d" % (c["key"], c["differences"], c["checked"])
                                                    for c in doc["checks"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
