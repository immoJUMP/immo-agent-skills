"""Versand nach Freigabe: Leitstand legt die Entscheidung ab, die Postfach-Wache sendet nur bei passender
Pruefsumme und unveraendertem Entwurf in Gmail. Kein Agent kann senden.

Lauf: python3 -m unittest discover -s tests/agenten-doktor
"""
import base64
import importlib.util
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from email.message import EmailMessage
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WACHE = REPO / "skills/agenten-doktor/installer/server/postfach/postfach-wache.py"
API = REPO / "skills/agenten-doktor/installer/server/leitstand/api.py"


def lade(pfad, name):
    spec = importlib.util.spec_from_file_location(name, pfad)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def gmail_raw(an="mieter@example.org", betreff="Re: Heizung", text="Guten Tag,\nwir prüfen das.\n", cc=None):
    m = EmailMessage()
    m["To"] = an
    if cc:
        m["Cc"] = cc
    m["Subject"] = betreff
    m.set_content(text)
    return base64.urlsafe_b64encode(m.as_bytes()).decode().rstrip("=")


class FalscheGoogle:
    """Ersetzt Google.aufruf: ein Entwurf, Senden wird mitgeschrieben."""
    def __init__(self, raw, thread="t1"):
        self.raw, self.thread, self.gesendet, self.weg = raw, thread, [], False

    def __call__(self, methode, pfad, query="", koerper=None):
        if methode == "GET" and pfad == "drafts/d1":
            if self.weg:
                return 404, b"{}"
            return 200, json.dumps({"id": "d1", "message": {"raw": self.raw, "threadId": self.thread}}).encode()
        if methode == "POST" and pfad == "drafts/send":
            self.gesendet.append(json.loads(koerper))
            return 200, b'{"id": "m77"}'
        return 500, b"{}"


class WacheVersandTest(unittest.TestCase):
    def setUp(self):
        self.karten = Path(tempfile.mkdtemp())
        os.environ["POSTFACH_KARTEN"] = str(self.karten)
        self.w = lade(WACHE, "postfach_wache_t")
        self.text = "Guten Tag,\nwir prüfen das.\n"
        summe = self.w.pruefsumme_bilden("mieter@example.org", "Re: Heizung", self.text, "t1")
        self.karte = {"agent": "vera", "an": "mieter@example.org", "betreff": "Re: Heizung", "text": self.text,
                      "thread": "t1", "pruefsumme": summe, "entwurf_id": "d1",
                      "zeit": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        (self.karten / "d1.json").write_text(json.dumps(self.karte))
        self.google = FalscheGoogle(gmail_raw())
        self.w.GOOGLE.aufruf = self.google

    def entscheiden(self, entscheidung="ja", summe=None):
        return self.w.entscheidung_ausfuehren({"id": "d1", "pruefsumme": summe or self.karte["pruefsumme"],
                                               "entscheidung": entscheidung, "von": "inhaber"})

    def karte_jetzt(self):
        return json.loads((self.karten / "d1.json").read_text())

    def test_senden_nach_freigabe(self):
        self.assertEqual(self.entscheiden()[0], "gesendet")
        self.assertEqual(self.google.gesendet, [{"id": "d1"}])
        self.assertEqual(self.karte_jetzt()["stand"], "gesendet")
        # zweite Entscheidung sendet nicht noch einmal
        self.entscheiden()
        self.assertEqual(len(self.google.gesendet), 1)

    def test_verwerfen_sendet_nicht(self):
        self.assertEqual(self.entscheiden("nein")[0], "abgelehnt")
        self.assertEqual(self.google.gesendet, [])

    def test_falsche_pruefsumme(self):
        self.assertEqual(self.entscheiden(summe="b" * 64)[0], "fehler")
        self.assertEqual(self.google.gesendet, [])

    def test_karte_manipuliert(self):
        (self.karten / "d1.json").write_text(json.dumps(dict(self.karte, an="fremd@example.net")))
        self.assertEqual(self.entscheiden()[0], "fehler")
        self.assertEqual(self.google.gesendet, [])

    def test_in_gmail_geaenderter_text(self):
        self.google.raw = gmail_raw(text="Ganz anderer Text\n")
        self.assertEqual(self.entscheiden()[0], "geaendert")
        self.assertEqual(self.google.gesendet, [])

    def test_in_gmail_cc_ergaenzt(self):
        self.google.raw = gmail_raw(cc="dritter@example.net")
        self.assertEqual(self.entscheiden()[0], "geaendert")
        self.assertEqual(self.google.gesendet, [])

    def test_in_gmail_empfaenger_getauscht(self):
        self.google.raw = gmail_raw(an="fremd@example.net")
        self.assertEqual(self.entscheiden()[0], "geaendert")
        self.assertEqual(self.google.gesendet, [])

    def test_entwurf_weg(self):
        self.google.weg = True
        self.assertEqual(self.entscheiden()[0], "nicht-mehr-da")
        self.assertEqual(self.google.gesendet, [])

    def test_zu_alt(self):
        (self.karten / "d1.json").write_text(json.dumps(dict(self.karte, zeit="2026-01-01T10:00:00+0000")))
        self.assertEqual(self.entscheiden()[0], "verfallen")
        self.assertEqual(self.google.gesendet, [])

    def test_ordner_abarbeiten(self):
        (self.karten / "entscheidungen").mkdir()
        (self.karten / "entscheidungen" / "d1.json").write_text(json.dumps(
            {"id": "d1", "pruefsumme": self.karte["pruefsumme"], "entscheidung": "ja", "von": "inhaber"}))
        (self.karten / "entscheidungen" / "kaputt.json").write_text("{kein json")
        self.w.ENTSCHEIDUNGEN = self.karten / "entscheidungen"
        self.w.KARTEN = self.karten
        self.w.entscheidungen_abarbeiten()
        self.assertEqual(self.google.gesendet, [{"id": "d1"}])
        self.assertEqual(list((self.karten / "entscheidungen").iterdir()), [])

    def test_agent_kann_nicht_senden(self):
        erlaubt = [(a, m, r) for a, m, r, _q in self.w.ERLAUBT
                   if m != "GET" and (r.match("drafts/send") or r.match("messages/send"))]
        self.assertEqual(erlaubt, [])


class LeitstandEntwurfTest(unittest.TestCase):
    def setUp(self):
        self.daten = Path(tempfile.mkdtemp())
        os.environ.update(LEITSTAND_DATEN=str(self.daten), INHABER_BENUTZER="inhaber",
                          LEITSTAND_RC_USER_ID="", LEITSTAND_RC_TOKEN="")
        self.api = lade(API, "leitstand_api_mail_t")
        self.api.lage_bauen = lambda: {"offen": [], "erledigt": [], "entwuerfe": self.api.entwuerfe_lesen({})}
        (self.daten / "konfig.json").write_text(json.dumps({"bots": {"vera": {"name": "Vera", "rid": "r1"}}}))
        (self.daten / "entwuerfe").mkdir()
        self.summe = "c" * 64
        (self.daten / "entwuerfe" / "d1.json").write_text(json.dumps({
            "agent": "vera", "an": "mieter@example.org", "betreff": "Re: Heizung", "text": "Hallo",
            "pruefsumme": self.summe, "entwurf_id": "d1"}))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.api.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()

    def post(self, daten, benutzer="inhaber", kopf="1"):
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_address[1]}/api/entwurf",
                                     data=json.dumps(daten).encode(), method="POST", headers={
                                         "Content-Type": "application/json", "X-Leitstand": kopf,
                                         "X-Leitstand-Benutzer": benutzer})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def entscheidung(self):
        p = self.daten / "entwuerfe" / "entscheidungen" / "d1.json"
        return json.loads(p.read_text()) if p.exists() else None

    def test_inhaber_sendet(self):
        self.assertEqual(self.post({"id": "d1", "pruefsumme": self.summe, "entscheidung": "ja"}), 200)
        self.assertEqual(self.entscheidung()["entscheidung"], "ja")
        self.assertTrue(self.api.entwuerfe_lesen({})[0]["entschieden"])
        # doppelt geht nicht
        self.assertEqual(self.post({"id": "d1", "pruefsumme": self.summe, "entscheidung": "ja"}), 409)

    def test_nur_inhaber(self):
        self.assertEqual(self.post({"id": "d1", "pruefsumme": self.summe, "entscheidung": "ja"}, benutzer="team"), 403)
        self.assertIsNone(self.entscheidung())

    def test_ohne_kopf(self):
        self.assertEqual(self.post({"id": "d1", "pruefsumme": self.summe, "entscheidung": "ja"}, kopf="0"), 400)
        self.assertIsNone(self.entscheidung())

    def test_falsche_pruefsumme(self):
        self.assertEqual(self.post({"id": "d1", "pruefsumme": "d" * 64, "entscheidung": "ja"}), 409)
        self.assertIsNone(self.entscheidung())

    def test_pfad_tricks(self):
        for eid in ("../konfig", "d1/../../x", ""):
            self.assertEqual(self.post({"id": eid, "pruefsumme": self.summe, "entscheidung": "ja"}), 400)

    def test_zu_lang_nicht_senden(self):
        p = self.daten / "entwuerfe" / "d1.json"
        p.write_text(json.dumps(dict(json.loads(p.read_text()), text="x" * 9000)))
        self.assertFalse(self.api.entwuerfe_lesen({})[0]["vollstaendig"])
        self.assertEqual(self.post({"id": "d1", "pruefsumme": self.summe, "entscheidung": "ja"}), 409)
        self.assertIsNone(self.entscheidung())
        self.assertEqual(self.post({"id": "d1", "pruefsumme": self.summe, "entscheidung": "nein"}), 200)

    def test_schon_entschieden(self):
        p = self.daten / "entwuerfe" / "d1.json"
        p.write_text(json.dumps(dict(json.loads(p.read_text()), stand="gesendet")))
        self.assertEqual(self.post({"id": "d1", "pruefsumme": self.summe, "entscheidung": "ja"}), 409)


if __name__ == "__main__":
    unittest.main()
