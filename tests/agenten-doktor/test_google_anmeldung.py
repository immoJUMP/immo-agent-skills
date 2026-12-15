"""Google-Anmeldung vor dem Leitstand: der Doktor schreibt erlaubte Adressen, Passwort-Konten und Client erst,
wenn der OAuth-Client im Geheimen steht; Caddy setzt die Benutzerkoepfe nur selbst.

Lauf: python3 -m unittest discover -s tests/agenten-doktor
"""
import importlib.machinery
import importlib.util
import os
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
CADDY = REPO / "skills/agenten-doktor/installer/server/caddy"
HASH_A, HASH_B = "$2a$14$" + "a" * 53, "$2a$14$" + "b" * 53


def doktor_laden(basis: Path):
    os.environ["AGENTEN_BASIS"] = str(basis)
    loader = importlib.machinery.SourceFileLoader("doktor_anmeldung", PFAD)
    spec = importlib.util.spec_from_loader("doktor_anmeldung", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@unittest.skipUnless(HAT_YAML, "PyYAML fehlt (auf dem Server vorhanden)")
class GoogleAnmeldungTest(unittest.TestCase):
    def setUp(self):
        self.basis = Path(tempfile.mkdtemp())
        self.d = doktor_laden(self.basis)
        self.g = {"DASH_PASS_HASH": HASH_A, "LEITSTAND_PASS_HASH": HASH_B}
        self.d.geheim = lambda: dict(self.g)
        self.d.geheim_setzen = lambda k, v: self.g.__setitem__(k, v)
        self.d.besitz_setzen = lambda *a, **k: None
        self.k = {"DOMAIN": "leitstand.example.org", "DASH_BENUTZER": "team", "LEITSTAND_INHABER": "inhaber",
                  "LEITSTAND_GOOGLE_ERLAUBT": " Chef@Firma.example, postfach@firma.example,kein-at"}

    def lies(self, name):
        return (self.basis / "daten" / "anmeldung" / name).read_text()

    def test_ohne_client_passwort(self):
        self.assertFalse(self.d.google_anmeldung_schreiben(self.k))
        self.assertFalse((self.basis / "daten" / "anmeldung").exists())

    def test_mit_client_google_und_rueckfall(self):
        self.g.update(LEITSTAND_GOOGLE_CLIENT_ID="id.apps.googleusercontent.com", LEITSTAND_GOOGLE_CLIENT_SECRET="geheim")
        self.assertTrue(self.d.google_anmeldung_schreiben(self.k))
        self.assertEqual(self.lies("erlaubt.txt"), "chef@firma.example\npostfach@firma.example\n")
        self.assertEqual(self.lies("htpasswd"), f"team:{HASH_A}\ninhaber:{HASH_B}\n")
        self.assertEqual(len(self.g["LEITSTAND_COOKIE_SECRET"]), 32)
        env = (self.basis / "geheim" / "anmeldung.env").read_text()
        self.assertIn("OAUTH2_PROXY_REDIRECT_URL=https://leitstand.example.org/oauth2/callback", env)
        self.assertEqual(oct((self.basis / "geheim" / "anmeldung.env").stat().st_mode & 0o777), "0o600")

    def test_ohne_rueckfall_nur_notzugang(self):
        self.g.update(LEITSTAND_GOOGLE_CLIENT_ID="id", LEITSTAND_GOOGLE_CLIENT_SECRET="geheim", LEITSTAND_NOTZUGANG_HASH=HASH_A)
        self.k.update(LEITSTAND_PASSWORT_RUECKFALL="nein", LEITSTAND_NOTZUGANG_BENUTZER="chris")
        self.d.google_anmeldung_schreiben(self.k)
        self.assertEqual(self.lies("htpasswd"), f"chris:{HASH_A}\n")


class CaddyKoepfeTest(unittest.TestCase):
    def test_caddy_setzt_koepfe_nur_selbst(self):
        pw = (CADDY / "leitstand-passwort.caddy").read_text()
        self.assertIn("header_up -X-Leitstand-Email", pw, "im Passwortmodus darf niemand eine E-Mail mitschicken")
        go = (CADDY / "leitstand-google.caddy").read_text()
        route = go[go.index("route {"):]
        for kopf in ("X-Auth-Request-Email", "X-Auth-Request-User", "X-Leitstand-Benutzer", "X-Leitstand-Email"):
            self.assertLess(route.index(f"request_header -{kopf}"), route.index("forward_auth"), kopf)
        self.assertIn("import leitstand-{$LEITSTAND_ANMELDUNG:passwort}.caddy", (CADDY / "Caddyfile").read_text())

    def test_konnektor_offen_nur_seine_pfade_authorize_hinter_anmeldung(self):
        go = (CADDY / "leitstand-google.caddy").read_text()
        self.assertLess(go.index("request_header -X-Leitstand-Email"), go.index("import konnektor-offen"))
        self.assertLess(go.index("import konnektor-offen"), go.index("forward_auth"))
        self.assertLess(go.index("forward_auth"), go.index("import konnektor-angemeldet"))
        an = (CADDY / "konnektor-an.caddy").read_text()
        offen = an[an.index("(konnektor-offen)"):an.index("(konnektor-angemeldet)")]
        self.assertNotIn("/konnektor/authorize", offen, "Zustimmung nur nach der Leitstand-Anmeldung")
        self.assertNotIn("/api/", offen)
        aus = (CADDY / "konnektor-aus.caddy").read_text()
        self.assertNotIn("reverse_proxy", aus)
        self.assertIn("import konnektor-{$KONNEKTOR:aus}.caddy", (CADDY / "Caddyfile").read_text())


if __name__ == "__main__":
    unittest.main()
