"""Browser-Wache: Pruefung der Auftraege, Netzregeln, Freigabeablauf und Leitstand-Karten (ohne echten Browser).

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
WACHE = REPO / "skills/agenten-doktor/installer/server/browser/browser-wache.py"
API = REPO / "skills/agenten-doktor/installer/server/leitstand/api.py"


def laden(pfad, name):
    spec = importlib.util.spec_from_file_location(name, pfad)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


AUFTRAG = {"titel": "Aufgabe Heizung anlegen", "warum": "Mieterin meldet kalte Heizung (V-KH12).",
           "start_pfad": "/aufgaben", "schritte": [
               {"aktion": "klicken", "ziel": "Neue Aufgabe"},
               {"aktion": "ausfuellen", "ziel": "Titel", "wert": "Heizung kalt, Whg. 3"},
               {"aktion": "klicken", "ziel": "Speichern"}], "erwartet": "Heizung kalt, Whg. 3"}


class AuftragTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["BROWSER_ZIELE"] = "app.nahaus.de,firestore.googleapis.com"
        cls.w = laden(WACHE, "browser_wache_t")

    def test_gueltiger_auftrag_bleibt_gleich(self):
        a = self.w.auftrag_pruefen(json.loads(json.dumps(AUFTRAG)))
        self.assertEqual(a["schritte"][0], {"aktion": "klicken", "ziel": "Neue Aufgabe", "rolle": "button"})
        self.assertEqual(a["erwartet"], "Heizung kalt, Whg. 3")

    def test_loeschen_und_versenden_gesperrt(self):
        for ziel in ("Löschen", "Aufgabe entfernen", "Brief versenden", "Per E-Mail senden", "Benutzer einladen",
                     "Zahlung anweisen", "Abmelden", "Kündigung erfassen"):
            a = json.loads(json.dumps(AUFTRAG))
            a["schritte"][2]["ziel"] = ziel
            with self.assertRaises(self.w.Fehler, msg=ziel):
                self.w.auftrag_pruefen(a)

    def test_pflichtfelder_und_grenzen(self):
        for kaputt in ({**AUFTRAG, "titel": ""}, {**AUFTRAG, "warum": ""}, {**AUFTRAG, "schritte": []},
                       {**AUFTRAG, "start_pfad": "https://evil.example/x"},
                       {**AUFTRAG, "schritte": [{"aktion": "tippen", "ziel": "x"}]},
                       {**AUFTRAG, "schritte": [{"aktion": "ausfuellen", "ziel": "Titel"}]},
                       {**AUFTRAG, "schritte": [{"aktion": "klicken", "ziel": "x", "rolle": "script"}]},
                       {**AUFTRAG, "schritte": [{"aktion": "warten_auf_text", "ziel": "x"}]},
                       {**AUFTRAG, "schritte": [{"aktion": "klicken", "ziel": "x"}] * 16}):
            with self.assertRaises(self.w.Fehler):
                self.w.auftrag_pruefen(kaputt)

    def test_nur_nahaus_seiten(self):
        self.assertEqual(self.w.ziel_url("/objekte/1"), "https://app.nahaus.de/objekte/1")
        self.assertEqual(self.w.ziel_url("https://app.nahaus.de/a?b=1"), "https://app.nahaus.de/a?b=1")
        for boese in ("//evil.example/x", "https://evil.example/", "http://app.nahaus.de/", "javascript:alert(1)",
                      "https://user:pw@app.nahaus.de/", "https://app.nahaus.de:8443/", "/a\r\nb", ""):
            with self.assertRaises(self.w.Fehler, msg=boese):
                self.w.ziel_url(boese)

    def test_netzregeln(self):
        self.assertTrue(self.w.host_erlaubt("https://app.nahaus.de/main.js"))
        self.assertTrue(self.w.host_erlaubt("https://firestore.googleapis.com/x"))
        self.assertTrue(self.w.host_erlaubt("data:image/png;base64,AA"))
        for nein in ("https://www.googletagmanager.com/gtm.js", "http://app.nahaus.de/", "https://app.nahaus.de.evil.com/"):
            self.assertFalse(self.w.host_erlaubt(nein), nein)
        self.assertTrue(self.w.schreibende_anfrage("POST", "https://firestore.googleapis.com/google.firestore.v1.Firestore/Write/channel"))
        self.assertTrue(self.w.schreibende_anfrage("DELETE", "https://app.nahaus.de/api/x"))
        self.assertTrue(self.w.schreibende_anfrage("POST", "https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents:commit"))
        self.assertFalse(self.w.schreibende_anfrage("POST", "https://firestore.googleapis.com/google.firestore.v1.Firestore/Listen/channel"))
        self.assertFalse(self.w.schreibende_anfrage("GET", "https://app.nahaus.de/api/x"))
        cf = "https://europe-west3-pool-nahaus-de.cloudfunctions.net/f"
        self.assertTrue(self.w.schreibende_anfrage("POST", cf))
        self.assertFalse(self.w.schreibende_anfrage("GET", cf))
        self.assertFalse(self.w.schreibende_anfrage("POST", "https://identitytoolkit.googleapis.com/v1/accounts:lookup?key=x"))
        self.assertTrue(self.w.schreibende_anfrage("POST", "https://identitytoolkit.googleapis.com/v1/accounts:update?key=x"))
        self.assertTrue(self.w.KONTO_AENDERN.search("https://identitytoolkit.googleapis.com/v1/accounts:delete"))


class FreigabeTest(unittest.TestCase):
    def setUp(self):
        self.ordner = Path(tempfile.mkdtemp())
        os.environ.update(BROWSER_FREIGABEN=str(self.ordner), BROWSER_ZUGAENGE="vera:" + "k" * 30)
        self.w = laden(WACHE, "browser_wache_f")
        for o in ("offen", "entscheidungen", "erledigt", "bilder"):
            (self.ordner / o).mkdir()
        self.ausgefuehrt = []
        w = self.w

        class Falsch:
            def ausfuehren(_, o, von):
                self.ausgefuehrt.append(o["id"])
                w._erledigt(o, "ausgefuehrt", "ok", [{"schritt": 1, "was": "x", "stand": "ok"}], 1, von)
        self.w.BROWSER = Falsch()

    def entscheiden(self, fid, summe, ja=True):
        (self.ordner / "entscheidungen" / f"{fid}.json").write_text(json.dumps(
            {"id": fid, "pruefsumme": summe, "entscheidung": "ja" if ja else "nein", "von": "inhaber"}))

    def test_vorlegen_doppelt_und_ausfuehren_genau_einmal(self):
        a = self.w.auftrag_pruefen(json.loads(json.dumps(AUFTRAG)))
        fid, neu = self.w.vorlegen("vera", a)
        self.assertTrue(neu and self.w.ID.match(fid))
        self.assertEqual(self.w.vorlegen("vera", a), (fid, False))
        summe = json.loads((self.ordner / "offen" / f"{fid}.json").read_text())["pruefsumme"]
        self.entscheiden(fid, summe)
        self.w.abarbeiten()
        self.w.abarbeiten()
        self.assertEqual(self.ausgefuehrt, [fid])
        d = json.loads((self.ordner / "erledigt" / f"{fid}.json").read_text())
        self.assertEqual((d["stand"], d["von"], d["argumente"]["titel"]), ("ausgefuehrt", "inhaber", AUFTRAG["titel"]))
        self.assertFalse((self.ordner / "offen" / f"{fid}.json").exists())

    def test_falsche_pruefsumme_und_ablehnung(self):
        a = self.w.auftrag_pruefen(json.loads(json.dumps(AUFTRAG)))
        f1, _ = self.w.vorlegen("vera", a)
        self.entscheiden(f1, "b" * 64)
        a2 = {**a, "titel": "Zweiter"}
        f2, _ = self.w.vorlegen("vera", a2)
        self.entscheiden(f2, json.loads((self.ordner / "offen" / f"{f2}.json").read_text())["pruefsumme"], ja=False)
        self.w.abarbeiten()
        self.assertEqual(self.ausgefuehrt, [])
        for fid in (f1, f2):
            self.assertEqual(json.loads((self.ordner / "erledigt" / f"{fid}.json").read_text())["stand"], "abgelehnt")

    def test_absturz_wiederholt_nichts(self):
        (self.ordner / "erledigt" / "B-0123456789.json").write_text(json.dumps(
            {"id": "B-0123456789", "agent": "vera", "stand": "in-arbeit"}))
        self.w.nach_neustart()
        d = json.loads((self.ordner / "erledigt" / "B-0123456789.json").read_text())
        self.assertEqual(d["stand"], "fehler")
        self.assertIn("nicht wiederholt", d["ergebnis"])

    def test_status_nur_eigene(self):
        fid, _ = self.w.vorlegen("vera", self.w.auftrag_pruefen(json.loads(json.dumps(AUFTRAG))))
        self.assertEqual([x["id"] for x in self.w.status("vera", None)], [fid])
        self.assertEqual(self.w.status("kurt", None), [])


class LeitstandBrowserTest(unittest.TestCase):
    def setUp(self):
        self.daten = Path(tempfile.mkdtemp())
        os.environ.update(LEITSTAND_DATEN=str(self.daten), INHABER_BENUTZER="inhaber",
                          LEITSTAND_RC_USER_ID="", LEITSTAND_RC_TOKEN="")
        self.api = laden(API, "leitstand_browser_t")
        (self.daten / "konfig.json").write_text(json.dumps({"bots": {"vera": {"name": "Vera", "rid": "r1"}}}))
        b = self.daten / "browser-freigaben"
        for o in ("offen", "entscheidungen", "erledigt", "bilder"):
            (b / o).mkdir(parents=True)
        (b / "offen" / "B-0123456789.json").write_text(json.dumps({
            "id": "B-0123456789", "agent": "vera", "werkzeug": "nahaus_browser_auftrag", "argumente": AUFTRAG,
            "pruefsumme": "a" * 64, "zeit": 1}))
        (b / "erledigt" / "B-9999999999.json").write_text(json.dumps({
            "id": "B-9999999999", "agent": "vera", "werkzeug": "nahaus_browser_auftrag", "argumente": AUFTRAG,
            "pruefsumme": "c" * 64, "zeit": 1, "erledigt_zeit": 2, "stand": "ausgefuehrt", "bilder": 1,
            "verlauf": [{"schritt": 1, "was": "Klick", "stand": "ok"}]}))
        (b / "bilder" / "B-9999999999-1.png").write_bytes(b"\x89PNG-test")
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.api.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()

    def url(self, pfad):
        return f"http://127.0.0.1:{self.srv.server_address[1]}{pfad}"

    def post(self, daten, benutzer="inhaber"):
        req = urllib.request.Request(self.url("/api/browser"), data=json.dumps(daten).encode(), method="POST", headers={
            "Content-Type": "application/json", "X-Leitstand": "1", "X-Leitstand-Benutzer": benutzer})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def test_karten_mit_schritten_verlauf_und_bildern(self):
        liste = self.api.nahaus_lesen({"vera": {"name": "Vera"}}, "browser-freigaben", self.api.BROWSER_ID, "🌐")
        self.assertEqual([x["stand"] for x in liste], ["wartet", "ausgefuehrt"])
        self.assertIn("Neue Aufgabe", liste[1]["argumente"])
        self.assertEqual((liste[1]["bilder"], liste[1]["verlauf"][0]["stand"]), (1, "ok"))

    def test_entscheiden_nur_inhaber_mit_pruefsumme(self):
        self.assertEqual(self.post({"id": "B-0123456789", "pruefsumme": "a" * 64, "entscheidung": "ja"}, "mitarbeiter"), 403)
        self.assertEqual(self.post({"id": "B-0123456789", "pruefsumme": "b" * 64, "entscheidung": "ja"}), 409)
        self.assertEqual(self.post({"id": "N-0123456789", "pruefsumme": "a" * 64, "entscheidung": "ja"}), 400)
        self.assertEqual(self.post({"id": "B-0123456789", "pruefsumme": "a" * 64, "entscheidung": "ja"}), 200)
        e = json.loads((self.daten / "browser-freigaben" / "entscheidungen" / "B-0123456789.json").read_text())
        self.assertEqual((e["entscheidung"], e["von"]), ("ja", "inhaber"))

    def test_bild_nur_mit_gueltiger_id(self):
        with urllib.request.urlopen(self.url("/api/browser-bild?id=B-9999999999&n=1"), timeout=5) as r:
            self.assertEqual((r.status, r.headers["Content-Type"]), (200, "image/png"))
        for q in ("id=B-9999999999&n=0", "id=../../geheim&n=1", "id=B-9999999999&n=x"):
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(self.url(f"/api/browser-bild?{q}"), timeout=5)


if __name__ == "__main__":
    unittest.main()


class SelbstheilungTest(unittest.TestCase):
    """Vorfall 16.12.: ein Netzfehler beendete den Browser-Thread, danach lief jede Anfrage ins Zeitlimit."""

    @classmethod
    def setUpClass(cls):
        os.environ["BROWSER_ZIELE"] = "app.nahaus.de"
        cls.w = laden(WACHE, "browser_wache_heil")

    def neuer_browser(self):
        b = self.w.Browser.__new__(self.w.Browser)
        b.__init__()
        b._starten = lambda: None
        b._stoppen = lambda: setattr(b, "gestoppt", getattr(b, "gestoppt", 0) + 1)
        return b

    def test_fremder_fehler_toetet_den_thread_nicht(self):
        b = self.neuer_browser()

        class Error(Exception):  # wie playwright._impl._errors.Error
            pass

        def kaputt():
            raise Error("net::ERR_TUNNEL_CONNECTION_FAILED")

        with self.assertRaises(self.w.Fehler) as f:
            b.im_browser(kaputt, timeout=5)
        self.assertIn("Browserfehler (Error)", str(f.exception))
        self.assertEqual(b.gestoppt, 1)
        self.assertEqual(b.im_browser(lambda: 42, timeout=5), 42)
        self.assertEqual(b.haengt(), "")

    def test_zeitlimit_bleibt_zeitlimit(self):
        b = self.neuer_browser()

        class TimeoutError(Exception):  # noqa: A001  Name wie bei Playwright
            pass

        def langsam():
            raise TimeoutError("x")

        with self.assertRaises(self.w.Fehler) as f:
            b.im_browser(langsam, timeout=5)
        self.assertIn("Zeitueberschreitung", str(f.exception))
        self.assertFalse(hasattr(b, "gestoppt"))

    def test_haengt_und_toter_thread_erkannt(self):
        b = self.neuer_browser()
        b.arbeit_seit = 1000.0
        self.assertEqual(b.haengt(jetzt=1000.0 + self.w.BROWSER_HAENGT_S - 1), "")
        self.assertIn("haengt", b.haengt(jetzt=1000.0 + self.w.BROWSER_HAENGT_S + 5))
        b.arbeit_seit = 0.0
        tot = threading.Thread(target=lambda: None)
        tot.start()
        tot.join()
        b._arbeiter = tot
        self.assertEqual(b.haengt(), "Browser-Thread ist beendet")

    def test_ende_der_schleife_startet_prozess_neu(self):
        gerufen = []
        alt = self.w.neu_starten
        self.w.neu_starten = gerufen.append
        try:
            b = self.w.Browser.__new__(self.w.Browser)
            b._schleife = lambda: (_ for _ in ()).throw(RuntimeError("weg"))
            with self.assertRaises(RuntimeError):
                b._schleife_sicher()
        finally:
            self.w.neu_starten = alt
        self.assertEqual(gerufen, ["Browser-Schleife beendet"])
