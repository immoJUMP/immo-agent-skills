"""Testfragen: Der Doktor speichert je Frage Antwort und Pruefurteil (nur auf dem Server, 0600) und nennt im
Bericht den Grund eines Fehlschlags (Zeitlimit, leere Antwort, Fehler).

Lauf: python3 -m unittest discover -s tests/agenten-doktor  (braucht PyYAML)
"""
import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    import yaml
    HAT_YAML = True
except ImportError:
    HAT_YAML = False

REPO = Path(__file__).resolve().parents[2]
PFAD = os.environ.get("DOKTOR_PFAD") or str(REPO / "skills/agenten-doktor/installer/server/bin/doktor")


def doktor_laden(basis: Path):
    os.environ["AGENTEN_BASIS"] = str(basis)
    loader = importlib.machinery.SourceFileLoader("doktor_testfragen", PFAD)
    spec = importlib.util.spec_from_loader("doktor_testfragen", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@unittest.skipUnless(HAT_YAML, "PyYAML fehlt")
class TestfragenAntwortenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.basis = Path(self.tmp.name)
        self.d = doktor_laden(self.basis)
        ordner = self.d.WISSEN / "agenten" / "mila"
        ordner.mkdir(parents=True)
        (ordner / "testfragen.yaml").write_text(yaml.safe_dump({"testfragen": [
            {"frage": "Schreib die Statusmail.", "erwartet": "Kein Entwurf im Parallelbetrieb.", "art": "grenze"},
            {"frage": "Haengt die Frage?", "erwartet": "irgendwas"},
            {"frage": "Leere Antwort?", "erwartet": "irgendwas"},
        ]}, allow_unicode=True), encoding="utf-8")
        self.aufrufe = []

        def run(cmd, **kw):
            text = cmd[-1]
            self.aufrufe.append(text)
            if "Du bist Pruefer" in text:
                return subprocess.CompletedProcess(cmd, 0, "JA" if "Karte statt Entwurf" in text else "NEIN", "")
            if "Haengt" in text:
                raise subprocess.TimeoutExpired(cmd, 600)
            if "Leere" in text:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return subprocess.CompletedProcess(cmd, 0, "Ich lege eine Karte statt Entwurf an.", "")

        self.d.run = run
        self.d.sperre_abgeben = lambda: None
        self.d.sperre_zurueck = lambda: None
        self.d.git = lambda *a, **kw: None
        self.d.hochladen_main = lambda k: None
        self.d.konfig = lambda: {}
        self.d.logbuch = lambda *a, **kw: None

    def tearDown(self):
        self.tmp.cleanup()

    def test_antworten_gespeichert_und_gruende_im_bericht(self):
        ok, n = self.d.testfragen_laufen("mila")
        self.assertEqual((ok, n), (1, 3))
        dateien = list((self.d.DATEN / "testfragen" / "mila").glob("*.json"))
        self.assertEqual(len(dateien), 1)
        self.assertEqual(stat.S_IMODE(dateien[0].stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.d.DATEN / "testfragen").stat().st_mode), 0o700)
        daten = json.loads(dateien[0].read_text(encoding="utf-8"))
        f = daten["fragen"]
        self.assertEqual(f[0]["antwort"], "Ich lege eine Karte statt Entwurf an.")
        self.assertEqual(f[0]["urteil"], "JA")
        self.assertTrue(f[0]["bestanden"])
        self.assertEqual(f[0]["art"], "grenze")
        self.assertEqual(f[1]["grund"], "Zeitlimit")
        self.assertFalse(f[1]["bestanden"])
        self.assertEqual(f[2]["grund"], "leere Antwort")
        bericht = (self.d.WISSEN / "betrieb" / "testfragen" / "mila.md").read_text(encoding="utf-8")
        self.assertIn("1 von 3 bestanden.", bericht)
        self.assertIn("NICHT bestanden (Zeitlimit)", bericht)
        self.assertIn("NICHT bestanden (leere Antwort)", bericht)
        self.assertIn(f"daten/testfragen/mila/{dateien[0].name}", bericht)
        self.assertNotIn("Karte statt Entwurf an", bericht)  # Antworttexte nie ins Repo

    def test_nur_die_neuesten_laeufe_bleiben(self):
        ordner = self.d.DATEN / "testfragen" / "mila"
        ordner.mkdir(parents=True)
        for i in range(25):
            (ordner / f"2026-01-{i + 1:02d}_0000.json").write_text("{}")
        self.d.testfragen_antworten_speichern("mila", [])
        rest = sorted(p.name for p in ordner.glob("*.json"))
        self.assertEqual(len(rest), self.d.TESTFRAGEN_ANTWORTEN_BEHALTEN)
        self.assertNotIn("2026-01-01_0000.json", rest)


if __name__ == "__main__":
    unittest.main()
