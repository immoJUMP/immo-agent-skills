#!/usr/bin/env python3
"""nahaus-anmeldung: Nahaus-Zugang fuer die Nahaus-Wache einrichten (Mac-Seite des Doktors).

OAuth fuer den Nahaus-MCP (mcp.nahaus.de): dynamische Client-Registrierung, PKCE, Loopback auf
127.0.0.1. Client-ID und Refresh-Token gehen per stdin an `security -i` in den Schluesselbund,
nie in argv, Ausgabe oder Datei. Nur Python-Standardbibliothek (3.11+).
"""

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

BASIS = os.environ.get("NAHAUS_BASIS", "https://mcp.nahaus.de").rstrip("/")
MCP_URL = os.environ.get("NAHAUS_MCP_URL", "https://mcp.nahaus.de/")
RESOURCE = "https://mcp.nahaus.de"
KC_DIENST = "agenten-doktor"
WARTEZEIT = 300
ZEITLIMIT = 30
LESEND_PRAEFIX = ("nahaus_get_", "get_")
LESEND_SUFFIX = ("_list", "_get", "_get_all", "_find_by_external_id")

HILFE = f"""\
nahaus-anmeldung: Nahaus-Zugang fuer die Agenten einrichten (laeuft auf dem Mac des Doktors).

Aufruf:
  nahaus-anmeldung.py [--projekt NAME] [--kein-browser]

Ablauf:
  1. Der Helfer registriert sich bei mcp.nahaus.de als eigener Client und oeffnet die Nahaus-Freigabe.
  2. Melde dich dort mit dem API-Benutzer an (Nahaus-Rolle "Api Benutzer", nicht mit dem eigenen
     Konto: Nahaus verbindet nur API-Benutzer) und klicke auf Verbinden. Das Passwort tippt ein Mensch.
  3. Client-ID und Refresh-Token landen nur im Schluesselbund (Dienst {KC_DIENST}, Konten
     <projekt>/nahaus-client-id und <projekt>/nahaus-refresh-token), nie in der Ausgabe.
     Erst danach zeigt ein Pruefaufruf, wie viele Werkzeuge Nahaus anbietet und wie viele davon lesend sind
     (scheitert er, bleibt die Anmeldung trotzdem gespeichert).
  Danach auf den Server, je Wert per Pipe:
    security find-generic-password -s {KC_DIENST} -a <projekt>/nahaus-client-id -w | ssh root@<host> doktor geheimnis-setzen NAHAUS_CLIENT_ID
    security find-generic-password -s {KC_DIENST} -a <projekt>/nahaus-refresh-token -w | ssh root@<host> doktor geheimnis-setzen NAHAUS_REFRESH_TOKEN
  und doktor abgleich. Die Nahaus-Wache laesst Lesendes durch, Schreibendes nur nach rechte.yaml
  (nahaus_schreiben mit Freigabe im Leitstand, nahaus_direkt ohne), Loeschen nie. Uebersicht auf dem
  Server: doktor nahaus-werkzeuge.

Projekt: --projekt oder Umgebung DOKTOR_PROJEKT (Standard: agenten).
Exit-Codes: 0 verbunden, 1 Fehler, 2 falscher Aufruf.
"""


class Fehler(Exception):
    pass


class Aufruffehler(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Aufruffehler(message)


def _konto(projekt, name):
    return f"{projekt}/{name}"


def kc_lesen(projekt, name):
    r = subprocess.run(["security", "find-generic-password", "-s", KC_DIENST, "-a", _konto(projekt, name), "-w"],
                       capture_output=True, text=True)
    return (r.stdout.strip() if r.returncode == 0 else "") or None


def kc_schreiben(projekt, name, wert):
    """Schreibt ueber `security -i` (Befehl per stdin), damit der Wert nie in argv steht."""
    if not wert or re.search(r"[\s\"'\\]", wert):
        raise Fehler(f"Wert fuer {name} ist leer oder enthaelt Leer- oder Sonderzeichen. Nicht gespeichert.")
    zeile = f"add-generic-password -U -s {KC_DIENST} -a {_konto(projekt, name)} -w {wert}\n"
    r = subprocess.run(["security", "-i"], input=zeile, capture_output=True, text=True)
    if r.returncode != 0 or kc_lesen(projekt, name) != wert:
        raise Fehler(f"{name} liess sich nicht im Schluesselbund speichern (Dienst {KC_DIENST}).")


def _anfrage(url, daten=None, form=None, koepfe=None, methode=None):
    if form is not None:
        roh, typ = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
    elif daten is not None:
        roh, typ = json.dumps(daten).encode(), "application/json"
    else:
        roh, typ = None, None
    k = {"Accept": "application/json, text/event-stream", **({"Content-Type": typ} if typ else {}), **(koepfe or {})}
    req = urllib.request.Request(url, data=roh, method=methode or ("POST" if roh is not None else "GET"), headers=k)
    try:
        with urllib.request.urlopen(req, timeout=ZEITLIMIT) as r:
            return r.status, {x.lower(): y for x, y in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {}, e.read()
    except urllib.error.URLError as e:
        raise Fehler(f"Keine Verbindung zu Nahaus ({e.reason}).")


def _json(roh, typ=""):
    if "text/event-stream" in typ:
        for zeile in roh.decode("utf-8", "replace").splitlines():
            if zeile.startswith("data:"):
                try:
                    m = json.loads(zeile[5:].strip())
                except ValueError:
                    continue
                if isinstance(m, dict) and ("result" in m or "error" in m):
                    return m
        return {}
    try:
        m = json.loads(roh or b"{}")
    except ValueError:
        return {}
    return m if isinstance(m, dict) else {}


class _Rueckruf(BaseHTTPRequestHandler):
    timeout = 10

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        werte = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        if url.path != "/" or not ({"code", "error"} & set(werte)):
            self.send_response(404)
            self.end_headers()
            return
        if self.server.ergebnis is None:
            self.server.ergebnis = werte
        text = "Nahaus-Freigabe erhalten. Du kannst dieses Fenster schliessen." if "code" in werte \
            else "Freigabe nicht abgeschlossen. Details stehen im Terminal."
        inhalt = f"<!doctype html><meta charset=utf-8><p style='font:16px sans-serif;margin:3em'>{text}</p>".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(inhalt)))
        self.end_headers()
        self.wfile.write(inhalt)

    def log_message(self, *args):
        pass


NIE = re.compile(r"(^auth_|login|logout|token|password|passwort|secret)", re.I)
LOESCHEN = re.compile(r"(delete|remove|destroy|purge)", re.I)
METHODE = re.compile(r"^nahaus_(get|post|put|patch|delete|head|options)_", re.I)


def lesend(name):
    """Dieselbe Regel wie lesend() der Nahaus-Wache (nur nach dem Namen; die Wache prueft zusaetzlich die Hinweise)."""
    if NIE.search(name) or LOESCHEN.search(name):
        return False
    m = METHODE.match(name)
    if m:
        return m.group(1).lower() == "get"
    n = name.lower()
    return n.startswith(LESEND_PRAEFIX) or n.endswith(LESEND_SUFFIX)


def pruefen(zugriff):
    k = {"Authorization": f"Bearer {zugriff}"}
    s, kopf, roh = _anfrage(MCP_URL, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "nahaus-anmeldung", "version": "1"}}}, koepfe=k)
    if s != 200:
        raise Fehler(f"Pruefaufruf an den Nahaus-MCP fehlgeschlagen (HTTP {s}).")
    if kopf.get("mcp-session-id"):
        k["Mcp-Session-Id"] = kopf["mcp-session-id"]
    _anfrage(MCP_URL, {"jsonrpc": "2.0", "method": "notifications/initialized"}, koepfe=k)
    namen, cursor = [], None
    for _ in range(50):
        s, kopf, roh = _anfrage(MCP_URL, {"jsonrpc": "2.0", "id": 2, "method": "tools/list",
                                          "params": {"cursor": cursor} if cursor else {}}, koepfe=k)
        ergebnis = _json(roh, kopf.get("content-type", "")).get("result") or {}
        namen += [str(t.get("name")) for t in ergebnis.get("tools") or [] if isinstance(t, dict)]
        cursor = ergebnis.get("nextCursor")
        if not cursor:
            break
    return len(namen), sum(1 for n in namen if lesend(n))


def anmelden(projekt, browser=True):
    if not shutil.which("security"):
        raise Fehler("Der Befehl security fehlt. Dieser Helfer laeuft nur auf dem Mac (Schluesselbund).")
    server = HTTPServer(("127.0.0.1", 0), _Rueckruf)
    server.ergebnis, server.timeout = None, 1
    redirect = f"http://127.0.0.1:{server.server_address[1]}/"
    s, _k, roh = _anfrage(BASIS + "/oauth/register", {
        "client_name": f"Agenten-Doktor Nahaus-Wache ({projekt})", "redirect_uris": [redirect],
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        "token_endpoint_auth_method": "none", "scope": "nahaus"})
    cid = _json(roh).get("client_id")
    if s not in (200, 201) or not cid:
        raise Fehler(f"Nahaus nimmt die Client-Registrierung nicht an (HTTP {s}).")
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(24)
    url = BASIS + "/oauth/authorize?" + urllib.parse.urlencode({
        "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": "nahaus",
        "code_challenge": challenge, "code_challenge_method": "S256", "state": state, "resource": RESOURCE})
    print("Nahaus-Freigabe (oeffnet sich im Standardbrowser, sonst Adresse selbst oeffnen):")
    print(url)
    print("Mit dem API-Benutzer anmelden, nicht mit dem eigenen Konto.", flush=True)
    if browser:
        try:
            subprocess.run(["open", url], check=True, timeout=15, capture_output=True)
        except (OSError, subprocess.SubprocessError):
            print("Browser liess sich nicht oeffnen. Oeffne die Adresse oben selbst.", flush=True)
    print(f"Warte bis zu {WARTEZEIT // 60} Minuten auf die Freigabe ...", flush=True)
    ende = time.monotonic() + WARTEZEIT
    try:
        while server.ergebnis is None and time.monotonic() < ende:
            server.handle_request()
    finally:
        server.server_close()
    e = server.ergebnis
    if e is None:
        raise Fehler("Keine Freigabe innerhalb der Wartezeit. Bitte erneut starten.")
    if e.get("state") != state:
        raise Fehler("Sicherheitspruefung fehlgeschlagen (state passt nicht). Bitte erneut starten.")
    if "error" in e:
        raise Fehler(f"Freigabe abgebrochen oder abgelehnt ({e['error']}). Ist das Konto ein API-Benutzer in Nahaus?")
    s, _k, roh = _anfrage(BASIS + "/oauth/token", form={
        "grant_type": "authorization_code", "code": e["code"], "redirect_uri": redirect, "client_id": cid,
        "code_verifier": verifier, "resource": RESOURCE})
    antwort = _json(roh)
    if s != 200 or not antwort.get("refresh_token") or not antwort.get("access_token"):
        raise Fehler(f"Nahaus lehnt den Tausch des Freigabecodes ab ({antwort.get('error') or f'HTTP {s}'}).")
    # Erst sichern, dann pruefen: der Freigabecode ist verbraucht, ein Fehler im Pruefaufruf darf die Anmeldung nicht kosten.
    kc_schreiben(projekt, "nahaus-client-id", cid)
    kc_schreiben(projekt, "nahaus-refresh-token", antwort["refresh_token"])
    print(f"Client-ID und Refresh-Token im Schluesselbund gespeichert (Dienst {KC_DIENST}, Konten {projekt}/nahaus-...).")
    try:
        gesamt, lesende = pruefen(antwort["access_token"])
    except (Fehler, OSError, ValueError) as e:
        print(f"Pruefaufruf gescheitert ({e}). Die Anmeldung ist gespeichert; den Stand zeigt spaeter doktor check.")
        return 0
    print(f"Verbunden: Nahaus bietet {gesamt} Werkzeuge, davon {lesende} lesend. Schreibende gibt nur rechte.yaml frei "
          "(Uebersicht: doktor nahaus-werkzeuge).")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if any(x in ("-h", "--help", "--hilfe") for x in argv):
        sys.stdout.write(HILFE)
        return 0
    p = _Parser(add_help=False, allow_abbrev=False)
    p.add_argument("--projekt", default=os.environ.get("DOKTOR_PROJEKT", "agenten"))
    p.add_argument("--kein-browser", action="store_true")
    try:
        a = p.parse_args(argv)
        if not re.match(r"^[A-Za-z0-9._-]+$", a.projekt):
            raise Aufruffehler(f"ungueltiger Projektname {a.projekt!r}")
        return anmelden(a.projekt, browser=not a.kein_browser)
    except Aufruffehler as e:
        print(f"Falscher Aufruf: {e}. Hilfe: nahaus-anmeldung.py -h", file=sys.stderr)
        return 2
    except Fehler as e:
        print(f"Fehler: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Abgebrochen.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
