import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout

from _load import load

nt = load("trader-timemachine", "notify")
KEYS = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_IDS", "SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD",
        "ALERT_EMAILS", "ALERT_FROM", "PANEL_URL")


def coin(sym, verdict="WAIT", slot=None):
    c = {"symbol": sym, "name": sym, "verdict": verdict, "date": "2026-12-01", "close": 10.0,
         "plan": {"entry": 10.0, "stop": 9.0, "target": 12.0, "risk_pct_of_price": 10.0},
         "measured": {"p_up": 0.52, "p_up_ci95": [0.43, 0.61], "mean_return": 2.8, "horizon": 10}}
    if slot is not None:
        c["slot"] = slot
    return c


def event(sym, value, n=1, filed="2026-11-30", roles=("director",)):
    return {"symbol": sym, "issuer": sym + " Inc", "filed": filed, "value": value,
            "insiders": [["P%d" % k, roles[k % len(roles)]] for k in range(n)], "entry": None, "out": {}}


class Messages(unittest.TestCase):
    def test_crypto_only_confirm_inside_the_cap(self):
        dash = {"risk_pct": 0.5, "max_open": 3, "rules": {"max_hold": 10},
                "coins": [coin("AAA", "CONFIRM", True), coin("BBB", "CONFIRM", False), coin("CCC", "WAIT")]}
        out = nt.crypto_alerts(dash)
        self.assertEqual([k for k, _ in out], ["crypto:AAA:2026-12-01"])
        self.assertIn("CONFIRMAR", out[0][1])
        self.assertIn("Stop 9.00", out[0][1])
        self.assertIn("52 % [43-61]", out[0][1])
        self.assertEqual(nt.crypto_alerts(None), [])

    def test_insider_thresholds(self):
        log = {"events": [event("BIG", 2e6), event("TWO", 5e4, n=2), event("SMALL", 5e4),
                          dict(event("GEO", 3e6), gpr_high=True)]}
        out = dict(nt.insider_alerts(log))
        self.assertEqual(sorted(k.split(":")[1] for k in out), ["BIG", "GEO", "TWO"])
        self.assertIn("en observación", out["insider:BIG:2026-11-30"])
        self.assertIn("2 a la vez", out["insider:TWO:2026-11-30"])
        self.assertIn("Riesgo geopolítico ALTO", out["insider:GEO:2026-11-30"])


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.site = os.path.join(self.tmp, "site")
        os.makedirs(self.site)
        self.state = os.path.join(self.tmp, "state.json")
        self.saved = {k: os.environ.pop(k, None) for k in KEYS}

    def tearDown(self):
        shutil.rmtree(self.tmp)
        for k, v in self.saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v

    def write(self, dash, log):
        with open(os.path.join(self.site, "dashboard.json"), "w") as fh:
            json.dump(dash, fh)
        with open(os.path.join(self.site, "insider-log.json"), "w") as fh:
            json.dump(log, fh)

    def go(self, when):
        msgs = []
        res = nt.run(self.site, self.state, datetime.datetime.strptime(when, "%Y-%m-%d %H:%M"), dry_run=True,
                     say=msgs.append)
        return res, [m for m in msgs if m.startswith("----")]

    def test_first_run_seeds_then_only_news_once(self):
        self.write({"coins": [coin("AAA", "CONFIRM", True)]}, {"events": [event("BIG", 2e6)]})
        res, msgs = self.go("2026-12-01 00:20")
        self.assertTrue(res["first"])
        self.assertEqual(len(msgs), 1)                               # first run: only the day's summary
        self.assertIn("Resumen diario", msgs[0])
        res, msgs = self.go("2026-12-01 04:20")
        self.assertEqual(msgs, [])                                   # nothing new
        # a new coin enters, AAA stays, a new purchase: two messages, no summary (already done today)
        self.write({"coins": [coin("AAA", "CONFIRM", True), coin("BBB", "CONFIRM", True)]},
                   {"events": [event("BIG", 2e6), event("NEW", 3e6, filed="2026-12-01")]})
        res, msgs = self.go("2026-12-01 08:20")
        self.assertEqual(len(msgs), 2)
        self.assertTrue(any("BBB" in m for m in msgs) and any("NEW" in m for m in msgs))
        self.assertFalse(any("AAA" in m for m in msgs))
        # the next day: a summary, and AAA staying confirmed is still not repeated
        res, msgs = self.go("2026-12-02 00:20")
        self.assertEqual(len(msgs), 1)
        self.assertIn("Resumen diario", msgs[0])
        self.assertIn("2 CONFIRMAR", msgs[0])
        # AAA leaves and comes back: announced again
        self.write({"coins": [coin("AAA", "WAIT")]}, {"events": []})
        self.go("2026-12-02 04:20")
        self.write({"coins": [coin("AAA", "CONFIRM", True)]}, {"events": []})
        res, msgs = self.go("2026-12-02 08:20")
        self.assertEqual(len(msgs), 1)
        self.assertIn("AAA", msgs[0])

    def test_channels_and_that_nothing_breaks_the_panel(self):
        sent = []

        class Resp(object):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b"{}"

        def opener(req, timeout=0):
            sent.append(json.loads(req.data.decode("utf-8")))
            if len(sent) == 2:
                raise OSError("network down")
            return Resp()
        errs = nt.send_telegram("hola", token="123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ", chats=["1", "2"], opener=opener)
        self.assertEqual([s["chat_id"] for s in sent], ["1", "2"])
        self.assertEqual(len(errs), 1)
        self.assertEqual(nt.send_telegram("x", token="", chats=["1"]), [])      # not configured: skipped

        mails = []

        class FakeSMTP(object):
            def __init__(self, host, port):
                self.where = (host, port)

            def login(self, u, p):
                mails.append(("login", u))

            def send_message(self, msg):
                mails.append(("msg", msg["Subject"], msg["Bcc"], msg["To"]))

            def quit(self):
                pass
        self.assertEqual(nt.send_email("s", "t", smtp_factory=FakeSMTP), [])  # no settings: skipped
        os.environ.update({"SMTP_HOST": "mail.example.com", "SMTP_USER": "me@example.com", "SMTP_PASSWORD": "x",
                           "ALERT_EMAILS": "a@example.com, b@example.com"})
        self.assertEqual(nt.send_email("Asunto", "texto", smtp_factory=FakeSMTP), [])
        self.assertEqual(mails[-1], ("msg", "Asunto", "a@example.com, b@example.com", "me@example.com"))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(nt.main(["--site", self.site, "--state", self.state, "--dry-run"]), 0)



class Token(unittest.TestCase):
    def test_what_people_paste(self):
        good = "123456789:ABCdefGHIjklMNOpqrSTUvwxYZ_123"
        for pasted in (good, " %s\n" % good, '"%s"' % good, "bot" + good, "Bot" + good,
                       "https://api.telegram.org/bot%s/getUpdates" % good, "token: %s ok" % good):
            self.assertEqual(nt.clean_token(pasted), good)
        self.assertIsNone(nt.token_problem(good))
        self.assertIsNotNone(nt.token_problem("abc"))
        self.assertIn("swapped", nt.token_problem("9211385019"))
        self.assertEqual(nt.clean_token("123456789\uff1aABCdefGHIjklMNOpqrSTUvwxYZ_123"), good)   # full-width colon
        self.assertEqual(nt.clean_token("123456789:ABCdefGHIjkl MNOpqrSTUvwxYZ_123"), good)       # a space inside
        shape = nt.token_problem("@panel_gicea_bot")
        self.assertIn("16 characters; NO colon", shape)
        self.assertNotIn("panel", shape)                                                            # never the value
        self.assertIn("unusual characters: U+0040", shape)
        self.assertIsNotNone(nt.token_problem("123456789:short"))
        errs = nt.send_telegram("x", token="not-a-token", chats=["1"], opener=lambda *a, **k: None)
        self.assertEqual(len(errs), 1)
        self.assertIn("does not look like", errs[0])


class Samples(unittest.TestCase):
    def test_one_example_of_each_marked_as_such(self):
        dash = {"risk_pct": 0.5, "max_open": 3, "coins": [dict(coin("AAA"), score=0.2), dict(coin("BBB"), score=-0.1)]}
        log = {"events": [event("OLD", 2e6, filed="2026-11-01"), event("NEW", 3e6, filed="2026-11-29")]}
        msgs = nt.sample_messages(dash, log, datetime.datetime(2026, 12, 1, 12, 0))
        self.assertEqual([s for s, _ in msgs], ["Ejemplo: señal cripto", "Ejemplo: compra de directivos",
                                                "Ejemplo: resumen diario"])
        self.assertTrue(all(t.startswith("🧪 EJEMPLO") for _, t in msgs))
        self.assertIn("AAA", msgs[0][1])                       # the best score today
        self.assertIn("Hoy su veredicto real es ESPERAR", msgs[0][1])
        self.assertIn("NEW", msgs[1][1])                       # the latest highlighted purchase
        self.assertEqual(len(nt.sample_messages(None, None, datetime.datetime(2026, 12, 1))), 1)


class Watchdog(unittest.TestCase):
    def test_stale(self):
        now = datetime.datetime(2026, 12, 2, 12, 0)
        self.assertIsNone(nt.stale({"created_at": "2026-12-02 08:15 UTC"}, now, 9))
        self.assertIn("34 horas", nt.stale({"created_at": "2026-12-01 01:52 UTC"}, now, 9))
        self.assertIn("No se encontró", nt.stale(None, now, 9))
        self.assertIn("No se pudo leer", nt.stale({"created_at": "ayer"}, now, 9))

    def test_stale_exit_code_starts_a_restart_and_sends_nothing(self):
        site = tempfile.mkdtemp()
        try:
            with open(os.path.join(site, "dashboard.json"), "w") as fh:
                json.dump({"created_at": "2026-12-02 05:00 UTC"}, fh)
            self.assertEqual(nt.main(["--stale", "5", "--site", site, "--now", "2026-12-02 09:00"]), 0)
            self.assertEqual(nt.main(["--stale", "5", "--site", site, "--now", "2026-12-02 11:00"]), 1)
        finally:
            shutil.rmtree(site)

    def test_watchdog_workflow_restarts_before_it_warns(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".github", "workflows",
                               "watchdog.yml"), encoding="utf-8") as fh:
            wf = fh.read()
        self.assertIn("actions: write", wf)
        self.assertIn("notify.py --stale 5", wf)
        self.assertIn("gh workflow run panel.yml", wf)
        self.assertIn("notify.py --watchdog 10", wf)
        self.assertLess(wf.index("--stale 5"), wf.index("--watchdog 10"))

class Reliability(unittest.TestCase):
    def setUp(self):
        self.saved = {k: os.environ.pop(k) for k in KEYS if k in os.environ}
        self.d = tempfile.mkdtemp()
        self.state = os.path.join(self.d, "alerts-state.json")

    def tearDown(self):
        for k in KEYS:
            os.environ.pop(k, None)
        os.environ.update(self.saved)
        shutil.rmtree(self.d)

    def test_channels_name_what_is_missing_without_values(self):
        ch = nt.channels()
        self.assertEqual((ch["telegram"], ch["email"]), (0, 0))
        self.assertEqual(ch["missing"], ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_IDS"])
        os.environ.update({"TELEGRAM_BOT_TOKEN": "123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ", "TELEGRAM_CHAT_IDS": "1, 2"})
        self.assertEqual(nt.channels()["telegram"], 2)
        self.assertEqual(nt.describe(nt.channels()), "Telegram (2 chats)")

    def test_a_test_without_channels_fails_visibly(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(nt.main(["--test"]), 1)
        self.assertIn("::error", out.getvalue())
        self.assertIn("TELEGRAM_BOT_TOKEN", out.getvalue())

    def test_a_run_without_channels_warns(self):
        out = io.StringIO()
        with redirect_stdout(out):
            nt.main(["--site", self.d, "--state", self.state, "--now", "2026-12-02 01:00"])
        self.assertIn("::warning", out.getvalue())
        self.assertIn("Sent \"Resumen diario\" to no channel", out.getvalue())

    def test_partial_failure_once_a_day_per_step(self):
        msgs = []
        out = io.StringIO()
        with redirect_stdout(out):
            new, _ = nt.partial(["funds"], self.state, datetime.datetime(2026, 12, 2, 7, 0), dry_run=False)
            self.assertEqual(new, ["funds"])
            new, _ = nt.partial(["funds", "summary"], self.state, datetime.datetime(2026, 12, 2, 11, 0))
            self.assertEqual(new, ["summary"])
            new, _ = nt.partial(["funds"], self.state, datetime.datetime(2026, 12, 2, 23, 0))
            self.assertEqual(new, [])                    # 17:00 in Mexico City: still the same day
            new, _ = nt.partial(["funds"], self.state, datetime.datetime(2026, 12, 3, 7, 0))
            self.assertEqual(new, ["funds"])
            self.assertEqual(nt.main(["--partial", "", "--state", self.state]), 0)
        self.assertIn("Step failed", out.getvalue())
        with open(self.state, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["partial"], {"funds": "2026-12-03", "summary": "2026-12-02"})

    def test_summary_in_mexico_city_time(self):
        t = nt.summary_text(None, None, datetime.datetime(2026, 12, 16, 0, 40))
        self.assertIn("2026-12-15 18:40 (hora de Ciudad de México)", t)


if __name__ == "__main__":
    unittest.main()
