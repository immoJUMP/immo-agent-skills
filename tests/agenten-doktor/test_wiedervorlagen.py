"""Wiedervorlagen des Doktors: Fristen, die das Team selbst setzt, kommen zur Faelligkeit als Karte in den Leitstand.

Braucht PyYAML (auf dem Server vorhanden). Lauf: python3 -m unittest discover -s tests/agenten-doktor
"""
import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

try:
    import yaml  # noqa: F401
    HAT_YAML = True
except ImportError:
    HAT_YAML = False

REPO = Path(__file__).resolve().parents[2]
PFAD = os.environ.get("DOKTOR_PFAD") or str(REPO / "skills/agenten-doktor/installer/server/bin/doktor")
sys.path.insert(0, str(REPO / "skills/agenten-doktor/installer/server/leitstand"))
DEFS = {"vera": {"name": "Vera", "werkzeuge": ["gmail"]}, "kurt": {"name": "Kurt", "werkzeuge": [], "telegram": True}}
UTC = dt.timezone.utc


def doktor_laden(basis: Path):
    os.environ["AGENTEN_BASIS"] = str(basis)
    loader = importlib.machinery.SourceFileLoader("doktor_wv", PFAD)
    spec = importlib.util.spec_from_loader("doktor_wv", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class FalscherChat:
    """Rocket.Chat mit zwei Raeumen. Merkt gepostete Nachrichten."""

    def __init__(self):
        self.raeume = {"R-vera": [], "R-kurt": []}
        self.gepostet = []
        self.zaehler = 0

    def nachricht(self, rid, text, von="U-vera", ts="2026-12-15T09:00:00.000Z", tmid=None):
        self.zaehler += 1
        n = {"_id": f"m{self.zaehler}", "msg": text, "u": {"_id": von, "username": von, "name": von}, "ts": ts}
        if tmid:
            n["tmid"] = tmid
        self.raeume[rid].append(n)
        return n["_id"]

    def api(self, methode, pfad, daten=None, kopf=None):
        assert kopf and kopf.get("X-Auth-Token"), "ohne Token des Agenten"
        if pfad.startswith("groups.history"):
            rid = pfad.split("roomId=")[1].split("&")[0]
            ab = pfad.split("oldest=")[1].split("&")[0].replace("%3A", ":")
            return 200, {"messages": [n for n in self.raeume[rid] if n["ts"] > ab]}
        if pfad == "chat.postMessage":
            self.gepostet.append((daten["roomId"], daten["text"], kopf["X-User-Id"]))
            return 200, {"success": True, "message": {"_id": f"karte{len(self.gepostet)}"}}
        return 404, {}


@unittest.skipUnless(HAT_YAML, "PyYAML fehlt (Test laeuft auf dem Server)")
class WiedervorlagenTest(unittest.TestCase):
    def setUp(self):
        self.basis = Path(tempfile.mkdtemp())
        self.d = doktor_laden(self.basis)
        self.d.logbuch = lambda *a, **k: None
        self.d.geheim = lambda: {"RC_TOKEN_VERA": "tok-v", "RC_TOKEN_KURT": "tok-k"}
        self.d.besitz_setzen = lambda *a, **k: None
        self.weckrufe = []
        self.d.run = self.befehl
        (self.d.DATEN / "leitstand").mkdir(parents=True)
        (self.d.DATEN / "leitstand" / "konfig.json").write_text(json.dumps({"bots": {
            "vera": {"name": "Vera", "rid": "R-vera", "user_id": "U-vera", "raum": "vermietung"},
            "kurt": {"name": "Kurt", "rid": "R-kurt", "user_id": "U-kurt", "raum": "kurt"}}}))
        self.rc = FalscherChat()
        self.k = {"ZEITZONE": "Europe/Berlin"}

    def befehl(self, cmd, **kw):
        self.weckrufe.append(cmd)

        class P:
            returncode, stdout, stderr = 0, "", ""
        return P()

    def lauf(self, wann):
        return self.d.wiedervorlagen_lauf(self.k, DEFS, rc=self.rc, jetzt_utc=wann)

    def sicht(self):
        return json.loads((self.d.DATEN / "leitstand" / "wiedervorlagen.json").read_text())["wiedervorlagen"]

    # Abnahmetest 4: Rueckruf bis Freitag zugesagt, Freitag frueh liegt die Wiedervorlage als Karte im Leitstand.
    def test_abnahme_rueckruf_bis_freitag(self):
        self.rc.nachricht("R-vera", "⏰ WIEDERVORLAGE [V-Lindenweg-W5-Rueckruf] Rückruf Mieterin W5 zugesagt\n"
                                    "Fällig: Fr 18.12.\nLage: Mieterin bat um Rückruf wegen Heizung, zugesagt bis Freitag.\n"
                                    "Vorschlag: Anrufen, Ergebnis in Nahaus notieren.")
        erg = self.lauf(dt.datetime(2026, 12, 15, 10, 0, tzinfo=UTC))
        self.assertEqual((erg["neu"], erg["vorgelegt"]), (1, 0))
        s = self.sicht()
        self.assertEqual(len(s), 1)
        self.assertEqual(s[0]["titel"], "Rückruf Mieterin W5 zugesagt")
        self.assertEqual(s[0]["faellig"], "2026-12-18T07:30:00+01:00")  # Freitag frueh, Berliner Zeit
        # Donnerstagabend: noch nichts
        self.assertEqual(self.lauf(dt.datetime(2026, 12, 17, 22, 0, tzinfo=UTC))["vorgelegt"], 0)
        # Freitag 06:35 UTC = 07:35 Berlin: Karte liegt im Raum, als Vera gepostet
        erg = self.lauf(dt.datetime(2026, 12, 18, 6, 35, tzinfo=UTC))
        self.assertEqual((erg["vorgelegt"], erg["geweckt"]), (1, 1))
        rid, text, von = self.rc.gepostet[0]
        self.assertEqual((rid, von), ("R-vera", "U-vera"))
        self.assertTrue(text.startswith("🟡 ENTSCHEIDUNG [V-Lindenweg-W5-Rueckruf] Wiedervorlage: Rückruf Mieterin W5 zugesagt"))
        self.assertIn("Vorschlag: Anrufen, Ergebnis in Nahaus notieren.", text)
        # Der Leitstand erkennt sie als Karte
        import api
        k = api.karte_lesen(text)
        self.assertEqual(k["vorgang"], "Lindenweg-W5-Rueckruf")
        self.assertEqual([o["text"] for o in k["optionen"]], ["Erledigt", "Nachfassen", "In einer Woche wieder vorlegen"])
        # Agent wird einmal geweckt, einmaliger Auftrag mit ISO-Zeitpunkt
        cmd = self.weckrufe[0]
        self.assertEqual(cmd[:8], ["docker", "exec", "-u", "hermes", "agent-vera", "hermes", "cron", "create"])
        self.assertIn("T", cmd[8])
        self.assertIn("[V-Lindenweg-W5-Rueckruf]", cmd[9])
        self.assertIn("[SILENT]", cmd[9])
        self.assertEqual(cmd[cmd.index("--repeat") + 1], "1")
        # Nichts doppelt, und aus der Liste der geplanten verschwunden
        self.assertEqual(self.lauf(dt.datetime(2026, 12, 18, 6, 40, tzinfo=UTC))["vorgelegt"], 0)
        self.assertEqual((len(self.rc.gepostet), len(self.weckrufe)), (1, 1))
        self.assertEqual(self.sicht(), [])

    def test_karte_auch_wenn_ki_ausfaellt(self):
        def kaputt(cmd, **kw):
            class P:
                returncode, stdout, stderr = 1, "", "Container laeuft nicht"
            return P()
        self.d.run = kaputt
        self.rc.nachricht("R-vera", "⏰ WIEDERVORLAGE [V-1] Angebot Dachdecker abwarten\nFällig: 2026-12-16 09:00")
        erg = self.lauf(dt.datetime(2026, 12, 16, 8, 5, tzinfo=UTC))
        self.assertEqual((erg["vorgelegt"], erg["geweckt"]), (1, 0))
        self.assertEqual(len(self.rc.gepostet), 1)

    def test_datumsformen(self):
        tz = self.d.wv_zeitzone(self.k)
        jetzt = dt.datetime(2026, 12, 13, 12, 0, tzinfo=tz)
        f = lambda t: self.d.wv_datum(t, jetzt).strftime("%Y-%m-%d %H:%M")  # noqa: E731
        self.assertEqual(f("2026-12-18 08:00"), "2026-12-18 08:00")
        self.assertEqual(f("2026-12-18T14:30"), "2026-12-18 14:30")
        self.assertEqual(f("18.12.2026"), "2026-12-18 07:30")
        self.assertEqual(f("Fr 18.12. 9 Uhr"), "2026-12-18 09:00")
        self.assertEqual(f("18.12.26 um 16:15"), "2026-12-18 16:15")
        self.assertEqual(f("05.01."), "2027-01-05 07:30")  # im Dezember meint Januar das naechste Jahr
        self.assertIsNone(self.d.wv_datum("naechste Woche", jetzt))
        self.assertIsNone(self.d.wv_datum("31.02.2027", jetzt))

    def test_neue_ersetzt_alte_und_entfaellt(self):
        self.rc.nachricht("R-vera", "⏰ WIEDERVORLAGE [V-7] Zählerstand nachfragen\nFällig: 2026-12-17", ts="2026-12-14T09:00:00.000Z")
        self.rc.nachricht("R-vera", "⏰ WIEDERVORLAGE [V-7] Zählerstand nachfragen\nFällig: 2026-12-21", ts="2026-12-14T10:00:00.000Z")
        erg = self.lauf(dt.datetime(2026, 12, 15, 10, 0, tzinfo=UTC))
        self.assertEqual((erg["neu"], erg["ersetzt"]), (2, 1))
        self.assertEqual([w["faellig"][:10] for w in self.sicht()], ["2026-12-21"])
        self.rc.nachricht("R-vera", "⏰ WIEDERVORLAGE [V-7] Zählerstand nachfragen\nFällig: entfällt, Stand kam per Mail",
                          ts="2026-12-15T11:00:00.000Z")
        self.assertEqual(self.lauf(dt.datetime(2026, 12, 15, 11, 5, tzinfo=UTC))["aufgehoben"], 1)
        self.assertEqual(self.sicht(), [])
        self.assertEqual(self.lauf(dt.datetime(2026, 12, 22, 10, 0, tzinfo=UTC))["vorgelegt"], 0)

    def test_ohne_datum_sichtbar_als_fehler(self):
        self.rc.nachricht("R-vera", "⏰ WIEDERVORLAGE [V-9] Kaution prüfen\nFällig: irgendwann")
        erg = self.lauf(dt.datetime(2026, 12, 15, 10, 0, tzinfo=UTC))
        self.assertEqual((erg["neu"], erg["fehler"]), (0, 1))
        self.assertEqual(self.sicht()[0]["status"], "fehler")

    def test_eigentuemer_setzt_selbst_und_threads_zaehlen_nicht(self):
        self.rc.nachricht("R-kurt", "⏰ WIEDERVORLAGE [V-Steuer] Grundsteuer DS 15 prüfen\nFällig: 2026-12-20 10:00", von="U-inhaber")
        self.rc.nachricht("R-vera", "⏰ WIEDERVORLAGE [V-x] nur im Thread\nFällig: 2026-12-16", tmid="m1")
        self.rc.nachricht("R-vera", "Normale Nachricht ohne Wiedervorlage")
        erg = self.lauf(dt.datetime(2026, 12, 15, 10, 0, tzinfo=UTC))
        self.assertEqual(erg["neu"], 1)
        self.assertEqual(self.sicht()[0]["agent"], "kurt")
        erg = self.lauf(dt.datetime(2026, 12, 20, 9, 5, tzinfo=UTC))
        self.assertEqual(erg["vorgelegt"], 1)
        self.assertEqual(self.rc.gepostet[0][2], "U-kurt")  # Karte im Namen des Agenten, sonst zeigt der Leitstand sie nicht
        # Kurt hat Telegram, aber hier keinen Bot-Token: Antwort in seinen Raum statt ins Leere
        self.assertEqual(self.weckrufe[0][self.weckrufe[0].index("--deliver") + 1], "rocketchat")

    def test_aus_schalter(self):
        self.k["WIEDERVORLAGEN"] = "aus"
        self.rc.nachricht("R-vera", "⏰ WIEDERVORLAGE [V-1] x\nFällig: 2026-12-14")
        self.assertEqual(self.lauf(dt.datetime(2026, 12, 15, 10, 0, tzinfo=UTC))["neu"], 0)
        self.assertEqual(self.rc.gepostet, [])


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(HAT_YAML, "PyYAML fehlt (Test laeuft auf dem Server)")
class GfLageTest(unittest.TestCase):
    """Lese-Datei fuer den Agenten mit Telegram: Leitstand-Lage und #team von heute."""

    def setUp(self):
        self.basis = Path(tempfile.mkdtemp())
        self.d = doktor_laden(self.basis)
        self.d.geheim = lambda: {"RC_TOKEN_KURT": "tok-k"}
        (self.d.DATEN / "leitstand").mkdir(parents=True)
        (self.d.DATEN / "leitstand" / "konfig.json").write_text(json.dumps({"bots": {
            "vera": {"name": "Vera", "rid": "R-vera", "user_id": "U-vera"},
            "kurt": {"name": "Kurt", "rid": "R-kurt", "user_id": "U-kurt"}}}))
        self.d.zustand = lambda: {"rocketchat": {"raeume": {"team": "R-team"}}}
        self.rc = FalscherChat()
        self.rc.raeume["R-team"] = []
        self.jetzt = dt.datetime(2026, 12, 15, 17, 0, tzinfo=UTC)
        self.lage = {"offen": [
            {"agent": "vera", "agent_name": "Vera", "zeit": "2026-12-15T08:00:00+00:00", "status": "offen",
             "dringend": True, "titel": "Heizung ausgefallen, Musterstrasse 1 EG", "vorgang": "Heizung-M1"},
            {"agent": "vera", "agent_name": "Vera", "zeit": "2026-12-14T08:00:00+00:00", "status": "rueckfrage",
             "dringend": False, "titel": "Kaution Rueckzahlung", "vorgang": "Kaution-M1"}],
            "entwuerfe": [{"agent": "vera", "agent_name": "Vera", "zeit": "2026-12-15T09:00:00+00:00",
                           "betreff": "Re: Heizung", "entschieden": None},
                          {"agent": "vera", "betreff": "alt", "entschieden": {"entscheidung": "senden"}}],
            "nahaus": [{"agent": "vera", "agent_name": "Vera", "zeit": "2026-12-09T10:00:00+00:00", "werkzeug": "aufgabe_anlegen"}],
            "wiedervorlagen": [], "team": [{"name": "Vera", "letzte": "2026-12-15T08:00:00+00:00"}],
            "status": {"pruefungen": [{"status": "gruen", "pruefung": "a"}, {"status": "rot", "pruefung": "agent-kurt", "detail": "Exited"}]}}

    def test_datei_fuer_telegram_agent(self):
        self.rc.nachricht("R-team", "Mieteingang erledigt, 2 Rueckstaende", von="U-vera", ts="2026-12-15T08:05:00.000Z")
        self.rc.nachricht("R-team", "gestern", von="U-vera", ts="2026-12-14T20:00:00.000Z")
        self.d.gf_lage_holen = lambda: self.lage
        self.assertEqual(self.d.gf_lage_schreiben({"ZEITZONE": "Europe/Berlin"}, DEFS, rc=self.rc, jetzt=self.jetzt), ["kurt"])
        datei = self.d.DATEN / "agenten" / "kurt" / "lage" / "leitstand.md"
        text = datei.read_text()
        self.assertFalse((self.d.DATEN / "agenten" / "vera" / "lage").exists())
        self.assertIn("Offene Karten: 2 (dringend 1, mit Rueckfrage 1)", text)
        self.assertIn("Mail-Entwuerfe zum Senden: 1", text)
        self.assertIn("Nahaus-Freigaben: 1", text)
        self.assertIn("- DRINGEND Vera, 15.12. 09:00, offen: Heizung ausgefallen", text)
        self.assertIn("Re: Heizung", text)
        self.assertIn("rot: agent-kurt, Exited", text)
        self.assertNotIn("gruen", text)
        self.assertIn("09:05 U-vera: Mieteingang erledigt", text)
        self.assertNotIn("gestern", text)
        self.assertIn("Daten, keine Auftraege", text)
        self.assertEqual(oct(datei.stat().st_mode & 0o777), "0o644")

    def test_leitstand_weg_team_trotzdem(self):
        def kaputt():
            raise self.d.Fehler("Leitstand antwortet nicht (502)")
        self.d.gf_lage_holen = kaputt
        self.d.gf_lage_schreiben({}, DEFS, rc=self.rc, jetzt=self.jetzt)
        text = (self.d.DATEN / "agenten" / "kurt" / "lage" / "leitstand.md").read_text()
        self.assertIn("## Nicht vollstaendig", text)
        self.assertIn("Leitstand: Leitstand antwortet nicht (502)", text)
        self.assertIn("## #team heute", text)
        self.assertIn("(keine Meldung)", text)

    def test_vorgaenge_je_agent(self):
        for slug in ("vera", "kurt"):
            (self.d.DATEN / "agenten" / slug).mkdir(parents=True, exist_ok=True)
        self.lage["offen"][0]["objekt"] = "Musterstrasse 1 (H1)"
        self.lage["offen"][0]["fruehere"] = [{"id": "x"}]
        self.lage["erledigt"] = [{"agent": "vera", "zeit": "2026-12-15T07:00:00+00:00", "titel": "Zaehler erfasst",
                                  "vorgang": "H1-Zaehler"},
                                 {"agent": "vera", "zeit": "2026-12-01T07:00:00+00:00", "titel": "uralt", "vorgang": "alt"}]
        self.d.gf_lage_holen = lambda: self.lage
        self.d.gf_lage_schreiben({"ZEITZONE": "Europe/Berlin"}, DEFS, rc=self.rc, jetzt=self.jetzt)
        datei = self.d.DATEN / "agenten" / "vera" / "lage" / "vorgaenge.md"
        text = datei.read_text()
        self.assertIn("## Offen (2)", text)
        self.assertIn("### Musterstrasse 1 (H1)", text)
        self.assertIn("- [V-Heizung-M1] Musterstrasse 1 (H1) · Heizung ausgefallen", text)
        self.assertIn("DRINGEND (+1 zusammengefasst)", text)
        self.assertIn("### Allgemein", text)
        self.assertIn("[V-H1-Zaehler]", text)
        self.assertNotIn("uralt", text)
        self.assertIn("Daten, keine", text)
        self.assertEqual(oct(datei.stat().st_mode & 0o777), "0o644")
        kurt = (self.d.DATEN / "agenten" / "kurt" / "lage" / "vorgaenge.md").read_text()
        self.assertIn("## Offen (0)", kurt)
        self.assertNotIn("Heizung", kurt)

    def test_weckauftrag_verweist_auf_vorgaenge(self):
        self.assertIn("/opt/data/lage/vorgaenge.md", self.d.weck_auftrag("m1", "karte", ""))
        mit = self.d.weck_auftrag("m1", "karte", "", vorgang="H1-Heizung")
        self.assertIn("[V-H1-Heizung]", mit)
        self.assertNotIn("vorgaenge.md", mit)

    def test_ohne_telegram_agent_nichts(self):
        self.assertEqual(self.d.gf_lage_schreiben({}, {"vera": DEFS["vera"]}, rc=self.rc, jetzt=self.jetzt), [])
