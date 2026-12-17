"""Team-Profile fuer den Leitstand: Doktor baut team.json aus dem Wissens-Repo, der Leitstand liefert sie nur lesend aus.
Dazu die App-Dateien (Manifest, Symbole), die ohne Anmeldung abrufbar sein muessen.

Lauf: python3 -m unittest discover -s tests/agenten-doktor  (Doktor-Teil braucht PyYAML, laeuft auf dem Server)
"""
import importlib.machinery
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

try:
    import yaml  # noqa: F401
    HAT_YAML = True
except ImportError:
    HAT_YAML = False

REPO = Path(__file__).resolve().parents[2]
PFAD = os.environ.get("DOKTOR_PFAD") or str(REPO / "skills/agenten-doktor/installer/server/bin/doktor")
API = REPO / "skills/agenten-doktor/installer/server/leitstand/api.py"
CADDY = REPO / "skills/agenten-doktor/installer/server/caddy"

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle cx="5" cy="5" r="4"/></svg>'


def doktor_laden(basis: Path):
    os.environ["AGENTEN_BASIS"] = str(basis)
    loader = importlib.machinery.SourceFileLoader("doktor_team", PFAD)
    spec = importlib.util.spec_from_loader("doktor_team", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@unittest.skipUnless(HAT_YAML, "PyYAML fehlt (Test laeuft auf dem Server)")
class TeamProfileTest(unittest.TestCase):
    def setUp(self):
        self.d = doktor_laden(Path(tempfile.mkdtemp()))
        w = self.d.WISSEN
        a = w / "agenten" / "anna"
        (a / "skills" / "post-sortieren").mkdir(parents=True)
        (a / "rolle.md").write_text("# Anna, Mieterservice\n\nDu bist Anna und\nbeantwortest Mieteranfragen.\n\n## Arbeitsweise\nx\n")
        (a / "rechte.yaml").write_text('lesen: ["team/**", "agenten/anna/**"]\nvorschlagen: ["agenten/anna/wissen/**"]\n'
                                       'nahaus_schreiben: [nahaus_post_api_v2_tasks]\ngoogle: [kalender-vorschlagen]\n')
        (a / "skills" / "post-sortieren" / "SKILL.md").write_text(
            "---\nname: post-sortieren\ndescription: Sortiert die Post nach Dringlichkeit. Zweiter Satz.\n---\n")
        s = w / "team" / "steckbriefe"
        (s / "bilder").mkdir(parents=True)
        (s / "anna.yaml").write_text("nachname: Muster\nprinzipien: [\"Erst lesen, dann handeln\"]\n")
        (s / "bilder" / "anna.svg").write_text(SVG)
        (a / "skills" / "lang-pruefen").mkdir()
        (a / "skills" / "lang-pruefen" / "SKILL.md").write_text("---\ndescription: " + "Wort " * 60 + "\n---\n")
        (s / "otto.yaml").write_text("nr: 1\nname: Otto\nrolle: Controlling\nwo_text: Claude, täglich 08:40\n"
                                     "identitaet: >-\n  Otto prüft\n  Zahlen.\nskills: [Monatsbericht]\n"
                                     "rechte: {liest: [Konten], darf_selbst: [Bericht senden]}\n")
        (s / "bilder" / "otto.svg").write_text('<svg><script>alert(1)</script></svg>')
        (s / "kaputt.yaml").write_text("name: [")
        (s / "Boese..yaml").write_text("name: X\nrolle: Y\n")
        self.defs = {"anna": {"name": "Anna", "rolle": "Mieterservice", "werkzeuge": ["gmail", "nahaus", "fallbuch"],
                              "rocketchat": {"raum": "verwaltung", "weitere_raeume": ["team"]}}}

    def test_profile_aus_repo_und_steckbrief(self):
        liste = self.d.team_profile(self.defs)
        self.assertEqual([x["slug"] for x in liste], ["otto", "anna"])  # nr vor alphabetisch
        p = {x["slug"]: x for x in liste}
        self.assertEqual(set(p), {"anna", "otto"})  # kaputter und ungueltiger Steckbrief fehlen nur
        anna = p["anna"]
        self.assertEqual((anna["wo"], anna["nachname"], anna["rolle"]), ("server", "Muster", "Mieterservice"))
        self.assertEqual(anna["identitaet"], "Du bist Anna und beantwortest Mieteranfragen.")
        self.assertEqual(anna["skills"][1], {"name": "Post sortieren", "text": "Sortiert die Post nach Dringlichkeit."})
        self.assertEqual(anna["skills"][0]["name"], "Lang prüfen")
        self.assertTrue(anna["skills"][0]["text"].endswith("Wort …"))
        self.assertLessEqual(len(anna["skills"][0]["text"]), 152)
        self.assertIn("#verwaltung", anna["wo_text"])
        self.assertIn("Aufgaben in Nahaus anlegen oder ändern", anna["rechte"]["nach_freigabe"])
        self.assertIn("Termine im Kalender eintragen", anna["rechte"]["nach_freigabe"])
        self.assertEqual(anna["rechte"]["liest"], ["Team-Wissen und Objekte", "eigene Definition"])
        self.assertEqual(anna["prinzipien"], ["Erst lesen, dann handeln"])
        otto = p["otto"]
        self.assertEqual((otto["wo"], otto["identitaet"]), ("claude", "Otto prüft Zahlen."))
        self.assertEqual(otto["rechte"]["darf_selbst"], ["Bericht senden"])

    def test_schreiben_filtert_unsichere_bilder(self):
        self.assertEqual(self.d.team_profile_schreiben(self.defs), 2)
        ziel = self.d.DATEN / "leitstand"
        p = {x["slug"]: x for x in json.loads((ziel / "team.json").read_text())["agenten"]}
        self.assertEqual(p["anna"]["bild"], "/team/anna.svg")
        self.assertEqual(p["otto"]["bild"], "")
        self.assertTrue((ziel / "team" / "anna.svg").is_file())
        self.assertFalse((ziel / "team" / "otto.svg").exists())

    def test_foto_vor_zeichnung_und_falsches_foto(self):
        s = self.d.WISSEN / "team" / "steckbriefe" / "bilder"
        (s / "anna.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"x" * 100)
        (s / "otto.jpg").write_bytes(b"<svg><script>alert(1)</script></svg>")  # Endung luegt
        self.d.team_profile_schreiben(self.defs)
        ziel = self.d.DATEN / "leitstand"
        p = {x["slug"]: x for x in json.loads((ziel / "team.json").read_text())["agenten"]}
        self.assertEqual((p["anna"]["bild"], p["anna"]["foto"]), ("/team/anna.jpg", True))
        self.assertEqual((p["otto"]["bild"], p["otto"]["foto"]), ("", False))
        self.assertTrue((ziel / "team" / "anna.jpg").is_file())
        self.assertFalse((ziel / "team" / "otto.jpg").exists())

    def test_organigramm_und_raumtexte(self):
        s = self.d.WISSEN / "team" / "steckbriefe"
        (s / "anna.yaml").write_text("nachname: Muster\nbereich: betrieb\n")
        (s / "otto.yaml").write_text("nr: 1\nname: Otto\nrolle: Controlling\nbereich: geld\n")
        (s / "organigramm.yaml").write_text(
            "gesamt: {titel: Ganzes Team, raum: team}\n"
            "spitze: {titel: Chefs, raum: chefs, personen: [{name: Eva Eins, rolle: Chefin}], text: Entscheidet.}\n"
            "bereiche:\n  - {id: geld, titel: Geld, icon: euro, raum: geld, geplant: [{name: Ben Bau, rolle: Finanzen}]}\n"
            "  - {id: betrieb, titel: Betrieb, icon: building, raum: betrieb}\n  - {id: Boese/../x, titel: X}\n"
            "  - {id: kaputt, titel: K, raum: '../etc'}\n")
        o = self.d.organigramm()
        self.assertEqual([b["id"] for b in o["bereiche"]], ["geld", "betrieb", "kaputt"])
        self.assertEqual(o["bereiche"][2]["raum"], "")  # ungueltiger Raumname wird verworfen
        self.d.team_profile_schreiben(self.defs)
        tj = json.loads((self.d.DATEN / "leitstand" / "team.json").read_text())
        self.assertEqual(tj["organigramm"]["spitze"]["personen"][0]["name"], "Eva Eins")
        t = self.d.raum_texte(self.defs, {"bots": {"anna": {"raum": "verwaltung"}}})
        self.assertEqual(t["geld"]["thema"], "Geld. Noch in Claude: Otto. Geplant: Ben Bau (Finanzen).")
        self.assertEqual(t["betrieb"]["thema"], "Betrieb. Im Chat: @anna (Mieterservice, arbeitet in #verwaltung).")
        self.assertEqual(t["chefs"]["thema"], "Chefs: Eva Eins.")
        self.assertTrue(t["verwaltung"]["thema"].startswith("Anna Muster, Mieterservice. Schreib einfach, Anna antwortet hier ohne @."))
        self.assertEqual(t["verwaltung"]["bild"].name, "anna.jpg")
        self.assertEqual(t["geld"]["bild"].name, "raum-geld.png")
        self.assertIn("KI", t["team"]["beschreibung"])
        self.assertNotIn("kaputt", [r for r in t if not r])


@unittest.skipUnless(HAT_YAML, "PyYAML fehlt (Test laeuft auf dem Server)")
class SteckbriefAusbauTest(unittest.TestCase):
    """Ablaeufe, Regeln, wann der Agent arbeitet, Werkzeuge in Klartext."""
    def setUp(self):
        self.d = doktor_laden(Path(tempfile.mkdtemp()))
        w = self.d.WISSEN
        a = w / "agenten" / "anna"
        a.mkdir(parents=True)
        (a / "rolle.md").write_text("# Anna\n\nDu bist Anna.\n")
        (a / "rechte.yaml").write_text("nahaus_schreiben: [nahaus_post_api_v2_tasks]\ngoogle: [kalender-lesen]\n")
        (a / "regeln.md").write_text(
            "# Regeln für Anna\n\nVorweg ein **Satz**\nüber zwei Zeilen.\n\n## Nie selbst\n\n- Keine Mail senden.\n"
            "- Keine Zahlung,\n  auch nicht klein.\n\n## Schnell abfragen\n\nRufe `tool_call` auf.\n\n"
            "- Aufgaben: `mcp__x_tasks`, query `completed`\n\n### Unterpunkt\n\n1. Erstens\n2. Zweitens\n")
        (w / "team" / "prozesse").mkdir(parents=True)
        (w / "team" / "prozesse" / "prozessliste.yaml").write_text(
            "status: draft\nhinweis: Entwurf, wird abgestimmt.\norte: {hermes: Server, mac: Mac, beide: beide}\n"
            "status_texte: {live: läuft, regel: 'nur Karte, Regel fehlt'}\nprozesse:\n"
            "  - {id: P01, name: Post sichten, agent: 'Anna (Mac)', wo: mac, status: live}\n"
            "  - {id: P02, name: Scan, agent: 'Otto und 6 weitere, Anna', wo: beide, status: regel, verantwortlich: Eva}\n"
            "  - {id: P03, name: Fremd, agent: 'Annabell', wo: hermes, status: live}\n"
            "  - {id: P04, name: Alle, agent: '7 Agenten', wo: hermes, status: live}\n")
        s = w / "team" / "steckbriefe"
        s.mkdir(parents=True)
        (s / "otto.yaml").write_text("name: Otto\nrolle: Controlling\nwo_text: 'Claude auf dem Agenten-Mac, werktags 09:58'\n")
        self.defs = {"anna": {"name": "Anna", "rolle": "Mieterservice", "postfach": "verwaltung@", "postfach_entwuerfe": False,
                              "werkzeuge": ["gmail", "nahaus", "nahaus-browser", "drive", "kalender", "veroeffentlichen"],
                              "rocketchat": {"raum": "verwaltung", "weitere_raeume": ["team"]},
                              "routinen": [{"name": "tagesueberblick", "zeitplan": "0 18 * * *", "auftrag": "x"},
                                           {"name": "ohne-auftrag", "zeitplan": "0 9 * * *"}]}}
        self.d.KONFIG.write_text("AUSLOESER_WECKEN=karte\nAUSLOESER_AGENT=anna\n")

    def profile(self):
        return {x["slug"]: x for x in self.d.team_profile(self.defs)}

    def test_werkzeuge_in_klartext_ohne_wache(self):
        wz = self.profile()["anna"]["werkzeuge"]
        self.assertEqual(wz[0], "Postfach verwaltung@ (lesen und sortieren; keine Antwortentwürfe)")
        self.assertIn("Nahaus (lesen; ändern nur nach Freigabe)", wz)
        self.assertIn("Nahaus im Browser (lesen; Schritte nur nach Freigabe)", wz)
        self.assertIn("Google-Kalender (nur lesen)", wz)  # ohne kalender-vorschlagen keine Termine
        for w in wz:
            self.assertNotIn("Wache", w)
            self.assertNotIn("Weiche", w)
        d = {"postfach": "<b>x</b>@"}
        self.assertEqual(self.d.werkzeug_text("gmail", d, {}), "Postfach (lesen; senden nur nach Freigabe)")
        self.assertEqual(self.d.werkzeug_text("nahaus", {}, {}), "Nahaus (nur lesen)")

    def test_wann_sie_arbeitet(self):
        p = self.profile()
        a = p["anna"]["arbeitszeit"]
        self.assertEqual(a["weckt"], ["Jede neue Mail an verwaltung@", "Jede Nachricht im Team-Chat in #verwaltung",
                                      "Erwähnung mit @anna in #team", "Fällige Wiedervorlagen"])
        self.assertEqual(a["zeitplaene"], [{"name": "Tagesüberblick", "text": "täglich 18:00"}])
        self.assertEqual(p["otto"]["arbeitszeit"], {"weckt": [], "zeitplaene": [{"name": "", "text": "werktags 09:58"}]})
        self.d.KONFIG.write_text("AUSLOESER_WECKEN=schatten\nAUSLOESER_AGENT=anna\nWIEDERVORLAGEN=aus\n")
        self.defs["anna"]["telegram"] = True
        a = self.profile()["anna"]["arbeitszeit"]
        self.assertNotIn("Jede neue Mail an verwaltung@", a["weckt"])  # Schatten weckt niemanden
        self.assertNotIn("Fällige Wiedervorlagen", a["weckt"])
        self.assertIn("Nachrichten des Eigentümers per Telegram", a["weckt"])

    def test_zeitplan_text(self):
        z = self.d.zeitplan_text
        self.assertEqual(z("0 18 * * *"), "täglich 18:00")
        self.assertEqual(z("30 7 * * 1-5"), "werktags 07:30")
        self.assertEqual(z("0 8,12 * * 1"), "montags 08:00, 12:00")
        self.assertEqual(z("47 10 3 * *"), "monatlich am 3. um 10:47")
        self.assertEqual(z("*/5 * * * *"), "Zeitplan */5 * * * *")
        self.assertEqual(z("30m"), "Zeitplan 30m")

    def test_ablaeufe_aus_der_prozessliste(self):
        p = self.profile()
        ab = p["anna"]["ablaeufe"]
        self.assertEqual([x["id"] for x in ab], ["P01", "P02"])  # Annabell und "7 Agenten" gehoeren nicht dazu
        self.assertEqual((ab[0]["wo"], ab[0]["status_text"], ab[0]["verantwortlich"]), ("Mac", "läuft", "offen"))
        self.assertEqual((ab[1]["agent"], ab[1]["verantwortlich"]), ("Otto und 6 weitere, Anna", "Eva"))
        self.assertEqual([x["id"] for x in p["otto"]["ablaeufe"]], ["P02"])
        self.d.team_profile_schreiben(self.defs)
        tj = json.loads((self.d.DATEN / "leitstand" / "team.json").read_text())
        self.assertEqual(tj["ablaeufe"], {"entwurf": True, "hinweis": "Entwurf, wird abgestimmt."})
        (self.d.WISSEN / "team" / "prozesse" / "prozessliste.yaml").unlink()
        self.assertEqual(self.d.ablaeufe_stand(), {"entwurf": False, "hinweis": ""})
        self.assertEqual(self.profile()["anna"]["ablaeufe"], [])

    def test_regeln_als_abschnitte(self):
        r = self.profile()["anna"]["regeln"]
        self.assertEqual([x["titel"] for x in r], ["Grundsatz", "Nie selbst", "Unterpunkt", "Schnell abfragen"])
        self.assertEqual(r[0]["bloecke"], [{"text": "Vorweg ein Satz über zwei Zeilen."}])
        self.assertEqual(r[1]["bloecke"], [{"liste": ["Keine Mail senden.", "Keine Zahlung, auch nicht klein."]}])
        self.assertEqual(r[2]["bloecke"], [{"liste": ["Erstens", "Zweitens"]}])
        self.assertTrue(r[3]["technik"])  # vor allem Befehle: hinten und als technisch markiert
        self.assertFalse(r[1]["technik"])
        self.assertEqual(self.profile()["otto"]["regeln"], [])  # Mac-Agent: Regeln liegen noch nicht im Repo
        self.assertEqual(self.d.regeln_lesen(self.d.WISSEN / "fehlt.md"), [])

    def test_app_setzt_regeltext_nur_als_text(self):
        js = (API.parent / "site" / "app.js").read_text()
        rumpf = js[js.index("function regelnAbschnitt"):js.index("function profilZeichnen")]
        self.assertNotIn("innerHTML = a.", rumpf)
        self.assertNotIn("innerHTML = b.", rumpf)
        self.assertIn('id="kopf-chat"', (API.parent / "site" / "index.html").read_text())


class LeitstandTeamUndAppTest(unittest.TestCase):
    def setUp(self):
        self.daten = Path(tempfile.mkdtemp())
        os.environ.update(LEITSTAND_DATEN=str(self.daten), INHABER_BENUTZER="inhaber", LEITSTAND_SITE=str(API.parent / "site"),
                          LEITSTAND_RC_USER_ID="", LEITSTAND_RC_TOKEN="")
        spec = importlib.util.spec_from_file_location("leitstand_api_team", API)
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)
        (self.daten / "team").mkdir()
        (self.daten / "team" / "anna.svg").write_text(SVG)
        (self.daten / "team.json").write_text(json.dumps({"agenten": [{"slug": "anna"}]}))
        (self.daten / "marke").mkdir()
        (self.daten / "marke" / "icon.png").write_bytes(b"\x89PNG-allgemein")
        (self.daten / "marke" / "icon-192.png").write_bytes(b"\x89PNG-192")
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.api.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()

    def get(self, pfad):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.srv.server_address[1]}{pfad}") as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def test_team_json_und_bild(self):
        code, _, body = self.get("/api/team")
        self.assertEqual((code, json.loads(body)["agenten"][0]["slug"]), (200, "anna"))
        code, kopf, body = self.get("/team/anna.svg")
        self.assertEqual((code, kopf["Content-Type"]), (200, "image/svg+xml"))
        (self.daten / "team" / "anna.jpg").write_bytes(b"\xff\xd8\xff\xe0jpg")
        c2, k2, b2 = self.get("/team/anna.jpg")
        self.assertEqual((c2, k2["Content-Type"], b2), (200, "image/jpeg", b"\xff\xd8\xff\xe0jpg"))
        self.assertEqual(self.get("/team/anna.png")[0], 404)
        self.assertIn("default-src 'none'", kopf["Content-Security-Policy"])
        for boese in ("/team/../konfig.json", "/team/anna.svg.json", "/team/Anna.svg", "/team/x%2F..%2Fkonfig.svg"):
            self.assertNotEqual(self.get(boese)[0], 200, boese)

    def test_team_ohne_datei_leer(self):
        (self.daten / "team.json").unlink()
        self.assertEqual(json.loads(self.get("/api/team")[2]), {"agenten": []})

    def test_manifest_und_symbole(self):
        code, kopf, body = self.get("/manifest.json")  # ohne Marke: allgemeines Manifest aus site/
        self.assertEqual((code, kopf["Content-Type"]), (200, "application/manifest+json"))
        self.assertEqual(json.loads(body)["display"], "standalone")
        (self.daten / "marke" / "manifest.json").write_text('{"name": "Firma Leitstand"}')
        self.assertEqual(json.loads(self.get("/manifest.json")[2])["name"], "Firma Leitstand")
        self.assertEqual(self.get("/icon-192.png")[2], b"\x89PNG-192")
        self.assertEqual(self.get("/apple-touch-icon.png")[2], b"\x89PNG-allgemein")  # Rueckfall auf icon.png

    def test_caddy_gibt_nur_app_dateien_frei(self):
        frei = "/manifest.json /icon.png /icon-192.png /icon-512.png /icon-maskable.png /apple-touch-icon.png"
        g = (CADDY / "leitstand-google.caddy").read_text()
        self.assertIn(f"@app_dateien path {frei}\n", g)
        self.assertLess(g.index("request_header -X-Leitstand-Benutzer"), g.index("handle @app_dateien"))
        self.assertLess(g.index("handle @app_dateien"), g.index("forward_auth"))
        p = (CADDY / "leitstand-passwort.caddy").read_text()
        self.assertIn(f"@geschuetzt not path {frei}\n", p)
        self.assertIn("basic_auth @geschuetzt {", p)


if __name__ == "__main__":
    unittest.main()
