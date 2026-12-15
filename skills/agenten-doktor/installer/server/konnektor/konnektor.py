#!/usr/bin/env python3
"""Konnektor "Team": MCP-Server fuer Claude (Streamable HTTP, nur Python-Standardbibliothek).

Damit steuern die Menschen im Team das Agenten-Team aus Claude heraus: Auftrag an einen Agenten geben, Status
und Ergebnis abfragen, Lage des Teams sehen, offene Freigaben auflisten. Es gibt kein Werkzeug, das freigibt,
ablehnt, sendet oder etwas veraendert. Alles Veraendernde macht ein Agent, mit Freigabekarte im Leitstand.

Anmeldung (OAuth 2.1 nach der MCP-Spezifikation, dieser Dienst ist zugleich Autorisierungsserver):
- Metadaten: /.well-known/oauth-protected-resource[/mcp] und /.well-known/oauth-authorization-server.
- Client-Registrierung (/konnektor/register) nur mit Weiterleitungen aus KONNEKTOR_REDIRECTS (claude.ai).
- /konnektor/authorize liegt hinter der Leitstand-Anmeldung (Caddy, forward_auth): Google mit Allowlist,
  Passwort-Rueckfall, Notzugang. Caddy setzt X-Leitstand-Email bzw. X-Leitstand-Benutzer, eingehende Werte
  entfernt er. Die Person muss in benutzer.json (Leitstand) "konnektor": true und ein Chat-Konto ("chat") haben.
- Nur Authorization Code mit PKCE (S256). Zugangstoken 1 Stunde, Erneuerungstoken 30 Tage, bei jeder
  Erneuerung neu. Gespeichert wird nur der SHA-256 eines Tokens. Wer aus benutzer.json faellt, ist sofort draussen.

Auftraege schreibt der Konnektor mit dem Chat-Konto der Person in den Arbeitsraum des Agenten (Zugang vom Doktor,
/geheim/chat.json). Wer im Raum nicht Mitglied ist, kann dort keinen Auftrag geben: das prueft Rocket.Chat.

Protokoll: daten/konnektor/protokoll.jsonl mit Zeit, Person, Werkzeug, Agent, Ergebnis. Nie Inhalte.
Begrenzung: je Person 60 Werkzeugaufrufe je Minute und 30 Auftraege je Stunde, je Adresse 30 Anmeldeschritte je Minute.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict, deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DOMAIN = os.environ.get("KONNEKTOR_DOMAIN", "localhost").strip()
BASIS = os.environ.get("KONNEKTOR_BASIS", f"https://{DOMAIN}").rstrip("/")
RESSOURCE = BASIS + "/mcp"
DATEN = Path(os.environ.get("KONNEKTOR_DATEN", "/daten"))
LEITSTAND_DATEN = Path(os.environ.get("KONNEKTOR_LEITSTAND_DATEN", "/leitstand"))
CHAT_DATEI = Path(os.environ.get("KONNEKTOR_CHAT", "/geheim/chat.json"))
RC_URL = os.environ.get("RC_URL", "http://rocketchat:3000").rstrip("/")
LEITSTAND_URL = os.environ.get("LEITSTAND_URL", "http://leitstand:8080").rstrip("/")
REDIRECTS = {u.strip() for u in os.environ.get(
    "KONNEKTOR_REDIRECTS", "https://claude.ai/api/mcp/auth_callback,https://claude.com/api/mcp/auth_callback").split(",") if u.strip()}
PORT = int(os.environ.get("KONNEKTOR_PORT", "8090"))

ZUGANG_SEK = 3600
ERNEUERN_SEK = 30 * 86400
CODE_SEK = 300
ZUSTIMMUNG_SEK = 600
MAX_CLIENTS = 200
AUFTRAG_MAX = 4000
ANTWORT_MAX = 3000
PROTOKOLL_VERSIONEN = ("2025-11-25", "2025-06-18", "2025-03-26")
HINWEIS_AUFTRAG = "\n\n(Auftrag über Claude)"

_sperre = threading.Lock()
_codes: dict = {}        # code -> {client, person, redirect, challenge, ablauf, ressource}
_zustimmung: dict = {}   # nonce -> {person, parameter, ablauf}
_zaehler: dict = defaultdict(deque)


# ---------------------------------------------------------------- Hilfen

def jetzt() -> float:
    return time.time()


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def json_lesen(pfad: Path, standard):
    try:
        return json.loads(pfad.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return standard


def json_schreiben(pfad: Path, daten) -> None:
    pfad.parent.mkdir(parents=True, exist_ok=True)
    tmp = pfad.with_suffix(pfad.suffix + ".neu")
    tmp.write_text(json.dumps(daten, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, pfad)


def protokoll(eintrag: dict) -> None:
    DATEN.mkdir(parents=True, exist_ok=True)
    eintrag = {"zeit": datetime.now(timezone.utc).isoformat(timespec="seconds"), **eintrag}
    with (DATEN / "protokoll.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(eintrag, ensure_ascii=False) + "\n")


def begrenzt(schluessel: str, anzahl: int, sekunden: int) -> bool:
    """True, wenn das Limit erreicht ist (und zaehlt sonst den Aufruf)."""
    with _sperre:
        q = _zaehler[schluessel]
        grenze = jetzt() - sekunden
        while q and q[0] < grenze:
            q.popleft()
        if len(q) >= anzahl:
            return True
        q.append(jetzt())
        return False


# ---------------------------------------------------------------- Personen und Chat

def personen() -> dict:
    d = json_lesen(LEITSTAND_DATEN / "benutzer.json", {})
    konten = {str(k).strip().lower(): str(v) for k, v in (d.get("konten") or {}).items()}
    benutzer = {str(k): v for k, v in (d.get("benutzer") or {}).items() if isinstance(v, dict)}
    return {"konten": konten, "benutzer": benutzer}


def person_aus_koepfen(kopf) -> str:
    """Kennung der angemeldeten Person (Koepfe setzt nur Caddy). Google: E-Mail ueber benutzer.json."""
    email = (kopf.get("X-Leitstand-Email") or "").strip().lower()
    if email:
        return personen()["konten"].get(email, "")
    return (kopf.get("X-Leitstand-Benutzer") or "").strip()


def person_info(kennung: str) -> dict | None:
    """Nur Personen mit "konnektor": true und Chat-Konto duerfen den Konnektor nutzen."""
    b = personen()["benutzer"].get(kennung or "")
    if not b or b.get("konnektor") is not True or not b.get("chat"):
        return None
    return {"kennung": kennung, "name": str(b.get("name") or kennung)[:80], "chat": str(b["chat"])}


def chat_zugang(kennung: str) -> dict | None:
    z = json_lesen(CHAT_DATEI, {}).get(kennung) or {}
    return {"X-User-Id": z["user_id"], "X-Auth-Token": z["token"]} if z.get("user_id") and z.get("token") else None


def rc(kopf: dict, methode: str, pfad: str, daten: dict | None = None) -> dict:
    body = json.dumps(daten).encode() if daten is not None else None
    req = urllib.request.Request(f"{RC_URL}/api/v1/{pfad}", data=body, method=methode,
                                 headers={**kopf, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            fehler = json.loads(e.read() or b"{}").get("error", "")
        except ValueError:
            fehler = ""
        raise RuntimeError(f"Team-Chat {pfad.split('?')[0]}: HTTP {e.code} {str(fehler)[:120]}".strip()) from None
    except (urllib.error.URLError, OSError) as e:
        raise RuntimeError(f"Team-Chat nicht erreichbar ({type(e).__name__})") from None


def agenten() -> dict:
    return json_lesen(LEITSTAND_DATEN / "konfig.json", {}).get("bots") or {}


def agent_finden(name: str) -> tuple[str, dict] | tuple[None, None]:
    name = (name or "").strip().lower().lstrip("@")
    for slug, b in agenten().items():
        if name in (slug.lower(), str(b.get("name", "")).lower()):
            return slug, b
    return None, None


def leitstand_lage(person: str) -> dict:
    req = urllib.request.Request(f"{LEITSTAND_URL}/api/lage", headers={"X-Leitstand-Benutzer": person})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise RuntimeError(f"Leitstand nicht erreichbar ({type(e).__name__})") from None


def zeit_kurz(iso: str) -> str:
    try:
        t = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return ""
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    # Anzeige in deutscher Zeit (MEZ/MESZ ohne tzdata: letzter Sonntag im Maerz/Oktober, 1 Uhr UTC)
    def letzter_sonntag(jahr, monat):
        tag = datetime(jahr, monat, 31, 1, tzinfo=timezone.utc)
        return tag.replace(day=31 - (tag.weekday() + 1) % 7)
    u = t.astimezone(timezone.utc)
    versatz = 2 if letzter_sonntag(u.year, 3) <= u < letzter_sonntag(u.year, 10) else 1
    return datetime.fromtimestamp(u.timestamp() + versatz * 3600, tz=timezone.utc).strftime("%d.%m. %H:%M")


# ---------------------------------------------------------------- Auftraege

def auftraege(person: str) -> list:
    liste = []
    try:
        with (DATEN / "auftraege.jsonl").open(encoding="utf-8") as f:
            for zeile in f:
                try:
                    a = json.loads(zeile)
                except ValueError:
                    continue
                if a.get("person") == person:
                    liste.append(a)
    except OSError:
        pass
    return liste


def auftrag_geben(person: dict, argumente: dict) -> str:
    slug, b = agent_finden(argumente.get("agent", ""))
    if not slug:
        raise ValueError("Diesen Agenten gibt es nicht. Verfuegbar: " + ", ".join(x.get("name", s) for s, x in agenten().items()))
    text = str(argumente.get("auftrag") or "").strip()
    if not text:
        raise ValueError("Der Auftrag ist leer.")
    if len(text) > AUFTRAG_MAX:
        raise ValueError(f"Der Auftrag ist zu lang (hoechstens {AUFTRAG_MAX} Zeichen).")
    if begrenzt(f"auftrag:{person['kennung']}", 30, 3600):
        raise ValueError("Zu viele Auftraege in der letzten Stunde. Bitte spaeter wieder.")
    kopf = chat_zugang(person["kennung"])
    if not kopf:
        raise RuntimeError("Fuer dich ist noch kein Chat-Zugang eingerichtet (doktor konnektor).")
    try:
        d = rc(kopf, "POST", "chat.postMessage", {"roomId": b["rid"], "text": text + HINWEIS_AUFTRAG})
    except RuntimeError as e:
        if "HTTP 4" in str(e):
            raise ValueError(f"Du kannst {b.get('name', slug)} hier keinen Auftrag geben (kein Mitglied in diesem Arbeitsraum).") from None
        raise
    mid = (d.get("message") or {}).get("_id")
    if not d.get("success") or not mid:
        raise RuntimeError("Der Team-Chat hat den Auftrag nicht angenommen.")
    eintrag = {"id": mid, "person": person["kennung"], "agent": slug, "rid": b["rid"],
               "zeit": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    with _sperre:
        DATEN.mkdir(parents=True, exist_ok=True)
        with (DATEN / "auftraege.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(eintrag) + "\n")
    name = b.get("name", slug)
    return (f"Auftrag an {name} gegeben. Auftrags-ID: {mid}\n"
            f"Er steht im Team-Chat in {name}s Arbeitsraum unter deinem Namen. {name} antwortet dort im Thread.\n"
            f"Status und Antwort: auftrag_status mit dieser ID. Braucht {name} eine Freigabe, erscheint eine Karte im Leitstand ({BASIS}/).")


def thread_lesen(kopf: dict, mid: str) -> list:
    d = rc(kopf, "GET", f"chat.getThreadMessages?tmid={urllib.parse.quote(mid)}&count=50&sort="
                        + urllib.parse.quote('{"ts":1}'))
    return d.get("messages") or []


def auftrag_status(person: dict, argumente: dict) -> str:
    mid = str(argumente.get("auftrag_id") or "").strip()
    a = next((x for x in reversed(auftraege(person["kennung"])) if x.get("id") == mid), None)
    if not a:
        raise ValueError("Diesen Auftrag kenne ich nicht. Es gehen nur eigene Auftraege, die ueber Claude gegeben wurden.")
    kopf = chat_zugang(person["kennung"])
    if not kopf:
        raise RuntimeError("Fuer dich ist noch kein Chat-Zugang eingerichtet (doktor konnektor).")
    b = agenten().get(a["agent"], {})
    name = b.get("name", a["agent"])
    nachrichten = thread_lesen(kopf, mid)
    agent_id = b.get("user_id")
    vom_agent = [n for n in nachrichten if (n.get("u") or {}).get("_id") == agent_id]
    zeilen = [f"Auftrag {mid} an {name}, gegeben {zeit_kurz(a['zeit'])}."]
    if not nachrichten:
        zeilen.append(f"Noch keine Antwort von {name}. Agenten brauchen meist 30 Sekunden bis wenige Minuten.")
        return "\n".join(zeilen)
    zeilen.append(f"{len(vom_agent)} Antwort(en) von {name}, {len(nachrichten) - len(vom_agent)} von Menschen im Thread.")
    for n in nachrichten[-8:]:
        wer = (n.get("u") or {}).get("name") or (n.get("u") or {}).get("username", "")
        ts = n.get("ts")
        ts = ts.get("$date") if isinstance(ts, dict) else ts
        if isinstance(ts, (int, float)):
            ts = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).isoformat()
        text = str(n.get("msg") or "")
        if len(text) > ANTWORT_MAX:
            text = text[:ANTWORT_MAX] + " […gekürzt, ganz im Team-Chat]"
        zeilen.append(f"\n— {wer} ({zeit_kurz(ts or '')}):\n{text}")
    return "\n".join(zeilen)


# ---------------------------------------------------------------- Lage und Freigaben

def _wartend(lage: dict) -> dict:
    return {"entscheidungen": lage.get("offen") or [],
            "nahaus": [x for x in lage.get("nahaus") or [] if x.get("stand") == "wartet"],
            "kalender": [x for x in lage.get("kalender") or [] if x.get("stand") == "wartet"],
            "browser": [x for x in lage.get("browser") or [] if x.get("stand") == "wartet"],
            "mails": [x for x in lage.get("entwuerfe") or [] if x.get("stand") == "wartet" and not x.get("entschieden")]}


def team_lage(person: dict, argumente: dict) -> str:
    lage = leitstand_lage(person["kennung"])
    w = _wartend(lage)
    zeilen = ["Team:"]
    for t in lage.get("team") or []:
        zuletzt = zeit_kurz(t.get("letzte", "")) if t.get("letzte") else "keine Nachricht in den letzten 14 Tagen"
        zeilen.append(f"- {t.get('name')} ({t.get('rolle', '')}), zuletzt aktiv: {zuletzt}")
    summe = sum(len(v) for v in w.values())
    zeilen.append(f"\nOffen im Leitstand: {summe} (Entscheidungen {len(w['entscheidungen'])}, Nahaus {len(w['nahaus'])}, "
                  f"Termine {len(w['kalender'])}, Nahaus-Browser {len(w['browser'])}, Mails {len(w['mails'])}). "
                  f"Einzeln: freigaben_offen. Entscheiden nur im Leitstand: {BASIS}/")
    eigene = auftraege(person["kennung"])[-5:]
    if eigene:
        zeilen.append("\nDeine letzten Auftraege über Claude:")
        kopf = chat_zugang(person["kennung"])
        for a in reversed(eigene):
            b = agenten().get(a["agent"], {})
            stand = "?"
            if kopf:
                try:
                    n = thread_lesen(kopf, a["id"])
                    stand = "beantwortet" if any((x.get("u") or {}).get("_id") == b.get("user_id") for x in n) else "noch keine Antwort"
                except RuntimeError:
                    stand = "Status gerade nicht lesbar"
            zeilen.append(f"- {a['id']} an {b.get('name', a['agent'])}, {zeit_kurz(a['zeit'])}: {stand}")
    if lage.get("fehler"):
        zeilen.append("\nHinweis: " + "; ".join(str(f)[:120] for f in lage["fehler"][:3]))
    return "\n".join(zeilen)


def freigaben_offen(person: dict, argumente: dict) -> str:
    w = _wartend(leitstand_lage(person["kennung"]))
    zeilen = [f"Offene Freigaben. Entscheiden kannst du nur im Leitstand: {BASIS}/ (hier geht das bewusst nicht)."]
    if not any(w.values()):
        zeilen.append("Gerade ist nichts offen.")
    for k in w["entscheidungen"][:30]:
        art = "DRINGEND" if k.get("dringend") else "Entscheidung"
        stand = {"rueckfrage": ", Rückfrage läuft", "antwort": ", Antwort auf Rückfrage da"}.get(k.get("status"), "")
        zeilen.append(f"- {art}: {k.get('titel', '')[:200]} ({k.get('agent_name', '')}, {zeit_kurz(k.get('zeit', ''))}{stand})")
    for titel, schluessel in (("Nahaus-Änderung", "nahaus"), ("Termin", "kalender"), ("Nahaus im Browser", "browser")):
        for x in w[schluessel][:30]:
            zeilen.append(f"- {titel}: {x.get('werkzeug', '')[:120]} ({x.get('agent_name', '')}, {zeit_kurz(x.get('zeit', ''))})")
    for x in w["mails"][:30]:
        zeilen.append(f"- Mail-Entwurf an {x.get('an', '')[:120]}: {x.get('betreff', '')[:200]} ({x.get('agent_name', '')})")
    return "\n".join(zeilen)


WERKZEUGE = {
    "team_lage": {
        "f": team_lage,
        "description": "Zeigt, woran das Agenten-Team arbeitet: jeder Agent mit Rolle und letzter Aktivität, wie viele "
                       "Freigaben im Leitstand offen sind und den Stand deiner letzten Aufträge über Claude. Nur lesen.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    "freigaben_offen": {
        "f": freigaben_offen,
        "description": "Listet alle offenen Entscheidungs- und Freigabekarten (Entscheidungen, Nahaus-Änderungen, "
                       "Termine, Mail-Entwürfe) mit Link zum Leitstand. Nur lesen: freigeben oder ablehnen geht nur im Leitstand.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    "auftrag_geben": {
        "f": auftrag_geben,
        "description": "Gibt einem Agenten einen Auftrag. Er erscheint im Team-Chat im Arbeitsraum des Agenten als "
                       "Nachricht von dir (mit dem Zusatz „Auftrag über Claude“), der Agent antwortet im Thread. Schreibt "
                       "der Agent dabei etwas nach außen oder in Nahaus, braucht er wie immer eine Freigabe im Leitstand. "
                       "Gibt eine Auftrags-ID zurück; den Stand liefert auftrag_status.",
        "inputSchema": {"type": "object", "properties": {
            "agent": {"type": "string", "description": "Name des Agenten, z. B. Mila"},
            "auftrag": {"type": "string", "description": "Der Auftrag in eigenen Worten, so wie du ihn im Chat schreiben würdest"}},
            "required": ["agent", "auftrag"], "additionalProperties": False},
    },
    "auftrag_status": {
        "f": auftrag_status,
        "description": "Stand und Antworten zu einem eigenen Auftrag, den du über Claude gegeben hast (aus dem Thread im Team-Chat).",
        "inputSchema": {"type": "object", "properties": {
            "auftrag_id": {"type": "string", "description": "Die Auftrags-ID aus auftrag_geben"}},
            "required": ["auftrag_id"], "additionalProperties": False},
    },
}


def werkzeugliste() -> list:
    namen = ", ".join(b.get("name", s) for s, b in agenten().items())
    liste = []
    for name, w in WERKZEUGE.items():
        schema = json.loads(json.dumps(w["inputSchema"]))
        if name == "auftrag_geben" and namen:
            schema["properties"]["agent"]["description"] = f"Name des Agenten: {namen}"
        liste.append({"name": name, "description": w["description"], "inputSchema": schema,
                      "annotations": {"readOnlyHint": name != "auftrag_geben", "destructiveHint": False,
                                      "openWorldHint": False}})
    return liste


# ---------------------------------------------------------------- OAuth-Speicher

def clients() -> dict:
    return json_lesen(DATEN / "clients.json", {})


def token_ausgeben(client_id: str, person: str) -> dict:
    zugang, erneuern = secrets.token_urlsafe(32), secrets.token_urlsafe(40)
    with _sperre:
        t = json_lesen(DATEN / "tokens.json", {"zugang": {}, "erneuern": {}})
        n = jetzt()
        t["zugang"] = {k: v for k, v in t.get("zugang", {}).items() if v.get("ablauf", 0) > n}
        t["erneuern"] = {k: v for k, v in t.get("erneuern", {}).items() if v.get("ablauf", 0) > n}
        t["zugang"][sha(zugang)] = {"client": client_id, "person": person, "ablauf": n + ZUGANG_SEK}
        t["erneuern"][sha(erneuern)] = {"client": client_id, "person": person, "ablauf": n + ERNEUERN_SEK}
        json_schreiben(DATEN / "tokens.json", t)
    return {"access_token": zugang, "token_type": "Bearer", "expires_in": ZUGANG_SEK, "refresh_token": erneuern, "scope": "team"}


def token_pruefen(token: str) -> dict | None:
    if not token:
        return None
    eintrag = json_lesen(DATEN / "tokens.json", {}).get("zugang", {}).get(sha(token))
    if not eintrag or eintrag.get("ablauf", 0) <= jetzt():
        return None
    return person_info(eintrag.get("person", ""))


# ---------------------------------------------------------------- HTTP

def b64url(daten: bytes) -> str:
    return base64.urlsafe_b64encode(daten).rstrip(b"=").decode()


def as_metadaten() -> dict:
    return {"issuer": BASIS, "authorization_endpoint": BASIS + "/konnektor/authorize",
            "token_endpoint": BASIS + "/konnektor/token", "registration_endpoint": BASIS + "/konnektor/register",
            "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"], "scopes_supported": ["team"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"]}


def rs_metadaten() -> dict:
    return {"resource": RESSOURCE, "authorization_servers": [BASIS], "bearer_methods_supported": ["header"],
            "scopes_supported": ["team"], "resource_name": "Agenten-Team"}


SEITE = """<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Zugriff erlauben</title><style>body{{font-family:system-ui,sans-serif;max-width:32rem;margin:3rem auto;padding:0 1rem;color:#102a43}}
.k{{border:1px solid #d9e2ec;border-radius:.75rem;padding:1.5rem}}button{{font:inherit;padding:.6rem 1.2rem;border-radius:.5rem;border:0;cursor:pointer}}
.ja{{background:#0b6e75;color:#fff}}.nein{{background:#e4e7eb;margin-left:.5rem}}li{{margin:.3rem 0}}</style></head><body><div class="k">{inhalt}</div></body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "Konnektor"

    def log_message(self, *args):
        pass

    def adresse(self) -> str:
        return (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()

    def senden(self, code: int, daten=None, art="application/json", kopf: dict | None = None):
        body = b"" if daten is None else (json.dumps(daten, ensure_ascii=False).encode() if art == "application/json"
                                          else daten.encode() if isinstance(daten, str) else daten)
        self.send_response(code)
        if daten is not None:
            self.send_header("Content-Type", art + ("; charset=utf-8" if art.startswith("text/") or art == "application/json" else ""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if self.path.split("?")[0] != "/konnektor/authorize":
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Expose-Headers", "WWW-Authenticate, Mcp-Session-Id")
        else:
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
        for k, v in (kopf or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def koerper(self, maximal=65536) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n > maximal:
            raise ValueError("zu gross")
        return self.rfile.read(n) if n else b""

    def oauth_fehler(self, code: int, fehler: str, beschreibung: str = ""):
        self.senden(code, {"error": fehler, **({"error_description": beschreibung} if beschreibung else {})})

    # ---- Routen
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, Mcp-Protocol-Version, Mcp-Session-Id")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        pfad, _, abfrage = self.path.partition("?")
        if pfad in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            return self.senden(200, rs_metadaten())
        if pfad == "/.well-known/oauth-authorization-server":
            return self.senden(200, as_metadaten())
        if pfad == "/konnektor/gesund":
            return self.senden(200, {"ok": True})
        if pfad == "/konnektor/authorize":
            return self.authorize_zeigen(dict(urllib.parse.parse_qsl(abfrage)))
        if pfad == "/mcp":
            return self.senden(405, {"error": "Nur POST"}, kopf={"Allow": "POST"})
        self.senden(404, {"error": "unbekannt"})

    def do_POST(self):
        pfad = self.path.split("?")[0]
        try:
            if pfad == "/konnektor/register":
                return self.registrieren()
            if pfad == "/konnektor/token":
                return self.token()
            if pfad == "/konnektor/authorize":
                return self.authorize_bestaetigen()
            if pfad == "/mcp":
                return self.mcp()
        except ValueError:
            return self.senden(400, {"error": "invalid_request"})
        self.senden(404, {"error": "unbekannt"})

    # ---- Registrierung (RFC 7591)
    def registrieren(self):
        if begrenzt(f"anmelden:{self.adresse()}", 30, 60):
            return self.oauth_fehler(429, "slow_down")
        try:
            d = json.loads(self.koerper() or b"{}")
        except ValueError:
            return self.oauth_fehler(400, "invalid_client_metadata")
        uris = d.get("redirect_uris") or []
        if not isinstance(uris, list) or not uris or any(u not in REDIRECTS for u in uris):
            protokoll({"ereignis": "registrierung_abgelehnt",
                       "weiterleitung": [str(u)[:120] for u in uris[:3]] if isinstance(uris, list) else "?"})
            return self.oauth_fehler(400, "invalid_redirect_uri", "Nur Weiterleitungen zu Claude sind erlaubt.")
        methode = d.get("token_endpoint_auth_method") or "client_secret_basic"
        if methode not in ("none", "client_secret_post", "client_secret_basic"):
            return self.oauth_fehler(400, "invalid_client_metadata", "token_endpoint_auth_method")
        if set(d.get("grant_types") or ["authorization_code"]) - {"authorization_code", "refresh_token"}:
            return self.oauth_fehler(400, "invalid_client_metadata", "grant_types")
        client_id = "k-" + secrets.token_urlsafe(18)
        antwort = {"client_id": client_id, "client_id_issued_at": int(jetzt()), "redirect_uris": uris,
                   "client_name": str(d.get("client_name") or "Claude")[:80], "token_endpoint_auth_method": methode,
                   "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]}
        eintrag = {"name": antwort["client_name"], "redirect_uris": uris, "methode": methode, "erstellt": int(jetzt())}
        if methode != "none":
            geheim = secrets.token_urlsafe(32)
            antwort.update({"client_secret": geheim, "client_secret_expires_at": 0})
            eintrag["geheim"] = sha(geheim)
        with _sperre:
            c = clients()
            if len(c) >= MAX_CLIENTS:  # aelteste ohne gueltige Token zuerst weg
                for alt in sorted(c, key=lambda x: c[x].get("erstellt", 0))[:len(c) - MAX_CLIENTS + 1]:
                    c.pop(alt, None)
            c[client_id] = eintrag
            json_schreiben(DATEN / "clients.json", c)
        protokoll({"ereignis": "client_registriert", "client": antwort["client_name"]})
        self.senden(201, antwort)

    # ---- Autorisierung (hinter der Leitstand-Anmeldung)
    def parameter_pruefen(self, p: dict) -> tuple[dict | None, str]:
        c = clients().get(p.get("client_id", ""))
        if not c:
            return None, "Unbekannter Client. Bitte den Konnektor in Claude neu verbinden."
        if p.get("redirect_uri") not in c.get("redirect_uris", []):
            return None, "Diese Weiterleitung ist für den Client nicht registriert."
        if p.get("response_type") != "code":
            return None, "Nur response_type=code."
        if p.get("code_challenge_method") != "S256" or not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", p.get("code_challenge", "")):
            return None, "PKCE (S256) fehlt."
        if p.get("resource") and p["resource"].rstrip("/") != RESSOURCE:
            return None, "Falsche Ressource."
        return c, ""

    def authorize_zeigen(self, p: dict):
        if begrenzt(f"anmelden:{self.adresse()}", 30, 60):
            return self.senden(429, SEITE.format(inhalt="<p>Zu viele Versuche. Bitte gleich noch einmal.</p>"), "text/html")
        c, fehler = self.parameter_pruefen(p)
        if not c:
            return self.senden(400, SEITE.format(inhalt=f"<h1>Geht nicht</h1><p>{html.escape(fehler)}</p>"), "text/html")
        kennung = person_aus_koepfen(self.headers)
        person = person_info(kennung)
        if not person:
            protokoll({"ereignis": "anmeldung_abgelehnt", "person": kennung[:80]})
            return self.senden(403, SEITE.format(inhalt="<h1>Kein Zugriff</h1><p>Dein Konto ist für den Team-Konnektor "
                                                 "nicht freigeschaltet.</p>"), "text/html")
        nonce = secrets.token_urlsafe(24)
        with _sperre:
            n = jetzt()
            for k in [k for k, v in _zustimmung.items() if v["ablauf"] < n]:
                _zustimmung.pop(k, None)
            _zustimmung[nonce] = {"person": person["kennung"], "parameter": p, "ablauf": n + ZUSTIMMUNG_SEK}
        inhalt = (f"<h1>Zugriff erlauben?</h1><p><b>{html.escape(c['name'])}</b> möchte für <b>{html.escape(person['name'])}</b> "
                  "auf das Agenten-Team zugreifen.</p><ul><li>Lage des Teams und offene Freigaben lesen</li>"
                  "<li>Agenten Aufträge geben, sie erscheinen im Team-Chat unter deinem Namen</li>"
                  "<li>Nichts freigeben, ablehnen oder senden. Das geht nur im Leitstand.</li></ul>"
                  f"<form method=post action=\"/konnektor/authorize\"><input type=hidden name=nonce value=\"{nonce}\">"
                  "<button class=ja name=entscheidung value=ja>Erlauben</button>"
                  "<button class=nein name=entscheidung value=nein>Abbrechen</button></form>")
        self.senden(200, SEITE.format(inhalt=inhalt), "text/html")

    def authorize_bestaetigen(self):
        herkunft = self.headers.get("Origin") or ""
        # Origin "null" ist normal (Referrer-Policy no-referrer); Schutz gegen fremde Formulare ist die Nonce.
        if herkunft not in ("", "null") and herkunft.rstrip("/") != BASIS:
            return self.senden(403, SEITE.format(inhalt="<p>Fremde Herkunft.</p>"), "text/html")
        form = dict(urllib.parse.parse_qsl(self.koerper(8192).decode(errors="replace")))
        with _sperre:
            z = _zustimmung.pop(form.get("nonce", ""), None)
        kennung = person_aus_koepfen(self.headers)
        if not z or z["ablauf"] < jetzt() or z["person"] != kennung or not person_info(kennung):
            return self.senden(400, SEITE.format(inhalt="<h1>Abgelaufen</h1><p>Bitte in Claude noch einmal verbinden.</p>"), "text/html")
        p = z["parameter"]
        c, fehler = self.parameter_pruefen(p)
        if not c:
            return self.senden(400, SEITE.format(inhalt=f"<p>{html.escape(fehler)}</p>"), "text/html")
        ziel = urllib.parse.urlsplit(p["redirect_uri"])
        if form.get("entscheidung") != "ja":
            werte = {"error": "access_denied", **({"state": p["state"]} if p.get("state") else {})}
        else:
            code = secrets.token_urlsafe(32)
            with _sperre:
                n = jetzt()
                for k in [k for k, v in _codes.items() if v["ablauf"] < n]:
                    _codes.pop(k, None)
                _codes[sha(code)] = {"client": p["client_id"], "person": kennung, "redirect": p["redirect_uri"],
                                     "challenge": p["code_challenge"], "ablauf": n + CODE_SEK}
            werte = {"code": code, **({"state": p["state"]} if p.get("state") else {}), "iss": BASIS}
            protokoll({"ereignis": "zugriff_erlaubt", "person": kennung, "client": c.get("name", "")})
        abfrage = (ziel.query + "&" if ziel.query else "") + urllib.parse.urlencode(werte)
        self.senden(302, kopf={"Location": urllib.parse.urlunsplit(ziel._replace(query=abfrage))})

    # ---- Token (RFC 6749, PKCE RFC 7636)
    def client_pruefen(self, form: dict) -> tuple[str, dict | None]:
        client_id, geheim = form.get("client_id", ""), form.get("client_secret", "")
        auth = self.headers.get("Authorization") or ""
        if auth.lower().startswith("basic "):
            try:
                roh = base64.b64decode(auth[6:]).decode()
                client_id, geheim = (urllib.parse.unquote(x) for x in roh.split(":", 1))
            except (ValueError, UnicodeDecodeError):
                return client_id, None
        c = clients().get(client_id)
        if not c:
            return client_id, None
        if c.get("methode") != "none" and not (geheim and hmac.compare_digest(sha(geheim), c.get("geheim", ""))):
            return client_id, None
        return client_id, c

    def token(self):
        if begrenzt(f"anmelden:{self.adresse()}", 30, 60):
            return self.oauth_fehler(429, "slow_down")
        form = dict(urllib.parse.parse_qsl(self.koerper(8192).decode(errors="replace")))
        client_id, c = self.client_pruefen(form)
        if not c:
            return self.oauth_fehler(401, "invalid_client")
        if form.get("resource") and form["resource"].rstrip("/") != RESSOURCE:
            return self.oauth_fehler(400, "invalid_target")
        art = form.get("grant_type")
        if art == "authorization_code":
            with _sperre:
                eintrag = _codes.pop(sha(form.get("code", "")), None)
            if (not eintrag or eintrag["ablauf"] < jetzt() or eintrag["client"] != client_id
                    or eintrag["redirect"] != form.get("redirect_uri")):
                return self.oauth_fehler(400, "invalid_grant")
            pruef = b64url(hashlib.sha256(form.get("code_verifier", "").encode()).digest())
            if not hmac.compare_digest(pruef, eintrag["challenge"]):
                return self.oauth_fehler(400, "invalid_grant", "PKCE")
            if not person_info(eintrag["person"]):
                return self.oauth_fehler(400, "invalid_grant")
            return self.senden(200, token_ausgeben(client_id, eintrag["person"]))
        if art == "refresh_token":
            schluessel = sha(form.get("refresh_token", ""))
            with _sperre:
                t = json_lesen(DATEN / "tokens.json", {"zugang": {}, "erneuern": {}})
                eintrag = t.get("erneuern", {}).pop(schluessel, None)
                if eintrag:
                    json_schreiben(DATEN / "tokens.json", t)
            if (not eintrag or eintrag.get("ablauf", 0) < jetzt() or eintrag.get("client") != client_id
                    or not person_info(eintrag.get("person", ""))):
                return self.oauth_fehler(400, "invalid_grant")
            return self.senden(200, token_ausgeben(client_id, eintrag["person"]))
        self.oauth_fehler(400, "unsupported_grant_type")

    # ---- MCP (Streamable HTTP, Antworten als JSON)
    def mcp(self):
        herkunft = self.headers.get("Origin") or ""
        if herkunft and not herkunft.startswith(("https://claude.ai", "https://claude.com", BASIS)):
            return self.senden(403, {"error": "origin"})
        auth = self.headers.get("Authorization") or ""
        person = token_pruefen(auth[7:].strip() if auth.lower().startswith("bearer ") else "")
        if not person:
            return self.senden(401, {"error": "invalid_token"}, kopf={"WWW-Authenticate": (
                f'Bearer resource_metadata="{BASIS}/.well-known/oauth-protected-resource/mcp", error="invalid_token"')})
        if begrenzt(f"mcp:{person['kennung']}", 60, 60):
            return self.senden(429, {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": "Zu viele Anfragen"}})
        try:
            anfrage = json.loads(self.koerper(262144) or b"null")
        except ValueError:
            return self.senden(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
        if not isinstance(anfrage, dict) or anfrage.get("jsonrpc") != "2.0" or not isinstance(anfrage.get("method"), str):
            return self.senden(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}})
        if "id" not in anfrage:  # Benachrichtigung
            return self.senden(202)
        rid, methode, params = anfrage["id"], anfrage["method"], anfrage.get("params") or {}

        def ok(ergebnis):
            return self.senden(200, {"jsonrpc": "2.0", "id": rid, "result": ergebnis})

        if methode == "initialize":
            gewuenscht = str(params.get("protocolVersion") or "")
            return ok({"protocolVersion": gewuenscht if gewuenscht in PROTOKOLL_VERSIONEN else PROTOKOLL_VERSIONEN[0],
                       "capabilities": {"tools": {"listChanged": False}},
                       "serverInfo": {"name": "agenten-team", "title": "Agenten-Team", "version": "1.0"},
                       "instructions": "Werkzeuge für das Agenten-Team. Aufträge erscheinen im Team-Chat unter dem Namen "
                                       "der angemeldeten Person. Freigaben gibt es nur im Leitstand, nie hier."})
        if methode == "ping":
            return ok({})
        if methode == "tools/list":
            return ok({"tools": werkzeugliste()})
        if methode == "tools/call":
            name, argumente = params.get("name"), params.get("arguments") or {}
            w = WERKZEUGE.get(name)
            if not w or not isinstance(argumente, dict):
                return self.senden(200, {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "Unbekanntes Werkzeug"}})
            beginn = time.monotonic()
            try:
                text, fehler = w["f"](person, argumente), False
            except ValueError as e:
                text, fehler = str(e), True
            except Exception as e:  # noqa: BLE001  nie Interna nach aussen
                text, fehler = f"Gerade nicht möglich: {str(e)[:200]}", True
            protokoll({"ereignis": "werkzeug", "person": person["kennung"], "werkzeug": name,
                       "agent": str(argumente.get("agent", ""))[:40] if name == "auftrag_geben" else "",
                       "ok": not fehler, "ms": int((time.monotonic() - beginn) * 1000)})
            return ok({"content": [{"type": "text", "text": text}], "isError": fehler})
        return self.senden(200, {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "Method not found"}})


def main():
    DATEN.mkdir(parents=True, exist_ok=True)
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    print(f"Konnektor auf :{PORT} fuer {RESSOURCE}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
