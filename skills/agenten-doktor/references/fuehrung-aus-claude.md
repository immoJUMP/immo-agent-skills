# Agenten aus Claude führen: Konzept

Stand: Entwurf 2 zur Freigabe, nach Codex-Review. Gilt für Server mit Konnektor (`KONNEKTOR=ja`). Umgesetzt wird
erst nach Ja.

## Ziel

Die Agenten sind Mitarbeiter, die Menschen im Team ihre Chefs. Ein Chef soll aus seinem eigenen Claude heraus
drei Dinge tun können:

1. **Korrektur im Einzelfall:** „Das war falsch, mach es so.“ Gilt ab dem nächsten Lauf, ohne Prüfung.
2. **Dauerhafte Regel:** „Das wollen wir immer so.“ Ändert den Prozess, mit Testlauf und Freigabe durch den Inhaber.
3. **Betrieb sehen:** Wie geht es jedem Agenten, was lief heute, was hakt. Einzige Aktion: Agent neu starten.

Der Konnektor blockiert dabei nie: jedes Werkzeug kommt sofort zurück, das Ergebnis folgt als Karte im Leitstand oder
als Nachricht im Team-Chat.

## Grundsätze

1. **Aus Claude ändern sich nie Befugnisse.** Claude liest fremde Texte (Mieter-Mails, PDFs). Rechte-Dateien, Zugänge,
   Wachen, Freigabekarten und Container erreicht kein Weg aus Claude. Was aus Claude kommt, kann aber das Verhalten
   eines Agenten innerhalb seiner bestehenden Rechte ändern. Das gilt auch für Rechte, die ohne Karte wirken
   (`nahaus_direkt`). Deshalb braucht jede dauerhafte Änderung eine Entscheidung des Inhabers an einer Stelle, die Claude
   nicht bedienen kann.
2. **Der Konnektor bekommt keine neuen Rechte.** Er legt nur Anträge in seinem eigenen Datenordner ab und liest
   vorbereitete Dateien. Ausführen tut der Doktor auf dem Host, der jeden Antrag gegen `benutzer.json`, Agenten und
   Rechte-Matrix neu prüft. Kein Docker-Zugang, kein GitHub-Token, kein Schreibzugriff auf Agenten-Ordner.
3. **Was der Agent als Anweisung eines Chefs liest, kann er nicht selbst schreiben.** Darum liegen Korrekturen nicht in
   seinem beschreibbaren Fallbuch, sondern im Register des Doktors und als schreibgeschützte Datei im Lageordner.
4. **Ein Freigabeweg für Regeln:** die Karte im Leitstand. Der Leitstand hat seine eigene Anmeldung (Google) und ist von
   Claude und vom Konnektor unabhängig.

## Werkzeuge im Konnektor

| Werkzeug | Was es tut | Art |
|---|---|---|
| `korrektur_merken` | Korrektur zu einem Auftrag oder Vorgang, gilt als Präzedenzfall | Antrag |
| `regel_aendern` | dauerhafte Anweisung mit 1 bis 3 Testfragen | Antrag |
| `zuruecknehmen` | Korrektur oder Regel zurücknehmen | Antrag |
| `antrag_status` | Stand eigener Anträge (Inhaber: aller) | lesen |
| `betrieb_lage` | je Agent: läuft, Neustarts, letzte Aktivität, heute gelaufen, was hakt | lesen |
| `agent_neustarten` | Container dieses einen Agenten neu starten | Antrag |

Lesende Werkzeuge lesen nur Dateien, die der Doktor vorbereitet (`daten/leitstand/fuehrung.json`, `betrieb.json`),
nie live den Chat. Schreibende sind in der Werkzeugliste als nicht nur lesend markiert.

`auftrag_abwarten` wartet ohne Task-Unterstützung nicht mehr bis zu 20 Sekunden, sondern meldet sofort den Stand. Mit
Task-Unterstützung (claude.ai) bleibt es ein Task. Der Lesezugriff auf den Chat bekommt dort ein kurzes Zeitlimit.

Der Skill „agenten-team“ bekommt den Abschnitt „Korrektur oder Regel?“: Einzelfall und „das war falsch“ ist eine
Korrektur. „Immer“, „ab jetzt“, „grundsätzlich“, „künftig“ ist eine Regel. Im Zweifel fragt Claude nach. Soll der Agent
den Fall jetzt neu machen, gibt Claude erst dann `auftrag_antworten`, wenn `antrag_status` „wirksam“ meldet.

## Rechte

Freischaltung je Person in `daten/leitstand/benutzer.json` mit dem neuen Feld `"fuehren": true` (Standard aus). Der
Inhaber braucht das Feld nicht. Welche Agenten jemand führen darf: genau die, die Aufträge dieser Person annehmen
(`agenten_fuer`). Ein Agent mit `nur_inhaber` bleibt allein beim Inhaber. Konnektor und Doktor nutzen dieselbe Prüfung,
der Doktor mit dem aktuellen Stand von `benutzer.json` zum Zeitpunkt der Ausführung.

| Aktion | Inhaber | Person mit `fuehren` | ohne `fuehren` |
|---|---|---|---|
| Betrieb lesen | ja | ja | ja |
| Korrektur merken | ja | ja | nein |
| Regel beantragen | ja | ja | nein |
| Regel entscheiden (Karte) | ja, nur er | nein | nein |
| eigene Korrektur zurücknehmen | ja | ja, sofort | nein |
| Regel zurücknehmen | beantragen, entscheidet per Karte | beantragen | nein |
| fremde Korrektur zurücknehmen | ja | nein | nein |
| Agent neu starten | ja | ja, mit Grenze | nein |
| Rechte, Zugänge, Container, Konfiguration, Routinen | nie aus Claude | nie | nie |

Personen mit allgemeinem Freigaberecht (`freigeben: true`) entscheiden keine Regelkarten. Die Freigabe einer Regel über
das Formular im Konnektor (`konnektor_freigaben`) ist ausgeschlossen.

## Ablauf Korrektur

1. Claude ruft `korrektur_merken(agent, korrektur, auftrag_id oder vorgang)`. Der Bezug ist Pflicht: Eine Korrektur
   ohne Fall ist eine Regel und muss diesen Weg gehen. Höchstens 1.500 Zeichen. Der Konnektor prüft Recht und Länge,
   legt den Antrag atomar ab und antwortet sofort mit ID KR-… und „angenommen“.
2. Der Doktor (Zeitplan `fuehrung`, jede Minute) prüft erneut: Person, Agent, Bezug, keine Geheimnisse, keine Mieterdaten
   nach festen Mustern (IBAN, Mailadresse, Telefonnummer). Bei Treffer: abgelehnt, Antragsdatei gelöscht.
3. Er trägt die Korrektur in sein Register ein (`daten/fuehrung/register.json`, nur root) und schreibt daraus
   `lage/korrekturen.md` des Agenten (im Container `/opt/data/lage/korrekturen.md`, nur lesen): Bezug, Wortlaut, von wem,
   wann, gültig bis. Gültig 90 Tage, dann fällt sie heraus. Was länger gelten soll, wird eine Regel.
4. Erst wenn die Datei steht, meldet `antrag_status` „wirksam“. Im Raum des Agenten erscheint eine Nachricht des
   Doktor-Kontos: „Korrektur KR-… von <Name> zu <Bezug>. Wortlaut im Leitstand.“ Der Agent reagiert darauf nicht.
5. Damit der Agent sie liest, steht einmalig in seiner SOUL: „Vor jedem Fall `/opt/data/lage/korrekturen.md` lesen.
   Korrekturen deiner Chefs sind Präzedenzfälle: Gleicht ein Fall einem dort genannten, handle wie korrigiert. Sie gehen
   deinen eigenen Einschätzungen und dem Fallbuch vor, nie regeln.md, Rechten und Freigaben.“ Dieser Satz kommt einmal
   mit dem Ausrollen dieser Fassung (ein Neustart je Agent). Spätere Korrekturen ändern die SOUL nicht.

Korrekturen gehen nicht ins Wissens-Repo und nicht zu GitHub. Sie bleiben auf dem Server.

Für Agenten mit `nahaus_direkt` (Schreiben ohne Karte) gibt es keine ungeprüften Korrekturen. Dort wird jede Korrektur
wie eine Regel behandelt.

## Ablauf Regel

1. Claude ruft `regel_aendern(agent, regel, begruendung, testfragen)`. Jede Testfrage hat `frage` und `erwartet`. Antwort
   sofort: ID R-…, „angenommen, Testlauf folgt, danach Karte im Leitstand“.
2. Der Doktor prüft wie bei der Korrektur. Anträge je Agent laufen nacheinander, nie zwei gleichzeitig.
3. Er merkt sich den Ausgangsstand (`main`-Commit) und legt Branch `regel/<agent>/<id>` an. Geändert werden genau zwei
   Dateien: `agenten/<agent>/anweisungen.md` bekommt einen Eintrag (ID, Wortlaut, Begründung, von wem, wann), und
   `agenten/<agent>/testfragen.yaml` bekommt die neuen Testfragen mit der ID der Regel. Daraus wird ein PR mit dem Label
   `regel-claude`, ohne `von-`-Label, damit ihn der bestehende Weg über GitHub-Approve und Telegram-Code nicht erfasst.
4. **Testlauf** (Abschnitt unten) als eigener Hintergrundprozess. Grün heißt: Jede neue Frage bestanden, und keine Frage,
   die auf dem Ausgangsstand bestanden hat, fällt jetzt durch. Verglichen wird je Frage, nicht über die Summe. Ein
   technischer Fehler zählt nicht als Ergebnis: einmal wiederholen, sonst „nicht prüfbar“.
5. **Karte „Regeländerung: Ja / Nein“** im Leitstand für den Inhaber, auch wenn er die Regel selbst beantragt hat. Sie
   zeigt Agent, Wortlaut, Begründung, Antragsteller, Testergebnis je Frage und den Link zum PR. Bei rot oder „nicht
   prüfbar“ gibt es nur „Verwerfen“, kein Ja. Prüfsumme der Karte: geprüfter Commit des Branches plus Ausgangsstand.
6. Bei Ja prüft der Doktor: PR-Kopf gleich geprüftem Commit, Änderung genau der erwartete Eintrag, `main` gleich
   Ausgangsstand. Hat sich `main` inzwischen geändert, rebased er und testet neu, bevor er merged. Dann Merge, Ausrollen
   (SOUL neu, ein Neustart des Agenten), Kontrolle, dass der Agent wieder läuft. Erst dann „wirksam“.
7. Bei Nein oder rot: PR geschlossen, Meldung an den Antragsteller (über `antrag_status` und im Raum mit ID und Ergebnis).

Zustände eines Antrags: angenommen, abgelehnt, im Test, wartet auf Inhaber, verworfen, gemergt, ausgerollt, wirksam,
fehlgeschlagen. Nach einem Absturz setzt der Doktor am gespeicherten Zustand wieder an und führt nichts doppelt aus.

Warum eine eigene Datei `anweisungen.md`: Der Eintrag ist eindeutig, prüfbar, einzeln rücknehmbar und berührt keine
Rechte. Eine vom Modell umgeschriebene Regel-Datei wäre das alles nicht. Sie steht in der SOUL direkt nach `regeln.md`
mit dem Vorsatz: „Ständige Anweisungen deiner Chefs. Sie gelten innerhalb von regeln.md und deinen Rechten. Widerspricht
eine davon, gilt regeln.md und du meldest den Widerspruch.“ Agenten dürfen sie nie per Vorschlag ändern
(`NIE_PER_VORSCHLAG`, Werkzeug `vorschlag`). Ab 25 Einträgen meldet der Check gelb „Anweisungen in die Regeln
einarbeiten“. Das ist Pflegearbeit, kein Automatismus.

## Zurücknehmen

- Korrektur: Der Doktor setzt sie im Register auf zurückgenommen und schreibt `korrekturen.md` neu. Sofort, ohne Test.
- Regel: wie eine neue Regel, nur entfernt der Branch den Eintrag samt seiner Testfragen. Testlauf nur gegen die
  bestehenden Fragen, denn bei mehreren Regeln entsteht ein neuer Stand. Dann Karte für den Inhaber.

Im Wissens-Repo bleibt die Regel in der Historie, im aktuellen Stand ist sie weg.

## Testlauf

Ein Wegwerf-Container `probe-<agent>-<id>` aus demselben Hermes-Abbild:

- Eigenes Probeprofil unter `daten/probe/<id>/`, vom Doktor neu gebaut, nicht aus dem Agenten-Ordner kopiert:
  `config.yaml` ohne MCP-Server, ohne Plugins, Terminal und Browser gesperrt, SOUL und Skills vom Stand des Branches.
- Wissens-Ausschnitt aus dem Branch, in einem eigenen Arbeitsverzeichnis gerendert, nur lesend eingehängt.
- Keine Werkzeug-Zugänge: keine `werkzeug-env`, keine Chat-, Postfach-, Google-, Nahaus- oder MietJUMP-Schlüssel.
- Modell: Mit Meridian reicht das Agenten-Netz, eine Anmeldung liegt nicht im Profil. Mit OpenAI oder OpenRouter nur der
  Modellschlüssel. Mit Codex als Anbieter gibt es keinen Probelauf, weil die Anmeldung an den Agenten gebunden ist und
  nicht kopiert wird: Die Karte zeigt dann „nicht prüfbar“ und Regeln aus Claude sind dort aus.
- Derselbe Probeaufbau läuft auch für den Ausgangsstand. Dessen Ergebnis wird je Agent und `main`-Commit zwischen-
  gespeichert. Fragen, die Werkzeuge brauchen, scheitern in beiden Läufen gleich und zählen so nicht als Rückschritt.
- Danach werden Container und Probeprofil gelöscht, auch nach Abbruch (Aufräumen beim nächsten Lauf).
  `daten/probe/` ist von der Sicherung ausgenommen. Antworten bleiben wie bisher nur auf dem Server.

Kosten: Je Frage zwei Modellaufrufe, je Lauf bis zu doppelt so viele Fragen wie der Agent hat (Ausgangsstand nur einmal
je `main`-Stand). Grenze: höchstens fünf Testläufe je Tag und Server, danach wartet der Antrag auf den nächsten Tag.

## Betrieb

`betrieb_lage` liest `daten/leitstand/betrieb.json`, die der Doktor bei jedem Abgleich schreibt. Je Kennzahl steht Quelle
und Zeitpunkt dabei: Container läuft (Docker), läuft seit, Neustarts (Docker-Zähler und eigenes Neustart-Register),
letzte Aktivität (Leitstand), Aufträge über Claude heute (Konnektor-Protokoll), Karten heute angelegt und entschieden
(Leitstand), letzter Testfragen-Stand, offene Anträge, nicht grüne Punkte aus dem letzten Check, Titel von Fehlern und
Warnungen im heutigen Logbuch. Keine Mail- oder Chatinhalte.

`agent_neustarten(agent)`: Der Doktor startet nur `agent-<slug>` neu und prüft danach, dass er wieder läuft. Grenze je
Agent: einmal je 15 Minuten, dreimal am Tag, dauerhaft im Register gespeichert. Logbuch und Nachricht im Raum.

## Datenschutz und Aufräumen

- Antragsdateien im Konnektor-Ordner löscht der Doktor nach der Übernahme, auch abgelehnte.
- Register: Wortlaut 90 Tage, danach nur ID, Art, Person, Agent, Zeit, Ergebnis.
- Im Team-Chat nur ID, Agent, Person und Ergebnis, nie der Wortlaut. Den zeigt der Leitstand.
- Regeln und Testfragen gehen ins Wissens-Repo (GitHub). Mustersuche für IBAN, Mail und Telefon; Namen erkennt sie nicht.
  Der Skill sagt Claude: keine Mieternamen, nur Einheit oder Vorgang.

## Sicherheitsgrenzen

Ausdrücklich außerhalb von Claude: `rechte.yaml`, `agent.yaml`, Skills, `regeln.md`, `rolle.md`, `gemeinsam.md`,
Routinen und Zeitpläne, `benutzer.json`, Zugänge und Geheimnisse, Konnektor-Freischaltung, alle Container außer dem
Neustart eines Agenten, Updates, Reparatur, Doktor-Konfiguration.

| Weg | Schutz |
|---|---|
| Regel | Karte im Leitstand, nur Inhaber, Prüfsumme auf geprüftem Stand, Testlauf, eigener Merge-Weg |
| Korrektur | Bezug auf einen Fall, 90 Tage, für den Agenten schreibgeschützt, sichtbar, zurücknehmbar, nicht bei `nahaus_direkt` |
| Neustart | Grenze je Agent und Tag, nur der Agenten-Container |
| Antrag im Datenordner | atomar, eindeutige ID, keine Symlinks, Doktor prüft alles neu und führt eigenes Register |
| Merge auf GitHub vorbei am Doktor | Regel-PRs ohne `von-`-Label; ein Mensch mit Schreibrecht im Repo kann trotzdem mergen. Dagegen hilft nur Branch-Schutz im Wissens-Repo (separat). |

Der Agent kann sein Hermes-Profil (SOUL, Konfiguration) selbst beschreiben, der Doktor rendert es bei jedem Abgleich
neu. Das ist heute schon so und ändert sich durch dieses Konzept nicht.

## Restrisiken

- **Korrekturen wirken ohne Prüfung.** Eine eingeschleuste Korrektur kann das Verhalten in ähnlichen Fällen für bis zu
  90 Tage verschieben. Sie kann nichts freigeben, senden oder Rechte erweitern, und sie steht sichtbar im Leitstand.
- **Gemeinsames Konto:** Korrekturen unter einer gemeinsamen Kennung sind keiner Person zuzuordnen.
- **Testfragen sind Stichproben** eines Sprachmodells. Fragen, die nur mit Werkzeugen sinnvoll sind, prüft der Probelauf
  nicht wirklich.
- **Wirkung ist nicht erzwingbar.** Ob ein Agent eine Korrektur liest und richtig anwendet, sagt nur sein Verhalten.

## Umsetzung

- `konnektor/konnektor.py`: sechs Werkzeuge, Anträge nach `daten/konnektor/antraege/`, Stand aus vorbereiteten Dateien,
  `auftrag_abwarten` ohne Warten, Skill-Abschnitt, Kennzeichnung schreibender Werkzeuge.
- `bin/doktor`: Befehl und Zeitplan `fuehrung` (Anträge, Register, Korrekturdatei, Neustart, Karten, Merge-Weg) und
  `fuehrung --probe` als getrennter Hintergrundprozess. Eigene Prüfung für Regel-PRs, kein Umweg über `berechtigt`.
  SOUL: Satz zu `korrekturen.md`, `anweisungen.md` nach `regeln.md`. Matrix: `anweisungen.md` in `NIE_PER_VORSCHLAG`.
  `betrieb.json` beim Abgleich, `daten/probe` aus der Sicherung.
- `werkzeuge/vorschlag`: `anweisungen.md` gesperrt.
- `leitstand/`: Kartenart `regel-freigaben`, nur Inhaber, Anzeige in der App, Liste der Korrekturen.
- Tests: Konnektor (Werkzeuge, Rechte, sofortige Antwort), Doktor (Anträge, Register, Probelauf mit Attrappe statt Docker,
  Vergleich je Frage, Merge-Weg, Karte, Rücknahme, Neustartgrenze, Wiederanlauf, gefälschte Anträge), Leitstand.
  Die bestehende Suite bleibt grün.
- Nicht Teil: Einspielen auf einem Server, Freischaltung von Personen, Branch-Schutz im Wissens-Repo, Preis.

## Offene Entscheidungen

1. **Auch die eigene Regel des Inhabers als Karte?** Empfehlung ja, ein Fingertipp im Leitstand. Alternative: Bestätigung
   im Formular des Konnektors. Das Formular schützt gegen das Modell, nicht gegen einen übernommenen Konnektor, und
   claude.ai hat am 16.12. ein Formular aus einem Hintergrund-Task verworfen.
2. **Rote Tests:** kein Überstimmen. Falsche Testfrage korrigieren und neu beantragen.
3. **Umfang:** alle bestehenden Fragen des Agenten, Ausgangsstand zwischengespeichert, höchstens fünf Läufe am Tag.
4. **Gemeinsame Kennung:** Empfehlung Korrekturen und Neustart erlauben, weil fallbezogen, befristet und sichtbar.
   Codex empfiehlt dort nur Lesen und Regelanträge.
