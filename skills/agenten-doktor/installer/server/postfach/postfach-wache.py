#!/usr/bin/env python3
"""Postfach-Wache: der einzige Weg der Agenten zu Gmail.

Haelt den Google-Refresh-Token (kein Agent bekommt ihn) und laesst nur feste Aktionen durch:

  lesen      GET  messages, messages/{id}, messages/{id}/attachments/{aid}, labels, drafts, drafts/{id}, profile
  entwerfen  POST drafts      Die Wache zerlegt den Entwurf und baut ihn selbst neu: genau ein Empfaenger,
                              Betreff, reiner Text. Kein Cc, Bcc, Reply-To, HTML oder Anhang.
                              Empfaenger nur, wenn er sicher ist:
                                - Antwort im Thread: Empfaenger ist der Absender (From, nie Reply-To) einer
                                  fremden Nachricht im Thread, und Google hat deren DMARC mit pass bewertet.
                                - Neue Mail: Empfaenger steht in POSTFACH_EMPFAENGER (feste Liste).
                              Jeder Entwurf wird als Karte mit Pruefsumme fuer den Leitstand abgelegt.
  ordnen     POST labels                  nur mit dem eigenen Praefix des Agenten (z. B. "Mila/")
             POST messages/{id}/modify    nur addLabelIds mit eigenen Labels

Senden darf kein Agent. Senden passiert nur, wenn der Inhaber die Entwurfskarte im Leitstand freigibt:
Der Leitstand legt die Entscheidung (mit Pruefsumme) in /karten/entscheidungen/ ab, die Wache liest den
Entwurf frisch aus Gmail, vergleicht Empfaenger, Betreff, Text und Thread mit der Karte und schickt ihn
nur bei voller Uebereinstimmung ab (drafts/send). Wurde der Entwurf in Gmail veraendert, sendet sie nicht.

Alles andere (messages/send, drafts/send durch Agenten, trash, delete, batchModify, settings, removeLabelIds,
Systemlabels) ergibt 403. Jeder Aufruf landet im Protokoll mit festem Aktionsnamen, nie mit Inhalten,
und zwar bevor die Antwort an den Agenten geht.

Umgebung:
  GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, GMAIL_REFRESH_TOKEN   Google-Anmeldung (nur hier)
  POSTFACH_ZUGAENGE        "mila:<schluessel>,vera:<schluessel>"   je Agent ein Schluessel
  POSTFACH_AGENT_PRAEFIXE  "mila:Mila/,vera:Vera/"  Label-Praefix je Agent (Standard: Name mit Grossbuchstaben)
  POSTFACH_EMPFAENGER      feste Adressen fuer neue Mails, mit Komma (Standard: keine)
  POSTFACH_NUR_LESEN       Zugaenge, die nur lesen duerfen, mit Komma (z. B. "ausloeser" fuer den Doktor)
  POSTFACH_OHNE_ENTWURF    Agenten, die keine Entwuerfe anlegen duerfen (nur lesen und eigene Labels), mit Komma
  POSTFACH_DMARC_PFLICHT   "ja" (Standard) oder "nein" (nur fuer Tests ohne Authentication-Results)
  POSTFACH_KARTEN          Ordner fuer die Entwurfskarten (Standard /karten), Entscheidungen in entscheidungen/
  POSTFACH_TAKT            Sekunden zwischen zwei Blicken auf neue Entscheidungen (Standard 5)
  POSTFACH_EINHEITEN_SEK   Google-Kontingent je Sekunde, das die Wache hoechstens nutzt (Standard 100; Google
                           erlaubt rund 250 je Nutzer und Sekunde, Agenten und Ausloeser teilen sich das Postfach)
  POSTFACH_WARTEN_BASIS    erste Wartezeit in Sekunden, wenn Google trotzdem drosselt (Standard 2, dann 4, 8)

Drosselung: Liest ein Agent viele Mails auf einmal oder laufen mehrere Auftraege gleichzeitig, meldet Google
403 "Quota exceeded" oder 429. Die Wache glaettet deshalb alle Aufrufe ueber einen Eimer mit festem Zufluss
(Kosten je Aufruf wie bei Google) und wiederholt einen gedrosselten Aufruf bis zu dreimal mit Wartezeit.
Andere 403 (fehlende Rechte) wiederholt sie nie.
  GMAIL_API_BASIS, GOOGLE_TOKEN_URL  nur fuer Tests
"""
from __future__ import annotations

import base64
import binascii
import email
import email.policy
import email.utils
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
from datetime import datetime
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

API = os.environ.get("GMAIL_API_BASIS", "https://gmail.googleapis.com/gmail/v1").rstrip("/")
TOKEN_URL = os.environ.get("GOOGLE_TOKEN_URL", "https://oauth2.googleapis.com/token")
KARTEN = Path(os.environ.get("POSTFACH_KARTEN", "/karten"))
DMARC_PFLICHT = os.environ.get("POSTFACH_DMARC_PFLICHT", "ja").strip().lower() != "nein"
MAX_ANFRAGE = 2 * 1024 * 1024          # Entwuerfe sind reiner Text, Anhaenge gibt es nicht
MAX_GOOGLE = 35 * 1024 * 1024          # Antworten von Google (Anhaenge beim Lesen)
MAX_TEXT = 20000
ENTSCHEIDUNGEN = KARTEN / "entscheidungen"
TAKT = float(os.environ.get("POSTFACH_TAKT", "5"))
GUELTIG_SEK = 7 * 86400                # aeltere Entwuerfe sendet die Wache nicht mehr
ID = r"[A-Za-z0-9_-]{1,200}"
ANHANG_ID = r"[A-Za-z0-9_-]{1,2000}"  # Gmail-Anhang-IDs sind oft 400 bis 800 Zeichen lang
ADRESSE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
EINHEITEN_SEK = float(os.environ.get("POSTFACH_EINHEITEN_SEK", "100"))
WARTEN_BASIS = float(os.environ.get("POSTFACH_WARTEN_BASIS", "2"))
WIEDERHOLUNGEN = 3
DROSSEL_MERKMALE = (b"rateLimitExceeded", b"userRateLimitExceeded", b"Quota exceeded", b"RESOURCE_EXHAUSTED")
ERLAUBTE_KOEPFE = {"to", "subject", "in-reply-to", "references", "mime-version", "content-type",
                   "content-transfer-encoding"}

# Aktion, Methode, Pfad, erlaubte Query-Parameter
ERLAUBT = [
    ("liste-lesen", "GET", re.compile(r"^messages$"), {"q", "maxResults", "pageToken", "labelIds"}),
    ("mail-lesen", "GET", re.compile(rf"^messages/{ID}$"), {"format", "metadataHeaders"}),
    ("anhang-lesen", "GET", re.compile(rf"^messages/{ID}/attachments/{ANHANG_ID}$"), set()),
    ("labels-lesen", "GET", re.compile(r"^labels$"), set()),
    ("entwuerfe-lesen", "GET", re.compile(r"^drafts$"), {"maxResults", "pageToken"}),
    ("entwurf-lesen", "GET", re.compile(rf"^drafts/{ID}$"), {"format"}),
    ("profil-lesen", "GET", re.compile(r"^profile$"), set()),
    ("entwurf-anlegen", "POST", re.compile(r"^drafts$"), set()),
    ("label-anlegen", "POST", re.compile(r"^labels$"), set()),
    ("label-setzen", "POST", re.compile(rf"^messages/{ID}/modify$"), set()),
]
FORMATE = {"full", "metadata", "minimal"}


def _liste(name: str) -> dict:
    z = {}
    for teil in os.environ.get(name, "").split(","):
        if ":" in teil:
            schluessel, wert = teil.split(":", 1)
            z[schluessel.strip()] = wert.strip()
    return z


def zugaenge() -> dict:
    return {a: s for a, s in _liste("POSTFACH_ZUGAENGE").items() if len(s) >= 24}


def nur_lesen() -> set:
    return {x.strip() for x in os.environ.get("POSTFACH_NUR_LESEN", "").split(",") if x.strip()}


def ohne_entwurf() -> set:
    return {x.strip() for x in os.environ.get("POSTFACH_OHNE_ENTWURF", "").split(",") if x.strip()}


def praefix(agent: str) -> str:
    return _liste("POSTFACH_AGENT_PRAEFIXE").get(agent) or (agent[:1].upper() + agent[1:] + "/")


def feste_empfaenger() -> set:
    return {x.strip().lower() for x in os.environ.get("POSTFACH_EMPFAENGER", "").split(",") if x.strip()}


def protokoll(agent: str, aktion: str, status: int, grund: str = "", ref: str = "") -> None:
    """Nur feste Werte: Agent, Aktion, Status, Grundcode, gepruefte ID. Nie Inhalte oder Pfade des Aufrufers."""
    print(json.dumps({"zeit": time.strftime("%Y-%m-%d %H:%M:%S"), "agent": agent, "aktion": aktion,
                      "status": status, "grund": grund, "ref": ref}, ensure_ascii=False), flush=True)


class Abgelehnt(Exception):
    def __init__(self, status: int, grund: str, text: str):
        super().__init__(text)
        self.status, self.grund, self.text = status, grund, text


def kosten(methode: str, pfad: str) -> int:
    """Kontingent-Einheiten je Aufruf nach Googles Tabelle (labels 1, Lesen 5, Entwurf 10, Senden 100)."""
    if pfad.startswith("labels"):
        return 1
    if pfad.endswith("/send"):
        return 100
    if methode == "POST" and pfad.startswith("drafts"):
        return 10
    return 5


def gedrosselt(status: int, roh: bytes) -> bool:
    return status == 429 or (status == 403 and any(m in roh for m in DROSSEL_MERKMALE))


class Eimer:
    """Eimer mit festem Zufluss: hoechstens EINHEITEN_SEK je Sekunde, kurze Spitzen bis zu einer Sekunde Vorrat."""
    def __init__(self, rate: float):
        self.rate = max(rate, 1.0)
        self.vorrat = self.rate
        self.zeit = time.monotonic()
        self._sperre = threading.Lock()

    def nehmen(self, einheiten: int) -> float:
        """Wartet, bis genug Kontingent da ist; gibt die Wartezeit zurueck."""
        einheiten = min(einheiten, self.rate)
        with self._sperre:
            jetzt = time.monotonic()
            self.vorrat = min(self.rate, self.vorrat + (jetzt - self.zeit) * self.rate)
            self.zeit = jetzt
            self.vorrat -= einheiten
            warten = -self.vorrat / self.rate if self.vorrat < 0 else 0.0
        if warten > 0:
            time.sleep(warten)
        return warten


EIMER = Eimer(EINHEITEN_SEK)


class Google:
    def __init__(self):
        self._token = None
        self._ablauf = 0.0
        self._sperre = threading.Lock()
        self._labels: dict = {}
        self._labels_zeit = 0.0

    def token(self, erneuern=False) -> str:
        with self._sperre:
            if self._token and not erneuern and time.time() < self._ablauf - 60:
                return self._token
            daten = urllib.parse.urlencode({
                "client_id": os.environ["GMAIL_CLIENT_ID"], "client_secret": os.environ["GMAIL_CLIENT_SECRET"],
                "refresh_token": os.environ["GMAIL_REFRESH_TOKEN"], "grant_type": "refresh_token"}).encode()
            req = urllib.request.Request(TOKEN_URL, data=daten, method="POST",
                                         headers={"Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(req, timeout=30) as r:
                antwort = json.loads(r.read(100_000))
            self._token = antwort["access_token"]
            self._ablauf = time.time() + int(antwort.get("expires_in", 3000))
            return self._token

    def aufruf(self, methode: str, pfad: str, query: str = "", koerper: bytes | None = None):
        """Ruft Google mit Glaettung auf und wiederholt nur bei Drosselung (Google hat den Aufruf dann nicht
        ausgefuehrt, darum auch fuer POST sicher)."""
        for wiederholung in range(WIEDERHOLUNGEN + 1):
            EIMER.nehmen(kosten(methode, pfad))
            status, roh = self._aufruf_einmal(methode, pfad, query, koerper)
            if not gedrosselt(status, roh) or wiederholung == WIEDERHOLUNGEN:
                if wiederholung:
                    protokoll("wache", "google-gedrosselt", status, "erfolgreich" if status < 400 else "aufgegeben",
                              str(wiederholung))
                return status, roh
            time.sleep(WARTEN_BASIS * (2 ** wiederholung))
        return status, roh

    def _aufruf_einmal(self, methode: str, pfad: str, query: str = "", koerper: bytes | None = None):
        url = f"{API}/users/me/{pfad}" + (f"?{query}" if query else "")
        for versuch in range(2):
            req = urllib.request.Request(url, data=koerper, method=methode, headers={
                "Authorization": f"Bearer {self.token(erneuern=versuch > 0)}", "Accept": "application/json",
                **({"Content-Type": "application/json"} if koerper is not None else {})})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    roh = r.read(MAX_GOOGLE + 1)
                    if len(roh) > MAX_GOOGLE:
                        return 502, b'{"error":{"message":"Antwort von Google zu gross"}}'
                    return r.status, roh
            except urllib.error.HTTPError as e:
                if e.code == 401 and versuch == 0:
                    continue
                return e.code, e.read(100_000)
        return 502, b'{"error":{"message":"keine Antwort"}}'

    def json(self, methode: str, pfad: str, query: str = "") -> dict:
        s, roh = self.aufruf(methode, pfad, query)
        if s != 200:
            raise Abgelehnt(502, "google-fehler", f"Google antwortet mit {s}.")
        return json.loads(roh)

    def eigene_labels(self, frisch=False) -> dict:
        """id -> name der Nutzer-Labels (Cache 60 s). Ein fehlgeschlagener Abruf leert den Cache."""
        if frisch or time.time() - self._labels_zeit > 60:
            s, roh = self.aufruf("GET", "labels")
            if s == 200:
                self._labels = {l["id"]: l.get("name", "") for l in json.loads(roh).get("labels", [])
                                if l.get("type") == "user"}
                self._labels_zeit = time.time()
            else:
                self._labels, self._labels_zeit = {}, 0.0
        return self._labels


GOOGLE = Google()


def _koepfe(nachricht: dict) -> dict:
    return {h.get("name", "").lower(): h.get("value", "") for h in (nachricht.get("payload") or {}).get("headers", [])}


def dmarc_bestanden(koepfe_roh: list) -> bool:
    """Authentication-Results von Google (mx.google.com) mit dmarc=pass."""
    for h in koepfe_roh:
        if h.get("name", "").lower() == "authentication-results":
            wert = h.get("value", "")
            if wert.strip().lower().startswith("mx.google.com") and re.search(r"\bdmarc=pass\b", wert, re.I):
                return True
    return False


def empfaenger_pruefen(an: str, thread_id: str | None, agent: str) -> dict:
    """Gibt Begruendung zurueck oder wirft Abgelehnt. Kein Reply-To, nur From fremder Nachrichten."""
    an_l = an.lower()
    if thread_id:
        if not re.fullmatch(ID, thread_id):
            raise Abgelehnt(400, "thread-id", "Ungueltige threadId.")
        thread = GOOGLE.json("GET", f"threads/{thread_id}",
                             "format=metadata&metadataHeaders=From&metadataHeaders=Authentication-Results")
        absender_ok, absender_ohne_dmarc = False, False
        for m in thread.get("messages") or []:
            if "SENT" in (m.get("labelIds") or []) or "DRAFT" in (m.get("labelIds") or []):
                continue
            koepfe_roh = (m.get("payload") or {}).get("headers", [])
            von = {a.lower() for _n, a in email.utils.getaddresses([_koepfe(m).get("from", "")]) if a}
            if an_l in von:
                if dmarc_bestanden(koepfe_roh) or not DMARC_PFLICHT:
                    absender_ok = True
                else:
                    absender_ohne_dmarc = True
        if absender_ok:
            return {"grund": "antwort-an-absender", "dmarc": "pass" if DMARC_PFLICHT else "nicht geprueft"}
        if absender_ohne_dmarc:
            raise Abgelehnt(403, "dmarc-fehlt", "Der Absender ist nicht per DMARC bestaetigt. Leg keine Antwort an, "
                                                "sondern eine Karte: ein Mensch prueft den Absender.")
        if an_l in feste_empfaenger():
            return {"grund": "feste-liste", "dmarc": "-"}
        raise Abgelehnt(403, "empfaenger-fremd", "Empfaenger ist nicht der Absender dieses Threads (Reply-To zaehlt nicht) "
                                                 "und steht nicht auf der festen Liste. Leg eine Karte fuer einen Menschen an.")
    if an_l in feste_empfaenger():
        return {"grund": "feste-liste", "dmarc": "-"}
    raise Abgelehnt(403, "empfaenger-fremd", "Neue Mails nur an Adressen der festen Liste. Leg eine Karte fuer einen Menschen an.")


def pruefsumme_bilden(an: str, betreff: str, text: str, thread: str) -> str:
    return hashlib.sha256(json.dumps({"an": an, "betreff": betreff, "text": text, "thread": thread},
                                     ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def entwurf_neu_bauen(daten: dict, agent: str) -> tuple[dict, dict]:
    """Zerlegt den Entwurf des Agenten und baut ihn aus festen Teilen neu. Gibt (Gmail-Koerper, Karte) zurueck."""
    if set(daten) - {"message"} or not isinstance(daten.get("message"), dict):
        raise Abgelehnt(403, "entwurf-form", "Nur ein Entwurf mit message ist erlaubt.")
    msg_in = daten["message"]
    if set(msg_in) - {"raw", "threadId"} or not isinstance(msg_in.get("raw"), str):
        raise Abgelehnt(403, "entwurf-form", "Entwurf nur mit raw und optional threadId.")
    thread_id = msg_in.get("threadId")
    if thread_id is not None and not isinstance(thread_id, str):
        raise Abgelehnt(400, "thread-id", "Ungueltige threadId.")
    try:
        roh = base64.urlsafe_b64decode(msg_in["raw"] + "=" * (-len(msg_in["raw"]) % 4))
    except (binascii.Error, ValueError):
        raise Abgelehnt(400, "entwurf-raw", "raw ist kein gueltiges Base64.")
    m = email.message_from_bytes(roh, policy=email.policy.default)
    fremd = sorted({k.lower() for k in m.keys()} - ERLAUBTE_KOEPFE)
    if fremd:
        raise Abgelehnt(403, "entwurf-kopf", f"Nicht erlaubte Kopfzeilen: {', '.join(fremd)}. "
                                             "Erlaubt sind nur Empfaenger, Betreff und Antwortbezug.")
    if m.is_multipart() or m.get_content_type() != "text/plain":
        raise Abgelehnt(403, "entwurf-text", "Nur reiner Text, kein HTML und keine Anhaenge.")
    an_roh = m.get_all("to") or []
    paare = email.utils.getaddresses([str(x) for x in an_roh])
    adressen = [a for _n, a in paare if a]
    if len(an_roh) != 1 or len(adressen) != 1 or not ADRESSE.match(adressen[0]):
        raise Abgelehnt(403, "entwurf-empfaenger", "Genau ein Empfaenger mit gueltiger Adresse.")
    an = adressen[0]
    betreff = str(m.get("subject") or "").strip()
    if not betreff or len(betreff) > 300 or re.search(r"[\r\n]", betreff):
        raise Abgelehnt(403, "entwurf-betreff", "Betreff fehlt oder ist ungueltig.")
    try:
        text = m.get_content()
    except (LookupError, ValueError):
        raise Abgelehnt(400, "entwurf-text", "Text nicht lesbar.")
    if not text.strip() or len(text) > MAX_TEXT:
        raise Abgelehnt(403, "entwurf-text", f"Text fehlt oder ist laenger als {MAX_TEXT} Zeichen.")
    begruendung = empfaenger_pruefen(an, thread_id, agent)

    neu = EmailMessage()
    neu["To"] = an
    neu["Subject"] = betreff
    for kopf in ("In-Reply-To", "References"):
        wert = str(m.get(kopf) or "").strip()
        if wert and len(wert) < 2000 and not re.search(r"[\r\n]", wert):
            neu[kopf] = wert
    neu.set_content(text)
    koerper = {"message": {"raw": base64.urlsafe_b64encode(neu.as_bytes()).decode("ascii")}}
    if thread_id:
        koerper["message"]["threadId"] = thread_id
    pruefsumme = pruefsumme_bilden(an, betreff, text, thread_id or "")
    karte = {"agent": agent, "an": an, "betreff": betreff, "text": text, "thread": thread_id or "",
             "pruefsumme": pruefsumme, "empfaenger_grund": begruendung["grund"], "dmarc": begruendung["dmarc"]}
    return koerper, karte


def karte_ablegen(karte: dict, entwurf_id: str) -> None:
    try:
        KARTEN.mkdir(parents=True, exist_ok=True)
        karte = dict(karte, entwurf_id=entwurf_id, zeit=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
        ziel = KARTEN / f"{re.sub(r'[^A-Za-z0-9_-]', '', entwurf_id) or 'entwurf'}.json"
        tmp = ziel.with_suffix(".tmp")
        tmp.write_text(json.dumps(karte, ensure_ascii=False, indent=1), encoding="utf-8")
        os.chmod(tmp, 0o644)
        tmp.replace(ziel)
    except OSError as e:
        protokoll(karte.get("agent", "-"), "karte-ablegen", 500, f"oserror-{e.errno}")


# ---------- Versand nach Freigabe im Leitstand ----------

def _gleich_text(a: str, b: str) -> bool:
    return a.replace("\r\n", "\n").rstrip() == b.replace("\r\n", "\n").rstrip()


def entwurf_aus_gmail(entwurf_id: str) -> dict:
    """Liest den Entwurf, wie er jetzt in Gmail liegt. Wirft Abgelehnt, wenn er nicht mehr da ist oder nicht
    mehr die Form hat, die die Wache gebaut hat (ein Empfaenger, kein Cc/Bcc, reiner Text)."""
    status, roh = GOOGLE.aufruf("GET", f"drafts/{entwurf_id}", "format=raw")
    if status == 404:
        raise Abgelehnt(404, "entwurf-weg", "Der Entwurf ist in Gmail nicht mehr da (geloescht oder schon gesendet).")
    if status != 200:
        raise Abgelehnt(502, "google-fehler", f"Google antwortet mit {status}.")
    nachricht = json.loads(roh).get("message") or {}
    try:
        m = email.message_from_bytes(base64.urlsafe_b64decode(nachricht.get("raw", "") + "=" * (-len(nachricht.get("raw", "")) % 4)),
                                     policy=email.policy.default)
    except (binascii.Error, ValueError):
        raise Abgelehnt(502, "entwurf-raw", "Entwurf in Gmail nicht lesbar.")
    adressen = [a for _n, a in email.utils.getaddresses([str(x) for x in (m.get_all("to") or [])]) if a]
    if m.get_all("cc") or m.get_all("bcc") or len(adressen) != 1 or m.is_multipart() \
            or m.get_content_type() != "text/plain":
        raise Abgelehnt(409, "entwurf-geaendert", "Der Entwurf wurde in Gmail veraendert (Empfaenger, Kopie oder Anhang).")
    return {"an": adressen[0], "betreff": str(m.get("subject") or "").strip(), "text": m.get_content(),
            "thread": str(nachricht.get("threadId") or "")}


def _karte_schreiben(pfad: Path, karte: dict) -> None:
    tmp = pfad.with_suffix(".tmp")
    tmp.write_text(json.dumps(karte, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o644)
    tmp.replace(pfad)


def entscheidung_ausfuehren(entscheidung: dict, jetzt: float | None = None) -> tuple[str, str]:
    """Fuehrt eine Entscheidung des Leitstands aus. Gibt (stand, ergebnis) zurueck und aktualisiert die Karte."""
    jetzt = jetzt or time.time()
    eid = str(entscheidung.get("id") or "")
    if not re.fullmatch(ID, eid):
        return "fehler", "ungueltige Entwurfs-ID"
    pfad = KARTEN / f"{eid}.json"
    try:
        karte = json.loads(pfad.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "fehler", "Karte nicht gefunden"
    if karte.get("stand") in ("gesendet", "abgelehnt"):
        return karte["stand"], "schon entschieden"
    echt = pruefsumme_bilden(str(karte.get("an", "")), str(karte.get("betreff", "")), str(karte.get("text", "")),
                             str(karte.get("thread", "")))
    if not hmac.compare_digest(str(entscheidung.get("pruefsumme", "")), echt) or karte.get("pruefsumme") != echt:
        stand, ergebnis = "fehler", "Pruefsumme passt nicht zur Karte. Nichts gesendet."
    elif entscheidung.get("entscheidung") == "nein":
        stand, ergebnis = "abgelehnt", "Nicht gesendet. Der Entwurf bleibt in Gmail."
    elif entscheidung.get("entscheidung") != "ja":
        stand, ergebnis = "fehler", "unbekannte Entscheidung"
    else:
        try:
            zeit = datetime.strptime(str(karte.get("zeit", "")), "%Y-%m-%dT%H:%M:%S%z").timestamp()
        except ValueError:
            zeit = 0.0
        if jetzt - zeit > GUELTIG_SEK:
            stand, ergebnis = "verfallen", "Entwurf aelter als 7 Tage. Bitte neu anlegen lassen."
        else:
            try:
                jetzt_in_gmail = entwurf_aus_gmail(eid)
                if jetzt_in_gmail["an"].lower() != str(karte["an"]).lower() or jetzt_in_gmail["betreff"] != karte["betreff"] \
                        or not _gleich_text(jetzt_in_gmail["text"], karte["text"]) \
                        or (karte.get("thread") and jetzt_in_gmail["thread"] != karte["thread"]):
                    raise Abgelehnt(409, "entwurf-geaendert", "")
                status, roh = GOOGLE.aufruf("POST", "drafts/send", "", json.dumps({"id": eid}).encode())
                if status == 200:
                    stand, ergebnis = "gesendet", "Gesendet."
                    karte["nachricht_id"] = str(json.loads(roh).get("id", ""))[:80]
                elif status == 404:
                    stand, ergebnis = "nicht-mehr-da", "Der Entwurf ist in Gmail nicht mehr da (geloescht oder schon gesendet)."
                else:
                    stand, ergebnis = "fehler", f"Google hat das Senden abgelehnt ({status}). Bitte in Gmail senden."
            except Abgelehnt as e:
                if e.grund == "entwurf-geaendert":
                    stand, ergebnis = "geaendert", "Der Entwurf wurde in Gmail veraendert. Nicht gesendet, bitte dort pruefen und selbst senden."
                elif e.grund == "entwurf-weg":
                    stand, ergebnis = "nicht-mehr-da", e.text
                else:
                    stand, ergebnis = "fehler", f"{e.text} Nicht gesendet."
            except Exception as e:  # noqa: BLE001
                stand, ergebnis = "fehler", f"Google nicht erreichbar ({type(e).__name__}). Nicht gesendet."
    karte.update(stand=stand, ergebnis=ergebnis, von=str(entscheidung.get("von", ""))[:80], erledigt_zeit=jetzt)
    try:
        _karte_schreiben(pfad, karte)
    except OSError as e:
        protokoll(karte.get("agent", "-"), "karte-schreiben", 500, f"oserror-{e.errno}")
    protokoll(karte.get("agent", "-"), "versand-" + stand, 200 if stand == "gesendet" else 409, "", eid)
    return stand, ergebnis


def entscheidungen_abarbeiten() -> None:
    try:
        dateien = sorted(ENTSCHEIDUNGEN.glob("*.json"))
    except OSError:
        return
    for f in dateien:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = None
        if isinstance(d, dict):
            entscheidung_ausfuehren(d)
        try:
            f.unlink()
        except OSError:
            pass


def entscheidungen_schleife() -> None:
    while True:
        try:
            entscheidungen_abarbeiten()
        except Exception as e:  # noqa: BLE001  Die Schleife darf nie sterben.
            protokoll("-", "versand-schleife", 500, type(e).__name__)
        time.sleep(TAKT)


class Wache(BaseHTTPRequestHandler):
    server_version = "postfach-wache"
    sys_version = ""
    timeout = 30  # Sekunden je Lesevorgang vom Agenten

    def log_message(self, *args):  # eigenes Protokoll statt Standardausgabe
        pass

    def _senden(self, status: int, koerper: bytes):
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(koerper)))
        self.end_headers()
        self.wfile.write(koerper)

    def _ablehnen(self, agent: str, aktion: str, e: Abgelehnt):
        protokoll(agent, aktion, e.status, e.grund)
        self._senden(e.status, json.dumps({"error": {"code": e.status, "message": e.text,
                                                     "errors": [{"reason": "postfachWache", "grund": e.grund}]}},
                                          ensure_ascii=False).encode())

    def _agent(self) -> str | None:
        kopf = self.headers.get("Authorization", "")
        if not kopf.startswith("Bearer "):
            return None
        geschickt = kopf[7:].strip()
        for agent, schluessel in zugaenge().items():
            if hmac.compare_digest(geschickt.encode(), schluessel.encode()):
                return agent
        return None

    def _bearbeiten(self):
        if self.path == "/gesund":
            return self._senden(200, b'{"status":"ok"}')
        agent = self._agent()
        if not agent:
            return self._ablehnen("-", "anmeldung", Abgelehnt(401, "schluessel", "Unbekannter oder fehlender Zugangsschluessel."))
        teil = urllib.parse.urlsplit(self.path)
        basis = "/gmail/v1/users/me/"
        if not teil.path.startswith(basis):
            return self._ablehnen(agent, "unbekannt", Abgelehnt(404, "pfad", "Unbekannter Pfad."))
        pfad = teil.path[len(basis):]
        treffer = next(((a, q) for a, m, r, q in ERLAUBT if m == self.command and r.match(pfad)), None)
        if not treffer:
            return self._ablehnen(agent, "verboten", Abgelehnt(
                403, "nicht-erlaubt", f"Die Postfach-Wache erlaubt {self.command} {pfad[:80]} nicht. Agenten duerfen lesen, "
                                      "Entwuerfe anlegen und eigene Labels setzen, nie senden oder loeschen."))
        aktion, erlaubte_query = treffer
        if self.command != "GET" and agent in nur_lesen():
            return self._ablehnen(agent, aktion, Abgelehnt(403, "nur-lesen", "Dieser Zugang darf nur lesen."))
        if aktion == "entwurf-anlegen" and agent in ohne_entwurf():
            return self._ablehnen(agent, aktion, Abgelehnt(403, "ohne-entwurf", "Du legst keine Entwuerfe an. Schreib eine Karte "
                                                                              "fuer den Inhaber, die Antwort schreibt ein Mensch."))
        ref = pfad.split("/")[1] if pfad.startswith("messages/") or pfad.startswith("drafts/") else ""
        try:
            params = urllib.parse.parse_qsl(teil.query, keep_blank_values=True, strict_parsing=bool(teil.query))
        except ValueError:
            return self._ablehnen(agent, aktion, Abgelehnt(400, "query", "Ungueltige Abfrage."))
        for k_, v_ in params:
            if k_ not in erlaubte_query:
                return self._ablehnen(agent, aktion, Abgelehnt(403, "query", f"Parameter {k_[:40]} ist nicht erlaubt."))
            if k_ == "format" and v_ not in FORMATE:
                return self._ablehnen(agent, aktion, Abgelehnt(403, "format", "Nur format full, metadata oder minimal."))
        try:
            laenge = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            laenge = -1
        if laenge < 0:
            return self._ablehnen(agent, aktion, Abgelehnt(400, "laenge", "Ungueltige Content-Length."))
        if laenge > MAX_ANFRAGE:
            return self._ablehnen(agent, aktion, Abgelehnt(413, "laenge", "Anfrage zu gross."))
        koerper = self.rfile.read(laenge) if laenge else None
        karte = None
        try:
            if self.command == "POST":
                try:
                    daten = json.loads(koerper or b"{}")
                except (json.JSONDecodeError, UnicodeDecodeError):
                    raise Abgelehnt(400, "json", "Kein gueltiges JSON.")
                if not isinstance(daten, dict):
                    raise Abgelehnt(400, "json", "JSON-Objekt erwartet.")
                eigen = praefix(agent)
                if aktion == "label-anlegen":
                    name = daten.get("name")
                    if set(daten) - {"name", "labelListVisibility", "messageListVisibility"} or not isinstance(name, str) \
                            or not name.startswith(eigen) or len(name) > 200:
                        raise Abgelehnt(403, "label-praefix", f"Labels nur mit deinem Praefix {eigen}.")
                elif aktion == "label-setzen":
                    ids = daten.get("addLabelIds")
                    if set(daten) - {"addLabelIds"} or not isinstance(ids, list) or not ids \
                            or not all(isinstance(x, str) for x in ids):
                        raise Abgelehnt(403, "label-form", "Nur addLabelIds ist erlaubt (nichts entfernen, nichts verschieben).")
                    eigene = GOOGLE.eigene_labels()
                    for lid in ids:
                        if lid not in eigene:
                            eigene = GOOGLE.eigene_labels(frisch=True)
                        if lid not in eigene or not eigene[lid].startswith(eigen):
                            raise Abgelehnt(403, "label-fremd", f"Das Label ist kein eigenes Label mit Praefix {eigen}.")
                elif aktion == "entwurf-anlegen":
                    daten, karte = entwurf_neu_bauen(daten, agent)
                koerper = json.dumps(daten).encode()
            status, roh = GOOGLE.aufruf(self.command, pfad, teil.query, koerper)
        except Abgelehnt as e:
            return self._ablehnen(agent, aktion, e)
        except Exception as e:  # noqa: BLE001
            return self._ablehnen(agent, aktion, Abgelehnt(502, "google-nicht-erreichbar",
                                                           f"Google nicht erreichbar oder Anmeldung ungueltig: {type(e).__name__}"))
        if aktion == "label-anlegen":
            GOOGLE._labels_zeit = 0
        if aktion == "entwurf-anlegen" and status == 200 and karte:
            try:
                entwurf_id = str(json.loads(roh).get("id", ""))
            except (ValueError, AttributeError):
                entwurf_id = ""
            karte_ablegen(karte, entwurf_id)
            ref = entwurf_id
            try:
                antwort = json.loads(roh)
                antwort["pruefsumme"] = karte["pruefsumme"]
                roh = json.dumps(antwort).encode()
            except (ValueError, TypeError):
                pass
        protokoll(agent, aktion, status, "", ref if re.fullmatch(ID, ref or "x") else "")
        self._senden(status, roh)

    def do_GET(self):
        self._bearbeiten()

    def do_POST(self):
        self._bearbeiten()

    def do_PUT(self):
        protokoll("-", "methode", 405, "methode")
        self._senden(405, b'{"error":{"code":405,"message":"Methode nicht erlaubt.","errors":[{"reason":"postfachWache"}]}}')

    do_DELETE = do_PATCH = do_PUT


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16


def main():
    if not zugaenge():
        print("POSTFACH_ZUGAENGE fehlt oder Schluessel zu kurz.", file=sys.stderr)
    port = int(os.environ.get("POSTFACH_PORT", "8090"))
    srv = Server(("0.0.0.0", port), Wache)
    threading.Thread(target=entscheidungen_schleife, daemon=True).start()
    print(json.dumps({"start": f"Postfach-Wache auf Port {port}",
                      "praefixe": {a: praefix(a) for a in zugaenge()},
                      "feste_empfaenger": len(feste_empfaenger()), "dmarc_pflicht": DMARC_PFLICHT}), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
