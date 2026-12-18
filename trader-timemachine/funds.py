#!/usr/bin/env python3
"""Mexican mutual funds (fondos de inversión): returns, official portfolios and fees. Standard library
plus the `pdftotext` command (poppler-utils) for the PDF documents.

    python3 funds.py --out funds.json        # one full build, printed summary

Everything here is copied from public sources, never estimated:

- returns: daily prices of every fund series Yahoo Finance lists for 9 operators (search by the
  operator's ticker prefixes, .MX mutual funds). Net of each series' fees, before taxes.
- portfolios: the monthly portfolio each operator publishes (GBM and Sura PDFs, Valmex web pages) and
  the top 10 positions of BBVA's fact sheets. A portfolio is used only if its lines add up to 100 %
  (or to the fact sheet's own top-10 total for BBVA).
- fees: the total yearly fee per series from each fund's key information document (DICI, GBM and
  Sura) and Valmex's monthly "Razones financieras" (total expense ratio per series).
- ETF costs: Vanguard México's product list (GraphQL behind vanguardmexico.com) and iShares/BlackRock
  México's product screener. Other issuers are left as unknown.
- which series a person (persona física) can buy: Sura's DICI header text per series, GBM's service
  guide rule (copied with its source), Valmex's FI series.

A source that fails (a site that refuses automated requests, a timeout) is reported and left out; the
panel keeps the previous month's data for it. Sites that answer 403 are not retried with another
identity. Not financial advice.
"""

import argparse
import concurrent.futures as cf
import datetime
import html
import importlib.util
import itertools
import json
import math
import os
import re
import string
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(name):
    spec = importlib.util.spec_from_file_location("fd_" + name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ly = _load("layers")
scan = ly.scan

UA = "day-trader-skill research (stdlib)"
OPS = ["GBM", "BBVA", "Banorte", "Santander", "Actinver", "Sura", "Scotia", "Valmex", "Monex"]
PREFIXES = {"GBM": ["GBM"], "BBVA": ["BBVA", "BMER", "B+"], "Banorte": ["NTE", "NORTE"],
            "Santander": ["ST&ER", "ST&ER-"], "Actinver": ["ACT", "MAXIMO", "ACTI"], "Sura": ["SUR"],
            "Scotia": ["SCOT", "SBANK"], "Valmex": ["VALMX", "VLMX"], "Monex": ["MONEX", "MONX"]}
# GBM's document list is drawn by JavaScript; these are the funds it listed (8 Dec 2026). Fund names
# found on Yahoo are tried too, so a new fund shows up once its documents exist.
GBM_FUNDS = ("DYNVAL FMSKIN GBM102 GBM103 GBM104 GBM105 GBM106 GBM110 GBM112 GBM113 GBM114 GBM116 GBM117 "
             "GBM120 GBM121 GBMAAA GBMAGR GBMALFA GBMCASH GBMCRE GBMDINT GBMDIV2 GBMDOL GBMGLB GBMINT GBMMOD "
             "GBMNEAR GBMPBOL GBMPCON GBMPDEU GBMTRV GBMUSD GBMV1 GBMV2 GMP GMP+ GWPYSR HEYG NUMC REGIOB "
             "REGIOC SAURORT").split()
GBM_FILE = {"GMP+": "GMPMAS"}
GBM_BASE = "https://gbmfondos.com.mx/files/pdf/soluciones/fisicas/"
GBM_PORT = GBM_BASE + "carteramensual/cartera_mensual_%s.pdf"
GBM_DICI = GBM_BASE + "folleto/DIC_%s.pdf"
SURA_FUNDS = ("RETIRO SUR-FIB SUR-RFI SUR-RV SUR1E SUR2026 SUR2034 SUR2042 SUR2050 SUR2058 SUR2066 SUR30E "
              "SURABS1 SURADOL SURB05 SURB10 SURCETE SURCORP SURGLOB SURMILA SURPAT SURPLUS SURREAL SURRVMX "
              "SURUDI SURUSD SURVEUR").split()
SURA_PORT = "https://www.suraim.com.mx/Archivos/Fondos/Carteras%%20Mensuales/%s.pdf"
SURA_DICI = "https://www.suraim.com.mx/File/Download?Class=InfFondo&Key=InfoClave/%s"
VALMEX_TYPES = ["ciclo-de-vida-renta-variable", "deuda-en-otras-divisas", "deuda-nominal-y-real", "deuda-via-etfs",
                "fondos-bx", "otros-fondos", "renta-variable"]
VALMEX_TYPE_URL = "https://operadoravalmex.mx/fondos-de-inversion/tipo/%s/"
BBVA_LIST = "https://www.bbva.mx/personas/productos/inversion/fondos-de-inversion.html"
ISHARES = ("https://www.blackrock.com/mx/intermediarios/lista-de-producto/product-screener-v3.1.jsn?dcrPath=/"
           "templatedata/config/product-screener-v3/data/es/latam/mexico/product-screener-backend-config"
           "&siteEntryPassthrough=true")
VANGUARD = "https://www.vanguardmexico.com/gpx/graphql"
# The portfolio ids Vanguard México's product page asks for (8 Dec 2026).
VANGUARD_IDS = ("0920 4394 4393 0965 0991 3184 0936 0964 0963 0962 0967 0923 4415 4430 0961 3137 3138 3139 0939 "
                "0932 0935 3351 0968 3341 3340 3345 0969 0938 0937 3369 0970 3141 0966 0959 0954 0955 0951 0957 "
                "3358 0956 0953 0958 0952 0986 0960 9470 9580 9509 9581 9677 9506 9679 9505 9676 9522 9681 9520 "
                "9478 9682 9524 9527 9675 9678 9507 9674 9504 9680 9688 9694 9503 9590 4158 3820 0930 0925 3146 "
                "3143 0927 3147 3144 0924 3145 3142 3365 3148 0928 0985 3711 3061 9695 9659 9591 9660 9600 9898 "
                "9933 9683 9592 9661 9594 9664 9596 9598 9662 E034 E040 E050 V041 V042 E068 E076 E074 E081 E082 "
                "V048 V049 9541 V051 E123 E124 E129 E130 E131 E132 V072 V073 V074 V075 3350 E149 E151 V118 V070 "
                "V071 E153 E154 E155 E156 E157 E158 E159 E160 E161 E163 E165").split()
VANGUARD_QUERY = ("query Q($p:[String!]!){funds(portIds:$p){portId profile{fundFullName identifiers{altIdCode "
                  "altIdValue} listings{identifiers{altIdCode altIdValue}} feesAndExpenses{feesAndExpensesType"
                  "{expenseType{code value}}}}}}")
# GBM's rule for which series a person gets, copied from its service guide.
GBM_RULE = ("Serie BO: persona física con residencia en México y saldo menor a 800,000,000 "
            "(Guía de Servicios GBM 09/26)")
GBM_GUIDE = "Guía de Servicios GBM 09/26"
IVA = 0.16
TRADE_PCT = round(0.25 * (1 + IVA), 3)     # GBM / GBM+ platforms: up to 0.25 % per trade + IVA (same guide)
STALE_DAYS = 37                            # a series whose last price is older than this is left out


class FundsError(Exception):
    pass


# ---------------------------------------------------------------- network

def fetch(url, data=None, headers=None, timeout=60):
    h = {"User-Agent": UA}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as ex:
        raise FundsError("HTTP %d" % ex.code)
    except (urllib.error.URLError, OSError, ValueError) as ex:
        raise FundsError(str(getattr(ex, "reason", ex)))


def pdf_text(raw):
    if not raw.startswith(b"%PDF"):
        raise FundsError("not a PDF")
    try:
        p = subprocess.run(["pdftotext", "-layout", "-", "-"], input=raw, capture_output=True, timeout=120)
    except FileNotFoundError:
        raise FundsError("pdftotext is not installed (poppler-utils)")
    except subprocess.TimeoutExpired:
        raise FundsError("pdftotext timed out")
    if p.returncode:
        raise FundsError("pdftotext failed")
    return p.stdout.decode("utf-8", "replace")


def get_pdf_text(url):
    return pdf_text(fetch(url))


def parallel(fn, items, workers=6):
    """{item: result or FundsError} in input order."""
    out = {}
    with cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(fn, it): it for it in items}
        for f, it in futs.items():
            try:
                out[it] = f.result()
            except (FundsError, scan.ScanError, ly.LYError, ValueError, KeyError) as e:
                out[it] = FundsError(str(e))
    return out


# ---------------------------------------------------------------- returns (Yahoo)

def search_terms(prefix):
    return [prefix] + [prefix + c for c in string.ascii_uppercase + string.digits]


def matches_operator(symbol, prefixes):
    return symbol.endswith(".MX") and any(symbol.upper().startswith(p.upper()) for p in prefixes)


def _search(term):
    try:
        d = json.loads(scan.yahoo_get("/v1/finance/search?q=%s&quotesCount=50&newsCount=0" % urllib.parse.quote(term)))
    except (scan.ScanError, ValueError):
        return []
    return [x for x in d.get("quotes", []) if x.get("quoteType") == "MUTUALFUND"]


def discover(extra=None):
    """{symbol: {op, name}} of every .MX mutual fund series Yahoo's search returns for the prefixes, plus a
    search by each fund name in `extra` ({op: [names]}: a search returns at most 50 series, so a prefix alone
    misses some funds)."""
    found = {}
    known = known_names(extra)
    for op, names in (extra or {}).items():
        for n in sorted(set(names)):
            for x in _search(n):
                s = x.get("symbol", "")
                if s.endswith(".MX") and s.upper().startswith(n.upper()) and \
                        fund_name(s, x.get("longname") or x.get("shortname"), known) == n:
                    found.setdefault(s, {"op": op, "name": x.get("longname") or x.get("shortname") or s})
    for op, prefixes in PREFIXES.items():
        for p in prefixes:
            for t in search_terms(p):
                try:
                    d = json.loads(scan.yahoo_get("/v1/finance/search?q=%s&quotesCount=50&newsCount=0"
                                                  % urllib.parse.quote(t)))
                except (scan.ScanError, ValueError):
                    continue
                for x in d.get("quotes", []):
                    s = x.get("symbol", "")
                    if x.get("quoteType") == "MUTUALFUND" and matches_operator(s, prefixes):
                        found[s] = {"op": op, "name": x.get("longname") or x.get("shortname") or s}
    return found


def closes(chart):
    """[(date, close)] from a Yahoo chart JSON."""
    try:
        r = chart["chart"]["result"][0]
        ts, cl = r["timestamp"], r["indicators"]["quote"][0]["close"]
    except (KeyError, IndexError, TypeError):
        return []
    return [(datetime.datetime.fromtimestamp(t, datetime.timezone.utc).date(), c) for t, c in zip(ts, cl) if c]


def chart(sym):
    return closes(json.loads(scan.yahoo_get(ly.chart_path(sym, "10y"))))


def _at(px, d):
    best = None
    for dd, c in px:
        if dd <= d:
            best = c
        else:
            break
    return best


def metrics(px, fx):
    """Returns (3 months and 3/5 years annualized, 12 months simple), worst drop from a peak, the
    largest one-day move, 1-year volatility and the 2-year daily correlation with USD/MXN."""
    if len(px) < 30:
        return None
    end, last = px[-1]
    m = {"start": px[0][0].isoformat(), "end": end.isoformat()}
    for k, days in (("m3", 91), ("y1", 365), ("y3", 1095), ("y5", 1826)):
        a = _at(px, end - datetime.timedelta(days=days))
        if a is None or px[0][0] > end - datetime.timedelta(days=days - 5):
            m[k] = None
            continue
        r = last / a - 1
        m[k] = round(100 * r if k == "y1" else 100 * ((1 + r) ** (365.0 / days) - 1), 3)
    peak, dd, jump, rs = 0, 0, 0, []
    for i, (d, c) in enumerate(px):
        peak = max(peak, c)
        dd = min(dd, c / peak - 1)
        if i:
            r = c / px[i - 1][1] - 1
            jump = max(jump, abs(r))
            rs.append((d, r))
    m["dd"], m["jump"] = round(100 * dd, 3), round(100 * jump, 3)
    peak, dd5 = 0, 0
    for d, c in px:
        if d >= end - datetime.timedelta(days=1826):
            peak = max(peak, c)
            dd5 = min(dd5, c / peak - 1)
    m["dd5"], m["last"] = round(100 * dd5, 3), last
    year = [r for d, r in rs if d > end - datetime.timedelta(days=365)]
    if len(year) > 20:
        mu = sum(year) / len(year)
        m["vol"] = round(100 * math.sqrt(sum((x - mu) ** 2 for x in year) / (len(year) - 1) * 252), 3)
    else:
        m["vol"] = None
    fd = dict(fx)
    xs, ys, prev = [], [], None
    for d, c in px:
        if d >= end - datetime.timedelta(days=730) and d in fd and prev and prev[0] in fd:
            xs.append(c / prev[1] - 1)
            ys.append(fd[d] / fd[prev[0]] - 1)
        prev = (d, c)
    m["fxcorr"] = round(ly.corr(xs, ys), 3) if len(xs) > 60 and ly.corr(xs, ys) is not None else None
    return m


def category(m):
    if m.get("fxcorr") is not None and m["fxcorr"] > 0.5:
        return "Dólar/internacional"
    vol = m.get("vol") or 0
    if vol < 2.5:
        return "Deuda"
    if vol < 8:
        return "Mixto / deuda larga"
    return "Renta variable"


SERIES_MAX = 5


def fund_name(symbol, longname, known=()):
    """The fund a Yahoo series belongs to. Yahoo names a series "FUND SERIES" (two words) or by the fund's
    legal name ("Gbm 118, S.A. de C.V., ..."); for a legal name the fund is the longest fund name from the
    operators' documents that starts the symbol and leaves a series code of at most SERIES_MAX characters,
    else the symbol."""
    words = (longname or "").split()
    if len(words) == 2 and "," not in longname:
        return words[0]
    base = symbol[:-3] if symbol.upper().endswith(".MX") else symbol
    hits = [k for k in known if k and base.upper().startswith(k.upper()) and 0 < len(base) - len(k) <= SERIES_MAX]
    if hits:
        return max(hits, key=len)
    if not known and len(words) > 1:                # no names to go by: the old rule
        return words[0]
    return base


def series_fund(symbol, v):
    """The fund of a stored series: the name resolved when the series was read, else from its Yahoo name."""
    return v.get("fund") or fund_name(symbol, v.get("name"))


def known_names(extra=None):
    """Fund names to resolve legal names with: only names printed in the operators' documents (extra)."""
    return {n for names in (extra or {}).values() for n in names}


def group(series, today):
    """One row per fund: the series with the longest history (ignoring series with a one-day jump of 25 % or
    more, a sign of bad data), with the range of 12-month returns among its series."""
    cutoff = (today - datetime.timedelta(days=STALE_DAYS)).isoformat()
    fam = {}
    for s, v in series.items():
        m = v.get("m")
        if not m or m["end"] < cutoff:
            continue
        fam.setdefault((v["op"], series_fund(s, v)), []).append((s, m))
    rows = []
    for (op, name), ser in sorted(fam.items()):
        ok = [x for x in ser if x[1]["jump"] < 25] or ser
        rep, m = sorted(ok, key=lambda x: (x[1]["start"], -(x[1]["y1"] if x[1]["y1"] is not None else -99)))[0]
        y1s = [x[1]["y1"] for x in ser if x[1]["y1"] is not None]
        rows.append(dict(m, op=op, fund=name, rep=rep, n=len(ser), cat=category(m),
                         glitch=any(x[1]["jump"] >= 25 for x in ser),
                         y1min=min(y1s) if y1s else None, y1max=max(y1s) if y1s else None))
    return rows


def returns_part(prev_series, today, log, extra=None):
    found = discover(extra)
    for s, v in (prev_series or {}).items():          # a flaky search never drops a known series
        found.setdefault(s, {"op": v["op"], "name": v.get("name")})
    if not found:
        raise FundsError("Yahoo search returned no funds")
    fx = chart("MXN=X")
    if not fx:
        raise FundsError("no USD/MXN prices")
    px = parallel(chart, sorted(found))
    known = known_names(extra)
    series = {}
    for s, v in found.items():
        p = px.get(s)
        series[s] = {"op": v["op"], "name": v["name"], "fund": fund_name(s, v["name"], known),
                     "m": None if isinstance(p, FundsError) else metrics(p, fx)}
    ok = sum(1 for v in series.values() if v["m"])
    log("returns: %d series, %d with prices" % (len(series), ok))
    if ok < len(series) // 3:
        raise FundsError("too few series with prices (%d of %d)" % (ok, len(series)))
    rows = group(series, today)
    fx_now, fx_y = fx[-1][1], _at(fx, fx[-1][0] - datetime.timedelta(days=365))
    fx_3m = _at(fx, fx[-1][0] - datetime.timedelta(days=91))
    ref = {"usdmxn": round(fx_now, 4), "usdmxn_y1_pct": round(100 * (fx_now / fx_y - 1), 2) if fx_y else None,
           "usdmxn_m3_pct": round(100 * (fx_now / fx_3m - 1), 2) if fx_3m else None, "fx_date": fx[-1][0].isoformat()}
    return {"series": series, "rows": rows, "ref": ref}


# ---------------------------------------------------------------- portfolios

NUM = re.compile(r"^-?[\d,]+(\.\d+)?%?$")
BLOCKS = ("DIRECTO", "REPORTO", "PRESTAMO DE VALORES", "PRÉSTAMO DE VALORES", "VALORES RECIBIDOS EN REPORTO")


def num(s):
    return float(s.replace(",", "").replace("%", ""))


def _hold(block, section, tipo, emisora, serie, calif, valor, pct, grouped):
    return dict(block=block, section=section, tipo=tipo, emisora=emisora, serie=serie, calif=calif, valor=valor,
                pct=pct, grouped=grouped)


def parse_portfolio_pdf(txt, has_qty):
    """GBM and Sura monthly portfolio (pdftotext -layout). Returns (holdings, date as printed).
    Lines without an issuer (grouped by security type) are kept with grouped=True."""
    hold, section, block, date = [], None, None, None
    for line in txt.splitlines():
        s = line.strip()
        if not s:
            continue
        m = re.search(r"CARTERA DE VALORES AL (.+)$", s) or re.search(r"Cartera al:\s+(\S+)", s)
        if m and not date:
            date = m.group(1).strip()
        t = re.split(r"\s{2,}", s)
        if s.startswith(("TOTAL DE INVERSIONES EN VALORES", "TOTAL CARTERA")):
            block = "FIN"
            continue
        if s.startswith(("TOTAL", "Tipo Valor", "T.VALOR", "ACTIVO NETO", "VAR ")):
            continue
        if t[0] in BLOCKS:
            block, section = t[0], None
            continue
        if s.startswith("OTROS VALORES") and len(t) >= 2 and NUM.match(t[-1]):
            hold.append(_hold("OTROS", "OTROS VALORES", "", "", "", "", num(t[-2]), num(t[-1]), True))
            block = "FIN"
            continue
        if block in (None, "FIN"):
            continue
        if len(t) == 1 and re.match(r"^[A-ZÁÉÍÓÚÑ(][A-ZÁÉÍÓÚÑ ()/,.\-]+$", s) and not NUM.match(s):
            section = s
            continue
        if len(t) >= 2 and NUM.match(t[-1]) and NUM.match(t[-2]):
            pre = t[:-2]
            if not pre:
                continue                                   # a subtotal
            tipo = pre[0]
            if len(pre) == 1 or tipo.startswith("OTROS TIPO DE VALOR"):
                hold.append(_hold(block, section, tipo, "", "", "", num(t[-2]), num(t[-1]), True))
                continue
            rest = pre[3:]
            if has_qty and rest and NUM.match(rest[-1]):
                rest = rest[:-1]
            hold.append(_hold(block, section, tipo, pre[1], pre[2] if len(pre) > 2 else "", " ".join(rest),
                              num(t[-2]), num(t[-1]), False))
    return hold, date


def _cells(fragment):
    return [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", fragment, re.S)]


def parse_valmex_portfolio(page):
    """Valmex '.../cartera-mensual' page: (holdings, date). Rows are [tipo, emisora, serie, calif, valor, %]
    under 'Valores en directo' / 'Valores recibidos en reporto' headers; an empty issuer is grouped."""
    text = html.unescape(re.sub(r"<[^>]+>", " ", page))
    m = re.search(r"Cartera Mensual de valores al ([^<.]+?)(?:\s{2,}|$)", text)
    date = m.group(1).strip() if m else None
    hold, block = [], None
    for tr in re.findall(r"<tr.*?</tr>", page, re.S):
        r = _cells(tr)
        if len(r) == 1 and r[0] in ("Valores recibidos en reporto", "Valores en directo", "Valores en préstamo",
                                    "Valores entregados en préstamo"):
            block = "REPORTO" if "reporto" in r[0] else ("DIRECTO" if "directo" in r[0] else r[0])
            continue
        if len(r) == 6 and r[0] != "Tipo valor" and NUM.match(r[5]) and block:
            hold.append(_hold("OTROS" if r[0] == "OTROS" else block, None, r[0], r[1], r[2], r[3],
                              num(r[4]) if NUM.match(r[4]) else None, num(r[5]), r[1] == ""))
    return hold, date


PCT = re.compile(r"(\d+(?:\.\d+)?)%")


def bbva_top10(txt):
    """BBVA fact sheet (pdftotext -layout): the 'Composición de la cartera' table. Returns (rows, total) with
    rows {emisora, desc, pct}; (None, None) when the sheet has only a chart."""
    L = txt.splitlines()
    try:
        c = next(i for i, l in enumerate(L) if "Composición de la cartera" in l)
        i0 = next(i for i in range(c, min(c + 8, len(L))) if re.search(r"\bEmisora\b", L[i]))
    except StopIteration:
        return None, None
    has_desc = "Descripci" in L[i0]
    rows, total, used = [], None, set()
    for i in range(i0 + 1, len(L)):
        l = L[i]
        if "Rendimientos" in l:
            break
        m = PCT.search(l)
        if not m or m.start() > 105:
            continue
        left = l[:m.start()]
        if re.match(r"^\s*Total\s*$", left):
            total = float(m.group(1))
            continue
        toks = re.split(r"\s{2,}", left.strip())
        lead = len(left) - len(left.lstrip())
        if not has_desc:
            tick, desc = " ".join(toks), ""
        elif lead < 12 and len(toks) >= 2:
            tick, desc = toks[0], " ".join(toks[1:])
        elif lead < 12:
            tick, desc = toks[0], ""
        else:                                    # the ticker is wrapped onto a line nearby
            tick, desc = "", " ".join(toks)
            for j in (i + 1, i - 1, i + 2, i - 2):
                if 0 <= j < len(L) and j not in used:
                    s = L[j][:60]
                    st = s.strip()
                    if st and " " not in st and len(s) - len(s.lstrip()) < 12 and not PCT.search(L[j][:105]):
                        tick = st
                        used.add(j)
                        break
        m2 = re.match(r"^([A-Z]+ \d{2,6}) (.+)$", tick)
        if m2 and not desc:
            tick, desc = m2.group(1), m2.group(2)
        rows.append(dict(emisora=tick, desc=desc, pct=float(m.group(1))))
    return rows, total


def bbva_fund_name(txt, fallback):
    for line in txt.splitlines()[:15]:
        m = re.match(r"^\s*(\S.*?)\s{3,}([A-Z][A-Z0-9+]{3,})(?=\s|$)", line)
        if m:
            return m.group(2)
    return fallback


def check(f):
    s = sum(h["pct"] for h in f["holdings"])
    f["sum_pct"] = round(s, 2)
    if f["kind"] == "completa":
        f["check"] = abs(s - 100) <= 0.5
    else:
        f["check"] = f["kind"] == "top10" and f.get("top10_total") is not None and abs(s - f["top10_total"]) <= 0.3
    return f


def gbm_portfolios(names):
    def one(n):
        url = GBM_PORT % urllib.parse.quote(GBM_FILE.get(n, n))
        h, d = parse_portfolio_pdf(get_pdf_text(url), True)
        return check(dict(op="GBM", fund=n, date=d, kind="completa", src=url, holdings=h))
    return parallel(one, names)


def sura_portfolios(names):
    def one(n):
        url = SURA_PORT % urllib.parse.quote(n)
        h, d = parse_portfolio_pdf(get_pdf_text(url), False)
        return check(dict(op="Sura", fund=n, date=d, kind="completa", src=url, holdings=h))
    return parallel(one, names)


def valmex_fund_pages():
    urls = set()
    for t in VALMEX_TYPES:
        page = fetch(VALMEX_TYPE_URL % t).decode("utf-8", "replace")
        urls |= {u for u in re.findall(r"https://operadoravalmex\.mx/fondos-de-inversion/[a-z0-9-]+/", page)
                 if "/tipo/" not in u}
    return sorted(urls)


def valmex_portfolios(pages):
    def one(u):
        url = u + "cartera-mensual"
        h, d = parse_valmex_portfolio(fetch(url).decode("utf-8", "replace"))
        return check(dict(op="Valmex", fund=u.rstrip("/").split("/")[-1].upper(), date=d, kind="completa", src=url,
                          holdings=h))
    return parallel(one, pages)


def bbva_sheet_links():
    """{fund page: fact-sheet PDF}: the link labeled 'composición', or else one whose text says 'ficha'."""
    page = fetch(BBVA_LIST).decode("utf-8", "replace")
    pages = sorted(set(re.findall(r'href="((?:https://www\.bbva\.mx)?/personas/productos/inversion/'
                                  r'fondos-de-inversion/[^"]+?\.html)"', page)))
    pages = [p if p.startswith("http") else "https://www.bbva.mx" + p for p in pages]

    def one(p):
        h = fetch(p).decode("utf-8", "replace")
        m = re.search(r'href="(https://portal\.bbva\.mx/siabinternet[^"]+\.pdf)"[^>]*?(?:title|aria-label)="[^"]*'
                      r'composici', h)
        if m:
            return m.group(1)
        for mm in re.finditer(r'<a[^>]+href="(https?://[^"]+\.pdf)"[^>]*>(.*?)</a>', h, re.S):
            if "ficha" in re.sub(r"<[^>]+>", " ", mm.group(2)).lower():
                return mm.group(1)
        return None
    return {p: v for p, v in parallel(one, pages).items() if isinstance(v, str)}


def bbva_portfolios(links):
    def one(url):
        txt = get_pdf_text(url)
        rows, total = bbva_top10(txt)
        name = bbva_fund_name(txt, url.rsplit("/", 1)[-1])
        m = re.search(r"^\s*([A-ZÁÉÍÓÚ]+ \d{4})\s*$", txt, re.M)
        h = [_hold("TOP", None, "", x["emisora"], "", "", None, x["pct"], False) for x in (rows or [])]
        for x, r in zip(h, rows or []):
            x["desc"] = r["desc"]
        return check(dict(op="BBVA", fund=name, date=("ficha " + m.group(1).lower()) if m else None,
                          kind="top10" if rows else "solo_grafica", top10_total=total, src=url, holdings=h))
    return parallel(one, sorted(set(links.values())))


# ---------------------------------------------------------------- analysis

def section_codes(funds):
    """Security-type code -> section title, learned from the GBM and Sura documents (Valmex has codes only)."""
    codes = {}
    for f in funds:
        for h in f["holdings"]:
            if h.get("section"):
                codes.setdefault(h["tipo"], h["section"])
    return codes


def bucket(h, codes):
    if h["block"] == "OTROS" or h.get("section") == "OTROS VALORES":
        return "Otros valores"
    if h["block"] == "REPORTO":
        return "Reporto"
    s = h.get("section") or codes.get(h["tipo"])
    if not s:
        return "Código %s" % h["tipo"]
    if "FONDOS DE INVERSI" in s:
        return "Otros fondos"
    if "TRACKS" in s or "REFERENCIADOS" in s:
        return "ETFs"
    if s.startswith("ACCIONES") or s.startswith("FIDEICOMISOS DE INFRAESTRUCTURA"):
        return "Acciones y FIBRAs"
    if "CHEQUERAS" in s:
        return "Efectivo"
    return "Deuda"


def analyze(funds, rows):
    """Composition by type, top positions, one level of look-through into same-operator funds, and pairs of
    funds that share 40 % or more of their named positions."""
    codes = section_codes(funds)
    rix = {(r["op"], r["fund"]): r for r in rows}
    out = []
    for f in funds:
        b = {}
        if f["kind"] == "completa":
            for h in f["holdings"]:
                h["bucket"] = bucket(h, codes)
                b[h["bucket"]] = b.get(h["bucket"], 0) + h["pct"]
        agg = {}
        for h in f["holdings"]:
            if h["grouped"]:
                continue
            k = h["emisora"] + (" " + h["serie"] if h["serie"] and h.get("bucket") in ("Deuda", "Reporto") else "")
            agg[k] = agg.get(k, 0) + h["pct"]
        top = sorted(agg.items(), key=lambda x: -x[1])
        r = rix.get((f["op"], f["fund"]))
        out.append(dict(op=f["op"], fund=f["fund"], date=f["date"], kind=f["kind"], src=f["src"],
                        buckets={k: round(v, 2) for k, v in sorted(b.items(), key=lambda x: -x[1])},
                        npos=len(agg), grouped_pct=round(sum(h["pct"] for h in f["holdings"] if h["grouped"]), 2),
                        top=[[k, round(v, 2)] for k, v in top[:10]], top10=round(sum(v for _, v in top[:10]), 2),
                        top10_total=f.get("top10_total"),
                        ret=None if not r else {k: r.get(k) for k in ("y1", "y3", "y5", "dd", "vol", "cat", "rep")}))
    idx = {(o["op"], o["fund"]): o for o in out}
    for f, o in zip(funds, out):
        if o["kind"] != "completa":
            continue
        look, covered = {}, 0
        for h in f["holdings"]:
            sub = idx.get((o["op"], h["emisora"]))
            if h.get("bucket") == "Otros fondos" and sub and sub["kind"] == "completa" and sub is not o:
                covered += h["pct"]
                for k, v in sub["buckets"].items():
                    look[k] = look.get(k, 0) + h["pct"] * v / 100
            else:
                look[h["bucket"]] = look.get(h["bucket"], 0) + h["pct"]
        if covered > 0:
            o["lookthrough"] = {k: round(v, 2) for k, v in sorted(look.items(), key=lambda x: -x[1])}
            o["lookthrough_cov"] = round(covered, 2)
    weights = {}
    for f in funds:
        m = {}
        for h in f["holdings"]:
            if not h["grouped"] and (f["kind"] == "top10" or h.get("bucket") in ("Acciones y FIBRAs", "ETFs",
                                                                                 "Otros fondos")):
                m[h["emisora"]] = m.get(h["emisora"], 0) + h["pct"]
        weights[(f["op"], f["fund"])] = m
    pairs = []
    for a, b in itertools.combinations(sorted(weights), 2):
        ma, mb = weights[a], weights[b]
        if sum(ma.values()) < 30 or sum(mb.values()) < 30:
            continue
        common = set(ma) & set(mb)
        ov = sum(min(ma[k], mb[k]) for k in common)
        if ov >= 40:
            pairs.append(dict(a=list(a), b=list(b), overlap=round(ov, 1), n=len(common),
                              partial=idx[a]["kind"] != "completa" or idx[b]["kind"] != "completa",
                              common=sorted(common, key=lambda k: -min(ma[k], mb[k]))[:6]))
    pairs.sort(key=lambda p: -p["overlap"])
    return out, pairs, codes


# ---------------------------------------------------------------- fees

def gbm_fees(n, t):
    """GBM DICI: one 'Pagadas por el fondo' block per series. The Total is in pesos per $1,000 -> %."""
    out = []
    for m in re.finditer(r"Pagadas por el fondo", t):
        blk = t[m.start():m.start() + 3000]
        ser = re.search(r"Serie\s*[“\"]([^”\"]+)[”\"]", blk)
        tot = re.search(r"^\s*Total\s+([\d.]+)", blk, re.M)
        pre = t[max(0, m.start() - 2500):m.start()].replace("0. ", "0.")
        buy = re.findall(r"Compra de acciones[^\n]*?([\d.]+)%", pre)
        sell = re.findall(r"Venta de acciones[^\n]*?([\d.]+)%", pre)
        if ser and tot:
            out.append(dict(op="GBM", fund=n, series=ser.group(1).strip(), total=round(float(tot.group(1)) / 10, 4),
                            buy=float(buy[-1]) if buy else None, sell=float(sell[-1]) if sell else None))
    return out


def gbm_rep(t):
    m = re.search(r"Serie\s*[“\"]([^”\"]+)[”\"]\s*\(Serie\s+m[aá]s\s*(?:\n\s*)?representativa", t, re.I) or \
        re.search(r"Serie\s*[“\"]([^”\"]+)[”\"]\s*\(serie m[aá]s", t, re.I)
    return m.group(1).strip() if m else None


def sura_fees(n, t):
    """Sura DICI: one 'Comisiones Pagadas por el Fondo' block per series; header = series, representative."""
    out, rep = [], None
    for m in re.finditer(r"Comisiones Pagadas por el Fondo de Inversi", t):
        blk = t[m.start():m.start() + 2500]
        h = re.search(r"^\s+([A-Z0-9-]+)\s{5,}([A-Z0-9-]+)\s*$", blk, re.M)
        tot = re.search(r"^\s*Total\s+([\d.]+)%", blk, re.M)
        if h and tot:
            out.append(dict(op="Sura", fund=n, series=h.group(1), total=float(tot.group(1))))
            rep = rep or h.group(2)
    return out, rep


SURA_DROP = ["Clase y Serie", "Montos mínimos de", "Posibles adquirientes", "Posibles adquirentes", "Accionaria",
             "inversión ($)", "Inversión ($)"]


def sura_series(n, t):
    """Who can buy each series and the minimum amount, from the right-hand header of each DICI page."""
    out = []
    for pg in t.split("DOCUMENTO CON INFORMACI")[1:]:
        right = []
        for l in pg.splitlines()[2:40]:
            r = l[93:]
            if "Régimen y Pol" in r or "Importante" in l[:20]:
                break
            if r.strip():
                right.append(r)
        txt = " ".join(re.sub(r"\s{2,}", " ", x.strip()) for x in right)
        for d in SURA_DROP:
            txt = txt.replace(d, "")
        m = re.search(r"\b(B[A-Z0-9]{1,4})\b", txt)
        if not m:
            continue
        rest = txt[:m.start()] + txt[m.end():]
        adq = re.search(r"Personas (Físicas|Morales)( No Sujetas a)?( Retención)?", rest)
        adq_s = adq.group(0) if adq else ""
        if adq:
            rest = rest.replace(adq_s, "")
        if "No Sujetas" in adq_s:
            rest = re.sub(r"\bRetención\b", "", rest)
            if "Retención" not in adq_s:
                adq_s += " Retención"
        out.append(dict(fund=n, series=m.group(1), adq=adq_s, cond=re.sub(r"\s+", " ", rest).strip(" ·")))
    return out


def dici_rating(t):
    """The 'Calificación' field of a DICI header, as printed (None when the document has none)."""
    m = re.search(r"^\s*Calificaci[óo]n\s{2,}(\S.*?)(?:\s{3,}|$)", t, re.M)
    if not m or m.group(1).startswith(("Cantidad", "Total")):
        return None
    return m.group(1).strip()


def valmex_ratings(t):
    """{fund: rating} from the CALIFICACION column of Valmex's Razones financieras (first series)."""
    out = {}
    for l in t.splitlines():
        m = re.match(r"^\s*(\S+)\s+\S+\s+FONDO.*\s{2,}(\S[^%]*?/\s*\d\w*)\s+[\d.]+%\s*$", l)
        if m:
            out.setdefault(m.group(1), re.sub(r"\s+", " ", m.group(2)))
    return out


def valmex_fees(t, src):
    out = []
    for l in t.splitlines():
        m = re.match(r"^\s*(\S+)\s+(\S+)\s+FONDO.*?\s([\d.]+)%\s*$", l)
        if m:
            out.append(dict(op="Valmex", fund=m.group(1), series=m.group(2), total=float(m.group(3)), src=src))
    return out


def valmex_ratios_url(fund_page_html):
    m = re.findall(r"https://operadoravalmex\.mx/wp-content/uploads/[^\"']*Razones[^\"']*\.pdf", fund_page_html)
    return sorted(set(m))[-1] if m else None


def gbm_fee_docs(names):
    def one(n):
        url = GBM_DICI % urllib.parse.quote(GBM_FILE.get(n, n))
        t = get_pdf_text(url)
        return dict(fees=[dict(x, src=url) for x in gbm_fees(n, t)], rep=gbm_rep(t), rating=dici_rating(t))
    return parallel(one, names)


def sura_fee_docs(names):
    def one(n):
        url = SURA_DICI % urllib.parse.quote(n)
        t = get_pdf_text(url)
        fees, rep = sura_fees(n, t)
        return dict(fees=[dict(x, src=url) for x in fees], rep=rep, series=sura_series(n, t), rating=dici_rating(t))
    return parallel(one, names)


# ---------------------------------------------------------------- ETF costs

def ishares_map(raw):
    d = json.loads(raw)
    out = {}
    for v in d.values():
        if not isinstance(v, dict):
            continue
        fee = (v.get("fees") or {}).get("r")
        if not isinstance(fee, (int, float)):
            continue
        rec = {"name": v.get("fundName"), "fee": float(fee), "src": "iShares/BlackRock México"}
        for t in (v.get("localExchangeTicker"), (v.get("aladdinFundTicker") or "").replace("I-", "", 1)):
            if t:
                out.setdefault(t.upper(), rec)
    return out


def vanguard_map(doc):
    out = {}
    for f in (doc.get("data") or {}).get("funds") or []:
        p = f.get("profile") or {}
        fee = None
        for t in (p.get("feesAndExpenses") or {}).get("feesAndExpensesType") or []:
            for x in t.get("expenseType") or []:
                if x.get("code") == "ADJEXPRTPC" and isinstance(x.get("value"), (int, float)):
                    fee = float(x["value"])
        if fee is None:
            continue
        ids = list(p.get("identifiers") or [])
        for li in p.get("listings") or []:
            ids += li.get("identifiers") or []
        rec = {"name": p.get("fundFullName"), "fee": fee, "src": "Vanguard México",
               "rics": [i["altIdValue"] for i in ids if i.get("altIdCode") == "RIC" and i.get("altIdValue")]}
        for i in ids:
            if i.get("altIdCode") in ("BMV", "TICK", "TIDM", "DBTK", "SWXT", "ENXT", "BITT") and i.get("altIdValue"):
                out.setdefault(i["altIdValue"].upper().split()[0], rec)
    return out


def etf_costs():
    out, errs = {}, []
    try:
        body = json.dumps({"query": VANGUARD_QUERY, "variables": {"p": VANGUARD_IDS}}).encode()
        out.update(vanguard_map(json.loads(fetch(VANGUARD, data=body, headers={
            "content-type": "application/json", "accept": "application/json", "x-consumer-id": "mx0",
            "apollographql-client-name": "gpx"}))))
    except (FundsError, ValueError) as ex:
        errs.append("Vanguard: %s" % ex)
    try:
        for k, v in ishares_map(fetch(ISHARES, timeout=120)).items():
            out.setdefault(k, v)
    except (FundsError, ValueError) as ex:
        errs.append("iShares: %s" % ex)
    return out, errs


def etf_names(tickers):
    """Names from Yahoo search: exact ticker (before any exchange suffix), ETF or fund, one name only."""
    def one(t):
        d = json.loads(scan.yahoo_get("/v1/finance/search?q=%s&quotesCount=10&newsCount=0" % urllib.parse.quote(t)))
        hits = {(x.get("longname") or x.get("shortname")): x["symbol"] for x in d.get("quotes", [])
                if x.get("symbol", "").split(".")[0].upper() == t.upper() and x.get("quoteType") in ("ETF", "MUTUALFUND")
                and (x.get("longname") or x.get("shortname"))}
        if len(hits) == 1:
            name, sym = next(iter(hits.items()))
            return {"sym": sym, "name": name}
        return None
    return {k: v for k, v in parallel(one, sorted(tickers), 4).items() if isinstance(v, dict)}


def fee_rows(analysis, funds, fees, reps, etf, codes):
    """Per fund: the representative series' fee, the range across series, buy/sell fees and the yearly cost of
    the ETFs it holds where Vanguard or iShares publish it."""
    byf = {}
    for x in fees:
        byf.setdefault((x["op"], x["fund"]), []).append(x)
    fx = {(f["op"], f["fund"]): f for f in funds}
    res = []
    for o in analysis:
        k = (o["op"], o["fund"])
        fs = byf.get(k)
        if not fs:
            continue
        nz = [x["total"] for x in fs if x["total"] > 0]
        r = reps.get("%s|%s" % k)
        etfw = known = cost = 0.0
        items = {}
        for h in fx[k]["holdings"]:
            s = h.get("section") or codes.get(h["tipo"], "")
            if "TRACKS" not in s and "REFERENCIADOS" not in s:
                continue
            etfw += h["pct"]
            key = h["emisora"] or "(agrupado)"
            e = etf.get(h["emisora"].upper()) if not h["grouped"] else None
            it = items.setdefault(key, dict(w=0.0, fee=e["fee"] if e else None, name=(e["name"] or "").replace(
                "\n", " ") if e else None, src=e["src"] if e else None))
            it["w"] = round(it["w"] + h["pct"], 4)
            if e:
                known += h["pct"]
                cost += h["pct"] * e["fee"] / 100
        res.append(dict(op=o["op"], fund=o["fund"], rep=r, rep_fee=next((x["total"] for x in fs if x["series"] == r), None),
                        min=min(nz) if nz else None, max=max(nz) if nz else None, nser=len(fs),
                        buy=next((x.get("buy") for x in fs if x.get("buy") is not None), None),
                        sell=next((x.get("sell") for x in fs if x.get("sell") is not None), None),
                        ret=o["ret"], src=o["src"], fee_src=fs[0].get("src"), etf_w=round(etfw, 2),
                        etf_known=round(known, 2), etf_cost_on_known=round(100 * cost / known, 4) if known else None,
                        etf_items=items))
    return res


def _clean_cond(c):
    m = re.search(r"(Serie sin monto|Saldo|De \$|\$|Sin monto)", c)
    return c[m.start():] if m else c


def access(rows, fees, sura_ser):
    """Which series a persona física gets, per fund, as the documents say; the fee range otherwise."""
    fee = {(x["op"], x["fund"], x["series"]): x["total"] for x in fees}
    out = []
    for r in rows:
        k = (r["op"], r["fund"])
        acc, rule, alts = None, None, []
        if r["op"] == "GBM":
            acc = fee.get(k + ("BO",))
            rule = GBM_RULE if acc is not None else None
            ppr = fee.get(k + ("BE",))
            if ppr is not None:
                alts.append(["BE (plan personal de retiro)", ppr])
        elif r["op"] == "Sura":
            mine = [x for x in sura_ser if x["fund"] == r["fund"]]
            pf = [x for x in mine if x["adq"] == "Personas Físicas"]
            small = [x for x in pf if "999,999" in x["cond"] and "menor" in x["cond"]]
            if small and fee.get(k + (small[0]["series"],)) is not None:
                acc = fee[k + (small[0]["series"],)]
                rule = "Serie %s: %s (DICI)" % (small[0]["series"], _clean_cond(small[0]["cond"]))
            for x in pf:
                v = fee.get(k + (x["series"],))
                if v and not (small and x["series"] == small[0]["series"]):
                    alts.append(["%s: %s" % (x["series"], _clean_cond(x["cond"])), v])
            for x in mine:
                v = fee.get(k + (x["series"],))
                if x["adq"].startswith("Personas Físicas No") and v:
                    alts.append(["%s (plan personal de retiro)" % x["series"], v])
        elif r["op"] == "Valmex":
            fi = [(x["series"], x["total"]) for x in fees if (x["op"], x["fund"]) == k and x["series"].endswith("FI")
                  and x["total"] > 0]
            if fi:
                alts = [["%s (persona física; la serie depende del distribuidor)" % s, v] for s, v in fi]
                rule = "Series FI = personas físicas; cuál toca depende del distribuidor (prospecto Valmex)"
        rng = [v for t, v in alts if "retiro" not in t] + ([acc] if acc is not None else [])
        out.append(dict(op=r["op"], fund=r["fund"], acc=acc, acc_rule=rule, alts=alts,
                        pf_min=min(rng) if rng else None, pf_max=max(rng) if rng else None))
    return out


# ---------------------------------------------------------------- the whole build

def _good(results, log, what):
    ok, bad = [], []
    for k, v in results.items():
        if isinstance(v, FundsError):
            bad.append("%s (%s)" % (k, v))
        else:
            ok.append(v)
    if bad:
        log("%s: %d failed: %s" % (what, len(bad), ", ".join(bad[:8]) + (" ..." if len(bad) > 8 else "")))
    return ok


def build(prev, today, log=lambda s: print(s, file=sys.stderr)):
    """A full rebuild. Each source that fails keeps its part from `prev` (with its old date) and is listed in
    `problems`. Returns the document stored as fondos.json."""
    prev = prev or {}
    doc = {"built": today.isoformat(), "problems": [], "sources": dict(prev.get("sources") or {})}

    def keep(part, err):
        doc["problems"].append("%s: %s" % (part, err))
        log("%s failed (%s); previous data kept" % (part, err))

    try:
        extra = {"GBM": list(GBM_FUNDS), "Sura": list(SURA_FUNDS)}
        for f in prev.get("portfolios") or []:
            extra.setdefault(f["op"], []).append(f["fund"])
        doc["returns"] = returns_part((prev.get("returns") or {}).get("series"), today, log, extra)
        doc["sources"]["returns"] = today.isoformat()
    except (FundsError, scan.ScanError, ly.LYError) as ex:
        keep("Yahoo", ex)
        doc["returns"] = prev.get("returns") or {"series": {}, "rows": [], "ref": {}}
    rows = doc["returns"]["rows"]
    yahoo_names = {op: {r["fund"] for r in rows if r["op"] == op} for op in OPS}

    prev_ports = {}
    for f in prev.get("portfolios") or []:
        prev_ports.setdefault(f["op"], []).append(f)
    ports, fees, reps, sura_ser = [], [], {}, []
    ratings = dict(prev.get("ratings") or {})
    prev_fees = {}
    for x in prev.get("fees") or []:
        prev_fees.setdefault(x["op"], []).append(x)

    def take(op, items, failed):
        if items:
            ports.extend(items)
            doc["sources"]["portfolios_" + op] = today.isoformat()
        else:
            keep("carteras %s" % op, failed)
            ports.extend(prev_ports.get(op, []))

    # GBM: portfolios and DICI
    gbm = sorted(set(GBM_FUNDS) | {n for n in yahoo_names["GBM"] if re.match(r"^[A-Z0-9+]+$", n)})
    got = [f for f in _good(gbm_portfolios(gbm), lambda s: None, "GBM") if f["holdings"]]
    take("GBM", [f for f in got if f["check"]], "ningún documento leído")
    d = [x for x in _good(gbm_fee_docs([f["fund"] for f in got] or GBM_FUNDS), lambda s: None, "GBM DICI")]
    gf = [y for x in d for y in x["fees"]]
    if gf:
        fees.extend(gf)
        for x in d:
            if x["rep"] and x["fees"]:
                reps["GBM|%s" % x["fees"][0]["fund"]] = x["rep"]
            if x.get("rating") and x["fees"]:
                ratings["GBM|%s" % x["fees"][0]["fund"]] = x["rating"]
    else:
        keep("comisiones GBM", "ningún DICI leído")
        fees.extend(prev_fees.get("GBM", []))
        reps.update({k: v for k, v in (prev.get("reps") or {}).items() if k.startswith("GBM|")})

    # Sura
    sura = sorted(set(SURA_FUNDS) | {n for n in yahoo_names["Sura"] if re.match(r"^[A-Z0-9-]+$", n)})
    got = [f for f in _good(sura_portfolios(sura), lambda s: None, "Sura") if f["holdings"]]
    take("Sura", [f for f in got if f["check"]], "ningún documento leído")
    d = _good(sura_fee_docs([f["fund"] for f in got] or SURA_FUNDS), lambda s: None, "Sura DICI")
    sf = [y for x in d for y in x["fees"]]
    if sf:
        fees.extend(sf)
        for x in d:
            sura_ser.extend(x["series"])
            if x["rep"] and x["fees"]:
                reps["Sura|%s" % x["fees"][0]["fund"]] = x["rep"]
            if x.get("rating") and x["fees"]:
                ratings["Sura|%s" % x["fees"][0]["fund"]] = x["rating"]
    else:
        keep("comisiones Sura", "ningún DICI leído")
        fees.extend(prev_fees.get("Sura", []))
        sura_ser = list(prev.get("sura_series") or [])
        reps.update({k: v for k, v in (prev.get("reps") or {}).items() if k.startswith("Sura|")})

    # Valmex
    try:
        pages = valmex_fund_pages()
        got = _good(valmex_portfolios(pages), log, "Valmex")
        take("Valmex", [f for f in got if f["check"]], "ningún fondo leído")
        ratios = valmex_ratios_url(fetch(pages[0]).decode("utf-8", "replace")) if pages else None
        if not ratios:
            raise FundsError("no se encontró el enlace a Razones financieras")
        rt = get_pdf_text(ratios)
        vf = valmex_fees(rt, ratios)
        ratings.update({"Valmex|%s" % k: v for k, v in valmex_ratings(rt).items()})
        if not vf:
            raise FundsError("Razones financieras sin datos")
        fees.extend(vf)
    except FundsError as ex:
        if not any(f["op"] == "Valmex" for f in ports):
            keep("carteras Valmex", ex)
            ports.extend(prev_ports.get("Valmex", []))
        keep("comisiones Valmex", ex)
        fees.extend(prev_fees.get("Valmex", []))

    # BBVA fact sheets (top 10)
    try:
        got = [f for f in _good(bbva_portfolios(bbva_sheet_links()), log, "BBVA")]
        take("BBVA", [f for f in got if f["check"] or f["kind"] == "solo_grafica"], "ninguna ficha leída")
    except FundsError as ex:
        take("BBVA", [], ex)

    # ETF costs and names
    etf, errs = etf_costs()
    for e in errs:
        keep("costos ETF", e)
    if not etf:
        etf = prev.get("etf") or {}
    else:
        doc["sources"]["etf"] = today.isoformat()
    analysis, pairs, codes = analyze(ports, rows)
    etf_tickers = {h["emisora"] for f in ports for h in f["holdings"] if not h["grouped"] and h.get("bucket") == "ETFs"}
    names = dict(prev.get("etf_names") or {})
    try:
        names.update(etf_names(etf_tickers - set(names)))
    except (FundsError, scan.ScanError):
        pass
    frows = fee_rows(analysis, ports, fees, reps, etf, codes)
    doc.update(portfolios=ports, analysis=analysis, pairs=pairs, fees=fees, reps=reps, sura_series=sura_ser,
               etf={k: v for k, v in etf.items() if k in etf_tickers}, etf_names={k: v for k, v in names.items()
                                                                                  if k in etf_tickers},
               fee_rows=frows, access=access(frows, fees, sura_ser), trade_pct=TRADE_PCT,
               ratings=ratings)
    log("portfolios: %s; fees: %d series; ETF costs: %d" % (
        ", ".join("%s %d" % (op, sum(1 for f in ports if f["op"] == op)) for op in ("GBM", "Sura", "Valmex", "BBVA")),
        len(fees), len(doc["etf"])))
    return doc


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build the Mexican funds data (returns, portfolios, fees).")
    ap.add_argument("--out", default="fondos.json")
    a = ap.parse_args(argv)
    doc = build(None, datetime.date.today())
    with open(a.out, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False)
    print("%s: %d funds with returns, %d portfolios, %d fee rows, problems: %s" % (
        a.out, len(doc["returns"]["rows"]), len(doc["portfolios"]), len(doc["fee_rows"]), doc["problems"] or "none"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
