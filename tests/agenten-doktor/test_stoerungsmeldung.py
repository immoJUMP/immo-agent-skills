"""Stoerungsmeldung: wird wiederholt, bis sie ankommt; Pruefpunkt fuer den Meldeweg; Browser-Wache wird nur ohne
laufenden Auftrag neu gestartet (Vorfall 16.12.: Browser 19 Stunden rot, Meldung scheiterte an 'chat not found').

Lauf: python3 -m unittest discover -s tests/agenten-doktor
"""
import json
import tempfile
import unittest
from pathlib import Path

from test_ausloeser import HAT_YAML, doktor_laden


@unittest.skipUnless(HAT_YAML, "PyYAML fehlt (Test laeuft auf dem Server)")
class StoerungsmeldungTest(unittest.TestCase):
    def setUp(self):
        self.d = doktor_laden(Path(tempfile.mkdtemp()))
        self.buch, self.gesendet, self.fehler = [], [], ["Telegram-Nachricht nicht zugestellt (400: Bad Request: chat not found)."]
        self.d.logbuch = lambda titel, zeilen, art: self.buch.append(titel)

        def senden(text):
            if self.fehler:
                raise self.d.Fehler(self.fehler[0])
            self.gesendet.append(text)
        self.d.telegram_technik = senden
        self.rot = [(self.d.ROT, "Browser-Wache", "Der Browser antwortet nicht rechtzeitig.")]

    def lauf(self):
        self.d.stoerung_melden({"DOMAIN": "x.example"}, {}, self.rot)
        return self.d.zustand().get("stoerung") or {}

    def test_wiederholt_bis_zugestellt_und_logbuch_nur_einmal(self):
        self.assertFalse(self.lauf().get("gemeldet"))          # erster Lauf: merkt sich den Befund
        st = self.lauf()                                       # zweiter Lauf: Zustellung scheitert
        self.assertFalse(st.get("gemeldet"))
        self.assertEqual(st.get("zustellversuche"), 1)
        st = self.lauf()                                       # dritter: scheitert wieder, kein zweiter Logbucheintrag
        self.assertEqual(st.get("zustellversuche"), 2)
        self.assertEqual(self.buch.count("Stoerungsmeldung an den Eigentuemer nicht zugestellt"), 1)
        self.fehler.clear()
        st = self.lauf()                                       # vierter: kommt an
        self.assertTrue(st.get("gemeldet"))
        self.assertEqual(len(self.gesendet), 1)
        self.assertIn("Nahaus-Weboberfläche", self.gesendet[0])
        self.lauf()                                            # danach nicht noch einmal
        self.assertEqual(len(self.gesendet), 1)

    def test_pruefpunkt_meldeweg(self):
        self.d.KONFIG.write_text("TECHNIK_TELEGRAM_CHAT=42\nMELDE_TELEGRAM_CHAT=-100\n")
        self.d.geheim = lambda: {"DOKTOR_TELEGRAM_BOT_TOKEN": "t"}
        antworten, gefragt = [], []

        def api(methode, url, daten=None, **k):
            gefragt.append((url.rsplit("/", 1)[1], daten["chat_id"]))
            return antworten.pop(0)
        self.d.http_json = api
        # Bot darf nicht schreiben (Betreuer hat ihn nie gestartet): gelb, mit Hinweis
        antworten.append((400, {"ok": False, "description": "Bad Request: PEER_ID_INVALID"}))
        ampel, text = self.d.technik_ziel_pruefen()
        self.assertEqual(ampel, self.d.GELB)
        self.assertIn("PEER_ID_INVALID", text)
        self.assertIn("/start", text)
        self.assertEqual(gefragt, [("sendChatAction", 42)])   # nur der Chat, an den Stoerungen gehen
        # darf schreiben: gruen, und 24 Stunden lang ohne erneute Anfrage
        antworten.append((200, {"ok": True}))
        self.assertEqual(self.d.technik_ziel_pruefen(), (self.d.GRUEN, "Stoerungsmeldungen erreichen den Technik-Chat"))
        self.assertEqual(self.d.technik_ziel_pruefen()[0], self.d.GRUEN)
        self.assertEqual(len(gefragt), 2)

        def kaputt(*a, **k):
            raise OSError("https://api.telegram.org/botGEHEIM/sendChatAction")
        self.d.http_json = kaputt
        self.d.KONFIG.write_text("TECHNIK_TELEGRAM_CHAT=43\n")   # anderer Chat: Merker gilt nicht
        ampel, text = self.d.technik_ziel_pruefen()
        self.assertEqual(ampel, self.d.GELB)
        self.assertNotIn("GEHEIM", text)
        self.d.geheim = lambda: {}
        self.assertEqual(self.d.technik_ziel_pruefen()[0], self.d.GELB)

    def test_browser_auftrag_laeuft(self):
        ordner = self.d.DATEN / "leitstand" / "browser-freigaben" / "erledigt"
        ordner.mkdir(parents=True)
        self.assertFalse(self.d.browser_auftrag_laeuft())
        (ordner / "B-0000000001.json").write_text(json.dumps({"stand": "ausgefuehrt"}))
        self.assertFalse(self.d.browser_auftrag_laeuft())
        (ordner / "B-0000000002.json").write_text(json.dumps({"stand": "in-arbeit"}))
        self.assertTrue(self.d.browser_auftrag_laeuft())


if __name__ == "__main__":
    unittest.main()
