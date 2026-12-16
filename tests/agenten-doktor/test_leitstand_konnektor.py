"""Leitstand: Entscheidungen, die eine Person im Formular des Konnektors (Claude) trifft. Nur vom Konnektor-Container
mit dem Schluessel des Leitstands, nur mit Recht fuer die Kartenart, gebucht ueber denselben Weg wie der Klick.

Lauf: python3 -m unittest discover -s tests/agenten-doktor
"""
import importlib.util
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
API = REPO / "skills/agenten-doktor/installer/server/leitstand/api.py"
SUMME = "b" * 64


class LeitstandKonnektorTest(unittest.TestCase):
    def setUp(self):
        self.daten = Path(tempfile.mkdtemp())
        self.env_vorher = dict(os.environ)
        os.environ.update(LEITSTAND_DATEN=str(self.daten), INHABER_BENUTZER="inhaber", LEITSTAND_RC_USER_ID="",
                          LEITSTAND_RC_TOKEN="", LEITSTAND_KONNEKTOR_VON="localhost")
        spec = importlib.util.spec_from_file_location("leitstand_api_k", API)
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)
        os.environ.clear()
        os.environ.update(self.env_vorher)  # andere Tests sollen nichts davon sehen
        self.api.NUR_VON = "caddy.invalid"
        self.api.rc_kopf = lambda: None  # kein Team-Chat im Test
        self.api.lage_bauen = lambda: {"offen": [], "erledigt": [], "rc_bereit": True}
        (self.daten / "konfig.json").write_text(json.dumps({"bots": {"mila": {"name": "Mila", "rid": "r1"}}}))
        (self.daten / "benutzer.json").write_text(json.dumps({"benutzer": {
            "chris": {"name": "Christian", "konnektor": True, "konnektor_freigaben": True, "freigeben": ["kalender-freigaben"]},
            "nico": {"name": "Nico", "freigeben": True},
            "ohne": {"name": "Ohne", "konnektor": True, "freigeben": ["kalender-freigaben"]}}}))
        for art, kid in (("kalender-freigaben", "K-00000000aa"), ("nahaus-freigaben", "N-00000000aa")):
            for o in ("offen", "entscheidungen", "erledigt"):
                (self.daten / art / o).mkdir(parents=True)
            (self.daten / art / "offen" / f"{kid}.json").write_text(json.dumps({
                "id": kid, "agent": "mila", "werkzeug": "x", "argumente": {"titel": "T"}, "pruefsumme": SUMME, "zeit": 1}))
        self.schluessel = self.api.konnektor_schluessel()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.api.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()

    def post(self, pfad, daten, kopf):
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_address[1]}{pfad}",
                                     data=json.dumps(daten).encode(), method="POST",
                                     headers={"Content-Type": "application/json", **kopf})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def entscheiden(self, art="kalender-freigaben", kid="K-00000000aa", person="chris", summe=SUMME, schluessel=None):
        return self.post("/api/konnektor-entscheidung", {"art": art, "id": kid, "pruefsumme": summe,
                                                         "entscheidung": "ja", "person": person},
                         {"X-Konnektor-Schluessel": self.schluessel if schluessel is None else schluessel})

    def gebucht(self, art="kalender-freigaben", kid="K-00000000aa"):
        p = self.daten / art / "entscheidungen" / f"{kid}.json"
        return json.loads(p.read_text()) if p.exists() else None

    def test_schluessel_angelegt_und_geschuetzt(self):
        self.assertGreaterEqual(len(self.schluessel), 32)
        self.assertEqual(oct((self.daten / "konnektor-schluessel").stat().st_mode & 0o777), "0o600")
        self.assertEqual(self.api.konnektor_schluessel(), self.schluessel, "bleibt beim Neustart gleich")

    def test_buchung_wie_klick_mit_vermerk(self):
        self.assertEqual(self.entscheiden(), 200)
        e = self.gebucht()
        self.assertEqual((e["entscheidung"], e["von"], e["pruefsumme"]), ("ja", "chris über Claude", SUMME))
        protokoll = (self.daten / "entscheidungen.jsonl").read_text()
        self.assertIn("chris über Claude", protokoll)
        self.assertEqual(self.entscheiden(), 409, "zweimal geht nicht")

    def test_ohne_oder_falscher_schluessel(self):
        self.assertEqual(self.entscheiden(schluessel=""), 403)
        self.assertEqual(self.entscheiden(schluessel="x" * 43), 403)
        self.assertIsNone(self.gebucht())

    def test_nur_vom_konnektor_container(self):
        self.api.KONNEKTOR_VON = "konnektor.invalid"
        self.assertEqual(self.entscheiden(), 403)
        self.assertIsNone(self.gebucht())

    def test_recht_je_kartenart_und_freischaltung(self):
        self.assertEqual(self.entscheiden(art="nahaus-freigaben", kid="N-00000000aa"), 403, "Recht nur fuer Kalender")
        self.assertIsNone(self.gebucht("nahaus-freigaben", "N-00000000aa"))
        self.assertEqual(self.entscheiden(person="ohne"), 403, "ohne konnektor_freigaben")
        self.assertEqual(self.entscheiden(person="nico"), 403, "Nico ist nicht fuer Claude freigeschaltet")
        self.assertEqual(self.entscheiden(person="../x"), 400)
        self.assertIsNone(self.gebucht())

    def test_pruefsumme_muss_passen(self):
        self.assertEqual(self.entscheiden(summe="c" * 64), 409)
        self.assertIsNone(self.gebucht())

    def test_klickweg_unveraendert(self):
        # Ein Listenrecht gilt nur ueber Claude, nicht fuer den Klick im Leitstand; der Klickweg nimmt nur Caddy an
        self.api.NUR_VON = ""
        s = self.post("/api/kalender", {"id": "K-00000000aa", "pruefsumme": SUMME, "entscheidung": "ja"},
                      {"X-Leitstand": "1", "X-Leitstand-Benutzer": "chris"})
        self.assertEqual(s, 403)
        self.assertIsNone(self.gebucht())


if __name__ == "__main__":
    unittest.main()
