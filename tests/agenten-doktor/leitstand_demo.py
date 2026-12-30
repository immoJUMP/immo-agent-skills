"""Leitstand zum Ansehen und Ausprobieren auf dem eigenen Rechner, mit erfundenen Karten und nachgebautem Chat.

    python3 tests/agenten-doktor/leitstand_demo.py        # Geschaeftsfuehrung http://127.0.0.1:8801, Verwaltung :8802

Beide Seiten zeigen denselben Stand, so laesst sich das gleichzeitige Arbeiten pruefen. Alles liegt in einem
Wegwerf-Ordner, nichts geht nach draussen. Haeuser, Namen und Betraege sind frei erfunden.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import threading
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LEITSTAND = REPO / "skills/agenten-doktor/installer/server/leitstand"
BOT, INHABER_UID = "bot-vera", "uid-inhaber"
JETZT = datetime.now(timezone.utc)


def vor(tage: float) -> str:
    return (JETZT - timedelta(days=tage)).isoformat().replace("+00:00", "Z")


def tag(tage: float) -> str:
    return (JETZT + timedelta(days=tage)).strftime("%d.%m.")


# (Tage her, Text, [Antworten im Thread: (Tage her, Agent?, Text)])
KARTEN = [
    (0.1, f"🔴 DRINGEND [V-M12-Wasser] Rohrbruch im Keller, Wasser ist abgestellt\nLage: 💧 Rohr hinter der Waschküche geplatzt · 🏠 acht Wohnungen ohne Wasser · 🔧 Notdienst kann in 90 Minuten da sein\n"
          f"Verlauf: {tag(-1)} Mieter meldet feuchte Wand · {tag(0)} 7:40 Uhr Wasser steht im Keller · {tag(0)} 7:55 Uhr Haupthahn zu\nBetrag: 1.450 €\n"
          "Vorschlag: Notdienst beauftragen, bis 1.450 € · danach Versicherung melden\nOptionen: 1) Notdienst beauftragen 2) Zweites Angebot abwarten 3) Ich fahre selbst hin", []),
    (0.4, f"🟡 ENTSCHEIDUNG [V-Notar-7] Notartermin bestätigen: Lindenhof 3\nLage: 📄 Entwurf vom Notar liegt vor · 🏦 Finanzierung ist zugesagt · ✏️ Zwei Punkte sind noch offen\nVerlauf: {tag(-9)} Kaufpreis geeinigt · {tag(-3)} Entwurf vom Notar da · {tag(-1)} Verkäufer bestätigt Termin\n"
          f"Betrag: 1.280.000 €\nFrist: {tag(1)}\nVorschlag: Termin am {tag(1)} bestätigen · offene Punkte vorher telefonisch klären\nOptionen: 1) Bestätigen 2) Verschieben", []),
    (4.2, "🟡 ENTSCHEIDUNG [V-B4-Hahn] Wasserhahn tropft in der Küche\nLage: 🚰 Hahn tropft seit einer Woche · 👤 Mieter ist nachmittags zu Hause\nVorschlag: Hausmeister am Donnerstag schicken\nOptionen: 1) Hausmeister schicken 2) Firma beauftragen", []),
    (6.0, "🟡 ENTSCHEIDUNG [V-M12-Dach] Dachrinne läuft über\nLage: x\nVorschlag: y", []),
    (3.4, "🟡 ENTSCHEIDUNG [V-M12-Dach] Dachrinne läuft über\nLage: x\nVorschlag: y", []),
    (1.2, "🟡 ENTSCHEIDUNG [V-M12-Dach] Dachrinne: Angebot über 380 € ist da\nLage: 🌧️ Rinne läuft bei Regen über · 📄 Angebot 380 € brutto · 📅 Firma kann nächste Woche\nVorschlag: Angebot annehmen", []),
    (2.6, "🔴 DRINGEND [V-K9-Heizung] Heizungsausfall im ganzen Haus\nLage: 🔥 Brenner gestört, Ersatzteil nötig · 🏠 sechs Wohnungen kalt · 📄 Angebot 2.350 € liegt vor\nBetrag: 2.350 €\nVorschlag: Angebot annehmen, Einbau morgen früh\nOptionen: 1) Annehmen 2) Zweite Firma fragen", []),
    (5.1, "🟡 ENTSCHEIDUNG [V-B4-Kaution] Kaution nach Auszug abrechnen\nLage: 🔑 Übergabe ohne Mängel · 💶 Kaution 1.950 €\nVorschlag: Kaution voll auszahlen\nOptionen: 1) Auszahlen 2) Einbehalt prüfen", []),
    (1.0, "🟡 ENTSCHEIDUNG [V-K9-Termin] Besichtigung Wohnung 5: welcher Tag?\nLage: 👥 Drei Interessenten warten · 📅 Dienstag oder Mittwoch ab 16 Uhr\nVorschlag: Dienstag 16 Uhr\nOptionen: 1) Dienstag 2) Mittwoch",
     [(0.8, False, "@vera Rückfrage: Haben alle drei ihre Unterlagen geschickt?"), (0.7, True, "Zwei von drei. Bei der dritten Person fehlt der Einkommensnachweis, ich habe sie heute erinnert.")]),
    (2.0, "🟡 ENTSCHEIDUNG [V-Steuer] Steuerberater braucht Belege für November\nLage: 📎 Vier Belege fehlen\nVorschlag: Belege heute zusammenstellen", []),
    (0.9, "🟡 ENTSCHEIDUNG [V-B4-Miete] Mieterhöhung für drei Wohnungen vorbereiten\nLage: 📈 Letzte Anpassung vor vier Jahren\nVorschlag: Schreiben als Entwurf anlegen\nOptionen: 1) Entwürfe anlegen 2) Später", []),
    (3.0, "🟡 ENTSCHEIDUNG [V-K9-Muell] Falsch befüllte Tonne wird nicht geleert\nLage: 🗑️ Sonderleerung kostet 48 €\nVorschlag: Sonderleerung bestellen",
     [(2.9, False, "@vera Entscheidung: Vorschlag angenommen (Sonderleerung bestellen)."), (2.8, True, "Bestellt für Freitag.")]),
    (0.5, "🟡 ENTSCHEIDUNG [V-M12-Klingel] Klingelschild für Wohnung 2 bestellen?\nLage: 🔔 Neuer Mieter zieht am Monatsersten ein\nVorschlag: Schild für 14 € bestellen", []),
    (0.3, "🟡 ENTSCHEIDUNG [V-K9-Schluessel] Zweiter Schlüssel für den Fahrradkeller\nLage: 🔑 Mieter hat nur einen bekommen\nVorschlag: Nachmachen lassen, 12 €", []),
]


class ChatAttrappe(BaseHTTPRequestHandler):
    nachrichten: list = []

    def log_message(self, *a):
        pass

    def _json(self, d):
        b = json.dumps(d).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path); q = urllib.parse.parse_qs(u.query)
        if u.path.endswith("groups.history"):
            oben = [n for n in self.nachrichten if not n.get("tmid")]
            for n in oben:
                t = [x for x in self.nachrichten if x.get("tmid") == n["_id"]]
                n.update({"tcount": len(t), "tlm": max((x["ts"] for x in t), default=""), "replies": sorted({x["u"]["_id"] for x in t})})
            wann = lambda n: datetime.fromisoformat(n["ts"].replace("Z", "+00:00"))  # noqa: E731
            bis, ab = q.get("latest", [""])[0], datetime.fromisoformat(q["oldest"][0].replace("Z", "+00:00"))
            oben = [n for n in oben if wann(n) >= ab and (not bis or wann(n) <= datetime.fromisoformat(bis.replace("Z", "+00:00")) + timedelta(milliseconds=1))]
            return self._json({"messages": sorted(oben, key=wann, reverse=True)[:100]})
        self._json({"messages": [n for n in self.nachrichten if n.get("tmid") == q.get("tmid", [""])[0]]})

    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.nachrichten.append({"_id": f"p{len(self.nachrichten)}", "tmid": d.get("tmid"), "msg": d["text"],
                                 "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "u": {"_id": INHABER_UID, "name": "Inhaber"}})
        self._json({"success": True})


def daten_anlegen(daten: Path) -> None:
    n = ChatAttrappe.nachrichten
    n.clear()
    for i, (her, text, thread) in enumerate(KARTEN):
        n.append({"_id": f"k{i}", "msg": text, "ts": vor(her), "u": {"_id": BOT, "name": "Vera"}})
        for j, (h, agent, t) in enumerate(thread):
            n.append({"_id": f"k{i}t{j}", "tmid": f"k{i}", "msg": t, "ts": vor(h),
                      "u": {"_id": BOT, "name": "Vera"} if agent else {"_id": INHABER_UID, "name": "Inhaber"}})
    (daten / "entwuerfe").mkdir(parents=True)
    dateien = {
        "konfig.json": {"domain": "", "firma": "Muster Immobilien", "bots": {"vera": {"name": "Vera", "rolle": "Verwaltung", "emoji": "📬", "raum": "vera", "rid": "r1", "user_id": BOT}}},
        "benutzer.json": {"konten": {}, "benutzer": {"inhaber": {"name": "Alex Muster", "ansicht": "geschaeftsfuehrung"},
                                                     "verwaltung": {"name": "Kim Beispiel", "ansicht": "verwaltung", "antworten": True, "freigeben": True}}},
        "stapel.json": {"agenten": {"vera": "verwaltung"}},
        "objekte.json": {"objekte": [{"name": "Musterweg 12", "kennungen": ["M12"]}, {"name": "Birkenallee 4", "kennungen": ["B4"]}, {"name": "Kastanienhof 9", "kennungen": ["K9"]}]},
        "entwuerfe/e1.json": {"entwurf_id": "e1", "agent": "vera", "an": "mieter@example.org", "betreff": "Ihre Meldung zum Treppenhauslicht",
                              "text": "Guten Tag,\n\ndanke für Ihre Meldung. Der Hausmeister tauscht die Lampe am Donnerstag aus.\n\nMit freundlichen Grüßen\nMuster Immobilien", "pruefsumme": "a" * 64},
    }
    for name, d in dateien.items():
        (daten / name).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def start(ports=(8801, 8802)) -> list:
    chat = ThreadingHTTPServer(("127.0.0.1", 0), ChatAttrappe)
    daten = Path(tempfile.mkdtemp(prefix="leitstand-demo-"))
    daten_anlegen(daten)
    os.environ.update(LEITSTAND_SITE=str(LEITSTAND / "site"), LEITSTAND_DATEN=str(daten), INHABER_BENUTZER="inhaber", LEITSTAND_NUR_VON="",
                      RC_URL=f"http://127.0.0.1:{chat.server_port}", LEITSTAND_RC_USER_ID=INHABER_UID, LEITSTAND_RC_TOKEN="demo")
    spec = importlib.util.spec_from_file_location("leitstand_demo_api", LEITSTAND / "api.py")
    api = importlib.util.module_from_spec(spec); spec.loader.exec_module(api)
    server = [chat]
    for port, wer in zip(ports, ("inhaber", "verwaltung")):
        art = type("H", (api.Handler,), {"benutzer": lambda self, w=wer: w})
        server.append(ThreadingHTTPServer(("127.0.0.1", port), art))
    for s in server:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    return [api, *server]


if __name__ == "__main__":
    start()
    print("Geschäftsführung http://127.0.0.1:8801  ·  Verwaltung http://127.0.0.1:8802  (Strg+C beendet)", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        sys.exit(0)
