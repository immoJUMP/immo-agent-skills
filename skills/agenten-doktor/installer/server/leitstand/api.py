#!/usr/bin/env python3
"""Leitstand: Entscheidungskarten der Agenten fuers Handy (nur Python-Standardbibliothek).

Liest die Karten im Format aus agenten/gemeinsam.md aus den Rocket.Chat-Raeumen der Agenten,
fasst Karten desselben Vorgangs zusammen und schreibt Antworten des Inhabers als Antwort im
Thread der Karte. Der Agent sieht eine echte Nachricht des Inhabers und wacht sofort auf.

Sicherheit:
- Laeuft nur im Docker-Netz "web" (Caddy, Rocket.Chat). Agenten erreichen den Dienst nicht direkt.
- Caddy verlangt die Anmeldung und setzt X-Leitstand-Benutzer (Passwort-Login) oder zusaetzlich X-Leitstand-Email
  (Google-Login ueber den Anmeldedienst). daten/leitstand/benutzer.json ordnet Google-Konten Personen zu und sagt,
  wer ausser dem Inhaber freigeben darf. Im Thread antworten darf INHABER_BENUTZER und wer "antworten": true hat.
  Der Leitstand schreibt dort immer mit dem Chat-Konto des Inhabers. Damit der Agent nie eine fremde Antwort fuer die
  des Inhabers haelt, setzt der Leitstand bei allen anderen selbst "[Name, Rolle]" davor.
- Ansichten: "ansicht" in benutzer.json (geschaeftsfuehrung, verwaltung) bestimmt, welche Karten eine Person bekommt
  und entscheiden darf. Gefiltert wird hier, nicht im Browser. Regeln und Vertretung: stapel.py.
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
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stapel  # noqa: E402  Reihenfolge, Ansichten und Vertretung

SITE = Path(os.environ.get("LEITSTAND_SITE", "/app/site"))
DATEN = Path(os.environ.get("LEITSTAND_DATEN", "/daten"))
RC_URL = os.environ.get("RC_URL", "http://rocketchat:3000").rstrip("/")
INHABER = os.environ.get("INHABER_BENUTZER", "inhaber")
TAGE = int(os.environ.get("LEITSTAND_TAGE", "14"))
# Offene Karten bleiben laenger stehen als erledigte: was nach TAGE noch niemand beantwortet hat, darf nicht verschwinden.
TAGE_OFFEN = max(TAGE, int(os.environ.get("LEITSTAND_TAGE_OFFEN", "60")))
SEITEN_MAX = 20  # Verlauf je Raum in Seiten zu 100 Nachrichten
# Entscheidungen (POST) nur von diesem Rechner im Docker-Netz (Caddy). Andere Dienste im Netz "web", etwa der
# Konnektor fuer Claude, duerfen nur lesen. Leer = keine Pruefung (Tests).
NUR_VON = os.environ.get("LEITSTAND_NUR_VON", "").strip()
# Entscheidungen ueber Claude: nur vom Konnektor-Container und mit dem Schluessel, den der Leitstand selbst anlegt
# (daten/leitstand/konnektor-schluessel; der Konnektor liest daten/leitstand nur). Der Klickweg bleibt unveraendert.
KONNEKTOR_VON = os.environ.get("LEITSTAND_KONNEKTOR_VON", "konnektor").strip()
KONNEKTOR_SCHLUESSEL = "konnektor-schluessel"
QUELLE_JE_ART = {"nahaus-freigaben": "nahaus", "kalender-freigaben": "kalender", "browser-freigaben": "browser", "entwuerfe": "entwuerfe"}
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
                     r"(lage|vorschlag|optionen|verlauf|betrag|frist|bereich)\s*:\s*(.*)$")
FELD_MAX = {"lage": 600, "vorschlag": 600, "vorgeschichte": 1500}
VERMERK_RE = re.compile(r"^\[([^\[\]\n]{1,120})\]\s*")  # "[Name, Rolle] ...", setzt nur der Leitstand
LISTE_RE = re.compile(r"^(?:[-•]\s*)?(\d)[.)]\s+(.+)$")
PUNKT_RE = re.compile(r"^[-•]\s+(.+)$")  # Stichpunkt unter "Lage:" oder "Vorschlag:" (Blockformat)
DATEIEN = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
           "/stapel.js": ("stapel.js", "text/javascript; charset=utf-8"),
           "/app.css": ("app.css", "text/css; charset=utf-8"), "/manifest.json": ("manifest.json", "application/manifest+json")}
# Marke des Kunden (Logo, Farben, App-Icon): liegt nur auf dem Server unter DATEN/marke, nie im Repo.
APP_ICONS = ("/icon-192.png", "/icon-512.png", "/icon-maskable.png", "/apple-touch-icon.png")
TEAM_BILD = re.compile(r"^/team/([a-z][a-z0-9-]{0,30})\.(svg|jpg)$")
MARKE = {"/marke.css": ("marke.css", "text/css; charset=utf-8"), "/logo.svg": ("logo.svg", "image/svg+xml"),
         "/icon.png": ("icon.png", "image/png")}
WICHTIG_MAX = 500

_sperre = threading.Lock()
_antwort_sperre = threading.Lock()  # pruefen und schreiben in einem Zug, damit zwei Personen nicht doppelt entscheiden
_cache: dict = {"zeit": 0.0, "lage": None}
_threads: dict = {}  # Karten-ID -> (Zahl der Antworten, letzte Antwort, geholt um, Nachrichten)
THREAD_SEK = 600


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
            feld = "vorgeschichte" if feld == "verlauf" else feld  # "verlauf" ist schon der Thread
            sammeln = feld == "optionen"
            punkte = "" if sammeln else feld
            if sammeln:
                k["optionen"] = optionen_lesen(wert)[:5]
            else:
                k[feld] = wert[:FELD_MAX.get(feld, 80)]
            continue
        if punkte:
            m = PUNKT_RE.match(z.strip())
            if m and not LISTE_RE.match(z.strip()):
                k[punkte] = " · ".join(x for x in (k[punkte], m.group(1).replace("**", "").strip()) if x)[:FELD_MAX.get(punkte, 80)]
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
    t = VERMERK_RE.sub("", ohne_erwaehnung(text)).replace(RUECKFRAGE_HINWEIS, "").strip()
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
        name = wer.get("name") or wer.get("username", "")
        vermerk = (VERMERK_RE.match(anzeige) if art == "mensch" and wer.get("_id") == os.environ.get("LEITSTAND_RC_USER_ID")
                   else None)  # nur das Konto des Leitstands darf fuer andere sprechen
        if vermerk:
            name, anzeige = vermerk.group(1), anzeige[vermerk.end():]
        verlauf.append({"art": art, "wer": name, "text": anzeige[:1500],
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


def raum_lesen(rid: str, seit: str) -> list:
    """Alle Nachrichten eines Raums seit einem Zeitpunkt, seitenweise. Eine einzelne Abfrage mit Obergrenze liesse in
    vollen Raeumen die aeltesten offenen Karten still verschwinden."""
    aus, gesehen, bis = [], set(), ""
    for _ in range(SEITEN_MAX):
        d = rc("GET", f"groups.history?roomId={urllib.parse.quote(rid)}&count=100&oldest={seit}"
                      + (f"&latest={urllib.parse.quote(bis)}&inclusive=true" if bis else ""))
        seite = d.get("messages") or []
        neu = [n for n in seite if n.get("_id") not in gesehen]
        aus += neu
        gesehen |= {n.get("_id") for n in neu}
        letzte = min((z for z in (zeit(n.get("ts")) for n in seite) if z), default=None)
        if len(seite) < 100 or not neu or not letzte:
            break
        bis = letzte.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{letzte.microsecond // 1000:03d}Z"
    return aus


def thread_lesen(k: dict, stand: tuple) -> list | None:
    """Nachrichten im Thread der Karte (die neuesten 50). Unveraenderte Threads kommen bis zu 10 Minuten aus dem Speicher."""
    alt = _threads.get(k["id"])
    if alt and alt[0] == stand and stand[1] and time.time() - alt[1] < THREAD_SEK:
        return alt[2]
    try:
        d = rc("GET", f"chat.getThreadMessages?tmid={urllib.parse.quote(k['id'])}&count=50&sort=" + urllib.parse.quote('{"ts":-1}'))
    except RuntimeError:
        return None
    nachrichten = sorted(d.get("messages") or [], key=lambda n: zeit(n.get("ts")) or datetime.min.replace(tzinfo=timezone.utc))
    _threads[k["id"]] = (stand, time.time(), nachrichten)
    return nachrichten


def wartet_seit(gruppe: list) -> str:
    """Seit wann der Vorgang auf einen Menschen wartet: seit der letzten menschlichen Nachricht, sonst seit der aeltesten
    unbeantworteten Karte. Meldet ein Agent dasselbe jeden Tag neu, beginnt die Uhr also nicht von vorn."""
    seit = ""
    for k in gruppe:  # neueste zuerst
        letzte = next((e["zeit"] for e in reversed(k.get("verlauf") or []) if e["art"] == "mensch"), "")
        if letzte or k.get("menschen_antwort"):
            return seit or letzte or k["zeit"]
        seit = k["zeit"] or seit
    return seit


def lage_bauen() -> dict:
    kfg = konfig()
    bots = kfg.get("bots", {})
    bot_ids = {b.get("user_id") for b in bots.values()}
    seit = (datetime.now(timezone.utc) - timedelta(days=TAGE_OFFEN)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    karten, team, fehler = [], [], []
    for slug, b in bots.items():
        letzte = None
        try:
            nachrichten = raum_lesen(b["rid"], seit)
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
                      "antworten": int(n.get("tcount") or 0), "_tlm": str(n.get("tlm") or ""), "menschen_antwort": bool(set(n.get("replies") or []) - bot_ids)})
            karten.append(k)
        team.append({"slug": slug, "name": b.get("name", slug), "rolle": b.get("rolle", ""), "emoji": b.get("emoji", "🤖"),
                     "raum": b.get("raum", slug), "letzte": letzte.isoformat() if letzte else ""})
    # Thread lesen: ganzer Verlauf (die neuesten 50), Rueckfragen und Antworten
    for k in karten:
        stand = (k["antworten"], k.pop("_tlm"))
        if not k["antworten"]:
            continue
        nachrichten = thread_lesen(k, stand)
        if nachrichten is not None:
            thread_auswerten(k, nachrichten, bot_ids)
    for weg in set(_threads) - {k["id"] for k in karten}:
        _threads.pop(weg, None)
    # Dubletten: gleicher Vorgang = eine Karte, die neueste fuehrt. Aliase schreibt der Doktor (Ausloeser), wenn ein
    # Agent im selben Mailverlauf eine zweite Vorgangsnummer vergeben hat.
    alias = vorgang_alias()
    gruppen: dict = {}
    alle: dict = {}  # dieselben Gruppen mit allen Karten, neueste zuerst
    for k in sorted(karten, key=lambda x: x["zeit"], reverse=True):
        schluessel = vorgang_kanonisch(k["vorgang"], alias)
        alle.setdefault(schluessel, []).append(k)
        if schluessel in gruppen:
            haupt = gruppen[schluessel]
            haupt["fruehere"].append({"id": k["id"], "zeit": k["zeit"], "titel": k["titel"]})
            haupt["dringend"] = haupt["dringend"] or k["dringend"]
            haupt["wichtig_agent"] = haupt["wichtig_agent"] or k["wichtig_agent"]
        else:
            k["fruehere"] = []
            gruppen[schluessel] = k
    for schluessel, k in gruppen.items():
        k["wartet_seit"] = wartet_seit(alle[schluessel])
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
        k["chronik"] = stapel.chronik(k)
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


def ansicht(benutzer: str) -> str:
    """Rolle im Leitstand. Hat noch niemand ein Feld "ansicht", sieht jede Person alles (Stand vor den Rollen).
    Sind Rollen eingerichtet, gilt fuer Personen ohne oder mit unbekannter Ansicht die engere."""
    p = personen()["benutzer"]
    if benutzer == INHABER or not any("ansicht" in v for v in p.values()):
        return stapel.GF
    a = p.get(benutzer or "", {}).get("ansicht")
    return a if a in stapel.ANSICHTEN else stapel.VERWALTUNG


def json_datei(name: str) -> dict:
    try:
        d = json.loads((DATEN / name).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def lage_fuer(benutzer: str, frisch: bool = False, wunsch: str = "") -> dict:
    """Die Lage aus Sicht einer Person. Die Geschaeftsfuehrung kann zusaetzlich die Ansicht der Verwaltung waehlen."""
    eigene = ansicht(benutzer)
    gewaehlt = wunsch if eigene == stapel.GF and wunsch in stapel.ANSICHTEN else eigene
    d = stapel.fuer_ansicht(lage(frisch), gewaehlt, stapel.regeln(json_datei("stapel.json")),
                            spaeter=json_datei("spaeter.json").get(benutzer) or {})
    d["ansichten"] = [{"id": k, "name": n} for k, n in stapel.ANSICHTEN.items()] if eigene == stapel.GF and rollen_aktiv() else []
    return d


def rollen_aktiv() -> bool:
    return any("ansicht" in v for v in personen()["benutzer"].values())


def darf_antworten(benutzer: str) -> bool:
    return bool(benutzer) and (benutzer == INHABER or (rollen_aktiv() and "ansicht" in personen()["benutzer"].get(benutzer, {})
                                                       and personen()["benutzer"][benutzer].get("antworten") is True))


def eintrag_im_stapel(d: dict, quelle: str, eid: str) -> dict | None:
    return next((s for s in d.get("stapel") or [] if s["quelle"] == quelle and s["id"] == eid), None)


def rolle_sperrt(benutzer: str, quelle: str, eid: str) -> str:
    """Leer = darf. Prueft nur die Rolle; das Freigaberecht der Person prueft der Aufrufer."""
    if ansicht(benutzer) == stapel.GF:
        return ""
    s = eintrag_im_stapel(lage_fuer(benutzer), quelle, eid)
    if not s:
        return "Diese Karte ist nicht (mehr) in deinem Leitstand."
    return "" if s["entscheidbar"] else "Darüber entscheidet die Geschäftsführung."


SPAETER_MAX = 300


def spaeter_setzen(benutzer: str, d: dict) -> tuple[int, dict]:
    """Karte fuer diese Person nach hinten legen: Dringendes 2 Stunden, alles andere 16. Die Wartezeit laeuft weiter,
    andere Personen sehen davon nichts. {"id": ..., "quelle": ..., "zurueck": true} holt sie wieder nach vorn."""
    eid, quelle = str(d.get("id") or ""), str(d.get("quelle") or "")
    if not benutzer:
        return 403, {"fehler": "Nicht angemeldet."}
    s = eintrag_im_stapel(lage_fuer(benutzer), quelle, eid)
    if not s:
        return 404, {"fehler": "Karte nicht (mehr) im Leitstand"}
    jetzt = datetime.now(timezone.utc)
    dringend = any(g["art"] == "dringend" for g in s["gruende"])
    with _sperre:
        alle = json_datei("spaeter.json")
        meine = {k: v for k, v in (alle.get(benutzer) or {}).items() if str(v) > jetzt.isoformat()}
        if d.get("zurueck") is True:
            meine.pop(eid, None)
        else:
            meine[eid] = (jetzt + timedelta(hours=2 if dringend else 16)).isoformat()
        alle[benutzer] = dict(list(meine.items())[-SPAETER_MAX:])
        tmp = DATEN / "spaeter.json.neu"
        tmp.write_text(json.dumps(alle, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, DATEN / "spaeter.json")
    return 200, {"ok": True, "bis": alle[benutzer].get(eid, "")}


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
    sperre = rolle_sperrt(person, QUELLE_JE_ART[art], str(d.get("id") or ""))
    if sperre:
        return 403, {"fehler": sperre}
    von = f"{person} über Claude"
    daten = {k: d.get(k) for k in ("id", "pruefsumme", "entscheidung")}
    if art == "entwuerfe":
        return entwurf_entscheiden(von, daten)
    return nahaus_entscheiden(von, daten, art)


def darf_freigeben(benutzer: str) -> bool:
    return bool(benutzer) and (benutzer == INHABER or personen()["benutzer"].get(benutzer, {}).get("freigeben") is True)


def namen() -> dict:
    return {k: str(v.get("name") or k)[:80] for k, v in personen()["benutzer"].items()}


def vermerk(benutzer: str) -> str:
    """Wer geantwortet hat, wenn es nicht der Inhaber war. Ohne Klammern und Umbrueche, damit niemand sich umbenennen kann."""
    if benutzer == INHABER:
        return ""
    name = re.sub(r"\s*\([^)]*\)", "", namen().get(benutzer, benutzer))  # "Kim (Postfach)" wird "Kim"
    name = re.sub(r"[\[\]\s]+", " ", name).strip()[:60] or benutzer
    return f"[{name}, {stapel.ANSICHTEN[ansicht(benutzer)]}] "


def karte_beantworten(benutzer: str, kid: str, art: str, text: str) -> tuple[int, dict]:
    """Antwort oder Rueckfrage in den Thread schreiben. Vorher frisch pruefen: noch offen, und darf die Rolle entscheiden."""
    d = lage_fuer(benutzer, frisch=True)
    karte = next((k for k in d.get("offen") or [] if k["id"] == kid), None)
    if not karte:
        fertig = next((k for k in d.get("erledigt") or [] if k["id"] == kid), None)
        if fertig:
            m = fertig.get("mensch") or {}
            return 409, {"fehler": f"Schon beantwortet{' von ' + m['wer'] if m.get('wer') else ''}: {stapel.kurz(m.get('text', ''), 80)}"}
        return 404, {"fehler": "Karte nicht (mehr) im Leitstand"}
    s = eintrag_im_stapel(d, "offen", kid)
    if not s or not s["entscheidbar"]:
        return 403, {"fehler": "Darüber entscheidet die Geschäftsführung."}
    v = vermerk(benutzer)
    try:
        nachricht = (f"@{karte['agent']} {v}Rückfrage: {re.sub(r'(?i)^r(ü|ue)ckfrage\s*:?\s*', '', text)}\n{RUECKFRAGE_HINWEIS}"
                     if art == "rueckfrage" else f"@{karte['agent']} {v}{text}")
        r = rc("POST", "chat.postMessage", {"roomId": karte["rid"], "tmid": karte["id"], "text": nachricht})
    except RuntimeError as e:
        return 502, {"fehler": str(e)}
    if not r.get("success"):
        return 502, {"fehler": "Rocket.Chat hat die Antwort nicht angenommen"}
    protokoll({"zeit": datetime.now(timezone.utc).isoformat(), "von": benutzer, "karte": karte["id"],
               "agent": karte["agent"], "vorgang": karte["vorgang"], "art": art, "text": text,
               **({"vertretung": True} if s["vertretung"] == stapel.VERWALTUNG and ansicht(benutzer) != stapel.GF else {})})
    return 200, {"ok": True}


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
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                d = lage_fuer(self.benutzer(), (q.get("frisch") or [""])[0] == "1", (q.get("ansicht") or [""])[0])
            except Exception as e:  # noqa: BLE001
                return self.senden(502, {"fehler": str(e)[:200]})
            d["benutzer"], d["darf_antworten"] = self.benutzer(), darf_antworten(self.benutzer()) and d["rc_bereit"]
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
            if ansicht(self.benutzer()) != stapel.GF and not any(
                    b.get("id") == bid for b in lage_fuer(self.benutzer()).get("browser") or []):
                return self.senden(404, {"fehler": "kein Bild"})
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
        if pfad not in ("/api/antwort", "/api/nahaus", "/api/entwurf", "/api/kalender", "/api/browser", "/api/wichtig", "/api/spaeter"):
            return self.senden(404, {"fehler": "unbekannt"})
        if not von_caddy(self.client_address[0]):
            return self.senden(403, {"fehler": "Entscheidungen nur ueber den Leitstand."})
        if self.headers.get("X-Leitstand") != "1" or not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return self.senden(400, {"fehler": "ungueltige Anfrage"})
        ich = self.benutzer()
        if pfad == "/api/antwort" and not darf_antworten(ich):
            return self.senden(403, {"fehler": "Im Thread antwortet nur der Inhaber hier, alle anderen im Team-Chat."})
        if pfad not in ("/api/antwort", "/api/spaeter") and not darf_freigeben(ich):
            return self.senden(403, {"fehler": "Nur der Inhaber darf entscheiden."})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            d = json.loads(self.rfile.read(min(n, 20000)) or b"{}")
        except ValueError:
            return self.senden(400, {"fehler": "kein JSON"})
        d = d if isinstance(d, dict) else {}
        if pfad == "/api/spaeter":
            return self.senden(*spaeter_setzen(ich, d))
        if pfad in ("/api/entwurf", "/api/nahaus", "/api/kalender", "/api/browser"):
            sperre = rolle_sperrt(ich, "entwuerfe" if pfad == "/api/entwurf" else pfad.rsplit("/", 1)[1], str(d.get("id") or ""))
            if sperre:
                return self.senden(403, {"fehler": sperre})
        if pfad == "/api/wichtig":
            if ansicht(ich) != stapel.GF and not any(k.get("wichtig_schluessel") == d.get("schluessel")
                                                     for k in lage_fuer(ich).get("offen") or []):
                return self.senden(403, {"fehler": "Diese Karte ist nicht in deinem Leitstand."})
            code, antwort = wichtig_setzen(ich, d)
            lage(frisch=True)
            return self.senden(code, antwort)
        if pfad == "/api/entwurf":
            code, antwort = entwurf_entscheiden(ich, d)
            lage(frisch=True)
            return self.senden(code, antwort)
        if pfad in ("/api/nahaus", "/api/kalender", "/api/browser"):
            code, antwort = nahaus_entscheiden(ich, d,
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
        with _antwort_sperre:
            code, antwort = karte_beantworten(ich, str(d.get("karte") or ""), art, text)
        lage(frisch=True)
        return self.senden(code, antwort)


if __name__ == "__main__":
    konnektor_schluessel()
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
