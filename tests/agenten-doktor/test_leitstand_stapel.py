"""Leitstand, der Stapel: Reihenfolge, Ansichten nach Rolle, Vertretung, gleichzeitiges Arbeiten.

Alle Haeuser, Namen und Betraege sind erfunden. Lauf: python3 -m unittest discover -s tests/agenten-doktor
"""
import importlib.util
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LEITSTAND = REPO / "skills/agenten-doktor/installer/server/leitstand"
JETZT = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


def laden(name, pfad):
    spec = importlib.util.spec_from_file_location(name, pfad)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


S = laden("stapel_test", LEITSTAND / "stapel.py")
R = S.regeln({"agenten": {"vera": "verwaltung"}})


def karte(kid, titel, tage=0.1, **mehr):
    z = (JETZT - timedelta(days=tage)).isoformat()
    return {"id": kid, "agent": "vera", "agent_name": "Vera", "titel": titel, "lage": "", "vorschlag": "", "optionen": [], "zeit": z,
            "wartet_seit": z, "dringend": False, "wichtig": False, "status": "offen", "verlauf": [], "fruehere": [], **mehr}


def stapel(karten, ansicht=S.GF, r=R, **lage):
    return S.fuer_ansicht({"offen": karten, **lage}, ansicht, r, JETZT)


def reihe(karten, ansicht=S.GF, r=R):
    return [s["id"] for s in stapel(karten, ansicht, r)["stapel"]]


def eintrag(k, ansicht=S.GF, r=R):
    return stapel([k], ansicht, r)["stapel"][0]


class Reihenfolge(unittest.TestCase):
    def test_gefahr_dann_dringend_dann_rest(self):
        self.assertEqual(reihe([karte("klein", "Schild bestellen"), karte("rechnung", "Rechnung über 9.000 € zahlen", dringend=True),
                                karte("gas", "Gasgeruch im Flur", dringend=True)]), ["gas", "rechnung", "klein"])

    def test_alte_gefahr_liegt_vor_jeder_rechnung(self):
        self.assertEqual(reihe([karte("r", "Rechnung über 30.000 € bis 01.12. zahlen", 14, dringend=True), karte("g", "Nullleiter unterbrochen", 0.5, dringend=True),
                                karte("a", "Nullleiter unterbrochen", 14, dringend=True)], S.GF, S.regeln({"agenten": {"vera": "verwaltung"}, "vertretung_ab": JETZT.isoformat()}))[-1], "r")

    def test_geld_hebt_an(self):
        self.assertEqual(reihe([karte("a", "Angebot 600 €"), karte("b", "Angebot 30.000 €"), karte("c", "Angebot 2.000 €")]), ["b", "c", "a"])

    def test_liegengebliebenes_rueckt_nach_drei_tagen_vor(self):
        hahn, neu = karte("hahn", "Wasserhahn tropft", 2.9), karte("neu", "Angebot 900 €", 0.1)
        self.assertEqual(reihe([hahn, neu]), ["neu", "hahn"])
        hahn = karte("hahn", "Wasserhahn tropft", 3.1)
        self.assertEqual(reihe([hahn, neu]), ["hahn", "neu"])

    def test_liegen_allein_schlaegt_nie_etwas_dringendes(self):
        self.assertEqual(reihe([karte("alt", "Tür quietscht", 59), karte("eilt", "Rückruf zugesagt", dringend=True)]), ["eilt", "alt"])

    def test_frist_heute_geht_vor_altem_dringenden(self):
        self.assertEqual(reihe([karte("alt", "Rückruf zugesagt", 6, dringend=True), karte("heute", "Kündigungsfrist Versorger 01.12.", 6),
                                karte("woche", "Zahlen bis 07.12.", 6)]), ["heute", "alt", "woche"])

    def test_taeglich_neu_gemeldet_setzt_die_uhr_nicht_zurueck(self):
        k = karte("x", "Tür quietscht", 0.1, wartet_seit=(JETZT - timedelta(days=5)).isoformat())
        self.assertIn("Verwaltung hat 5 Tage nicht geantwortet", [g["text"] for g in eintrag(k)["gruende"]])

    def test_frist(self):
        def f(text, tage=0.1):
            return S.frist(text, JETZT - timedelta(days=tage))
        self.assertEqual(str(f("zahlen bis 03.12.")), "2026-12-03")
        self.assertEqual(str(f("Frist 05.01.")), "2027-01-05")  # Jahreswechsel
        self.assertEqual(str(f("Notartermin am 02.12.26")), "2026-12-02")
        self.assertIsNone(f("Mietzeit bis 31.12.2030"))
        self.assertIsNone(f("Schreiben vom 12.11."))
        self.assertIsNone(f("bis 45.13."))
        self.assertEqual(str(f("Frist: 2026-12-03")), "2026-12-03")
        self.assertIsNone(f("Bescheid vom 2026-11-12"))
        self.assertIn("Frist morgen", [g["text"] for g in eintrag(karte("n", "Zahlen bis 02.12.?"))["gruende"]])

    def test_zeile_frist_gewinnt(self):
        def f(wert):
            return S.frist_von(karte("x", "Zahlen bis 20.12.", frist=wert), JETZT)
        self.assertEqual(str(S.frist("Kündigungsfrist Versorger 03.12.", JETZT)), "2026-12-03")
        for wert, soll in (("2026-12-05", "2026-12-05"), ("05.12.2026", "2026-12-05"), ("5.12.26", "2026-12-05"), ("05.12.", "2026-12-05"),
                           ("24.10.2026", "2026-10-24"), ("bald", "2026-12-20"), ("99.99.2026", "2026-12-20"), ("", "2026-12-20")):
            with self.subTest(wert):
                self.assertEqual(str(f(wert)), soll)

    def test_betraege_lesen(self):
        for text, soll in (("1.717,52 €", 1717.52), ("48 Euro", 48), ("EUR 2.350", 2350), ("1,2 Mio. €", 2_000_000), ("385,86 €", 385.86),
                           ("Rechnung 32012025", 0), ("4.920,65 € und 300 €", 4920.65), ("2.000.- ", 0), ("", 0)):
            with self.subTest(text):
                if text == "1,2 Mio. €":
                    self.assertGreaterEqual(S.betrag(text), 1_000_000)
                else:
                    self.assertAlmostEqual(S.betrag(text), soll)

    def test_angezeigt_wird_der_betrag_um_den_es_geht(self):
        k = karte("m", "Rechnung 480 € zahlen?", lage="Gesamtauftrag 90.000 €")
        self.assertEqual(eintrag(k)["betrag_euro"], 480)
        self.assertEqual(eintrag(k)["zustaendig"], S.GF)  # im Zweifel entscheidet der hoechste Betrag ueber die Zustaendigkeit
        self.assertEqual(eintrag({**k, "betrag": "480 €"})["zustaendig"], S.VERWALTUNG)  # "Betrag:" auf der Karte klaert es

    def test_rueckfrage_wartet_beim_agenten_und_kommt_zurueck(self):
        def k(std):
            return karte("r", "Tag?", 2, status="rueckfrage", verlauf=[{"art": "mensch", "zeit": (JETZT - timedelta(hours=std)).isoformat()}])
        self.assertFalse(eintrag(k(2))["im_stapel"])
        self.assertTrue(eintrag(k(30))["im_stapel"])

    def test_alle_kartenarten_in_einem_stapel(self):
        d = stapel([karte("k", "Schild")], entwuerfe=[{"id": "e", "agent": "vera", "betreff": "Mail", "stand": "wartet", "zeit": JETZT.isoformat()},
                                                     {"id": "e2", "agent": "vera", "betreff": "Mail", "stand": "gesendet"}],
                   nahaus=[{"id": "N-1", "agent": "vera", "argumente": "{}", "stand": "wartet", "zeit": JETZT.isoformat()}])
        self.assertEqual({s["id"] for s in d["stapel"]}, {"k", "e", "N-1"})
        self.assertEqual(len(d["entwuerfe"]), 2)  # Erledigtes bleibt in der Lage, nur nicht im Stapel

    def test_offen_folgt_derselben_reihenfolge(self):
        d = stapel([karte("a", "Schild"), karte("b", "Rohrbruch", dringend=True)])
        self.assertEqual([k["id"] for k in d["offen"]], ["b", "a"])  # der Konnektor fuer Claude liest "offen"


class Ansichten(unittest.TestCase):
    def test_verborgenes_fehlt_ganz(self):
        verborgen = ["Notartermin bestätigen", "Makler bietet Haus an", "Steuerberater braucht Belege", "Darlehen verlängern", "Gehalt anpassen",
                     "Termin bei der Bank"]
        karten = [karte(str(i), t) for i, t in enumerate(verborgen)] + [karte("ok", "Bankverbindung des Mieters fehlt")]
        d = stapel(karten, S.VERWALTUNG, erledigt=[karte("alt", "Kaufvertrag Entwurf")], wiedervorlagen=[{"titel": "Notar anrufen", "agent": "vera"}])
        self.assertEqual([k["id"] for k in d["offen"]], ["ok"])
        self.assertEqual((d["erledigt"], d["wiedervorlagen"]), ([], []))
        self.assertNotIn("Notar", json.dumps(d, ensure_ascii=False))
        self.assertEqual(len(stapel(karten)["offen"]), 7)

    def test_nebenbei_genannt_verbirgt_nicht(self):
        for lage in ("Mail ging an ankauf@example.de", "Inserat auf ohne-makler.net", "Konto bei der Musterbank, einer Bank im Ort", "Grundbuchauszug fehlt"):
            with self.subTest(lage):
                self.assertEqual(reihe([karte("x", "Rechnung zahlen", lage=lage)], S.VERWALTUNG), ["x"])
        self.assertEqual(reihe([karte("x", "Unterlagen für die Bank")], S.VERWALTUNG), [])
        self.assertEqual(reihe([karte("x", "Unterlagen", lage="Der Notar wartet")], S.VERWALTUNG), [])  # Eindeutiges bleibt verborgen

    def test_verborgenes_im_verlauf_verbirgt_die_ganze_karte(self):
        for mehr in ({"fruehere": [{"titel": "Notarrechnung Kaufvertrag zahlen?", "zeit": JETZT.isoformat()}]}, {"vorgeschichte": "20.11. Makler meldet sich"},
                     {"verlauf": [{"art": "agent", "text": "Der Kaufpreis ist noch offen", "zeit": JETZT.isoformat()}]}):
            with self.subTest(mehr):
                self.assertEqual(stapel([karte("x", "Anwaltsrechnung zahlen?", **mehr)], S.VERWALTUNG)["offen"], [])
        k = karte("x", "Police prüfen", vorgeschichte="20.11. Makler der Versicherung meldet sich")
        self.assertEqual(reihe([k], S.VERWALTUNG), ["x"])

    def test_bescheinigung_ist_keine_ausgabe(self):
        self.assertEqual(eintrag(karte("x", "Mietbescheinigung über 890 € ausstellen"))["zustaendig"], S.VERWALTUNG)
        self.assertEqual(eintrag(karte("x", "Reparatur für 890 €"))["zustaendig"], S.GF)

    def test_versicherungsmakler_ist_kein_ankauf(self):
        self.assertEqual(reihe([karte("v", "Police prüfen", lage="Makler schickt neue Police der Versicherung")], S.VERWALTUNG), ["v"])

    def test_zustaendig(self):
        for titel, wer in (("Handwerker für 500 €", S.VERWALTUNG), ("Handwerker für 501 €", S.GF), ("Kündigung bestätigen", S.GF),
                           ("Mietvertrag unterschreiben", S.GF), ("Übergabe am Montag", S.VERWALTUNG)):
            with self.subTest(titel):
                self.assertEqual(eintrag(karte("x", titel))["zustaendig"], wer)
        self.assertEqual(eintrag(karte("x", "Heizung ausgefallen", lage="Laut Mietvertrag gekündigt"))["zustaendig"], S.VERWALTUNG)

    def test_unbekannter_agent_nur_fuer_die_geschaeftsfuehrung(self):
        k = karte("x", "Übergabe am Montag", agent="neu")
        self.assertEqual((reihe([k], S.VERWALTUNG), reihe([k])), ([], ["x"]))

    def test_bereich_auf_der_karte_gewinnt(self):
        self.assertEqual(reihe([karte("x", "Unterlagen sortieren", bereich="Ankauf")], S.VERWALTUNG), [])
        self.assertEqual(reihe([karte("x", "Makler führt durch die Mietwohnung", bereich="Vermietung")], S.VERWALTUNG), ["x"])

    def test_kaputte_regeln_aendern_nichts(self):
        self.assertEqual(S.regeln({"grenze_euro": "viel", "tage_verwaltung": -1, "portion": True, "verborgen": [], "unbekannt": 1}), S.regeln({}))
        self.assertEqual(S.regeln(None), S.regeln({}))


class Vertretung(unittest.TestCase):
    def test_verwaltung_schweigt_drei_tage(self):
        self.assertEqual(eintrag(karte("x", "Hahn tropft", 2.9))["vertretung"], "")
        e = eintrag(karte("x", "Hahn tropft", 3.1))
        self.assertEqual(e["vertretung"], S.GF)
        self.assertTrue(eintrag(karte("x", "Hahn tropft", 3.1), S.VERWALTUNG)["entscheidbar"])  # sie darf weiter selbst

    def test_geschaeftsfuehrung_schweigt_zwei_tage(self):
        def darf(tage, titel="Reparatur für 2.350 €", **m):
            return eintrag(karte("x", titel, tage, **m), S.VERWALTUNG)["im_stapel"]
        self.assertFalse(darf(1.9, dringend=True))
        self.assertTrue(darf(2.1, dringend=True))
        self.assertFalse(darf(9))  # nicht dringend: bleibt bei der Geschaeftsfuehrung
        for titel in ("Kündigung aussprechen", "Mieterhöhung verschicken", "Kaution auszahlen"):
            self.assertFalse(darf(9, titel, dringend=True), titel)
        self.assertFalse(darf(9, "Reparatur für 2.350 €", dringend=True, lage="Mieter ist gekündigt, Kaution offen"))

    def test_gefahr_mit_kuerzerer_frist_nur_wenn_eingestellt(self):
        k = karte("x", "Rohrbruch, Notdienst 1.450 €", 0.3, dringend=True)
        self.assertFalse(eintrag(k, S.VERWALTUNG)["im_stapel"])
        self.assertTrue(eintrag(k, S.VERWALTUNG, S.regeln({"agenten": {"vera": "verwaltung"}, "stunden_gefahr": 4}))["im_stapel"])

    def test_uhr_laeuft_erst_ab_dem_start(self):
        def r(ab, **m):
            return S.regeln({"agenten": {"vera": "verwaltung"}, "vertretung_ab": ab, **m})
        teuer, hahn = karte("x", "Rechnung über 21.000 € zahlen", 15, dringend=True), karte("y", "Hahn tropft", 15)
        frisch, laeuft = r((JETZT - timedelta(hours=1)).isoformat()), r((JETZT - timedelta(days=2.1)).isoformat())
        self.assertFalse(eintrag(teuer, S.VERWALTUNG, frisch)["im_stapel"])
        self.assertTrue(eintrag(teuer, S.VERWALTUNG, laeuft)["im_stapel"])
        self.assertEqual((eintrag(hahn, S.GF, frisch)["vertretung"], eintrag(hahn, S.GF, laeuft)["vertretung"]), ("", ""))
        self.assertIn("Verwaltung hat 4 Tage nicht geantwortet",
                      [g["text"] for g in eintrag(hahn, S.GF, r((JETZT - timedelta(days=4)).isoformat()))["gruende"]])
        self.assertIn("Liegt seit 15 Tagen", [g["text"] for g in eintrag(hahn, S.VERWALTUNG, frisch)["gruende"]])  # das Alter bleibt ehrlich
        gas = karte("g", "Gasgeruch, Notdienst 900 €", 5, dringend=True)
        self.assertTrue(eintrag(gas, S.VERWALTUNG, r((JETZT - timedelta(hours=2)).isoformat(), stunden_gefahr=1))["im_stapel"])
        self.assertEqual(S.regeln({"vertretung_ab": "irgendwann"})["vertretung_ab"], "")

    def test_nie_wegwischen(self):
        self.assertFalse(eintrag(karte("x", "Kündigung bestätigen"))["wischen"])
        self.assertTrue(eintrag(karte("x", "Hahn tropft"))["wischen"])


class Chronik(unittest.TestCase):
    def test_vorgeschichte_fruehere_karten_und_thread(self):
        k = karte("x", "Angebot da", 1, vorgeschichte="25.11. Feedback an Versicherung · 30.11. keine Rückmeldung",
                  fruehere=[{"zeit": (JETZT - timedelta(days=t)).isoformat(), "titel": "Rinne läuft über"} for t in (3, 6)],
                  verlauf=[{"art": "mensch", "wer": "Alex", "text": "Rückfrage: Wann?", "zeit": JETZT.isoformat(), "rueckfrage": True}])
        c = S.chronik(k)
        self.assertEqual([(p["datum"], p["text"], p["mal"]) for p in c], [
            ("25.11.", "Feedback an Versicherung", 1), ("30.11.", "keine Rückmeldung", 1), ("", "Rinne läuft über", 2),
            ("", "Vera legt diese Karte vor", 1), ("", "Rückfrage: Wann?", 1)])


class Schnittstelle(unittest.TestCase):
    """Ganzer Weg mit nachgebautem Chat (leitstand_demo.py): Rechte, Vermerk, Doppelschutz, Zuruecklegen."""

    def setUp(self):
        self.demo = laden("leitstand_demo_t", REPO / "tests/agenten-doktor/leitstand_demo.py")
        self.api, self.chat, a, b = self.demo.start(ports=(0, 0))
        self.port = {"inhaber": a.server_port, "verwaltung": b.server_port}
        self.addCleanup(lambda: [s.shutdown() for s in (self.chat, a, b)])

    def ruf(self, wer, pfad, daten=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port[wer]}{pfad}", data=json.dumps(daten).encode() if daten is not None else None,
                                     headers={"X-Leitstand": "1", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def finde(self, wer, anfang):
        return next(k for k in self.ruf(wer, "/api/lage?frisch=1")[1]["offen"] if k["titel"].startswith(anfang))

    def test_verwaltung_antwortet_mit_vermerk_und_zweiter_kommt_zu_spaet(self):
        k = self.finde("verwaltung", "Wasserhahn")
        self.assertEqual(self.ruf("verwaltung", "/api/antwort", {"karte": k["id"], "text": "[Alex Muster, Geschäftsführung] ja"})[0], 200)
        text = self.demo.ChatAttrappe.nachrichten[-1]["msg"]
        self.assertTrue(text.startswith("@vera [Kim Beispiel, Verwaltung] [Alex"), text)  # der echte Name steht immer vorn
        code, d = self.ruf("inhaber", "/api/antwort", {"karte": k["id"], "text": "nein"})
        self.assertEqual(code, 409)
        self.assertIn("Kim Beispiel, Verwaltung", d["fehler"])
        fertig = next(x for x in self.ruf("inhaber", "/api/lage")[1]["erledigt"] if x["id"] == k["id"])
        self.assertEqual((fertig["mensch"]["wer"], fertig["mensch"]["text"]), ("Kim Beispiel, Verwaltung", "[Alex Muster, Geschäftsführung] ja"))

    def test_rueckfrage_der_verwaltung_haelt_die_karte_offen(self):
        k = self.finde("verwaltung", "Wasserhahn")
        self.ruf("verwaltung", "/api/antwort", {"karte": k["id"], "text": "Wann war der Hausmeister da", "art": "rueckfrage"})
        self.assertEqual(self.finde("inhaber", "Wasserhahn")["status"], "rueckfrage")

    def test_verwaltung_kommt_an_fremde_karten_nicht_heran(self):
        kaution, notar = self.finde("inhaber", "Kaution"), self.finde("inhaber", "Notar")
        self.assertEqual(self.ruf("verwaltung", "/api/antwort", {"karte": kaution["id"], "text": "ja"})[0], 403)
        self.assertEqual(self.ruf("verwaltung", "/api/antwort", {"karte": notar["id"], "text": "ja"})[0], 404)
        self.assertEqual(self.ruf("verwaltung", "/api/wichtig", {"schluessel": notar["wichtig_schluessel"], "wichtig": True})[0], 403)
        self.assertNotIn("Lindenhof", json.dumps(self.ruf("verwaltung", "/api/lage?ansicht=geschaeftsfuehrung")[1], ensure_ascii=False))
        self.assertEqual(self.demo.ChatAttrappe.nachrichten[-1]["_id"][0], "k")  # nichts in den Chat geschrieben

    def test_geschaeftsfuehrung_kann_die_ansicht_wechseln(self):
        d = self.ruf("inhaber", "/api/lage?ansicht=verwaltung")[1]
        self.assertEqual((d["ansicht"], len(d["ansichten"])), ("verwaltung", 2))
        self.assertNotIn("Lindenhof", json.dumps(d["offen"], ensure_ascii=False))
        self.assertEqual(self.ruf("verwaltung", "/api/lage")[1]["ansichten"], [])

    def test_zuruecklegen_gilt_nur_fuer_mich_und_haelt_die_uhr_nicht_an(self):
        k = self.finde("verwaltung", "Dachrinne")
        vorher = k["wartet_seit"]
        self.assertEqual(self.ruf("verwaltung", "/api/spaeter", {"id": k["id"], "quelle": "offen"})[0], 200)

        def s(wer):
            return next(x for x in self.ruf(wer, "/api/lage?frisch=1")[1]["stapel"] if x["id"] == k["id"])
        self.assertTrue(s("verwaltung")["spaeter"])
        self.assertFalse(s("inhaber")["spaeter"])
        self.assertEqual(self.finde("verwaltung", "Dachrinne")["wartet_seit"], vorher)
        self.ruf("verwaltung", "/api/spaeter", {"id": k["id"], "quelle": "offen", "zurueck": True})
        self.assertFalse(s("verwaltung")["spaeter"])
        self.assertEqual(self.ruf("verwaltung", "/api/spaeter", {"id": self.finde("inhaber", "Notar")["id"], "quelle": "offen"})[0], 404)

    def test_mail_freigabe_ueber_der_grenze_nur_geschaeftsfuehrung(self):
        daten = self.api.DATEN / "entwuerfe" / "e2.json"
        daten.write_text(json.dumps({"entwurf_id": "e2", "agent": "vera", "an": "x@example.org", "betreff": "Auftrag über 4.000 €", "text": "ok", "pruefsumme": "b" * 64}))
        self.ruf("inhaber", "/api/lage?frisch=1")
        wahl = {"id": "e2", "pruefsumme": "b" * 64, "entscheidung": "ja"}
        self.assertEqual(self.ruf("verwaltung", "/api/entwurf", wahl)[0], 403)
        self.assertEqual(self.ruf("inhaber", "/api/entwurf", wahl)[0], 200)

    def test_ohne_eingerichtete_rollen_bleibt_alles_wie_bisher(self):
        (self.api.DATEN / "benutzer.json").write_text(json.dumps({"benutzer": {"verwaltung": {"name": "Kim", "freigeben": True, "antworten": True}}}))
        d = self.ruf("verwaltung", "/api/lage?frisch=1")[1]
        self.assertIn("Lindenhof", json.dumps(d["offen"], ensure_ascii=False))
        self.assertEqual((d["darf_antworten"], d["darf_freigeben"], d["ansichten"]), (False, True, []))

    def test_unbekannte_rolle_bekommt_die_engere_ansicht(self):
        self.assertEqual(self.api.ansicht("fremd@example.org"), "verwaltung")
        self.assertEqual(self.api.ansicht(""), "verwaltung")
        self.assertFalse(self.api.darf_antworten("fremd@example.org"))

    def test_voller_raum_verliert_keine_alten_karten(self):
        n = self.demo.ChatAttrappe.nachrichten
        for i in range(250):
            n.append({"_id": f"v{i:03d}", "msg": "Notiz", "ts": self.demo.vor(0.001 * i), "u": {"_id": self.demo.BOT}})
        n.append({"_id": "uralt", "msg": "🟡 ENTSCHEIDUNG [V-ALT] Sehr alte Karte\nLage: x\nVorschlag: y", "ts": self.demo.vor(40), "u": {"_id": self.demo.BOT}})
        self.assertEqual(self.finde("inhaber", "Sehr alte Karte")["id"], "uralt")


if __name__ == "__main__":
    unittest.main()
