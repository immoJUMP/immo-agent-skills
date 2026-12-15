"""Leitstand: zwei Karten mit verschiedener Vorgangsnummer werden eine, wenn der Doktor einen Alias gelernt hat.

Lauf: python3 -m unittest discover -s tests/agenten-doktor
"""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
API = REPO / "skills/agenten-doktor/installer/server/leitstand/api.py"
BOT = {"_id": "bot-vera", "username": "vera", "name": "Vera"}


def karte(kid, vorgang, titel, minute):
    return {"_id": kid, "u": BOT, "msg": f"🟡 ENTSCHEIDUNG [V-{vorgang}] {titel}\nLage: x\nVorschlag: y",
            "ts": f"2026-12-14T10:{minute:02d}:00.000Z", "tcount": 0, "replies": []}


class LeitstandAliasTest(unittest.TestCase):
    def setUp(self):
        self.daten = Path(tempfile.mkdtemp())
        os.environ.update(LEITSTAND_DATEN=str(self.daten), INHABER_BENUTZER="inhaber",
                          LEITSTAND_RC_USER_ID="leitstand", LEITSTAND_RC_TOKEN="x")
        spec = importlib.util.spec_from_file_location("leitstand_api_alias", API)
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)
        (self.daten / "konfig.json").write_text(json.dumps(
            {"bots": {"vera": {"name": "Vera", "rid": "r1", "user_id": "bot-vera"}}}))
        self.nachrichten = [karte("k1", "H1-W14-Mietvertrag", "Vertrag pruefen", 1),
                            karte("k2", "Haus1-W14-Vertrag", "Anlage zum Vertrag", 5),
                            karte("k3", "H2-Heizung", "Heizung", 7)]
        self.api.rc = lambda methode, pfad, daten=None: {"messages": list(reversed(self.nachrichten))} \
            if pfad.startswith("groups.history") else {"messages": []}

    def test_ohne_alias_zwei_karten(self):
        lage = self.api.lage_bauen()
        self.assertEqual((len(lage["offen"]), lage["doppelt_zusammengefasst"]), (3, 0))

    def test_alias_fasst_zusammen(self):
        (self.daten / "vorgang-alias.json").write_text(json.dumps({"alias": {"haus1-w14-vertrag": "H1-W14-Mietvertrag"}}))
        lage = self.api.lage_bauen()
        self.assertEqual((len(lage["offen"]), lage["doppelt_zusammengefasst"]), (2, 1))
        haupt = next(k for k in lage["offen"] if k["id"] == "k2")  # neueste Karte fuehrt
        self.assertEqual([f["id"] for f in haupt["fruehere"]], ["k1"])

    def test_kette_und_kreis(self):
        alias = {"a": "B", "b": "C"}
        self.assertEqual(self.api.vorgang_kanonisch("A", alias), "c")
        kreis = {"x": "Y", "y": "X"}  # Kreis: beide Glieder landen auf demselben Schluessel
        self.assertEqual(self.api.vorgang_kanonisch("x", kreis), self.api.vorgang_kanonisch("Y", kreis))
        (self.daten / "vorgang-alias.json").write_text("kaputt")
        self.assertEqual(self.api.vorgang_alias(), {})

    def test_von_hand_zusammengefuehrt_gewinnt(self):
        # Der Doktor schreibt vorgang-alias.json bei jedem Lauf neu, die Handdatei bleibt und gewinnt.
        (self.daten / "vorgang-alias.json").write_text(json.dumps({"alias": {"haus1-w14-vertrag": "H2-Heizung"}}))
        (self.daten / "vorgang-zusammen.json").write_text(json.dumps({"alias": {"haus1-w14-vertrag": "H1-W14-Mietvertrag"}}))
        lage = self.api.lage_bauen()
        self.assertEqual((len(lage["offen"]), lage["doppelt_zusammengefasst"]), (2, 1))
        self.assertEqual(sorted(k["id"] for k in lage["offen"]), ["k2", "k3"])


class HausZuordnungTest(unittest.TestCase):
    def setUp(self):
        self.daten = Path(tempfile.mkdtemp())
        os.environ.update(LEITSTAND_DATEN=str(self.daten), INHABER_BENUTZER="inhaber")
        spec = importlib.util.spec_from_file_location("leitstand_api_haus", API)
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)
        (self.daten / "objekte.json").write_text(json.dumps({"objekte": [
            {"name": "Musterweg 1 (H1)", "kennungen": ["H1", "MW1"], "strassen": ["Musterweg 1"]},
            {"name": "Musterweg 11 (H11)", "kennungen": ["H11"], "strassen": ["Musterweg 11"]},
            {"name": "Beispielstraße 4", "kennungen": ["BS4"], "strassen": ["Beispielstraße 4"]}]}))
        self.objekte = self.api.objekte_lesen()

    def haus(self, vorgang, titel="", lage=""):
        return self.api.objekt_finden({"vorgang": vorgang, "titel": titel, "lage": lage}, self.objekte)

    def test_kennung_am_anfang(self):
        self.assertEqual(self.haus("H1-W4-Zaehler"), "Musterweg 1 (H1)")
        self.assertEqual(self.haus("H11W16-Mailadresse"), "Musterweg 11 (H11)")  # H1 trifft H11 nicht
        self.assertEqual(self.haus("mw1-Reinigung"), "Musterweg 1 (H1)")
        self.assertEqual(self.haus("BS4-NK2025"), "Beispielstraße 4")

    def test_unbekanntes_hauskuerzel_eigenes_haus(self):
        self.assertEqual(self.haus("H9-Heizung"), "H9")

    def test_strasse_im_titel_nur_eindeutig(self):
        self.assertEqual(self.haus("141", "Heizung Beispielstr. 4, 1. OG"), "Beispielstraße 4")
        self.assertEqual(self.haus("152", "Rohr Musterweg 11"), "Musterweg 11 (H11)")  # Musterweg 1 trifft nicht
        self.assertEqual(self.haus("Gaswechsel", "Zaehler Musterweg 1 und Beispielstraße 4"), "")
        self.assertEqual(self.haus("Amazon-Passkey", "Neuer Passkey"), "")

    def test_ohne_datei_nur_hauskuerzel(self):
        (self.daten / "objekte.json").write_text("kaputt")
        self.assertEqual(self.api.objekte_lesen(), [])
        self.assertEqual(self.api.objekt_finden({"vorgang": "H3-Wasser"}, []), "H3")


if __name__ == "__main__":
    unittest.main()
