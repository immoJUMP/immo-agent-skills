#!/usr/bin/env python3
"""Google-Wache: der einzige Weg der Agenten zu Google Drive und Google Kalender.

Haelt einen eigenen Google-Refresh-Token (nur drive.readonly und calendar.events, getrennt vom Gmail-Token der
Postfach-Wache). Kein Agent bekommt ihn. Die Agenten sprechen die Wache mit ihrem Zugangsschluessel an und bekommen
nur feste Aktionen:

  drive-lesen           GET /drive/ordner           freigegebene Ordner (DRIVE_ORDNER) mit Namen
                        GET /drive/liste?ordner=ID  Inhalt eines freigegebenen Ordners oder Unterordners
                        GET /drive/suchen?q=TEXT    Volltextsuche, nur in freigegebenen Ordnern samt Unterordnern
                        GET /drive/datei?id=ID      Metadaten und Text: Google-Dokumente und -Praesentationen als Text,
                                                    Tabellen als CSV, Textdateien direkt, PDF als Bytes (Base64)
  kalender-lesen        GET /kalender/termine?von=&bis=&q=   Termine des Kalenders KALENDER_ID
  kalender-vorschlagen  POST /kalender/vorschlag    legt einen Termin NICHT an, sondern eine Freigabekarte im
                                                    Leitstand (Pruefsumme). Erst wenn der Inhaber zustimmt, legt die
                                                    Wache den Termin genau einmal an (feste Termin-ID aus der Karte).
                        GET /kalender/freigaben[?id=K-...]   Stand der eigenen Freigaben

Drive: Ist DRIVE_ORDNER leer, ist Drive ganz gesperrt. Eine Datei ist lesbar, wenn einer ihrer Elternordner
(ueber beliebig viele Ebenen) in DRIVE_ORDNER steht. Verknuepfungen (Shortcuts) liest die Wache nie, sie koennten
aus dem freigegebenen Bereich hinauszeigen. Kein Schreiben, Teilen oder Loeschen: diese Wege gibt es nicht.
Kalender: kein Loeschen, kein Aendern, keine Freigaben, keine Serien, keine Videokonferenz.

Welche Aktion ein Agent darf, steht in GOOGLE_RECHTE (vom Doktor aus agent.yaml und rechte.yaml). Jeder Aufruf
landet im Protokoll mit festem Aktionsnamen, Status und Grundcode, nie mit Inhalten, Suchbegriffen oder Dateinamen.

Umgebung:
  GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REFRESH_TOKEN   Anmeldung (nur hier)
  GOOGLE_ZUGAENGE     "vera:<schluessel>,..."   je Agent ein Schluessel (mind. 24 Zeichen)
  GOOGLE_RECHTE       "vera:drive-lesen|kalender-lesen|kalender-vorschlagen,..."
  DRIVE_ORDNER        Ordner-IDs mit Komma (Standard: keine, Drive gesperrt)
  KALENDER_ID         Standard primary
  KALENDER_ZEITZONE   Standard Europe/Berlin
  KALENDER_MAX_GAESTE Standard 20
  GOOGLE_FREIGABEN    Ordner mit offen/, entscheidungen/, erledigt/ (Standard /freigaben)
  GOOGLE_PORT         Standard 8092
  DRIVE_API_BASIS, KALENDER_API_BASIS, GOOGLE_TOKEN_URL   nur fuer Tests
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

DRIVE = os.environ.get("DRIVE_API_BASIS", "https://www.googleapis.com/drive/v3").rstrip("/")
KALENDER = os.environ.get("KALENDER_API_BASIS", "https://www.googleapis.com/calendar/v3").rstrip("/")
TOKEN_URL = os.environ.get("GOOGLE_TOKEN_URL", "https://oauth2.googleapis.com/token")
FREIGABEN = Path(os.environ.get("GOOGLE_FREIGABEN", "/freigaben"))
ZONE = os.environ.get("KALENDER_ZEITZONE", "Europe/Berlin")
MAX_GAESTE = int(os.environ.get("KALENDER_MAX_GAESTE", "20"))
MAX_ANFRAGE = 64 * 1024
MAX_DATEI = 20 * 1024 * 1024        # groessere Dateien liefert die Wache nicht aus
MAX_TEXT = 300_000                  # Zeichen je Textausgabe
MAX_ORDNER = 1000                   # Unterordner, die die Suche hoechstens einbezieht
MAX_TIEFE = 30                      # Ebenen beim Pruefen der Elternordner
MAX_OFFEN_JE_AGENT = 20
FREIGABE_GUELTIG = 7 * 86400
CACHE_SEK = 300
TAKT = float(os.environ.get("GOOGLE_TAKT", "5"))
ID = re.compile(r"^[A-Za-z0-9_-]{5,200}$")
FREIGABE_ID = re.compile(r"^K-[0-9a-f]{10}$")
ADRESSE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
ORDNER_TYP = "application/vnd.google-apps.folder"
VERKNUEPFUNG = "application/vnd.google-apps.shortcut"
EXPORT = {"application/vnd.google-apps.document": "text/plain",
          "application/vnd.google-apps.presentation": "text/plain",
          "application/vnd.google-apps.spreadsheet": "text/csv"}
TEXT_TYPEN = ("text/", "application/json", "application/xml")
AKTIONEN = {"drive-lesen", "kalender-lesen", "kalender-vorschlagen"}
FELDER_DATEI = "id,name,mimeType,parents,trashed,size,modifiedTime,driveId"


def _liste(name: str) -> dict:
    z = {}
    for teil in os.environ.get(name, "").split(","):
        if ":" in teil:
            k, v = teil.split(":", 1)
            z[k.strip()] = v.strip()
    return z


def zugaenge() -> dict:
    return {a: s for a, s in _liste("GOOGLE_ZUGAENGE").items() if len(s) >= 24}


def rechte(agent: str) -> set:
    return {x.strip() for x in _liste("GOOGLE_RECHTE").get(agent, "").split("|") if x.strip() in AKTIONEN}


def drive_wurzeln() -> list:
    return [x.strip() for x in os.environ.get("DRIVE_ORDNER", "").split(",") if ID.match(x.strip())]


def protokoll(agent: str, aktion: str, status: int, grund: str = "", ref: str = "") -> None:
    """Nur feste Werte: Agent, Aktion, Status, Grundcode, gepruefte ID. Nie Inhalte, Suchbegriffe oder Namen."""
    print(json.dumps({"zeit": time.strftime("%Y-%m-%d %H:%M:%S"), "agent": agent, "aktion": aktion,
                      "status": status, "grund": grund, "ref": ref}, ensure_ascii=False), flush=True)


class Abgelehnt(Exception):
    def __init__(self, status: int, grund: str, text: str):
        super().__init__(text)
        self.status, self.grund, self.text = status, grund, text


# ---------- Google ----------

class Google:
    def __init__(self):
        self._token, self._ablauf = None, 0.0
        self._sperre = threading.Lock()

    def token(self, erneuern=False) -> str:
        with self._sperre:
            if self._token and not erneuern and time.time() < self._ablauf - 60:
                return self._token
            daten = urllib.parse.urlencode({
                "client_id": os.environ["GOOGLE_CLIENT_ID"], "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
                "refresh_token": os.environ["GOOGLE_REFRESH_TOKEN"], "grant_type": "refresh_token"}).encode()
            req = urllib.request.Request(TOKEN_URL, data=daten, method="POST",
                                         headers={"Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(req, timeout=30) as r:
                antwort = json.loads(r.read(100_000))
            self._token = antwort["access_token"]
            self._ablauf = time.time() + int(antwort.get("expires_in", 3000))
            return self._token

    def roh(self, methode: str, url: str, koerper: bytes | None = None, max_bytes: int = MAX_DATEI):
        for versuch in range(2):
            req = urllib.request.Request(url, data=koerper, method=methode, headers={
                "Authorization": f"Bearer {self.token(erneuern=versuch > 0)}",
                **({"Content-Type": "application/json"} if koerper is not None else {})})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    daten = r.read(max_bytes + 1)
                    if len(daten) > max_bytes:
                        raise Abgelehnt(413, "zu-gross", "Die Datei ist zu gross fuer die Wache (hoechstens 20 MB).")
                    return r.status, daten
            except urllib.error.HTTPError as e:
                if e.code == 401 and versuch == 0:
                    continue
                return e.code, e.read(100_000)
        return 502, b"{}"

    def json(self, methode: str, basis: str, pfad: str, query: dict | None = None, koerper: dict | None = None,
             erlaubt=(200,)) -> tuple[int, dict]:
        url = f"{basis}/{pfad}" + ("?" + urllib.parse.urlencode(query, doseq=True) if query else "")
        s, d = self.roh(methode, url, json.dumps(koerper).encode() if koerper is not None else None, 5 * 1024 * 1024)
        if s not in erlaubt:
            if s == 404:
                raise Abgelehnt(404, "nicht-gefunden", "Nicht gefunden oder nicht freigegeben.")
            raise Abgelehnt(502, f"google-{s}", f"Google antwortet mit {s}.")
        try:
            return s, json.loads(d or b"{}")
        except ValueError:
            raise Abgelehnt(502, "google-json", "Antwort von Google nicht lesbar.")


GOOGLE = Google()


# ---------- Drive ----------

class Bereich:
    """Welche Ordner unter DRIVE_ORDNER liegen. Merkt sich gepruefte Ordner fuer CACHE_SEK Sekunden."""
    def __init__(self):
        self._sperre = threading.Lock()
        self._ok: dict = {}        # ordner-id -> (erlaubt, zeit)
        self._alle: tuple = ((), 0.0)

    def leeren(self):
        with self._sperre:
            self._ok, self._alle = {}, ((), 0.0)

    def meta(self, fid: str) -> dict:
        return GOOGLE.json("GET", DRIVE, f"files/{fid}", {"fields": FELDER_DATEI, "supportsAllDrives": "true"})[1]

    def ordner_erlaubt(self, oid: str, tiefe: int = 0) -> bool:
        wurzeln = drive_wurzeln()
        if oid in wurzeln:
            return True
        if tiefe > MAX_TIEFE:
            return False
        with self._sperre:
            treffer = self._ok.get(oid)
        if treffer and time.time() - treffer[1] < CACHE_SEK:
            return treffer[0]
        try:
            m = self.meta(oid)
        except Abgelehnt as e:
            if e.status == 404:
                erg = False
            else:
                raise
        else:
            erg = not m.get("trashed") and any(self.ordner_erlaubt(p, tiefe + 1) for p in (m.get("parents") or [])[:5])
        with self._sperre:
            self._ok[oid] = (erg, time.time())
        return erg

    def datei_erlaubt(self, m: dict) -> bool:
        if m.get("trashed"):
            return False
        if m.get("id") in drive_wurzeln():
            return True
        return any(self.ordner_erlaubt(p) for p in (m.get("parents") or [])[:5])

    def alle_ordner(self) -> list:
        """Freigegebene Ordner samt Unterordnern (fuer die Suche), hoechstens MAX_ORDNER."""
        with self._sperre:
            liste, zeit = self._alle
        wurzeln = drive_wurzeln()
        if liste and time.time() - zeit < CACHE_SEK and set(wurzeln) <= set(liste):
            return list(liste)
        gesehen, warteschlange = list(wurzeln), list(wurzeln)
        while warteschlange and len(gesehen) < MAX_ORDNER:
            stapel, warteschlange = warteschlange[:30], warteschlange[30:]
            q = "(" + " or ".join(f"'{o}' in parents" for o in stapel) + f") and mimeType='{ORDNER_TYP}' and trashed=false"
            token = None
            while True:
                query = {"q": q, "fields": "nextPageToken,files(id)", "pageSize": "1000", "supportsAllDrives": "true",
                         "includeItemsFromAllDrives": "true", "corpora": "allDrives"}
                if token:
                    query["pageToken"] = token
                _s, d = GOOGLE.json("GET", DRIVE, "files", query)
                for f in d.get("files") or []:
                    if f.get("id") not in gesehen and ID.match(str(f.get("id"))):
                        gesehen.append(f["id"])
                        warteschlange.append(f["id"])
                token = d.get("nextPageToken")
                if not token or len(gesehen) >= MAX_ORDNER:
                    break
        gesehen = gesehen[:MAX_ORDNER]
        with self._sperre:
            self._alle = (tuple(gesehen), time.time())
        return gesehen


BEREICH = Bereich()


def _datei_kurz(f: dict) -> dict:
    return {"id": f.get("id"), "name": f.get("name"), "typ": f.get("mimeType"), "geaendert": f.get("modifiedTime"),
            "groesse": int(f["size"]) if str(f.get("size", "")).isdigit() else None,
            "ordner": f.get("mimeType") == ORDNER_TYP}


def drive_ordner() -> dict:
    erg = []
    for w in drive_wurzeln():
        try:
            m = BEREICH.meta(w)
            erg.append({"id": w, "name": m.get("name"), "typ": m.get("mimeType")})
        except Abgelehnt:
            erg.append({"id": w, "name": None, "fehler": "nicht lesbar"})
    return {"ordner": erg}


def drive_liste(oid: str, seite: str | None) -> dict:
    if not ID.match(oid):
        raise Abgelehnt(400, "id", "Ungueltige Ordner-ID.")
    if not BEREICH.ordner_erlaubt(oid):
        raise Abgelehnt(403, "ordner-gesperrt", "Dieser Ordner ist fuer die Agenten nicht freigegeben.")
    query = {"q": f"'{oid}' in parents and trashed=false", "pageSize": "200", "orderBy": "folder,name",
             "fields": "nextPageToken,files(id,name,mimeType,size,modifiedTime)", "supportsAllDrives": "true",
             "includeItemsFromAllDrives": "true", "corpora": "allDrives"}
    if seite:
        if not re.fullmatch(r"[A-Za-z0-9_.~-]{1,2000}", seite):
            raise Abgelehnt(400, "seite", "Ungueltiges Seitenzeichen.")
        query["pageToken"] = seite
    _s, d = GOOGLE.json("GET", DRIVE, "files", query)
    return {"ordner": oid, "dateien": [_datei_kurz(f) for f in d.get("files") or []],
            "weiter": d.get("nextPageToken")}


def drive_suchen(text: str) -> dict:
    text = text.strip()
    if not text or len(text) > 200 or re.search(r"[\x00-\x1f]", text):
        raise Abgelehnt(400, "suchtext", "Suchtext fehlt, ist zu lang oder enthaelt Steuerzeichen.")
    sicher = text.replace("\\", "\\\\").replace("'", "\\'")
    ordner = BEREICH.alle_ordner()
    treffer, ids = [], set()
    for i in range(0, len(ordner), 40):
        stapel = ordner[i:i + 40]
        q = (f"(fullText contains '{sicher}' or name contains '{sicher}') and trashed=false and ("
             + " or ".join(f"'{o}' in parents" for o in stapel) + ")")
        _s, d = GOOGLE.json("GET", DRIVE, "files", {
            "q": q, "pageSize": "50", "fields": "files(id,name,mimeType,size,modifiedTime,parents)",
            "supportsAllDrives": "true", "includeItemsFromAllDrives": "true", "corpora": "allDrives"})
        for f in d.get("files") or []:
            if f.get("id") not in ids and set(f.get("parents") or []) & set(ordner):
                ids.add(f["id"])
                treffer.append(_datei_kurz(f))
        if len(treffer) >= 50:
            break
    return {"treffer": treffer[:50], "ordner_durchsucht": len(ordner), "vollstaendig": len(ordner) < MAX_ORDNER}


def drive_datei(fid: str) -> dict:
    if not ID.match(fid):
        raise Abgelehnt(400, "id", "Ungueltige Datei-ID.")
    try:
        m = BEREICH.meta(fid)
    except Abgelehnt as e:
        if e.status == 404:
            raise Abgelehnt(403, "datei-gesperrt", "Diese Datei ist nicht freigegeben oder nicht vorhanden.")
        raise
    if not BEREICH.datei_erlaubt(m):
        raise Abgelehnt(403, "datei-gesperrt", "Diese Datei ist nicht freigegeben oder nicht vorhanden.")
    typ = str(m.get("mimeType") or "")
    if typ == VERKNUEPFUNG:
        raise Abgelehnt(403, "verknuepfung", "Verknuepfungen liest die Wache nicht. Oeffne die Datei im freigegebenen Ordner.")
    if typ == ORDNER_TYP:
        raise Abgelehnt(400, "ist-ordner", "Das ist ein Ordner. Nimm drive liste.")
    aus = {**_datei_kurz(m)}
    basis = f"{DRIVE}/files/{fid}"
    if typ in EXPORT:
        url = basis + "/export?" + urllib.parse.urlencode({"mimeType": EXPORT[typ]})
        art = "text"
    elif typ.startswith(TEXT_TYPEN) or typ == "application/pdf":
        if str(m.get("size", "0")).isdigit() and int(m.get("size", "0")) > MAX_DATEI:
            raise Abgelehnt(413, "zu-gross", "Die Datei ist zu gross fuer die Wache (hoechstens 20 MB).")
        url = basis + "?" + urllib.parse.urlencode({"alt": "media", "supportsAllDrives": "true"})
        art = "pdf" if typ == "application/pdf" else "text"
    else:
        aus["hinweis"] = "Dieses Format liest die Wache nicht als Text (nur Google-Dokumente, Tabellen, Praesentationen, PDF, Text)."
        return aus
    s, daten = GOOGLE.roh("GET", url)
    if s != 200:
        raise Abgelehnt(502, f"google-{s}", f"Google liefert die Datei nicht ({s}).")
    if art == "pdf":
        aus["pdf_base64"] = base64.b64encode(daten).decode("ascii")
    else:
        text = daten.decode("utf-8", errors="replace").lstrip("﻿")
        aus["vollstaendig"] = len(text) <= MAX_TEXT
        aus["text"] = text[:MAX_TEXT]
    return aus


# ---------- Kalender ----------

def _zeit(wert, feld: str) -> datetime:
    """ISO-Zeit mit oder ohne Versatz. Ohne Versatz gilt KALENDER_ZEITZONE."""
    if not isinstance(wert, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?(Z|[+-]\d{2}:\d{2})?", wert):
        raise Abgelehnt(400, f"{feld}-form", f"{feld} im Format JJJJ-MM-TTTHH:MM (optional mit Versatz wie +01:00).")
    try:
        t = datetime.fromisoformat(wert.replace("Z", "+00:00"))
    except ValueError:
        raise Abgelehnt(400, f"{feld}-form", f"{feld} ist kein gueltiges Datum.")
    return t if t.tzinfo else t.replace(tzinfo=ZoneInfo(ZONE))


def _rfc3339(wert: str) -> str:
    """Google verlangt RFC 3339 mit Sekunden und Versatz (2026-12-18T09:30:00+01:00), sonst 400."""
    return _zeit(wert, "zeit").isoformat(timespec="seconds")


def kalender_termine(von: str | None, bis: str | None, q: str | None) -> dict:
    jetzt = datetime.now(timezone.utc)
    t_von = _zeit(von, "von") if von else jetzt - timedelta(days=1)
    t_bis = _zeit(bis, "bis") if bis else t_von + timedelta(days=14)
    if t_bis <= t_von or t_bis - t_von > timedelta(days=366):
        raise Abgelehnt(400, "zeitraum", "Zeitraum ungueltig (bis nach von, hoechstens ein Jahr).")
    query = {"timeMin": t_von.isoformat(), "timeMax": t_bis.isoformat(), "singleEvents": "true",
             "orderBy": "startTime", "maxResults": "250", "timeZone": ZONE}
    if q:
        if len(q) > 200 or re.search(r"[\x00-\x1f]", q):
            raise Abgelehnt(400, "suchtext", "Suchtext zu lang oder mit Steuerzeichen.")
        query["q"] = q
    kal = urllib.parse.quote(os.environ.get("KALENDER_ID", "primary"), safe="")
    _s, d = GOOGLE.json("GET", KALENDER, f"calendars/{kal}/events", query)
    termine = []
    for e in d.get("items") or []:
        if e.get("status") == "cancelled":
            continue
        termine.append({
            "id": e.get("id"), "titel": e.get("summary", ""), "beginn": (e.get("start") or {}).get("dateTime") or (e.get("start") or {}).get("date"),
            "ende": (e.get("end") or {}).get("dateTime") or (e.get("end") or {}).get("date"),
            "ganztaegig": "date" in (e.get("start") or {}), "ort": e.get("location", ""),
            "beschreibung": str(e.get("description", ""))[:4000],
            "organisator": (e.get("organizer") or {}).get("email", ""),
            "gaeste": [{"adresse": a.get("email", ""), "antwort": a.get("responseStatus", "")}
                       for a in (e.get("attendees") or [])[:50]]})
    return {"zeitraum": [t_von.isoformat(), t_bis.isoformat()], "termine": termine, "mehr": bool(d.get("nextPageToken"))}


VORSCHLAG_FELDER = {"titel", "beginn", "ende", "ort", "beschreibung", "gaeste"}


def vorschlag_pruefen(daten: dict, jetzt: datetime | None = None) -> dict:
    """Prueft und normalisiert einen Terminvorschlag. Wirft Abgelehnt."""
    jetzt = jetzt or datetime.now(timezone.utc)
    fremd = sorted(set(daten) - VORSCHLAG_FELDER)
    if fremd:
        raise Abgelehnt(403, "vorschlag-feld", f"Nicht erlaubte Felder: {', '.join(fremd)[:200]}. Erlaubt: "
                                               + ", ".join(sorted(VORSCHLAG_FELDER)) + ".")
    titel = daten.get("titel")
    if not isinstance(titel, str) or not titel.strip() or len(titel) > 200 or re.search(r"[\r\n]", titel):
        raise Abgelehnt(400, "titel", "Titel fehlt oder ist ungueltig (eine Zeile, hoechstens 200 Zeichen).")
    beginn, ende = _zeit(daten.get("beginn"), "beginn"), _zeit(daten.get("ende"), "ende")
    if ende <= beginn or ende - beginn > timedelta(days=14):
        raise Abgelehnt(400, "dauer", "Ende muss nach dem Beginn liegen, hoechstens 14 Tage.")
    if beginn < jetzt - timedelta(minutes=5) or beginn > jetzt + timedelta(days=400):
        raise Abgelehnt(400, "beginn-zeit", "Beginn liegt in der Vergangenheit oder mehr als 400 Tage voraus.")
    ort, text = daten.get("ort", ""), daten.get("beschreibung", "")
    if not isinstance(ort, str) or len(ort) > 300 or re.search(r"[\r\n]", ort):
        raise Abgelehnt(400, "ort", "Ort ungueltig (eine Zeile, hoechstens 300 Zeichen).")
    if not isinstance(text, str) or len(text) > 4000:
        raise Abgelehnt(400, "beschreibung", "Beschreibung hoechstens 4000 Zeichen.")
    gaeste = daten.get("gaeste", [])
    if not isinstance(gaeste, list) or len(gaeste) > MAX_GAESTE \
            or not all(isinstance(g, str) and ADRESSE.match(g.strip()) for g in gaeste):
        raise Abgelehnt(400, "gaeste", f"Gaeste als Liste gueltiger Adressen, hoechstens {MAX_GAESTE}.")
    gaeste = sorted({g.strip().lower() for g in gaeste})
    return {"titel": titel.strip(), "beginn": daten["beginn"], "ende": daten["ende"], "zeitzone": ZONE,
            "ort": ort.strip(), "beschreibung": text, "gaeste": gaeste}


def pruefsumme(agent: str, termin: dict) -> str:
    return hashlib.sha256(json.dumps([agent, "kalender-termin-anlegen", termin], sort_keys=True, ensure_ascii=False)
                          .encode()).hexdigest()


def termin_id(fid: str, summe: str) -> str:
    """Feste Termin-ID je Karte (Google erlaubt a-v und 0-9): ein zweites Anlegen ergibt 409 statt eines Doppels."""
    return "frg" + fid[2:] + summe[:24]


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


class Freigaben:
    def __init__(self):
        self._sperre = threading.Lock()

    def vorlegen(self, agent: str, termin: dict) -> tuple[str, str, bool]:
        summe = pruefsumme(agent, termin)
        with self._sperre:
            eigene = 0
            for f in (FREIGABEN / "offen").glob("K-*.json"):
                d = _json_lesen(f) or {}
                if d.get("agent") == agent:
                    eigene += 1
                    if d.get("pruefsumme") == summe:
                        return str(d["id"]), summe, False
            if eigene >= MAX_OFFEN_JE_AGENT:
                raise Abgelehnt(429, "zu-viele-offen", f"Schon {eigene} Terminvorschlaege offen. Erst entscheidet der Inhaber.")
            fid = "K-" + secrets.token_hex(5)
            _json_schreiben(FREIGABEN / "offen" / f"{fid}.json", {
                "id": fid, "agent": agent, "werkzeug": "kalender-termin-anlegen", "argumente": termin,
                "pruefsumme": summe, "zeit": time.time()})
            return fid, summe, True

    def status(self, agent: str, fid: str | None) -> list:
        liste = []
        for ordner in ("offen", "erledigt"):
            for f in (FREIGABEN / ordner).glob("K-*.json"):
                if fid and f.stem != fid:
                    continue
                d = _json_lesen(f) or {}
                if d.get("agent") != agent:
                    continue
                liste.append({"id": d.get("id"), "titel": (d.get("argumente") or {}).get("titel"),
                              "stand": "wartet" if ordner == "offen" else d.get("stand"),
                              "zeit": d.get("erledigt_zeit") or d.get("zeit"), "ergebnis": d.get("ergebnis", "")})
        return sorted(liste, key=lambda x: x.get("zeit") or 0, reverse=True)[:20]

    def abarbeiten(self) -> None:
        for f in sorted((FREIGABEN / "entscheidungen").glob("K-*.json")):
            if not FREIGABE_ID.match(f.stem):
                f.unlink(missing_ok=True)
                continue
            e = _json_lesen(f) or {}
            offen_pfad = FREIGABEN / "offen" / f"{f.stem}.json"
            o = _json_lesen(offen_pfad)
            if not o or (FREIGABEN / "erledigt" / f"{f.stem}.json").exists():
                f.unlink(missing_ok=True)
                continue
            erledigt = FREIGABEN / "erledigt" / f"{o['id']}.json"
            basis = {k: o.get(k) for k in ("id", "agent", "werkzeug", "argumente", "pruefsumme", "zeit")}
            # Erst als "in Arbeit" ablegen, dann ausfuehren: stirbt die Wache dazwischen, fuehrt sie die Karte nie
            # ein zweites Mal aus (die feste Termin-ID verhindert ausserdem ein Doppel bei Google).
            _json_schreiben(erledigt, {**basis, "stand": "in-arbeit", "ergebnis": "", "erledigt_zeit": time.time(),
                                       "von": str(e.get("von", ""))[:80]})
            offen_pfad.unlink(missing_ok=True)
            f.unlink(missing_ok=True)
            stand, ergebnis = self._entscheiden(o, e)
            _json_schreiben(erledigt, {**basis, "stand": stand, "ergebnis": ergebnis[:2000], "erledigt_zeit": time.time(),
                                       "von": str(e.get("von", ""))[:80]})
        grenze = time.time() - FREIGABE_GUELTIG
        for f in (FREIGABEN / "offen").glob("K-*.json"):
            o = _json_lesen(f)
            if o and float(o.get("zeit") or 0) < grenze:
                _json_schreiben(FREIGABEN / "erledigt" / f.name, {
                    **{k: o.get(k) for k in ("id", "agent", "werkzeug", "argumente", "pruefsumme", "zeit")},
                    "stand": "verfallen", "ergebnis": "Nach 7 Tagen ohne Entscheidung verfallen.", "erledigt_zeit": time.time()})
                f.unlink(missing_ok=True)
        for f in (FREIGABEN / "erledigt").glob("K-*.json"):
            try:
                if f.stat().st_mtime < time.time() - 30 * 86400:
                    f.unlink()
            except OSError:
                pass

    @staticmethod
    def _entscheiden(o: dict, e: dict) -> tuple[str, str]:
        agent, termin = str(o.get("agent")), o.get("argumente") or {}
        fid = str(o.get("id"))
        if not hmac.compare_digest(str(e.get("pruefsumme", "")), str(o.get("pruefsumme", ""))) \
                or pruefsumme(agent, termin) != o.get("pruefsumme"):
            protokoll(agent, "termin-freigabe", 409, "pruefsumme", fid)
            return "abgelehnt", "Pruefsumme passt nicht, nichts angelegt."
        if e.get("entscheidung") != "ja":
            protokoll(agent, "termin-freigabe", 403, "abgelehnt", fid)
            return "abgelehnt", "Der Inhaber hat abgelehnt, kein Termin angelegt."
        if "kalender-vorschlagen" not in rechte(agent):
            protokoll(agent, "termin-freigabe", 403, "recht-entzogen", fid)
            return "abgelehnt", "Das Recht ist inzwischen entzogen, nichts angelegt."
        try:
            neu = vorschlag_pruefen({k: termin.get(k) for k in VORSCHLAG_FELDER if k in termin})
        except Abgelehnt as x:
            protokoll(agent, "termin-freigabe", 409, x.grund, fid)
            return "verfallen", f"Nicht angelegt: {x.text}"
        koerper = {"id": termin_id(fid, str(o["pruefsumme"])), "summary": neu["titel"],
                   "start": {"dateTime": _rfc3339(neu["beginn"]), "timeZone": ZONE},
                   "end": {"dateTime": _rfc3339(neu["ende"]), "timeZone": ZONE},
                   "guestsCanInviteOthers": False, "guestsCanModify": False}
        if neu["ort"]:
            koerper["location"] = neu["ort"]
        if neu["beschreibung"]:
            koerper["description"] = neu["beschreibung"]
        if neu["gaeste"]:
            koerper["attendees"] = [{"email": g} for g in neu["gaeste"]]
        kal = urllib.parse.quote(os.environ.get("KALENDER_ID", "primary"), safe="")
        try:
            s, d = GOOGLE.json("POST", KALENDER, f"calendars/{kal}/events",
                               {"sendUpdates": "all" if neu["gaeste"] else "none"}, koerper, erlaubt=(200, 409))
        except Abgelehnt as x:
            protokoll(agent, "termin-anlegen", 502, x.grund, fid)
            return "fehler", f"Nicht angelegt: {x.text}"
        except Exception as x:  # noqa: BLE001
            protokoll(agent, "termin-anlegen", 502, type(x).__name__, fid)
            return "fehler", f"Google nicht erreichbar ({type(x).__name__}), nicht angelegt."
        if s == 409:
            protokoll(agent, "termin-anlegen", 409, "schon-angelegt", fid)
            return "ausgefuehrt", "Der Termin war schon angelegt (kein Doppel)."
        protokoll(agent, "termin-anlegen", 200, "", fid)
        return "ausgefuehrt", ("Termin angelegt" + (f", Einladung an {len(neu['gaeste'])} Gaeste verschickt." if neu["gaeste"] else ".")
                               + f" Termin-ID {str(d.get('id', ''))[:80]}")

    def offen_anzahl(self) -> int:
        return len(list((FREIGABEN / "offen").glob("K-*.json")))


FREIGABE = Freigaben()


def freigaben_schleife() -> None:
    while True:
        try:
            FREIGABE.abarbeiten()
        except Exception as e:  # noqa: BLE001  Die Schleife darf nie sterben.
            protokoll("-", "freigaben-schleife", 500, type(e).__name__)
        time.sleep(TAKT)


# ---------- HTTP ----------

WEGE = {  # (Methode, Pfad) -> (Aktion im Protokoll, noetiges Recht)
    ("GET", "/drive/ordner"): ("drive-ordner", "drive-lesen"),
    ("GET", "/drive/liste"): ("drive-liste", "drive-lesen"),
    ("GET", "/drive/suchen"): ("drive-suchen", "drive-lesen"),
    ("GET", "/drive/datei"): ("drive-datei", "drive-lesen"),
    ("GET", "/kalender/termine"): ("kalender-termine", "kalender-lesen"),
    ("POST", "/kalender/vorschlag"): ("kalender-vorschlag", "kalender-vorschlagen"),
    ("GET", "/kalender/freigaben"): ("kalender-freigaben", "kalender-vorschlagen"),
}
PARAMETER = {"/drive/liste": {"ordner", "seite"}, "/drive/suchen": {"q"}, "/drive/datei": {"id"},
             "/kalender/termine": {"von", "bis", "q"}, "/kalender/freigaben": {"id"}, "/drive/ordner": set(),
             "/kalender/vorschlag": set()}


class Wache(BaseHTTPRequestHandler):
    server_version = "google-wache"
    sys_version = ""
    timeout = 30

    def log_message(self, *args):
        pass

    def _senden(self, status: int, daten: dict):
        roh = json.dumps(daten, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(roh)))
        self.end_headers()
        self.wfile.write(roh)

    def _ablehnen(self, agent: str, aktion: str, e: Abgelehnt):
        protokoll(agent, aktion, e.status, e.grund)
        self._senden(e.status, {"fehler": e.text, "grund": e.grund, "quelle": "googleWache"})

    def _agent(self) -> str | None:
        kopf = self.headers.get("Authorization", "")
        if not kopf.startswith("Bearer "):
            return None
        geschickt = kopf[7:].strip().encode()
        for agent, schluessel in zugaenge().items():
            if hmac.compare_digest(geschickt, schluessel.encode()):
                return agent
        return None

    def _bearbeiten(self):
        teil = urllib.parse.urlsplit(self.path)
        if teil.path == "/gesund" and self.command == "GET":
            return self._senden(200, {"status": "ok", "drive_ordner": len(drive_wurzeln()),
                                      "angemeldet": bool(os.environ.get("GOOGLE_REFRESH_TOKEN")),
                                      "freigaben_offen": FREIGABE.offen_anzahl()})
        agent = self._agent()
        if not agent:
            return self._ablehnen("-", "anmeldung", Abgelehnt(401, "schluessel", "Unbekannter oder fehlender Zugangsschluessel."))
        weg = WEGE.get((self.command, teil.path))
        if not weg:
            return self._ablehnen(agent, "verboten", Abgelehnt(
                403, "nicht-erlaubt", "Die Google-Wache kennt diesen Weg nicht. Drive nur lesen, Kalender lesen und "
                                      "Termine nur als Vorschlag fuer den Inhaber. Nie schreiben, teilen oder loeschen."))
        aktion, recht = weg
        if recht not in rechte(agent):
            return self._ablehnen(agent, aktion, Abgelehnt(403, "kein-recht", f"Dir ist {recht} nicht freigegeben."))
        try:
            params = urllib.parse.parse_qsl(teil.query, keep_blank_values=True, strict_parsing=bool(teil.query))
        except ValueError:
            return self._ablehnen(agent, aktion, Abgelehnt(400, "query", "Ungueltige Abfrage."))
        p = {}
        for k_, v_ in params:
            if k_ not in PARAMETER[teil.path] or k_ in p:
                return self._ablehnen(agent, aktion, Abgelehnt(403, "query", f"Parameter {k_[:40]} ist nicht erlaubt."))
            p[k_] = v_
        ref = ""
        try:
            if aktion.startswith("drive") and not drive_wurzeln():
                raise Abgelehnt(403, "drive-gesperrt", "Drive ist gesperrt: der Eigentuemer hat noch keinen Ordner freigegeben.")
            if aktion == "drive-ordner":
                antwort = drive_ordner()
            elif aktion == "drive-liste":
                ref = p.get("ordner", "")
                antwort = drive_liste(ref, p.get("seite"))
            elif aktion == "drive-suchen":
                antwort = drive_suchen(p.get("q", ""))
            elif aktion == "drive-datei":
                ref = p.get("id", "")
                antwort = drive_datei(ref)
            elif aktion == "kalender-termine":
                antwort = kalender_termine(p.get("von"), p.get("bis"), p.get("q"))
            elif aktion == "kalender-freigaben":
                fid = p.get("id")
                if fid and not FREIGABE_ID.match(fid):
                    raise Abgelehnt(400, "id", "Ungueltige Freigabe-ID.")
                antwort = {"freigaben": FREIGABE.status(agent, fid)}
            else:  # kalender-vorschlag
                try:
                    laenge = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    laenge = -1
                if laenge <= 0 or laenge > MAX_ANFRAGE:
                    raise Abgelehnt(400, "laenge", "Anfrage fehlt oder ist zu gross.")
                try:
                    daten = json.loads(self.rfile.read(laenge))
                except (ValueError, UnicodeDecodeError):
                    raise Abgelehnt(400, "json", "Kein gueltiges JSON.")
                if not isinstance(daten, dict):
                    raise Abgelehnt(400, "json", "JSON-Objekt erwartet.")
                termin = vorschlag_pruefen(daten)
                fid, summe, neu = FREIGABE.vorlegen(agent, termin)
                ref = fid
                antwort = {"freigabe": fid, "pruefsumme": summe, "neu": neu, "angelegt": False,
                           "hinweis": "Noch nichts im Kalender. Der Inhaber entscheidet im Leitstand (Reiter Kalender). "
                                      "Stand mit kalender freigaben pruefen."}
        except Abgelehnt as e:
            return self._ablehnen(agent, aktion, e)
        except KeyError:
            return self._ablehnen(agent, aktion, Abgelehnt(503, "nicht-angemeldet", "Die Google-Anmeldung fehlt noch (Fall fuer den Doktor)."))
        except Exception as e:  # noqa: BLE001
            return self._ablehnen(agent, aktion, Abgelehnt(502, "google-nicht-erreichbar",
                                                           f"Google nicht erreichbar oder Anmeldung ungueltig: {type(e).__name__}"))
        protokoll(agent, aktion, 200, "", ref if ID.match(ref or "x") or FREIGABE_ID.match(ref or "x") else "")
        self._senden(200, antwort)

    def do_GET(self):
        self._bearbeiten()

    def do_POST(self):
        self._bearbeiten()

    def do_PUT(self):
        protokoll("-", "methode", 405, "methode")
        self._senden(405, {"fehler": "Methode nicht erlaubt.", "quelle": "googleWache"})

    do_DELETE = do_PATCH = do_PUT


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16


def main():
    for ordner in ("offen", "entscheidungen", "erledigt"):
        try:
            (FREIGABEN / ordner).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    port = int(os.environ.get("GOOGLE_PORT", "8092"))
    srv = Server(("0.0.0.0", port), Wache)
    threading.Thread(target=freigaben_schleife, daemon=True).start()
    print(json.dumps({"start": f"Google-Wache auf Port {port}", "agenten": sorted(zugaenge()),
                      "drive_ordner": len(drive_wurzeln()), "angemeldet": bool(os.environ.get("GOOGLE_REFRESH_TOKEN"))}),
          flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
