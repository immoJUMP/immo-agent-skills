#!/usr/bin/env python3
"""Nahaus-Wache: der einzige Weg der Agenten zu Nahaus (MCP mcp.nahaus.de).

Haelt die Nahaus-Anmeldung (OAuth-Refresh-Token des API-Benutzers, kein Agent bekommt ihn) und ist fuer
die Agenten selbst ein MCP-Server (Streamable HTTP, Antworten als JSON) unter http://nahaus:8091/mcp.

Was ein Agent darf:
  LESEN      jeder Agent mit Zugang. Lesend ist ein Werkzeug, wenn sein Name die HTTP-Methode traegt und
             diese GET ist (nahaus_get_...), sonst wenn er mit get_ beginnt oder auf _list, _get, _get_all,
             _find_by_external_id endet. Nahaus darf es nicht als schreibend oder zerstoerend markieren.
  SCHREIBEN  nur Werkzeuge, deren Name auf ein Muster des Agenten passt (vom Doktor aus rechte.yaml):
             NAHAUS_SCHREIBEN  mit Freigabe: die Wache legt den Aufruf als Karte in den Leitstand und fuehrt
                               ihn erst aus, wenn der Inhaber dort zustimmt (Inhalt per Pruefsumme fest).
             NAHAUS_DIREKT     ohne Freigabe, nur fuer Routine, die der Eigentuemer bewusst so freigibt.
  NIE        Loeschen (delete, remove, destroy, purge), alles, was Nahaus als zerstoerend markiert, und
             Anmeldewerkzeuge. Heikles (Briefe, Mails, Konten, Zahlungen, Benutzer, Rollen, Kuendigungen,
             Importe, Massenaenderungen) geht nur mit dem exakten Werkzeugnamen, nie ueber ein Muster mit *.
Was ein Agent nicht darf, fehlt in seiner Werkzeugliste, und ein Aufruf erreicht Nahaus nie.

Protokoll je Aufruf: Agent, Aktion, Werkzeugname, Status, nie Argumente oder Ergebnisse. Rotiert Nahaus den
Refresh-Token, speichert die Wache den neuen in NAHAUS_ZUSTAND/token.json (0600) und nutzt ihn nach einem
Neustart weiter, bis der Doktor eine neue Anmeldung setzt.

Umgebung:
  NAHAUS_CLIENT_ID, NAHAUS_REFRESH_TOKEN   Anmeldung (nur hier), aus nahaus-anmeldung.py
  NAHAUS_ZUGAENGE   "vera:<schluessel>,mila:<schluessel>"   je Agent ein Schluessel (mind. 24 Zeichen)
  NAHAUS_SCHREIBEN  "vera:nahaus_post_api_v2_properties|nahaus_post_api_v2_tasks_by_taskid_*,hanna:..."
  NAHAUS_DIREKT     wie NAHAUS_SCHREIBEN, aber ohne Freigabe
  NAHAUS_ADMIN      Schluessel fuer GET /werkzeuge (nur der Doktor)
  NAHAUS_ZUSTAND    Ordner fuer den rotierten Token (Standard /zustand)
  NAHAUS_FREIGABEN  Ordner fuer Freigaben, Unterordner offen/, entscheidungen/, erledigt/ (Standard /freigaben)
  NAHAUS_MCP_URL, NAHAUS_TOKEN_URL, NAHAUS_RESOURCE, NAHAUS_PORT   Standard: mcp.nahaus.de, Port 8091
"""
from __future__ import annotations

import fnmatch
import hashlib
import hmac
import itertools
import json
import os
import re
import secrets
import signal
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
FREIGABEN = Path(os.environ.get("NAHAUS_FREIGABEN", "/freigaben"))
PROTOKOLL_VERSIONEN = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_ANFRAGE = 1024 * 1024
MAX_NAHAUS = 20 * 1024 * 1024
MAX_ARGUMENTE = 8000            # Zeichen je Freigabe, der Inhaber muss alles lesen koennen
MAX_OFFEN_JE_AGENT = 50
LISTE_GUELTIG = 300             # Sekunden, Werkzeugliste zwischenspeichern
LISTE_NEU_FRUEHESTENS = 60      # Sekunden, Nachladen wegen eines unbekannten Namens
FREIGABE_GUELTIG = 7 * 86400    # Sekunden, danach verfaellt eine offene Freigabe
GLEICHZEITIG = 4                # Aufrufe an Nahaus zugleich
NAME = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
ID = re.compile(r"^N-[0-9a-f]{10}$")
METHODE = re.compile(r"^nahaus_(get|post|put|patch|delete|head|options)_", re.I)
LESEND_PRAEFIX = ("get_",)
LESEND_SUFFIX = ("_list", "_get", "_get_all", "_find_by_external_id")
NIE = re.compile(r"(^auth_|login|logout|token|password|passwort|secret)", re.I)
LOESCHEN = re.compile(r"(delete|remove|destroy|purge)", re.I)
HEIKEL = re.compile(r"(send|mail|letter|brief|serial|sepa|payment|zahlung|bank|iban|transfer|user|role|permission|"
                    r"invit|terminat|cancel|kuendig|import|bulk|batch|reset|webhook|setting|apikey|api_key|owner)", re.I)
MUSTER = re.compile(r"^[A-Za-z0-9_.-]{1,100}\*?$")
STATUS_WERKZEUG = "nahaus_freigabe_status"
SPARSAM = ("Rufe nur die Felder ab, die du fuer den Auftrag brauchst, und poste keine vollstaendigen Mieter- "
           "oder Kontolisten.")
HINWEIS_LESEN = ("Nahaus nur lesend ueber die Nahaus-Wache. Anlegen, Aendern, Loeschen, Importieren und Zaehlerstaende "
                 "sind fuer dich gesperrt: schlage solche Aenderungen im Chat vor, ein Mensch traegt sie in Nahaus ein. "
                 + SPARSAM)
HINWEIS_SCHREIBEN = ("Nahaus ueber die Nahaus-Wache: lesen frei, schreiben nur mit den fuer dich freigegebenen Werkzeugen, "
                     "Loeschen ist immer gesperrt. Werkzeuge mit dem Vermerk FREIGABE fuehrt die Wache erst aus, wenn "
                     "der Inhaber im Leitstand zustimmt: du bekommst eine Nummer N-..., sagst im Chat, dass eine Freigabe "
                     "wartet und was sie tut, und fragst den Stand mit nahaus_freigabe_status ab. Lies vor jeder Aenderung "
                     "den aktuellen Stand in Nahaus. " + SPARSAM)
VORSPANN_FREIGABE = ("FREIGABE: schreibt in Nahaus erst, wenn der Inhaber im Leitstand zustimmt. Du bekommst sofort eine "
                     "Freigabenummer, das Ergebnis mit nahaus_freigabe_status. ")
VORSPANN_DIREKT = "SCHREIBT SOFORT IN NAHAUS. Vorher den aktuellen Stand lesen. "
VERDICHTEN_AB = 20000          # Zeichen; kleinere Antworten nur kompakt und mit lesbaren Zeiten
TEXT_MAX = 200                  # Zeichen je Textfeld in verdichteten Listen
AUSLASSEN = {"customerID", "uid", "taskNumberAssignedAt", "tagsListID", "labelsListID", "order", "position",
             "lastActorUid", "isNewBy", "coverImageUrl", "activityID", "createdByApi"}   # in Listen ohne Nutzen
BEHALTEN = {"id", "h_id", "h_id_text", "w_id", "w_id_text", "address", "label", "title", "taskNumber", "status",
            "propertyID", "unitID", "periodID", "isCurrent", "isMain", "type", "companyName", "displayName"}
HINWEIS_VERDICHTET = ("Liste verdichtet von der Nahaus-Wache: Texte ueber 200 Zeichen gekuerzt, interne Felder weg, verschachtelte Objekte nur "
                      "mit Kennung und Namen. Volle Fassung: dieselbe Abfrage mit query.voll=true oder einen Eintrag "
                      "einzeln abrufen.")


# ---------- Regeln ----------

def zugaenge() -> dict:
    z = {}
    for teil in os.environ.get("NAHAUS_ZUGAENGE", "").split(","):
        if ":" in teil:
            agent, schluessel = (x.strip() for x in teil.split(":", 1))
            if len(schluessel) >= 24:
                z[agent] = schluessel
    return z


def muster_gueltig(m: str) -> bool:
    """Exakter Name oder ein * am Ende hinter mindestens fuenf Unterstrichen (also hinter einem Ressourcenpfad
    wie nahaus_post_api_v2_tasks_). Ein Stern allein oder vorne gibt nie etwas frei."""
    if not MUSTER.match(m):
        return False
    if m.endswith("*"):
        return m[:-1].count("_") >= 5
    return True


def _rechte(variable: str) -> dict:
    r = {}
    for teil in os.environ.get(variable, "").split(","):
        if ":" in teil:
            agent, muster = (x.strip() for x in teil.split(":", 1))
            r[agent] = [m for m in (x.strip() for x in muster.split("|")) if muster_gueltig(m)]
    return r


def schreibrechte() -> dict:
    return _rechte("NAHAUS_SCHREIBEN")


def direktrechte() -> dict:
    return _rechte("NAHAUS_DIREKT")


def lesend(werkzeug: dict) -> bool:
    name = str(werkzeug.get("name") or "")
    if not NAME.match(name) or NIE.search(name) or LOESCHEN.search(name):
        return False
    hinweise = werkzeug.get("annotations") or {}
    if hinweise.get("readOnlyHint") is False or hinweise.get("destructiveHint") is True:
        return False
    m = METHODE.match(name)
    if m:  # Name traegt die HTTP-Methode: nur GET liest
        return m.group(1).lower() == "get"
    klein = name.lower()
    return klein.startswith(LESEND_PRAEFIX) or klein.endswith(LESEND_SUFFIX)


def nie(werkzeug: dict) -> bool:
    name = str(werkzeug.get("name") or "")
    return (not NAME.match(name) or bool(NIE.search(name)) or bool(LOESCHEN.search(name))
            or (werkzeug.get("annotations") or {}).get("destructiveHint") is True)


def passt(werkzeug: dict, muster: list) -> bool:
    """Schreibwerkzeug passt auf ein Muster. Heikles nur mit exaktem Namen."""
    name = str(werkzeug.get("name") or "")
    if nie(werkzeug) or not muster:
        return False
    if name in muster:
        return True
    if HEIKEL.search(name):
        return False
    return any(m.endswith("*") and fnmatch.fnmatchcase(name, m) for m in muster)


def einordnen(werkzeug: dict, agent: str) -> str:
    """'lesen', 'freigabe', 'direkt' oder '' (gesperrt) fuer diesen Agenten."""
    if lesend(werkzeug):
        return "lesen"
    if passt(werkzeug, direktrechte().get(agent) or []):
        return "direkt"
    if passt(werkzeug, schreibrechte().get(agent) or []):
        return "freigabe"
    return ""


def klasse(werkzeug: dict) -> str:
    """Fuer den Doktor: was ein Werkzeug grundsaetzlich ist."""
    if lesend(werkzeug):
        return "lesen"
    if nie(werkzeug):
        return "nie"
    return "nur-exakt" if HEIKEL.search(str(werkzeug.get("name") or "")) else "schreiben"


STATUS_DEFINITION = {
    "name": STATUS_WERKZEUG,
    "description": "Stand deiner Nahaus-Freigaben. Mit id (N-...) eine bestimmte, ohne id deine letzten zehn.",
    "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}},
    "annotations": {"readOnlyHint": True},
}


PLATZHALTER = re.compile(r"\{([A-Za-z][A-Za-z0-9_]{0,40})\}")


def mit_pfadhinweis(t: dict) -> dict:
    """Haengt an Werkzeuge mit {platzhalter} im Pfad ein Aufrufbeispiel an. Ohne den Hinweis raten Agenten
    "path" oder setzen die ID oben ein, und Nahaus antwortet "Missing path parameter" (Test 09.12.2026)."""
    props = (t.get("inputSchema") or {}).get("properties") or {}
    namen = list(dict.fromkeys(PLATZHALTER.findall(str(t.get("description") or ""))))
    if "pathParams" not in props or not namen:
        return t
    beispiel = json.dumps({"pathParams": {n: "..." for n in namen}})
    return {**t, "description": str(t.get("description") or "") + f" Aufruf: {beispiel} (Platzhalter immer in pathParams)."}


def fuer_agent(alle: list, agent: str) -> list:
    sicht, freigabe = [], False
    for t in alle:
        art = einordnen(t, agent)
        t = mit_pfadhinweis(t)
        if art == "lesen":
            sicht.append(t)
        elif art == "direkt":
            sicht.append({**t, "description": VORSPANN_DIREKT + str(t.get("description") or "")})
        elif art == "freigabe":
            freigabe = True
            sicht.append({**t, "description": VORSPANN_FREIGABE + str(t.get("description") or ""),
                          "annotations": {**(t.get("annotations") or {}), "readOnlyHint": False}})
    if freigabe:
        sicht.append(STATUS_DEFINITION)
    return sicht


def protokoll(agent: str, aktion: str, status: int, werkzeug: str = "", grund: str = "") -> None:
    """Nur feste Werte. Werkzeugnamen nur, wenn sie wie ein Werkzeugname aussehen."""
    print(json.dumps({"zeit": time.strftime("%Y-%m-%d %H:%M:%S"), "agent": agent, "aktion": aktion,
                      "werkzeug": werkzeug if NAME.match(werkzeug or "") else ("" if not werkzeug else "ungueltig"),
                      "status": status, "grund": grund}, ensure_ascii=False), flush=True)


class Fehler(Exception):
    """Fehler auf dem Weg zu Nahaus, mit Text fuer den Agenten (ohne Geheimnisse)."""


# ---------- Verbindung zu Nahaus ----------

class Nahaus:
    def __init__(self):
        self._anmeldung = threading.RLock()      # Token und Sitzung, nur kurz gehalten
        self._liste_sperre = threading.Lock()
        self._plaetze = threading.BoundedSemaphore(GLEICHZEITIG)
        self._zugriff = None
        self._ablauf = 0.0
        self._sitzung = None
        self._version = PROTOKOLL_VERSIONEN[0]
        self._liste: list = []
        self._liste_zeit = 0.0
        self._nr = itertools.count(1)
        self.letzter_erfolg = 0.0
        self.letzter_fehler = ("", 0.0)
        self._refresh = self._start_refresh()

    def _fehler(self, text: str) -> Fehler:
        self.letzter_fehler = (text, time.time())
        return Fehler(text)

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
        try:
            ZUSTAND.mkdir(parents=True, exist_ok=True)
            tmp = ZUSTAND / ".token.json.neu"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"saat": self._saat(), "refresh_token": refresh, "zeit": int(time.time())}, f)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, ZUSTAND / "token.json")
        except OSError as e:
            # Der Token bleibt im Speicher gueltig. Nach einem Neustart muss neu angemeldet werden.
            self.letzter_fehler = (f"Neuer Nahaus-Token nicht gespeichert ({type(e).__name__}). Nach einem Neustart "
                                   "ist eine neue Anmeldung noetig.", time.time())
            print(json.dumps({"zeit": time.strftime("%Y-%m-%d %H:%M:%S"), "agent": "-", "aktion": "token-speichern",
                              "status": 500, "grund": type(e).__name__}), flush=True)

    def zugriff(self, abgelehnt: str | None = None) -> str:
        """Gueltiges Zugriffstoken. abgelehnt: dieses Token hat Nahaus mit 401 abgewiesen, also erneuern,
        ausser ein anderer Aufruf hat das schon getan (sonst zwei Refreshs mit demselben, rotierten Token)."""
        with self._anmeldung:
            if self._zugriff and self._zugriff != abgelehnt and time.time() < self._ablauf - 60:
                return self._zugriff
            if not self._refresh or not os.environ.get("NAHAUS_CLIENT_ID"):
                raise self._fehler("Nahaus ist nicht angemeldet. Der Doktor muss die Nahaus-Anmeldung einrichten.")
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
                    raise self._fehler("Nahaus-Anmeldung abgelaufen oder widerrufen. Der Doktor muss die Nahaus-"
                                       "Anmeldung erneuern (nahaus-anmeldung.py mit dem API-Benutzer).")
                raise self._fehler(f"Nahaus-Anmeldung nicht moeglich (HTTP {e.code}).")
            except (OSError, ValueError) as e:
                raise self._fehler(f"Nahaus nicht erreichbar ({type(e).__name__}).")
            if not isinstance(antwort, dict) or not antwort.get("access_token"):
                raise self._fehler("Nahaus hat kein Zugriffstoken geliefert.")
            neu = antwort.get("refresh_token")
            if neu and neu != self._refresh:
                self._refresh = neu
                self._speichern(neu)
            elif not (ZUSTAND / "token.json").exists():
                self._speichern(self._refresh)
            self._zugriff = str(antwort["access_token"])
            try:
                self._ablauf = time.time() + int(antwort.get("expires_in") or 900)
            except (TypeError, ValueError):
                self._ablauf = time.time() + 900
            return self._zugriff

    # ---------- MCP zu Nahaus ----------

    def _post(self, nachricht: dict, token: str, sitzung: str | None) -> tuple[int, dict, dict | None]:
        koepfe = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                  "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": self._version}
        if sitzung:
            koepfe["Mcp-Session-Id"] = sitzung
        req = urllib.request.Request(MCP_URL, data=json.dumps(nachricht).encode(), method="POST", headers=koepfe)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                status, kopf = r.status, {k.lower(): v for k, v in r.headers.items()}
                roh = r.read(MAX_NAHAUS + 1)
        except urllib.error.HTTPError as e:
            return e.code, {}, None
        except (OSError, ValueError) as e:  # Verbindungsabbruch, Zeitueberschreitung, unvollstaendige Antwort
            raise self._fehler(f"Nahaus nicht erreichbar ({type(e).__name__}).")
        if len(roh) > MAX_NAHAUS:
            raise self._fehler("Antwort von Nahaus zu gross. Abfrage eingrenzen.")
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

    def _sitzung_holen(self, verbraucht: str | None = None) -> str:
        """Offene Sitzung. verbraucht: diese Sitzung hat Nahaus abgelehnt, also neu aufbauen, ausser ein
        anderer Aufruf hat das schon getan."""
        with self._anmeldung:
            if self._sitzung and self._sitzung != verbraucht:
                return self._sitzung
            self._sitzung = None
            init = {"jsonrpc": "2.0", "method": "initialize", "params": {
                "protocolVersion": PROTOKOLL_VERSIONEN[0], "capabilities": {},
                "clientInfo": {"name": "nahaus-wache", "version": "2"}}}
            token = self.zugriff()
            status, kopf, antwort = self._post({**init, "id": f"w{next(self._nr)}"}, token, None)
            if status == 401:
                token = self.zugriff(abgelehnt=token)
                status, kopf, antwort = self._post({**init, "id": f"w{next(self._nr)}"}, token, None)
            if status != 200 or not antwort or not isinstance(antwort.get("result"), dict):
                raise self._fehler(f"Nahaus-Sitzung laesst sich nicht oeffnen (HTTP {status}).")
            sitzung = kopf.get("mcp-session-id") or ""
            self._version = str(antwort["result"].get("protocolVersion") or PROTOKOLL_VERSIONEN[0])
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, token, sitzung or None)
            self._sitzung = sitzung or "-"
            return self._sitzung

    def sitzung_zuruecksetzen(self) -> None:
        with self._anmeldung:
            self._sitzung = None

    def aufruf(self, methode: str, params: dict) -> dict:
        """JSON-RPC an Nahaus, parallel bis GLEICHZEITIG. Bei 401 neue Anmeldung, bei 400/404 neue Sitzung (je einmal)."""
        with self._plaetze:
            sitzung = self._sitzung_holen()
            token = self.zugriff()
            erneuert = neu_sitzung = False
            while True:
                status, _kopf, antwort = self._post({"jsonrpc": "2.0", "id": f"w{next(self._nr)}", "method": methode,
                                                     "params": params}, token, None if sitzung == "-" else sitzung)
                if status == 401 and not erneuert:
                    erneuert = True
                    token = self.zugriff(abgelehnt=token)
                    continue
                if status in (400, 404) and not neu_sitzung:
                    neu_sitzung = True
                    sitzung = self._sitzung_holen(verbraucht=sitzung)
                    continue
                if status != 200 or antwort is None:
                    raise self._fehler(f"Nahaus antwortet nicht wie erwartet (HTTP {status}).")
                if "result" in antwort and not isinstance(antwort["result"], dict):
                    raise self._fehler("Nahaus hat eine unlesbare Antwort geliefert.")
                self.letzter_erfolg = time.time()
                return antwort

    def werkzeuge(self, frisch=False) -> list:
        """Alle Werkzeuge von Nahaus, ungefiltert und zwischengespeichert. Filtern: fuer_agent()."""
        with self._liste_sperre:
            alt = time.time() - self._liste_zeit
            if self._liste and (alt < LISTE_GUELTIG and not frisch or alt < LISTE_NEU_FRUEHESTENS):
                return self._liste
            alle, cursor = [], None
            for _ in range(50):
                antwort = self.aufruf("tools/list", {"cursor": cursor} if cursor else {})
                if "error" in antwort:
                    raise self._fehler("Nahaus liefert keine Werkzeugliste.")
                alle += [t for t in antwort["result"].get("tools") or [] if isinstance(t, dict)]
                cursor = antwort["result"].get("nextCursor")
                if not cursor:
                    break
            self._liste = [t for t in alle if NAME.match(str(t.get("name") or "")) and t.get("name") != STATUS_WERKZEUG]
            self._liste_zeit = time.time()
            return self._liste


NAHAUS = Nahaus()


# ---------- Freigaben ----------

def _json_schreiben(pfad: Path, daten: dict) -> None:
    pfad.parent.mkdir(parents=True, exist_ok=True)
    tmp = pfad.with_name("." + pfad.name + ".neu")
    tmp.write_text(json.dumps(daten, ensure_ascii=False), encoding="utf-8")
    os.chmod(tmp, 0o640)
    os.replace(tmp, pfad)


def _json_lesen(pfad: Path) -> dict | None:
    try:
        d = json.loads(pfad.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def pruefsumme(agent: str, werkzeug: str, argumente: dict) -> str:
    return hashlib.sha256(json.dumps([agent, werkzeug, argumente], sort_keys=True, ensure_ascii=False)
                          .encode()).hexdigest()


class Freigaben:
    def __init__(self):
        self._sperre = threading.Lock()

    def vorlegen(self, agent: str, werkzeug: str, argumente: dict) -> tuple[str, bool]:
        """Legt eine Freigabe an. Gibt (id, neu) zurueck; derselbe Aufruf noch einmal ergibt dieselbe id."""
        summe = pruefsumme(agent, werkzeug, argumente)
        with self._sperre:
            eigene = 0
            for f in (FREIGABEN / "offen").glob("N-*.json"):
                d = _json_lesen(f) or {}
                if d.get("agent") == agent:
                    eigene += 1
                    if d.get("pruefsumme") == summe:
                        return str(d["id"]), False
            if eigene >= MAX_OFFEN_JE_AGENT:
                raise Fehler(f"Schon {eigene} Freigaben offen. Erst entscheidet der Inhaber, dann legst du neue vor.")
            fid = "N-" + secrets.token_hex(5)
            _json_schreiben(FREIGABEN / "offen" / f"{fid}.json", {
                "id": fid, "agent": agent, "werkzeug": werkzeug, "argumente": argumente, "pruefsumme": summe,
                "zeit": time.time()})
            return fid, True

    def status(self, agent: str, fid: str | None) -> list:
        liste = []
        for ordner, art in (("offen", "wartet"), ("erledigt", None)):
            for f in (FREIGABEN / ordner).glob("N-*.json"):
                if fid and f.stem != fid:
                    continue
                d = _json_lesen(f) or {}
                if d.get("agent") != agent:
                    continue
                liste.append({"id": d.get("id"), "werkzeug": d.get("werkzeug"), "stand": art or d.get("stand"),
                              "zeit": d.get("erledigt_zeit") or d.get("zeit"), "ergebnis": d.get("ergebnis", "")})
        return sorted(liste, key=lambda x: x.get("zeit") or 0, reverse=True)[:10]

    def abarbeiten(self) -> None:
        """Entscheidungen aus dem Leitstand ausfuehren. Laeuft im Hintergrund alle paar Sekunden."""
        for f in sorted((FREIGABEN / "entscheidungen").glob("N-*.json")):
            if not ID.match(f.stem):
                continue
            e = _json_lesen(f) or {}
            offen_pfad = FREIGABEN / "offen" / f"{f.stem}.json"
            o = _json_lesen(offen_pfad)
            if not o:
                f.unlink(missing_ok=True)
                continue
            stand, ergebnis = self._entscheiden(o, e)
            _json_schreiben(FREIGABEN / "erledigt" / f"{o['id']}.json", {
                **{k: o.get(k) for k in ("id", "agent", "werkzeug", "pruefsumme", "zeit")},
                "stand": stand, "ergebnis": ergebnis[:4000], "erledigt_zeit": time.time(), "von": str(e.get("von", ""))[:80]})
            offen_pfad.unlink(missing_ok=True)
            f.unlink(missing_ok=True)
        grenze = time.time() - FREIGABE_GUELTIG
        for f in (FREIGABEN / "offen").glob("N-*.json"):
            o = _json_lesen(f)
            if o and float(o.get("zeit") or 0) < grenze:
                _json_schreiben(FREIGABEN / "erledigt" / f.name, {
                    **{k: o.get(k) for k in ("id", "agent", "werkzeug", "pruefsumme", "zeit")},
                    "stand": "verfallen", "ergebnis": "Nach 7 Tagen ohne Entscheidung verfallen.", "erledigt_zeit": time.time()})
                f.unlink(missing_ok=True)
        for f in (FREIGABEN / "erledigt").glob("N-*.json"):
            try:
                if f.stat().st_mtime < time.time() - 30 * 86400:
                    f.unlink()
            except OSError:
                pass

    @staticmethod
    def _entscheiden(o: dict, e: dict) -> tuple[str, str]:
        agent, werkzeug, argumente = str(o.get("agent")), str(o.get("werkzeug")), o.get("argumente")
        if e.get("pruefsumme") != o.get("pruefsumme") or pruefsumme(agent, werkzeug, argumente) != o.get("pruefsumme"):
            protokoll(agent, "freigabe", 409, werkzeug, "pruefsumme")
            return "abgelehnt", "Pruefsumme passt nicht, nichts ausgefuehrt."
        if e.get("entscheidung") != "ja":
            protokoll(agent, "freigabe", 403, werkzeug, "abgelehnt")
            return "abgelehnt", "Der Inhaber hat abgelehnt."
        try:
            alle = {t["name"]: t for t in NAHAUS.werkzeuge()}
            if einordnen(alle.get(werkzeug) or {}, agent) not in ("freigabe", "direkt"):
                protokoll(agent, "freigabe", 403, werkzeug, "recht-entzogen")
                return "abgelehnt", "Das Werkzeug ist fuer diesen Agenten inzwischen gesperrt, nichts ausgefuehrt."
            antwort = NAHAUS.aufruf("tools/call", {"name": werkzeug, "arguments": argumente})
        except Fehler as x:
            protokoll(agent, "freigabe", 502, werkzeug, "nahaus-fehler")
            return "fehler", str(x)
        ok = "result" in antwort and not antwort["result"].get("isError")
        protokoll(agent, "freigabe-ausgefuehrt", 200 if ok else 502, werkzeug)
        text = " ".join(str(c.get("text", "")) for c in (antwort.get("result") or {}).get("content") or []
                        if isinstance(c, dict)) if "result" in antwort else str((antwort.get("error") or {}).get("message", ""))
        return ("ausgefuehrt" if ok else "fehler"), text

    def offen_anzahl(self) -> tuple[int, float]:
        alt, n = 0.0, 0
        for f in (FREIGABEN / "offen").glob("N-*.json"):
            n += 1
            o = _json_lesen(f) or {}
            alt = max(alt, time.time() - float(o.get("zeit") or time.time()))
        return n, alt


FREIGABE = Freigaben()


def freigaben_schleife():
    while True:
        try:
            FREIGABE.abarbeiten()
        except Exception as e:  # noqa: BLE001  die Schleife darf nie sterben
            protokoll("-", "freigaben", 500, grund=type(e).__name__)
        time.sleep(float(os.environ.get("NAHAUS_TAKT", "3")))


# ---------- MCP-Server fuer die Agenten ----------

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

    @staticmethod
    def _text(nid, text: str, fehler=False) -> dict:
        return {"jsonrpc": "2.0", "id": nid, "result": {"content": [{"type": "text", "text": text}], "isError": fehler}}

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
        teile = urllib.parse.urlsplit(self.path)
        if teile.path == "/gesund":
            pruefung = ""
            if "pruefen=1" in teile.query:
                try:
                    NAHAUS.werkzeuge()
                except Fehler as e:
                    pruefung = str(e)
            fehler, fehler_zeit = NAHAUS.letzter_fehler
            offen, aeltestes = FREIGABE.offen_anzahl()
            return self._senden(200, {
                "status": "ok", "angemeldet": bool(NAHAUS._refresh), "letzter_erfolg": NAHAUS.letzter_erfolg,
                "fehler": fehler if fehler_zeit > NAHAUS.letzter_erfolg else "", "fehler_zeit": fehler_zeit,
                "pruefung": pruefung, "werkzeuge": len(NAHAUS._liste), "freigaben_offen": offen,
                "freigabe_aelteste_std": round(aeltestes / 3600, 1)})
        if teile.path == "/werkzeuge":
            admin = os.environ.get("NAHAUS_ADMIN", "")
            if len(admin) < 24 or not hmac.compare_digest(self.headers.get("X-Nahaus-Admin", "").encode(), admin.encode()):
                protokoll("-", "werkzeuge", 401, grund="admin")
                return self._senden(401, {"error": "Nur fuer den Doktor."})
            try:
                alle = NAHAUS.werkzeuge(frisch="frisch=1" in teile.query)
            except Fehler as e:
                return self._senden(502, {"error": str(e)})
            agenten = sorted(zugaenge())
            return self._senden(200, {"werkzeuge": [{
                "name": t["name"], "klasse": klasse(t), "beschreibung": str(t.get("description") or "")[:160],
                "agenten": {a: einordnen(t, a) for a in agenten if einordnen(t, a)}} for t in alle]})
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
            darf_schreiben = bool(schreibrechte().get(agent) or direktrechte().get(agent))
            return self._senden(200, {"jsonrpc": "2.0", "id": nid, "result": {
                "protocolVersion": version if version in PROTOKOLL_VERSIONEN else PROTOKOLL_VERSIONEN[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "nahaus-wache", "version": "2"},
                "instructions": HINWEIS_SCHREIBEN if darf_schreiben else HINWEIS_LESEN}})
        if methode == "ping":
            return self._senden(200, {"jsonrpc": "2.0", "id": nid, "result": {}})
        try:
            if methode == "tools/list":
                liste = fuer_agent(NAHAUS.werkzeuge(), agent)
                protokoll(agent, "liste", 200)
                return self._senden(200, {"jsonrpc": "2.0", "id": nid, "result": {"tools": liste}})
            if methode == "tools/call":
                return self._aufruf(agent, nid, params)
        except Fehler as e:
            protokoll(agent, "nahaus", 502, grund="nahaus-fehler")
            return self._senden(200, self._fehler(nid, -32002, str(e)))
        except Exception as e:  # noqa: BLE001  nie ohne Antwort und Protokoll abbrechen
            NAHAUS.sitzung_zuruecksetzen()
            protokoll(agent, "fehler", 502, grund=type(e).__name__)
            return self._senden(200, self._fehler(nid, -32003, "Interner Fehler der Nahaus-Wache. Spaeter noch einmal."))
        protokoll(agent, "unbekannt", 404, grund="methode")
        return self._senden(200, self._fehler(nid, -32601, "Methode gibt es in der Nahaus-Wache nicht."))

    def _aufruf(self, agent: str, nid, params: dict):
        name = params.get("name")
        name = name if isinstance(name, str) else ""
        argumente = params.get("arguments") or {}
        if not isinstance(argumente, dict):
            return self._senden(200, self._fehler(nid, -32602, "arguments muss ein Objekt sein."))
        if name == STATUS_WERKZEUG:
            fid = argumente.get("id")
            liste = FREIGABE.status(agent, fid if isinstance(fid, str) and ID.match(fid) else None)
            protokoll(agent, "freigabe-status", 200, name)
            return self._senden(200, self._text(nid, json.dumps(liste, ensure_ascii=False) if liste else
                                                "Keine Freigabe mit dieser Nummer."))
        erlaubt = {t["name"]: t for t in NAHAUS.werkzeuge()}
        art = einordnen(erlaubt[name], agent) if name in erlaubt else ""
        if name not in erlaubt and NAME.match(name) and not nie({"name": name}):
            erlaubt = {t["name"]: t for t in NAHAUS.werkzeuge(frisch=True)}
            art = einordnen(erlaubt[name], agent) if name in erlaubt else ""
        if not art:
            protokoll(agent, "gesperrt", 403, name)
            return self._senden(200, self._fehler(nid, -32001, (
                f"Werkzeug {name[:80]} ist fuer dich gesperrt. Die Nahaus-Wache laesst nur lesende und fuer dich "
                "freigegebene Werkzeuge durch, Loeschen nie. Aenderungen schlaegst du im Chat vor, ein Mensch "
                "traegt sie ein oder gibt das Werkzeug in deiner rechte.yaml frei.")))
        if art == "freigabe":
            if len(json.dumps(argumente, ensure_ascii=False)) > MAX_ARGUMENTE:
                return self._senden(200, self._fehler(nid, -32602, "Zu viele Daten fuer eine Freigabe. Aufteilen."))
            fid, neu = FREIGABE.vorlegen(agent, name, argumente)
            protokoll(agent, "freigabe-vorgelegt" if neu else "freigabe-doppelt", 202, name)
            return self._senden(200, self._text(nid, (
                f"Zur Freigabe vorgelegt: {fid}. In Nahaus ist noch NICHTS geaendert. Der Inhaber entscheidet im "
                f"Leitstand. Sag im Chat kurz, dass die Freigabe {fid} wartet und was sie tut. Den Stand fragst du "
                f"mit {STATUS_WERKZEUG} ab." if neu else
                f"Dieser Aufruf liegt schon als {fid} zur Freigabe vor. Nicht noch einmal vorlegen.")))
        voll = False
        if art == "lesen":
            argumente, voll = voll_abtrennen(argumente)
        antwort = NAHAUS.aufruf("tools/call", {"name": name, "arguments": argumente})
        status = 200 if "result" in antwort else 502
        protokoll(agent, "werkzeug" if art == "lesen" else "schreiben", status, name)
        antwort = {k: v for k, v in antwort.items() if k in ("result", "error")}
        if art == "lesen":
            antwort = verdichten(antwort, voll)
        return self._senden(200, {"jsonrpc": "2.0", "id": nid, **antwort})



# ---------- Verdichten (nur lesende Antworten) ----------
# Nahaus schickt Listen eingerueckt und mit jedem verschachtelten Objekt voll (Haus samt Vermieter, Konten,
# Mieter samt Kontaktdaten): 100 Aufgaben sind rund 290.000 Zeichen. Hermes lagert alles ueber 50.000 Zeichen
# in eine Datei aus, der Agent braucht dann mehrere Runden, um sie zu lesen (gemessen 15.12.2026: 7 bis 11
# Runden je Frage). Verdichtet: kompaktes JSON, Zeitstempel als Berliner Zeit und, ab VERDICHTEN_AB, kurze
# Texte und schlanke Unterobjekte. Bei jedem Fehler geht die Originalantwort durch.

def _berlin(sekunden: int) -> str:
    """Zeitstempel als Berliner Ortszeit (Sommerzeit nach EU-Regel, ohne tzdata im Container)."""
    import datetime as _dt
    utc = _dt.datetime.fromtimestamp(sekunden, _dt.timezone.utc)

    def letzter_sonntag(jahr, monat):
        tag = _dt.datetime(jahr, monat, 31, 1, tzinfo=_dt.timezone.utc)
        return tag - _dt.timedelta(days=(tag.weekday() + 1) % 7)
    sommer = letzter_sonntag(utc.year, 3) <= utc < letzter_sonntag(utc.year, 10)
    versatz = 2 if sommer else 1
    ort = utc + _dt.timedelta(hours=versatz)
    return ort.strftime("%Y-%m-%dT%H:%M") + f"+0{versatz}:00"


def _zeitstempel(o):
    return (isinstance(o, dict) and set(o) == {"_seconds", "_nanoseconds"}
            and isinstance(o["_seconds"], (int, float)))


def _lesbar(o):
    if _zeitstempel(o):
        return _berlin(int(o["_seconds"]))
    if isinstance(o, dict):
        return {k: _lesbar(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_lesbar(v) for v in o]
    return o


def _schlank(o, tiefe=0):
    """Unterobjekt auf Kennung und Namen reduzieren."""
    if isinstance(o, list):
        return [_schlank(v, tiefe) for v in o]
    if not isinstance(o, dict):
        return o
    aus = {}
    for k, v in o.items():
        if isinstance(v, dict) and tiefe < 1:
            v = _schlank(v, tiefe + 1)
            if v:
                aus[k] = v
        elif not isinstance(v, (dict, list)) and (k in BEHALTEN or k.lower().endswith("name")):
            aus[k] = v
    return aus


def _kurz(text: str) -> str:
    return text if len(text) <= TEXT_MAX else text[:TEXT_MAX].rstrip() + " [...]"


def _eintrag_schlank(e: dict) -> dict:
    aus = {}
    for k, v in e.items():
        if k in AUSLASSEN:
            continue
        if isinstance(v, str):
            aus[k] = _kurz(v)
        elif isinstance(v, (dict, list)) and v and not isinstance(v, str):
            nur_werte = isinstance(v, list) and all(not isinstance(x, (dict, list)) for x in v)
            aus[k] = v if nur_werte else _schlank(v)
        else:
            aus[k] = v
    return aus


def _listen_schlank(o, tiefe=0) -> bool:
    """Verdichtet Eintraege in Listen unter dem Schluessel data (Nahaus: data oder data.data)."""
    if not isinstance(o, dict) or tiefe > 2:
        return False
    liste = o.get("data")
    if isinstance(liste, list) and liste and all(isinstance(e, dict) for e in liste):
        o["data"] = [_eintrag_schlank(e) for e in liste]
        return True
    return _listen_schlank(liste, tiefe + 1)


def verdichten(antwort: dict, voll: bool = False) -> dict:
    try:
        inhalt = (antwort.get("result") or {}).get("content")
        if not isinstance(inhalt, list):
            return antwort
        neu = []
        for teil in inhalt:
            text = teil.get("text") if isinstance(teil, dict) and teil.get("type") == "text" else None
            daten = None
            if isinstance(text, str) and text.lstrip()[:1] in ("{", "["):
                try:
                    daten = json.loads(text)
                except ValueError:
                    daten = None
            if daten is None:
                neu.append(teil)
                continue
            daten = _lesbar(daten)
            if not voll and len(text) > VERDICHTEN_AB and _listen_schlank(daten):
                daten = {"hinweis": HINWEIS_VERDICHTET, **daten} if isinstance(daten, dict) else daten
            neu.append({**teil, "text": json.dumps(daten, ensure_ascii=False, separators=(",", ":"))})
        return {**antwort, "result": {**antwort["result"], "content": neu}}
    except Exception:  # noqa: BLE001  lieber unverdichtet als gar nicht
        return antwort


def voll_abtrennen(argumente: dict) -> tuple[dict, bool]:
    """query.voll ist ein Schalter der Wache, Nahaus bekommt ihn nicht."""
    query = argumente.get("query")
    if not isinstance(query, dict) or "voll" not in query:
        return argumente, False
    voll = str(query["voll"]).lower() in ("true", "1", "ja", "yes")
    rest = {k: v for k, v in query.items() if k != "voll"}
    return {**argumente, "query": rest}, voll


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16


def beenden(_sig, _frame):
    """Bei SIGTERM nicht mitten in einer Token-Erneuerung sterben (der neue Token waere sonst verloren)."""
    NAHAUS._anmeldung.acquire(timeout=40)
    sys.exit(0)


def main():
    if not zugaenge():
        print("NAHAUS_ZUGAENGE fehlt oder Schluessel zu kurz.", file=sys.stderr)
    for ordner in ("offen", "entscheidungen", "erledigt"):
        try:
            (FREIGABEN / ordner).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    signal.signal(signal.SIGTERM, beenden)
    threading.Thread(target=freigaben_schleife, daemon=True).start()
    port = int(os.environ.get("NAHAUS_PORT", "8091"))
    srv = Server(("0.0.0.0", port), Wache)
    print(json.dumps({"start": f"Nahaus-Wache auf Port {port}", "agenten": sorted(zugaenge()),
                      "freigabe": {a: m for a, m in sorted(schreibrechte().items()) if a in zugaenge()},
                      "direkt": {a: m for a, m in sorted(direktrechte().items()) if a in zugaenge()},
                      "angemeldet": bool(NAHAUS._refresh)}), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
