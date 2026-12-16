"""Prozessliste: Doktor baut prozesse.json aus team/prozesse/prozessliste.yaml, der Leitstand zeigt sie nur lesend.

Lauf: python3 -m unittest discover -s tests/agenten-doktor  (Doktor-Teil braucht PyYAML, laeuft auf dem Server)
"""
import importlib.util
import json
import os
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from test_team_profile import API, HAT_YAML, doktor_laden

LISTE = """thema: prozessliste
status: draft
stand: "Entwurf, Bestaetigung folgt"
hinweis: "Entwurf, noch nicht bestaetigt."
orte: {hermes: Server, mac: Mac, beide: beide, nicht: keiner, boese: x}
status_texte: {live: "laeuft", fehlt: "fehlt"}
familien:
  - {name: "Miete", icon: "wallet"}
prozesse:
  - {id: P01, name: "Mieteingang pruefen", familie: "Miete", agent: "Anna", wo: hermes, status: live, verantwortlich: offen, freigabegrenze: offen}
  - {id: P02, name: "Telefon", familie: "Miete", agent: "kein Agent", wo: irgendwo, status: fehlt}
  - {id: P03, familie: "Miete"}
  - "kein Eintrag"
querprobleme:
  - {titel: "Doppelt", text: "Zwei Agenten machen dasselbe."}
luecken:
  - {titel: "Kein Agent", punkte: ["Telefon", "Lohn"]}
"""


@unittest.skipUnless(HAT_YAML, "PyYAML fehlt (Test laeuft auf dem Server)")
class ProzesslisteTest(unittest.TestCase):
    def setUp(self):
        self.d = doktor_laden(Path(tempfile.mkdtemp()))
        self.datei = self.d.WISSEN / "team" / "prozesse" / "prozessliste.yaml"
        self.datei.parent.mkdir(parents=True)

    def test_liste_wird_gelesen_und_bereinigt(self):
        self.datei.write_text(LISTE, encoding="utf-8")
        d = self.d.prozessliste()
        self.assertEqual([p["id"] for p in d["prozesse"]], ["P01", "P02"])   # ohne Namen oder kein dict: weg
        self.assertEqual(d["prozesse"][1]["wo"], "")                         # unbekannter Ort wird leer
        self.assertEqual(d["prozesse"][1]["verantwortlich"], "")
        self.assertNotIn("boese", d["orte"])
        self.assertEqual((d["status"], d["hinweis"]), ("draft", "Entwurf, noch nicht bestaetigt."))
        self.assertEqual(d["luecken"][0]["punkte"], ["Telefon", "Lohn"])
        (self.d.DATEN / "leitstand").mkdir(parents=True, exist_ok=True)
        self.assertEqual(self.d.prozesse_schreiben(), 2)
        self.assertEqual(json.loads((self.d.DATEN / "leitstand" / "prozesse.json").read_text())["prozesse"][0]["name"],
                         "Mieteingang pruefen")

    def test_fehlt_oder_kaputt_gibt_leere_liste(self):
        self.assertEqual(self.d.prozessliste(), {"prozesse": []})
        self.datei.write_text("prozesse: [unvollstaendig", encoding="utf-8")
        self.assertEqual(self.d.prozessliste(), {"prozesse": []})
        self.datei.write_text("- nur eine Liste", encoding="utf-8")
        self.assertEqual(self.d.prozessliste(), {"prozesse": []})


class LeitstandProzesseTest(unittest.TestCase):
    def setUp(self):
        self.daten = Path(tempfile.mkdtemp())
        os.environ.update(LEITSTAND_DATEN=str(self.daten), INHABER_BENUTZER="inhaber", LEITSTAND_SITE=str(API.parent / "site"),
                          LEITSTAND_RC_USER_ID="", LEITSTAND_RC_TOKEN="")
        spec = importlib.util.spec_from_file_location("leitstand_api_prozesse", API)
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.api.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()

    def anfrage(self, pfad, methode="GET"):
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_address[1]}{pfad}", method=methode,
                                     data=b"{}" if methode == "POST" else None)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_nur_lesen(self):
        self.assertEqual(json.loads(self.anfrage("/api/prozesse")[1]), {"prozesse": []})
        (self.daten / "prozesse.json").write_text(json.dumps({"prozesse": [{"id": "P01", "name": "x"}]}))
        self.assertEqual(json.loads(self.anfrage("/api/prozesse")[1])["prozesse"][0]["id"], "P01")
        self.assertNotEqual(self.anfrage("/api/prozesse", "POST")[0], 200)

    def test_app_bereich_ohne_schreiben(self):
        site = API.parent / "site"
        html = (site / "index.html").read_text()
        self.assertIn('id="seite-prozesse"', html)
        self.assertIn('data-seite="prozesse"', html)
        js = (site / "app.js").read_text()
        block = js[js.index("function prozesseZeichnen"):js.index("async function laden(")]
        self.assertNotRegex(block, re.compile(r"method|POST|innerHTML|onclick|<button", re.I))
        self.assertIn('fetch("/api/prozesse"', block)


if __name__ == "__main__":
    unittest.main()
