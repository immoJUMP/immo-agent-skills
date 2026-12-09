"""Tests fuer nahaus-anmeldung.py (Mac-Seite): dynamische Client-Registrierung, PKCE, Token nur im
Schluesselbund, Pruefaufruf gegen den MCP. Fake-Befehle `security` und `open` aus test_werkzeuge.

Lauf: python3 -m unittest discover -s tests/agenten-doktor
"""
import base64
import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(__file__))
from test_werkzeuge import FAKE_OPEN, FAKE_SECURITY, INSTALLER, ausfuehren  # noqa: E402

HELFER = os.path.join(INSTALLER, "lokal", "nahaus-anmeldung.py")
REFRESH = "nahaus-refresh-geheim-0123456789"
ZUGRIFF = "nahaus-zugriff-geheim-0123456789"


class FalscheNahausAnmeldung(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, status, daten, koepfe=None):
        roh = json.dumps(daten).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for k, v in (koepfe or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(roh)))
        self.end_headers()
        self.wfile.write(roh)

    def do_GET(self):
        s = self.server
        url = urllib.parse.urlsplit(self.path)
        if url.path != "/oauth/authorize":
            return self._json(404, {})
        p = dict(urllib.parse.parse_qsl(url.query))
        s.auth_params = p
        ziel = {"state": p["state"], **({"error": s.auth_fehler} if s.auth_fehler else {"code": "code-1"})}
        self.send_response(302)
        self.send_header("Location", p["redirect_uri"] + "?" + urllib.parse.urlencode(ziel))
        self.end_headers()

    def do_POST(self):
        s = self.server
        roh = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/oauth/register":
            s.registrierung = json.loads(roh)
            return self._json(201, {"client_id": "nahaus-client-1", **s.registrierung})
        if self.path == "/oauth/token":
            f = dict(urllib.parse.parse_qsl(roh.decode()))
            s.token_form = f
            pruef = base64.urlsafe_b64encode(hashlib.sha256(f.get("code_verifier", "").encode()).digest()).decode().rstrip("=")
            if f.get("code") != "code-1" or pruef != s.auth_params.get("code_challenge") \
                    or f.get("client_id") != "nahaus-client-1" or f.get("redirect_uri") != s.auth_params.get("redirect_uri"):
                return self._json(400, {"error": "invalid_grant"})
            return self._json(200, {"access_token": ZUGRIFF, "refresh_token": REFRESH, "expires_in": 3600,
                                    "token_type": "Bearer"})
        if self.path == "/":
            if s.mcp_kaputt:
                return self._json(503, {})
            if self.headers.get("Authorization") != f"Bearer {ZUGRIFF}":
                return self._json(401, {})
            m = json.loads(roh)
            if m.get("method") == "initialize":
                return self._json(200, {"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": "2025-06-18",
                                        "capabilities": {}, "serverInfo": {"name": "nahaus"}}}, {"Mcp-Session-Id": "s1"})
            if "id" not in m:
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if m.get("method") == "tools/list":
                tools = [{"name": n} for n in ("nahaus_get_properties", "units_list", "units_create", "auth_login")]
                return self._json(200, {"jsonrpc": "2.0", "id": m["id"], "result": {"tools": tools}})
        return self._json(404, {})


class NahausAnmeldungTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FalscheNahausAnmeldung)
        self.server.auth_fehler = None
        self.server.mcp_kaputt = False
        self.server.auth_params = {}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        for name, vorlage in (("security", FAKE_SECURITY), ("open", FAKE_OPEN)):
            pfad = os.path.join(self.bin, name)
            with open(pfad, "w", encoding="utf-8") as f:
                f.write(vorlage.format(python=sys.executable))
            os.chmod(pfad, 0o755)
        self.kc = os.path.join(self.tmp, "kc.json")
        self.kc_log = os.path.join(self.tmp, "security.log")

    def tearDown(self):
        self.server.shutdown()

    def anmelden(self, *args):
        basis = f"http://127.0.0.1:{self.server.server_address[1]}"
        return ausfuehren(HELFER, *args, "--projekt", "testprojekt", env={
            "PATH": self.bin + os.pathsep + os.environ.get("PATH", ""),
            "NAHAUS_BASIS": basis, "NAHAUS_MCP_URL": basis + "/",
            "FAKE_KC": self.kc, "FAKE_KC_LOG": self.kc_log, "FAKE_OPEN_LOG": os.path.join(self.tmp, "open.log")})

    def schluesselbund(self):
        try:
            with open(self.kc, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def test_hilfe(self):
        r = ausfuehren(HELFER, "-h")
        self.assertEqual(r.returncode, 0)
        self.assertIn("API-Benutzer", r.stdout)
        self.assertIn("geheimnis-setzen NAHAUS_REFRESH_TOKEN", r.stdout)

    def test_ablauf(self):
        r = self.anmelden()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        aus = r.stdout + r.stderr
        self.assertNotIn(REFRESH, aus)
        self.assertNotIn(ZUGRIFF, aus)
        self.assertIn("4 Werkzeuge, davon 2 lesend", r.stdout)
        self.assertEqual(self.schluesselbund(), {
            "agenten-doktor|testprojekt/nahaus-client-id": "nahaus-client-1",
            "agenten-doktor|testprojekt/nahaus-refresh-token": REFRESH})
        with open(self.kc_log, encoding="utf-8") as f:
            self.assertNotIn(REFRESH, f.read(), "Refresh-Token nie in argv")
        reg = self.server.registrierung
        self.assertEqual(reg["token_endpoint_auth_method"], "none")
        self.assertIn("refresh_token", reg["grant_types"])
        self.assertRegex(reg["redirect_uris"][0], r"^http://127\.0\.0\.1:\d+/$")
        p = self.server.auth_params
        self.assertEqual(p["code_challenge_method"], "S256")
        self.assertEqual(p["scope"], "nahaus")
        self.assertEqual(p["resource"], "https://mcp.nahaus.de")
        self.assertEqual(self.server.token_form["resource"], "https://mcp.nahaus.de")

    def test_abgelehnt_speichert_nichts(self):
        self.server.auth_fehler = "access_denied"
        r = self.anmelden()
        self.assertEqual(r.returncode, 1)
        self.assertIn("access_denied", r.stderr)
        self.assertIn("API-Benutzer", r.stderr)
        self.assertEqual(self.schluesselbund(), {})

    def test_pruefaufruf_scheitert_anmeldung_bleibt(self):
        self.server.mcp_kaputt = True
        r = self.anmelden()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Pruefaufruf gescheitert", r.stdout)
        self.assertEqual(self.schluesselbund()["agenten-doktor|testprojekt/nahaus-refresh-token"], REFRESH)

    def test_lesend_wie_die_wache(self):
        import importlib.util
        def laden(pfad, name):
            spec = importlib.util.spec_from_file_location(name, pfad)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            return m
        os.environ.setdefault("NAHAUS_ZUSTAND", self.tmp)
        os.environ.setdefault("NAHAUS_FREIGABEN", self.tmp)
        wache = laden(os.path.join(INSTALLER, "server", "nahaus", "nahaus-wache.py"), "wache_t")
        helfer = laden(HELFER, "helfer_t")
        for name in ("nahaus_get_api_v2_properties", "nahaus_post_api_v2_search_list", "nahaus_delete_api_v2_x_list",
                     "units_list", "get_bank_accounts", "auth_login", "nahaus_get_api_v2_token", "units_create",
                     "nahaus_put_api_v2_units_by_unitid", "properties_find_by_external_id", "tenants_remove_get"):
            self.assertEqual(helfer.lesend(name), wache.lesend({"name": name}), name)


if __name__ == "__main__":
    unittest.main()
