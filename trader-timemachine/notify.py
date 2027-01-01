#!/usr/bin/env python3
"""Alerts by Telegram and email for the signals that held up: crypto entries and insider purchases.
Standard library only. Messages are in Spanish. Run after dashboard.py and insider_panel.py.

    python3 notify.py --site site --state site/alerts-state.json            # send what is new
    python3 notify.py --site site --state s.json --dry-run                  # print instead of sending
    python3 notify.py --failure "the panel run failed"                      # a failure notice
    python3 notify.py --test                                                # one test message

What it sends, each thing once (the state file remembers what went out):
  crypto    a coin that ENTERS the CONFIRM verdict inside the cap of open positions (dashboard.json):
            entry, stop, target, the measured probability, and the risk per trade (not again while it stays)
  insider   an open-market purchase by insiders of a large stock (insider-log.json) of $1M or more,
            or by two or more insiders at once: marked "in observation"
  dividends a heads-up 21 days before a Mexican company's usual ex-dividend window when its usual payment
            is 2 % of the price or more, and each paper trade of the rule when it opens and closes
            (dividendos.json from dividend_panel.py)
  summary   once a day on the first run after 00:00 UTC (the crypto day's close): verdicts, new
            purchases, geopolitical risk, the forward record
  failure   with --failure, when the scheduled run breaks
  partial   with --partial STEPS, when a step that does not stop the panel fails (once a day per step)
The first run, with no state, records the signals already there WITHOUT sending them, so nobody gets a
flood; it still sends the day's summary (one message).

Recipients and credentials come only from environment variables (repository secrets), never files:
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_IDS (comma-separated chat ids: people or a group)
  SMTP_HOST, SMTP_PORT (465 = SSL, else STARTTLS), SMTP_USER, SMTP_PASSWORD, ALERT_EMAILS (comma-separated),
  ALERT_FROM (optional, defaults to SMTP_USER), PANEL_URL (optional, the link in every message)
A channel without its variables is skipped. Not financial advice.
"""

import argparse
import datetime
import json
import os
import re
import smtplib
import ssl
import sys
import urllib.error
import urllib.request
from email.message import EmailMessage

INSIDER_MIN_VALUE = 1e6
VERDICT_ES = {"CONFIRM": "CONFIRMAR", "WAIT": "ESPERAR", "REJECT": "RECHAZAR"}
ROLE_ES = {"ceo_cfo": "CEO/CFO", "officer": "directivo", "director": "consejero", "owner": "accionista 10 %"}
FOOT = "No es asesoría financiera. Revisa el panel antes de decidir."
DEFAULT_URL = "https://giceapublicidad-cpu.github.io/day-trader-skill/"
MX_OFFSET = datetime.timedelta(hours=-6)          # Mexico City, UTC-6 all year
STEP_ES = {"funds": "páginas de fondos", "summary": "resumen para decidir y pruebas de confianza",
           "alerts": "alertas", "odds": "probabilidades"}


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def money(x):
    if x is None:
        return "n/d"
    if x >= 1e6:
        return "%.1f M" % (x / 1e6)
    if x >= 1000:
        return "{:,.0f}".format(x)
    if x >= 1:
        return "{:,.2f}".format(x)
    return "{:.4f}".format(x)


# ---------------------------------------------------------------- what is new

def crypto_alerts(dash):
    """[(key, text)] for each coin to CONFIRM inside the position cap."""
    out = []
    if not dash:
        return out
    risk = dash.get("risk_pct", 0.5)
    for c in dash.get("coins", []):
        if c.get("verdict") != "CONFIRM" or not c.get("slot"):
            continue
        p, m = c["plan"], c.get("measured") or {}
        prob = ""
        if m.get("p_up") is not None:
            ci = m.get("p_up_ci95") or [None, None]
            prob = "Con esa puntuación, en la validación subió a %d días el %.0f %%%s (media %+.1f %%).\n" % (
                m.get("horizon") or 10, 100 * m["p_up"],
                " [%.0f-%.0f]" % (100 * ci[0], 100 * ci[1]) if ci[0] is not None else "", m.get("mean_return") or 0)
        text = ("🟢 CRIPTO: %s (%s) pasa a CONFIRMAR\n"
                "Entrada ~%s · Stop %s (-%.1f %%) · Objetivo %s · ratio 1:2 · salida a los %d días si no toca ninguno.\n"
                "%sArriesga como máximo %.2f %% de tu capital; máximo %d posiciones abiertas.\n"
                % (c.get("name", c["symbol"]), c["symbol"], money(p["entry"]), money(p["stop"]),
                   p.get("risk_pct_of_price") or 0, money(p["target"]), (dash.get("rules") or {}).get("max_hold", 10),
                   prob, risk, dash.get("max_open", 3)))
        out.append(("crypto:%s:%s" % (c["symbol"], c.get("date")), text))
    return out


def insider_alerts(log):
    """[(key, text)] for purchases of $1M or more, or by two or more insiders."""
    out = []
    if not log:
        return out
    for e in log.get("events", []):
        many = len(e.get("insiders") or []) >= 2
        if e.get("value", 0) < INSIDER_MIN_VALUE and not many:
            continue
        who = ", ".join(sorted({ROLE_ES.get(r, r) for _, r in e.get("insiders") or []}))
        ent = e.get("entry")
        text = ("🔵 DIRECTIVOS (en observación): %s, %s\n"
                "Compra con dinero propio de %s USD por %s%s, publicada el %s.%s\n"
                "En el backtest estas compras superaron al mercado ~+0,5 %% a 20 sesiones y ~+1,1 %% a 60, con años "
                "malos.%s\n"
                % (e["symbol"], e.get("issuer", "")[:40], money(e.get("value")), who,
                   " (%d a la vez)" % len(e["insiders"]) if many else "", e["filed"],
                   " Entrada de referencia: %s (apertura del %s)." % (money(ent["price"]), ent["date"]) if ent else "",
                   " ⚠️ Riesgo geopolítico ALTO ese día: en el backtest rindieron peor."
                   if e.get("gpr_high") else ""))
        out.append(("insider:%s:%s" % (e["symbol"], e["filed"]), text))
    return out


BASE_NAMES = {"SPY": "S&P 500", "EFA": "desarrollados sin EE. UU.", "EEM": "emergentes", "NAFTRAC.MX": "NAFTRAC",
              "IEF": "bonos EE. UU.", "GLD": "oro", "DBC": "materias primas", "CETES": "CETES"}
MONTHS_ES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
             "noviembre", "diciembre"]


def base_mix(w):
    if not w:
        return "sin datos"
    order = sorted(w.items(), key=lambda x: (-x[1], x[0]))      # largest first; ties by name
    return ", ".join("%.0f %% %s" % (v * 100, BASE_NAMES.get(a, a)) for a, v in order)


def base_alert(base, previous):
    """The text announcing this month's base-layer decision, or None when it did not change."""
    if not base or not base.get("choice") or base["choice"] == (previous or {}).get("choice"):
        return None
    n = base["now"]
    y, m = n["month"].split("-")
    before = (previous or {}).get("now") or {}

    def line(rule, label):
        was = before.get(rule)
        changed = was is not None and was != n.get(rule)
        return "%s: %s%s" % (label, base_mix(n.get(rule)), " (antes: %s)" % base_mix(was) if changed else "")
    return ("🟣 CAPA BASE · %s de %s\n%s\n%s\n"
            "Se decide con el cierre del mes; investigación en papel, ninguna regla superó a CETES con consistencia.\n"
            % (MONTHS_ES[int(m) - 1], y, line("trend_4", "Tendencia 4 activos"), line("dual_momentum", "Momentum dual")))


MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]


def _fecha(iso):
    d = datetime.date.fromisoformat(iso)
    return "%d %s" % (d.day, MESES[d.month - 1])


def dividend_alerts(div, today):
    """[(key, text)]: a heads-up before each qualifying seasonal window, and each paper trade's
    opening and closing (dividendos.json). Keys make each one go out once."""
    if not div:
        return []
    out = []
    hold, also, need = div.get("hold", 7), div.get("also", 20), div.get("min_yield", 2.0)
    for w in div.get("calendar", []):
        start, end = datetime.date.fromisoformat(w["from"]), datetime.date.fromisoformat(w["to"])
        if w["yield_pct"] < need or end < today or (start - today).days > 21:
            continue
        name = w["symbol"].replace(".MX", "")
        out.append(("div:season:%s:%s" % (w["symbol"], w["from"]),
                    "💰 DIVIDENDO PRÓXIMO · %s\nSuele separar su dividendo entre el %s y el %s (antes: %s). Dividendo "
                    "habitual %.2f, %.1f %% del precio.\nRegla en papel: comprar al cierre del día hábil anterior a la "
                    "fecha ex y vender %d días después. Confirma la fecha exacta en su aviso de derechos (BMV o tu casa "
                    "de bolsa).\n" % (name, _fecha(w["from"]), _fecha(w["to"]), ", ".join("%s %s" % (_fecha(p), p[:4]) for p in w["past"]),
                                      w["usual"], w["yield_pct"], hold)))
    for t in div.get("ledger", {}).get("trades", []):
        name = t["symbol"].replace(".MX", "")
        out.append(("div:open:%s" % t["id"],
                    "📒 PAPEL · DIVIDENDOS · %s\nFecha ex %s, dividendo %.2f (%.1f %%). Compra en papel al cierre del %s: "
                    "%.2f. Venta en papel %d días después (y %d para comparar).\n"
                    % (name, _fecha(t["ex"]), t["dividend"], t["yield_pct"], _fecha(t["buy_date"]), t["buy"], hold, also)))
        c = t.get("closed", {}).get(str(hold))
        if c:
            out.append(("div:close:%s:%d" % (t["id"], hold),
                        "📒 PAPEL · CERRADA · %s\nCompra %.2f (%s), venta %.2f (%s): %+.2f %% neto de comisiones e "
                        "impuestos. En los mismos días: NAFTRAC %s, CETES %+.2f %%.\n"
                        % (name, t["buy"], _fecha(t["buy_date"]), c["sell"], _fecha(c["sell_date"]), c["net_pct"],
                           "-" if c["naftrac_pct"] is None else "%+.1f %%" % c["naftrac_pct"], c["cetes_pct"])))
    return out


def summary_text(dash, log, now, base=None, div=None):
    lines = ["📊 Resumen diario · %s (hora de Ciudad de México)" % (now + MX_OFFSET).strftime("%Y-%m-%d %H:%M")]
    if dash:
        counts = {}
        for c in dash.get("coins", []):
            counts[c["verdict"]] = counts.get(c["verdict"], 0) + 1
        lines.append("Cripto: %s." % ", ".join("%d %s" % (n, VERDICT_ES.get(v, v)) for v, n in sorted(counts.items())))
        chk = dash.get("data_check") or {}
        if chk.get("behind"):
            lines.append("⚠️ Datos atrasados: Yahoo %s la vela del %s para %d de %d criptomonedas; las señales usan "
                         "el cierre del %s." % ("publicó vacía" if chk.get("expected") in (chk.get("yahoo_empty") or [])
                                                else "todavía no publica", chk.get("expected"), len(chk["behind"]),
                                                len(dash.get("coins", [])), min(chk["behind"].values())))
        if chk.get("filled"):
            days = sorted({d for ds in chk["filled"].values() for d in ds})
            lines.append("ℹ️ Yahoo publicó vacía la vela del %s; se reconstruyó con sus velas de 1 hora (%d de %d "
                         "criptomonedas)." % (", ".join(days), len(chk["filled"]), len(dash.get("coins", []))))
        conf = [c["symbol"] for c in dash.get("coins", []) if c["verdict"] == "CONFIRM"]
        lines.append("Señales de entrada: %s." % (", ".join(conf) if conf else "ninguna (no operar también es una decisión)"))
        bt = dash.get("btc_trend") or {}
        if bt:
            lines.append("Bitcoin %s USD, %s de su media de 50 días." % (money(bt.get("price")),
                                                                     "por encima" if bt.get("above_50") else "por debajo"))
    if log:
        day = (now - datetime.timedelta(days=1)).date().isoformat()
        new = [e for e in log.get("events", []) if e["filed"] >= day]
        lines.append("Directivos: %d compras nuevas publicadas desde ayer." % len(new))
        g = log.get("geo") or {}
        if g:
            lines.append("Riesgo geopolítico: %s (media 30 días %s)." % ("ALTO" if g.get("high") else "normal", g.get("gpr30")))
        done = [e["out"]["60"]["excess"] for e in log.get("events", []) if "60" in e.get("out", {})]
        d20 = [e["out"]["20"]["excess"] for e in log.get("events", []) if "20" in e.get("out", {})]
        if d20:
            lines.append("Registro: %d compras con 20 sesiones cumplidas, media %+.2f %% frente al S&P 500%s." % (
                len(d20), sum(d20) / len(d20), "; %d con 60, media %+.2f %%" % (len(done), sum(done) / len(done))
                if done else ""))
    if base and base.get("now"):
        lines.append("Capa base (%s): tendencia 4 activos %s." % (base["now"]["month"], base_mix(base["now"].get("trend_4"))))
    if div:
        need = div.get("min_yield", 2.0)
        nxt = [w for w in div.get("calendar", []) if w["yield_pct"] >= need]
        open_ = [t for t in div.get("ledger", {}).get("trades", []) if str(div.get("hold", 7)) not in t.get("closed", {})]
        lines.append("Dividendos: %s; %d operaciones abiertas en papel." % (
            "próxima ventana %s (%s, %.1f %%)" % (nxt[0]["symbol"].replace(".MX", ""), _fecha(nxt[0]["from"]),
                                                 nxt[0]["yield_pct"]) if nxt else "ninguna ventana próxima", len(open_)))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- channels

def env_list(name):
    return [x.strip() for x in os.environ.get(name, "").split(",") if x.strip()]


def clean_token(token):
    """The token as BotFather gives it (123456789:ABC...). Tolerates what people paste by mistake:
    spaces, quotes, and the "bot" prefix copied from an api.telegram.org/bot... address."""
    t = (token or "").strip().strip("'\"").strip()
    t = t.replace("\uff1a", ":").replace("\ufe55", ":")      # phone keyboards: a full-width colon
    # a whole api.telegram.org/bot<token>/getUpdates address, or the token inside a longer text;
    # failing that, the same once spaces and line breaks are taken out
    for candidate in (t, re.sub(r"\s+", "", t)):
        m = re.search(r"(\d{5,}:[A-Za-z0-9_-]{20,})", candidate)
        if m:
            return m.group(1)
    t = re.sub(r"\s+", "", t)
    if t.lower().startswith("bot") and ":" in t and t[3:4].isdigit():
        t = t[3:]
    return t


def token_shape(token):
    """A description of what is saved that does not reveal it: lengths and kinds of characters only."""
    head, colon, tail = token.partition(":")
    odd = sorted({"U+%04X" % ord(c) for c in token if not (c.isascii() and (c.isalnum() or c in "_-:"))})
    return ("%d characters; %s; %d before it (%s); %d after it%s" % (
        len(token), "a colon" if colon else "NO colon", len(head), "all digits" if head.isdigit() else "not all digits",
        len(tail), "; unusual characters: %s" % ", ".join(odd[:5]) if odd else ""))


def token_problem(token):
    head, _, tail = token.partition(":")
    if not head.isdigit() or len(tail) < 20:
        if token.isdigit():
            return ("TELEGRAM_BOT_TOKEN holds only digits: it looks like a chat id. Are TELEGRAM_BOT_TOKEN and "
                    "TELEGRAM_CHAT_IDS swapped?")
        return ("the token does not look like 123456789:ABC... (check TELEGRAM_BOT_TOKEN). What is saved has %s"
                % token_shape(token))
    return None


def send_telegram(text, token=None, chats=None, opener=None):
    token = clean_token(token or os.environ.get("TELEGRAM_BOT_TOKEN", ""))
    chats = chats if chats is not None else [c.strip().strip("'\"") for c in env_list("TELEGRAM_CHAT_IDS")]
    if not token or not chats:
        return []
    bad = token_problem(token)
    if bad:
        return ["telegram: %s" % bad]
    opener = opener or urllib.request.urlopen
    errors = []
    for chat in chats:
        body = json.dumps({"chat_id": chat, "text": text, "disable_web_page_preview": True}).encode("utf-8")
        req = urllib.request.Request("https://api.telegram.org/bot%s/sendMessage" % token, data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with opener(req, timeout=30) as r:
                r.read()
        except urllib.error.HTTPError as e:
            # Telegram says why: 404 = the token is not a bot's, 400 chat not found, 403 never started
            try:
                why = json.loads(e.read().decode("utf-8", "replace")).get("description", "")
            except (ValueError, OSError):
                why = ""
            hint = {404: "the token is not valid", 400: "check the chat id", 403: "press Start on the bot first"}
            errors.append("telegram chat %s: HTTP %s %s (%s)" % (chat, e.code, why, hint.get(e.code, "")))
        except (urllib.error.URLError, OSError) as e:
            errors.append("telegram chat %s: %s" % (chat, e))
    return errors


def send_email(subject, text, smtp_factory=None):
    host, user, pw = os.environ.get("SMTP_HOST", ""), os.environ.get("SMTP_USER", ""), os.environ.get("SMTP_PASSWORD", "")
    to = env_list("ALERT_EMAILS")
    if not host or not user or not pw or not to:
        return []
    port = int(os.environ.get("SMTP_PORT", "465") or 465)
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ.get("ALERT_FROM") or user
    msg["To"] = os.environ.get("ALERT_FROM") or user          # recipients go in Bcc: nobody sees the list
    msg["Bcc"] = ", ".join(to)
    msg.set_content(text)
    try:
        if smtp_factory:
            s = smtp_factory(host, port)
        elif port == 465:
            s = smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=30)
        else:
            s = smtplib.SMTP(host, port, timeout=30)
            s.starttls(context=ssl.create_default_context())
        s.login(user, pw)
        s.send_message(msg)
        s.quit()
    except (smtplib.SMTPException, OSError) as e:
        return ["email: %s" % e]
    return []


def channels():
    """What is configured, without revealing it: {"telegram": number of chats, "email": number of addresses}.
    A channel missing a piece counts as 0 and the missing pieces are named."""
    tg = len(env_list("TELEGRAM_CHAT_IDS")) if os.environ.get("TELEGRAM_BOT_TOKEN", "").strip() else 0
    em = len(env_list("ALERT_EMAILS")) if all(os.environ.get(k, "").strip() for k in
                                              ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD")) else 0
    missing = []
    if not tg:
        missing += [k for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_IDS") if not os.environ.get(k, "").strip()]
    return {"telegram": tg, "email": em, "missing": missing}


def describe(ch):
    parts = []
    if ch["telegram"]:
        parts.append("Telegram (%d chat%s)" % (ch["telegram"], "" if ch["telegram"] == 1 else "s"))
    if ch["email"]:
        parts.append("email (%d address%s)" % (ch["email"], "" if ch["email"] == 1 else "es"))
    return " and ".join(parts) or "no channel"


def deliver(subject, text, dry_run=False, say=print):
    url = os.environ.get("PANEL_URL") or DEFAULT_URL
    body = "%s\nPanel: %s\n%s" % (text.rstrip(), url, FOOT)
    if dry_run:
        say("---- %s\n%s" % (subject, body))
        return []
    ch = channels()
    errors = send_telegram(body) + send_email(subject, body)
    tg_bad = sum(1 for x in errors if x.startswith("telegram"))
    em_bad = sum(1 for x in errors if x.startswith("email"))
    ok = dict(ch, telegram=max(0, ch["telegram"] - tg_bad), email=0 if em_bad else ch["email"])
    say("Sent \"%s\" to %s%s." % (subject, describe(ok), "; %d failed" % len(errors) if errors else ""))
    return errors


def warn(text):
    """A yellow annotation on the GitHub run page (plain text elsewhere)."""
    print("::warning title=Alertas::%s" % text.replace("\n", " "))


def stale(dash, now, hours):
    """None when the published panel is fresh, else why it is not."""
    if not dash or not dash.get("created_at"):
        return "No se encontró el panel publicado."
    try:
        made = datetime.datetime.strptime(dash["created_at"], "%Y-%m-%d %H:%M UTC")
    except ValueError:
        return "No se pudo leer la fecha del panel (%s)." % dash["created_at"]
    age = (now - made).total_seconds() / 3600.0
    if age > hours:
        return "El panel no se actualiza desde hace %.0f horas (última versión: %s)." % (age, dash["created_at"])
    return None


def sample_messages(dash, log, now):
    """One example of each alert from today's real data, marked as an EXAMPLE (not a signal)."""
    tag = "🧪 EJEMPLO (no es una señal real: así se verá cuando ocurra)\n"
    out = []
    if dash and dash.get("coins"):
        best = sorted(dash["coins"], key=lambda c: -(c.get("score") if c.get("score") is not None else -9))[0]
        fake = dict(best, verdict="CONFIRM", slot=True)
        for _, t in crypto_alerts(dict(dash, coins=[fake])):
            out.append(("Ejemplo: señal cripto", tag + t + "(Hoy su veredicto real es %s.)\n"
                        % VERDICT_ES.get(best.get("verdict"), best.get("verdict"))))
    if log:
        ins = insider_alerts(log)
        if ins:
            latest = sorted(ins, key=lambda kt: kt[0].split(":")[2])[-1]
            out.append(("Ejemplo: compra de directivos", tag + latest[1]))
    out.append(("Ejemplo: resumen diario", tag + summary_text(dash, log, now)))
    return out


# ---------------------------------------------------------------- run

def run(site, state_path, now, dry_run=False, say=print):
    dash = _load_json(os.path.join(site, "dashboard.json"))
    log = _load_json(os.path.join(site, "insider-log.json"))
    base = _load_json(os.path.join(site, "base.json"))
    div = _load_json(os.path.join(site, "dividendos.json"))
    state = _load_json(state_path)
    first = state is None
    state = state or {"sent": [], "last_summary": None}
    sent = set(state["sent"])
    # crypto: announce a coin when it ENTERS the confirmed set, not every day it stays there
    active = set(state.get("crypto_active", []))
    crypto = crypto_alerts(dash)
    now_active = {k.split(":")[1] for k, _ in crypto}
    new = [(k, t) for k, t in crypto if k.split(":")[1] not in active]
    new += [(k, t) for k, t in insider_alerts(log) if k not in sent]
    new += [(k, t) for k, t in dividend_alerts(div, now.date()) if k not in sent]
    errors = []
    ch = channels()
    if not dry_run and not ch["telegram"] and not ch["email"]:
        warn("No alert channel is configured (missing: %s): nothing is sent." % ", ".join(ch["missing"]))
    if first:
        say("First run: %d existing signals recorded, none sent." % len(new))
    else:
        for k, t in new:
            subject = ("Señal cripto" if k.startswith("crypto:") else "Dividendos" if k.startswith("div:")
                       else "Compra de directivos")
            errors += deliver(subject, t, dry_run, say)
    sent.update(k for k, _ in new)
    btxt = base_alert(base, state.get("base"))
    if btxt:                                    # once a month at most: only when the decision changes
        errors += deliver("Capa base", btxt, dry_run, say)
        state["base"] = {"choice": base["choice"], "now": {r: base["now"].get(r) for r in ("month", "trend_4",
                                                                                          "dual_momentum")}}
    today = now.date().isoformat()
    if state.get("last_summary") != today:      # one summary a day, also on the first run (one message)
        errors += deliver("Resumen diario", summary_text(dash, log, now, base, div), dry_run, say)
        state["last_summary"] = today
    state["sent"] = sorted(sent)[-5000:]
    if dash is not None:
        state["crypto_active"] = sorted(now_active)
    state["updated"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    d = os.path.dirname(state_path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(state_path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=1)
    return {"new": 0 if first else len(new), "recorded": len(new), "errors": errors, "first": first}


def partial(steps, state_path, now, dry_run=False):
    """Notice for steps that failed without stopping the panel (continue-on-error). Each step at most once a
    Mexico City day; the state file remembers it."""
    state = _load_json(state_path) or {"sent": [], "last_summary": None}
    day = (now + MX_OFFSET).date().isoformat()
    done = state.get("partial") or {}
    new = [x for x in steps if done.get(x) != day]
    errors = []
    if new:
        names = ", ".join(STEP_ES.get(x, x) for x in new)
        errors = deliver("⚠️ Parte del panel falló", "⚠️ La actualización terminó, pero falló: %s.\nEsas páginas "
                         "muestran su versión anterior; lo demás está al día. Revisa la pestaña Actions de GitHub. "
                         "(Se avisa una vez al día por cada parte.)" % names, dry_run)
        for x in new:
            done[x] = day
        state["partial"] = done
        with open(state_path, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=1)
    for x in steps:
        warn("Step failed: %s" % STEP_ES.get(x, x))
    return new, errors


def main(argv=None):
    ap = argparse.ArgumentParser(description="Alerts by Telegram and email (trader-timemachine).")
    ap.add_argument("--site", default="trader/site")
    ap.add_argument("--state", default="trader/site/alerts-state.json")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--failure", metavar="TEXT", help="send a failure notice and stop")
    ap.add_argument("--test", action="store_true", help="send one test message and stop")
    ap.add_argument("--watchdog", metavar="HOURS", type=float,
                    help="send a notice if the published panel (--site) is older than HOURS")
    ap.add_argument("--stale", metavar="HOURS", type=float,
                    help="exit 1 (and send nothing) if the published panel (--site) is older than HOURS")
    ap.add_argument("--samples", action="store_true", help="send one EXAMPLE of each alert from today's data")
    ap.add_argument("--partial", metavar="STEPS", help="comma-separated steps that failed without stopping the run")
    ap.add_argument("--now")
    a = ap.parse_args(argv)
    now = (datetime.datetime.strptime(a.now, "%Y-%m-%d %H:%M") if a.now
           else datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None))
    if a.stale:
        problem = stale(_load_json(os.path.join(a.site, "dashboard.json")), now, a.stale)
        print("Stale check (%g h): %s." % (a.stale, problem or "the panel is fresh"))
        return 1 if problem else 0
    if a.watchdog:
        problem = stale(_load_json(os.path.join(a.site, "dashboard.json")), now, a.watchdog)
        errors = deliver("⚠️ El panel no se actualiza", "⚠️ %s\nEl vigilante ya pidió otra actualización "
                         "automáticamente y no ha terminado. Revisa la pestaña Actions de GitHub: la tarea "
                         "\"Panel cripto\" no está terminando bien o GitHub no la está iniciando." % problem,
                         a.dry_run) if problem else []
        print("Watchdog: %s." % (problem or "the panel is fresh"))
    elif a.failure:
        errors = deliver("⚠️ Fallo del panel", "⚠️ La actualización automática falló: %s\nEl panel muestra la "
                         "última versión buena. Revisa la pestaña Actions de GitHub." % a.failure, a.dry_run)
    elif a.partial is not None:
        steps = [x.strip() for x in a.partial.split(",") if x.strip()]
        new, errors = partial(steps, a.state, now, a.dry_run) if steps else ([], [])
        print("Partial failure: %s; notice sent for %s." % (", ".join(steps) or "none", ", ".join(new) or "none"))
    elif a.samples:
        errors = []
        for subject, text in sample_messages(_load_json(os.path.join(a.site, "dashboard.json")),
                                             _load_json(os.path.join(a.site, "insider-log.json")), now):
            errors += deliver(subject, text, a.dry_run)
    elif a.test:
        ch = channels()
        if not a.dry_run and not ch["telegram"] and not ch["email"]:
            print("::error title=Alertas::No alert channel is configured (missing: %s)." % ", ".join(ch["missing"]))
            return 1
        errors = deliver("Prueba de alertas", "✅ Prueba: las alertas del panel llegan a este canal.", a.dry_run)
        for x in errors:
            print("::error title=Alertas::%s" % x)
        return 1 if errors else 0                        # a failed test must show as failed
    else:
        res = run(a.site, a.state, now, a.dry_run)
        print("Alerts: %d sent, %d recorded%s." % (res["new"], res["recorded"], " (first run)" if res["first"] else ""))
        errors = res["errors"]
    for x in errors:
        print("notify.py: %s" % x, file=sys.stderr)
        warn(x)
    return 0                                             # an alert that fails must not fail the panel


if __name__ == "__main__":
    sys.exit(main())
