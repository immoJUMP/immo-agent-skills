"""Unit-Tests der sicherheitskritischen Logik im Server-Befehl doktor:
Rechte-Matrix, Vorschlagspruefung, Freigabeberechtigung, symlink-sichere Dateizugriffe.

Braucht PyYAML (auf dem Server vorhanden). Lauf:
  python3 -m unittest tests/agenten-doktor/test_doktor_rechte.py
  oder auf dem Server: DOKTOR_PFAD=/usr/local/bin/doktor python3 -m unittest test_doktor_rechte
"""
import importlib.machinery
import importlib.util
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

_HIER = Path(__file__).resolve()
REPO = _HIER.parents[2] if len(_HIER.parents) > 2 else _HIER.parent
PFAD = os.environ.get("DOKTOR_PFAD") or str(REPO / "skills/agenten-doktor/installer/server/bin/doktor")


def doktor_laden(basis: Path):
    os.environ["AGENTEN_BASIS"] = str(basis)
    loader = importlib.machinery.SourceFileLoader("doktor_modul", PFAD)
    spec = importlib.util.spec_from_loader("doktor_modul", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@unittest.skipUnless(HAT_YAML, "PyYAML fehlt (Test laeuft auf dem Server)")
class RechteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.d = doktor_laden(self.tmp)
        self.d.logbuch = lambda *a, **k: None  # kein Logbuch im Test
        self.d.geheim = lambda: {"GITHUB_TOKEN": "geheimer-wert-1234567890abcdef"}
        (self.d.WISSEN / "agenten" / "vera").mkdir(parents=True)
        self.vera = {"rechte": {"lesen": ["team/**", "agenten/vera/**"],
                                "vorschlagen": ["agenten/vera/wissen/**", "agenten/vera/testfragen.yaml"]},
                     "fachverantwortlich": {"github": "fachfrau", "telegram_id": "222"}}
        self.kurt = {"rechte": {"lesen": ["**"], "vorschlagen": ["agenten/**", "team/**"]}, "telegram": True}
        self.k = {"EIGENTUEMER_GITHUB": "chefin", "EIGENTUEMER_TELEGRAM_ID": "111"}

    def vorschlag(self, agent, dateien, art="wissen", extra=""):
        o = self.d.AGENT_BASIS / agent / "vorschlaege" / f"v{len(list((self.d.AGENT_BASIS / agent / 'vorschlaege').glob('*'))) if (self.d.AGENT_BASIS / agent / 'vorschlaege').exists() else 0}"
        (o / "dateien").mkdir(parents=True)
        (o / "vorschlag.yaml").write_text(
            f'titel: "t"\nart: {art}\nausloeser: "a"\nbegruendung: "b"\ntestfragen:\n  - frage: "f"\n    erwartet: "e"\n{extra}')
        for p, inhalt in dateien.items():
            z = o / "dateien" / p
            z.parent.mkdir(parents=True, exist_ok=True)
            z.write_text(inhalt)
        return o

    # --- Rechte-Matrix
    def test_glob(self):
        self.assertTrue(self.d.passt("agenten/vera/wissen/a/b.md", ["agenten/vera/wissen/**"]))
        self.assertFalse(self.d.passt("agenten/vera/regeln.md", ["agenten/vera/wissen/**"]))
        self.assertTrue(self.d.passt("agenten/kurt/agent.yaml", ["agenten/*/agent.yaml"]))
        self.assertFalse(self.d.passt("agenten/kurt/x/agent.yaml", ["agenten/*/agent.yaml"]))

    def test_freigabestufe(self):
        self.assertEqual(self.d.freigabe_noetig(["agenten/vera/wissen/x.md"]), "fach")
        self.assertEqual(self.d.freigabe_noetig(["agenten/vera/regeln.md"]), "eigentuemer")
        self.assertEqual(self.d.freigabe_noetig(["agenten/vera/wissen/x.md", "agenten/vera/skills/a/SKILL.md"]), "eigentuemer")
        self.assertEqual(self.d.freigabe_noetig(["irgendwas/neu.md"]), "eigentuemer")

    def test_berechtigung(self):
        defs = {"vera": self.vera}
        self.assertTrue(self.d.berechtigt("github:chefin", ["agenten/vera/regeln.md"], defs, self.k)[0])
        self.assertTrue(self.d.berechtigt("github:fachfrau", ["agenten/vera/wissen/a.md"], defs, self.k)[0])
        self.assertFalse(self.d.berechtigt("github:fachfrau", ["agenten/vera/regeln.md"], defs, self.k)[0])
        self.assertFalse(self.d.berechtigt("github:fremd", ["agenten/vera/wissen/a.md"], defs, self.k)[0])
        self.assertFalse(self.d.berechtigt("telegram:222", ["team/firma.md"], defs, self.k)[0])

    # --- Vorschlagspruefung
    def test_erlaubter_vorschlag(self):
        o = self.vorschlag("vera", {"agenten/vera/wissen/a.md": "neu"})
        meta, grund = self.d.vorschlag_pruefen("vera", self.vera, o)
        self.assertIsNone(grund)
        self.assertEqual(meta["_pfade"], ["agenten/vera/wissen/a.md"])

    def test_ausserhalb_der_rechte(self):
        for pfad in ("agenten/vera/regeln.md", "geschaeftsfuehrung/x.md", "agenten/kurt/wissen/a.md", "AGENTS.md"):
            o = self.vorschlag("vera", {pfad: "x"})
            self.assertIsNotNone(self.d.vorschlag_pruefen("vera", self.vera, o)[1], pfad)

    def test_unzulaessige_pfade(self):
        o = self.vorschlag("vera", {"agenten/vera/wissen/a.md": "x"}, extra='loeschen: ["agenten/vera/wissen/../regeln.md"]\n')
        self.assertIn("unzulaessiger Pfad", self.d.vorschlag_pruefen("vera", self.vera, o)[1])
        o = self.vorschlag("vera", {"agenten/vera/wissen/.git/config": "x"})
        self.assertIsNotNone(self.d.vorschlag_pruefen("vera", self.vera, o)[1])

    def test_geheimnis_im_vorschlag(self):
        o = self.vorschlag("vera", {"agenten/vera/wissen/a.md": "token ghp_abcdefghijklmnopqrstuvwxyz0123"})
        self.assertIn("Geheimnis", self.d.vorschlag_pruefen("vera", self.vera, o)[1])
        o = self.vorschlag("vera", {"agenten/vera/wissen/b.md": "Wert geheimer-wert-1234567890abcdef aus der Datei"})
        self.assertIn("Geheimnis", self.d.vorschlag_pruefen("vera", self.vera, o)[1])

    def test_symlink_im_vorschlag(self):
        o = self.vorschlag("vera", {"agenten/vera/wissen/a.md": "x"})
        ziel = self.tmp / "geheim.env"
        ziel.write_text("RC_ADMIN_PASS=abc")
        os.symlink(ziel, o / "dateien" / "agenten" / "vera" / "wissen" / "b.md")
        self.assertIn("Symlink", self.d.vorschlag_pruefen("vera", self.vera, o)[1])

    def test_agent_einstellen(self):
        basis = {"agenten/neu/agent.yaml": "slug: neu\n", "agenten/neu/rolle.md": "r", "agenten/neu/regeln.md": "r",
                 "agenten/neu/testfragen.yaml": "testfragen: []\n", "agenten/neu/aenderungen.md": "# Protokoll\n"}
        ok = dict(basis, **{"agenten/neu/rechte.yaml": 'lesen: ["team/**"]\nvorschlagen: []\n'})
        o = self.vorschlag("kurt", ok, art="agent-einstellen")
        self.assertIsNone(self.d.vorschlag_pruefen("kurt", self.kurt, o)[1])
        gf = dict(basis, **{"agenten/neu/rechte.yaml": 'lesen: ["geschaeftsfuehrung/**"]\n'})
        o = self.vorschlag("kurt", gf, art="agent-einstellen")
        self.assertIn("Geschaeftsfuehrung", self.d.vorschlag_pruefen("kurt", self.kurt, o)[1])
        fehlt = {k: v for k, v in ok.items() if not k.endswith("regeln.md")}
        o = self.vorschlag("kurt", fehlt, art="agent-einstellen")
        self.assertIn("regeln.md fehlt", self.d.vorschlag_pruefen("kurt", self.kurt, o)[1])
        falsch = dict(ok, **{"agenten/neu/agent.yaml": "slug: anders\n"})
        o = self.vorschlag("kurt", falsch, art="agent-einstellen")
        self.assertIn("slug", self.d.vorschlag_pruefen("kurt", self.kurt, o)[1])
        werkzeug = dict(ok, **{"agenten/neu/agent.yaml": "slug: neu\nwerkzeuge: [vorschlag, docker]\n"})
        o = self.vorschlag("kurt", werkzeug, art="agent-einstellen")
        self.assertIn("unbekannte Werkzeuge", self.d.vorschlag_pruefen("kurt", self.kurt, o)[1])
        platzhalter = dict(ok, **{"agenten/neu/rolle.md": "Du bist {{NAME}}"})
        o = self.vorschlag("kurt", platzhalter, art="agent-einstellen")
        self.assertIn("Platzhalter", self.d.vorschlag_pruefen("kurt", self.kurt, o)[1])

    # --- Dateizugriffe
    def test_nahaus_schreibrechte_nie_per_vorschlag(self):
        (self.d.WISSEN / "agenten" / "vera" / "rechte.yaml").write_text('lesen: ["team/**"]\nvorschlagen: []\n')
        o = self.vorschlag("kurt", {"agenten/vera/rechte.yaml":
                                    'lesen: ["team/**"]\nvorschlagen: []\nnahaus_schreiben: ["nahaus_post_*"]\n'})
        self.assertIn("nahaus_schreiben", self.d.vorschlag_pruefen("kurt", self.kurt, o)[1])
        basis = {"agenten/neu/agent.yaml": "slug: neu\n", "agenten/neu/rolle.md": "r", "agenten/neu/regeln.md": "r",
                 "agenten/neu/testfragen.yaml": "testfragen: []\n",
                 "agenten/neu/rechte.yaml": 'lesen: ["team/**"]\nnahaus_schreiben: ["units_create"]\n'}
        o = self.vorschlag("kurt", basis, art="agent-einstellen")
        self.assertIn("nahaus_schreiben", self.d.vorschlag_pruefen("kurt", self.kurt, o)[1])
        o = self.vorschlag("kurt", {"agenten/vera/rechte.yaml": 'lesen: []\nnahaus_direkt: ["units_create"]\n'})
        self.assertIn("nahaus_direkt", self.d.vorschlag_pruefen("kurt", self.kurt, o)[1])
        # Lesen und Vorschlagen bleiben per Vorschlag aenderbar, solange nahaus_schreiben gleich bleibt
        (self.d.WISSEN / "agenten" / "vera" / "rechte.yaml").write_text('lesen: []\nnahaus_schreiben: ["units_create"]\n')
        o = self.vorschlag("kurt", {"agenten/vera/rechte.yaml": 'lesen: ["team/**"]\nnahaus_schreiben: ["units_create"]\n'})
        self.assertIsNone(self.d.vorschlag_pruefen("kurt", self.kurt, o)[1])

    def test_sicher_schreiben_folgt_keinem_symlink(self):
        opfer = self.tmp / "opfer.txt"
        opfer.write_text("ORIGINAL")
        h = self.d.AGENT_BASIS / "vera" / "hermes"
        h.mkdir(parents=True)
        os.symlink(opfer, h / "config.yaml")
        self.d.sicher_schreiben(h / "config.yaml", "neu")
        self.assertEqual(opfer.read_text(), "ORIGINAL")
        self.assertFalse((h / "config.yaml").is_symlink())
        self.assertEqual((h / "config.yaml").read_text(), "neu")

    def test_sicher_schreiben_symlink_im_elternpfad(self):
        fremd = self.tmp / "fremd"
        fremd.mkdir()
        (self.d.AGENT_BASIS / "vera").mkdir(parents=True, exist_ok=True)
        os.symlink(fremd, self.d.AGENT_BASIS / "vera" / "plugins")
        with self.assertRaises(self.d.Fehler):
            self.d.sicher_schreiben(self.d.AGENT_BASIS / "vera" / "plugins" / "x.txt", "boese")
        self.assertFalse((fremd / "x.txt").exists())

    def test_sicher_lesen_verweigert_symlink_und_fifo(self):
        geheim = self.tmp / "geheim.env"
        geheim.write_text("X=1")
        fb = self.d.AGENT_BASIS / "vera" / "fallbuch"
        fb.mkdir(parents=True)
        os.symlink(geheim, fb / "leck.md")
        with self.assertRaises(self.d.Fehler):
            self.d.sicher_lesen(fb / "leck.md")
        os.mkfifo(fb / "fifo.md")
        with self.assertRaises(self.d.Fehler):
            self.d.sicher_lesen(fb / "fifo.md")

    def test_lies_env_folgt_keinem_symlink(self):
        geheim = self.tmp / "geheim.env"
        geheim.write_text("RC_ADMIN_PASS=streng-geheim")
        h = self.d.AGENT_BASIS / "vera" / "hermes"
        h.mkdir(parents=True)
        os.symlink(geheim, h / ".env")
        self.assertEqual(self.d.lies_env(h / ".env"), {})


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(HAT_YAML, "PyYAML fehlt (Test laeuft auf dem Server)")
class GoogleEinbindungTest(unittest.TestCase):
    """Google-Wache: Rechte nur aus rechte.yaml und passendem Werkzeug, Agent sieht nur seinen Schluessel."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.d = doktor_laden(self.tmp)
        self.d.logbuch = lambda *a, **k: None
        self.d.GEHEIM_DIR.mkdir(parents=True, exist_ok=True)
        self.d.GEHEIM.write_text("GMAIL_CLIENT_ID=client-1\nGMAIL_CLIENT_SECRET=cs-geheim\n"
                                 "GOOGLE_WACHE_REFRESH_TOKEN=gw-geheim-0123456789\n")

    def test_rechte_nur_mit_werkzeug(self):
        r = self.d.google_rechte
        self.assertEqual(r(["drive", "kalender"], ["drive-lesen", "kalender-lesen", "kalender-vorschlagen", "drive-schreiben"]),
                         ["drive-lesen", "kalender-lesen", "kalender-vorschlagen"])
        self.assertEqual(r(["kalender"], ["drive-lesen", "kalender-lesen"]), ["kalender-lesen"])
        self.assertEqual(r(["drive"], None), [], "ohne Eintrag in rechte.yaml nichts")
        self.assertEqual(r([], ["drive-lesen"]), [], "ohne Werkzeug nichts")
        self.assertIn("drive", self.d.BEKANNTE_WERKZEUGE)
        self.assertIn("kalender", self.d.BEKANNTE_WERKZEUGE)

    def test_env_der_wache_und_ordner_leer(self):
        defs = {"vera": {"werkzeuge": ["drive", "kalender"], "rechte": {"google": ["drive-lesen", "kalender-vorschlagen"]}},
                "kurt": {"werkzeuge": [], "rechte": {"google": []}}}
        self.assertTrue(self.d.google_konfigurieren(defs))
        env = self.d.lies_env(self.d.GEHEIM_DIR / "google.env")
        self.assertEqual(env["GOOGLE_REFRESH_TOKEN"], "gw-geheim-0123456789")
        self.assertEqual(env["GOOGLE_CLIENT_ID"], "client-1")
        self.assertEqual(env["GOOGLE_ZUGAENGE"], f"vera:{self.d.geheim()['GOOGLE_SCHLUESSEL_VERA']}")
        self.assertEqual(env["GOOGLE_RECHTE"], "vera:drive-lesen|kalender-vorschlagen")
        self.assertEqual(env["DRIVE_ORDNER"], "", "nichts vorbelegt: Drive gesperrt, bis der Eigentuemer Ordner nennt")
        self.assertEqual(oct((self.d.GEHEIM_DIR / "google.env").stat().st_mode & 0o777), "0o600")
        for ordner in ("offen", "entscheidungen", "erledigt"):
            self.assertTrue((self.d.DATEN / "leitstand" / "kalender-freigaben" / ordner).is_dir())

    def test_passthrough_nur_mit_google_rechten(self):
        k = {"MODELL_ANBIETER": "meridian"}
        ohne = self.d.hermes_config("kurt", {"werkzeuge": []}, k, {})["terminal"]["env_passthrough"]
        self.assertNotIn("GOOGLE_WACHE_TOKEN", ohne, "andere Agenten: config.yaml bleibt gleich, kein Neustart")
        mit = self.d.hermes_config("vera", {"werkzeuge": ["drive"], "rechte": {"google": ["drive-lesen"]}}, k, {})
        self.assertIn("GOOGLE_WACHE_TOKEN", mit["terminal"]["env_passthrough"])
        self.assertEqual(mit["terminal"]["env_passthrough"][-1], "TZ")

    def test_ohne_token_keine_wache(self):
        self.d.GEHEIM.write_text("GMAIL_CLIENT_ID=client-1\n")
        self.assertFalse(self.d.google_konfigurieren({"vera": {"werkzeuge": ["drive"], "rechte": {"google": ["drive-lesen"]}}}))

    def test_google_rechte_nie_per_vorschlag(self):
        t = RechteTest("test_glob")
        t.setUp()
        (t.d.WISSEN / "agenten" / "vera" / "rechte.yaml").write_text('lesen: ["team/**"]\nvorschlagen: []\n')
        o = t.vorschlag("kurt", {"agenten/vera/rechte.yaml": 'lesen: ["team/**"]\nvorschlagen: []\ngoogle: ["drive-lesen"]\n'})
        self.assertIn("Google-Rechte", t.d.vorschlag_pruefen("kurt", t.kurt, o)[1])


@unittest.skipUnless(HAT_YAML, "PyYAML fehlt (Test laeuft auf dem Server)")
class NahausEinbindungTest(unittest.TestCase):
    """Nahaus: Agent bekommt nur den Wache-Schluessel als MCP-Eintrag, die Anmeldung bleibt in nahaus.env."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.d = doktor_laden(self.tmp)
        self.d.logbuch = lambda *a, **k: None
        self.d.GEHEIM_DIR.mkdir(parents=True, exist_ok=True)
        self.d.GEHEIM.write_text("NAHAUS_CLIENT_ID=client-1\nNAHAUS_REFRESH_TOKEN=rt-geheim-0123456789\n"
                                 "MIETJUMP_AGENT_TOKEN_VERA=mj-token\n")
        self.k = {"MODELL_ANBIETER": "meridian"}

    def cfg(self, werkzeuge):
        return self.d.hermes_config("vera", {"werkzeuge": werkzeuge}, self.k, {})

    def test_mcp_eintrag_nur_mit_werkzeug_und_anmeldung(self):
        c = self.cfg(["nahaus", "mietjump"])
        self.assertEqual(c["mcp_servers"]["nahaus"]["url"], "http://nahaus:8091/mcp")
        schluessel = self.d.geheim()["NAHAUS_SCHLUESSEL_VERA"]
        self.assertGreaterEqual(len(schluessel), 24)
        self.assertEqual(c["mcp_servers"]["nahaus"]["headers"]["Authorization"], f"Bearer {schluessel}")
        self.assertIn("mietjump", c["mcp_servers"], "MietJUMP bleibt daneben erhalten")
        self.assertNotIn("rt-geheim", repr(c), "die Nahaus-Anmeldung steht nie in der Agenten-Konfiguration")
        self.assertNotIn("nahaus", self.cfg(["gmail"]).get("mcp_servers", {}))
        self.d.GEHEIM.write_text("NAHAUS_CLIENT_ID=client-1\n")
        self.assertNotIn("nahaus", self.cfg(["nahaus"]).get("mcp_servers", {}))

    def test_nahaus_env_nur_fuer_agenten_mit_werkzeug(self):
        self.assertTrue(self.d.nahaus_konfigurieren({"vera": {"werkzeuge": ["nahaus"]}, "kurt": {"werkzeuge": []}}))
        env = self.d.lies_env(self.d.GEHEIM_DIR / "nahaus.env")
        self.assertEqual(env["NAHAUS_REFRESH_TOKEN"], "rt-geheim-0123456789")
        self.assertEqual(env["NAHAUS_ZUGAENGE"], f"vera:{self.d.geheim()['NAHAUS_SCHLUESSEL_VERA']}")
        self.assertEqual(oct((self.d.GEHEIM_DIR / "nahaus.env").stat().st_mode & 0o777), "0o600")
        self.assertIn("nahaus", self.d.BEKANNTE_WERKZEUGE)

    def test_schreibrechte_gehen_an_die_wache(self):
        self.assertEqual(self.d.nahaus_muster(["units_create", "*", "", "bad name!", "nahaus_post_api_v2_tasks_*", 7]),
                         ["7", "nahaus_post_api_v2_tasks_*", "units_create"])
        self.assertEqual(self.d.nahaus_muster("units_create"), [], "nur eine Liste zaehlt")
        defs = {"vera": {"werkzeuge": ["nahaus"], "rechte": {"nahaus_schreiben": ["units_create", "properties_*"]}},
                "mila": {"werkzeuge": ["nahaus"], "rechte": {"nahaus_schreiben": []}},
                "kurt": {"werkzeuge": [], "rechte": {"nahaus_schreiben": ["units_create"]}}}
        self.assertTrue(self.d.nahaus_konfigurieren(defs))
        env = self.d.lies_env(self.d.GEHEIM_DIR / "nahaus.env")
        self.assertEqual(env["NAHAUS_SCHREIBEN"], "vera:units_create|properties_*",
                         "nur Agenten mit Werkzeug nahaus und eigener Freigabe")

    def test_stern_nur_hinter_ressourcenpfad(self):
        self.assertEqual(self.d.nahaus_muster(["properties_*", "nahaus_post_api_v2_*", "*", "a*b",
                                               "nahaus_put_api_v2_units_*"]), ["nahaus_put_api_v2_units_*"])

    def test_direkt_freigabe_admin_und_code_in_env(self):
        defs = {"vera": {"werkzeuge": ["nahaus"], "rechte": {"nahaus_schreiben": ["nahaus_post_api_v2_tasks"],
                                                             "nahaus_direkt": ["nahaus_post_api_v2_notes"]}}}
        self.assertTrue(self.d.nahaus_konfigurieren(defs))
        env = self.d.lies_env(self.d.GEHEIM_DIR / "nahaus.env")
        self.assertEqual(env["NAHAUS_DIREKT"], "vera:nahaus_post_api_v2_notes")
        self.assertEqual(env["NAHAUS_FREIGABEN"], "/freigaben")
        self.assertGreaterEqual(len(env["NAHAUS_ADMIN"]), 24)
        self.assertIn("NAHAUS_CODE", env)
        for ordner in ("offen", "entscheidungen", "erledigt"):
            self.assertTrue((self.d.DATEN / "leitstand" / "nahaus-freigaben" / ordner).is_dir())
        self.assertEqual((self.d.DATEN / "nahaus-wache").stat().st_uid, 65534)

    def test_rechte_aenderung_startet_agent_neu(self):
        a = self.d.hermes_config("vera", {"werkzeuge": ["nahaus"], "rechte": {"nahaus_schreiben": []}}, self.k, {})
        b = self.d.hermes_config("vera", {"werkzeuge": ["nahaus"], "rechte": {"nahaus_schreiben": ["x"]}}, self.k, {})
        c = self.d.hermes_config("vera", {"werkzeuge": ["nahaus"], "rechte": {"nahaus_direkt": ["x"]}}, self.k, {})
        koepfe = [x["mcp_servers"]["nahaus"]["headers"]["X-Nahaus-Rechte"] for x in (a, b, c)]
        self.assertEqual(len(set(koepfe)), 3, "jede Rechteaenderung aendert config.yaml")


@unittest.skipUnless(HAT_YAML, "PyYAML fehlt (Test laeuft auf dem Server)")
class UmbenennungTest(unittest.TestCase):
    """Nach einer Umbenennung haengt nichts mehr an festen Agentennamen."""

    def setUp(self):
        self.d = doktor_laden(Path(tempfile.mkdtemp()))
        self.d.logbuch = lambda *a, **k: None

    def test_postfach_praefix_und_ohne_entwurf(self):
        d = self.d
        d.geheim = lambda: {"GMAIL_REFRESH_TOKEN": "r"}
        d.konfig = lambda: {}
        d.postfach_schluessel = lambda s: "x" * 32
        geschrieben = {}
        d.schreibe_env = lambda pfad, werte, kopf="": geschrieben.update(werte)
        defs = {"anna": {"name": "Anna", "werkzeuge": ["gmail"], "postfach_praefix": "Alt/", "postfach_entwuerfe": False},
                "ben": {"name": "Ben", "werkzeuge": ["gmail"]},
                "chef": {"name": "Chef", "werkzeuge": []}}
        self.assertTrue(d.postfach_konfigurieren(defs))
        self.assertEqual(geschrieben["POSTFACH_AGENT_PRAEFIXE"], "anna:Alt/,ben:Ben/")
        self.assertEqual(geschrieben["POSTFACH_OHNE_ENTWURF"], "anna")

    def test_gf_name(self):
        self.assertEqual(self.d.gf_name({"x": {"name": "Kai", "telegram": True}, "y": {"name": "Mila"}}), "Kai")
        self.assertEqual(self.d.gf_name({"y": {"name": "Mila"}}), "dem Geschaeftsfuehrungs-Agenten")
