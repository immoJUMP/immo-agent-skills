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


if __name__ == "__main__":
    unittest.main()
