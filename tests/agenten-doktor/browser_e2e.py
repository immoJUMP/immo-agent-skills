"""E2E der Browser-Wache mit echtem Chromium gegen eine Nachbau-Seite (route.fulfill), ohne echtes Nahaus und ohne Netz.

Lauf (auf dem Server, im Image der Wache):
  docker run --rm --user 65534:65534 -e HOME=/tmp --read-only --tmpfs /tmp:size=512m,mode=1777 --shm-size 1g \
    --network none -v <ordner mit browser-wache.py und dieser Datei>:/app:ro agenten-browser:1.57.0 python3 /app/browser_e2e.py
"""
import importlib.util, json, os, sys, tempfile, time
from pathlib import Path
tmp = Path(tempfile.mkdtemp())
os.environ.update(BROWSER_ZUSTAND=str(tmp / "z"), BROWSER_FREIGABEN=str(tmp / "f"), BROWSER_ZUGAENGE="vera:" + "k" * 30,
                  NAHAUS_WEB_BENUTZER="test@example.invalid", NAHAUS_WEB_PASSWORT="nur-ein-test", BROWSER_ZIELE="app.nahaus.de")
spec = importlib.util.spec_from_file_location("w", "/app/browser-wache.py"); w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
for o in ("offen", "entscheidungen", "erledigt", "bilder"): (tmp / "f" / o).mkdir(parents=True)
SCHUTZ = """<script>if(!localStorage.ok&&!location.pathname.startsWith('/anmelden'))location='/anmelden?redirectURL='+encodeURIComponent(location.pathname)</script>"""
SEITEN = {
 "/anmelden": """<html><title>Anmelden | Nahaus</title><body><label>E-Mail<input type=email></label><label>Passwort<input type=password></label>
   <button onclick="if(document.querySelector('[type=password]').value){localStorage.ok=1;location=new URLSearchParams(location.search).get('redirectURL')||'/dashboards'}">Anmelden</button></body></html>""",
 "/dashboards": SCHUTZ + """<title>Dashboard</title><h1>Dashboard</h1><a href="/aufgaben">Aufgaben</a><a href="/abmelden">Abmelden</a>
   <script>fetch('/api/spion',{method:'PUT',body:'x'}).catch(()=>{})</script>""",
 "/aufgaben": SCHUTZ + """<title>Aufgaben</title><h1>Aufgaben</h1><div role=tablist><button role=tab onclick="document.getElementById('erl').hidden=false">Erledigt</button></div>
   <p id=erl hidden>Erledigte Aufgaben: 3</p><ul id=liste><li>Rauchmelder Whg 2</li></ul>
   <button onclick="document.getElementById('form').hidden=false">Neue Aufgabe</button>
   <button aria-label="Erledigen">Löschen</button>
   <div id=form hidden><label>Titel <input id=t></label><label>Status <select id=s><option>Offen</option><option>In Arbeit</option></select></label>
   <button onclick="fetch('/api/aufgaben',{method:'POST',body:document.getElementById('t').value});var li=document.createElement('li');li.textContent=document.getElementById('t').value+' ('+document.getElementById('s').value+')';document.getElementById('liste').append(li)">Speichern</button></div>""",
}
gesehen = []
alt = w.Browser._netz
def netz(self, route, anfrage):
    from urllib.parse import urlsplit
    u = urlsplit(anfrage.url)
    if u.hostname == "app.nahaus.de":
        if self.modus == "lesen" and w.schreibende_anfrage(anfrage.method, anfrage.url):
            return alt(self, route, anfrage)
        gesehen.append((anfrage.method, u.path, self.modus))
        if u.path.startswith("/api/"):
            return route.fulfill(status=200, body="{}")
        return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=SEITEN.get(u.path, "<title>?</title>nicht da"))
    return alt(self, route, anfrage)
w.Browser._netz = netz
w.BROWSER = b = w.Browser()
ok = True
def pruefe(name, bed, info=""):
    global ok
    print(("OK   " if bed else "FEHL ") + name, info if not bed else "")
    ok &= bool(bed)
text = b.lesen("/aufgaben", ["Erledigt"], "", 12000)
pruefe("Anmeldung durch die Wache und Rueckkehr zur Seite", "Seite: /aufgaben" in text and b.angemeldet, text[:300])
pruefe("Reiter folgen beim Lesen", "Erledigte Aufgaben: 3" in text, text[:600])
pruefe("Gliederung mit Rollen", 'button "Neue Aufgabe"' in text, text[:600])
b.lesen("/dashboards", [], "", 4000)
pruefe("PUT beim Lesen geblockt", ("PUT", "/api/spion", "lesen") not in gesehen, gesehen)
t2 = b.lesen("/aufgaben", ["Neue Aufgabe"], "", 12000)
pruefe("Knopf beim Lesen oeffnet Formular", 'textbox "Titel"' in t2, t2[:800])
try:
    b.lesen("/aufgaben", ["Neue Aufgabe", "Speichern"], "", 4000); pruefe("Speichern beim Lesen gesperrt", False)
except w.Fehler as e:
    pruefe("Speichern beim Lesen gesperrt", "Abschicken" in str(e), e)
try:
    b.lesen("/aufgaben", ["Erledigen"], "", 4000); pruefe("Knopf mit echter Beschriftung Löschen beim Lesen gesperrt", False)
except w.Fehler as e:
    pruefe("Knopf mit echter Beschriftung Löschen beim Lesen gesperrt", "anders" in str(e), e)
try:
    b.lesen("/dashboards", ["Abmelden"], "", 4000); pruefe("Abmelden-Link beim Lesen gesperrt", False)
except w.Fehler as e:
    pruefe("Abmelden-Link beim Lesen gesperrt", "Abschicken" in str(e), e)
try:
    b.lesen("https://evil.example/", [], "", 4000); pruefe("fremde Seite gesperrt", False)
except w.Fehler:
    pruefe("fremde Seite gesperrt", True)
a = w.auftrag_pruefen({"titel": "Testaufgabe anlegen", "warum": "E2E", "start_pfad": "/aufgaben", "schritte": [
    {"aktion": "klicken", "ziel": "Neue Aufgabe"}, {"aktion": "ausfuellen", "ziel": "Titel", "wert": "TEST Heizung"},
    {"aktion": "auswaehlen", "ziel": "Status", "wert": "In Arbeit"}, {"aktion": "klicken", "ziel": "Speichern"}],
    "erwartet": "TEST Heizung (In Arbeit)"})
fid, _ = w.vorlegen("vera", a)
o = json.loads((tmp / "f" / "offen" / f"{fid}.json").read_text())
(tmp / "f" / "entscheidungen" / f"{fid}.json").write_text(json.dumps({"id": fid, "pruefsumme": o["pruefsumme"], "entscheidung": "ja", "von": "inhaber"}))
w.abarbeiten()
d = json.loads((tmp / "f" / "erledigt" / f"{fid}.json").read_text())
pruefe("Auftrag ausgefuehrt", d["stand"] == "ausgefuehrt", d)
pruefe("Screenshot je Schreibschritt", d["bilder"] == 4 and all((tmp / "f" / "bilder" / f"{fid}-{n}.png").stat().st_size > 1000 for n in range(1, 5)), d["bilder"])
pruefe("Verlauf vollstaendig", [v["stand"] for v in d["verlauf"]] == ["ok"] * 4, d["verlauf"])
pruefe("Schreib-POST nur im Schreibmodus", ("POST", "/api/aufgaben", "schreiben") in gesehen, gesehen)
a2 = w.auftrag_pruefen({"titel": "Erledigen", "warum": "E2E Sperre", "start_pfad": "/aufgaben", "schritte": [{"aktion": "klicken", "ziel": "Erledigen"}]})
f2, _ = w.vorlegen("vera", a2)
o2 = json.loads((tmp / "f" / "offen" / f"{f2}.json").read_text())
(tmp / "f" / "entscheidungen" / f"{f2}.json").write_text(json.dumps({"id": f2, "pruefsumme": o2["pruefsumme"], "entscheidung": "ja", "von": "inhaber"}))
w.abarbeiten()
d2 = json.loads((tmp / "f" / "erledigt" / f"{f2}.json").read_text())
pruefe("Echte Beschriftung 'Löschen' trotz harmlosem Namen gesperrt", d2["stand"] == "fehler" and "gesperrt" in d2["ergebnis"] and "nichts" in d2["ergebnis"].lower(), d2["ergebnis"])
a3 = w.auftrag_pruefen({"titel": "Unklar", "warum": "E2E", "start_pfad": "/aufgaben", "schritte": [{"aktion": "klicken", "ziel": "Gibt es nicht"}]})
f3, _ = w.vorlegen("vera", a3); o3 = json.loads((tmp / "f" / "offen" / f"{f3}.json").read_text())
(tmp / "f" / "entscheidungen" / f"{f3}.json").write_text(json.dumps({"id": f3, "pruefsumme": o3["pruefsumme"], "entscheidung": "ja"}))
w.abarbeiten(); d3 = json.loads((tmp / "f" / "erledigt" / f"{f3}.json").read_text())
pruefe("Unbekanntes Ziel bricht ab", d3["stand"] == "fehler" and "nicht gefunden" in d3["ergebnis"], d3["ergebnis"])
print("ERGEBNIS", "GRUEN" if ok else "ROT")
sys.exit(0 if ok else 1)
