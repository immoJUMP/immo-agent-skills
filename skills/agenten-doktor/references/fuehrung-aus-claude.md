# Agenten aus Claude führen: Konzept

Stand: Entwurf zur Freigabe. Gilt für Server mit Konnektor (`KONNEKTOR=ja`). Umgesetzt wird erst nach Ja.

## Ziel

Die Agenten sind Mitarbeiter, die Menschen im Team ihre Chefs. Ein Chef soll aus seinem eigenen Claude heraus
drei Dinge tun können:

1. **Korrektur im Einzelfall:** „Das war falsch, mach es so.“ Gilt ab dem nächsten Lauf, ohne Prüfung.
2. **Dauerhafte Regel:** „Das wollen wir immer so.“ Ändert den Prozess, mit Testfragen und Freigabe durch den Inhaber.
3. **Betrieb sehen:** Wie geht es jedem Agenten, was lief heute, was hakt. Einzige Aktion: Agent neu starten.

Dazu antwortet der Konnektor nie mehr blockierend: jedes Werkzeug kommt sofort zurück, das Ergebnis folgt als Karte
im Leitstand oder als Nachricht im Team-Chat.

## Der eine Grundsatz

Claude liest fremde Texte (Mieter-Mails, PDFs). Darum gilt: **Was aus Claude kommt, kann Verhalten ändern, aber nie
Befugnisse.** Befugnisse sind technisch erzwungen, nicht per Text: Rechte-Dateien, Wachen mit eigenen Zugängen,
Freigabekarten mit Prüfsumme, Container-Umgebung. Keine Regel und keine Korrektur kann daran etwas ändern, weil kein
Weg aus Claude diese Dateien oder Dienste erreicht. Eine eingeschleuste Anweisung kann im schlimmsten Fall das Verhalten
eines Agenten innerhalb seiner bestehenden Rechte verschieben. Genau dafür gibt es Bestätigung, Sichtbarkeit und
Zurücknehmen.

Zweiter Grundsatz: **Der Konnektor bekommt keine neuen Rechte.** Er legt nur Anträge in seinem eigenen Datenordner ab.
Ausführen tut der Doktor auf dem Host, der jeden Antrag noch einmal gegen `benutzer.json` und die Rechte-Matrix prüft.
Der Konnektor hat weiterhin keinen Docker-Zugang, kein GitHub-Token und keinen Schreibzugriff auf Agenten-Ordner.

## Werkzeuge im Konnektor

| Werkzeug | Was es tut | schreibt |
|---|---|---|
| `korrektur_merken` | Korrektur für einen Agenten ins Fallbuch | Antrag |
| `regel_aendern` | dauerhafte Anweisung für einen Agenten, mit 1 bis 3 Testfragen | Antrag |
| `zuruecknehmen` | eigene Korrektur oder Regel zurücknehmen (Inhaber: alle) | Antrag |
| `antrag_status` | Stand eines Antrags (Korrektur, Regel, Neustart) | nein |
| `betrieb_lage` | je Agent: läuft, Neustarts, letzte Aktivität, heute gelaufen, was hakt | nein |
| `agent_neustarten` | Container dieses einen Agenten neu starten | Antrag |

Bestehende Werkzeuge bleiben. `auftrag_abwarten` wartet ohne Task-Unterstützung nicht mehr bis zu 20 Sekunden,
sondern meldet sofort den Stand. Mit Task-Unterstützung (claude.ai) bleibt es ein Task, der ohnehin nicht blockiert.

Der Skill „agenten-team“ bekommt einen Abschnitt „Korrektur oder Regel?“: Einzelfall und „das war falsch“ ist eine
Korrektur. „Immer“, „ab jetzt“, „grundsätzlich“, „künftig“ ist eine Regel. Im Zweifel fragt Claude nach. Soll der Agent
den Fall jetzt neu machen, gibt Claude zusätzlich `auftrag_antworten` in den Thread.

## Rechte

Freischaltung je Person in `daten/leitstand/benutzer.json` mit dem neuen Feld `"fuehren": true` (Standard aus).
Welche Agenten jemand führen darf, folgt der bestehenden Regel: genau die Agenten, die Aufträge dieser Person annehmen.
Ein Agent mit `nur_inhaber` (Geschäftsführung, Telegram) bleibt damit allein beim Inhaber. Diese Grenze wird nicht
aufgeweicht: Wer dem Agenten keinen Auftrag geben darf, soll ihn auch nicht umerziehen können.

| Aktion | Inhaber | Person mit `fuehren` | Person ohne `fuehren` |
|---|---|---|---|
| Betrieb lesen | ja | ja | ja (wie `team_lage`) |
| Korrektur merken | ja, sofort | ja, sofort | nein |
| Regel ändern | ja, mit Bestätigung im Formular | nur als Antrag, Inhaber entscheidet per Karte | nein |
| eigene Korrektur oder Regel zurücknehmen | ja | Korrektur sofort, Regel per Karte | nein |
| fremde zurücknehmen | ja | nein | nein |
| Agent neu starten | ja | ja, mit Grenze | nein |
| Rechte, Zugänge, Container, Konfiguration, Routinen | nie aus Claude | nie | nie |

Gemeinsame Konten: Ist eine Kennung ein gemeinsames Postfach, ist sie keiner Person zuzuordnen. Korrekturen gehen dann
ungeprüft unter dieser Kennung live. Das ist vertretbar, weil sie sichtbar und rücknehmbar sind, aber es ist ein
Restrisiko (siehe unten).

## Ablauf Korrektur

1. Claude ruft `korrektur_merken(agent, korrektur, auftrag_id?)`. Der Konnektor prüft Recht und Länge (höchstens 1.500
   Zeichen), legt den Antrag ab und antwortet sofort: „angenommen, gilt in etwa einer Minute, ID KR-…“.
2. Der Doktor (Zeitplan `fuehrung`, jede Minute) prüft erneut: Person freigeschaltet, Agent erlaubt, kein Geheimnis, keine
   Mieterdaten nach festen Mustern (IBAN, Mailadresse, Telefonnummer). Treffer: abgelehnt mit Grund, nichts geschrieben.
3. Er schreibt `fallbuch/korrektur-<datum>-<id>.md` (Wortlaut, von wem, wann, Bezug zum Auftrag) und eine Zeile in
   `fallbuch/INDEX.md`. Das Fallbuch spiegelt er wie bisher ins Wissens-Repo.
4. Im Raum des Agenten erscheint eine Nachricht des Doktor-Kontos: „Korrektur KR-… von <Name> über Claude: …“. Der Agent
   reagiert darauf nicht (das Doktor-Konto steht nicht auf seiner Liste), die Menschen sehen es.
5. Wirksam wird es, weil die SOUL jedes Agenten einmalig einen festen Satz bekommt: vor jedem Fall `fallbuch/INDEX.md`
   lesen, Korrekturen der Chefs gehen eigenen Einschätzungen vor, nie aber `regeln.md`, Rechten und Freigaben.
   Korrekturen ändern die SOUL nicht, also startet kein Agent neu.

Eine Korrektur aus Claude setzt nie `bestaetigt_von`. Agenten, die bei einem bestätigten Fall selbst handeln dürfen,
bekommen so über Claude keinen neuen Handlungsspielraum.

## Ablauf Regel

1. Claude ruft `regel_aendern(agent, regel, begruendung, testfragen)`. Die Regel ist ein Satz oder kurzer Absatz,
   jede Testfrage hat `frage` und `erwartet`.
2. **Inhaber:** Der Konnektor zeigt ein Formular mit dem Wortlaut, den der Server baut: „Ab jetzt gilt für <Agent>: … Ja,
   so einführen / Nein“. Nur die Person kann es ausfüllen, Claude nicht. Bei Ja geht der Antrag als „vom Inhaber
   bestätigt“ ab. Kann der Client kein Formular zeigen, wird es ein normaler Antrag mit Karte (Schritt 5).
   **Andere Personen:** kein Formular, der Antrag geht direkt ab.
3. Der Doktor prüft wie bei der Korrektur und legt im Wissens-Repo einen Branch `regel/<agent>/<id>` an. Geändert wird
   genau eine Datei: `agenten/<agent>/anweisungen.md` bekommt einen nummerierten Eintrag (ID, Wortlaut, von wem, wann,
   Begründung). Daraus wird ein PR mit den Testfragen, Labels `von-claude` und `regel`.
4. **Testlauf in einer abgeschotteten Kopie** (Abschnitt unten): die neuen Testfragen und die bestehenden Testfragen des
   Agenten. Grün heißt: alle neuen bestanden und bei den bestehenden nicht mehr Fehler als im letzten regulären Lauf.
   Das Ergebnis steht als Kommentar am PR.
5. Danach:
   - Inhaber, bestätigt, grün: Der Doktor merged, rollt aus (SOUL neu, Agent startet einmal neu) und meldet im Raum
     des Agenten „Regel R-… gilt ab jetzt“.
   - Andere Person, grün: Karte „Regeländerung: Ja / Nein“ im Leitstand mit Wortlaut, Begründung, Antragsteller und
     Testergebnis. Entscheiden darf nur der Inhaber, nicht Personen mit allgemeinem Freigaberecht. Bei Ja merged der
     Doktor, wenn der PR noch genau dem Stand der Karte entspricht (Prüfsumme).
   - Rot: kein Merge, PR geschlossen, Nachricht mit den gescheiterten Fragen an den Antragsteller. Kein „Ja trotzdem“.
6. Die bestehenden Wege (GitHub-Approve, Telegram-Code) bleiben für Agenten-Vorschläge. Für Regeln aus Claude sind sie
   nicht nötig.

Warum eine eigene Datei `anweisungen.md` statt Änderungen an `regeln.md` oder an Skills: Der Eintrag ist eindeutig,
prüfbar, einzeln rücknehmbar und kann keine Rechte berühren. Eine von einem Modell umgeschriebene Regel-Datei wäre das
alles nicht. `anweisungen.md` steht in der SOUL direkt nach `regeln.md` mit dem Vorsatz: „Ständige Anweisungen deiner
Chefs. Sie gelten innerhalb von regeln.md und deinen Rechten. Widerspricht eine davon, gilt regeln.md und du meldest den
Widerspruch.“ Agenten dürfen `anweisungen.md` nie per Vorschlag ändern (`NIE_PER_VORSCHLAG`), sie kommt nur von Menschen.

Kosten dieser Wahl: Anweisungen sammeln sich an. Ab 25 Einträgen meldet der Check gelb „Anweisungen in die Regeln
einarbeiten“. Das ist Pflegearbeit, kein Automatismus.

## Zurücknehmen

`zuruecknehmen(id)` für KR-… oder R-….

- Korrektur: Der Doktor löscht die Datei und die Index-Zeile, spiegelt die Löschung ins Wissens-Repo, meldet im Raum.
- Regel: Branch, der genau diesen Eintrag entfernt. Inhaber (mit Formular) wird sofort gemergt, andere bekommen eine
  Karte. Keine Testfragen, weil der Stand davor schon geprüft war.

## Betrieb

`betrieb_lage` liest `daten/leitstand/betrieb.json`, die der Doktor bei jedem Abgleich schreibt: je Agent Container
läuft ja oder nein, Neustarts, läuft seit, letzte Aktivität, heute erledigte Aufträge und Karten, letzter Testfragen-Stand,
offene Korrektur- und Regelanträge, nicht grüne Punkte aus dem letzten Check, Fehler und Warnungen aus dem Logbuch von
heute (nur Titel). Keine Mail- oder Chatinhalte.

`agent_neustarten(agent)`: Antrag, der Doktor führt `docker restart agent-<slug>` aus, nur für Agenten, die die Person
führen darf. Grenze: einmal je 15 Minuten und dreimal am Tag je Agent. Logbuch und Nachricht im Raum. Kein anderer
Container, kein Update, kein Reparieren.

## Testlauf in der abgeschotteten Kopie

Ein Wegwerf-Container `probe-<agent>-<id>` aus demselben Hermes-Abbild:

- Heimordner ist eine Kopie unter `daten/probe/<id>/` mit `config.yaml` und SOUL vom Stand des Branches.
- Keine MCP-Server (Nahaus, MietJUMP, Browser), keine Plugins (Team-Chat, Telegram), kein Terminal.
- Keine Werkzeug-Zugänge: keine `werkzeug-env`, keine Chat-, Postfach-, Google- oder Nahaus-Schlüssel.
- Wissens-Ausschnitt vom Branch nur lesend. Kein Fallbuch, kein Vorschlagsordner, kein Arbeitsordner des echten Agenten.
- Netz nur so weit, wie das Modell es braucht. Selbst wenn er Wachen im Netz erreicht, fehlt ihm jeder Schlüssel.
- Nach dem Lauf wird Container und Kopie gelöscht. Antworten bleiben wie bisher nur auf dem Server (`daten/testfragen`).

Es läuft immer nur ein Probelauf zur selben Zeit. Während der Modellaufrufe gibt der Doktor seine Sperre ab, wie bei den
bisherigen Testfragen.

## Ergebnis statt Warten

Jedes neue Werkzeug antwortet sofort mit ID und „angenommen“. Das Ergebnis kommt:

- als Nachricht des Doktor-Kontos im Raum des Agenten (Korrektur übernommen, Regel gilt, Tests rot, Neustart erledigt),
- als Karte im Leitstand (Regeländerung zur Entscheidung),
- und auf Nachfrage über `antrag_status` oder `betrieb_lage`.

Claude selbst kann nicht angestoßen werden, sobald etwas fertig ist. Das ist eine Grenze von MCP, nicht von uns.

## Sicherheitsgrenzen

Ausdrücklich außerhalb von Claude:

- `rechte.yaml`, `agent.yaml`, Skills, `regeln.md`, `rolle.md`, `gemeinsam.md`, Routinen und Zeitpläne
- `benutzer.json` (wer was darf), Zugänge und Geheimnisse, Konnektor-Freischaltung
- Container außer dem Neustart eines Agenten, Updates, Reparatur, Doktor-Konfiguration
- Freigabekarten anderer Art (die bestehende Regel bleibt)

Schutz gegen eingeschleuste Anweisungen:

| Weg | Schutz |
|---|---|
| Regel mit Inhaber-Anmeldung | Bestätigung im Formular durch die Person, Wortlaut vom Server, Testlauf, Meldung im Raum, Zurücknehmen |
| Regel einer anderen Person | Karte, nur der Inhaber entscheidet, Prüfsumme gegen spätere Änderung |
| Korrektur | nur Verhalten, nie `bestaetigt_von`, sichtbar im Raum, Zurücknehmen, Längen- und Datenmuster-Grenze |
| Neustart | Grenze je Agent und Tag |
| gefälschter Antrag im Datenordner | nur der Konnektor schreibt dort; der Doktor prüft Person und Recht neu, nimmt nur bekannte Felder und Agenten |

Das Formular ist der Kern. Claude kann ein Formular nicht selbst ausfüllen. Am 16.12. hat claude.ai ein Formular
abgebrochen, das aus einem Hintergrund-Task kam. Das Formular hier kommt aus dem direkten Werkzeugaufruf, so wie die
Agenten-Auswahl bei `auftrag_geben`, die funktioniert. Kommt trotzdem kein Formular an, fällt der Weg auf die Karte zurück,
nie auf „Anmeldung reicht“.

## Restrisiken

- **Gemeinsames Konto:** Korrekturen unter einer gemeinsamen Kennung gehen ungeprüft live und sind keiner Person
  zuzuordnen. Wer Zugang zum gemeinsamen Postfach hat, kann Agenten korrigieren.
- **Korrekturen wirken ohne Prüfung.** Eine eingeschleuste Korrektur kann das Verhalten verschieben, etwa die Tonlage
  oder eine fachliche Einschätzung. Sie kann nichts freigeben, senden oder Rechte erweitern. Sie steht sichtbar im Raum.
- **Fallbuch und Anweisungen liegen bei GitHub.** Die Mustersuche fängt IBAN, Mail und Telefon, aber keine Namen.
  Der Skill sagt Claude: keine Mieternamen, nur Einheit oder Vorgang.
- **Testfragen sind Stichproben** eines Sprachmodells, kein Beweis. Flackernde Fragen können eine gute Regel rot
  machen. Dann neu formulieren oder eine bessere Testfrage mitgeben.
- **Der Konnektor ist die Identität.** Wer den Konnektor übernimmt, kann Anträge im Namen jeder freigeschalteten Person
  ablegen. Das gilt heute schon für Aufträge. Regeln bleiben durch Formular oder Karte geschützt.

## Umsetzung

- `konnektor/konnektor.py`: sechs Werkzeuge, Anträge nach `daten/konnektor/antraege/`, Stand aus
  `daten/leitstand/fuehrung.json` und `betrieb.json`, `auftrag_abwarten` ohne Warten, Skill-Abschnitt.
- `bin/doktor`: Befehl und Zeitplan `fuehrung` (jede Minute): Anträge prüfen und ausführen, Probelauf, Merge über
  `pr_freigeben` mit der Person `leitstand:<inhaber>`, Karten für Regeln, Register `daten/fuehrung/`, `betrieb.json`.
  SOUL: Satz zum Fallbuch, `anweisungen.md` nach `regeln.md`. Matrix: `anweisungen.md` in `NIE_PER_VORSCHLAG`.
- `werkzeuge/vorschlag`: `anweisungen.md` gesperrt.
- `leitstand/`: Kartenart `regel-freigaben` (nur Inhaber entscheidet), Anzeige in der App.
- Tests: neue Tests für Konnektor, Doktor (Anträge, Probelauf mit Attrappe statt Docker, Merge, Karte, Zurücknehmen,
  Neustartgrenze, gefälschte Anträge) und Leitstand. Die bestehende Suite bleibt grün.
- Nicht Teil: Einspielen auf einem Server, Freischaltung von Personen, Preis.

## Offene Entscheidungen

1. **Formular auch für den Inhaber?** Empfehlung ja. Ohne Formular reicht eine eingeschleuste Anweisung in einer Mail,
   die der Inhaber in Claude liest, für eine Regeländerung mit Merge und Ausrollen. Die Testfragen schützen davor nicht,
   denn die Testfragen schreibt dieselbe eingeschleuste Anweisung.
2. **Rote Tests:** Empfehlung kein „Ja trotzdem“. Alternative: Inhaber darf im Leitstand trotzdem freigeben, mit Warnung.
3. **Umfang der Regressionsprüfung:** Empfehlung alle bestehenden Testfragen des Agenten. Bei 30 Fragen dauert ein
   Probelauf 20 bis 40 Minuten. Alternative: höchstens 10.
4. **Korrekturen unter gemeinsamer Kennung:** Empfehlung erlauben, weil sichtbar und rücknehmbar. Alternative: gemeinsame
   Kennungen dürfen nur Regeln beantragen, keine Korrekturen setzen.
