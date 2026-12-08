#!/usr/bin/env python3
"""Nahaus-Wache: der einzige Weg der Agenten zu Nahaus (MCP mcp.nahaus.de).

Haelt die Nahaus-Anmeldung (OAuth-Refresh-Token des API-Benutzers, kein Agent bekommt ihn) und ist fuer
die Agenten selbst ein MCP-Server (Streamable HTTP, Antworten als JSON) unter http://nahaus:8091/mcp.

LESENDE Werkzeuge bekommt jeder Agent mit Zugang:
  - Name beginnt mit nahaus_get_ oder get_, oder endet auf _list, _get, _get_all, _find_by_external_id
  - Nahaus markiert das Werkzeug nicht als schreibend (readOnlyHint false) oder zerstoerend
  - kein Anmelde- oder Token-Werkzeug (auth_*, *login*, *token*)
SCHREIBENDE Werkzeuge bekommt ein Agent nur, wenn sein Name auf ein Muster aus NAHAUS_SCHREIBEN passt
(vom Doktor aus nahaus_schreiben in agenten/<slug>/rechte.yaml, das nur der Eigentuemer aendert).
Loeschen (delete, remove, destroy, purge), alles, was Nahaus als zerstoerend markiert, und Anmelde-
werkzeuge sind fuer alle gesperrt, auch wenn ein Muster passt. Gesperrte Werkzeuge erscheinen nicht in
der Liste des Agenten, und ein Aufruf erreicht Nahaus nie. Freigegebene Schreibwerkzeuge tragen in der
Beschreibung den Hinweis, Stammdaten nur nach Bestaetigung eines Menschen im Chat anzulegen.

Jeder Aufruf landet im Protokoll mit Agent, Aktion, Werkzeugname und Status, nie mit Argumenten oder
Ergebnissen. Rotiert Nahaus den Refresh-Token, speichert die Wache den neuen in NAHAUS_ZUSTAND/token.json
(0600) und nutzt ihn nach einem Neustart weiter, bis der Doktor eine neue Anmeldung setzt.

Umgebung:
  NAHAUS_CLIENT_ID, NAHAUS_REFRESH_TOKEN   Anmeldung (nur hier), aus nahaus-anmeldung.py
  NAHAUS_ZUGAENGE   "vera:<schluessel>,mila:<schluessel>"   je Agent ein Schluessel (mind. 24 Zeichen)
  NAHAUS_SCHREIBEN  "vera:nahaus_post_api_v2_properties|nahaus_post_api_v2_units*,hanna:..."   (* als Platzhalter)
  NAHAUS_ZUSTAND    Ordner fuer den rotierten Token (Standard /zustand)
  NAHAUS_MCP_URL, NAHAUS_TOKEN_URL, NAHAUS_RESOURCE, NAHAUS_PORT   Standard: mcp.nahaus.de, Port 8091
"""
from __future__ import annotations

import fnmatch
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MCP_URL = os.environ.get("NAHAUS_MCP_URL", "https://mcp.nahaus.de/")
TOKEN_URL = os.environ.get("NAHAUS_TOKEN_URL", "https://mcp.nahaus.de/oauth/token")
RESOURCE = os.environ.get("NAHAUS_RESOURCE", "https://mcp.nahaus.de")
ZUSTAND = Path(os.environ.get("NAHAUS_ZUSTAND", "/zustand"))
PROTOKOLL_VERSIONEN = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_ANFRAGE = 1024 * 1024
MAX_NAHAUS = 20 * 1024 * 1024
LISTE_GUELTIG = 300  # Sekunden
NAME = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
LESEND_PRAEFIX = ("nahaus_get_", "get_")
LESEND_SUFFIX = ("_list", "_get", "_get_all", "_find_by_external_id")
NIE = re.compile(r"(^auth_|login|logout|token|password|passwort|secret)", re.I)
LOESCHEN = re.compile(r"(delete|remove|destroy|purge)", re.I)
MUSTER = re.compile(r"^[A-Za-z0-9_.*-]{1,100}$")
SPARSAM = ("Rufe nur die Felder ab, die du fuer den Auftrag brauchst, und poste keine vollstaendigen Mieter- "
           "oder Kontolisten.")
HINWEIS_LESEN = ("Nahaus nur lesend ueber die Nahaus-Wache. Anlegen, Aendern, Loeschen, Importieren und Zaehlerstaende "
                 "sind fuer dich gesperrt: schlage solche Aenderungen im Chat vor, ein Mensch traegt sie in Nahaus ein. "
                 + SPARSAM)
HINWEIS_SCHREIBEN = ("Nahaus ueber die Nahaus-Wache: lesen frei, schreiben nur mit den fuer dich freigegebenen Werkzeugen, "
                     "Loeschen ist immer gesperrt. Lege neue Stammdaten (Objekt, Einheit, Mieter, Vertrag, Kontakt) nur an, "
                     "wenn ein Mensch es im Chat bestaetigt hat: nenne vorher genau, was du eintraegst. Lies vor jeder "
                     "Aenderung den aktuellen Stand. " + SPARSAM)
VORSPANN = ("SCHREIBT IN NAHAUS. Neue Stammdaten nur nach Bestaetigung eines Menschen im Chat, vorher nennen, "
            "was eingetragen wird. ")


def zugaenge() -> dict:
    z = {}
    for teil in os.environ.get("NAHAUS_ZUGAENGE", "").split(","):
        if ":" in teil:
            agent, schluessel = (x.strip() for x in teil.split(":", 1))
            if len(schluessel) >= 24:
                z[agent] = schluessel
    return z


def schreibrechte() -> dict:
    """NAHAUS_SCHREIBEN "vera:muster1|muster2,hanna:muster3" -> {"vera": ["muster1", "muster2"], ...}"""
    r = {}
    for teil in os.environ.get("NAHAUS_SCHREIBEN", "").split(","):
        if ":" in teil:
            agent, muster = (x.strip() for x in teil.split(":", 1))
            r[agent] = [m for m in (x.strip() for x in muster.split("|")) if MUSTER.match(m) and m.strip("*")]
    return r


def protokoll(agent: str, aktion: str, status: int, werkzeug: str = "", grund: str = "") -> None:
    """Nur feste Werte. Werkzeugnamen nur, wenn sie wie ein Werkzeugname aussehen."""
    print(json.dumps({"zeit": time.strftime("%Y-%m-%d %H:%M:%S"), "agent": agent, "aktion": aktion,
                      "werkzeug": werkzeug if NAME.match(werkzeug or "") else ("" if not werkzeug else "ungueltig"),
                      "status": status, "grund": grund}, ensure_ascii=False), flush=True)


def lesend(werkzeug: dict) -> bool:
    name = str(werkzeug.get("name") or "")
    if not NAME.match(name) or NIE.search(name):
        return False
    klein = name.lower()
    if not (klein.startswith(LESEND_PRAEFIX) or klein.endswith(LESEND_SUFFIX)):
        return False
    hinweise = werkzeug.get("annotations") or {}
    if hinweise.get("readOnlyHint") is False or hinweise.get("destructiveHint") is True:
        return False
    return True


def schreibend_erlaubt(werkzeug: dict, muster: list) -> bool:
    """Freigegebenes Schreibwerkzeug: Muster passt, kein Loeschen, nicht zerstoerend, keine Anmeldung."""
    name = str(werkzeug.get("name") or "")
    if not muster or not NAME.match(name) or NIE.search(name) or LOESCHEN.search(name):
        return False
    if (werkzeug.get("annotations") or {}).get("destructiveHint") is True:
        return False
    return any(fnmatch.fnmatchcase(name, m) for m in muster)


def fuer_agent(alle: list, agent: str) -> list:
    """Die Werkzeugliste, die dieser Agent sieht. Schreibwerkzeuge mit Hinweis in der Beschreibung."""
    muster = schreibrechte().get(agent) or []
    sicht = []
    for t in alle:
        if lesend(t):
            sicht.append(t)
        elif schreibend_erlaubt(t, muster):
            sicht.append({**t, "description": VORSPANN + str(t.get("description") or "")})
    return sicht


class Fehler(Exception):
    """Fehler auf dem Weg zu Nahaus, mit Text fuer den Agenten (ohne Geheimnisse)."""


class Nahaus:
    def __init__(self):
        self._sperre = threading.RLock()
        self._zugriff = None
        self._ablauf = 0.0
        self._sitzung = None
        self._version = PROTOKOLL_VERSIONEN[0]
        self._liste: list = []
        self._liste_zeit = 0.0
        self._nr = 0
        self._refresh = self._start_refresh()

    # ---------- Anmeldung ----------

    @staticmethod
    def _saat() -> str:
        return hashlib.sha256(os.environ.get("NAHAUS_REFRESH_TOKEN", "").encode()).hexdigest()

    def _start_refresh(self) -> str:
        """Gespeicherter (rotierter) Token, solange der Doktor keine neue Anmeldung gesetzt hat."""
        try:
            z = json.loads((ZUSTAND / "token.json").read_text())
            if z.get("saat") == self._saat() and z.get("refresh_token"):
                return z["refresh_token"]
        except (OSError, ValueError):
            pass
        return os.environ.get("NAHAUS_REFRESH_TOKEN", "")

    def _speichern(self, refresh: str) -> None:
        ZUSTAND.mkdir(parents=True, exist_ok=True)
        tmp = ZUSTAND / ".token.json.neu"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"saat": self._saat(), "refresh_token": refresh, "zeit": int(time.time())}, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, ZUSTAND / "token.json")

    def zugriff(self, erneuern=False) -> str:
        with self._sperre:
            if self._zugriff and not erneuern and time.time() < self._ablauf - 60:
                return self._zugriff
            if not self._refresh or not os.environ.get("NAHAUS_CLIENT_ID"):
                raise Fehler("Nahaus ist nicht angemeldet. Der Doktor muss die Nahaus-Anmeldung einrichten.")
            daten = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": self._refresh,
                                            "client_id": os.environ["NAHAUS_CLIENT_ID"],
                                            "resource": RESOURCE}).encode()
            req = urllib.request.Request(TOKEN_URL, data=daten, method="POST", headers={
                "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    antwort = json.loads(r.read(100_000))
            except urllib.error.HTTPError as e:
                if e.code in (400, 401):
                    raise Fehler("Nahaus-Anmeldung abgelaufen oder widerrufen. Der Doktor muss die Nahaus-Anmeldung "
                                 "erneuern (nahaus-anmeldung.py mit dem API-Benutzer).")
                raise Fehler(f"Nahaus-Anmeldung nicht moeglich (HTTP {e.code}).")
            except (urllib.error.URLError, TimeoutError, ValueError) as e:
                raise Fehler(f"Nahaus nicht erreichbar ({type(e).__name__}).")
            if not antwort.get("access_token"):
                raise Fehler("Nahaus hat kein Zugriffstoken geliefert.")
            self._zugriff = antwort["access_token"]
            self._ablauf = time.time() + int(antwort.get("expires_in") or 900)
            neu = antwort.get("refresh_token")
            if neu and neu != self._refresh:
                self._refresh = neu
                self._speichern(neu)
            elif not (ZUSTAND / "token.json").exists():
                self._speichern(self._refresh)
            return self._zugriff

    # ---------- MCP zu Nahaus ----------

    def _post(self, nachricht: dict) -> tuple[int, dict, dict | None]:
        koepfe = {"Authorization": f"Bearer {self.zugriff()}", "Content-Type": "application/json",
                  "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": self._version}
        if self._sitzung:
            koepfe["Mcp-Session-Id"] = self._sitzung
        req = urllib.request.Request(MCP_URL, data=json.dumps(nachricht).encode(), method="POST", headers=koepfe)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                status, kopf = r.status, {k.lower(): v for k, v in r.headers.items()}
                roh = r.read(MAX_NAHAUS + 1)
        except urllib.error.HTTPError as e:
            return e.code, {}, None
        except (urllib.error.URLError, TimeoutError) as e:
            raise Fehler(f"Nahaus nicht erreichbar ({type(e).__name__}).")
        if len(roh) > MAX_NAHAUS:
            raise Fehler("Antwort von Nahaus zu gross. Abfrage eingrenzen.")
        if "id" not in nachricht or not roh.strip():
            return status, kopf, None
        return status, kopf, self._antwort(roh, kopf.get("content-type", ""), nachricht["id"])

    @staticmethod
    def _antwort(roh: bytes, typ: str, nid) -> dict | None:
        if "text/event-stream" in typ:
            daten, gefunden = [], None
            for zeile in roh.decode("utf-8", "replace").splitlines() + [""]:
                if zeile.startswith("data:"):
                    daten.append(zeile[5:].lstrip())
                elif zeile == "" and daten:
                    try:
                        m = json.loads("\n".join(daten))
                    except ValueError:
                        m = None
                    daten = []
                    if isinstance(m, dict) and m.get("id") == nid and ("result" in m or "error" in m):
                        gefunden = m
            return gefunden
        try:
            m = json.loads(roh)
        except ValueError:
            return None
        return m if isinstance(m, dict) else None

    def _initialisieren(self) -> None:
        self._sitzung = None
        self._nr += 1
        status, kopf, antwort = self._post({"jsonrpc": "2.0", "id": f"w{self._nr}", "method": "initialize", "params": {
            "protocolVersion": PROTOKOLL_VERSIONEN[0], "capabilities": {},
            "clientInfo": {"name": "nahaus-wache", "version": "1"}}})
        if status == 401:
            self.zugriff(erneuern=True)
            status, kopf, antwort = self._post({"jsonrpc": "2.0", "id": f"w{self._nr}", "method": "initialize", "params": {
                "protocolVersion": PROTOKOLL_VERSIONEN[0], "capabilities": {},
                "clientInfo": {"name": "nahaus-wache", "version": "1"}}})
        if status != 200 or not antwort or "result" not in antwort:
            raise Fehler(f"Nahaus-Sitzung laesst sich nicht oeffnen (HTTP {status}).")
        self._sitzung = kopf.get("mcp-session-id")
        self._version = str(antwort["result"].get("protocolVersion") or PROTOKOLL_VERSIONEN[0])
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def aufruf(self, methode: str, params: dict) -> dict:
        """JSON-RPC an Nahaus, mit neuer Anmeldung bei 401 und neuer Sitzung bei 404 (je einmal)."""
        with self._sperre:
            if self._sitzung is None:
                self._initialisieren()
            erneuert = neu_sitzung = False
            while True:
                self._nr += 1
                status, _kopf, antwort = self._post({"jsonrpc": "2.0", "id": f"w{self._nr}", "method": methode,
                                                     "params": params})
                if status == 401 and not erneuert:
                    erneuert = True
                    self.zugriff(erneuern=True)
                    continue
                if status in (400, 404) and not neu_sitzung:
                    neu_sitzung = True
                    self._initialisieren()
                    continue
                if status != 200 or antwort is None:
                    raise Fehler(f"Nahaus antwortet nicht wie erwartet (HTTP {status}).")
                return antwort

    def werkzeuge(self, frisch=False) -> list:
        """Alle Werkzeuge von Nahaus (ungefiltert, 5 Minuten zwischengespeichert). Filtern: fuer_agent()."""
        with self._sperre:
            if not frisch and self._liste and time.time() - self._liste_zeit < LISTE_GUELTIG:
                return self._liste
            alle, cursor = [], None
            for _ in range(50):
                antwort = self.aufruf("tools/list", {"cursor": cursor} if cursor else {})
                if "error" in antwort:
                    raise Fehler("Nahaus liefert keine Werkzeugliste.")
                alle += [t for t in antwort["result"].get("tools") or [] if isinstance(t, dict)]
                cursor = antwort["result"].get("nextCursor")
                if not cursor:
                    break
            self._liste = alle
            self._liste_zeit = time.time()
            return self._liste


NAHAUS = Nahaus()


class Wache(BaseHTTPRequestHandler):
    server_version = "nahaus-wache"
    sys_version = ""
    timeout = 30

    def log_message(self, *args):
        pass

    def _senden(self, status: int, daten=None):
        roh = json.dumps(daten, ensure_ascii=False).encode() if daten is not None else b""
        self.send_response(status)
        if daten is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(roh)))
        self.end_headers()
        self.wfile.write(roh)

    @staticmethod
    def _fehler(nid, code: int, text: str) -> dict:
        return {"jsonrpc": "2.0", "id": nid, "error": {"code": code, "message": text}}

    def _agent(self) -> str | None:
        kopf = self.headers.get("Authorization", "")
        if not kopf.startswith("Bearer "):
            return None
        geschickt = kopf[7:].strip().encode()
        for agent, schluessel in zugaenge().items():
            if hmac.compare_digest(geschickt, schluessel.encode()):
                return agent
        return None

    def do_GET(self):
        if self.path == "/gesund":
            return self._senden(200, {"status": "ok", "angemeldet": bool(NAHAUS._refresh)})
        self._senden(405, {"error": "Nur POST /mcp."})

    def do_DELETE(self):
        self._senden(405, {"error": "Nur POST /mcp."})

    do_PUT = do_PATCH = do_DELETE

    def do_POST(self):
        if urllib.parse.urlsplit(self.path).path != "/mcp":
            return self._senden(404, {"error": "Unbekannter Pfad."})
        agent = self._agent()
        if not agent:
            protokoll("-", "anmeldung", 401, grund="schluessel")
            return self._senden(401, {"error": "Unbekannter oder fehlender Zugangsschluessel."})
        try:
            laenge = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            laenge = -1
        if laenge < 0 or laenge > MAX_ANFRAGE:
            protokoll(agent, "anfrage", 413, grund="laenge")
            return self._senden(413, {"error": "Anfrage zu gross."})
        try:
            m = json.loads(self.rfile.read(laenge) or b"null")
        except (ValueError, UnicodeDecodeError):
            m = None
        if not isinstance(m, dict) or m.get("jsonrpc") != "2.0" or not isinstance(m.get("method"), str):
            protokoll(agent, "anfrage", 400, grund="json")
            return self._senden(400, self._fehler(None, -32600, "Einzelne JSON-RPC-2.0-Nachricht erwartet."))
        methode, nid, params = m["method"], m.get("id"), m.get("params") or {}
        if "id" not in m:  # Benachrichtigung
            return self._senden(202)
        if not isinstance(params, dict):
            return self._senden(200, self._fehler(nid, -32602, "params muss ein Objekt sein."))
        if methode == "initialize":
            version = params.get("protocolVersion")
            protokoll(agent, "start", 200)
            return self._senden(200, {"jsonrpc": "2.0", "id": nid, "result": {
                "protocolVersion": version if version in PROTOKOLL_VERSIONEN else PROTOKOLL_VERSIONEN[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "nahaus-wache", "version": "1"},
                "instructions": HINWEIS_SCHREIBEN if schreibrechte().get(agent) else HINWEIS_LESEN}})
        if methode == "ping":
            return self._senden(200, {"jsonrpc": "2.0", "id": nid, "result": {}})
        try:
            if methode == "tools/list":
                liste = fuer_agent(NAHAUS.werkzeuge(), agent)
                protokoll(agent, "liste", 200)
                return self._senden(200, {"jsonrpc": "2.0", "id": nid, "result": {"tools": liste}})
            if methode == "tools/call":
                name = params.get("name")
                name = name if isinstance(name, str) else ""
                erlaubt = {t["name"]: t for t in fuer_agent(NAHAUS.werkzeuge(), agent)}
                if name not in erlaubt and NAME.match(name) and not NIE.search(name):
                    erlaubt = {t["name"]: t for t in fuer_agent(NAHAUS.werkzeuge(frisch=True), agent)}
                if name not in erlaubt:
                    protokoll(agent, "gesperrt", 403, name)
                    return self._senden(200, self._fehler(nid, -32001, (
                        f"Werkzeug {name[:80]} ist fuer dich gesperrt. Die Nahaus-Wache laesst nur lesende und fuer dich "
                        "freigegebene Werkzeuge durch, Loeschen nie. Aenderungen schlaegst du im Chat vor, ein Mensch "
                        "traegt sie ein oder gibt das Werkzeug in deiner rechte.yaml frei.")))
                aktion = "werkzeug" if lesend(erlaubt[name]) else "schreiben"
                argumente = params.get("arguments") or {}
                if not isinstance(argumente, dict):
                    return self._senden(200, self._fehler(nid, -32602, "arguments muss ein Objekt sein."))
                antwort = NAHAUS.aufruf("tools/call", {"name": name, "arguments": argumente})
                status = 200 if "result" in antwort else 502
                protokoll(agent, aktion, status, name)
                antwort = {k: v for k, v in antwort.items() if k in ("result", "error")}
                return self._senden(200, {"jsonrpc": "2.0", "id": nid, **antwort})
        except Fehler as e:
            protokoll(agent, "nahaus", 502, grund="nahaus-fehler")
            return self._senden(200, self._fehler(nid, -32002, str(e)))
        protokoll(agent, "unbekannt", 404, grund="methode")
        return self._senden(200, self._fehler(nid, -32601, "Methode gibt es in der Nahaus-Wache nicht."))


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16


def main():
    if not zugaenge():
        print("NAHAUS_ZUGAENGE fehlt oder Schluessel zu kurz.", file=sys.stderr)
    port = int(os.environ.get("NAHAUS_PORT", "8091"))
    srv = Server(("0.0.0.0", port), Wache)
    print(json.dumps({"start": f"Nahaus-Wache auf Port {port}", "agenten": sorted(zugaenge()),
                      "schreiben": {a: m for a, m in sorted(schreibrechte().items()) if a in zugaenge()},
                      "angemeldet": bool(NAHAUS._refresh)}), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
