"""Leitstand: Nahaus-Freigaben anzeigen und entscheiden (nur der Inhaber, nur mit passender Pruefsumme).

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
SUMME = "a" * 64


class LeitstandNahausTest(unittest.TestCase):
    def setUp(self):
        self.daten = Path(tempfile.mkdtemp())
        os.environ.update(LEITSTAND_DATEN=str(self.daten), INHABER_BENUTZER="inhaber",
                          LEITSTAND_RC_USER_ID="", LEITSTAND_RC_TOKEN="")
        spec = importlib.util.spec_from_file_location("leitstand_api_t", API)
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)
        self.api.lage_bauen = lambda: {"offen": [], "erledigt": [], "nahaus": self.api.nahaus_lesen({})}
        (self.daten / "konfig.json").write_text(json.dumps({"bots": {"vera": {"name": "Vera", "rid": "r1"}}}))
        for o in ("offen", "entscheidungen", "erledigt"):
            (self.daten / "nahaus-freigaben" / o).mkdir(parents=True)
        (self.daten / "nahaus-freigaben" / "offen" / "N-0123456789.json").write_text(json.dumps({
            "id": "N-0123456789", "agent": "vera", "werkzeug": "nahaus_post_api_v2_tasks",
            "argumente": {"titel": "Heizung"}, "pruefsumme": SUMME, "zeit": 1}))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.api.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()

    def post(self, daten, benutzer="inhaber"):
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_address[1]}/api/nahaus",
                                     data=json.dumps(daten).encode(), method="POST", headers={
                                         "Content-Type": "application/json", "X-Leitstand": "1",
                                         "X-Leitstand-Benutzer": benutzer})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def entscheidung(self):
        pfad = self.daten / "nahaus-freigaben" / "entscheidungen" / "N-0123456789.json"
        return json.loads(pfad.read_text()) if pfad.exists() else None

    def test_anzeige(self):
        liste = self.api.nahaus_lesen({"vera": {"name": "Vera"}})
        self.assertEqual(liste[0]["werkzeug"], "nahaus_post_api_v2_tasks")
        self.assertIn("Heizung", liste[0]["argumente"])
        self.assertTrue(liste[0]["vollstaendig"])

    def test_nur_inhaber_mit_passender_pruefsumme(self):
        self.assertEqual(self.post({"id": "N-0123456789", "pruefsumme": SUMME, "entscheidung": "ja"}, "team"), 403)
        self.assertEqual(self.post({"id": "N-0123456789", "pruefsumme": "b" * 64, "entscheidung": "ja"}), 409)
        self.assertEqual(self.post({"id": "../offen/x", "pruefsumme": SUMME, "entscheidung": "ja"}), 400)
        self.assertEqual(self.post({"id": "N-0123456789", "pruefsumme": SUMME, "entscheidung": "vielleicht"}), 400)
        self.assertIsNone(self.entscheidung())
        self.assertEqual(self.post({"id": "N-0123456789", "pruefsumme": SUMME, "entscheidung": "ja"}), 200)
        self.assertEqual(self.entscheidung()["entscheidung"], "ja")
        self.assertEqual(self.entscheidung()["von"], "inhaber")
        self.assertIn("N-0123456789", (self.daten / "entscheidungen.jsonl").read_text())

    def test_unbekannte_freigabe(self):
        self.assertEqual(self.post({"id": "N-ffffffffff", "pruefsumme": SUMME, "entscheidung": "nein"}), 404)


class LeitstandKalenderTest(LeitstandNahausTest):
    """Terminvorschlaege der Google-Wache: gleicher Ablauf wie Nahaus-Freigaben, eigener Ordner und eigener Weg."""

    def setUp(self):
        super().setUp()
        for o in ("offen", "entscheidungen", "erledigt"):
            (self.daten / "kalender-freigaben" / o).mkdir(parents=True)
        (self.daten / "kalender-freigaben" / "offen" / "K-0123456789.json").write_text(json.dumps({
            "id": "K-0123456789", "agent": "vera", "werkzeug": "kalender-termin-anlegen",
            "argumente": {"titel": "Begehung", "gaeste": ["handwerker@example.org"]}, "pruefsumme": SUMME, "zeit": 1}))

    def kpost(self, daten, benutzer="inhaber"):
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_address[1]}/api/kalender",
                                     data=json.dumps(daten).encode(), method="POST", headers={
                                         "Content-Type": "application/json", "X-Leitstand": "1",
                                         "X-Leitstand-Benutzer": benutzer})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def test_kalender_anzeige_und_entscheidung(self):
        liste = self.api.nahaus_lesen({}, "kalender-freigaben", self.api.KALENDER_ID, "📅")
        self.assertEqual([x["id"] for x in liste], ["K-0123456789"])
        self.assertIn("handwerker@example.org", liste[0]["argumente"])
        self.assertEqual(self.kpost({"id": "K-0123456789", "pruefsumme": SUMME, "entscheidung": "ja"}, "team"), 403)
        self.assertEqual(self.kpost({"id": "K-0123456789", "pruefsumme": "b" * 64, "entscheidung": "ja"}), 409)
        self.assertEqual(self.kpost({"id": "N-0123456789", "pruefsumme": SUMME, "entscheidung": "ja"}), 400)
        self.assertEqual(self.kpost({"id": "K-0123456789", "pruefsumme": SUMME, "entscheidung": "ja"}), 200)
        e = json.loads((self.daten / "kalender-freigaben" / "entscheidungen" / "K-0123456789.json").read_text())
        self.assertEqual((e["entscheidung"], e["von"]), ("ja", "inhaber"))
        self.assertEqual(self.kpost({"id": "K-0123456789", "pruefsumme": SUMME, "entscheidung": "ja"}), 409, "nur einmal")
        self.assertIsNone(self.entscheidung(), "Nahaus bleibt unberuehrt")


if __name__ == "__main__":
    unittest.main()
