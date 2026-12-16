"""Konnektor fuer Claude: OAuth nach der MCP-Spezifikation (Registrierung, PKCE, Token, Erneuerung) und die
vier Werkzeuge. Team-Chat und Leitstand sind hier Attrappen; es gibt kein Werkzeug, das freigibt oder sendet.

Lauf: python3 -m unittest discover -s tests/agenten-doktor
"""
import base64
import hashlib
import importlib.util
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PFAD = REPO / "skills/agenten-doktor/installer/server/konnektor/konnektor.py"
CLAUDE = "https://claude.ai/api/mcp/auth_callback"
BASIS = "https://leitstand.example.org"


class Attrappe(BaseHTTPRequestHandler):
    """Team-Chat (/api/v1/...) und Leitstand (/api/lage) in einem."""
    posts: list = []
    entscheidungen: list = []
    mitglieder = {"r-mila": {"u-chef", "u-kollege"}, "r-kai": {"u-chef"}}
    threads: dict = {}

    def log_message(self, *a):
        pass

    def antwort(self, code, d):
        b = json.dumps(d).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def nutzer(self):
        return {"tok-chef": "u-chef", "tok-kollege": "u-kollege"}.get(self.headers.get("X-Auth-Token"))

    def do_GET(self):
        if self.path == "/api/lage":
            Attrappe.lage_kopf = self.headers.get("X-Leitstand-Benutzer")
            return self.antwort(200, {
                "team": [{"name": "Mila", "rolle": "Verwaltung", "letzte": "2026-12-15T10:00:00+00:00"}],
                "offen": [{"titel": "Mieterhöhung Haus 3", "agent_name": "Mila", "zeit": "2026-12-15T09:00:00+00:00", "dringend": True}],
                "nahaus": [{"werkzeug": "aufgabe_anlegen", "agent_name": "Mila", "stand": "wartet", "zeit": "2026-12-15T09:00:00+00:00"},
                           {"werkzeug": "alt", "stand": "ausgefuehrt"}],
                "kalender": [], "browser": [], "entwuerfe": [{"an": "a@b.de", "betreff": "Termin", "stand": "wartet", "agent_name": "Mila"}]})
        if self.path.startswith("/api/v1/chat.getThreadMessages"):
            if not self.nutzer():
                return self.antwort(401, {"success": False})
            tmid = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)["tmid"][0]
            return self.antwort(200, {"success": True, "messages": Attrappe.threads.get(tmid, [])})
        self.antwort(404, {})

    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/api/konnektor-entscheidung":
            Attrappe.entscheidungen.append({"schluessel": self.headers.get("X-Konnektor-Schluessel"), **d})
            return self.antwort(200, {"ok": True})
        if self.path == "/api/v1/chat.postMessage":
            uid = self.nutzer()
            if not uid:
                return self.antwort(401, {"success": False})
            if uid not in Attrappe.mitglieder.get(d["roomId"], set()):
                return self.antwort(400, {"success": False, "error": "error-not-allowed"})
            mid = f"m{len(Attrappe.posts) + 1}"
            Attrappe.posts.append({"uid": uid, **d})
            return self.antwort(200, {"success": True, "message": {"_id": mid}})
        self.antwort(404, {})


def starten(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class KonnektorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        (cls.tmp / "leitstand").mkdir()
        (cls.tmp / "leitstand" / "benutzer.json").write_text(json.dumps({
            "konten": {"chef@firma.example": "chef", "postfach@firma.example": "kollege"},
            "benutzer": {"chef": {"name": "Chef", "chat": "chef", "konnektor": True},
                         "kollege": {"name": "Kollege (postfach@)", "chat": "kollege", "konnektor": True, "freigeben": True},
                         "team": {"name": "Team"}}}))
        (cls.tmp / "leitstand" / "konfig.json").write_text(json.dumps({"bots": {
            "mila": {"name": "Mila", "rid": "r-mila", "user_id": "u-mila"},
            "kai": {"name": "Kai", "rid": "r-kai", "user_id": "u-kai"}}}))
        (cls.tmp / "chat.json").write_text(json.dumps({"chef": {"user_id": "u-chef", "token": "tok-chef"},
                                                       "kollege": {"user_id": "u-kollege", "token": "tok-kollege"}}))
        cls.attrappe = starten(Attrappe)
        url = f"http://127.0.0.1:{cls.attrappe.server_address[1]}"
        os.environ.update({"KONNEKTOR_BASIS": BASIS, "KONNEKTOR_DATEN": str(cls.tmp / "daten"),
                           "KONNEKTOR_LEITSTAND_DATEN": str(cls.tmp / "leitstand"), "KONNEKTOR_CHAT": str(cls.tmp / "chat.json"),
                           "RC_URL": url, "LEITSTAND_URL": url})
        spec = importlib.util.spec_from_file_location("konnektor_t", PFAD)
        cls.k = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.k)
        cls.srv = starten(cls.k.Handler)
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.attrappe.shutdown()

    def setUp(self):
        self.k._zaehler.clear()

    # ---- Helfer
    def anfrage(self, methode, pfad, daten=None, form=None, kopf=None, folgen=False):
        body, k = None, dict(kopf or {})
        if daten is not None:
            body, k["Content-Type"] = json.dumps(daten).encode(), "application/json"
        if form is not None:
            body, k["Content-Type"] = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
        req = urllib.request.Request(self.url + pfad, data=body, method=methode, headers=k)

        class KeinFolgen(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **kw):
                return None
        oeffner = urllib.request.build_opener() if folgen else urllib.request.build_opener(KeinFolgen)
        try:
            with oeffner.open(req, timeout=10) as r:
                return r.status, dict(r.headers), r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read().decode()

    def registrieren(self, methode="none"):
        s, _, b = self.anfrage("POST", "/konnektor/register", {"redirect_uris": [CLAUDE], "client_name": "Claude",
                                                              "token_endpoint_auth_method": methode})
        self.assertEqual(s, 201, b)
        return json.loads(b)

    def anmelden(self, person_kopf, client=None, verifier="v" * 50):
        client = client or self.registrieren()
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        p = {"client_id": client["client_id"], "redirect_uri": CLAUDE, "response_type": "code", "state": "s1",
             "code_challenge": challenge, "code_challenge_method": "S256", "resource": BASIS + "/mcp"}
        s, _, seite = self.anfrage("GET", "/konnektor/authorize?" + urllib.parse.urlencode(p), kopf=person_kopf)
        self.assertEqual(s, 200, seite)
        nonce = seite.split('name=nonce value="')[1].split('"')[0]
        s, h, _ = self.anfrage("POST", "/konnektor/authorize", form={"nonce": nonce, "entscheidung": "ja"},
                               kopf={**person_kopf, "Origin": "null"})
        self.assertEqual(s, 302)
        ziel = urllib.parse.urlsplit(h["Location"])
        q = dict(urllib.parse.parse_qsl(ziel.query))
        self.assertEqual((ziel.scheme + "://" + ziel.netloc + ziel.path, q["state"], q["iss"]), (CLAUDE, "s1", BASIS))
        return client, q["code"], verifier

    def token(self, person_kopf):
        client, code, verifier = self.anmelden(person_kopf)
        s, _, b = self.anfrage("POST", "/konnektor/token", form={"grant_type": "authorization_code", "code": code,
                               "redirect_uri": CLAUDE, "client_id": client["client_id"], "code_verifier": verifier})
        self.assertEqual(s, 200, b)
        return client, json.loads(b)

    def mcp(self, token, methode, params=None, rid=1):
        s, h, b = self.anfrage("POST", "/mcp", {"jsonrpc": "2.0", "id": rid, "method": methode, "params": params or {}},
                               kopf={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"})
        return s, h, (json.loads(b) if b else None)

    def werkzeug(self, token, name, argumente=None):
        s, _, d = self.mcp(token, "tools/call", {"name": name, "arguments": argumente or {}})
        self.assertEqual(s, 200, d)
        return d["result"]["content"][0]["text"], d["result"]["isError"]

    # ---- OAuth
    def test_metadaten(self):
        s, _, b = self.anfrage("GET", "/.well-known/oauth-protected-resource/mcp")
        d = json.loads(b)
        self.assertEqual((d["resource"], d["authorization_servers"]), (BASIS + "/mcp", [BASIS]))
        d = json.loads(self.anfrage("GET", "/.well-known/oauth-authorization-server")[2])
        self.assertEqual(d["code_challenge_methods_supported"], ["S256"])
        self.assertEqual(d["registration_endpoint"], BASIS + "/konnektor/register")

    def test_ohne_token_401_mit_hinweis(self):
        s, h, _ = self.mcp("", "tools/list")
        self.assertEqual(s, 401)
        self.assertIn("resource_metadata=", h["WWW-Authenticate"])
        self.assertEqual(self.mcp("erfunden", "tools/list")[0], 401)

    def test_registrierung_nur_claude(self):
        s, _, b = self.anfrage("POST", "/konnektor/register", {"redirect_uris": ["https://boese.example/cb"]})
        self.assertEqual((s, json.loads(b)["error"]), (400, "invalid_redirect_uri"))

    def test_fremde_und_lesende_person_abgewiesen(self):
        client = self.registrieren()
        p = {"client_id": client["client_id"], "redirect_uri": CLAUDE, "response_type": "code",
             "code_challenge": "x" * 43, "code_challenge_method": "S256"}
        q = "/konnektor/authorize?" + urllib.parse.urlencode(p)
        self.assertEqual(self.anfrage("GET", q, kopf={"X-Leitstand-Email": "fremd@example.org"})[0], 403)
        self.assertEqual(self.anfrage("GET", q, kopf={"X-Leitstand-Benutzer": "team"})[0], 403, "ohne konnektor: true")
        self.assertEqual(self.anfrage("GET", q)[0], 403, "ohne Anmeldung")
        p["code_challenge_method"] = "plain"
        self.assertEqual(self.anfrage("GET", "/konnektor/authorize?" + urllib.parse.urlencode(p),
                                      kopf={"X-Leitstand-Benutzer": "chef"})[0], 400, "nur S256")

    def test_nonce_gehoert_der_person(self):
        client = self.registrieren()
        p = {"client_id": client["client_id"], "redirect_uri": CLAUDE, "response_type": "code",
             "code_challenge": "x" * 43, "code_challenge_method": "S256"}
        seite = self.anfrage("GET", "/konnektor/authorize?" + urllib.parse.urlencode(p), kopf={"X-Leitstand-Benutzer": "chef"})[2]
        nonce = seite.split('name=nonce value="')[1].split('"')[0]
        s, _, _ = self.anfrage("POST", "/konnektor/authorize", form={"nonce": nonce, "entscheidung": "ja"},
                               kopf={"X-Leitstand-Email": "postfach@firma.example"})
        self.assertEqual(s, 400, "Zustimmung des einen gilt nicht fuer die andere")
        s, _, _ = self.anfrage("POST", "/konnektor/authorize", form={"nonce": "erfunden", "entscheidung": "ja"},
                               kopf={"X-Leitstand-Benutzer": "chef"})
        self.assertEqual(s, 400)

    def test_pkce_und_code_einmalig(self):
        client, code, _ = self.anmelden({"X-Leitstand-Benutzer": "chef"})
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": CLAUDE, "client_id": client["client_id"]}
        s, _, b = self.anfrage("POST", "/konnektor/token", form={**form, "code_verifier": "falsch" * 10})
        self.assertEqual((s, json.loads(b)["error"]), (400, "invalid_grant"))
        s, _, _ = self.anfrage("POST", "/konnektor/token", form={**form, "code_verifier": "v" * 50})
        self.assertEqual(s, 400, "Code ist nach dem ersten Versuch verbraucht")

    def test_vertraulicher_client_braucht_geheimnis(self):
        client = self.registrieren("client_secret_post")
        client2, code, verifier = self.anmelden({"X-Leitstand-Benutzer": "chef"}, client)
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": CLAUDE,
                "client_id": client["client_id"], "code_verifier": verifier}
        self.assertEqual(self.anfrage("POST", "/konnektor/token", form=form)[0], 401)
        _, code, verifier = self.anmelden({"X-Leitstand-Benutzer": "chef"}, client)
        form.update(code=code, client_secret=client["client_secret"])
        self.assertEqual(self.anfrage("POST", "/konnektor/token", form=form)[0], 200)

    def test_erneuern_rotiert(self):
        client, t = self.token({"X-Leitstand-Benutzer": "chef"})
        form = {"grant_type": "refresh_token", "refresh_token": t["refresh_token"], "client_id": client["client_id"]}
        s, _, b = self.anfrage("POST", "/konnektor/token", form=form)
        self.assertEqual(s, 200)
        neu = json.loads(b)
        self.assertNotEqual(neu["access_token"], t["access_token"])
        self.assertEqual(self.anfrage("POST", "/konnektor/token", form=form)[0], 400, "altes Erneuerungstoken ist verbraucht")
        self.assertEqual(self.mcp(neu["access_token"], "ping")[0], 200)

    def test_token_nur_als_hash_gespeichert(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        roh = (self.tmp / "daten" / "tokens.json").read_text()
        self.assertNotIn(t["access_token"], roh)
        self.assertNotIn(t["refresh_token"], roh)

    def test_entzug_wirkt_sofort(self):
        _, t = self.token({"X-Leitstand-Email": "postfach@firma.example"})
        self.assertEqual(self.mcp(t["access_token"], "ping")[0], 200)
        datei = self.tmp / "leitstand" / "benutzer.json"
        alt = datei.read_text()
        d = json.loads(alt)
        d["benutzer"]["kollege"]["konnektor"] = False
        datei.write_text(json.dumps(d))
        try:
            self.assertEqual(self.mcp(t["access_token"], "ping")[0], 401)
        finally:
            datei.write_text(alt)

    # ---- MCP und Werkzeuge
    def test_initialize_und_liste_ohne_veraenderndes_werkzeug(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        s, _, d = self.mcp(t["access_token"], "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                                               "clientInfo": {"name": "t", "version": "1"}})
        self.assertEqual(d["result"]["protocolVersion"], "2025-06-18")
        s, _, _ = self.anfrage("POST", "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"},
                               kopf={"Authorization": f"Bearer {t['access_token']}"})
        self.assertEqual(s, 202)
        namen = {w["name"] for w in self.mcp(t["access_token"], "tools/list")[2]["result"]["tools"]}
        self.assertEqual(namen, {"team_lage", "freigaben_offen", "auftrag_geben", "auftrag_status", "auftrag_abwarten", "auftrag_antworten"})
        self.assertFalse(namen & {"freigeben", "ablehnen", "senden"})
        self.assertEqual(self.mcp(t["access_token"], "gibtsnicht")[2]["error"]["code"], -32601)

    def test_auftrag_mit_eigenem_chatkonto_und_status(self):
        _, t = self.token({"X-Leitstand-Email": "postfach@firma.example"})
        vorher = len(Attrappe.posts)
        text, fehler = self.werkzeug(t["access_token"], "auftrag_geben", {"agent": "mila", "auftrag": "Bitte Mieterliste prüfen"})
        self.assertFalse(fehler, text)
        post = Attrappe.posts[-1]
        self.assertEqual((post["uid"], post["roomId"]), ("u-kollege", "r-mila"))
        self.assertTrue(post["text"].startswith("Bitte Mieterliste prüfen") and post["text"].endswith("(Auftrag über Claude)"))
        mid = f"m{vorher + 1}"
        self.assertIn(mid, text)
        text, _ = self.werkzeug(t["access_token"], "auftrag_status", {"auftrag_id": mid})
        self.assertIn("Noch keine Antwort", text)
        Attrappe.threads[mid] = [{"u": {"_id": "u-mila", "name": "Mila"}, "msg": "Erledigt, 12 Mieter.", "ts": "2026-12-16T09:00:00.000Z"}]
        text, _ = self.werkzeug(t["access_token"], "auftrag_status", {"auftrag_id": mid})
        self.assertIn("Erledigt, 12 Mieter.", text)
        self.assertIn("10:00", text, "deutsche Zeit")
        # fremde Auftraege sind nicht lesbar
        _, t2 = self.token({"X-Leitstand-Benutzer": "chef"})
        self.assertTrue(self.werkzeug(t2["access_token"], "auftrag_status", {"auftrag_id": mid})[1])

    def test_kein_auftrag_ohne_mitgliedschaft(self):
        _, t = self.token({"X-Leitstand-Email": "postfach@firma.example"})
        text, fehler = self.werkzeug(t["access_token"], "auftrag_geben", {"agent": "Kai", "auftrag": "x"})
        self.assertTrue(fehler)
        self.assertIn("keinen Auftrag", text)
        self.assertTrue(self.werkzeug(t["access_token"], "auftrag_geben", {"agent": "niemand", "auftrag": "x"})[1])

    def test_lage_und_freigaben_nur_lesen(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        text, fehler = self.werkzeug(t["access_token"], "freigaben_offen")
        self.assertFalse(fehler)
        self.assertIn("Mieterhöhung Haus 3", text)
        self.assertIn("aufgabe_anlegen", text)
        self.assertNotIn("alt (", text, "erledigte Freigaben nicht")
        self.assertIn(BASIS + "/", text)
        self.assertEqual(Attrappe.lage_kopf, "chef", "Leitstand sieht die Person, nicht den Inhaber")
        text, _ = self.werkzeug(t["access_token"], "team_lage")
        self.assertIn("Mila (Verwaltung)", text)
        self.assertIn("Offen im Leitstand: 3", text)

    def test_protokoll_ohne_inhalt(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        self.werkzeug(t["access_token"], "auftrag_geben", {"agent": "Mila", "auftrag": "GEHEIMER-INHALT-123"})
        roh = (self.tmp / "daten" / "protokoll.jsonl").read_text()
        self.assertIn('"werkzeug": "auftrag_geben"', roh)
        self.assertNotIn("GEHEIMER-INHALT-123", roh)

    def test_begrenzung(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        codes = [self.mcp(t["access_token"], "ping")[0] for _ in range(62)]
        self.assertEqual(codes[-1], 429)

    def test_abwarten_ohne_task(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        text, _ = self.werkzeug(t["access_token"], "auftrag_geben", {"agent": "Mila", "auftrag": "Warte-Test"})
        mid = text.split("Auftrags-ID: ")[1].split()[0]
        text, fehler = self.werkzeug(t["access_token"], "auftrag_abwarten", {"auftrag_id": mid, "sekunden": 1})
        self.assertFalse(fehler)
        self.assertIn("läuft noch", text)
        Attrappe.threads[mid] = [{"u": {"_id": "u-mila", "name": "Mila"}, "msg": "Fertig.", "ts": "2026-12-16T09:00:00.000Z"}]
        text, _ = self.werkzeug(t["access_token"], "auftrag_abwarten", {"auftrag_id": mid})
        self.assertIn("hat geantwortet", text)
        self.assertIn("Fertig.", text)

    # ---- MCP 2026-07-28
    def modern(self, token, methode, params=None, faehig=None, kopf=None, version="2026-07-28", rid=1):
        params = dict(params or {})
        params["_meta"] = {"io.modelcontextprotocol/protocolVersion": version,
                           "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
                           "io.modelcontextprotocol/clientCapabilities": faehig or {}}
        name = {"tools/call": params.get("name"), "resources/read": params.get("uri"), "tasks/get": params.get("taskId"),
                "tasks/update": params.get("taskId"), "tasks/cancel": params.get("taskId")}.get(methode)
        k = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream",
             "MCP-Protocol-Version": version, "Mcp-Method": methode, **({"Mcp-Name": name} if name else {}), **(kopf or {})}
        s, h, b = self.anfrage("POST", "/mcp", {"jsonrpc": "2.0", "id": rid, "method": methode, "params": params}, kopf=k)
        return s, (json.loads(b) if b else None)

    def test_discover_und_versionen(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        s, d = self.modern(t["access_token"], "server/discover")
        r = d["result"]
        self.assertEqual((s, r["resultType"]), (200, "complete"))
        self.assertIn("2026-07-28", r["supportedVersions"])
        self.assertIn("2025-11-25", r["supportedVersions"])
        self.assertEqual(set(r["capabilities"]["extensions"]),
                         {"io.modelcontextprotocol/tasks", "io.modelcontextprotocol/skills", "io.modelcontextprotocol/ui"})
        self.assertIn("ttlMs", r)
        s, d = self.modern(t["access_token"], "server/discover", version="2099-01-01",
                           kopf={"MCP-Protocol-Version": "2099-01-01"})
        self.assertEqual((s, d["error"]["code"]), (400, -32022))
        s, d = self.modern(t["access_token"], "tools/list", kopf={"Mcp-Method": "tools/call"})
        self.assertEqual((s, d["error"]["code"]), (400, -32020), "Kopf passt nicht zum Inhalt")
        s, d = self.modern(t["access_token"], "gibtsnicht")
        self.assertEqual((s, d["error"]["code"]), (404, -32601))

    def test_modern_liste_und_lage_karte(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        werkzeuge = {w["name"]: w for w in self.modern(t["access_token"], "tools/list")[1]["result"]["tools"]}
        self.assertNotIn("_meta", werkzeuge["team_lage"], "ohne UI-Faehigkeit keine Karte")
        self.assertFalse(set(werkzeuge) & {"freigeben", "ablehnen", "senden"})
        ui = {"extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}}}
        werkzeuge = {w["name"]: w for w in self.modern(t["access_token"], "tools/list", faehig=ui)[1]["result"]["tools"]}
        self.assertEqual(werkzeuge["team_lage"]["_meta"]["ui"]["resourceUri"], "ui://agenten-team/lage")
        _, d = self.modern(t["access_token"], "resources/read", {"uri": "ui://agenten-team/lage"})
        inhalt = d["result"]["contents"][0]
        self.assertEqual(inhalt["mimeType"], "text/html;profile=mcp-app")
        self.assertIn("ui/initialize", inhalt["text"])
        aufrufe = set(__import__("re").findall(r'name: "(\w+)"', inhalt["text"]))
        self.assertEqual(aufrufe, {"team_lage"}, "die Karte ruft nur team_lage auf")
        _, d = self.modern(t["access_token"], "tools/call", {"name": "team_lage", "arguments": {}}, faehig=ui)
        r = d["result"]
        self.assertEqual(r["structuredContent"]["offen"]["entscheidungen"], 1)
        self.assertEqual(r["structuredContent"]["leitstand"], BASIS + "/")
        self.assertIn("Offen im Leitstand", r["content"][0]["text"])

    def test_rueckfrage_mit_auswahl(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        formular = {"elicitation": {"form": {}}}
        vorher = len(Attrappe.posts)
        _, d = self.modern(t["access_token"], "tools/call", {"name": "auftrag_geben", "arguments": {"auftrag": "Zähler ablesen"}},
                           faehig=formular)
        r = d["result"]
        self.assertEqual(r["resultType"], "input_required")
        frage = r["inputRequests"]["auftrag_angaben"]
        self.assertEqual(frage["method"], "elicitation/create")
        auswahl = frage["params"]["requestedSchema"]["properties"]["agent"]["oneOf"]
        self.assertEqual({x["const"] for x in auswahl}, {"mila", "kai"})
        self.assertNotIn("freig", json.dumps(frage["params"]["requestedSchema"]).lower(), "nie eine Freigabe abfragen")
        self.assertEqual(len(Attrappe.posts), vorher, "vor der Antwort wird nichts gepostet")
        # Abbrechen: kein Auftrag
        _, d = self.modern(t["access_token"], "tools/call", {"name": "auftrag_geben", "arguments": {"auftrag": "Zähler ablesen"},
                           "inputResponses": {"auftrag_angaben": {"action": "decline"}}}, faehig=formular, rid=2)
        self.assertIn("Abgebrochen", d["result"]["content"][0]["text"])
        self.assertEqual(len(Attrappe.posts), vorher)
        # Auswahl angenommen: Auftrag an Mila
        _, d = self.modern(t["access_token"], "tools/call", {"name": "auftrag_geben", "arguments": {"auftrag": "Zähler ablesen"},
                           "inputResponses": {"auftrag_angaben": {"action": "accept", "content": {"agent": "mila"}}}},
                           faehig=formular, rid=3)
        self.assertFalse(d["result"]["isError"], d)
        self.assertEqual(Attrappe.posts[-1]["roomId"], "r-mila")
        # ohne Formular-Faehigkeit bleibt es beim Fehler mit der Agentenliste
        _, d = self.modern(t["access_token"], "tools/call", {"name": "auftrag_geben", "arguments": {"auftrag": "x"}}, rid=4)
        self.assertTrue(d["result"]["isError"])
        self.assertIn("Mila", d["result"]["content"][0]["text"])

    def test_abwarten_als_task(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        text, _ = self.werkzeug(t["access_token"], "auftrag_geben", {"agent": "Mila", "auftrag": "Task-Test"})
        mid = text.split("Auftrags-ID: ")[1].split()[0]
        tasks = {"extensions": {"io.modelcontextprotocol/tasks": {}}}
        _, d = self.modern(t["access_token"], "tools/call", {"name": "auftrag_abwarten", "arguments": {"auftrag_id": mid}},
                           faehig=tasks)
        r = d["result"]
        self.assertEqual((r["resultType"], r["status"]), ("task", "working"))
        tid = r["taskId"]
        _, d = self.modern(t["access_token"], "tasks/get", {"taskId": tid}, faehig=tasks)
        self.assertEqual(d["result"]["status"], "working")
        self.assertIn("Mila", d["result"]["statusMessage"])
        Attrappe.threads[mid] = [{"u": {"_id": "u-mila", "name": "Mila"}, "msg": "Zähler sind abgelesen.", "ts": "2026-12-16T09:00:00.000Z"}]
        _, d = self.modern(t["access_token"], "tasks/get", {"taskId": tid}, faehig=tasks)
        self.assertEqual(d["result"]["status"], "completed")
        self.assertIn("Zähler sind abgelesen.", d["result"]["result"]["content"][0]["text"])
        # fremde Tasks gibt es nicht
        _, t2 = self.token({"X-Leitstand-Email": "postfach@firma.example"})
        _, d = self.modern(t2["access_token"], "tasks/get", {"taskId": tid}, faehig=tasks)
        self.assertEqual(d["error"]["code"], -32602)
        # abbrechen beendet nur das Warten
        _, d = self.modern(t["access_token"], "tasks/cancel", {"taskId": tid}, faehig=tasks)
        self.assertEqual(d["result"]["resultType"], "complete")
        _, d = self.modern(t["access_token"], "tasks/get", {"taskId": tid}, faehig=tasks)
        self.assertEqual(d["result"]["status"], "cancelled")

    # ---- Freigabe im Chat: nur als Formular fuer die Person, nur Karten aus dem eigenen Auftrag
    def _freigabe_aufbau(self, freigeben=("kalender-freigaben",), konnektor_freigaben=True, karte_agent="mila"):
        """Kollege gibt Mila einen Auftrag; Mila legt Karte K-... vor und nennt sie im Thread."""
        import time as _t
        lst = self.tmp / "leitstand"
        b = json.loads((lst / "benutzer.json").read_text())
        self._benutzer_vorher = json.dumps(b)
        b["benutzer"]["kollege"].update({"freigeben": list(freigeben) if isinstance(freigeben, tuple) else freigeben,
                                        "konnektor_freigaben": konnektor_freigaben})
        (lst / "benutzer.json").write_text(json.dumps(b))
        (lst / "konnektor-schluessel").write_text("s" * 40)
        (lst / "kalender-freigaben" / "offen").mkdir(parents=True, exist_ok=True)
        self.summe = hashlib.sha256(b"karte").hexdigest()
        (lst / "kalender-freigaben" / "offen" / "K-00000000aa.json").write_text(json.dumps({
            "id": "K-00000000aa", "agent": karte_agent, "werkzeug": "kalender-termin-anlegen",
            "argumente": {"titel": "Handwerker Heizung", "beginn": "2026-12-18T09:00"}, "pruefsumme": self.summe,
            "zeit": _t.time() + 5}))
        _, t = self.token({"X-Leitstand-Email": "postfach@firma.example"})
        self.tok = t["access_token"]
        text, _ = self.werkzeug(self.tok, "auftrag_geben", {"agent": "Mila", "auftrag": "Termin mit dem Handwerker"})
        self.mid = text.split("Auftrags-ID: ")[1].split()[0]
        Attrappe.threads[self.mid] = [{"u": {"_id": "u-mila", "name": "Mila"}, "ts": "2026-12-16T09:00:00.000Z",
                                       "msg": "Ich habe den Termin als Freigabe K-00000000aa vorgelegt."}]
        Attrappe.entscheidungen.clear()

    def _freigabe_abbau(self):
        lst = self.tmp / "leitstand"
        (lst / "benutzer.json").write_text(self._benutzer_vorher)
        (lst / "kalender-freigaben" / "offen" / "K-00000000aa.json").unlink(missing_ok=True)
        (self.tmp / "daten" / "freigaben_nicht_hier.json").unlink(missing_ok=True)

    def _abwarten(self, faehig, eingaben=None, rid=1):
        p = {"name": "auftrag_abwarten", "arguments": {"auftrag_id": self.mid, "sekunden": 1}}
        if eingaben is not None:
            p["inputResponses"] = eingaben
        return self.modern(self.tok, "tools/call", p, faehig=faehig, rid=rid)[1]

    def test_kein_werkzeug_gibt_frei(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        for w in self.modern(t["access_token"], "tools/list")[1]["result"]["tools"]:
            felder = set(w["inputSchema"].get("properties", {}))
            self.assertFalse(felder & {"entscheidung", "freigeben", "pruefsumme", "karte"}, w["name"])
            self.assertNotIn("freigeb", w["name"])

    def test_freigabe_formular_im_wortlaut_und_buchung(self):
        self._freigabe_aufbau()
        try:
            formular = {"elicitation": {"form": {}}, "extensions": {"io.modelcontextprotocol/tasks": {}}}
            d = self._abwarten(formular)
            r = d["result"]
            self.assertEqual(r["resultType"], "input_required", d)
            (sch, frage), = r["inputRequests"].items()
            self.assertEqual(sch, f"freigabe.kalender-freigaben.K-00000000aa.{self.summe[:16]}")
            p = frage["params"]
            self.assertEqual(p["mode"], "form")
            # Text kommt aus der Karte: Werkzeug und Argumente im Wortlaut
            self.assertIn("kalender-termin-anlegen", p["message"])
            self.assertIn('"titel": "Handwerker Heizung"', p["message"])
            self.assertIn("über Claude", p["message"])
            wahl = p["requestedSchema"]["properties"]["entscheidung"]
            self.assertEqual([x["const"] for x in wahl["oneOf"]], ["ja", "nein"])
            self.assertNotIn("default", wahl, "nichts vorausgewaehlt")
            self.assertEqual(Attrappe.entscheidungen, [], "vor der Antwort der Person wird nichts gebucht")
            # Person waehlt Ja: Buchung beim Leitstand mit Schluessel, Pruefsumme und Person
            d = self._abwarten(formular, {sch: {"action": "accept", "content": {"entscheidung": "ja"}}}, rid=2)
            self.assertFalse(d["result"]["isError"], d)
            self.assertIn("freigegeben", d["result"]["content"][0]["text"])
            self.assertEqual(Attrappe.entscheidungen, [{"schluessel": "s" * 40, "art": "kalender-freigaben",
                                                        "id": "K-00000000aa", "pruefsumme": self.summe,
                                                        "entscheidung": "ja", "person": "kollege"}])
        finally:
            self._freigabe_abbau()

    def test_freigabe_alte_antwort_nach_aenderung(self):
        self._freigabe_aufbau()
        try:
            formular = {"elicitation": {"form": {}}}
            alt = f"freigabe.kalender-freigaben.K-00000000aa.{self.summe[:16]}"
            pfad = self.tmp / "leitstand" / "kalender-freigaben" / "offen" / "K-00000000aa.json"
            k = json.loads(pfad.read_text())
            k["pruefsumme"] = hashlib.sha256(b"geaendert").hexdigest()
            pfad.write_text(json.dumps(k))
            d = self._abwarten(formular, {alt: {"action": "accept", "content": {"entscheidung": "ja"}}})
            self.assertIn("Nichts verbucht", d["result"]["content"][0]["text"])
            self.assertEqual(Attrappe.entscheidungen, [])
            # fremde Antwortschluessel werden abgewiesen
            d = self._abwarten(formular, {"auftrag_angaben": {"action": "accept"}}, rid=2)
            self.assertEqual(d["error"]["code"], -32602)
        finally:
            self._freigabe_abbau()

    def test_freigabe_nur_eigene_karte_und_mit_recht(self):
        formular = {"elicitation": {"form": {}}}
        faelle = [
            ("ohne konnektor_freigaben", {"konnektor_freigaben": False}),
            ("Recht nur fuer andere Kartenart", {"freigeben": ("nahaus-freigaben",)}),
            ("Karte eines anderen Agenten", {"karte_agent": "kai"}),
        ]
        for name, kw in faelle:
            with self.subTest(name):
                self._freigabe_aufbau(**kw)
                try:
                    d = self._abwarten(formular)
                    self.assertNotEqual(d["result"]["resultType"], "input_required", name)
                    self.assertEqual(Attrappe.entscheidungen, [])
                finally:
                    self._freigabe_abbau()
        # Karte nicht im Thread genannt: kein Formular
        self._freigabe_aufbau()
        try:
            Attrappe.threads[self.mid] = [{"u": {"_id": "u-mila"}, "msg": "Ich kümmere mich.", "ts": "2026-12-16T09:00:00.000Z"}]
            d = self._abwarten(formular)
            self.assertNotEqual(d["result"]["resultType"], "input_required")
            # ein Mensch nennt die ID: zaehlt nicht
            Attrappe.threads[self.mid] = [{"u": {"_id": "u-chef"}, "msg": "K-00000000aa", "ts": "2026-12-16T09:00:00.000Z"}]
            d = self._abwarten(formular, rid=2)
            self.assertNotEqual(d["result"]["resultType"], "input_required")
        finally:
            self._freigabe_abbau()

    def test_freigabe_rueckfall_link_und_nicht_hier(self):
        self._freigabe_aufbau()
        try:
            # Client ohne Formular, aber mit URL-Modus: Link direkt auf die Karte
            d = self._abwarten({"elicitation": {"url": {}}})
            (sch, frage), = d["result"]["inputRequests"].items()
            self.assertEqual(frage["params"]["mode"], "url")
            self.assertTrue(frage["params"]["url"].startswith(BASIS + "/?karte=K-00000000aa"))
            # ohne jede Elicitation: Text mit Link, kein Formular
            d = self._abwarten({}, rid=2)
            self.assertIn(BASIS + "/?karte=K-00000000aa", d["result"]["content"][0]["text"])
            # Formular abgelehnt: nichts gebucht, danach kein erneutes Formular
            formular = {"elicitation": {"form": {}}}
            d = self._abwarten(formular, {sch: {"action": "decline"}}, rid=3)
            self.assertIn("nicht hier entschieden", d["result"]["content"][0]["text"])
            self.assertEqual(Attrappe.entscheidungen, [])
            d = self._abwarten(formular, rid=4)
            self.assertNotEqual(d["result"]["resultType"], "input_required")
        finally:
            self._freigabe_abbau()

    def test_task_endet_bei_freigabe_aus_auftrag(self):
        self._freigabe_aufbau()
        try:
            tasks = {"extensions": {"io.modelcontextprotocol/tasks": {}}}
            d = self._abwarten(tasks)  # ohne Formular-Faehigkeit gibt es einen Link statt Task
            self.assertIn("?karte=K-00000000aa", json.dumps(d))
            s = self.k.task_stand(self.k.person_info("kollege"), "auftrag-" + self.mid)
            self.assertEqual(s["status"], "completed")
            self.assertIn("auftrag_abwarten", s["result"]["content"][0]["text"])
            self.assertIn("Du selbst entscheidest nichts", s["result"]["content"][0]["text"])
        finally:
            self._freigabe_abbau()

    def test_lange_antwort_ungekuerzt(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        text, _ = self.werkzeug(t["access_token"], "auftrag_geben", {"agent": "Mila", "auftrag": "Lange Liste"})
        mid = text.split("Auftrags-ID: ")[1].split()[0]
        lang = "Anfang " + "x" * 4900 + " Mitte " + "y" * 3000 + " Signatur: Tel. 0221 123"
        Attrappe.threads[mid] = [{"u": {"_id": "u-mila", "name": "Mila"}, "msg": lang, "ts": "2026-12-16T09:00:00.000Z"},
                                 {"u": {"_id": "u-mila", "name": "Mila"}, "msg": "Teil 2", "ts": "2026-12-16T09:00:01.000Z"}]
        text, _ = self.werkzeug(t["access_token"], "auftrag_status", {"auftrag_id": mid})
        self.assertIn(lang, text, "ganze Nachricht samt Signatur")
        self.assertLess(text.index("Signatur"), text.index("Teil 2"), "Reihenfolge bleibt")
        # sehr viele lange Nachrichten: aeltere fallen ganz weg, die neueste bleibt vollstaendig
        Attrappe.threads[mid] = [{"u": {"_id": "u-mila"}, "msg": f"N{i} " + "z" * 9000, "ts": f"2026-12-16T09:00:0{i}.000Z"}
                                 for i in range(6)]
        text, _ = self.werkzeug(t["access_token"], "auftrag_status", {"auftrag_id": mid})
        self.assertIn("N5 " + "z" * 9000, text)
        self.assertNotIn("N0 ", text)
        self.assertIn("älteren Nachrichten stehen nur im Team-Chat", text)

    def test_statuszeile_beim_warten(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        text, _ = self.werkzeug(t["access_token"], "auftrag_geben", {"agent": "Mila", "auftrag": "Postfach prüfen"})
        mid = text.split("Auftrags-ID: ")[1].split()[0]
        Attrappe.threads[mid] = [{"_id": "s1", "u": {"_id": "u-mila", "name": "Mila"}, "msg": "📬 Lese im Postfach …",
                                  "ts": "2026-12-16T09:00:00.000Z"}]
        p = self.k.person_info("chef")
        a = self.k.eigener_auftrag(p, mid)
        s = self.k.auftrag_stand(p, a)
        self.assertFalse(s["geantwortet"], "die Statuszeile ist keine Antwort")
        self.assertEqual(s["status"], "📬 Lese im Postfach …")
        self.assertIn("arbeitet gerade: 📬 Lese im Postfach …", s["text"])
        # als Task: statusMessage zeigt die Zeile, der Task bleibt offen
        task = self.k.task_stand(p, "auftrag-" + mid)
        self.assertEqual((task["status"], task["statusMessage"]), ("working", "Mila: 📬 Lese im Postfach …"))
        # ohne Task: "läuft: ..." statt "läuft noch"
        text, _ = self.werkzeug(t["access_token"], "auftrag_abwarten", {"auftrag_id": mid, "sekunden": 1})
        self.assertIn("Stand: läuft: 📬 Lese im Postfach …", text)
        # Antwort da, Statuszeile (noch) da: Zeile nie im Antworttext, Task wartet, bis die Zeile weg ist
        Attrappe.threads[mid].append({"u": {"_id": "u-mila", "name": "Mila"}, "msg": "Drei neue Mails.", "ts": "2026-12-16T09:01:00.000Z"})
        s = self.k.auftrag_stand(p, a)
        self.assertTrue(s["geantwortet"])
        self.assertNotIn("Lese im Postfach", s["text"])
        self.assertEqual(self.k.task_stand(p, "auftrag-" + mid)["status"], "working")
        Attrappe.threads[mid] = Attrappe.threads[mid][1:]  # Hermes loescht die Zeile nach der Antwort
        self.assertEqual(self.k.task_stand(p, "auftrag-" + mid)["status"], "completed")

    def test_statuszeile_nur_feste_zeilen(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        text, _ = self.werkzeug(t["access_token"], "auftrag_geben", {"agent": "Mila", "auftrag": "x"})
        mid = text.split("Auftrags-ID: ")[1].split()[0]
        p = self.k.person_info("chef")
        a = self.k.eigener_auftrag(p, mid)
        for fremd in ("📬 Lese im Postfach … mieter@beispiel.de", "Herr Müller zahlt nicht …", "📬 lese im postfach …"):
            with self.subTest(fremd):
                Attrappe.threads[mid] = [{"u": {"_id": "u-mila"}, "msg": fremd, "ts": "2026-12-16T09:00:00.000Z"}]
                s = self.k.auftrag_stand(p, a)
                self.assertEqual(s["status"], "", "nur wortgleiche Zeilen aus der Tabelle")
                self.assertTrue(s["geantwortet"], "alles andere ist eine normale Nachricht")
        # Ein Mensch mit einer Tabellenzeile ist keine Statuszeile des Agenten
        Attrappe.threads[mid] = [{"u": {"_id": "u-chef"}, "msg": "💭 Überlege …", "ts": "2026-12-16T09:00:00.000Z"}]
        self.assertEqual(self.k.auftrag_stand(p, a)["status"], "")

    def test_statuszeilen_wie_im_plugin(self):
        import re as _re
        quelle = (REPO / "skills/agenten-doktor/installer/server/plugins/statuszeile/__init__.py").read_text(encoding="utf-8")
        self.assertEqual(set(_re.findall(r'"([^"]* …)"', quelle)), set(self.k.STATUSZEILEN),
                         "Konnektor-Tabelle muss der Plugin-Tabelle entsprechen")

    def test_antwort_im_thread(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        text, _ = self.werkzeug(t["access_token"], "auftrag_geben", {"agent": "Mila", "auftrag": "Rückfrage-Test"})
        mid = text.split("Auftrags-ID: ")[1].split()[0]
        Attrappe.threads[mid] = [{"u": {"_id": "u-mila"}, "msg": "Welches Haus?", "ts": "2026-12-16T09:00:00.000Z"}]
        p = self.k.person_info("chef")
        a = self.k.eigener_auftrag(p, mid)
        self.assertTrue(self.k.auftrag_stand(p, a)["geantwortet"])
        text, fehler = self.werkzeug(t["access_token"], "auftrag_antworten", {"auftrag_id": mid, "antwort": "Haus 3"})
        self.assertFalse(fehler, text)
        post = Attrappe.posts[-1]
        self.assertEqual((post["roomId"], post["tmid"]), ("r-mila", mid))
        self.assertTrue(post["text"].startswith("@mila Haus 3"))
        # Nach der Antwort der Person zaehlt erst eine neue Antwort des Agenten
        Attrappe.threads[mid].append({"u": {"_id": "u-chef"}, "msg": "Haus 3", "ts": "2026-12-16T09:01:00.000Z"})
        self.assertFalse(self.k.auftrag_stand(p, a)["geantwortet"])
        # fremder Auftrag geht nicht
        _, t2 = self.token({"X-Leitstand-Email": "postfach@firma.example"})
        text, fehler = self.werkzeug(t2["access_token"], "auftrag_antworten", {"auftrag_id": mid, "antwort": "x"})
        self.assertTrue(fehler)

    def test_agent_nur_fuer_inhaber(self):
        datei = self.tmp / "leitstand" / "konfig.json"
        vorher = datei.read_text()
        d = json.loads(vorher)
        d["inhaber"] = "chef"
        d["bots"]["kai"]["nur_inhaber"] = True
        datei.write_text(json.dumps(d))
        try:
            formular = {"elicitation": {"form": {}}}
            _, t = self.token({"X-Leitstand-Email": "postfach@firma.example"})
            _, r = self.modern(t["access_token"], "tools/call", {"name": "auftrag_geben", "arguments": {"auftrag": "x"}},
                               faehig=formular)
            auswahl = r["result"]["inputRequests"]["auftrag_angaben"]["params"]["requestedSchema"]["properties"]["agent"]["oneOf"]
            self.assertEqual({x["const"] for x in auswahl}, {"mila"}, "Kai nimmt nur Auftraege vom Inhaber an")
            vorher_posts = len(Attrappe.posts)
            text, fehler = self.werkzeug(t["access_token"], "auftrag_geben", {"agent": "Kai", "auftrag": "x"})
            self.assertTrue(fehler)
            self.assertIn("nur vom Inhaber", text)
            self.assertEqual(len(Attrappe.posts), vorher_posts, "nichts gepostet")
            werkzeuge = {w["name"]: w for w in self.modern(t["access_token"], "tools/list")[1]["result"]["tools"]}
            self.assertNotIn("Kai", werkzeuge["auftrag_geben"]["inputSchema"]["properties"]["agent"]["description"])
            # der Inhaber sieht beide
            _, t2 = self.token({"X-Leitstand-Email": "chef@firma.example"})
            _, r = self.modern(t2["access_token"], "tools/call", {"name": "auftrag_geben", "arguments": {"auftrag": "x"}},
                               faehig=formular)
            auswahl = r["result"]["inputRequests"]["auftrag_angaben"]["params"]["requestedSchema"]["properties"]["agent"]["oneOf"]
            self.assertEqual({x["const"] for x in auswahl}, {"mila", "kai"})
            _, s = self.modern(t2["access_token"], "resources/read", {"uri": "skill://agenten-team/SKILL.md"})
            self.assertIn("(Aufträge nur vom Inhaber)", s["result"]["contents"][0]["text"])
        finally:
            datei.write_text(vorher)

    def test_skill_ueber_mcp(self):
        _, t = self.token({"X-Leitstand-Benutzer": "chef"})
        _, d = self.modern(t["access_token"], "skills/list")
        eintrag = d["result"]["skills"][0]
        self.assertEqual(eintrag["frontmatter"]["name"], "agenten-team")
        self.assertTrue(eintrag["uri"].endswith("/agenten-team/SKILL.md"))
        _, d = self.modern(t["access_token"], "resources/read", {"uri": eintrag["uri"]})
        text = d["result"]["contents"][0]["text"]
        roh = text.encode()
        datei = eintrag["resources"][0]
        self.assertEqual((datei["size"], datei["digest"]), (len(roh), "sha256:" + hashlib.sha256(roh).hexdigest()))
        self.assertTrue(text.startswith("---\nname: agenten-team\n"))
        self.assertIn('description: "' + eintrag["frontmatter"]["description"] + '"', text)
        self.assertIn("| Mila |", text)
        self.assertIn("Es gibt kein Werkzeug, mit dem du freigibst", text)
        _, d = self.modern(t["access_token"], "skills/get", {"uri": eintrag["uri"]})
        self.assertEqual(d["result"]["skill"], eintrag)


if __name__ == "__main__":
    unittest.main()
