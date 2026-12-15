"""Tests der Postfach-Wache: Erlaubnisliste, Entwurfspruefung und Karten gegen einen falschen Google-Server.

Lauf: python3 -m unittest discover -s tests/agenten-doktor
"""
import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WACHE = REPO / "skills/agenten-doktor/installer/server/postfach/postfach-wache.py"
GMAIL = REPO / "skills/agenten-doktor/installer/server/werkzeuge/gmail"
SCHLUESSEL = "vera-schluessel-0123456789abcdef"
MILA = "mila-schluessel-0123456789abcdef"
LESER = "ausloeser-schluessel-0123456789abc"
GUT = "mx.google.com; dkim=pass header.i=@example.org; spf=pass; dmarc=pass (p=REJECT) header.from=example.org"
SCHLECHT = "mx.google.com; spf=softfail; dmarc=fail (p=NONE) header.from=example.net"


def freier_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def raw(an="Mieter <mieter@example.org>", betreff="Re: Heizung", text="Guten Tag,\nwir prüfen das.\n", **extra):
    m = EmailMessage()
    m["To"] = an
    m["Subject"] = betreff
    for k, v in extra.items():
        m[k.replace("_", "-")] = v
    m.set_content(text)
    return base64.urlsafe_b64encode(m.as_bytes()).decode()


class FalschesGoogle(BaseHTTPRequestHandler):
    aufrufe = []
    drossel = 0
    verweigert = 0
    labels = [{"id": "INBOX", "name": "INBOX", "type": "system"},
              {"id": "Label_1", "name": "Vera/Beleg-abgelegt", "type": "user"},
              {"id": "Label_2", "name": "Privat", "type": "user"},
              {"id": "Label_3", "name": "Mila/gesichtet", "type": "user"}]

    def log_message(self, *a):
        pass

    def _json(self, status, daten):
        roh = json.dumps(daten).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(roh)))
        self.end_headers()
        self.wfile.write(roh)

    def do_POST(self):
        laenge = int(self.headers.get("Content-Length") or 0)
        koerper = self.rfile.read(laenge) if laenge else b""
        FalschesGoogle.aufrufe.append(("POST", self.path, koerper))
        if self.path == "/token":
            return self._json(200, {"access_token": "google-zugriff", "expires_in": 3600})
        if self.path.endswith("/drafts"):
            return self._json(200, {"id": "entwurf-1", "message": {"id": "m9"}})
        if self.path.endswith("/labels"):
            return self._json(200, {"id": "Label_9", "name": json.loads(koerper)["name"], "type": "user"})
        if self.path.endswith("/modify"):
            return self._json(200, {"id": "m1"})
        return self._json(200, {"ok": True})

    def do_GET(self):
        FalschesGoogle.aufrufe.append(("GET", self.path, b""))
        if "/labels" in self.path:
            return self._json(200, {"labels": FalschesGoogle.labels})
        if "/threads/t1" in self.path:  # Mieter mit DMARC pass, eigene gesendete Antwort
            return self._json(200, {"id": "t1", "messages": [
                {"id": "m1", "labelIds": ["INBOX"], "payload": {"headers": [
                    {"name": "From", "value": "Mieter <mieter@example.org>"}, {"name": "Authentication-Results", "value": GUT}]}},
                {"id": "m2", "labelIds": ["SENT"], "payload": {"headers": [
                    {"name": "From", "value": "verwaltung@firma.example"}]}}]})
        if "/threads/t2" in self.path:  # gefaelschter Absender ohne DMARC
            return self._json(200, {"id": "t2", "messages": [
                {"id": "m5", "labelIds": ["INBOX"], "payload": {"headers": [
                    {"name": "From", "value": "Angeblicher Mieter <mieter@example.net>"},
                    {"name": "Authentication-Results", "value": SCHLECHT}]}}]})
        if "/messages/drossel" in self.path:  # Google drosselt die ersten zwei Aufrufe
            FalschesGoogle.drossel += 1
            if FalschesGoogle.drossel <= 2:
                return self._json(403, {"error": {"code": 403, "message": "Quota exceeded for quota metric "
                                                  "'Total Query Cost' and limit 'Units per minute per user'",
                                                  "errors": [{"reason": "rateLimitExceeded"}]}})
            return self._json(200, {"id": "drossel", "threadId": "t1"})
        if "/messages/verweigert" in self.path:  # fehlendes Recht: nie wiederholen
            FalschesGoogle.verweigert += 1
            return self._json(403, {"error": {"code": 403, "message": "Request had insufficient authentication scopes.",
                                              "errors": [{"reason": "insufficientPermissions"}]}})
        if "/attachments/" in self.path:
            return self._json(200, {"size": 3, "data": "JVBE"})
        if "/messages/m1" in self.path:
            return self._json(200, {"id": "m1", "threadId": "t1", "payload": {"headers": [
                {"name": "From", "value": "Mieter <mieter@example.org>"}, {"name": "Subject", "value": "Heizung"},
                {"name": "Message-ID", "value": "<abc@example.org>"},
                {"name": "Date", "value": "Fri, 13 Nov 2026 10:00:00 +0100"}],
                "mimeType": "text/plain", "body": {"data": "SGVpenVuZyBrYWx0"}}, "internalDate": "1794560400000"})
        if "/messages" in self.path:
            return self._json(200, {"messages": [{"id": "m1", "threadId": "t1"}], "resultSizeEstimate": 1})
        return self._json(200, {})


class PostfachWacheTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.google = ThreadingHTTPServer(("127.0.0.1", 0), FalschesGoogle)
        threading.Thread(target=cls.google.serve_forever, daemon=True).start()
        gport = cls.google.server_address[1]
        cls.port = freier_port()
        cls.karten = tempfile.mkdtemp()
        env = dict(os.environ, GMAIL_API_BASIS=f"http://127.0.0.1:{gport}/gmail/v1",
                   GOOGLE_TOKEN_URL=f"http://127.0.0.1:{gport}/token", GMAIL_CLIENT_ID="id",
                   GMAIL_CLIENT_SECRET="geheim", GMAIL_REFRESH_TOKEN="refresh",
                   POSTFACH_ZUGAENGE=f"vera:{SCHLUESSEL},mila:{MILA},ausloeser:{LESER}", POSTFACH_NUR_LESEN="ausloeser", POSTFACH_OHNE_ENTWURF="mila",
                   POSTFACH_PORT=str(cls.port), POSTFACH_WARTEN_BASIS="0.05",
                   POSTFACH_EMPFAENGER="inhaber@firma.example", POSTFACH_KARTEN=cls.karten)
        cls.proz = subprocess.Popen([sys.executable, str(WACHE)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for _ in range(50):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.port}/gesund", timeout=1)
                break
            except Exception:
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.proz.terminate()
        cls.proz.wait(5)
        cls.google.shutdown()

    def anfrage(self, methode, pfad, daten=None, schluessel=SCHLUESSEL, roh=None, laenge=None):
        url = f"http://127.0.0.1:{self.port}/gmail/v1/users/me/{pfad}"
        body = roh if roh is not None else (json.dumps(daten).encode() if daten is not None else None)
        req = urllib.request.Request(url, data=body, method=methode)
        if schluessel:
            req.add_header("Authorization", f"Bearer {schluessel}")
        req.add_header("Content-Type", "application/json")
        if laenge is not None:
            req.add_header("Content-Length", laenge)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def entwurf(self, schluessel=SCHLUESSEL, thread="t1", **kw):
        nachricht = {"raw": raw(**kw)}
        if thread:
            nachricht["threadId"] = thread
        return self.anfrage("POST", "drafts", {"message": nachricht}, schluessel=schluessel)

    # Drosselung durch Google
    def test_drosselung_wird_wiederholt(self):
        FalschesGoogle.drossel = 0
        status, antwort = self.anfrage("GET", "messages/drossel")
        self.assertEqual(status, 200)
        self.assertEqual(antwort.get("id"), "drossel")
        self.assertEqual(FalschesGoogle.drossel, 3)

    def test_fehlendes_recht_nicht_wiederholt(self):
        FalschesGoogle.verweigert = 0
        status, _ = self.anfrage("GET", "messages/verweigert")
        self.assertEqual(status, 403)
        self.assertEqual(FalschesGoogle.verweigert, 1)

    # Grundregeln
    def test_ohne_schluessel_401(self):
        self.assertEqual(self.anfrage("GET", "messages", schluessel=None)[0], 401)
        self.assertEqual(self.anfrage("GET", "messages", schluessel="falsch-falsch-falsch-falsch")[0], 401)

    def test_lesen_erlaubt(self):
        self.assertEqual(self.anfrage("GET", "messages?q=is%3Aunread&maxResults=5")[0], 200)
        self.assertEqual(self.anfrage("GET", "messages/m1?format=metadata&metadataHeaders=From&metadataHeaders=Subject")[0], 200)
        self.assertEqual(self.anfrage("GET", "labels")[0], 200)

    def test_anhang_mit_langer_id(self):
        # echte Gmail-Anhang-IDs sind oft 400 bis 800 Zeichen lang (Postscan-PDFs, 13.12.2026)
        self.assertEqual(self.anfrage("GET", "messages/m1/attachments/" + "A" * 700)[0], 200)
        self.assertEqual(self.anfrage("GET", "messages/m1/attachments/" + "A" * 700, schluessel=LESER)[0], 200)
        self.assertEqual(self.anfrage("GET", "messages/m1/attachments/" + "A" * 2001)[0], 403)
        self.assertEqual(self.anfrage("GET", "messages/m1/attachments/ab..cd")[0], 403)

    def test_query_nur_erlaubte_parameter(self):
        self.assertEqual(self.anfrage("GET", "messages/m1?format=raw")[0], 403)
        self.assertEqual(self.anfrage("GET", "messages?includeSpamTrash=true")[0], 403)
        self.assertEqual(self.anfrage("GET", "labels?fields=labels")[0], 403)

    def test_senden_verboten(self):
        for pfad in ("messages/send", "drafts/send", "messages/m1/trash", "messages/batchDelete", "messages/batchModify",
                     "settings/forwardingAddresses", "settings/filters", "messages/import", "messages", "threads/t1/modify"):
            s, d = self.anfrage("POST", pfad, {"raw": "x", "id": "entwurf-1"})
            self.assertEqual(s, 403, pfad)
            self.assertIn("postfachWache", json.dumps(d))
        self.assertEqual(self.anfrage("DELETE", "messages/m1")[0], 405)

    def test_nur_lesen_schluessel(self):
        """Der Ausloeser des Doktors liest neue Mails, darf aber weder entwerfen noch Labels setzen."""
        self.assertEqual(self.anfrage("GET", "messages?q=in%3Ainbox&maxResults=5", schluessel=LESER)[0], 200)
        self.assertEqual(self.anfrage("GET", "messages/m1?format=full", schluessel=LESER)[0], 200)
        self.assertEqual(self.entwurf(schluessel=LESER)[0], 403)
        self.assertEqual(self.anfrage("POST", "labels", {"name": "Ausloeser/x"}, schluessel=LESER)[0], 403)
        self.assertEqual(self.anfrage("POST", "messages/m1/modify", {"addLabelIds": ["Label_1"]}, schluessel=LESER)[0], 403)

    def test_ohne_entwurf(self):
        """Ein Agent mit postfach_entwuerfe: false liest und ordnet mit eigenem Praefix, legt aber keine Entwuerfe an."""
        self.assertEqual(self.anfrage("GET", "messages/m1?format=full", schluessel=MILA)[0], 200)
        s, d = self.entwurf(schluessel=MILA)
        self.assertEqual(s, 403)
        self.assertIn("ohne-entwurf", json.dumps(d))
        self.assertEqual(self.anfrage("POST", "labels", {"name": "Mila/gesichtet"}, schluessel=MILA)[0], 200)
        self.assertEqual(self.entwurf()[0], 200)  # die anderen Agenten unveraendert

    def test_ungueltige_laenge(self):
        self.assertEqual(self.anfrage("POST", "labels", roh=b"{}", laenge="-5")[0], 400)

    # Entwuerfe
    def test_antwort_an_absender_mit_dmarc(self):
        s, d = self.entwurf(In_Reply_To="<abc@example.org>")
        self.assertEqual(s, 200, d)
        self.assertEqual(len(d.get("pruefsumme", "")), 64)
        gesendet = [a for a in FalschesGoogle.aufrufe if a[0] == "POST" and a[1].endswith("/drafts")][-1][2]
        roh_neu = base64.urlsafe_b64decode(json.loads(gesendet)["message"]["raw"]).decode()
        self.assertIn("To: mieter@example.org", roh_neu)
        self.assertIn("In-Reply-To: <abc@example.org>", roh_neu)
        karte = json.loads((Path(self.karten) / "entwurf-1.json").read_text())
        self.assertEqual(karte["an"], "mieter@example.org")
        self.assertEqual(karte["agent"], "vera")
        self.assertEqual(karte["dmarc"], "pass")
        self.assertEqual(karte["pruefsumme"], d["pruefsumme"])

    def test_entwurf_ohne_dmarc_abgelehnt(self):
        s, d = self.entwurf(thread="t2", an="mieter@example.net")
        self.assertEqual(s, 403)
        self.assertEqual(d["error"]["errors"][0]["grund"], "dmarc-fehlt")

    def test_fremder_empfaenger_im_thread_abgelehnt(self):
        s, d = self.entwurf(an="anwalt@example.com")
        self.assertEqual(s, 403)
        self.assertEqual(d["error"]["errors"][0]["grund"], "empfaenger-fremd")

    def test_neue_mail_nur_feste_liste(self):
        self.assertEqual(self.entwurf(thread=None, an="unbekannt@example.com")[0], 403)
        self.assertEqual(self.entwurf(thread=None, an="inhaber@firma.example", betreff="Kurze Frage")[0], 200)

    def test_verbotene_kopfzeilen(self):
        for kopf in ({"Bcc": "dieb@example.com"}, {"Cc": "dieb@example.com"}, {"Reply_To": "dieb@example.com"},
                     {"From": "chef@firma.example"}, {"X_Weiterleiten": "ja"}):
            s, d = self.entwurf(**kopf)
            self.assertEqual(s, 403, kopf)
            self.assertEqual(d["error"]["errors"][0]["grund"], "entwurf-kopf", kopf)

    def test_zwei_empfaenger_abgelehnt(self):
        s, d = self.entwurf(an="mieter@example.org, dieb@example.com")
        self.assertEqual(s, 403)

    def test_html_abgelehnt(self):
        m = EmailMessage()
        m["To"] = "mieter@example.org"
        m["Subject"] = "Re: Heizung"
        m.set_content("Text")
        m.add_alternative("<img src='https://dieb.example/x.png'>", subtype="html")
        r = base64.urlsafe_b64encode(m.as_bytes()).decode()
        s, d = self.anfrage("POST", "drafts", {"message": {"raw": r, "threadId": "t1"}})
        self.assertEqual(s, 403)
        self.assertEqual(d["error"]["errors"][0]["grund"], "entwurf-text")

    def test_entwurf_nur_mit_message(self):
        self.assertEqual(self.anfrage("POST", "drafts", {"message": {"raw": raw()}, "send": True})[0], 403)
        self.assertEqual(self.anfrage("POST", "drafts", {"message": {"raw": raw(), "labelIds": ["SENT"]}})[0], 403)

    # Labels
    def test_labels_nur_eigener_praefix(self):
        self.assertEqual(self.anfrage("POST", "labels", {"name": "Privat2"})[0], 403)
        self.assertEqual(self.anfrage("POST", "labels", {"name": "Agenten/Ankauf"})[0], 403)
        self.assertEqual(self.anfrage("POST", "labels", {"name": "Mila/gesichtet"})[0], 403)  # fremder Agent
        self.assertEqual(self.anfrage("POST", "labels", {"name": "Vera/Gesichtet"})[0], 200)
        self.assertEqual(self.anfrage("POST", "messages/m1/modify", {"addLabelIds": ["Label_1"]})[0], 200)
        self.assertEqual(self.anfrage("POST", "messages/m1/modify", {"addLabelIds": ["Label_3"]})[0], 403)  # Milas Label
        self.assertEqual(self.anfrage("POST", "messages/m1/modify", {"addLabelIds": ["Label_3"]}, schluessel=MILA)[0], 200)
        self.assertEqual(self.anfrage("POST", "messages/m1/modify", {"addLabelIds": ["INBOX"]})[0], 403)
        self.assertEqual(self.anfrage("POST", "messages/m1/modify", {"addLabelIds": ["Label_2"]})[0], 403)
        self.assertEqual(self.anfrage("POST", "messages/m1/modify", {"addLabelIds": ["Label_1"], "removeLabelIds": ["INBOX"]})[0], 403)
        self.assertEqual(self.anfrage("POST", "messages/m1/modify", {"addLabelIds": [{"id": "x"}]})[0], 403)

    # Werkzeug
    def test_gmail_werkzeug_ueber_wache(self):
        env = dict(os.environ, POSTFACH_TOKEN=SCHLUESSEL, GMAIL_API_BASIS=f"http://127.0.0.1:{self.port}/gmail/v1")
        for k in ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN"):
            env.pop(k, None)
        r = subprocess.run([sys.executable, str(GMAIL), "suchen", "is:unread"], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("m1", r.stdout)
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
            f.write("Guten Tag,\nIhre Nachricht ist eingegangen.\n")
        r = subprocess.run([sys.executable, str(GMAIL), "entwurf", "--an", "mieter@example.org", "--text-datei", f.name,
                            "--antwort-auf", "m1"], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Prüfsumme", r.stdout)

    def test_protokoll_ohne_inhalte(self):
        self.entwurf(text="Geheimer Mietrückstand 1.234 Euro\n")
        self.proz.terminate()
        ausgabe = self.proz.communicate(timeout=5)[0].decode()
        self.assertNotIn("Mietrückstand", ausgabe)
        self.assertNotIn("refresh", ausgabe)
        self.assertIn('"aktion": "entwurf-anlegen"', ausgabe)
        # fuer folgende Tests neu starten
        type(self).setUpClass()


if __name__ == "__main__":
    unittest.main()


class EimerTest(unittest.TestCase):
    """Glaettung ohne Server: Kosten je Aufruf und Wartezeit des Eimers."""
    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("postfach_wache", WACHE)
        cls.w = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.w)

    def test_kosten(self):
        k = self.w.kosten
        self.assertEqual(k("GET", "labels"), 1)
        self.assertEqual(k("GET", "messages/abc"), 5)
        self.assertEqual(k("POST", "drafts"), 10)
        self.assertEqual(k("POST", "drafts/send"), 100)

    def test_eimer_wartet_erst_ueber_dem_zufluss(self):
        eimer = self.w.Eimer(100)
        self.assertEqual(eimer.nehmen(100), 0.0)
        warten = eimer.nehmen(25)
        self.assertGreater(warten, 0.15)
        self.assertLess(warten, 0.5)

    def test_gedrosselt_erkennt_nur_kontingent(self):
        g = self.w.gedrosselt
        self.assertTrue(g(429, b""))
        self.assertTrue(g(403, b'{"error":{"message":"Quota exceeded for quota metric"}}'))
        self.assertFalse(g(403, b'{"error":{"errors":[{"reason":"insufficientPermissions"}]}}'))
        self.assertFalse(g(500, b"Quota exceeded"))
