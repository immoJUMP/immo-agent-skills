"""Tests der Nahaus-Wache: lesen fuer alle, schreiben nur freigegeben, nie loeschen, Token bleiben in der Wache.

Ein falscher Nahaus-MCP (OAuth mit rotierendem Refresh-Token, Antworten als SSE, Werkzeugliste
in zwei Seiten) steht fuer mcp.nahaus.de.

Lauf: python3 -m unittest discover -s tests/agenten-doktor
"""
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
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WACHE = REPO / "skills/agenten-doktor/installer/server/nahaus/nahaus-wache.py"
VERA = "vera-nahaus-0123456789abcdef0123"
MILA = "mila-nahaus-0123456789abcdef0123"
GEHEIM = "Musterstrasse-5-Geheim"

WERKZEUGE_SEITE_1 = [
    {"name": "nahaus_get_properties", "description": "Immobilien", "inputSchema": {"type": "object"}},
    {"name": "units_list", "description": "Einheiten", "inputSchema": {"type": "object"}},
    {"name": "tenants_get", "description": "Mieter", "inputSchema": {"type": "object"}},
    {"name": "units_create", "description": "Einheit anlegen", "inputSchema": {"type": "object"}},
    {"name": "properties_update", "description": "Immobilie aendern", "inputSchema": {"type": "object"}},
    {"name": "auth_login", "description": "Anmeldung", "inputSchema": {"type": "object"}},
]
WERKZEUGE_SEITE_2 = [
    {"name": "properties_find_by_external_id", "description": "Suche", "inputSchema": {"type": "object"}},
    {"name": "get_bank_accounts", "description": "Konten", "inputSchema": {"type": "object"}},
    {"name": "readings_add_unit", "description": "Zaehlerstand", "inputSchema": {"type": "object"}},
    {"name": "properties_import", "description": "Import", "inputSchema": {"type": "object"}},
    {"name": "transactions_delete", "description": "Loeschen", "inputSchema": {"type": "object"}},
    {"name": "get_files_with_upload", "description": "liest, sagt aber nicht nur lesend",
     "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": False}},
    {"name": "units_archive", "description": "Archivieren", "inputSchema": {"type": "object"},
     "annotations": {"destructiveHint": True}},
    {"name": "nahaus_post_api_v2_tasks", "description": "Aufgabe anlegen", "inputSchema": {"type": "object"}},
    {"name": "nahaus_post_api_v2_tasks_by_taskid_comments", "description": "Kommentar", "inputSchema": {"type": "object"}},
    {"name": "nahaus_post_api_v2_tasks_by_taskid_send", "description": "Aufgabe verschicken", "inputSchema": {"type": "object"}},
    {"name": "nahaus_post_api_v2_letters", "description": "Brief", "inputSchema": {"type": "object"}},
    {"name": "nahaus_delete_api_v2_units_list", "description": "loescht trotz _list", "inputSchema": {"type": "object"}},
    {"name": "nahaus_post_api_v2_search_list", "description": "POST mit _list", "inputSchema": {"type": "object"}},
]
ADMIN = "admin-nahaus-0123456789abcdef0123"
MILA_MUSTER = ["nahaus_post_api_v2_tasks", "nahaus_post_api_v2_tasks_*", "nahaus_post_api_v2_*", "units_*",
               "properties_update", "transactions_delete", "auth_login", "*", "bad name!"]
MILA_FREIGABE = {"properties_update", "nahaus_post_api_v2_tasks", "nahaus_post_api_v2_tasks_by_taskid_comments"}
SICHTBAR = {"nahaus_get_properties", "units_list", "tenants_get", "properties_find_by_external_id", "get_bank_accounts"}


def freier_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class FalschesNahaus(BaseHTTPRequestHandler):
    aufrufe = []
    gueltige_refresh = {"rt-1"}
    zugriff = set()
    sitzungen = set()
    zaehler = 0
    naechster_401 = False
    sitzung_verfallen = False

    def log_message(self, *a):
        pass

    def _senden(self, status, roh, typ="application/json", koepfe=None):
        self.send_response(status)
        self.send_header("Content-Type", typ)
        for k, v in (koepfe or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(roh)))
        self.end_headers()
        self.wfile.write(roh)

    def do_POST(self):
        cls = FalschesNahaus
        koerper = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/oauth/token":
            form = dict(urllib.parse.parse_qsl(koerper.decode()))
            cls.aufrufe.append(("token", form))
            rt = form.get("refresh_token")
            if form.get("grant_type") != "refresh_token" or form.get("client_id") != "nahaus-client" \
                    or rt not in cls.gueltige_refresh:
                return self._senden(400, b'{"error":"invalid_grant"}')
            cls.zaehler += 1
            neu_rt = f"rt-{cls.zaehler + 1}"
            cls.gueltige_refresh = {neu_rt}  # Rotation: der alte Refresh-Token gilt nicht mehr
            at = f"at-{cls.zaehler}"
            cls.zugriff.add(at)
            return self._senden(200, json.dumps({"access_token": at, "token_type": "Bearer", "expires_in": 3600,
                                                 "refresh_token": neu_rt}).encode())
        if self.path != "/":
            return self._senden(404, b"{}")
        auth = self.headers.get("Authorization", "")
        if cls.naechster_401 or auth[7:] not in cls.zugriff:
            cls.naechster_401 = False
            return self._senden(401, b"Unauthorized", "text/plain")
        nachricht = json.loads(koerper)
        methode = nachricht.get("method")
        sitzung = self.headers.get("Mcp-Session-Id")
        cls.aufrufe.append(("mcp", methode, sitzung, nachricht.get("params")))
        if methode == "initialize":
            sid = f"sitzung-{len(cls.sitzungen) + 1}"
            cls.sitzungen.add(sid)
            antwort = {"jsonrpc": "2.0", "id": nachricht["id"], "result": {
                "protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                "serverInfo": {"name": "nahaus", "version": "1"}}}
            return self._senden(200, f"event: message\ndata: {json.dumps(antwort)}\n\n".encode(),
                                "text/event-stream", {"Mcp-Session-Id": sid})
        if sitzung not in cls.sitzungen or cls.sitzung_verfallen:
            cls.sitzung_verfallen = False
            cls.sitzungen.discard(sitzung)
            return self._senden(404, b'{"error":"session not found"}')
        if "id" not in nachricht:
            return self._senden(202, b"")
        if methode == "tools/list":
            cursor = (nachricht.get("params") or {}).get("cursor")
            result = {"tools": WERKZEUGE_SEITE_2} if cursor == "seite-2" else \
                {"tools": WERKZEUGE_SEITE_1, "nextCursor": "seite-2"}
        elif methode == "tools/call":
            p = nachricht["params"]
            anzahl = ((p.get("arguments") or {}).get("query") or {}).get("anzahl")
            if anzahl:
                result = {"content": [{"type": "text", "text": json.dumps(nahaus_liste(int(anzahl), p.get("arguments")),
                                                                          indent=2)}]}
            else:
                result = {"content": [{"type": "text", "text": f"Ergebnis {p['name']} {json.dumps(p.get('arguments'))}"}]}
        else:
            antwort = {"jsonrpc": "2.0", "id": nachricht["id"], "error": {"code": -32601, "message": "unbekannt"}}
            return self._senden(200, json.dumps(antwort).encode())
        antwort = {"jsonrpc": "2.0", "id": nachricht["id"], "result": result}
        # wie echte Server: erst ein Fortschrittsereignis, dann die Antwort
        roh = (": ping\n\nevent: message\ndata: " + json.dumps({"jsonrpc": "2.0", "method": "notifications/progress",
                                                                 "params": {"progress": 1}})
               + "\n\nevent: message\ndata: " + json.dumps(antwort) + "\n\n").encode()
        return self._senden(200, roh, "text/event-stream")


def nahaus_liste(anzahl, argumente):
    """Aufgabenliste im Aufbau von Nahaus: data.data, Zeitstempel als _seconds, Haus samt Vermieter und Konten."""
    eintrag = {
        "id": "a1", "customerID": "k1", "title": "Heizung pruefen", "taskNumber": 101, "notes": "Langer Text. " * 100,
        "dueDate": {"_seconds": 1797490800, "_nanoseconds": 0},          # 17.12.2026 07:00 UTC
        "createdAt": {"_seconds": 1783846800, "_nanoseconds": 5},        # 12.07.2026 09:00 UTC, Sommerzeit
        "membersIds": ["u1", "u2"],
        "property": {"id": "p1", "h_id_text": "H11", "address": "Musterweg 1",
                     "landlord": {"displayName": "Muster GmbH", "ibanList": ["DE00MUSTER"]}},
        "landlords": [{"id": "l1", "displayName": "Muster GmbH", "ibanList": ["DE00MUSTER"],
                       "bankAccounts": [{"iban": "DE00MUSTER"}], "notes": "intern"}],
        "tenants": [{"id": "t1", "isCurrent": True, "contactData": {"firstName": "Erika", "lastName": "Muster",
                                                                     "phone": "0000", "emails": ["e@example.invalid"]}}],
    }
    return {"ok": True, "status": 200, "argumente": argumente,
            "data": {"pagination": {"totalRecords": anzahl}, "data": [dict(eintrag, id=f"a{i}") for i in range(anzahl)]}}


class NahausWacheTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.nahaus = ThreadingHTTPServer(("127.0.0.1", 0), FalschesNahaus)
        threading.Thread(target=cls.nahaus.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.nahaus.shutdown()

    def setUp(self):
        FalschesNahaus.aufrufe = []
        FalschesNahaus.gueltige_refresh = {"rt-1"}
        FalschesNahaus.zugriff = set()
        FalschesNahaus.sitzungen = set()
        FalschesNahaus.zaehler = 0
        self.zustand = tempfile.mkdtemp()
        self.freigaben = Path(tempfile.mkdtemp())
        self.starten()

    def starten(self, refresh="rt-1", **extra):
        self.port = freier_port()
        basis = f"http://127.0.0.1:{self.nahaus.server_address[1]}"
        env = dict(os.environ, NAHAUS_CLIENT_ID="nahaus-client", NAHAUS_REFRESH_TOKEN=refresh,
                   NAHAUS_ZUGAENGE=f"vera:{VERA},mila:{MILA},kurz:abc", NAHAUS_MCP_URL=basis + "/",
                   NAHAUS_SCHREIBEN="mila:" + "|".join(MILA_MUSTER), NAHAUS_DIREKT="mila:units_create",
                   NAHAUS_ADMIN=ADMIN, NAHAUS_FREIGABEN=str(self.freigaben), NAHAUS_TAKT="0.2",
                   NAHAUS_TOKEN_URL=basis + "/oauth/token", NAHAUS_ZUSTAND=self.zustand,
                   NAHAUS_PORT=str(self.port))
        env.update(extra)
        self.proc = subprocess.Popen([sys.executable, str(WACHE)], env=env, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True)
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.port}/gesund", timeout=1)
                return
            except Exception:
                time.sleep(0.05)
        self.fail("Wache startet nicht")

    def stoppen(self):
        self.proc.terminate()
        out, _ = self.proc.communicate(timeout=5)
        return out

    def tearDown(self):
        if self.proc.poll() is None:
            self.stoppen()

    def rpc(self, methode, params=None, schluessel=VERA, nid=1, roh=None):
        koerper = roh if roh is not None else json.dumps(
            {"jsonrpc": "2.0", "method": methode, **({"id": nid} if nid is not None else {}),
             **({"params": params} if params is not None else {})}).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/mcp", data=koerper, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
            **({"Authorization": f"Bearer {schluessel}"} if schluessel else {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                roh = r.read()
                return r.status, (json.loads(roh) if roh else None)
        except urllib.error.HTTPError as e:
            roh = e.read()
            try:
                return e.code, json.loads(roh)
            except ValueError:
                return e.code, roh

    def werkzeuge(self, schluessel=VERA):
        s, a = self.rpc("tools/list", {}, schluessel)
        self.assertEqual(s, 200, a)
        return {t["name"] for t in a["result"]["tools"]}

    # ---------- Zugang ----------

    def test_gesund_ohne_schluessel(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/gesund", timeout=5) as r:
            self.assertEqual(r.status, 200)

    def test_ohne_oder_mit_falschem_schluessel_401(self):
        self.assertEqual(self.rpc("tools/list", {}, schluessel=None)[0], 401)
        self.assertEqual(self.rpc("tools/list", {}, schluessel="falsch" * 6)[0], 401)
        self.assertEqual(self.rpc("tools/list", {}, schluessel="abc")[0], 401, "zu kurze Schluessel gelten nicht")
        self.assertFalse([a for a in FalschesNahaus.aufrufe if a[0] == "mcp"])

    def test_initialize_lokal_und_benachrichtigung(self):
        s, a = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "hermes", "version": "1"}})
        self.assertEqual(s, 200)
        self.assertEqual(a["result"]["serverInfo"]["name"], "nahaus-wache")
        self.assertEqual(a["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("tools", a["result"]["capabilities"])
        self.assertIn("nur lesend", a["result"]["instructions"])
        s, a = self.rpc("notifications/initialized", nid=None)
        self.assertEqual(s, 202)
        self.assertEqual(self.rpc("ping", {})[1]["result"], {})

    def test_get_und_batch_abgelehnt(self):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/mcp", headers={"Authorization": f"Bearer {VERA}"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(e.exception.code, 405)
        s, a = self.rpc(None, roh=json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}]).encode())
        self.assertEqual(s, 400)

    # ---------- nur lesen ----------

    def test_liste_zeigt_nur_lesende_werkzeuge_aller_seiten(self):
        self.assertEqual(self.werkzeuge(), SICHTBAR)
        listen = [a for a in FalschesNahaus.aufrufe if a[0] == "mcp" and a[1] == "tools/list"]
        self.assertEqual(len(listen), 2, "beide Seiten der Werkzeugliste werden geholt")

    def test_lesendes_werkzeug_wird_weitergereicht(self):
        s, a = self.rpc("tools/call", {"name": "units_list", "arguments": {"propertyId": 7}}, nid=42)
        self.assertEqual(s, 200, a)
        self.assertEqual(a["id"], 42)
        self.assertIn('Ergebnis units_list {"propertyId": 7}', a["result"]["content"][0]["text"])
        rufe = [a for a in FalschesNahaus.aufrufe if a[0] == "mcp" and a[1] == "tools/call"]
        self.assertEqual(len(rufe), 1)
        self.assertTrue(rufe[0][2].startswith("sitzung-"), "Aufruf in einer Nahaus-Sitzung")

    def liste(self, **query):
        s, a = self.rpc("tools/call", {"name": "units_list", "arguments": {"query": query}})
        self.assertEqual(s, 200, a)
        return json.loads(a["result"]["content"][0]["text"])

    def test_kleine_antwort_kompakt_mit_berliner_zeit(self):
        d = self.liste(anzahl=1)
        e = d["data"]["data"][0]
        self.assertNotIn("hinweis", d)
        self.assertEqual(e["dueDate"], "2026-12-17T08:00+01:00")
        self.assertEqual(e["createdAt"], "2026-07-12T11:00+02:00")
        self.assertEqual(len(e["notes"]), len("Langer Text. " * 100), "kleine Antworten bleiben vollstaendig")

    def test_grosse_liste_wird_verdichtet(self):
        s, a = self.rpc("tools/call", {"name": "units_list", "arguments": {"query": {"anzahl": 30}}})
        text = a["result"]["content"][0]["text"]
        d = json.loads(text)
        self.assertIn("query.voll=true", d["hinweis"])
        e = d["data"]["data"][0]
        self.assertTrue(e["notes"].endswith("[...]") and len(e["notes"]) < 220)
        self.assertNotIn("customerID", e)
        self.assertEqual(e["property"], {"id": "p1", "h_id_text": "H11", "address": "Musterweg 1",
                                         "landlord": {"displayName": "Muster GmbH"}})
        self.assertEqual(e["landlords"], [{"id": "l1", "displayName": "Muster GmbH"}])
        self.assertEqual(e["tenants"][0]["contactData"], {"firstName": "Erika", "lastName": "Muster"})
        self.assertEqual(e["membersIds"], ["u1", "u2"], "Listen aus einfachen Werten bleiben")
        self.assertNotIn("DE00MUSTER", text)
        self.assertEqual(d["data"]["pagination"], {"totalRecords": 30})
        self.assertEqual(len(d["data"]["data"]), 30, "kein Eintrag faellt weg")

    def test_voll_liefert_alles_und_geht_nicht_an_nahaus(self):
        d = self.liste(anzahl=30, voll=True)
        self.assertNotIn("hinweis", d)
        self.assertIn("DE00MUSTER", json.dumps(d))
        self.assertEqual(d["argumente"], {"query": {"anzahl": 30}}, "voll bleibt in der Wache")

    def test_text_antwort_bleibt_unveraendert(self):
        s, a = self.rpc("tools/call", {"name": "units_list", "arguments": {"query": {"voll": "ja"}}})
        self.assertEqual(a["result"]["content"][0]["text"], 'Ergebnis units_list {"query": {}}')

    def test_schreibende_und_fremde_werkzeuge_gesperrt(self):
        for name in ("units_create", "properties_update", "readings_add_unit", "properties_import",
                     "transactions_delete", "auth_login", "get_files_with_upload", "get_gibt_es_nicht"):
            s, a = self.rpc("tools/call", {"name": name, "arguments": {"x": GEHEIM}})
            self.assertEqual(s, 200, name)
            self.assertIn("error", a, name)
            self.assertIn("gesperrt", a["error"]["message"], name)
        rufe = [a for a in FalschesNahaus.aufrufe if a[0] == "mcp" and a[1] == "tools/call"]
        self.assertEqual(rufe, [], "nichts Schreibendes erreicht Nahaus")

    # ---------- lesen erkennen ----------

    def test_nur_get_liest_auch_bei_listen_namen(self):
        sicht = self.werkzeuge()
        self.assertNotIn("nahaus_delete_api_v2_units_list", sicht)
        self.assertNotIn("nahaus_post_api_v2_search_list", sicht)
        for name in ("nahaus_delete_api_v2_units_list", "nahaus_post_api_v2_search_list"):
            s, a = self.rpc("tools/call", {"name": name, "arguments": {}})
            self.assertIn("gesperrt", a["error"]["message"], name)

    # ---------- schreiben je Agent ----------

    def test_schreibrechte_nur_fuer_freigegebenen_agenten(self):
        self.assertEqual(self.werkzeuge(VERA), SICHTBAR, "Vera ohne Freigabe sieht nur Lesendes")
        self.assertEqual(self.werkzeuge(MILA), SICHTBAR | MILA_FREIGABE | {"units_create", "nahaus_freigabe_status"},
                         "Loeschen, Anmeldung, zerstoerend, Heikles ueber *, Stern allein und zu kurze Muster geben nichts frei")

    def test_heikles_nur_mit_exaktem_namen(self):
        self.assertNotIn("nahaus_post_api_v2_tasks_by_taskid_send", self.werkzeuge(MILA))
        self.assertNotIn("nahaus_post_api_v2_letters", self.werkzeuge(MILA))
        self.stoppen()
        self.starten_mit(NAHAUS_SCHREIBEN="mila:nahaus_post_api_v2_letters")
        self.assertIn("nahaus_post_api_v2_letters", self.werkzeuge(MILA))

    def starten_mit(self, **extra):
        self.starten(**extra)

    def test_hinweise_je_art(self):
        s, a = self.rpc("tools/list", {}, MILA)
        werkzeuge = {t["name"]: t for t in a["result"]["tools"]}
        self.assertTrue(werkzeuge["properties_update"]["description"].startswith("FREIGABE"))
        self.assertTrue(werkzeuge["units_create"]["description"].startswith("SCHREIBT SOFORT"))
        self.assertEqual(werkzeuge["units_list"]["description"], "Einheiten")
        s, a = self.rpc("initialize", {"protocolVersion": "2025-06-18"}, MILA)
        self.assertIn("Leitstand", a["result"]["instructions"])

    def test_direkt_wird_sofort_weitergereicht(self):
        s, a = self.rpc("tools/call", {"name": "units_create", "arguments": {"name": GEHEIM}}, MILA, nid=7)
        self.assertIn("Ergebnis units_create", a["result"]["content"][0]["text"])
        s, a = self.rpc("tools/call", {"name": "units_create", "arguments": {"name": "x"}}, VERA)
        self.assertIn("gesperrt", a["error"]["message"], "Vera darf es nicht")
        for name in ("transactions_delete", "auth_login", "units_archive", "readings_add_unit"):
            s, a = self.rpc("tools/call", {"name": name, "arguments": {}}, MILA)
            self.assertIn("gesperrt", a["error"]["message"], name)
        rufe = [a[3]["name"] for a in FalschesNahaus.aufrufe if a[0] == "mcp" and a[1] == "tools/call"]
        self.assertEqual(rufe, ["units_create"])
        zeilen = [json.loads(z) for z in self.stoppen().splitlines() if z.startswith('{"zeit"')]
        self.assertIn(("mila", "schreiben", "units_create", 200),
                      [(z["agent"], z["aktion"], z["werkzeug"], z["status"]) for z in zeilen])

    # ---------- Freigabe ----------

    def vorlegen(self, name="properties_update", argumente=None):
        s, a = self.rpc("tools/call", {"name": name, "arguments": argumente or {"id": 5, "name": GEHEIM}}, MILA)
        text = a["result"]["content"][0]["text"]
        return text, text.split(": ", 1)[1][:12] if "vorgelegt" in text else ""

    def entscheiden(self, fid, entscheidung="ja", summe=None):
        offen = json.loads((self.freigaben / "offen" / f"{fid}.json").read_text())
        (self.freigaben / "entscheidungen" / f"{fid}.json").write_text(json.dumps(
            {"id": fid, "pruefsumme": summe or offen["pruefsumme"], "entscheidung": entscheidung, "von": "inhaber"}))
        for _ in range(50):
            if (self.freigaben / "erledigt" / f"{fid}.json").exists():
                return json.loads((self.freigaben / "erledigt" / f"{fid}.json").read_text())
            time.sleep(0.1)
        self.fail("Entscheidung nicht verarbeitet")

    def nahaus_rufe(self):
        return [a[3] for a in FalschesNahaus.aufrufe if a[0] == "mcp" and a[1] == "tools/call"]

    def test_freigabe_haelt_aufruf_bis_ja(self):
        text, fid = self.vorlegen()
        self.assertIn("NICHTS geaendert", text)
        self.assertRegex(fid, r"^N-[0-9a-f]{10}$")
        self.assertEqual(self.nahaus_rufe(), [], "vor der Freigabe erreicht nichts Nahaus")
        text2, _ = self.vorlegen()
        self.assertIn(f"schon als {fid}", text2, "derselbe Aufruf ergibt dieselbe Freigabe")
        e = self.entscheiden(fid)
        self.assertEqual(e["stand"], "ausgefuehrt")
        self.assertEqual(self.nahaus_rufe(), [{"name": "properties_update", "arguments": {"id": 5, "name": GEHEIM}}])
        self.assertFalse((self.freigaben / "offen" / f"{fid}.json").exists())
        s, a = self.rpc("tools/call", {"name": "nahaus_freigabe_status", "arguments": {"id": fid}}, MILA)
        self.assertIn("ausgefuehrt", a["result"]["content"][0]["text"])
        s, a = self.rpc("tools/call", {"name": "nahaus_freigabe_status", "arguments": {"id": fid}}, VERA)
        self.assertNotIn("ausgefuehrt", a["result"]["content"][0]["text"], "fremde Freigaben sieht Vera nicht")

    def test_freigabe_nein_oder_falsche_pruefsumme_fuehrt_nichts_aus(self):
        _, fid = self.vorlegen()
        self.assertEqual(self.entscheiden(fid, "nein")["stand"], "abgelehnt")
        _, fid2 = self.vorlegen(argumente={"id": 6})
        self.assertEqual(self.entscheiden(fid2, "ja", summe="0" * 64)["stand"], "abgelehnt")
        _, fid3 = self.vorlegen(argumente={"id": 7})
        pfad = self.freigaben / "offen" / f"{fid3}.json"
        o = json.loads(pfad.read_text())
        o["argumente"] = {"id": 7, "geaendert": True}  # nachtraeglich veraendert, Pruefsumme alt
        pfad.write_text(json.dumps(o))
        self.assertEqual(self.entscheiden(fid3, "ja")["stand"], "abgelehnt")
        self.assertEqual(self.nahaus_rufe(), [])

    def test_freigabe_zu_gross(self):
        s, a = self.rpc("tools/call", {"name": "properties_update", "arguments": {"x": "y" * 9000}}, MILA)
        self.assertIn("error", a)
        self.assertFalse(list((self.freigaben / "offen").glob("N-*.json")))

    def test_freigabe_entzogenes_recht(self):
        _, fid = self.vorlegen()
        self.stoppen()
        self.starten_mit(NAHAUS_SCHREIBEN="mila:nahaus_post_api_v2_tasks")
        self.assertEqual(self.entscheiden(fid)["stand"], "abgelehnt")
        self.assertEqual(self.nahaus_rufe(), [])

    # ---------- Doktor-Sicht und Gesundheit ----------

    def test_werkzeugliste_nur_mit_admin(self):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/werkzeuge", headers={"X-Nahaus-Admin": VERA})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(e.exception.code, 401)
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/werkzeuge", headers={"X-Nahaus-Admin": ADMIN})
        with urllib.request.urlopen(req, timeout=10) as r:
            liste = {w["name"]: w for w in json.loads(r.read())["werkzeuge"]}
        self.assertEqual(liste["transactions_delete"]["klasse"], "nie")
        self.assertEqual(liste["nahaus_post_api_v2_letters"]["klasse"], "nur-exakt")
        self.assertEqual(liste["units_list"]["klasse"], "lesen")
        self.assertEqual(liste["properties_update"]["agenten"], {"mila": "freigabe"})
        self.assertEqual(liste["units_create"]["agenten"], {"mila": "direkt"})

    def test_gesund_meldet_widerrufene_anmeldung(self):
        FalschesNahaus.gueltige_refresh = set()
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/gesund?pruefen=1", timeout=10) as r:
            g = json.loads(r.read())
        self.assertIn("widerrufen", g["pruefung"])
        self.assertIn("widerrufen", g["fehler"])
        self.assertEqual(g["letzter_erfolg"], 0)

    def test_parallele_aufrufe(self):
        self.werkzeuge()
        ergebnisse = []
        def rufen(i):
            ergebnisse.append(self.rpc("tools/call", {"name": "units_list", "arguments": {"i": i}}, nid=i)[1])
        faeden = [threading.Thread(target=rufen, args=(i,)) for i in range(8)]
        [f.start() for f in faeden]
        [f.join() for f in faeden]
        self.assertEqual(sum(1 for a in ergebnisse if "result" in a), 8)

    def test_andere_methoden_unbekannt(self):
        for m in ("resources/list", "prompts/get", "sampling/createMessage", "tools/delete"):
            s, a = self.rpc(m, {})
            self.assertEqual(a["error"]["code"], -32601, m)

    # ---------- Token und Sitzung ----------

    def test_refresh_rotation_wird_gespeichert_und_nach_neustart_genutzt(self):
        self.werkzeuge()
        datei = Path(self.zustand) / "token.json"
        self.assertTrue(datei.exists())
        self.assertEqual(oct(datei.stat().st_mode & 0o777), "0o600")
        self.assertEqual(json.loads(datei.read_text())["refresh_token"], "rt-2")
        self.stoppen()
        self.starten(refresh="rt-1")  # Umgebung hat noch den alten, ungueltigen Token
        self.assertEqual(self.werkzeuge(), SICHTBAR)
        letzte = [a[1]["refresh_token"] for a in FalschesNahaus.aufrufe if a[0] == "token"][-1]
        self.assertEqual(letzte, "rt-2")

    def test_neue_anmeldung_ersetzt_gespeicherten_token(self):
        self.werkzeuge()  # Zustand mit rt-2
        self.stoppen()
        FalschesNahaus.gueltige_refresh = {"rt-neu"}  # neue Anmeldung beim Doktor
        self.starten(refresh="rt-neu")
        self.assertEqual(self.werkzeuge(), SICHTBAR)

    def test_401_von_nahaus_erneuert_token_einmal(self):
        self.werkzeuge()
        FalschesNahaus.naechster_401 = True
        s, a = self.rpc("tools/call", {"name": "tenants_get", "arguments": {}})
        self.assertIn("result", a)

    def test_verfallene_sitzung_wird_neu_aufgebaut(self):
        self.werkzeuge()
        FalschesNahaus.sitzung_verfallen = True
        s, a = self.rpc("tools/call", {"name": "tenants_get", "arguments": {}})
        self.assertIn("result", a)
        self.assertGreaterEqual(len([x for x in FalschesNahaus.aufrufe if x[0] == "mcp" and x[1] == "initialize"]), 2)

    def test_abgelaufene_anmeldung_klare_meldung(self):
        FalschesNahaus.gueltige_refresh = set()
        s, a = self.rpc("tools/list", {})
        self.assertIn("error", a)
        self.assertIn("Doktor", a["error"]["message"])

    # ---------- Protokoll ----------

    def test_protokoll_ohne_inhalte_und_ohne_token(self):
        self.werkzeuge()
        self.rpc("tools/call", {"name": "units_list", "arguments": {"q": GEHEIM}})
        self.rpc("tools/call", {"name": "units_create", "arguments": {"q": GEHEIM}})
        self.rpc("tools/call", {"name": "x" * 500, "arguments": {}})
        out = self.stoppen()
        for verboten in (GEHEIM, "rt-1", "rt-2", "at-1", VERA, "x" * 100):
            self.assertNotIn(verboten, out)
        zeilen = [json.loads(z) for z in out.splitlines() if z.startswith("{") and '"aktion"' in z]
        self.assertIn({"agent": "vera", "aktion": "werkzeug", "werkzeug": "units_list", "status": 200},
                      [{k: z[k] for k in ("agent", "aktion", "werkzeug", "status")} for z in zeilen])
        self.assertIn({"agent": "vera", "aktion": "gesperrt", "werkzeug": "units_create", "status": 403},
                      [{k: z[k] for k in ("agent", "aktion", "werkzeug", "status")} for z in zeilen])


class PfadhinweisTest(unittest.TestCase):
    """Werkzeuge mit {platzhalter} bekommen ein Aufrufbeispiel mit pathParams (Vergleichstest 09.12.2026)."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("nahaus_wache", WACHE)
        cls.w = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.w)

    def test_hinweis_nur_mit_platzhalter_und_pathparams(self):
        schema = {"type": "object", "properties": {"pathParams": {"type": "object"}, "query": {"type": "object"}}}
        mit = {"name": "nahaus_get_api_v2_properties_by_propertyid_units", "inputSchema": schema,
               "description": "GET /api-v2/properties/{propertyID}/units. Path params: propertyID."}
        ohne_platzhalter = {"name": "nahaus_get_api_v2_properties", "inputSchema": schema,
                            "description": "GET /api-v2/properties. Path params: none."}
        ohne_schema = {"name": "x_get", "inputSchema": {"type": "object"}, "description": "GET /a/{id}"}
        neu = self.w.mit_pfadhinweis(mit)
        self.assertIn('{"pathParams": {"propertyID": "..."}}', neu["description"])
        self.assertEqual(neu["description"].count("propertyID\": "), 1)
        self.assertNotIn("pathParams", mit["description"])  # Original bleibt unveraendert
        self.assertIs(self.w.mit_pfadhinweis(ohne_platzhalter), ohne_platzhalter)
        self.assertIs(self.w.mit_pfadhinweis(ohne_schema), ohne_schema)

    def test_mehrere_platzhalter_und_sicht_des_agenten(self):
        schema = {"type": "object", "properties": {"pathParams": {"type": "object"}}}
        t = {"name": "nahaus_get_api_v2_scrumboards_by_boardid_cards_by_cardid_x", "inputSchema": schema,
             "description": "GET /api-v2/scrumboards/{boardID}/cards/{cardID}/comments"}
        sicht = self.w.fuer_agent([t], "vera")
        self.assertEqual(len(sicht), 1)
        self.assertIn('{"pathParams": {"boardID": "...", "cardID": "..."}}', sicht[0]["description"])


if __name__ == "__main__":
    unittest.main()
