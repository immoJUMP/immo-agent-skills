#!/usr/bin/env python3
"""Leitstand: Entscheidungskarten der Agenten fuers Handy (nur Python-Standardbibliothek).

Liest die Karten im Format aus agenten/gemeinsam.md aus den Rocket.Chat-Raeumen der Agenten,
fasst Karten desselben Vorgangs zusammen und schreibt Antworten des Inhabers als Antwort im
Thread der Karte. Der Agent sieht eine echte Nachricht des Inhabers und wacht sofort auf.

Sicherheit:
- Laeuft nur im Docker-Netz "web" (Caddy, Rocket.Chat). Agenten erreichen den Dienst nicht direkt.
- Caddy verlangt die Anmeldung und setzt X-Leitstand-Benutzer (Passwort-Login) oder zusaetzlich X-Leitstand-Email
  (Google-Login ueber den Anmeldedienst). daten/leitstand/benutzer.json ordnet Google-Konten Personen zu und sagt,
  wer ausser dem Inhaber freigeben darf. Im Thread antworten darf nur INHABER_BENUTZER: der Leitstand schreibt dort
  mit dem Chat-Konto des Inhabers, andere Personen antworten mit ihrem eigenen Chat-Konto.
- POST nur mit Content-Type application/json und X-Leitstand: 1, nur auf Karten aus dem aktuellen Stand, und nur
  von Caddy (LEITSTAND_NUR_VON): der Konnektor fuer Claude liegt im selben Netz und darf nur lesen.
- Nahaus-Freigaben: die Nahaus-Wache legt schreibende Aufrufe in daten/leitstand/nahaus-freigaben/offen/ ab.
  Der Inhaber sieht Werkzeug und Daten und entscheidet; die Entscheidung (mit Pruefsumme) landet in
  entscheidungen/, die Wache fuehrt nur Aufrufe aus, deren Pruefsumme passt. Agenten kommen an keinen der Ordner.
- Rueckfragen: Fragt der Inhaber im Thread nach (Knopf "Rueckfrage" oder eine Nachricht, die mit "Rueckfrage" beginnt
  oder mit "?" endet), bleibt die Karte offen, bis er danach entscheidet. Im Zweifel bleibt eine Karte offen.
- Kalender-Freigaben: die Google-Wache legt Terminvorschlaege der Agenten in daten/leitstand/kalender-freigaben/offen/
  ab (gleiches Format und gleicher Ablauf wie Nahaus-Freigaben). Den Termin legt nur die Wache an, genau einmal.
- Browser-Auftraege: die Browser-Wache legt Schritte in der Nahaus-Weboberflaeche in daten/leitstand/browser-freigaben/
  offen/ ab (gleicher Ablauf). Nach der Ausfuehrung liegen Verlauf und Screenshots an der Karte (/api/browser-bild).
- Mail-Entwuerfe: Die Postfach-Wache legt jeden Entwurf als Karte in daten/leitstand/entwuerfe/ ab. Der Inhaber
  kann ihn hier senden oder verwerfen; die Entscheidung (mit Pruefsumme) landet in entwuerfe/entscheidungen/,
  die Postfach-Wache sendet nur, wenn der Entwurf in Gmail noch genau der Karte entspricht.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SITE = Path(os.environ.get("LEITSTAND_SITE", "/app/site"))
DATEN = Path(os.environ.get("LEITSTAND_DATEN", "/daten"))
RC_URL = os.environ.get("RC_URL", "http://rocketchat:3000").rstrip("/")
INHABER = os.environ.get("INHABER_BENUTZER", "inhaber")
TAGE = int(os.environ.get("LEITSTAND_TAGE", "14"))
# Entscheidungen (POST) nur von diesem Rechner im Docker-Netz (Caddy). Andere Dienste im Netz "web", etwa der
# Konnektor fuer Claude, duerfen nur lesen. Leer = keine Pruefung (Tests).
NUR_VON = os.environ.get("LEITSTAND_NUR_VON", "").strip()
# Entscheidungen ueber Claude: nur vom Konnektor-Container und mit dem Schluessel, den der Leitstand selbst anlegt
# (daten/leitstand/konnektor-schluessel; der Konnektor liest daten/leitstand nur). Der Klickweg bleibt unveraendert.
KONNEKTOR_VON = os.environ.get("LEITSTAND_KONNEKTOR_VON", "konnektor").strip()
KONNEKTOR_SCHLUESSEL = "konnektor-schluessel"
KONNEKTOR_ARTEN = ("nahaus-freigaben", "kalender-freigaben", "browser-freigaben", "entwuerfe")
CACHE_SEK = 20
FREIGABE_ID = re.compile(r"^N-[0-9a-f]{10}$")
KALENDER_ID = re.compile(r"^K-[0-9a-f]{10}$")
BROWSER_ID = re.compile(r"^B-[0-9a-f]{10}$")
ID_JE_ART = {"nahaus-freigaben": FREIGABE_ID, "kalender-freigaben": KALENDER_ID, "browser-freigaben": BROWSER_ID}
ENTWURF_ID = re.compile(r"^[A-Za-z0-9_-]{1,200}$")
ENTWURF_ANZEIGE = 8000  # Zeichen, die der Leitstand zeigt. Laengere Entwuerfe nur in Gmail senden.

KOPF_RE = re.compile(r"^\s*(🔴|🟡)\s*\**\s*(DRINGEND|ENTSCHEIDUNG)\s*\**\s*(?:[·+,]?\s*(?:⭐\s*)?\**(WICHTIG)\**\s*)?\[\s*V-([^\]\s][^\]]*)\]\s*(.*)$")
ERWAEHNUNG_RE = re.compile(r"^(?:\s*@[\w.-]+[,:]?)+\s*")
RUECKFRAGE_HINWEIS = "(Bitte hier im Thread beantworten und noch nichts ausführen. Ich entscheide danach.)"
OFFEN = ("offen", "rueckfrage", "antwort")
OPTION_RE = re.compile(r"(\d)\)\s*(.+?)(?=\s+\d\)\s|$)")
FELD_RE = re.compile(r"(?i)^(?:(?:neue[rs]?|aktualisierte[rs]?|geänderte[rs]?|überarbeitete[rs]?)\s+)?"
                     r"(lage|vorschlag|optionen)\s*:\s*(.*)$")
LISTE_RE = re.compile(r"^(?:[-•]\s*)?(\d)[.)]\s+(.+)$")
PUNKT_RE = re.compile(r"^[-•]\s+(.+)$")  # Stichpunkt unter "Lage:" oder "Vorschlag:" (Blockformat)
DATEIEN = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
           "/app.css": ("app.css", "text/css; charset=utf-8"), "/manifest.json": ("manifest.json", "application/manifest+json")}
# Marke des Kunden (Logo, Farben, App-Icon): liegt nur auf dem Server unter DATEN/marke, nie im Repo.
APP_ICONS = ("/icon-192.png", "/icon-512.png", "/icon-maskable.png", "/apple-touch-icon.png")
TEAM_BILD = re.compile(r"^/team/([a-z][a-z0-9-]{0,30})\.(svg|jpg)$")
MARKE = {"/marke.css": ("marke.css", "text/css; charset=utf-8"), "/logo.svg": ("logo.svg", "image/svg+xml"),
         "/icon.png": ("icon.png", "image/png")}
WICHTIG_MAX = 500

_sperre = threading.Lock()
_cache: dict = {"zeit": 0.0, "lage": None}


def konfig() -> dict:
    try:
        return json.loads((DATEN / "konfig.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"bots": {}, "domain": ""}


def rc_kopf() -> dict | None:
    uid, tok = os.environ.get("LEITSTAND_RC_USER_ID", ""), os.environ.get("LEITSTAND_RC_TOKEN", "")
    return {"X-User-Id": uid, "X-Auth-Token": tok} if uid and tok else None


def rc(methode: str, pfad: str, daten: dict | None = None) -> dict:
    kopf = rc_kopf()
    if not kopf:
        raise RuntimeError("kein Rocket.Chat-Zugang fuer den Leitstand")
    body = json.dumps(daten).encode() if daten is not None else None
    req = urllib.request.Request(f"{RC_URL}/api/v1/{pfad}", data=body, method=methode,
                                 headers={**kopf, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Rocket.Chat {pfad.split('?')[0]}: HTTP {e.code}") from None


def zeit(s: str | dict | None) -> datetime | None:
    if isinstance(s, dict):
        s = s.get("$date")
    if not s:
        return None
    if isinstance(s, (int, float)):
        return datetime.fromtimestamp(s / 1000, tz=timezone.utc)
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def karte_lesen(text: str) -> dict | None:
    zeilen = [z.strip() for z in (text or "").splitlines() if z.strip()]
    if not zeilen:
        return None
    m = KOPF_RE.match(zeilen[0])
    if not m:
        return None
    k = {"dringend": m.group(2) == "DRINGEND", "wichtig_agent": bool(m.group(3)), "vorgang": m.group(4).strip(),
         "titel": m.group(5).strip(" *") or "(ohne Titel)",
         "lage": "", "vorschlag": "", "optionen": []}
    k.update(felder_lesen(zeilen[1:]))
    return k


def optionen_lesen(wert: str) -> list:
    return [{"nr": n, "text": t.strip().rstrip(".;,").strip()} for n, t in OPTION_RE.findall(wert)]


def felder_lesen(zeilen: list) -> dict:
    """Zeilen "Lage:", "Vorschlag:", "Optionen:" einer Karte oder eines Nachtrags im Thread.

    Agenten weichen vom Format ab ("Neue Optionen:", Optionen in den Folgezeilen, "1." statt "1)",
    Spiegelstriche, Fettdruck). Nummerierte Zeilen direkt unter "Optionen:" zaehlen deshalb mit,
    bis die erste andere Zeile kommt. Nummern im Fliesstext ohne Kopfzeile sind keine Optionen.
    """
    k: dict = {}
    sammeln = False
    punkte = ""  # Blockformat: Stichpunkte "- ..." unter "Lage:" oder "Vorschlag:" werden " · "-getrennt angehaengt
    for z in zeilen:
        z2 = z.strip().lstrip("*_ ").replace("**", "").strip()
        m = FELD_RE.match(z2)
        if m:
            feld, wert = m.group(1).lower(), m.group(2).strip()
            sammeln = feld == "optionen"
            punkte = "" if sammeln else feld
            if sammeln:
                k["optionen"] = optionen_lesen(wert)[:5]
            else:
                k[feld] = wert[:600]
            continue
        if punkte:
            m = PUNKT_RE.match(z.strip())
            if m and not LISTE_RE.match(z.strip()):
                k[punkte] = " · ".join(x for x in (k[punkte], m.group(1).replace("**", "").strip()) if x)[:600]
                continue
            if z.strip():
                punkte = ""
        if not sammeln:
            continue
        if not z2:
            sammeln = not k["optionen"]  # Leerzeile direkt unter der Kopfzeile ist erlaubt
            continue
        m = LISTE_RE.match(z2)
        if not m:
            sammeln = False
            continue
        k["optionen"] = (k["optionen"] + optionen_lesen(f"{m.group(1)}) {m.group(2)}"))[:5]
    if "optionen" in k and not k["optionen"]:
        del k["optionen"]
    return k


def ohne_erwaehnung(text: str) -> str:
    return ERWAEHNUNG_RE.sub("", text or "", count=1).strip()


def ist_rueckfrage(text: str) -> bool:
    """Frage statt Entscheidung? Beginnt mit "Rueckfrage"/"Frage" oder endet mit "?". Im Zweifel: Frage (Karte bleibt offen)."""
    t = ohne_erwaehnung(text).replace(RUECKFRAGE_HINWEIS, "").strip()
    if re.match(r"(?i)^(r(ü|ue)ckfrage|frage)\b", t):
        return True
    if re.match(r"(?i)^entscheidung\s*:", t):
        return False
    return t.endswith("?")


def thread_auswerten(k: dict, nachrichten: list, bot_ids: set) -> None:
    """Ganzer Verlauf im Thread, Status der Karte und ein neuer Vorschlag des Agenten nach einer Rueckfrage."""
    verlauf, letzte_mensch = [], None
    for n in nachrichten:
        wer = n.get("u", {})
        art = "agent" if wer.get("_id") in bot_ids else "mensch"
        voll = n.get("msg") or ""
        anzeige = ohne_erwaehnung(voll).replace(RUECKFRAGE_HINWEIS, "").strip() if art == "mensch" else voll
        verlauf.append({"art": art, "wer": wer.get("name") or wer.get("username", ""), "text": anzeige[:1500],
                        "zeit": (zeit(n.get("ts")) or datetime.now(timezone.utc)).isoformat(),
                        "rueckfrage": art == "mensch" and ist_rueckfrage(voll)})
        if art == "mensch":
            letzte_mensch = len(verlauf) - 1
        else:
            neu = felder_lesen(voll.splitlines())
            if neu.get("vorschlag") or neu.get("optionen"):
                k.update({f: neu[f] for f in ("lage", "vorschlag", "optionen") if f in neu})
                k["vorschlag_neu"] = True
    k["verlauf"] = verlauf[-12:]
    k["mensch"] = next((e for e in reversed(verlauf) if e["art"] == "mensch"), None)
    k["rueckmeldung"] = next((e for e in reversed(verlauf) if e["art"] == "agent"), None)
    k["menschen_antwort"] = letzte_mensch is not None
    if letzte_mensch is None:
        k["status"] = "offen"
    elif verlauf[letzte_mensch]["rueckfrage"]:
        k["status"] = "antwort" if any(e["art"] == "agent" for e in verlauf[letzte_mensch + 1:]) else "rueckfrage"
    else:
        k["status"] = "beantwortet"


def lage_bauen() -> dict:
    kfg = konfig()
    bots = kfg.get("bots", {})
    bot_ids = {b.get("user_id") for b in bots.values()}
    seit = (datetime.now(timezone.utc) - timedelta(days=TAGE)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    karten, team, fehler = [], [], []
    for slug, b in bots.items():
        letzte = None
        try:
            d = rc("GET", f"groups.history?roomId={urllib.parse.quote(b['rid'])}&count=300&oldest={seit}")
            nachrichten = d.get("messages") or []
        except (RuntimeError, KeyError) as e:
            fehler.append(f"{b.get('name', slug)}: {e}")
            nachrichten = []
        for n in nachrichten:
            if n.get("u", {}).get("_id") != b.get("user_id") or n.get("tmid"):
                continue
            t = zeit(n.get("ts"))
            letzte = max(letzte, t) if letzte and t else (t or letzte)
            k = karte_lesen(n.get("msg", ""))
            if not k:
                continue
            k.update({"id": n["_id"], "rid": b["rid"], "agent": slug, "agent_name": b.get("name", slug),
                      "emoji": b.get("emoji", "🤖"), "raum": b.get("raum", slug), "zeit": t.isoformat() if t else "",
                      "antworten": int(n.get("tcount") or 0), "menschen_antwort": bool(set(n.get("replies") or []) - bot_ids)})
            karten.append(k)
        team.append({"slug": slug, "name": b.get("name", slug), "rolle": b.get("rolle", ""), "emoji": b.get("emoji", "🤖"),
                     "raum": b.get("raum", slug), "letzte": letzte.isoformat() if letzte else ""})
    # Thread lesen: ganzer Verlauf (die neuesten 50), Rueckfragen und Antworten
    for k in karten:
        if not k["antworten"]:
            continue
        try:
            d = rc("GET", f"chat.getThreadMessages?tmid={urllib.parse.quote(k['id'])}&count=50&sort=" + urllib.parse.quote('{"ts":-1}'))
        except RuntimeError:
            continue
        thread_auswerten(k, sorted(d.get("messages") or [], key=lambda n: zeit(n.get("ts")) or datetime.min.replace(tzinfo=timezone.utc)), bot_ids)
    # Dubletten: gleicher Vorgang = eine Karte, die neueste fuehrt. Aliase schreibt der Doktor (Ausloeser), wenn ein
    # Agent im selben Mailverlauf eine zweite Vorgangsnummer vergeben hat.
    alias = vorgang_alias()
    gruppen: dict = {}
    for k in sorted(karten, key=lambda x: x["zeit"], reverse=True):
        schluessel = vorgang_kanonisch(k["vorgang"], alias)
        if schluessel in gruppen:
            haupt = gruppen[schluessel]
            haupt["fruehere"].append({"id": k["id"], "zeit": k["zeit"], "titel": k["titel"]})
            haupt["dringend"] = haupt["dringend"] or k["dringend"]
            haupt["wichtig_agent"] = haupt["wichtig_agent"] or k["wichtig_agent"]
        else:
            k["fruehere"] = []
            gruppen[schluessel] = k
    zusammen = list(gruppen.values())
    markiert = wichtig_lesen()
    objekte = objekte_lesen()
    for k in zusammen:
        k["objekt"] = objekt_finden(k, objekte)
        k["wichtig_schluessel"] = wichtig_schluessel(k["agent"], vorgang_kanonisch(k["vorgang"], alias))
        k["wichtig_inhaber"] = markiert.get(k["wichtig_schluessel"])
        k["wichtig"] = k["wichtig_inhaber"] if k["wichtig_inhaber"] is not None else k["wichtig_agent"]
        k.setdefault("status", "beantwortet" if k["menschen_antwort"] else "offen")
        k.setdefault("verlauf", [])
    offen = sorted([k for k in zusammen if k["status"] in OFFEN],
                   key=lambda x: (not x["dringend"], x["status"] == "rueckfrage", x["zeit"]))
    erledigt = sorted([k for k in zusammen if k["status"] not in OFFEN], key=lambda x: x["zeit"], reverse=True)[:40]
    try:
        status = json.loads((DATEN / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = {}
    try:  # geschrieben vom Doktor (doktor wiedervorlagen, alle 5 Minuten)
        wiedervorlagen = json.loads((DATEN / "wiedervorlagen.json").read_text(encoding="utf-8")).get("wiedervorlagen") or []
    except (OSError, ValueError, AttributeError):
        wiedervorlagen = []
    return {"stand": datetime.now(timezone.utc).isoformat(), "domain": kfg.get("domain", ""), "firma": kfg.get("firma", ""),
            "offen": offen, "erledigt": erledigt, "entwuerfe": entwuerfe_lesen(bots), "nahaus": nahaus_lesen(bots), "kalender": nahaus_lesen(bots, "kalender-freigaben", KALENDER_ID, "📅"), "browser": nahaus_lesen(bots, "browser-freigaben", BROWSER_ID, "🌐"), "wiedervorlagen": wiedervorlagen[:50], "team": team, "status": status, "fehler": fehler,
            "doppelt_zusammengefasst": sum(len(k["fruehere"]) for k in zusammen), "rc_bereit": rc_kopf() is not None}


# ---------------------------------------------------------------- Haeuser
# daten/leitstand/objekte.json (nur auf dem Server, Kundendaten):
#   {"objekte": [{"name": "Musterweg 1 (H1)", "kennungen": ["H1", "MW1"], "strassen": ["Musterweg 1"]}]}
# Zuordnung einer Karte: 1. laengste Kennung am Anfang der Vorgangsnummer (danach keine Ziffer, damit H1 nicht
# H11 trifft), 2. unbekanntes Hauskuerzel H<n> als eigenes Haus, 3. genau eine bekannte Strasse in Titel oder Lage.
# Sonst "" (die Ansicht zeigt das als "Allgemein"). Mehrere Strassen sind bewusst kein Treffer.

def _strasse_norm(s: str) -> str:
    s = re.sub(r"stra(ß|ss)e|str\.?", "str", str(s or "").lower())
    return re.sub(r"\s+", "", s)


def objekte_lesen() -> list:
    try:
        roh = json.loads((DATEN / "objekte.json").read_text(encoding="utf-8")).get("objekte") or []
    except (OSError, ValueError, AttributeError):
        return []
    aus = []
    for o in roh if isinstance(roh, list) else []:
        if isinstance(o, dict) and str(o.get("name") or "").strip():
            aus.append({"name": str(o["name"]).strip()[:80],
                        "kennungen": [str(x).strip().lower() for x in o.get("kennungen") or [] if str(x).strip()],
                        "strassen": [_strasse_norm(x) for x in o.get("strassen") or [] if str(x).strip()]})
    return aus


def _enthaelt(text: str, teil: str) -> bool:
    i = text.find(teil)
    while i >= 0:
        if not text[i + len(teil):i + len(teil) + 1].isdigit():
            return True
        i = text.find(teil, i + 1)
    return False


def objekt_finden(k: dict, objekte: list) -> str:
    v = re.sub(r"\s+", "", (k.get("vorgang") or "").lower())
    name, laenge = "", 0
    for o in objekte:
        for kenn in o["kennungen"]:
            if len(kenn) > laenge and v.startswith(kenn) and not v[len(kenn):len(kenn) + 1].isdigit():
                name, laenge = o["name"], len(kenn)
    if name:
        return name
    m = re.match(r"h(\d{1,3})(?!\d)", v)
    if m:
        return f"H{m.group(1)}"
    text = _strasse_norm(" ".join([k.get("titel") or "", k.get("lage") or ""]))
    treffer = {o["name"] for o in objekte if any(_enthaelt(text, s) for s in o["strassen"])}
    return treffer.pop() if len(treffer) == 1 else ""


def wichtig_schluessel(agent: str, vorgang: str) -> str:
    return f"{agent}:{vorgang}"


def wichtig_lesen() -> dict:
    """Eisenhower-Achse "wichtig", vom Inhaber gesetzt: {"agent:vorgang": true|false}. Fehlt ein Eintrag, gilt die Markierung des Agenten."""
    try:
        d = json.loads((DATEN / "wichtig.json").read_text(encoding="utf-8"))
        return {str(k): bool(v) for k, v in d.items()} if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def wichtig_setzen(benutzer: str, d: dict) -> tuple[int, dict]:
    schluessel, wert = str(d.get("schluessel") or ""), d.get("wichtig")
    if not re.fullmatch(r"[a-z0-9_-]{1,40}:[^\s]{1,80}", schluessel) or wert not in (True, False, None):
        return 400, {"fehler": "ungueltige Markierung"}
    with _sperre:
        m = wichtig_lesen()
        if wert is None:
            m.pop(schluessel, None)
        else:
            m[schluessel] = wert
        m = dict(list(m.items())[-WICHTIG_MAX:])
        DATEN.mkdir(parents=True, exist_ok=True)
        tmp = DATEN / "wichtig.json.neu"
        tmp.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, DATEN / "wichtig.json")
    protokoll({"zeit": datetime.now(timezone.utc).isoformat(), "von": benutzer, "art": "wichtig", "schluessel": schluessel, "wichtig": wert})
    return 200, {"ok": True}


def _alias_datei(name: str) -> dict:
    try:
        roh = json.loads((DATEN / name).read_text(encoding="utf-8")).get("alias") or {}
        if not isinstance(roh, dict):
            return {}
    except (OSError, ValueError, AttributeError):
        return {}
    return {re.sub(r"\s+", "", str(a).lower()): str(z) for a, z in roh.items()}


def vorgang_alias() -> dict:
    """{"alias": {vorgang_klein_ohne_leerraum: kanonischer_vorgang}} aus zwei Dateien in daten/leitstand/:
    vorgang-alias.json schreibt der Doktor bei jedem Lauf neu (gleicher Mailverlauf), vorgang-zusammen.json
    pflegt ein Mensch (von Hand zusammengefuehrte Vorgaenge) und gewinnt bei Widerspruch."""
    return {**_alias_datei("vorgang-alias.json"), **_alias_datei("vorgang-zusammen.json")}


def vorgang_kanonisch(vorgang: str, alias: dict) -> str:
    s = re.sub(r"\s+", "", (vorgang or "").lower())
    weg = [s]
    while s in alias:  # Ketten aufloesen
        s = re.sub(r"\s+", "", alias[s].lower())
        if s in weg:  # Kreis: alle Glieder bekommen denselben Schluessel
            return min(weg[weg.index(s):])
        weg.append(s)
    return s


def entwuerfe_lesen(bots: dict) -> list:
    """Karten der Postfach-Wache (daten/leitstand/entwuerfe/*.json): genau das, was in Gmail als Entwurf liegt."""
    grenze = time.time() - TAGE * 86400
    liste = []
    for f in (DATEN / "entwuerfe").glob("*.json"):
        try:
            if f.stat().st_mtime < grenze:
                continue
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        b = bots.get(d.get("agent"), {})
        liste.append({"id": str(d.get("entwurf_id", f.stem))[:80], "agent": d.get("agent", ""),
                      "agent_name": b.get("name", d.get("agent", "")), "emoji": b.get("emoji", "✉️"),
                      "an": str(d.get("an", ""))[:200], "betreff": str(d.get("betreff", ""))[:300],
                      "text": str(d.get("text", ""))[:ENTWURF_ANZEIGE], "vollstaendig": len(str(d.get("text", ""))) <= ENTWURF_ANZEIGE,
                      "dmarc": d.get("dmarc", ""),
                      "grund": d.get("empfaenger_grund", ""), "pruefsumme": str(d.get("pruefsumme", ""))[:64],
                      "stand": ("verfallen" if not d.get("stand") and f.stat().st_mtime < time.time() - 7 * 86400
                                else str(d.get("stand") or "wartet")[:20]),
                      "ergebnis": str(d.get("ergebnis", ""))[:300], "von": str(d.get("von", ""))[:80],
                      "entschieden": (DATEN / "entwuerfe" / "entscheidungen" / f.name).exists(),
                      "zeit": datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).isoformat()})
    return sorted(liste, key=lambda x: x["zeit"], reverse=True)[:40]


def nahaus_lesen(bots: dict, art: str = "nahaus-freigaben", id_re=FREIGABE_ID, emoji: str = "🏠") -> list:
    """Offene Freigaben (daten/leitstand/<art>/offen/*.json) und die letzten erledigten. Nahaus und Kalender."""
    liste = []
    for ordner in ("offen", "erledigt"):
        for f in (DATEN / art / ordner).glob(id_re.pattern[1:2] + "-*.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not id_re.match(str(d.get("id", ""))):
                continue
            b = bots.get(d.get("agent"), {})
            # Browser-Auftraege zeigen ihre Schritte auch danach: der Inhaber vergleicht sie mit den Screenshots.
            argumente = (json.dumps(d.get("argumente"), ensure_ascii=False, indent=1)
                         if ordner == "offen" or art == "browser-freigaben" else "")
            liste.append({"id": d["id"], "agent": d.get("agent", ""), "agent_name": b.get("name", d.get("agent", "")),
                          "emoji": b.get("emoji", emoji), "werkzeug": str(d.get("werkzeug", ""))[:120],
                          "argumente": argumente, "vollstaendig": len(argumente) <= 12000,
                          "pruefsumme": str(d.get("pruefsumme", ""))[:64], "stand": "wartet" if ordner == "offen" else str(d.get("stand", "")),
                          "ergebnis": str(d.get("ergebnis", ""))[:500], "von": str(d.get("von", ""))[:80],
                          "verlauf": [{"was": str(v.get("was", ""))[:400], "stand": str(v.get("stand", ""))[:20]}
                                      for v in (d.get("verlauf") or [])[:20] if isinstance(v, dict)],
                          "bilder": min(int(d.get("bilder") or 0), 40),
                          "zeit": datetime.fromtimestamp(float(d.get("erledigt_zeit") or d.get("zeit") or 0), tz=timezone.utc).isoformat()})
    offen = sorted([x for x in liste if x["stand"] == "wartet"], key=lambda x: x["zeit"])
    erledigt = sorted([x for x in liste if x["stand"] != "wartet"], key=lambda x: x["zeit"], reverse=True)[:20]
    return offen + erledigt


def entwurf_entscheiden(benutzer: str, d: dict) -> tuple[int, dict]:
    """Senden oder Verwerfen eines Mail-Entwurfs. Ausfuehren macht die Postfach-Wache, nicht der Leitstand."""
    eid, summe, entscheidung = str(d.get("id") or ""), str(d.get("pruefsumme") or ""), d.get("entscheidung")
    if not ENTWURF_ID.match(eid) or entscheidung not in ("ja", "nein") or not re.fullmatch(r"[0-9a-f]{64}", summe):
        return 400, {"fehler": "ungueltige Entscheidung"}
    try:
        karte = json.loads((DATEN / "entwuerfe" / f"{eid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 404, {"fehler": "Entwurf nicht (mehr) im Leitstand"}
    if karte.get("pruefsumme") != summe:
        return 409, {"fehler": "Der Entwurf hat sich geaendert. Neu laden und noch einmal pruefen."}
    if (karte.get("stand") or "wartet") != "wartet":
        return 409, {"fehler": "Schon entschieden."}
    if entscheidung == "ja" and len(str(karte.get("text", ""))) > ENTWURF_ANZEIGE:
        return 409, {"fehler": "Zu lang, um ihn hier vollstaendig zu pruefen. Bitte in Gmail senden."}
    ziel = DATEN / "entwuerfe" / "entscheidungen"
    ziel.mkdir(parents=True, exist_ok=True)
    if (ziel / f"{eid}.json").exists():
        return 409, {"fehler": "Schon entschieden, die Postfach-Wache arbeitet daran."}
    tmp = ziel / f".{eid}.neu"
    tmp.write_text(json.dumps({"id": eid, "pruefsumme": summe, "entscheidung": entscheidung, "von": benutzer,
                               "zeit": time.time()}), encoding="utf-8")
    os.replace(tmp, ziel / f"{eid}.json")
    protokoll({"zeit": datetime.now(timezone.utc).isoformat(), "von": benutzer, "entwurf": eid,
               "agent": karte.get("agent"), "an": karte.get("an"), "entscheidung": entscheidung})
    b = konfig().get("bots", {}).get(karte.get("agent"), {})
    if b.get("rid") and rc_kopf():  # Agent erfaehrt es; die Entscheidung gilt auch ohne diese Nachricht
        text = (f"@{karte['agent']} Entwurf an {karte.get('an')} (\"{str(karte.get('betreff', ''))[:80]}\"): "
                + ("vom Inhaber zum Senden freigegeben, die Postfach-Wache schickt ihn jetzt ab."
                   if entscheidung == "ja" else "vom Inhaber verworfen, nicht gesendet."))
        try:
            rc("POST", "chat.postMessage", {"roomId": b["rid"], "text": text})
        except RuntimeError:
            pass
    return 200, {"ok": True}


def nahaus_entscheiden(benutzer: str, d: dict, art: str = "nahaus-freigaben") -> tuple[int, dict]:
    kalender, browser = art == "kalender-freigaben", art == "browser-freigaben"
    fid, summe, entscheidung = str(d.get("id") or ""), str(d.get("pruefsumme") or ""), d.get("entscheidung")
    if not ID_JE_ART[art].match(fid) or entscheidung not in ("ja", "nein") \
            or not re.fullmatch(r"[0-9a-f]{64}", summe):
        return 400, {"fehler": "ungueltige Freigabe"}
    try:
        offen = json.loads((DATEN / art / "offen" / f"{fid}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 404, {"fehler": "Freigabe nicht (mehr) offen"}
    if offen.get("pruefsumme") != summe:
        return 409, {"fehler": "Die Freigabe hat sich geaendert. Neu laden und noch einmal pruefen."}
    if len(json.dumps(offen.get("argumente"), ensure_ascii=False, indent=1)) > 12000 and entscheidung == "ja":
        return 400, {"fehler": "Zu gross, um sie hier vollstaendig zu pruefen. Bitte ablehnen und kleiner vorlegen lassen."}
    ziel = DATEN / art / "entscheidungen"
    ziel.mkdir(parents=True, exist_ok=True)
    if (ziel / f"{fid}.json").exists():
        return 409, {"fehler": "Schon entschieden, die Wache arbeitet daran."}
    tmp = ziel / f".{fid}.neu"
    tmp.write_text(json.dumps({"id": fid, "pruefsumme": summe, "entscheidung": entscheidung, "von": benutzer,
                               "zeit": time.time()}), encoding="utf-8")
    os.replace(tmp, ziel / f"{fid}.json")
    protokoll({"zeit": datetime.now(timezone.utc).isoformat(), "von": benutzer,
               ("kalender_freigabe" if kalender else "browser_freigabe" if browser else "nahaus_freigabe"): fid,
               "agent": offen.get("agent"), "werkzeug": offen.get("werkzeug"), "entscheidung": entscheidung})
    b = konfig().get("bots", {}).get(offen.get("agent"), {})
    if b.get("rid") and rc_kopf():  # Agent aufwecken; die Entscheidung selbst gilt auch ohne diese Nachricht
        if browser:
            text = (f"@{offen['agent']} Browser-Auftrag {fid} (\"{str((offen.get('argumente') or {}).get('titel', ''))[:80]}\"): "
                    + ("freigegeben, die Browser-Wache fuehrt ihn jetzt in Nahaus aus." if entscheidung == "ja"
                       else "abgelehnt, nichts geaendert.") + " Ergebnis mit nahaus_browser_freigabe_status pruefen.")
        elif kalender:
            text = (f"@{offen['agent']} Terminvorschlag {fid} (\"{str((offen.get('argumente') or {}).get('titel', ''))[:80]}\"): "
                    + ("freigegeben, die Google-Wache traegt ihn jetzt ein." if entscheidung == "ja"
                       else "abgelehnt, nichts eingetragen.") + " Stand mit kalender freigaben pruefen.")
        else:
            text = (f"@{offen['agent']} Nahaus-Freigabe {fid} ({offen.get('werkzeug')}): "
                    + ("freigegeben, die Nahaus-Wache fuehrt sie jetzt aus." if entscheidung == "ja" else "abgelehnt, nichts geaendert.")
                    + " Ergebnis mit nahaus_freigabe_status pruefen.")
        try:
            rc("POST", "chat.postMessage", {"roomId": b["rid"], "text": text})
        except RuntimeError:
            pass
    return 200, {"ok": True}


def lage(frisch: bool = False) -> dict:
    with _sperre:
        if frisch or not _cache["lage"] or time.time() - _cache["zeit"] > CACHE_SEK:
            _cache["lage"], _cache["zeit"] = lage_bauen(), time.time()
        return _cache["lage"]


def protokoll(eintrag: dict) -> None:
    DATEN.mkdir(parents=True, exist_ok=True)
    with (DATEN / "entscheidungen.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(eintrag, ensure_ascii=False) + "\n")


def von_caddy(adresse: str) -> bool:
    """Absender ist Caddy (Adresse ueber den Docker-DNS-Namen). Faellt die Aufloesung aus, gilt: nein."""
    if not NUR_VON:
        return True
    try:
        return adresse in {a[4][0] for a in socket.getaddrinfo(NUR_VON, None)}
    except OSError:
        return False


def personen() -> dict:
    """benutzer.json: {"konten": {"mail@firma.de": "kennung"}, "benutzer": {"kennung": {"name": "...", "freigeben": true}}}."""
    try:
        d = json.loads((DATEN / "benutzer.json").read_text())
    except (OSError, ValueError):
        return {"konten": {}, "benutzer": {}}
    konten = {str(k).strip().lower(): str(v) for k, v in (d.get("konten") or {}).items()}
    benutzer = {str(k): v for k, v in (d.get("benutzer") or {}).items() if isinstance(v, dict)}
    return {"konten": konten, "benutzer": benutzer}


def konnektor_schluessel() -> str:
    """Schluessel fuer Entscheidungen ueber den Konnektor; beim ersten Aufruf angelegt (nur Besitzer darf lesen)."""
    pfad = DATEN / KONNEKTOR_SCHLUESSEL
    try:
        wert = pfad.read_text(encoding="utf-8").strip()
        if len(wert) >= 32:
            return wert
    except OSError:
        pass
    try:
        DATEN.mkdir(parents=True, exist_ok=True)
        tmp = pfad.with_name("." + pfad.name + ".neu")
        tmp.write_text(secrets.token_urlsafe(32), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, pfad)
        return pfad.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def von_konnektor(adresse: str) -> bool:
    if not KONNEKTOR_VON:
        return False
    try:
        return adresse in {a[4][0] for a in socket.getaddrinfo(KONNEKTOR_VON, None)}
    except OSError:
        return False


def darf_ueber_claude(person: str, art: str) -> bool:
    """Freigabe ueber Claude: "konnektor_freigaben": true UND Freigaberecht fuer diese Kartenart
    (Inhaber, "freigeben": true oder "freigeben": [Kartenarten]). Ein Listenrecht gilt nur hier, nicht fuer den Klickweg."""
    b = personen()["benutzer"].get(person or "", {})
    if not person or b.get("konnektor_freigaben") is not True:
        return False
    f = b.get("freigeben")
    return person == INHABER or f is True or (isinstance(f, list) and art in f)


def konnektor_entscheidung(d: dict) -> tuple[int, dict]:
    """Entscheidung, die die Person im Formular des Konnektors getroffen hat. Gebucht wird ueber dieselben Funktionen
    wie der Klick im Leitstand; "von" vermerkt den Weg."""
    art, person = d.get("art"), str(d.get("person") or "")
    if art not in KONNEKTOR_ARTEN or not re.fullmatch(r"[a-z0-9_.-]{1,40}", person):
        return 400, {"fehler": "ungueltige Entscheidung"}
    if not darf_ueber_claude(person, art):
        return 403, {"fehler": "Diese Person darf diese Kartenart nicht über Claude freigeben."}
    von = f"{person} über Claude"
    daten = {k: d.get(k) for k in ("id", "pruefsumme", "entscheidung")}
    if art == "entwuerfe":
        return entwurf_entscheiden(von, daten)
    return nahaus_entscheiden(von, daten, art)


def darf_freigeben(benutzer: str) -> bool:
    return bool(benutzer) and (benutzer == INHABER or personen()["benutzer"].get(benutzer, {}).get("freigeben") is True)


def namen() -> dict:
    return {k: str(v.get("name") or k)[:80] for k, v in personen()["benutzer"].items()}


class Handler(BaseHTTPRequestHandler):
    server_version = "Leitstand"

    def log_message(self, fmt, *args):  # keine Inhalte ins Protokoll
        pass

    def benutzer(self) -> str:
        """Google-Login: E-Mail, zugeordnet ueber benutzer.json (unbekannt bleibt die Adresse, ohne Rechte).
        Passwort-Login: der Benutzername. Beide Koepfe setzt nur Caddy, eingehende Werte verwirft er."""
        email = (self.headers.get("X-Leitstand-Email") or "").strip().lower()
        if email:
            return personen()["konten"].get(email, email)
        return (self.headers.get("X-Leitstand-Benutzer") or "").strip()

    def senden(self, code: int, daten, art="application/json; charset=utf-8"):
        body = daten if isinstance(daten, bytes) else json.dumps(daten, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", art)
        if art.startswith("image/svg"):  # SVG direkt geoeffnet: kein Skript, keine Nachladungen
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        pfad = urllib.parse.urlsplit(self.path).path
        if pfad == "/api/lage":
            try:
                d = dict(lage("frisch=1" in self.path))
            except Exception as e:  # noqa: BLE001
                return self.senden(502, {"fehler": str(e)[:200]})
            d["benutzer"], d["darf_antworten"] = self.benutzer(), self.benutzer() == INHABER and d["rc_bereit"]
            d["darf_freigeben"] = darf_freigeben(self.benutzer())
            d["namen"] = namen()
            return self.senden(200, d)
        if pfad == "/api/gesund":
            return self.senden(200, {"ok": True})
        if pfad == "/api/browser-bild":
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            bid, n = (q.get("id") or [""])[0], (q.get("n") or [""])[0]
            if not BROWSER_ID.match(bid) or not n.isdigit() or not 1 <= int(n) <= 40:
                return self.senden(400, {"fehler": "ungueltig"})
            try:
                return self.senden(200, (DATEN / "browser-freigaben" / "bilder" / f"{bid}-{int(n)}.png").read_bytes(), "image/png")
            except OSError:
                return self.senden(404, {"fehler": "kein Bild"})
        if pfad == "/api/prozesse":  # Prozessliste, vom Doktor aus dem Wissens-Repo erzeugt; nur lesen
            try:
                return self.senden(200, json.loads((DATEN / "prozesse.json").read_text(encoding="utf-8")))
            except (OSError, ValueError):
                return self.senden(200, {"prozesse": []})
        if pfad == "/api/team":  # Team-Profile, vom Doktor aus dem Wissens-Repo erzeugt; nur lesen
            try:
                return self.senden(200, json.loads((DATEN / "team.json").read_text(encoding="utf-8")))
            except (OSError, ValueError):
                return self.senden(200, {"agenten": []})
        m = TEAM_BILD.match(pfad)
        if m:
            try:
                return self.senden(200, (DATEN / "team" / f"{m.group(1)}.{m.group(2)}").read_bytes(),
                                   "image/svg+xml" if m.group(2) == "svg" else "image/jpeg")
            except OSError:
                return self.senden(404, {"fehler": "kein Bild"})
        if pfad == "/manifest.json":  # Marke des Kunden (Name, Farben) vor dem allgemeinen Manifest; ohne Anmeldung abrufbar
            for datei in (DATEN / "marke" / "manifest.json", SITE / "manifest.json"):
                try:
                    return self.senden(200, datei.read_bytes(), "application/manifest+json")
                except OSError:
                    continue
            return self.senden(404, {"fehler": "fehlt"})
        if pfad in APP_ICONS:  # App-Symbole in den Groessen fuer Chrome und iOS, sonst das allgemeine icon.png der Marke
            for datei in (DATEN / "marke" / pfad.lstrip("/"), DATEN / "marke" / "icon.png"):
                try:
                    return self.senden(200, datei.read_bytes(), "image/png")
                except OSError:
                    continue
            return self.senden(404, {"fehler": "keine Marke"})
        if pfad in MARKE:
            name, art = MARKE[pfad]
            try:
                return self.senden(200, (DATEN / "marke" / name).read_bytes(), art)
            except OSError:
                return self.senden(200, b"", art) if name == "marke.css" else self.senden(404, {"fehler": "keine Marke"})
        if pfad in DATEIEN:
            name, art = DATEIEN[pfad]
            try:
                return self.senden(200, (SITE / name).read_bytes(), art)
            except OSError:
                return self.senden(404, {"fehler": "fehlt"})
        return self.senden(404, {"fehler": "unbekannt"})

    def do_POST(self):
        pfad = urllib.parse.urlsplit(self.path).path
        if pfad == "/api/konnektor-entscheidung":
            schluessel = konnektor_schluessel()
            if not von_konnektor(self.client_address[0]) or len(schluessel) < 32 or not hmac.compare_digest(
                    (self.headers.get("X-Konnektor-Schluessel") or "").encode(), schluessel.encode()):
                return self.senden(403, {"fehler": "Entscheidungen nur ueber den Leitstand."})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                d = json.loads(self.rfile.read(min(n, 20000)) or b"{}")
            except ValueError:
                return self.senden(400, {"fehler": "kein JSON"})
            code, antwort = konnektor_entscheidung(d if isinstance(d, dict) else {})
            lage(frisch=True)
            return self.senden(code, antwort)
        if pfad not in ("/api/antwort", "/api/nahaus", "/api/entwurf", "/api/kalender", "/api/browser", "/api/wichtig"):
            return self.senden(404, {"fehler": "unbekannt"})
        if not von_caddy(self.client_address[0]):
            return self.senden(403, {"fehler": "Entscheidungen nur ueber den Leitstand."})
        if self.headers.get("X-Leitstand") != "1" or not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return self.senden(400, {"fehler": "ungueltige Anfrage"})
        if pfad == "/api/antwort" and self.benutzer() != INHABER:
            return self.senden(403, {"fehler": "Im Thread antwortet nur der Inhaber hier, alle anderen im Team-Chat."})
        if not darf_freigeben(self.benutzer()):
            return self.senden(403, {"fehler": "Nur der Inhaber darf entscheiden."})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            d = json.loads(self.rfile.read(min(n, 20000)) or b"{}")
        except ValueError:
            return self.senden(400, {"fehler": "kein JSON"})
        if pfad == "/api/wichtig":
            code, antwort = wichtig_setzen(self.benutzer(), d if isinstance(d, dict) else {})
            lage(frisch=True)
            return self.senden(code, antwort)
        if pfad == "/api/entwurf":
            code, antwort = entwurf_entscheiden(self.benutzer(), d if isinstance(d, dict) else {})
            lage(frisch=True)
            return self.senden(code, antwort)
        if pfad in ("/api/nahaus", "/api/kalender", "/api/browser"):
            code, antwort = nahaus_entscheiden(self.benutzer(), d if isinstance(d, dict) else {},
                                               {"/api/kalender": "kalender-freigaben", "/api/browser": "browser-freigaben"}
                                               .get(pfad, "nahaus-freigaben"))
            lage(frisch=True)
            return self.senden(code, antwort)
        text = str(d.get("text") or "").strip()
        art = d.get("art") or "entscheidung"
        if not text or len(text) > 2000:
            return self.senden(400, {"fehler": "Text fehlt oder ist zu lang"})
        if art not in ("entscheidung", "rueckfrage"):
            return self.senden(400, {"fehler": "unbekannte Art"})
        aktuell = lage()
        karte = next((k for k in aktuell["offen"] + aktuell["erledigt"] if k["id"] == d.get("karte")), None)
        if not karte:
            return self.senden(404, {"fehler": "Karte nicht (mehr) im Leitstand"})
        try:
            nachricht = (f"@{karte['agent']} Rückfrage: {re.sub(r'(?i)^r(ü|ue)ckfrage\s*:?\s*', '', text)}\n{RUECKFRAGE_HINWEIS}"
                         if art == "rueckfrage" else f"@{karte['agent']} {text}")
            r = rc("POST", "chat.postMessage", {"roomId": karte["rid"], "tmid": karte["id"], "text": nachricht})
        except RuntimeError as e:
            return self.senden(502, {"fehler": str(e)})
        if not r.get("success"):
            return self.senden(502, {"fehler": "Rocket.Chat hat die Antwort nicht angenommen"})
        protokoll({"zeit": datetime.now(timezone.utc).isoformat(), "von": self.benutzer(), "karte": karte["id"],
                   "agent": karte["agent"], "vorgang": karte["vorgang"], "art": art, "text": text})
        lage(frisch=True)
        return self.senden(200, {"ok": True})


if __name__ == "__main__":
    konnektor_schluessel()
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
