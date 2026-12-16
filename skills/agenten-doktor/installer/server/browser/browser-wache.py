#!/usr/bin/env python3
"""Browser-Wache: der einzige Weg der Agenten in die Nahaus-Weboberflaeche (app.nahaus.de).

Haelt einen Chromium (Playwright) mit der Nahaus-Anmeldung. Kein Agent bekommt Passwort, Cookies oder den Browser
selbst. Er bekommt drei MCP-Werkzeuge unter http://browser:8093/mcp:
  nahaus_browser_lesen            Seite oeffnen (nur app.nahaus.de), Links und Reitern folgen, Seite lesen. Frei.
  nahaus_browser_auftrag          Schreibschritte (klicken, ausfuellen, auswaehlen, haken) als Freigabekarte in den
                                  Leitstand legen. Ausgefuehrt wird erst nach Zustimmung des Inhabers, genau einmal.
  nahaus_browser_freigabe_status  Stand, Verlauf und Ergebnis einer Freigabe.

Grenzen:
  NETZ      Chromium geht nur ueber die Browser-Weiche (CONNECT-Proxy mit fester Zielliste), der Container selbst haengt
            nur im internen Netz. Zusaetzlich bricht die Wache jede Anfrage an einen Host ausserhalb BROWSER_ZIELE ab.
            Downloads, neue Fenster und Browser-Dialoge werden abgelehnt.
  LESEN     folgt Links, Reitern und Knoepfen, die nicht nach Abschicken klingen (Formular oder Filter oeffnen).
            Waehrend des Lesens bricht die Wache jede schreibende Netzanfrage ab: PUT, PATCH, DELETE, POST an
            Cloud-Functions, die Schreibkanaele von Firestore und Kontoaenderungen. Lesen kann so nichts speichern.
  SCHREIBEN nur nach Freigabe. Vor jedem Schritt ein Protokolleintrag, nach jedem Schreibschritt ein Screenshot, beides
            an der Karte. Ein Ziel muss eindeutig sein, sonst bricht der Auftrag ab und schreibt nichts weiter.
  NIE       Loeschen, Entfernen, Kuendigen, Stornieren, Versenden, Zahlungen, Benutzer, Rechte, Passwort, Abmelden: weder
            als Ziel eines Schritts noch als tatsaechliche Beschriftung des geklickten Elements.
  ANMELDUNG macht die Wache selbst mit NAHAUS_WEB_BENUTZER und NAHAUS_WEB_PASSWORT (nur hier), hoechstens drei
            Versuche je Stunde. Verlangt Nahaus mehr (zweiter Faktor, Captcha), meldet sie, dass ein Mensch ran muss.

Protokoll je Aufruf: Agent, Aktion, Status, bei Schreibschritten die Schrittbeschreibung. Nie Seiteninhalte.

Umgebung:
  NAHAUS_WEB_BENUTZER, NAHAUS_WEB_PASSWORT   Anmeldung (nur hier)
  BROWSER_ZUGAENGE   "vera:<schluessel>,mila:<schluessel>"   je Agent ein Schluessel (mind. 24 Zeichen)
  BROWSER_ZIELE      erlaubte Hosts, Komma-getrennt (dieselbe Liste wie in der Browser-Weiche)
  BROWSER_PROXY      http://browser-weiche:8080
  BROWSER_ZUSTAND    Profilordner (Standard /zustand), BROWSER_FREIGABEN Freigabeordner (Standard /freigaben)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import signal
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASIS = os.environ.get("NAHAUS_WEB_URL", "https://app.nahaus.de").rstrip("/")
BASIS_HOST = urllib.parse.urlsplit(BASIS).hostname or "app.nahaus.de"
ZIELE = {h.strip().lower() for h in os.environ.get("BROWSER_ZIELE", BASIS_HOST).split(",") if h.strip()} | {BASIS_HOST}
PROXY = os.environ.get("BROWSER_PROXY", "")
ZUSTAND = Path(os.environ.get("BROWSER_ZUSTAND", "/zustand"))
FREIGABEN = Path(os.environ.get("BROWSER_FREIGABEN", "/freigaben"))
PROTOKOLL_VERSIONEN = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_ANFRAGE = 256 * 1024
MAX_SCHRITTE = 15
# Laeuft ein Browserschritt laenger (Auftraege duerfen 600 s), gilt der Browser als haengend: Neustart des Prozesses,
# Docker startet den Container neu (restart: unless-stopped). Ein laufender Auftrag wird danach nicht wiederholt.
BROWSER_HAENGT_S = float(os.environ.get("BROWSER_HAENGT_S", "900"))
WAECHTER_TAKT_S = 30
MAX_OFFEN_JE_AGENT = 20
FREIGABE_GUELTIG = 3 * 86400    # Browser-Auftraege veralten schneller als API-Aufrufe: die Seite aendert sich
ANMELDE_VERSUCHE = 3            # je Stunde
LESEN_STANDARD, LESEN_MAX = 12000, 30000
ID = re.compile(r"^B-[0-9a-f]{10}$")

# Gesperrt als Ziel eines Schreibschritts und als echte Beschriftung des Elements, das geklickt wird.
NIE = re.compile(r"(l(ö|oe)sch|entfern|delete|remove|papierkorb|k(ü|ue)ndig|storn|versend|verschick|senden|abschick|"
                 r"e-?mail|brief|zahlung|(ü|ue)berweis|sepa|lastschrift|abmeld|logout|passwort|password|benutzer|"
                 r"\brechte\b|berechtigung|abonnement|tarif|import|alle ausw)", re.I)
# Beim Lesen auch Knoepfe (Formular oder Filter oeffnen), aber nie solche, die nach Abschicken klingen. Ob ein Klick
# beim Lesen etwas speichern koennte, entscheidet nicht der Name: schreibende Netzanfragen bricht die Wache ohnehin ab.
NIE_LESEN = re.compile(r"(l(ö|oe)sch|entfern|delete|remove|abmeld|logout|k(ü|ue)ndig|storn|versend|senden|speicher|"
                       r"best(ä|ae)tig|(ü|ue)bernehm|hochlad|upload|zahl|(ü|ue)berweis)", re.I)
# Netzanfragen, die beim Lesen nie durchgehen (Firestore schreibt ueber eigene Kanaele, sonst zaehlt die Methode).
SCHREIB_URL = re.compile(r"(/google\.firestore\.v1\.Firestore/Write/|:commit\b|:batchWrite\b)", re.I)
SCHREIB_METHODEN = {"PUT", "PATCH", "DELETE"}
# Kontoaenderungen ueber den Google-Login (Passwort, E-Mail, Konto loeschen): nie, in keinem Modus.
KONTO_AENDERN = re.compile(r"accounts:(update|delete|signUp|sendOobCode|resetPassword)|setAccountInfo|deleteAccount", re.I)
AKTIONEN = {"klicken", "ausfuellen", "auswaehlen", "haken", "warten_auf_text"}
ROLLEN = {"button", "link", "tab", "menuitem", "option", "checkbox", "radio", "combobox", "switch", "treeitem"}
HINWEIS = ("Nahaus-Weboberflaeche ueber die Browser-Wache, nur fuer das, was die Nahaus-API nicht kann. Lesen ist frei: "
           "nahaus_browser_lesen mit einem Pfad, danach Links, Reiter oder Knoepfe anklicken (Formulare oeffnen, nie speichern). Die Antwort ist die Seite als "
           "Gliederung (Rolle und sichtbarer Name je Element), daraus nimmst du die Ziele fuer einen Auftrag. "
           "Schreiben nur mit nahaus_browser_auftrag: Schritte mit sichtbaren Namen, der Inhaber gibt im Leitstand frei, "
           "dann fuehrt die Wache aus und legt Screenshots an die Karte. Loeschen, Versenden, Zahlungen, Benutzer und "
           "Rechte sind gesperrt. Lies vor jedem Auftrag die Seite, damit die Namen stimmen. Poste keine "
           "vollstaendigen Mieterdaten in den Chat.")


def protokoll(agent: str, aktion: str, status: int, grund: str = "") -> None:
    print(json.dumps({"zeit": time.strftime("%Y-%m-%dT%H:%M:%S"), "agent": agent, "aktion": aktion, "status": status,
                      **({"grund": grund[:200]} if grund else {})}, ensure_ascii=False), flush=True)


class Fehler(Exception):
    pass


def zugaenge() -> dict:
    z = {}
    for teil in os.environ.get("BROWSER_ZUGAENGE", "").split(","):
        if ":" in teil:
            agent, schluessel = (x.strip() for x in teil.split(":", 1))
            if len(schluessel) >= 24:
                z[agent] = schluessel
    return z


def ziel_url(pfad: str) -> str:
    """Nur Seiten der Nahaus-App. Ein Pfad (/objekte/1) oder eine volle URL auf BASIS_HOST."""
    pfad = str(pfad or "").strip()
    if not pfad:
        raise Fehler("Pfad fehlt.")
    if len(pfad) > 500 or any(c in pfad for c in "\r\n\t\\"):
        raise Fehler("Ungueltiger Pfad.")
    if pfad.startswith("/") and not pfad.startswith("//"):
        return BASIS + pfad
    t = urllib.parse.urlsplit(pfad)
    if t.scheme != "https" or (t.hostname or "").lower() != BASIS_HOST or t.username or t.password or t.port:
        raise Fehler(f"Nur Seiten auf {BASIS_HOST}. Gib einen Pfad wie /dashboards an.")
    return BASIS + (t.path or "/") + (f"?{t.query}" if t.query else "") + (f"#{t.fragment}" if t.fragment else "")


def host_erlaubt(url: str) -> bool:
    if url.startswith(("data:", "blob:", "about:")):
        return True
    t = urllib.parse.urlsplit(url)
    return t.scheme in ("https", "wss") and (t.hostname or "").lower() in ZIELE


def schreibende_anfrage(methode: str, url: str) -> bool:
    """Gemessen am 15.12.2026: beim Lesen holt Nahaus Cloud-Functions nur per GET, Firestore per Listen-Kanal (POST),
    und der Google-Login fragt nur accounts:lookup ab. Alles andere gilt beim Lesen als Schreiben."""
    t = urllib.parse.urlsplit(url)
    host, post = (t.hostname or "").lower(), methode.upper() == "POST"
    if methode.upper() in SCHREIB_METHODEN or SCHREIB_URL.search(url) or KONTO_AENDERN.search(url):
        return True
    if post and host.endswith(".cloudfunctions.net"):
        return True
    return post and host == "identitytoolkit.googleapis.com" and not t.path.endswith(":lookup")


def _text(wert, n: int) -> str:
    return str(wert if wert is not None else "").strip()[:n]


def auftrag_pruefen(a: dict) -> dict:
    """Prueft einen Auftrag des Agenten und gibt ihn bereinigt zurueck (das, was der Inhaber sieht und freigibt)."""
    if not isinstance(a, dict):
        raise Fehler("arguments muss ein Objekt sein.")
    titel, warum = _text(a.get("titel"), 120), _text(a.get("warum"), 600)
    if not titel or not warum:
        raise Fehler("titel und warum fehlen. Der Inhaber muss in einem Satz sehen, was passiert und warum.")
    start = _text(a.get("start_pfad"), 500)
    ziel_url(start)
    schritte = a.get("schritte")
    if not isinstance(schritte, list) or not schritte:
        raise Fehler("schritte fehlt oder ist leer.")
    if len(schritte) > MAX_SCHRITTE:
        raise Fehler(f"Hoechstens {MAX_SCHRITTE} Schritte. Teile den Auftrag.")
    sauber = []
    for i, s in enumerate(schritte, 1):
        if not isinstance(s, dict):
            raise Fehler(f"Schritt {i} muss ein Objekt sein.")
        aktion, ziel = _text(s.get("aktion"), 20), _text(s.get("ziel"), 120)
        if aktion not in AKTIONEN:
            raise Fehler(f"Schritt {i}: aktion muss eine von {', '.join(sorted(AKTIONEN))} sein.")
        if not ziel:
            raise Fehler(f"Schritt {i}: ziel fehlt (sichtbarer Name des Elements).")
        if aktion != "warten_auf_text" and NIE.search(ziel):
            raise Fehler(f"Schritt {i}: '{ziel}' ist gesperrt (Loeschen, Versenden, Zahlungen, Benutzer, Rechte).")
        t = {"aktion": aktion, "ziel": ziel}
        if aktion == "klicken":
            rolle = _text(s.get("rolle") or "button", 20)
            if rolle not in ROLLEN:
                raise Fehler(f"Schritt {i}: rolle muss eine von {', '.join(sorted(ROLLEN))} sein.")
            t["rolle"] = rolle
        if aktion in ("ausfuellen", "auswaehlen"):
            wert = s.get("wert")
            if not isinstance(wert, str) or not wert.strip() or len(wert) > 4000:
                raise Fehler(f"Schritt {i}: wert fehlt oder ist zu lang (hoechstens 4000 Zeichen).")
            t["wert"] = wert
        sauber.append(t)
    if not any(s["aktion"] != "warten_auf_text" for s in sauber):
        raise Fehler("Der Auftrag aendert nichts. Zum Lesen nimm nahaus_browser_lesen.")
    erwartet = _text(a.get("erwartet"), 200)
    return {"titel": titel, "warum": warum, "start_pfad": start, "schritte": sauber,
            **({"erwartet": erwartet} if erwartet else {})}


def schritt_text(s: dict) -> str:
    rolle = {"button": "Knopf", "link": "Link", "tab": "Reiter", "menuitem": "Menüpunkt", "option": "Eintrag",
             "checkbox": "Haken", "radio": "Auswahl", "combobox": "Auswahlfeld", "switch": "Schalter",
             "treeitem": "Eintrag"}.get(s.get("rolle", ""), "Element")
    if s["aktion"] == "klicken":
        return f"Klick auf {rolle} „{s['ziel']}“"
    if s["aktion"] == "ausfuellen":
        return f"Feld „{s['ziel']}“ ausfüllen: „{s['wert'][:300]}“"
    if s["aktion"] == "auswaehlen":
        return f"In „{s['ziel']}“ wählen: „{s['wert'][:120]}“"
    if s["aktion"] == "haken":
        return f"Haken setzen bei „{s['ziel']}“"
    return f"Warten, bis „{s['ziel']}“ zu sehen ist"


def kuerzen(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + f"\n… (gekuerzt, {len(text) - n} Zeichen mehr. Gezielter lesen.)"


# ---------- Ablage der Freigaben (gleiches Format wie die Nahaus-Wache) ----------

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


WERKZEUG = "nahaus_browser_auftrag"
_freigabe_sperre = threading.Lock()


def vorlegen(agent: str, argumente: dict) -> tuple[str, bool]:
    summe = pruefsumme(agent, WERKZEUG, argumente)
    with _freigabe_sperre:
        eigene = 0
        for f in (FREIGABEN / "offen").glob("B-*.json"):
            d = _json_lesen(f) or {}
            if d.get("agent") == agent:
                eigene += 1
                if d.get("pruefsumme") == summe:
                    return str(d["id"]), False
        if eigene >= MAX_OFFEN_JE_AGENT:
            raise Fehler(f"Schon {eigene} Browser-Auftraege offen. Erst entscheidet der Inhaber.")
        fid = "B-" + secrets.token_hex(5)
        _json_schreiben(FREIGABEN / "offen" / f"{fid}.json", {
            "id": fid, "agent": agent, "werkzeug": WERKZEUG, "argumente": argumente, "pruefsumme": summe,
            "zeit": time.time()})
        return fid, True


def status(agent: str, fid: str | None) -> list:
    liste = []
    for ordner in ("offen", "erledigt"):
        for f in (FREIGABEN / ordner).glob("B-*.json"):
            if fid and f.stem != fid:
                continue
            d = _json_lesen(f) or {}
            if d.get("agent") != agent:
                continue
            liste.append({"id": d.get("id"), "titel": (d.get("argumente") or {}).get("titel", d.get("titel", "")),
                          "stand": "wartet" if ordner == "offen" else d.get("stand"),
                          "zeit": d.get("erledigt_zeit") or d.get("zeit"), "ergebnis": d.get("ergebnis", ""),
                          "verlauf": [f"{v.get('schritt')}. {v.get('was')}: {v.get('stand')}" for v in d.get("verlauf") or []]})
    return sorted(liste, key=lambda x: x.get("zeit") or 0, reverse=True)[:10]


def _erledigt(o: dict, stand: str, ergebnis: str, verlauf: list, bilder: int, von: str = "") -> None:
    _json_schreiben(FREIGABEN / "erledigt" / f"{o['id']}.json", {
        **{k: o.get(k) for k in ("id", "agent", "werkzeug", "pruefsumme", "zeit")},
        "titel": (o.get("argumente") or {}).get("titel", ""), "argumente": o.get("argumente"),
        "stand": stand, "ergebnis": ergebnis[:2000], "verlauf": verlauf, "bilder": bilder,
        "erledigt_zeit": time.time(), "von": von[:80]})


# ---------- Der Browser (ein Thread, Playwright ist nicht threadsicher) ----------

class Browser:
    def __init__(self):
        self._auftraege: queue.Queue = queue.Queue()
        self.pw = self.ctx = self.seite = None
        self.modus = "lesen"
        self.versuche: list = []
        self.angemeldet = False
        self.letzter_erfolg = 0.0
        self.letzter_fehler = ("", 0.0)
        self.gesperrt: dict = {}
        self.anfragen: dict = {}   # (Modus Methode Host) -> Anzahl, fuer die Netzpruefung im Check
        self.arbeit_seit = 0.0     # Beginn des laufenden Browserschritts, 0 = frei
        self._arbeiter = threading.Thread(target=self._schleife_sicher, daemon=True)
        self._arbeiter.start()

    # Alles, was den Browser anfasst, laeuft ueber diese Warteschlange.
    def im_browser(self, fn, timeout: float = 240):
        fertig, erg = threading.Event(), {}
        self._auftraege.put((fn, fertig, erg))
        if not fertig.wait(timeout):
            raise Fehler("Der Browser antwortet nicht rechtzeitig. Spaeter noch einmal.")
        if "fehler" in erg:
            raise erg["fehler"]
        return erg.get("wert")

    def _schleife_sicher(self):
        """Endet die Schleife doch einmal, startet der ganze Prozess neu, statt still tot zu sein."""
        try:
            self._schleife()
        finally:
            neu_starten("Browser-Schleife beendet")

    def _schleife(self):
        while True:
            fn, fertig, erg = self._auftraege.get()
            self.arbeit_seit = time.time()
            try:
                self._starten()
                erg["wert"] = fn()
                self.letzter_erfolg = time.time()
            except Fehler as e:
                erg["fehler"] = e
                self.letzter_fehler = (str(e), time.time())
            except Exception as e:  # noqa: BLE001  nie die Schleife verlassen (Vorfall 16.12.: Netzfehler toetete den Thread)
                if type(e).__name__ == "TimeoutError":
                    erg["fehler"] = Fehler("Zeitueberschreitung: die Seite oder das Element kam nicht rechtzeitig.")
                    self.letzter_fehler = ("Zeitueberschreitung", time.time())
                else:  # Browser abgestuerzt, Netzfehler o.ae.: Browser schliessen, beim naechsten Auftrag neu starten
                    erg["fehler"] = Fehler(f"Browserfehler ({type(e).__name__}). Spaeter noch einmal.")
                    self.letzter_fehler = (type(e).__name__, time.time())
                    self._stoppen()
            finally:
                self.arbeit_seit = 0.0
                self.modus = "lesen"
                fertig.set()

    def haengt(self, jetzt: float | None = None) -> str:
        """Leer, wenn der Browser arbeitsfaehig ist, sonst der Grund."""
        jetzt = time.time() if jetzt is None else jetzt
        if not self._arbeiter.is_alive():
            return "Browser-Thread ist beendet"
        seit = self.arbeit_seit
        if seit and jetzt - seit > BROWSER_HAENGT_S:
            return f"Browser haengt seit {int(jetzt - seit)} s"
        return ""

    def _starten(self):
        if self.ctx:
            return
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        (ZUSTAND / "profil").mkdir(parents=True, exist_ok=True)
        self.ctx = self.pw.chromium.launch_persistent_context(
            str(ZUSTAND / "profil"), headless=True, locale="de-DE", timezone_id="Europe/Berlin",
            viewport={"width": 1366, "height": 900}, accept_downloads=False, service_workers="block",
            **({"proxy": {"server": PROXY}} if PROXY else {}),
            args=["--disable-background-networking", "--disable-component-update", "--disable-sync",
                  "--disable-domain-reliability", "--no-first-run", "--dns-prefetch-disable",
                  "--disable-features=OptimizationHints,MediaRouter,Translate,AutofillServerCommunication"])
        self.ctx.route("**/*", self._netz)
        self.seite = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        for s in self.ctx.pages[1:]:
            s.close()
        self.ctx.on("page", lambda s: s.close() if s is not self.seite else None)
        self.seite.on("dialog", lambda d: d.dismiss())
        self.seite.set_default_timeout(20000)

    def _stoppen(self):
        for schritt in (lambda: self.ctx and self.ctx.close(), lambda: self.pw and self.pw.stop()):
            try:
                schritt()
            except Exception:  # noqa: BLE001
                pass
        self.pw = self.ctx = self.seite = None
        self.angemeldet = False

    def _netz(self, route, anfrage):
        url = anfrage.url
        if not host_erlaubt(url):
            host = (urllib.parse.urlsplit(url).hostname or "?")[:80]
            self.gesperrt[host] = self.gesperrt.get(host, 0) + 1
            return route.abort("blockedbyclient")
        k = f"{self.modus} {anfrage.method} {urllib.parse.urlsplit(url).hostname}"
        self.anfragen[k] = self.anfragen.get(k, 0) + 1
        if KONTO_AENDERN.search(url) or (self.modus == "lesen" and schreibende_anfrage(anfrage.method, url)):
            protokoll("-", "lesen-schreibversuch-gesperrt", 403, f"{anfrage.method} {urllib.parse.urlsplit(url).path[:80]}")
            return route.abort("blockedbyclient")
        return route.continue_()

    def _ruhe(self, ms: int = 8000):
        try:
            self.seite.wait_for_load_state("networkidle", timeout=ms)
        except Exception:  # noqa: BLE001  Firestore haelt Verbindungen offen, dann reicht die Pause
            pass
        self.seite.wait_for_timeout(800)

    def _anmelden(self):
        jetzt = time.time()
        self.versuche = [t for t in self.versuche if t > jetzt - 3600]
        if len(self.versuche) >= ANMELDE_VERSUCHE:
            raise Fehler("Die Anmeldung bei Nahaus ist mehrmals gescheitert. Ein Mensch muss pruefen (Passwort, "
                         "zweiter Faktor). Ich versuche es fruehestens in einer Stunde wieder.")
        benutzer, passwort = os.environ.get("NAHAUS_WEB_BENUTZER", ""), os.environ.get("NAHAUS_WEB_PASSWORT", "")
        if not benutzer or not passwort:
            raise Fehler("Fuer die Nahaus-Weboberflaeche ist kein Zugang hinterlegt.")
        self.versuche.append(jetzt)
        s = self.seite
        alt, self.modus = self.modus, "anmelden"
        try:
            s.goto(BASIS + "/anmelden", wait_until="domcontentloaded")
            s.locator("input[type=email]").fill(benutzer)
            s.locator("input[type=password]").fill(passwort)
            s.get_by_role("button", name="Anmelden", exact=True).click()
            try:
                s.wait_for_url(lambda u: "/anmelden" not in u, timeout=30000)
            except Exception:  # noqa: BLE001
                self.angemeldet = False
                protokoll("-", "anmeldung", 401)
                raise Fehler("Nahaus hat die Anmeldung nicht angenommen oder verlangt einen weiteren Schritt "
                             "(zweiter Faktor). Ein Mensch muss pruefen.") from None
        finally:
            self.modus = alt
        self.angemeldet = True
        protokoll("-", "anmeldung", 200)
        self._ruhe()

    def _oeffnen(self, pfad: str):
        url = ziel_url(pfad)
        self.seite.goto(url, wait_until="domcontentloaded")
        self._ruhe()
        if "/anmelden" in self.seite.url:
            self._anmelden()
            self.seite.goto(url, wait_until="domcontentloaded")
            self._ruhe()
            if "/anmelden" in self.seite.url:
                raise Fehler("Nach der Anmeldung landet Nahaus wieder auf der Anmeldeseite. Ein Mensch muss pruefen.")
        self.angemeldet = True

    def _seite_lesen(self, n: int) -> str:
        s = self.seite
        t = urllib.parse.urlsplit(s.url)
        try:
            gliederung = s.locator("body").aria_snapshot(timeout=15000)
        except Exception:  # noqa: BLE001
            gliederung = s.locator("body").inner_text(timeout=15000)
        return kuerzen(f"Seite: {t.path}{'?' + t.query if t.query else ''}\nTitel: {s.title()}\n\n{gliederung}", n)

    def _eindeutig(self, kandidaten, was: str):
        for loc in kandidaten:
            sichtbar = loc.filter(visible=True)
            n = sichtbar.count()
            if n == 1:
                return sichtbar
            if n > 1:
                raise Fehler(f"{was} ist nicht eindeutig ({n} Treffer). Genauer benennen.")
        raise Fehler(f"{was} nicht gefunden.")

    def lesen(self, pfad: str, klicks: list, suche: str, n: int) -> str:
        def fn():
            if pfad:
                self._oeffnen(pfad)
            elif not self.seite.url.startswith(BASIS):
                self._oeffnen("/dashboards")
            for name in klicks:
                if NIE_LESEN.search(name):
                    raise Fehler(f"'{name}' klingt nach Abschicken. Das geht nur als Auftrag mit Freigabe.")
                s = self.seite
                el = self._eindeutig([s.get_by_role(r, name=name, exact=True) for r in ("link", "tab", "button", "menuitem")]
                                     + [s.get_by_role(r, name=name) for r in ("link", "tab", "button", "menuitem")],
                                     f"Link, Reiter oder Knopf '{name}'")
                if NIE_LESEN.search(self._beschriftung(el)):
                    raise Fehler(f"'{name}' heisst auf der Seite anders und klingt nach Abschicken. Nicht geklickt.")
                el.click()
                self._ruhe()
            if suche:
                s = self.seite
                feld = self._eindeutig([s.get_by_role("searchbox"), s.get_by_placeholder(re.compile("such", re.I))], "Suchfeld")
                feld.fill(suche)
                feld.press("Enter")
                self._ruhe()
            return self._seite_lesen(n)
        return self.im_browser(fn)

    def _element(self, st: dict):
        s, z = self.seite, st["ziel"]
        if st["aktion"] == "klicken":
            r = st.get("rolle", "button")
            return self._eindeutig([s.get_by_role(r, name=z, exact=True), s.get_by_role(r, name=z)], f"{r} '{z}'")
        if st["aktion"] == "ausfuellen":
            return self._eindeutig([s.get_by_label(z, exact=True), s.get_by_placeholder(z, exact=True),
                                    s.get_by_role("textbox", name=z, exact=True), s.get_by_label(z),
                                    s.get_by_role("textbox", name=z)], f"Feld '{z}'")
        if st["aktion"] == "auswaehlen":
            return self._eindeutig([s.get_by_role("combobox", name=z, exact=True), s.get_by_label(z, exact=True),
                                    s.get_by_role("combobox", name=z), s.get_by_label(z)], f"Auswahlfeld '{z}'")
        if st["aktion"] == "haken":
            return self._eindeutig([s.get_by_role("checkbox", name=z, exact=True), s.get_by_label(z, exact=True),
                                    s.get_by_role("checkbox", name=z)], f"Haken '{z}'")
        raise Fehler("unbekannte Aktion")

    @staticmethod
    def _beschriftung(el) -> str:
        try:
            return el.evaluate("e => [e.innerText, e.value, e.getAttribute('aria-label'), e.title]"
                               ".filter(Boolean).join(' ').trim().slice(0, 200)")
        except Exception:  # noqa: BLE001
            return ""

    def _bild(self, fid: str, n: int) -> None:
        (FREIGABEN / "bilder").mkdir(parents=True, exist_ok=True)
        ziel = FREIGABEN / "bilder" / f"{fid}-{n}.png"
        self.seite.screenshot(path=str(ziel), full_page=False)
        os.chmod(ziel, 0o640)

    def ausfuehren(self, o: dict, von: str) -> None:
        """Fuehrt einen freigegebenen Auftrag aus. Vorher ist er als 'in-arbeit' abgelegt: ein Absturz fuehrt nie
        zu einer zweiten Ausfuehrung."""
        a, fid, agent = o["argumente"], o["id"], str(o.get("agent"))
        verlauf, bilder = [], 0

        def fn():
            nonlocal bilder
            self.modus = "schreiben"
            self._oeffnen(a["start_pfad"])
            for i, st in enumerate(a["schritte"], 1):
                was = schritt_text(st)
                verlauf.append({"schritt": i, "was": was, "stand": "begonnen", "zeit": time.time()})
                protokoll(agent, "vor-schritt", 100, f"{fid} {i}: {was}")
                _erledigt(o, "in-arbeit", f"Schritt {i} von {len(a['schritte'])} läuft.", verlauf, bilder, von)
                if st["aktion"] == "warten_auf_text":
                    self.seite.get_by_text(st["ziel"]).first.wait_for(timeout=20000)
                else:
                    el = self._element(st)
                    echt = self._beschriftung(el)
                    if st["aktion"] == "klicken" and NIE.search(echt):
                        raise Fehler(f"Schritt {i}: das Element heisst '{echt[:60]}', das ist gesperrt. Nichts geklickt.")
                    if st["aktion"] == "klicken":
                        el.click()
                    elif st["aktion"] == "ausfuellen":
                        el.fill(st["wert"])
                    elif st["aktion"] == "haken":
                        el.check()
                    else:
                        if (el.evaluate("e => e.tagName") or "").upper() == "SELECT":
                            el.select_option(label=st["wert"])
                        else:
                            el.click()
                            self._eindeutig([self.seite.get_by_role("option", name=st["wert"], exact=True),
                                             self.seite.get_by_role("option", name=st["wert"])],
                                            f"Eintrag '{st['wert'][:60]}'").click()
                    self._ruhe(5000)
                    bilder += 1
                    self._bild(fid, bilder)
                verlauf[-1]["stand"] = "ok"
                protokoll(agent, "nach-schritt", 200, f"{fid} {i}")
            if a.get("erwartet"):
                try:
                    self.seite.get_by_text(a["erwartet"]).first.wait_for(timeout=20000)
                except Exception:  # noqa: BLE001
                    raise Fehler(f"Alle Schritte gelaufen, aber '{a['erwartet'][:80]}' ist danach nicht zu sehen. "
                                 "Bitte in Nahaus pruefen.") from None

        try:
            self.im_browser(fn, timeout=600)
        except Fehler as e:
            if verlauf and verlauf[-1]["stand"] == "begonnen":
                verlauf[-1]["stand"] = "abgebrochen"
            try:
                self.im_browser(lambda: self._bild(fid, bilder + 1), timeout=60)
                bilder += 1
            except Exception:  # noqa: BLE001
                pass
            geschrieben = sum(1 for v in verlauf if v["stand"] == "ok")
            protokoll(agent, "auftrag", 502, f"{fid} {e}")
            _erledigt(o, "fehler", f"{e} " + (f"Vorher erledigt: {geschrieben} Schritt(e), bitte in Nahaus pruefen."
                                               if geschrieben else "Es wurde nichts geaendert."), verlauf, bilder, von)
            return
        protokoll(agent, "auftrag", 200, fid)
        _erledigt(o, "ausgefuehrt", f"Alle {len(a['schritte'])} Schritte ausgeführt. Screenshots an der Karte.",
                  verlauf, bilder, von)

    def pruefen(self) -> str:
        def fn():
            self._oeffnen("/dashboards")
            return urllib.parse.urlsplit(self.seite.url).path
        return self.im_browser(fn, timeout=120)


BROWSER: Browser | None = None


def abarbeiten() -> None:
    for f in sorted((FREIGABEN / "entscheidungen").glob("B-*.json")):
        if not ID.match(f.stem):
            continue
        e = _json_lesen(f) or {}
        offen_pfad = FREIGABEN / "offen" / f"{f.stem}.json"
        o = _json_lesen(offen_pfad)
        if not o:
            f.unlink(missing_ok=True)
            continue
        von = str(e.get("von", ""))
        summe_ok = e.get("pruefsumme") == o.get("pruefsumme") == pruefsumme(str(o.get("agent")), WERKZEUG, o.get("argumente"))
        if not summe_ok or e.get("entscheidung") != "ja" or str(o.get("agent")) not in zugaenge():
            grund = ("Pruefsumme passt nicht, nichts ausgefuehrt." if not summe_ok else "Der Inhaber hat abgelehnt."
                     if e.get("entscheidung") != "ja" else "Der Agent hat keinen Browser-Zugang mehr, nichts ausgefuehrt.")
            protokoll(str(o.get("agent")), "freigabe", 403, f"{o['id']} {grund}")
            _erledigt(o, "abgelehnt", grund, [], 0, von)
        else:
            # Erst als in Arbeit ablegen und Entscheidung entfernen, dann ausfuehren: genau einmal, auch bei Absturz.
            _erledigt(o, "in-arbeit", "Wird ausgeführt.", [], 0, von)
            offen_pfad.unlink(missing_ok=True)
            f.unlink(missing_ok=True)
            BROWSER.ausfuehren(o, von)
            continue
        offen_pfad.unlink(missing_ok=True)
        f.unlink(missing_ok=True)
    grenze = time.time() - FREIGABE_GUELTIG
    for f in (FREIGABEN / "offen").glob("B-*.json"):
        o = _json_lesen(f)
        if o and float(o.get("zeit") or 0) < grenze:
            _erledigt(o, "verfallen", "Nach drei Tagen ohne Entscheidung verfallen. Die Seite kann sich geändert haben.", [], 0)
            f.unlink(missing_ok=True)
    for ordner in ("erledigt", "bilder"):
        for f in (FREIGABEN / ordner).glob("B-*"):
            try:
                if f.stat().st_mtime < time.time() - 30 * 86400:
                    f.unlink()
            except OSError:
                pass


def nach_neustart() -> None:
    """Ein Auftrag, der beim Absturz lief, wird nicht wiederholt, sondern als Fehler gemeldet."""
    for f in (FREIGABEN / "erledigt").glob("B-*.json"):
        d = _json_lesen(f)
        if d and d.get("stand") == "in-arbeit":
            d.update(stand="fehler", ergebnis="Die Browser-Wache wurde während des Auftrags neu gestartet. Er wird nicht "
                     "wiederholt. Bitte in Nahaus prüfen, welche Schritte angekommen sind.", erledigt_zeit=time.time())
            _json_schreiben(f, d)


def neu_starten(grund: str) -> None:
    """Beendet den Prozess mit Fehler. Docker startet den Container neu (restart: unless-stopped);
    nach_neustart() meldet einen dabei unterbrochenen Auftrag als Fehler und wiederholt ihn nicht."""
    try:
        protokoll("-", "neustart", 500, grund[:200])
    finally:
        os._exit(1)


def waechter_schleife():
    while True:
        time.sleep(WAECHTER_TAKT_S)
        grund = BROWSER.haengt() if BROWSER else ""
        if grund:
            neu_starten(grund)


def freigaben_schleife():
    while True:
        try:
            abarbeiten()
        except Exception as e:  # noqa: BLE001  die Schleife darf nie sterben
            protokoll("-", "freigaben", 500, type(e).__name__)
        time.sleep(float(os.environ.get("BROWSER_TAKT", "3")))


# ---------- MCP-Server fuer die Agenten ----------

SCHRITT_SCHEMA = {"type": "object", "required": ["aktion", "ziel"], "properties": {
    "aktion": {"type": "string", "enum": sorted(AKTIONEN)},
    "ziel": {"type": "string", "description": "Sichtbarer Name des Elements, genau wie in der Gliederung von nahaus_browser_lesen."},
    "rolle": {"type": "string", "enum": sorted(ROLLEN), "description": "Nur bei klicken. Standard button."},
    "wert": {"type": "string", "description": "Bei ausfuellen der Text, bei auswaehlen der Eintrag."}}}
WERKZEUGE = [
    {"name": "nahaus_browser_lesen",
     "description": ("Liest eine Seite der Nahaus-Weboberflaeche (app.nahaus.de) als Gliederung: Rolle und sichtbarer Name "
                     "je Element, Links mit Pfad. Aendert nichts. Optional danach Links, Reiter oder Knoepfe anklicken und im "
                     "Suchfeld suchen. Nur fuer das, was die Nahaus-API nicht kann."),
     "inputSchema": {"type": "object", "properties": {
         "pfad": {"type": "string", "description": "Pfad in der App, z.B. /dashboards. Leer: aktuelle Seite."},
         "klicks": {"type": "array", "items": {"type": "string"}, "maxItems": 5,
                    "description": "Danach nacheinander diese Links, Reiter oder Knoepfe anklicken (sichtbarer Name), z.B. um ein Formular zu oeffnen und seine Felder zu sehen. Speichern geht beim Lesen nie."},
         "suche": {"type": "string", "description": "Text ins Suchfeld der Seite tippen und Enter druecken."},
         "max_zeichen": {"type": "integer", "minimum": 2000, "maximum": LESEN_MAX}}}},
    {"name": "nahaus_browser_auftrag",
     "description": ("FREIGABE: legt Schritte in der Nahaus-Weboberflaeche als Karte in den Leitstand. Erst wenn der "
                     "Inhaber zustimmt, fuehrt die Browser-Wache sie aus, mit Screenshot nach jedem Schritt. In Nahaus "
                     "ist bis dahin NICHTS geaendert. Vorher die Seite lesen, damit die Namen stimmen. Loeschen, "
                     "Versenden, Zahlungen, Benutzer und Rechte sind gesperrt."),
     "inputSchema": {"type": "object", "required": ["titel", "warum", "start_pfad", "schritte"], "properties": {
         "titel": {"type": "string", "description": "Was passiert, in einem kurzen Satz fuer den Inhaber."},
         "warum": {"type": "string", "description": "Warum, mit Vorgang und Objekt, hoechstens zwei Saetze."},
         "start_pfad": {"type": "string", "description": "Pfad, auf dem der Auftrag beginnt, z.B. /aufgaben."},
         "schritte": {"type": "array", "items": SCHRITT_SCHEMA, "maxItems": MAX_SCHRITTE},
         "erwartet": {"type": "string", "description": "Text, der danach zu sehen sein muss (z.B. der neue Titel)."}}}},
    {"name": "nahaus_browser_freigabe_status",
     "description": "Stand, Verlauf und Ergebnis deiner Browser-Auftraege (ohne id die letzten zehn).",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}}},
]


class Wache(BaseHTTPRequestHandler):
    server_version = "browser-wache"
    sys_version = ""
    timeout = 300

    def log_message(self, *args):
        pass

    def _senden(self, code: int, daten=None):
        roh = json.dumps(daten, ensure_ascii=False).encode() if daten is not None else b""
        self.send_response(code)
        if daten is not None:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(roh)))
        self.end_headers()
        self.wfile.write(roh)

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
        if teile.path != "/gesund":
            return self._senden(405, {"error": "Nur POST /mcp."})
        pruefung = ""
        if "pruefen=1" in teile.query:
            try:
                BROWSER.pruefen()
            except Fehler as e:
                pruefung = str(e)
        fehler, zeit = BROWSER.letzter_fehler
        offen = list((FREIGABEN / "offen").glob("B-*.json"))
        self._senden(200, {"status": "haengt" if BROWSER.haengt() else "ok", "haengt": BROWSER.haengt(), "angemeldet": BROWSER.angemeldet, "letzter_erfolg": BROWSER.letzter_erfolg,
                           "fehler": fehler if zeit > BROWSER.letzter_erfolg else "", "pruefung": pruefung,
                           "freigaben_offen": len(offen), "ziele": sorted(ZIELE),
                           "gesperrte_hosts": dict(sorted(BROWSER.gesperrt.items(), key=lambda x: -x[1])[:30]),
                           "anfragen": dict(sorted(BROWSER.anfragen.items(), key=lambda x: -x[1])[:40])})

    def do_POST(self):
        if urllib.parse.urlsplit(self.path).path != "/mcp":
            return self._senden(404, {"error": "Unbekannter Pfad."})
        agent = self._agent()
        if not agent:
            protokoll("-", "anmeldung", 401, "schluessel")
            return self._senden(401, {"error": "Unbekannter oder fehlender Zugangsschluessel."})
        try:
            laenge = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            laenge = -1
        if laenge < 0 or laenge > MAX_ANFRAGE:
            return self._senden(413, {"error": "Anfrage zu gross."})
        try:
            m = json.loads(self.rfile.read(laenge) or b"null")
        except (ValueError, UnicodeDecodeError):
            m = None
        if not isinstance(m, dict) or m.get("jsonrpc") != "2.0" or not isinstance(m.get("method"), str):
            return self._senden(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "JSON-RPC 2.0 erwartet."}})
        methode, nid, params = m["method"], m.get("id"), m.get("params") or {}
        if "id" not in m:
            return self._senden(202)
        if methode == "initialize":
            v = params.get("protocolVersion") if isinstance(params, dict) else None
            protokoll(agent, "start", 200)
            return self._senden(200, {"jsonrpc": "2.0", "id": nid, "result": {
                "protocolVersion": v if v in PROTOKOLL_VERSIONEN else PROTOKOLL_VERSIONEN[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "browser-wache", "version": "1"}, "instructions": HINWEIS}})
        if methode == "ping":
            return self._senden(200, {"jsonrpc": "2.0", "id": nid, "result": {}})
        if methode == "tools/list":
            return self._senden(200, {"jsonrpc": "2.0", "id": nid, "result": {"tools": WERKZEUGE}})
        if methode != "tools/call" or not isinstance(params, dict):
            return self._senden(200, {"jsonrpc": "2.0", "id": nid, "error": {"code": -32601, "message": "Unbekannte Methode."}})
        name, argumente = params.get("name"), params.get("arguments") or {}
        if not isinstance(argumente, dict):
            return self._senden(200, self._text(nid, "arguments muss ein Objekt sein.", True))
        try:
            if name == "nahaus_browser_lesen":
                klicks = [_text(k, 120) for k in (argumente.get("klicks") or []) if _text(k, 120)][:5]
                n = argumente.get("max_zeichen") if isinstance(argumente.get("max_zeichen"), int) else LESEN_STANDARD
                text = BROWSER.lesen(_text(argumente.get("pfad"), 500), klicks, _text(argumente.get("suche"), 120),
                                     max(2000, min(LESEN_MAX, n)))
                protokoll(agent, "lesen", 200)
                return self._senden(200, self._text(nid, text))
            if name == "nahaus_browser_auftrag":
                a = auftrag_pruefen(argumente)
                fid, neu = vorlegen(agent, a)
                protokoll(agent, "auftrag-vorgelegt" if neu else "auftrag-doppelt", 202, fid)
                return self._senden(200, self._text(nid, (
                    f"Zur Freigabe vorgelegt: {fid}. In Nahaus ist noch NICHTS geaendert. Der Inhaber entscheidet im "
                    f"Leitstand. Sag im Chat kurz, dass {fid} wartet und was er tut. Stand mit nahaus_browser_freigabe_status."
                    if neu else f"Dieser Auftrag liegt schon als {fid} zur Freigabe vor. Nicht noch einmal vorlegen.")))
            if name == "nahaus_browser_freigabe_status":
                fid = argumente.get("id")
                liste = status(agent, fid if isinstance(fid, str) and ID.match(fid) else None)
                return self._senden(200, self._text(nid, json.dumps(liste, ensure_ascii=False) if liste else
                                                    "Keine Browser-Auftraege gefunden."))
        except Fehler as e:
            protokoll(agent, str(name)[:40], 400, str(e))
            return self._senden(200, self._text(nid, str(e), True))
        protokoll(agent, "unbekannt", 404, str(name)[:60])
        return self._senden(200, self._text(nid, f"Werkzeug {str(name)[:60]} gibt es nicht.", True))


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16


def main():
    global BROWSER
    if not zugaenge():
        print("BROWSER_ZUGAENGE fehlt oder Schluessel zu kurz.", file=sys.stderr)
    for ordner in ("offen", "entscheidungen", "erledigt", "bilder"):
        try:
            (FREIGABEN / ordner).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    nach_neustart()
    BROWSER = Browser()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    threading.Thread(target=freigaben_schleife, daemon=True).start()
    threading.Thread(target=waechter_schleife, daemon=True).start()
    port = int(os.environ.get("BROWSER_PORT", "8093"))
    print(json.dumps({"start": f"Browser-Wache auf Port {port}", "agenten": sorted(zugaenge()), "ziele": sorted(ZIELE),
                      "proxy": bool(PROXY), "zugang": bool(os.environ.get("NAHAUS_WEB_PASSWORT"))}), flush=True)
    Server(("0.0.0.0", port), Wache).serve_forever()


if __name__ == "__main__":
    main()
