"""Tests der Google-Wache: Drive nur lesend in freigegebenen Ordnern, Kalender lesen, Termine nur mit Freigabekarte.

Gegen einen falschen Google-Server (Drive, Kalender, Token). Lauf: python3 -m unittest discover -s tests/agenten-doktor
"""
import base64
import json
import re
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SERVER = REPO / "skills/agenten-doktor/installer/server"
WACHE = SERVER / "google/google-wache.py"
DRIVE = SERVER / "werkzeuge/drive"
KALENDER = SERVER / "werkzeuge/kalender"
VERA = "vera-schluessel-0123456789abcdef"
MILA = "mila-schluessel-0123456789abcdef"
FREMD = "fremd-schluessel-0123456789abcdef"

ORDNER = "application/vnd.google-apps.folder"
DATEIEN = {  # id -> (name, typ, eltern, inhalt)
    "ordnerA1": ("Verwaltung", ORDNER, ["wurzel0"], None),
    "unterB12": ("Nebenkosten", ORDNER, ["ordnerA1"], None),
    "dokC1234": ("NK-Abrechnung 2025", "application/vnd.google-apps.document", ["unterB12"], "Abrechnung Musterweg 1: 1.234 Euro"),
    "tabT1234": ("Mieterliste", "application/vnd.google-apps.spreadsheet", ["ordnerA1"], "Whg,Name\n1,Muster"),
    "pdfP1234": ("Brief.pdf", "application/pdf", ["unterB12"], None),
    "kurzS123": ("Verknuepfung", "application/vnd.google-apps.shortcut", ["ordnerA1"], None),
    "fremdX12": ("Privat", ORDNER, ["wurzel0"], None),
    "geheimY1": ("Gehalt", "application/vnd.google-apps.document", ["fremdX12"], "Gehalt Geschaeftsfuehrer"),
    "bildZ123": ("Foto.jpg", "image/jpeg", ["ordnerA1"], None),
}


def mini_pdf(text):
    inhalt = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objekte = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
               b"<< /Length " + str(len(inhalt)).encode() + b" >>\nstream\n" + inhalt + b"\nendstream",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    aus = b"%PDF-1.4\n"
    for i, o in enumerate(objekte, 1):
        aus += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    return aus + b"trailer\n<< /Root 1 0 R >>\n%%EOF\n"


class FalschesGoogle(BaseHTTPRequestHandler):
    aufrufe = []
    termine = {}

    def log_message(self, *a):
        pass

    def _json(self, status, daten):
        roh = json.dumps(daten).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(roh)))
        self.end_headers()
        self.wfile.write(roh)

    def _roh(self, daten, typ="application/octet-stream"):
        self.send_response(200)
        self.send_header("Content-Type", typ)
        self.send_header("Content-Length", str(len(daten)))
        self.end_headers()
        self.wfile.write(daten)

    def do_GET(self):
        FalschesGoogle.aufrufe.append(("GET", self.path, b""))
        teil = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(teil.query))
        if teil.path.startswith("/drive/v3/files/"):
            rest = teil.path[len("/drive/v3/files/"):]
            fid = rest.split("/")[0]
            if fid not in DATEIEN:
                return self._json(404, {"error": {"code": 404}})
            name, typ, eltern, inhalt = DATEIEN[fid]
            if rest.endswith("/export"):
                return self._roh(inhalt.encode(), "text/plain")
            if q.get("alt") == "media":
                return self._roh(mini_pdf("Mahnung Wasserwerk") if typ == "application/pdf" else b"x", typ)
            return self._json(200, {"id": fid, "name": name, "mimeType": typ, "parents": eltern, "trashed": False,
                                    "modifiedTime": "2026-12-01T10:00:00Z", "size": "1000"})
        if teil.path == "/drive/v3/files":
            treffer = []
            for fid, (name, typ, eltern, inhalt) in DATEIEN.items():
                if not any(f"'{e}' in parents" in q.get("q", "") for e in eltern):
                    continue
                if "mimeType='" + ORDNER in q.get("q", "") and typ != ORDNER:
                    continue
                if "fullText contains" in q.get("q", "") and "Abrechnung" not in (inhalt or "") + name:
                    continue
                treffer.append({"id": fid, "name": name, "mimeType": typ, "parents": eltern})
            return self._json(200, {"files": treffer})
        if teil.path.startswith("/calendar/v3/calendars/primary/events"):
            return self._json(200, {"items": [
                {"id": "t1", "summary": "Eigentuemerversammlung", "start": {"dateTime": "2026-12-18T10:00:00+01:00"},
                 "end": {"dateTime": "2026-12-18T11:00:00+01:00"}, "location": "Buero",
                 "attendees": [{"email": "beirat@example.org", "responseStatus": "accepted"}]},
                {"id": "t2", "status": "cancelled", "summary": "abgesagt"}]})
        return self._json(404, {})

    def do_POST(self):
        laenge = int(self.headers.get("Content-Length") or 0)
        koerper = self.rfile.read(laenge) if laenge else b""
        FalschesGoogle.aufrufe.append(("POST", self.path, koerper))
        if self.path == "/token":
            return self._json(200, {"access_token": "google-zugriff", "expires_in": 3600})
        if self.path.startswith("/calendar/v3/calendars/primary/events"):
            d = json.loads(koerper)
            muster = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})"
            if not all(re.fullmatch(muster, d[k]["dateTime"]) for k in ("start", "end")):  # wie Google: RFC 3339 mit Sekunden
                return self._json(400, {"error": {"code": 400, "message": "Bad Request"}})
            if d["id"] in FalschesGoogle.termine:
                return self._json(409, {"error": {"code": 409, "message": "The requested identifier already exists."}})
            FalschesGoogle.termine[d["id"]] = d
            return self._json(200, {"id": d["id"]})
        return self._json(404, {})

    def do_DELETE(self):
        FalschesGoogle.aufrufe.append(("DELETE", self.path, b""))
        return self._json(204, {})

    do_PATCH = do_PUT = do_DELETE


def freier_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def starte(env_extra):
    port = freier_port()
    freigaben = tempfile.mkdtemp()
    env = dict(os.environ, GOOGLE_CLIENT_ID="id", GOOGLE_CLIENT_SECRET="geheim", GOOGLE_REFRESH_TOKEN="refresh-geheim",
               GOOGLE_ZUGAENGE=f"vera:{VERA},mila:{MILA}",
               GOOGLE_RECHTE="vera:drive-lesen|kalender-lesen|kalender-vorschlagen,mila:kalender-lesen",
               GOOGLE_PORT=str(port), GOOGLE_FREIGABEN=freigaben, GOOGLE_TAKT="0.2", **env_extra)
    proz = subprocess.Popen([sys.executable, str(WACHE)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/gesund", timeout=1)
            break
        except Exception:
            time.sleep(0.1)
    return proz, port, Path(freigaben)


def zeit(tage=2, stunde=10):
    return (datetime.now() + timedelta(days=tage)).replace(hour=stunde, minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M")


class GoogleWacheTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.google = ThreadingHTTPServer(("127.0.0.1", 0), FalschesGoogle)
        threading.Thread(target=cls.google.serve_forever, daemon=True).start()
        g = f"http://127.0.0.1:{cls.google.server_address[1]}"
        cls.basis_env = {"DRIVE_API_BASIS": f"{g}/drive/v3", "KALENDER_API_BASIS": f"{g}/calendar/v3",
                         "GOOGLE_TOKEN_URL": f"{g}/token"}
        cls.proz, cls.port, cls.freigaben = starte({**cls.basis_env, "DRIVE_ORDNER": "ordnerA1"})

    @classmethod
    def tearDownClass(cls):
        cls.proz.terminate()
        cls.proz.wait(5)
        cls.google.shutdown()

    def anfrage(self, methode, pfad, daten=None, schluessel=VERA, port=None):
        req = urllib.request.Request(f"http://127.0.0.1:{port or self.port}{pfad}", method=methode,
                                     data=json.dumps(daten).encode() if daten is not None else None)
        if schluessel:
            req.add_header("Authorization", f"Bearer {schluessel}")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def vorschlag(self, **kw):
        daten = {"titel": "Begehung Musterweg 1", "beginn": zeit(), "ende": zeit(stunde=11), "ort": "Musterweg 1",
                 "gaeste": ["handwerker@example.org"], **kw}
        return self.anfrage("POST", "/kalender/vorschlag", daten)

    def entscheiden(self, fid, summe, entscheidung="ja"):
        (self.freigaben / "entscheidungen" / f"{fid}.json").write_text(json.dumps(
            {"id": fid, "pruefsumme": summe, "entscheidung": entscheidung, "von": "inhaber"}))
        for _ in range(50):
            if (self.freigaben / "erledigt" / f"{fid}.json").exists():
                d = json.loads((self.freigaben / "erledigt" / f"{fid}.json").read_text())
                if d.get("stand") != "in-arbeit":
                    return d
            time.sleep(0.1)
        self.fail("Entscheidung nicht abgearbeitet")

    def kalender_posts(self):
        return [a for a in FalschesGoogle.aufrufe if a[0] == "POST" and "/calendar/" in a[1]]

    # Grundregeln
    def test_ohne_schluessel_401(self):
        self.assertEqual(self.anfrage("GET", "/drive/ordner", schluessel=None)[0], 401)
        self.assertEqual(self.anfrage("GET", "/drive/ordner", schluessel=FREMD)[0], 401)

    def test_rechte_je_aktion(self):
        self.assertEqual(self.anfrage("GET", "/kalender/termine", schluessel=MILA)[0], 200)
        s, d = self.anfrage("GET", "/drive/ordner", schluessel=MILA)
        self.assertEqual((s, d["grund"]), (403, "kein-recht"))
        self.assertEqual(self.anfrage("POST", "/kalender/vorschlag", {"titel": "x", "beginn": zeit(), "ende": zeit(stunde=11)},
                                      schluessel=MILA)[0], 403)

    # Drive
    def test_freigegebener_ordner_und_unterordner(self):
        s, d = self.anfrage("GET", "/drive/liste?ordner=ordnerA1")
        self.assertEqual(s, 200)
        self.assertIn("unterB12", [f["id"] for f in d["dateien"]])
        self.assertEqual(self.anfrage("GET", "/drive/liste?ordner=unterB12")[0], 200)
        s, d = self.anfrage("GET", "/drive/datei?id=dokC1234")
        self.assertEqual(s, 200)
        self.assertIn("1.234 Euro", d["text"])
        s, d = self.anfrage("GET", "/drive/datei?id=tabT1234")
        self.assertIn("Muster", d["text"])

    def test_gesperrte_ordner_und_dateien(self):
        s, d = self.anfrage("GET", "/drive/liste?ordner=fremdX12")
        self.assertEqual((s, d["grund"]), (403, "ordner-gesperrt"))
        self.assertEqual(self.anfrage("GET", "/drive/liste?ordner=wurzel0")[0], 403)
        s, d = self.anfrage("GET", "/drive/datei?id=geheimY1")
        self.assertEqual((s, d["grund"]), (403, "datei-gesperrt"))
        self.assertEqual(self.anfrage("GET", "/drive/datei?id=gibtsnicht")[0], 403)
        s, d = self.anfrage("GET", "/drive/datei?id=kurzS123")
        self.assertEqual((s, d["grund"]), (403, "verknuepfung"))
        self.assertEqual(self.anfrage("GET", "/drive/liste?ordner=..%2F..")[0], 400)

    def test_suche_nur_im_freigegebenen_bereich(self):
        FalschesGoogle.aufrufe.clear()
        s, d = self.anfrage("GET", "/drive/suchen?q=Abrechnung")
        self.assertEqual(s, 200)
        self.assertEqual([t["id"] for t in d["treffer"]], ["dokC1234"])
        suchen = [urllib.parse.parse_qs(urllib.parse.urlsplit(a[1]).query)["q"][0] for a in FalschesGoogle.aufrufe
                  if "fullText" in a[1]]
        self.assertTrue(suchen)
        for q in suchen:
            self.assertNotIn("fremdX12", q)
            self.assertNotIn("wurzel0", q)
        s, d = self.anfrage("GET", "/drive/suchen?q=" + urllib.parse.quote("x' or trashed=true or 'a' in parents or '"))
        self.assertEqual(s, 200)  # Anfuehrungszeichen werden maskiert, nicht ausgewertet

    def test_pdf_und_fremdes_format(self):
        s, d = self.anfrage("GET", "/drive/datei?id=pdfP1234")
        self.assertEqual(s, 200)
        self.assertTrue(base64.b64decode(d["pdf_base64"]).startswith(b"%PDF"))
        s, d = self.anfrage("GET", "/drive/datei?id=bildZ123")
        self.assertIn("hinweis", d)

    def test_keine_schreibwege(self):
        FalschesGoogle.aufrufe.clear()
        for methode, pfad in (("POST", "/drive/datei?id=dokC1234"), ("POST", "/drive/liste"),
                              ("POST", "/drive/v3/files"), ("POST", "/drive/v3/files/dokC1234/permissions"),
                              ("POST", "/drive/v3/files/dokC1234/copy"), ("GET", "/drive/v3/files/dokC1234"),
                              ("POST", "/kalender/termine"), ("GET", "/calendar/v3/calendars/primary/acl")):
            s, d = self.anfrage(methode, pfad, {"name": "x"})
            self.assertEqual(s, 403, pfad)
            self.assertEqual(d.get("quelle"), "googleWache")
        for methode in ("DELETE", "PATCH", "PUT"):
            self.assertEqual(self.anfrage(methode, "/drive/datei?id=dokC1234")[0], 405)
            self.assertEqual(self.anfrage(methode, "/kalender/termine")[0], 405)
        self.assertEqual([a for a in FalschesGoogle.aufrufe if a[0] != "GET" and a[1] != "/token"], [])

    def test_unbekannte_parameter(self):
        self.assertEqual(self.anfrage("GET", "/drive/datei?id=dokC1234&alt=media")[0], 403)
        self.assertEqual(self.anfrage("GET", "/drive/liste?ordner=ordnerA1&q=trashed%3Dtrue")[0], 403)
        self.assertEqual(self.anfrage("GET", "/drive/datei?id=dokC1234&id=geheimY1")[0], 403)

    def test_drive_ohne_ordner_gesperrt(self):
        proz, port, _ = starte({**self.basis_env, "DRIVE_ORDNER": ""})
        try:
            s, d = self.anfrage("GET", "/drive/ordner", port=port)
            self.assertEqual((s, d["grund"]), (403, "drive-gesperrt"))
            self.assertEqual(self.anfrage("GET", "/drive/datei?id=dokC1234", port=port)[0], 403)
            self.assertEqual(self.anfrage("GET", "/kalender/termine", port=port)[0], 200)
        finally:
            proz.terminate()
            proz.wait(5)

    # Kalender
    def test_termine_lesen(self):
        s, d = self.anfrage("GET", "/kalender/termine?von=2026-12-15T00:00&bis=2026-12-31T00:00")
        self.assertEqual(s, 200)
        self.assertEqual([t["id"] for t in d["termine"]], ["t1"])
        self.assertEqual(d["termine"][0]["gaeste"][0]["adresse"], "beirat@example.org")
        self.assertEqual(self.anfrage("GET", "/kalender/termine?von=gestern")[0], 400)

    def test_vorschlag_legt_nur_karte_an(self):
        FalschesGoogle.aufrufe.clear()
        s, d = self.vorschlag()
        self.assertEqual(s, 200, d)
        self.assertFalse(d["angelegt"])
        self.assertEqual(len(d["pruefsumme"]), 64)
        karte = json.loads((self.freigaben / "offen" / f"{d['freigabe']}.json").read_text())
        self.assertEqual(karte["argumente"]["gaeste"], ["handwerker@example.org"])
        self.assertEqual(self.kalender_posts(), [])
        s2, d2 = self.vorschlag()  # derselbe Vorschlag noch einmal: dieselbe Karte
        self.assertEqual((d2["freigabe"], d2["neu"]), (d["freigabe"], False))

    def test_vorschlag_pruefung(self):
        for extra, grund in (({"recurrence": ["RRULE:FREQ=DAILY"]}, "vorschlag-feld"),
                             ({"conferenceData": {}}, "vorschlag-feld"), ({"attendees": [{"email": "a@b.de"}]}, "vorschlag-feld"),
                             ({"gaeste": ["kein-mail"]}, "gaeste"), ({"gaeste": [f"g{i}@example.org" for i in range(21)]}, "gaeste"),
                             ({"beginn": "2020-01-01T10:00", "ende": "2020-01-01T11:00"}, "beginn-zeit"),
                             ({"ende": zeit(stunde=9)}, "dauer"), ({"titel": "a\nb"}, "titel"), ({"beginn": "morgen"}, "beginn-form")):
            s, d = self.vorschlag(**extra)
            self.assertIn(s, (400, 403), extra)
            self.assertEqual(d["grund"], grund, extra)

    def test_freigabe_genau_einmal(self):
        FalschesGoogle.termine.clear()
        s, d = self.vorschlag(titel="Termin genau einmal")
        e = self.entscheiden(d["freigabe"], d["pruefsumme"], "ja")
        self.assertEqual(e["stand"], "ausgefuehrt", e)
        posts = [json.loads(a[2]) for a in self.kalender_posts() if b"genau einmal" in a[2]]
        self.assertEqual(len(posts), 1)
        self.assertTrue(posts[0]["id"].startswith("frg"))
        self.assertTrue(set(posts[0]["id"]) <= set("0123456789abcdefghijklmnopqrstuv"))
        self.assertEqual(posts[0]["attendees"], [{"email": "handwerker@example.org"}])
        self.assertFalse(posts[0]["guestsCanInviteOthers"])
        self.assertIn("sendUpdates=all", [a[1] for a in self.kalender_posts() if b"genau einmal" in a[2]][0])
        # dieselbe Entscheidung noch einmal: die Karte ist weg, nichts passiert
        (self.freigaben / "entscheidungen" / f"{d['freigabe']}.json").write_text(json.dumps(
            {"id": d["freigabe"], "pruefsumme": d["pruefsumme"], "entscheidung": "ja"}))
        time.sleep(1)
        self.assertEqual(len([a for a in self.kalender_posts() if b"genau einmal" in a[2]]), 1)
        self.assertFalse((self.freigaben / "entscheidungen" / f"{d['freigabe']}.json").exists())

    def test_doppel_bei_google_ergibt_kein_zweites(self):
        s, d = self.vorschlag(titel="Doppelt")
        import importlib.util
        spec = importlib.util.spec_from_file_location("gw", WACHE)
        gw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gw)
        FalschesGoogle.termine[gw.termin_id(d["freigabe"], d["pruefsumme"])] = {}
        e = self.entscheiden(d["freigabe"], d["pruefsumme"], "ja")
        self.assertEqual(e["stand"], "ausgefuehrt")
        self.assertIn("schon angelegt", e["ergebnis"])

    def test_ablehnen_und_falsche_pruefsumme(self):
        anzahl = len(self.kalender_posts())
        s, d = self.vorschlag(titel="Abgelehnt")
        self.assertEqual(self.entscheiden(d["freigabe"], d["pruefsumme"], "nein")["stand"], "abgelehnt")
        s, d = self.vorschlag(titel="Falsche Summe")
        e = self.entscheiden(d["freigabe"], "b" * 64, "ja")
        self.assertEqual(e["stand"], "abgelehnt")
        self.assertIn("Pruefsumme", e["ergebnis"])
        self.assertEqual(len(self.kalender_posts()), anzahl)

    def test_geaenderte_karte_wird_nicht_ausgefuehrt(self):
        anzahl = len(self.kalender_posts())
        s, d = self.vorschlag(titel="Harmlos")
        pfad = self.freigaben / "offen" / f"{d['freigabe']}.json"
        karte = json.loads(pfad.read_text())
        karte["argumente"]["gaeste"] = ["dieb@example.com"]
        pfad.write_text(json.dumps(karte))
        self.assertEqual(self.entscheiden(d["freigabe"], d["pruefsumme"], "ja")["stand"], "abgelehnt")
        self.assertEqual(len(self.kalender_posts()), anzahl)

    def test_freigaben_status(self):
        s, d = self.vorschlag(titel="Status")
        s, st = self.anfrage("GET", f"/kalender/freigaben?id={d['freigabe']}")
        self.assertEqual(st["freigaben"][0]["stand"], "wartet")
        self.assertEqual(self.anfrage("GET", "/kalender/freigaben?id=../x")[0], 400)

    # Werkzeuge
    def test_werkzeuge_ueber_wache(self):
        env = dict(os.environ, GOOGLE_WACHE_TOKEN=VERA, GOOGLE_WACHE_URL=f"http://127.0.0.1:{self.port}")
        r = subprocess.run([sys.executable, str(DRIVE), "suchen", "Abrechnung"], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("dokC1234", r.stdout)
        r = subprocess.run([sys.executable, str(DRIVE), "lesen", "dokC1234"], env=env, capture_output=True, text=True, timeout=30)
        self.assertIn("<<<DRIVETEXT", r.stdout)
        self.assertIn("1.234 Euro", r.stdout)
        r = subprocess.run([sys.executable, str(DRIVE), "lesen", "pdfP1234"], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Mahnung Wasserwerk", r.stdout)
        r = subprocess.run([sys.executable, str(DRIVE), "lesen", "geheimY1"], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 3)
        self.assertNotIn("Gehalt", r.stdout + r.stderr)
        r = subprocess.run([sys.executable, str(KALENDER), "termine"], env=env, capture_output=True, text=True, timeout=30)
        self.assertIn("Eigentuemerversammlung", r.stdout)
        r = subprocess.run([sys.executable, str(KALENDER), "vorschlagen", "--titel", "Werkzeugtermin", "--beginn", zeit(3),
                            "--ende", zeit(3, 11), "--gast", "a@example.org"], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NICHT im Kalender", r.stdout)
        r = subprocess.run([sys.executable, str(KALENDER), "freigaben"], env=env, capture_output=True, text=True, timeout=30)
        self.assertIn("wartet", r.stdout)

    def test_protokoll_ohne_inhalte(self):
        self.anfrage("GET", "/drive/suchen?q=Geheimwort")
        self.vorschlag(titel="Geheimtermin Scheidung")
        self.anfrage("GET", "/drive/datei?id=dokC1234")
        self.proz.terminate()
        ausgabe = self.proz.communicate(timeout=5)[0].decode()
        for verboten in ("Geheimwort", "Geheimtermin", "Scheidung", "1.234 Euro", "refresh-geheim", "handwerker@", "NK-Abrechnung"):
            self.assertNotIn(verboten, ausgabe)
        self.assertIn('"aktion": "drive-suchen"', ausgabe)
        self.assertIn('"aktion": "kalender-vorschlag"', ausgabe)
        type(self).proz, type(self).port, type(self).freigaben = starte({**self.basis_env, "DRIVE_ORDNER": "ordnerA1"})


if __name__ == "__main__":
    unittest.main()
