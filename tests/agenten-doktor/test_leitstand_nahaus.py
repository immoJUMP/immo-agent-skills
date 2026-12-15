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
        self.api.lage_bauen = lambda: {"offen": [], "erledigt": [], "rc_bereit": True, "nahaus": self.api.nahaus_lesen({})}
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

    def anfrage(self, pfad, daten=None, **kopf):
        req = urllib.request.Request(f"http://127.0.0.1:{self.srv.server_address[1]}{pfad}",
                                     data=json.dumps(daten).encode() if daten is not None else None,
                                     method="POST" if daten is not None else "GET",
                                     headers={"Content-Type": "application/json", "X-Leitstand": "1", **kopf})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, None

    def personen(self):
        (self.daten / "benutzer.json").write_text(json.dumps({
            "konten": {"Inhaber@Firma.example": "inhaber", "postfach@firma.example": "kollege"},
            "benutzer": {"kollege": {"name": "Kollege (postfach@)", "freigeben": True}, "team": {"name": "Team"}}}))

    def test_google_konto_wird_person_zugeordnet(self):
        self.personen()
        ja = {"id": "N-0123456789", "pruefsumme": SUMME, "entscheidung": "ja"}
        s, _ = self.anfrage("/api/nahaus", ja, **{"X-Leitstand-Email": "fremd@example.org", "X-Leitstand-Benutzer": "inhaber"})
        self.assertEqual(s, 403, "unbekannte Adresse hat keine Rechte, auch nicht mit Benutzerkopf")
        s, _ = self.anfrage("/api/nahaus", ja, **{"X-Leitstand-Email": "postfach@firma.example"})
        self.assertEqual(s, 200)
        self.assertEqual(self.entscheidung()["von"], "kollege")
        s, d = self.anfrage("/api/lage", **{"X-Leitstand-Email": "inhaber@firma.example"})
        self.assertEqual((d["benutzer"], d["darf_freigeben"]), ("inhaber", True), "Gross- und Kleinschreibung egal")
        self.assertEqual(d["namen"]["kollege"], "Kollege (postfach@)")

    def test_freigeben_ja_im_thread_antworten_nein(self):
        self.personen()
        s, d = self.anfrage("/api/lage", **{"X-Leitstand-Email": "postfach@firma.example"})
        self.assertEqual((d["darf_freigeben"], d["darf_antworten"]), (True, False))
        s, _ = self.anfrage("/api/antwort", {"karte": "x", "text": "ok"}, **{"X-Leitstand-Email": "postfach@firma.example"})
        self.assertEqual(s, 403, "der Leitstand schreibt im Thread mit dem Konto des Inhabers")
        s, d = self.anfrage("/api/lage", **{"X-Leitstand-Benutzer": "team"})
        self.assertFalse(d["darf_freigeben"])
        self.assertEqual(self.post({"id": "N-0123456789", "pruefsumme": SUMME, "entscheidung": "ja"}, "team"), 403)

    def test_ohne_benutzerdatei_nur_inhaber(self):
        self.assertEqual(self.post({"id": "N-0123456789", "pruefsumme": SUMME, "entscheidung": "ja"}, "kollege"), 403)
        self.assertEqual(self.post({"id": "N-0123456789", "pruefsumme": SUMME, "entscheidung": "ja"}, ""), 403)

    def test_entscheidungen_nur_von_caddy(self):
        ja = {"id": "N-0123456789", "pruefsumme": SUMME, "entscheidung": "ja"}
        self.api.NUR_VON = "nicht-da.invalid"
        try:
            self.assertEqual(self.post(ja), 403, "andere Dienste im Netz (Konnektor) duerfen nicht entscheiden")
            self.assertFalse((self.daten / "nahaus-freigaben" / "entscheidungen" / "N-0123456789.json").exists())
            self.api.NUR_VON = "127.0.0.1"
            self.assertEqual(self.post(ja), 200)
        finally:
            self.api.NUR_VON = ""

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
