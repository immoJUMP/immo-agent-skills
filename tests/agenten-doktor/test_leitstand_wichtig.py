"""Leitstand: Eisenhower-Achse "wichtig" (Agent markiert, Inhaber setzt Stern) und Marke nur aus DATEN/marke.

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
SITE = REPO / "skills/agenten-doktor/installer/server/leitstand/site"


class LeitstandWichtigTest(unittest.TestCase):
    def setUp(self):
        self.daten = Path(tempfile.mkdtemp())
        os.environ.update(LEITSTAND_DATEN=str(self.daten), INHABER_BENUTZER="inhaber", LEITSTAND_SITE=str(SITE))
        spec = importlib.util.spec_from_file_location("leitstand_api_w", API)
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)

    def test_kopfzeile_mit_wichtig(self):
        k = self.api.karte_lesen("🟡 ENTSCHEIDUNG · WICHTIG [V-7] Miete erhöhen\nLage: x")
        self.assertEqual((k["dringend"], k["wichtig_agent"], k["vorgang"], k["titel"]), (False, True, "7", "Miete erhöhen"))
        k = self.api.karte_lesen("🔴 **DRINGEND** ⭐ WICHTIG [V-H1] Heizung")
        self.assertEqual((k["dringend"], k["wichtig_agent"], k["vorgang"]), (True, True, "H1"))
        k = self.api.karte_lesen("🔴 DRINGEND [V-12] Heizung")
        self.assertEqual((k["dringend"], k["wichtig_agent"], k["titel"]), (True, False, "Heizung"))

    def test_wichtig_setzen_und_zuruecknehmen(self):
        self.assertEqual(self.api.wichtig_setzen("inhaber", {"schluessel": "vera:7", "wichtig": True})[0], 200)
        self.assertEqual(self.api.wichtig_lesen(), {"vera:7": True})
        self.assertEqual(self.api.wichtig_setzen("inhaber", {"schluessel": "vera:7", "wichtig": None})[0], 200)
        self.assertEqual(self.api.wichtig_lesen(), {})
        for schlecht in ({"schluessel": "../x", "wichtig": True}, {"schluessel": "vera:7", "wichtig": "ja"}, {}):
            self.assertEqual(self.api.wichtig_setzen("inhaber", schlecht)[0], 400)

    def http(self, methode, pfad, benutzer="inhaber", daten=None):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), self.api.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_port}{pfad}", method=methode,
                                         data=json.dumps(daten).encode() if daten is not None else None,
                                         headers={"X-Leitstand-Benutzer": benutzer, "X-Leitstand": "1", "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                return e.code, e.read()
        finally:
            srv.shutdown()

    def test_nur_inhaber_setzt_stern(self):
        self.api.lage = lambda frisch=False: {}
        self.assertEqual(self.http("POST", "/api/wichtig", "gast", {"schluessel": "vera:7", "wichtig": True})[0], 403)
        self.assertEqual(self.http("POST", "/api/wichtig", "inhaber", {"schluessel": "vera:7", "wichtig": True})[0], 200)
        self.assertEqual(self.api.wichtig_lesen(), {"vera:7": True})

    def test_marke_nur_vom_server(self):
        self.assertEqual(self.http("GET", "/marke.css"), (200, b""))  # ohne Marke: leeres Stylesheet, Standardfarben
        self.assertEqual(self.http("GET", "/logo.svg")[0], 404)
        (self.daten / "marke").mkdir()
        (self.daten / "marke" / "logo.svg").write_text("<svg/>")
        self.assertEqual(self.http("GET", "/logo.svg"), (200, b"<svg/>"))
        self.assertEqual(self.http("GET", "/../konfig.json")[0], 404)


if __name__ == "__main__":
    unittest.main()
