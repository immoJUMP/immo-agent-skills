"""Leitstand: Rueckfragen halten eine Karte offen, erst eine Entscheidung schliesst sie.

Lauf: python3 -m unittest discover -s tests/agenten-doktor
"""
import importlib.util
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
API = REPO / "skills/agenten-doktor/installer/server/leitstand/api.py"
BOT, MENSCH = {"_id": "bot-vera", "username": "vera", "name": "Vera"}, {"_id": "u-inhaber", "username": "inhaber", "name": "Inhaber"}
KARTE = ("🟡 ENTSCHEIDUNG [V-H1-Heizung] Heizung Haus 1 reparieren\n"
         "Lage: Heizung faellt aus, Angebot liegt vor.\nVorschlag: Firma A beauftragen\nOptionen: 1) Firma A 2) Firma B")


def nachricht(wer, text, minute):
    return {"u": wer, "msg": text, "ts": f"2026-12-09T10:{minute:02d}:00.000Z"}


class LeitstandRueckfrageTest(unittest.TestCase):
    def setUp(self):
        self.daten = Path(tempfile.mkdtemp())
        os.environ.update(LEITSTAND_DATEN=str(self.daten), INHABER_BENUTZER="inhaber",
                          LEITSTAND_RC_USER_ID="leitstand", LEITSTAND_RC_TOKEN="x")
        spec = importlib.util.spec_from_file_location("leitstand_api_r", API)
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)
        (self.daten / "konfig.json").write_text(json.dumps(
            {"bots": {"vera": {"name": "Vera", "rid": "r1", "user_id": "bot-vera"}}}))
        self.thread, self.gepostet = [], []
        self.api.rc = self.rc

    def rc(self, methode, pfad, daten=None):
        if pfad.startswith("groups.history"):
            karte = {"_id": "k1", "u": BOT, "msg": KARTE, "ts": "2026-12-09T09:00:00.000Z",
                     "tcount": len(self.thread), "replies": ["u-inhaber"] if self.thread else []}
            return {"messages": [karte]}
        if pfad.startswith("chat.getThreadMessages"):
            return {"messages": list(reversed(self.thread))}  # neueste zuerst, wie angefragt
        if pfad == "chat.postMessage":
            self.gepostet.append(daten)
            return {"success": True}
        raise AssertionError(pfad)

    def karte(self):
        lage = self.api.lage_bauen()
        alle = lage["offen"] + lage["erledigt"]
        self.assertEqual(len(alle), 1)
        return alle[0], lage

    def test_erkennung(self):
        ja = ["@vera Rückfrage: Was kostet Firma B?", "Rueckfrage zum Angebot", "Frage: gibt es ein drittes Angebot",
              "Wie alt ist die Heizung?", "@vera wann kann Firma A?  "]
        nein = ["Entscheidung: Option 1, Firma A.", "Abgelehnt. Bitte nichts weiter unternehmen.", "Mach Firma A."]
        for t in ja:
            self.assertTrue(self.api.ist_rueckfrage(t), t)
        for t in nein:
            self.assertFalse(self.api.ist_rueckfrage(t), t)

    def test_ohne_antwort_offen(self):
        k, lage = self.karte()
        self.assertEqual(k["status"], "offen")
        self.assertIn(k, lage["offen"])

    def test_entscheidung_schliesst(self):
        self.thread = [nachricht(MENSCH, "@vera Entscheidung: Option 1, Firma A.", 1)]
        k, lage = self.karte()
        self.assertEqual(k["status"], "beantwortet")
        self.assertIn(k, lage["erledigt"])

    def test_rueckfrage_bleibt_offen_bis_entscheidung(self):
        self.thread = [nachricht(MENSCH, f"@vera Rückfrage: Was kostet Firma B?\n{self.api.RUECKFRAGE_HINWEIS}", 1)]
        k, lage = self.karte()
        self.assertEqual(k["status"], "rueckfrage")
        self.assertIn(k, lage["offen"])
        self.assertEqual(k["verlauf"][0]["text"], "Rückfrage: Was kostet Firma B?")  # ohne @ und Hinweis

        self.thread.append(nachricht(BOT, "Firma B: 2.400 € brutto.\nVorschlag: Firma B beauftragen\nOptionen: 1) Firma B 2) Firma A", 2))
        k, _ = self.karte()
        self.assertEqual(k["status"], "antwort")
        self.assertEqual(k["vorschlag"], "Firma B beauftragen")
        self.assertTrue(k["vorschlag_neu"])
        self.assertEqual(k["optionen"][0]["text"], "Firma B")
        self.assertEqual([e["art"] for e in k["verlauf"]], ["mensch", "agent"])

        self.thread.append(nachricht(MENSCH, "@vera Entscheidung: Vorschlag angenommen (Firma B beauftragen).", 3))
        k, _ = self.karte()
        self.assertEqual(k["status"], "beantwortet")

    def test_frage_im_chat_mit_fragezeichen(self):
        self.thread = [nachricht(MENSCH, "Ist das die guenstigste Firma?", 1)]
        k, _ = self.karte()
        self.assertEqual(k["status"], "rueckfrage")

    # Agenten halten sich nicht immer ans Format: neue Optionen trotzdem als Knoepfe
    def test_neue_optionen_in_folgezeile(self):
        """Echte Antwort aus der Probe am 10.12.2026: Kopfzeile allein, Optionen darunter, Satz danach."""
        self.thread = [nachricht(MENSCH, f"@vera Rückfrage: Was ist das?\n{self.api.RUECKFRAGE_HINWEIS}", 1),
                       nachricht(BOT, "Das ist eine Testkarte.\n\nNeue Optionen:\n"
                                      "1) Test bestanden 2) Test nicht bestanden 3) Test wiederholen\n\n"
                                      "Ich habe nichts ausgeführt und warte auf deine Entscheidung.", 2)]
        k, _ = self.karte()
        self.assertEqual(k["status"], "antwort")
        self.assertTrue(k["vorschlag_neu"])
        self.assertEqual([o["text"] for o in k["optionen"]], ["Test bestanden", "Test nicht bestanden", "Test wiederholen"])
        self.assertEqual(k["vorschlag"], "Firma A beauftragen")  # alter Vorschlag bleibt, nur Optionen neu

    def test_optionen_als_liste_und_fett(self):
        felder = self.api.felder_lesen([
            "**Neuer Vorschlag:** Firma B beauftragen", "**Optionen:**", "1. Firma B (2.400 €)", "- 2) Firma A.",
            "* 3) Noch ein Angebot einholen", "", "Sag mir, was ich tun soll."])
        self.assertEqual(felder["vorschlag"], "Firma B beauftragen")
        self.assertEqual([(o["nr"], o["text"]) for o in felder["optionen"]],
                         [("1", "Firma B (2.400 €)"), ("2", "Firma A"), ("3", "Noch ein Angebot einholen")])

    def test_optionen_in_einer_zeile_unveraendert(self):
        felder = self.api.felder_lesen(["Optionen: 1) Firma A für 2.400 € 2) Firma B"])
        self.assertEqual([o["text"] for o in felder["optionen"]], ["Firma A für 2.400 €", "Firma B"])

    def test_blockformat_mit_stichpunkten(self):
        k = self.api.karte_lesen("🟡 ENTSCHEIDUNG [V-H6-Heizung] Techniker nicht gekommen\n🏠 Musterweg 1 (H6), DG\n"
                                 "Lage:\n- Anruf 17:54, Techniker fehlt\n- **CO-Wert** 2008 ppm\n"
                                 "Vorschlag:\n- Fachbetrieb anrufen\n- dann Mieterin zurueckrufen\n"
                                 "Optionen:\n1) So machen\n2) Kollege ruft an")
        self.assertEqual(k["lage"], "Anruf 17:54, Techniker fehlt · CO-Wert 2008 ppm")
        self.assertEqual(k["vorschlag"], "Fachbetrieb anrufen · dann Mieterin zurueckrufen")
        self.assertEqual([o["text"] for o in k["optionen"]], ["So machen", "Kollege ruft an"])
        alt = self.api.karte_lesen("🟡 ENTSCHEIDUNG [V-1] T\nLage: a · b\nVorschlag: c\nOptionen: 1) x 2) y")
        self.assertEqual((alt["lage"], alt["vorschlag"], len(alt["optionen"])), ("a · b", "c", 2))

    def test_fliesstext_mit_nummern_ist_keine_option(self):
        felder = self.api.felder_lesen(["Ich habe 2) Rechnungen geprüft.", "1) Das war alles."])
        self.assertNotIn("optionen", felder)

    # Senden ueber die HTTP-Schnittstelle
    def post(self, daten, benutzer="inhaber"):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), self.api.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/api/antwort",
                                         data=json.dumps(daten).encode(), method="POST", headers={
                                             "Content-Type": "application/json", "X-Leitstand": "1",
                                             "X-Leitstand-Benutzer": benutzer})
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
        finally:
            srv.shutdown()
            srv.server_close()

    def test_rueckfrage_senden(self):
        self.assertEqual(self.post({"karte": "k1", "text": "Was kostet Firma B?", "art": "rueckfrage"}), 200)
        text = self.gepostet[-1]["text"]
        self.assertTrue(text.startswith("@vera Rückfrage: Was kostet Firma B?"))
        self.assertIn(self.api.RUECKFRAGE_HINWEIS, text)
        self.assertEqual(self.gepostet[-1]["tmid"], "k1")
        self.assertEqual(self.post({"karte": "k1", "text": "Rückfrage: doppelt?", "art": "rueckfrage"}), 200)
        self.assertNotIn("Rückfrage: Rückfrage", self.gepostet[-1]["text"])
        protokoll = (self.daten / "entscheidungen.jsonl").read_text()
        self.assertIn('"art": "rueckfrage"', protokoll)

    def test_entscheidung_senden_unveraendert(self):
        self.assertEqual(self.post({"karte": "k1", "text": "Entscheidung: Option 1, Firma A."}), 200)
        self.assertEqual(self.gepostet[-1]["text"], "@vera Entscheidung: Option 1, Firma A.")

    def test_falsche_art_und_fremde(self):
        self.assertEqual(self.post({"karte": "k1", "text": "x", "art": "loeschen"}), 400)
        self.assertEqual(self.post({"karte": "k1", "text": "x", "art": "rueckfrage"}, benutzer="team"), 403)
        self.assertEqual(self.gepostet, [])


if __name__ == "__main__":
    unittest.main()
