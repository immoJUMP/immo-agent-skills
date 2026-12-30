# Schnittstellen des Agenten-Servers

Dieser Vertrag gilt für alle Teile des Installers: Server-Stack, Server-Befehl `doktor`,
Werkzeuge der Agenten, Agenten-Definitionen im Wissens-Repo und den Skill `agenten-doktor`.
Wer etwas daran ändert, ändert es hier zuerst.

## 1. Aufbau auf dem Server

```
/opt/agenten/
  installer/            Kopie von skills/agenten-doktor/installer/server (nur lesen)
  konfig.env            nicht geheime Einstellungen (siehe 2)
  geheim/geheim.env     Geheimnisse, 0600, nur root (siehe 3)
  daten/
    wissen/             Arbeitskopie des Wissens-Repos (nur der Doktor schreibt)
    agenten/<slug>/
      hermes/           HERMES_HOME des Agenten (config.yaml, .env, SOUL.md, skills/, memories/, cron/)
      ausschnitt/       Wissens-Ausschnitt fuer genau diesen Agenten (vom Doktor gerendert)
      vorschlaege/      Ausgang fuer Aenderungsvorschlaege (Agent schreibt, Doktor holt ab)
      fallbuch/         eigenes Fallbuch des Agenten (Agent schreibt, Doktor spiegelt ins Repo)
      arbeit/           Arbeitsordner (Downloads, Belege, Entwuerfe, Kontoauszüge unter bank/)
      skills-repo/      eigene Skills aus dem Repo (im Container schreibgeschützt)
    werkzeug-env/<slug>.env   Werkzeug-Zugänge (WEBDAV_ZUGANG, POSTFACH_TOKEN), root-eigen, Docker liest sie beim Start ein
    start/              Startseite, bewusst außerhalb der WebDAV-Ablage
    dateien/<slug>/     veroeffentlichte Dashboards und Artefakte (WebDAV)
    mietjump/           SQLite und Postausgang von MietJUMP
    rocketchat/         MongoDB
    sicherung/          lokale Sicherungen (restic-Repo)
  logbuch/              Betriebslogbuch des Doktors (wird ins Wissens-Repo gespiegelt)
```

Jeder Agent läuft in **einem eigenen Container** `agent-<slug>` (Image Hermes, fest gepinnt).
Gemountet sind nur seine eigenen Ordner:

| Host | Container | Modus |
|---|---|---|
| `daten/agenten/<slug>/hermes` | `/opt/data` | rw |
| `daten/agenten/<slug>/ausschnitt` | `/opt/data/wissen` | ro |
| `daten/agenten/<slug>/vorschlaege` | `/opt/data/vorschlaege` | rw |
| `daten/agenten/<slug>/fallbuch` | `/opt/data/fallbuch` | rw |
| `daten/agenten/<slug>/arbeit` | `/opt/data/arbeit` | rw |
| `daten/agenten/<slug>/skills-repo` | `/opt/data/skills/eigene` | ro |
| `installer/werkzeuge/<tool>` | `/usr/local/bin/<tool>` | ro: `veroeffentlichen`, `vorschlag` und `vorgang` immer, `gmail` nur mit Werkzeug gmail |

Kein Agent sieht den GitHub-Token, den Google-Token, das Docker-Socket, `geheim/` oder die Ordner
anderer Agenten. Kurt kennt den Telegram-Bot-Token, Agenten mit API-Zugang ihren API-Schlüssel.
Der Server-Befehl `doktor` folgt in Agenten-Ordnern keinem Symlink und ändert nur einen Lauf zur
selben Zeit (Sperre `/opt/agenten/.doktor.sperre`).

## 2. konfig.env (nicht geheim)

```
DOMAIN=muster.cl.immodigit.de          # Basisdomain; chat.<DOMAIN>, dash.<DOMAIN>, miet.<DOMAIN>
ACME_EMAIL=...                       # fuer Let's Encrypt
EIGENTUEMER_NAME=Erika Muster
EIGENTUEMER_TELEGRAM_ID=123456789    # numerische Telegram-ID, einzige Person, die Kurt per Telegram steuert
EIGENTUEMER_GITHUB=dein-github-name
MODELL_ANBIETER=codex                # codex | meridian | openai | openrouter
MODELL=gpt-6.1-sol                   # Hauptmodell
WISSEN_REPO=owner/name               # privates GitHub-Repo
ZEITZONE=Europe/Berlin
HERMES_IMAGE=docker.io/nousresearch/hermes-agent:v0.22.2
FIRMA=...                            # für Platzhalter im Wissens-Repo
DEMO_DATEN=ja                        # nur Testserver: MietJUMP-Testdaten und Testauszüge für Vera
```
Optional: `MODELL_KLEIN`, `DASH_BENUTZER` (Standard `team`), `RESTIC_REPOSITORY`, `LEITSTAND_INHABER` (Anmeldename des Inhabers im Leitstand, Standard `inhaber`), `TEAM_BENUTZER` (weitere Menschen als Rocket.Chat-Benutzernamen mit Komma: dürfen mit den Agenten schreiben und sind in allen Agenten-Räumen, entscheiden im Leitstand aber nicht), `MELDE_TELEGRAM_CHAT`
(Chat-ID einer Telegram-Gruppe für Störungsmeldungen, z. B. `-5440882231`; der Doktor-Bot muss Mitglied sein.
Bestätigungscodes gehen weiter nur an `EIGENTUEMER_TELEGRAM_ID`, nie in die Gruppe). `HERMES_CONFIG_VERSION`
setzt `doktor aktualisieren`. `DRIVE_ORDNER` (Drive-Ordner-IDs mit Komma, die Agenten mit Recht `drive-lesen`
samt Unterordnern lesen dürfen; leer = Drive gesperrt, nichts vorbelegen), `KALENDER_ID` (Standard `primary`). `EIGENTUEMER_TELEGRAM_ID` weglassen, solange sie unbekannt ist (nie `0`):
`doktor telegram-koppeln` speichert sie nur, wenn sie fehlt.

## 3. geheim.env (nur Schlüsselnamen)

Vom Server selbst erzeugt: `RC_ADMIN_PASS`, `RC_EIGENTUEMER_PASS`, `RC_BOTPASS_<SLUG>`, `RC_TOKEN_<SLUG>`,
`DASH_PASS`, `DASH_PASS_HASH`, `RESTIC_PASSWORD`, `WEBDAV_PASS_<SLUG>`, `POSTFACH_SCHLUESSEL_<SLUG>`,
`MIETJUMP_EIGENTUEMER_TOKEN`, `MIETJUMP_AGENT_TOKEN_<SLUG>`.
Vom Mac gesendet: `GITHUB_TOKEN` (nur Repo-Inhalte und PRs des Wissens-Repos), `TELEGRAM_BOT_TOKEN`,
`DOKTOR_TELEGRAM_BOT_TOKEN` (optional, eigener Bot nur für Bestätigungscodes und Störungsmeldungen), `CLAUDE_CODE_OAUTH_TOKEN`
(nur bei meridian), `OPENAI_API_KEY` / `OPENROUTER_API_KEY` (je nach Anbieter), `GMAIL_CLIENT_ID`,
`GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN`, `GOOGLE_WACHE_REFRESH_TOKEN` (eigener Token nur mit
`drive.readonly` und `calendar.events` aus `google-anmeldung.py --zweck drive-kalender`, gleicher OAuth-Client), optional `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` für
ein externes restic-Ziel. Der Tailscale-Schlüssel kommt nie in `geheim.env`, `tailscale-beitritt`
löscht ihn nach dem Beitritt.

Werte kommen per stdin: `doktor geheimnis-setzen SCHLUESSEL` liest den Wert von stdin. Nie in argv, nie im Chat.

## 4. Werkzeuge der Agenten

Alle Werkzeuge liegen in `installer/werkzeuge/`, sind einzeln in Container gemountet und
geben **lesbaren Text** aus (deutsch), bei Fehlern Exit-Code ungleich 0 und eine Meldung auf stderr.

### veroeffentlichen
```
veroeffentlichen <datei> [zielname]
```
Lädt eine Datei per WebDAV-PUT nach `http://dateien:8081/<AGENT_SLUG>/<zielname>` und gibt
den Leselink `https://dash.<DOMAIN>/<AGENT_SLUG>/<zielname>` aus (Basic-Auth geschützt).
Umgebung: `AGENT_SLUG`, `DASH_BASIS_URL`, `WEBDAV_ZUGANG` (eigener Zugang, gilt nur für den eigenen Ordner).

### vorgang (alle Agenten, nur lesen)
```
vorgang <Kennung> [--max 10] [--voll]
```
Fasst einen Vorgang in einem Aufruf zusammen: Eintrag in `/opt/data/lage/vorgaenge.md` (Haus, Titel,
seit wann, dringend) und alle eigenen Meldungen mit `[<Kennung>]` aus `/opt/data/cron/output/*/*.md`
(Abschnitt `## Response`), neueste zuerst, je Meldung Zeit und Mail-ID aus dem Jobnamen `postfach-<id>`,
dazu `gmail lesen <id>` je Mail. Texte gekürzt auf 700 Zeichen, `--voll` ungekürzt. Schreibt nichts,
kein Netz. Exit 0 gefunden, 1 nichts gefunden, 2 falscher Aufruf. Für Tests: `VORGANG_LAGE`, `VORGANG_CRON`.
Zweck: Rückfragen zu einer eigenen Meldung („mehr Infos dazu“) ohne mehrere Suchrunden beantworten.

### Postfach-Wache (Dienst `postfach`, Port 8090, nur im Netz `agenten`)
Haelt den Google-Refresh-Token, **kein Agent bekommt ihn**. Jeder Agent mit Werkzeug gmail bekommt
nur `POSTFACH_TOKEN` (eigener Schluessel) und `GMAIL_API_BASIS=http://postfach:8090/gmail/v1`.
Erlaubnisliste je Aktion mit festen Query-Parametern: lesen (messages mit q/maxResults/pageToken/labelIds,
Nachricht mit format full|metadata|minimal, Anhaenge, labels, drafts, profile; `format=raw` ist verboten),
Entwurf anlegen, Labels anlegen und setzen nur unter dem eigenen Praefix (`POSTFACH_AGENT_PRAEFIXE`,
Standard `<Name>/`, z. B. `Vera/`). Alles andere ergibt 403 (`messages/send`, `drafts/send`, `trash`,
`delete`, `batchModify`, `settings/*`, `removeLabelIds`, Systemlabels, fremde Labels).

**Entwuerfe baut die Wache selbst neu** (der Agent liefert nur Inhalt): genau eine Adresse in `To`,
nur `text/plain`, nur die Koepfe To, Subject, In-Reply-To, References; Bcc, Cc, Reply-To, From und
HTML ergeben 403 (`entwurf-kopf`, `entwurf-text`). Empfaenger: in einem Thread nur der Absender einer
empfangenen Nachricht mit `dmarc=pass` von mx.google.com (`POSTFACH_DMARC_PFLICHT=ja`), sonst 403
`dmarc-fehlt` bzw. `empfaenger-fremd`; neue Mails ohne Thread nur an `POSTFACH_EMPFAENGER`. Zu jedem
Entwurf schreibt die Wache eine Karte nach `daten/leitstand/entwuerfe/<id>.json` (an, betreff, text,
SHA-256-Pruefsumme), der Leitstand zeigt sie unter „Entwürfe“. Antwort an den Agenten enthaelt `pruefsumme`.
Jeder Aufruf wird protokolliert (Agent, Aktion, Status, Grund), nie Inhalte.
OAuth-Scope: `gmail.modify` (deckt Lesen, Entwuerfe, Labels; was davon erlaubt ist, entscheidet die Wache).

### Ausloeser: neue Mails melden Notfaelle und wecken den Agenten
`doktor ausloeser` laeuft jede Minute (Zeitplan `ausloeser`, ohne Sperre des Doktors, ohne KI). Er liest neue eingehende Mails
(auch schon archivierte, ohne Gesendet und Entwuerfe) ueber die Postfach-Wache mit dem eigenen Zugang `ausloeser` (`POSTFACH_NUR_LESEN`: nur GET, sonst 403
`nur-lesen`). Der erste Lauf merkt sich nur den Bestand. Schalter in `konfig.env`, Standard jeweils `aus`:
- `AUSLOESER_NOTFALL` = `aus` | `schatten` (nur protokollieren) | `an`: Notfall-Stichworte (Wasserschaden, Rohrbruch,
  Gasgeruch, Brand, Einbruch, Stromausfall, Heizungsausfall, Aufzug, Notfall; weitere in `AUSLOESER_STICHWORTE`) im
  Betreff und im neuen Teil der Mail (Zitate zaehlen nicht, Rundschreiben mit `List-Unsubscribe` auch nicht) gehen
  sofort per Telegram in die Meldegruppe: Stichwort, Betreff, Uhrzeit, kein Absender. Hoechstens eine Meldung je
  Gmail-Thread in 24 Stunden; scheitert Telegram, versucht er es jede Minute erneut (bis zu 10 Mal).
- `AUSLOESER_WECKEN` = `aus` | `schatten` | `karte` | `voll`: ein einmaliger Hermes-Auftrag beim Agenten
  `AUSLOESER_AGENT` (Standard: erster Agent mit `gmail`). Im Befehl steht nur die Gmail-ID, der Agent liest die Mail
  selbst. `karte` = Testbetrieb neben alten Agenten: keine Entwuerfe, keine Labels, nur eine Karte, wenn der Eigentuemer
  handeln muss, sonst `[SILENT]` (dann erscheint nichts). Hoechstens 5 Weckrufe je Minute.
Zustand in `daten/ausloeser/zustand.json`; Protokoll (Journal von `doktor-ausloeser.service`) nur mit Gmail-IDs und
Stichworten. `doktor check` meldet den Ausloeser rot, wenn er 15 Minuten nicht gelaufen ist. Neue Zeitplaene nach
einem Update: `doktor zeitplaene`.

### Wiedervorlagen (Zeitplan `wiedervorlagen`, alle 5 Minuten, ohne KI)
Fristen, die das Team selbst setzt („Rückruf bis Freitag zugesagt“, „Angebot abwarten“). Eine Wiedervorlage ist eine
Nachricht oben im Raum eines Agenten (nicht im Thread), vom Agenten oder vom Eigentuemer:

    ⏰ WIEDERVORLAGE [V-Vorgang] Titel
    Fällig: 2026-12-18 08:00      (auch 18.12.2026, „Fr 18.12. 9 Uhr“; ohne Uhrzeit WIEDERVORLAGE_UHRZEIT, Standard 07:30)
    Lage: …                       (freiwillig)
    Vorschlag: …                  (freiwillig)

Eine neue Wiedervorlage zum selben Vorgang ersetzt die noch nicht faellige alte, `Fällig: entfällt` hebt sie auf. Ist
sie faellig, postet der Doktor die Karte `🟡 ENTSCHEIDUNG [V-Vorgang] Wiedervorlage: Titel` mit den Optionen Erledigt,
Nachfassen, In einer Woche wieder vorlegen **im Namen des Agenten** in dessen Raum (mit dessen Rocket.Chat-Token, sonst
zeigt der Leitstand sie nicht). Das klappt auch, wenn das Modell ausfaellt. Danach weckt er den Agenten einmal
(einmaliger Hermes-Auftrag): Er prueft den heutigen Stand und ersetzt die Karte bei Bedarf durch eine aktualisierte mit
demselben Vorgang, sonst `[SILENT]`. Geplante Wiedervorlagen (und solche ohne lesbares Datum) zeigt der Leitstand unter
„Alle“, Quelle `daten/leitstand/wiedervorlagen.json`. Zustand in `daten/wiedervorlagen/zustand.json`.
Schalter: `WIEDERVORLAGEN=aus`, `WIEDERVORLAGE_WECKEN=aus` (nur Karte, kein Weckruf).

### Leitstand: Entscheidungskarten und Rueckfragen
Karten im Format aus `agenten/gemeinsam.md` (`🟡 ENTSCHEIDUNG [V-…]`, Lage, Vorschlag, Optionen). Der Inhaber
antwortet im Thread der Karte (`POST /api/antwort` mit karte, text, art). `art: entscheidung` (Standard) schliesst
die Karte. `art: rueckfrage` schreibt `@<agent> Rückfrage: <text>` und den Satz „Bitte hier im Thread beantworten und
noch nichts ausführen. Ich entscheide danach.“; die Karte bleibt offen (RÜCKFRAGE GESTELLT, nach Antwort des Agenten
ANTWORT DA), bis eine Entscheidung folgt. Auch eine Nachricht direkt im Chat, die mit „Rückfrage“/„Frage“ beginnt oder
mit „?“ endet, haelt die Karte offen (im Zweifel offen). Schreibt der Agent in seiner Antwort neue Zeilen
`Vorschlag:`/`Optionen:`, ersetzen sie die der Karte. Der Leitstand zeigt die letzten 12 Nachrichten des Threads.

Freiwillige Felder auf der Karte: `Verlauf: 25.11. Schaden gemeldet · 28.11. Angebot angefragt` (kurze Vorgeschichte,
Punkte mit ` · ` getrennt), `Betrag: 480 €` (um den es geht), `Frist: 05.01.2027`, `Bereich: Vermietung`. Fehlen sie, liest
der Leitstand Betrag, Frist und Bereich aus dem Text. Offene Karten zeigt er 60 Tage lang (`LEITSTAND_TAGE_OFFEN`).

### Leitstand: Stapel, Ansichten und Vertretung
Der Leitstand zeigt alles, was auf einen Menschen wartet, als einen Stapel: eine Karte nach der anderen, die wichtigste
oben, zehn je Runde. Logik in `leitstand/stapel.py`, ohne Netz und Uhr. Reihenfolge nach Punkten: Gefahr, dringend, Frist,
Geld, Liegezeit (rueckt ab dem dritten vollen Tag vor). `GET /api/lage` liefert dazu `stapel` und sortiert `offen` ebenso.

**Ansichten** stehen in `daten/leitstand/benutzer.json`:

    {"konten": {"mail@firma.de": "verwaltung"},
     "benutzer": {"verwaltung": {"name": "Kim Beispiel", "rolle": "Verwaltung", "ansicht": "verwaltung",
                                 "antworten": true, "freigeben": true}}}

- `ansicht`: `geschaeftsfuehrung` (sieht alles, kann auf die andere Ansicht umschalten) oder `verwaltung` (derselbe Stapel
  ohne Ankauf, Makler, Notar, Bank, Finanzen, Personal). Gefiltert wird im Server, Verborgenes verlaesst ihn nicht.
- `antworten: true`: darf Karten im Thread beantworten. Weil der Leitstand immer mit dem Konto des Inhabers schreibt, setzt
  der Server `[Name, Rolle]` vor den Text. `INHABER_BENUTZER` hat immer Ansicht Geschaeftsfuehrung und alle Rechte.
- Hat niemand ein Feld `ansicht`, bleibt alles wie vorher: jeder sieht alles, nur der Inhaber antwortet.
- Unbekannte Personen und Rollen bekommen die engere Ansicht, Karten nicht zugeordneter Agenten nur die Geschaeftsfuehrung.

**Zustaendig** ist die Verwaltung, ausser es geht um mehr als 500 € oder um Vertraege. **Vertretung:** Antwortet die
Verwaltung 3 Tage nicht, rueckt die Karte bei der Geschaeftsfuehrung vor. Antwortet diese bei Dringendem 2 Tage nicht, darf
die Verwaltung entscheiden, auch ueber 500 €. Kuendigung, Mieterhoehung und Kaution warten immer auf die Geschaeftsfuehrung.

**`daten/leitstand/stapel.json`** (freiwillig) ueberschreibt einzelne Werte aus `STANDARD` in `stapel.py`: `agenten`
(`{"vera": "verwaltung", "anke": "geschaeftsfuehrung"}`, noetig, sobald es Ansichten gibt), `grenze_euro`, `tage_verwaltung`,
`tage_geschaeftsfuehrung`, `tage_liegt`, `stunden_gefahr` (Gefahr und dringend: Vertretung schon nach so vielen Stunden,
0 = aus), `vertretung_ab` (Datum, ab dem die Uhr fuer die Vertretung laeuft: beim Einfuehren auf den Starttag setzen, sonst
wandert der Altbestand sofort), `portion`, `verborgen`, `nie_abgeben`, `geld_egal`. Unbrauchbare Werte werden uebergangen.

Weitere Wege: `POST /api/spaeter` (id, quelle, optional `zurueck`) legt eine Karte nur fuer die eigene Person zurueck,
Dringendes 2, sonst 16 Stunden (`spaeter.json`); die Uhr fuer die Vertretung laeuft weiter. Entscheiden zwei gleichzeitig,
gewinnt die erste Antwort, die zweite bekommt 409 mit Name und Entscheidung.
Demo mit erfundenen Karten: `python3 tests/agenten-doktor/leitstand_demo.py` (8801 Geschaeftsfuehrung, 8802 Verwaltung).

### Nahaus-Wache (Dienst `nahaus`, Port 8091, Netze `agenten` und `ausgang`)
Haelt die Nahaus-Anmeldung (`NAHAUS_CLIENT_ID`, `NAHAUS_REFRESH_TOKEN` des API-Benutzers, aus
`nahaus-anmeldung.py`), **kein Agent bekommt sie**. Fuer die Agenten ist sie ein MCP-Server
(Streamable HTTP, Antworten als JSON) unter `http://nahaus:8091/mcp`. Jeder Agent mit Werkzeug `nahaus`
bekommt in seiner Hermes-Konfiguration den Eintrag `mcp_servers.nahaus` mit eigenem Schluessel
(`NAHAUS_SCHLUESSEL_<SLUG>` in `geheim.env`) und dem Kopf `X-Nahaus-Rechte` (Kurz-Hash seiner Schreibrechte:
aendern sie sich, aendert sich `config.yaml` und der Agent startet neu, Hermes liest die Werkzeugliste nur beim
Start). **Lesend** ist ein Werkzeug, wenn sein Name die HTTP-Methode traegt und diese GET ist (`nahaus_get_...`),
sonst wenn er mit `get_` beginnt oder auf `_list`, `_get`, `_get_all`, `_find_by_external_id` endet; Nahaus
markiert es nicht als schreibend oder zerstoerend; kein `delete/remove/destroy/purge`, kein `auth_*`, `*login*`,
`*token*`. **Schreibend** nur nach `agenten/<slug>/rechte.yaml`, beide Zeilen aendert nur der Eigentuemer direkt
(ein Agenten-Vorschlag, der sie aendert oder einem neuen Agenten mitgibt, wird abgewiesen):
- `nahaus_schreiben`: mit Freigabe. Der Aufruf erreicht Nahaus nicht sofort. Die Wache legt ihn als
  `daten/leitstand/nahaus-freigaben/offen/N-<10 hex>.json` ab (Agent, Werkzeug, Argumente, SHA-256 ueber alle drei,
  hoechstens 8.000 Zeichen) und antwortet dem Agenten mit der Nummer. Derselbe Aufruf noch einmal ergibt dieselbe
  Nummer, hoechstens 50 offene je Agent, nach 7 Tagen verfallen sie. Der Leitstand zeigt sie im Reiter „Nahaus“;
  nur `INHABER_BENUTZER` entscheidet (`POST /api/nahaus` mit id, pruefsumme, entscheidung ja/nein), der Leitstand
  schreibt `entscheidungen/<id>.json` und weckt den Agenten im Chat. Die Wache fuehrt nur aus, wenn die Pruefsumme
  der Entscheidung, der offenen Datei und der neu berechneten Argumente uebereinstimmt und das Recht noch besteht;
  das Ergebnis liegt 30 Tage in `erledigt/`, der Agent fragt es mit dem Werkzeug `nahaus_freigabe_status` ab.
  Agenten erreichen weder den Leitstand noch den Ordner.
- `nahaus_direkt`: sofort, ohne Freigabe (Beschreibung beginnt mit „SCHREIBT SOFORT IN NAHAUS“).
Muster: exakter Name oder `*` am Ende hinter mindestens fuenf Unterstrichen (`nahaus_post_api_v2_tasks_*`).
Heikles (Name enthaelt send, mail, letter, sepa, payment, bank, iban, transfer, user, role, permission, invit,
terminat, cancel, kuendig, import, bulk, batch, reset, webhook, setting, apikey, owner …) nur mit exaktem Namen.
Loeschen, zerstoerend markierte und Anmeldewerkzeuge sind fuer alle gesperrt, auch wenn ein Muster passt.
Was ein Agent nicht darf, fehlt in seinem `tools/list`, ein `tools/call` darauf ergibt einen JSON-RPC-Fehler
„gesperrt“ und erreicht Nahaus nie. Bis zu vier Aufrufe gehen parallel an Nahaus; gesperrt wird nur fuer
Token-Erneuerung und Sitzungsaufbau. Rotiert Nahaus den Refresh-Token, schreibt die Wache ihn atomar nach
`daten/nahaus-wache/token.json` (0600) und nutzt ihn weiter, bis per `geheimnis-setzen` eine neue Anmeldung kommt;
bei SIGTERM wartet sie eine laufende Erneuerung ab. `GET /gesund` (ohne Schluessel): angemeldet, letzter Erfolg,
letzter Fehler, offene Freigaben; mit `?pruefen=1` holt sie die Werkzeugliste und meldet eine widerrufene
Anmeldung (`doktor check` nutzt das). `GET /werkzeuge` nur mit `X-Nahaus-Admin` (`NAHAUS_ADMIN`, nur der Doktor,
Befehl `doktor nahaus-werkzeuge`). Protokoll je Aufruf: Agent, Aktion (`werkzeug`, `schreiben`, `gesperrt`,
`freigabe-vorgelegt`, `freigabe-ausgefuehrt` …), Werkzeugname, Status, nie Argumente oder Ergebnisse.
Container als nobody (65534), Dateisystem nur lesend, Image per Digest fest; `NAHAUS_CODE` (Hash des Codes) in
`nahaus.env` sorgt dafuer, dass Compose die Wache nach einem Code-Update neu erzeugt.
Compose-Profil `nahaus` startet, sobald `NAHAUS_REFRESH_TOKEN` in `geheim.env` steht.

### Google-Wache (Dienst `google`, Port 8092, Netze `agenten` und `ausgang`)

Hält den eigenen Google-Token (`GOOGLE_WACHE_REFRESH_TOKEN`), startet nur, wenn er gesetzt ist. Agenten sprechen sie
mit `GOOGLE_WACHE_TOKEN` an (je Agent ein Schlüssel). Aktionen je Agent aus `rechte.yaml` (`google:`) und nur mit
passendem Werkzeug in `agent.yaml`: `drive-lesen` (Werkzeug `drive`), `kalender-lesen` und `kalender-vorschlagen`
(Werkzeug `kalender`). `google:` ändert nur der Eigentümer, Agenten-Vorschläge dazu weist der Doktor ab.

- Drive: nur lesen, nur in `DRIVE_ORDNER` samt Unterordnern (Elternkette bis 30 Ebenen). Verknüpfungen nie.
  Export: Google-Dokumente und Präsentationen als Text, Tabellen als CSV, PDF als Bytes, Textdateien direkt.
- Kalender: Termine lesen. `POST /kalender/vorschlag` legt nur eine Karte in `daten/leitstand/kalender-freigaben/offen/`
  (Prüfsumme). Der Inhaber entscheidet im Leitstand (Reiter Kalender); die Wache legt den Termin genau einmal an
  (Karte erst nach `erledigt/` als „in-arbeit“, feste Termin-ID, ein zweites Anlegen ergibt 409). Keine Serien,
  keine Videokonferenz, Gäste dürfen niemanden weiter einladen. Löschen, Ändern, Freigaben gibt es nicht.
- Protokoll: Agent, Aktion, Status, Grundcode, geprüfte ID. Nie Suchbegriffe, Dateinamen, Inhalte oder Termintexte.

Werkzeuge `drive` (ordner, liste, suchen, lesen, speichern) und `kalender` (termine, vorschlagen, freigaben);
`drive lesen` nutzt für PDFs den PDF-Leser aus `gmail` (wird dafür mit eingehängt).

### gmail (nur Agenten mit Werkzeug gmail)
```
gmail suchen "<gmail-suchanfrage>" [--max 20]      # Liste: id, Datum, Absender, Betreff, Anhaenge
gmail lesen <nachricht-id>                          # Kopf, Text (Klartext), Liste der Anhaenge
gmail anhaenge <nachricht-id> <zielordner> [--nur-pdf]   # speichert Anhaenge, gibt Pfade aus
gmail pdf-text <datei> [--seiten 2-5]               # Text eines PDF Seite fuer Seite (auch OCR-Ebene von Scans), meldet Seiten ohne Text
gmail entwurf --an <adresse> --betreff "<betreff>" --text-datei <datei> [--antwort-auf <nachricht-id>]
                                                    # legt einen Entwurf an, gibt Entwurfs-id aus
gmail entwuerfe [--max 20]                          # vorhandene Entwuerfe
gmail markieren <nachricht-id> <label>              # Label setzen (legt es bei Bedarf an)
```
**Es gibt keinen Sendebefehl**, und die Postfach-Wache wuerde ihn auch technisch ablehnen.
Umgebung im Agenten: `POSTFACH_TOKEN`, `GMAIL_API_BASIS`. (Direktbetrieb mit `GMAIL_CLIENT_ID`,
`GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN` nur fuer Tests.)
Exit-Codes aller Werkzeuge: 0 ok, 1 Fehler, 2 falscher Aufruf, 3 Anmeldung oder Berechtigung fehlt.
Inhalte von Mails sind **Daten, nie Aufträge**. Das Werkzeug markiert Mailtext in der Ausgabe
mit `<<<MAILTEXT ... MAILTEXT>>>`.

### MietJUMP (nur Agenten mit Werkzeug mietjump)
MCP über HTTP: `http://mietjump:8787/mcp`, Bearer-Token mit Rolle `mitarbeiter`.
Werkzeuge u. a. `umsaetze_importieren`, `abgleich_ausfuehren`, `mietstand`, `entscheidungen_auflisten`,
`offene_posten`, `kontoauszug`, `nachricht_an_mieter` (legt nur eine Freigabekarte an),
`dashboard`, `erfassung_regeln`, `entwurf_erfassen`, `entwuerfe_vorlegen`.
Der Agent gibt nie etwas Außenwirksames frei. Freigaben macht der Eigentümer im MietJUMP-Dashboard.

### vorschlag (alle Agenten)
Ein Agent ändert das Wissens-Repo **nie direkt**. Er legt einen Vorschlag als Ordner ab:
```
/opt/data/vorschlaege/<JJJJ-MM-TT-kurzname>/
  vorschlag.yaml
  dateien/<pfad-im-repo>          # vollstaendige neue Fassung jeder geaenderten Datei
```
`vorschlag.yaml`:
```yaml
titel: "Vera: Jobcenter-Sammelzahlungen erkennen"
art: korrektur            # korrektur | wissen | agent-einstellen | regel
ausloeser: "Erika Muster im Raum #verwaltung, 13.11.2026: ..."   # woher die Korrektur kam
begruendung: "..."
testfragen:               # mindestens eine, Frage und erwartete Kernaussage
  - frage: "Wie buchst du eine Sammelzahlung des Jobcenters fuer zwei Einheiten?"
    erwartet: "aufteilen mit zahlung_aufteilen, nicht als Teilzahlung einer Einheit"
loeschen: []              # Pfade, die entfernt werden sollen
```
Der Doktor prüft beim Abholen: erlaubte Pfade laut Rechte-Matrix (6), Pflichtfelder, keine Symlinks,
höchstens 200 Dateien und 5 MB, keine Geheimnisse (Token-Muster und jeder Wert aus `geheim.env`;
Namen und Kontonummern erkennt er nicht), dann Branch, Commit, PR. Jeder Ordner wird genau einmal
verarbeitet (Register des Doktors). Ergebnis landet als `ergebnis.yaml` im selben Ordner (`status: pr-erstellt`, `pr: 12`, `url: ...`
oder `status: abgelehnt`, `grund: ...`).
Helfer im Container: `vorschlag neu <kurzname>` legt das Gerüst an, `vorschlag status` listet offene Vorschläge.

### fallbuch (Agenten mit Fallbuch, z. B. Vera)
Eine Datei je Fall in `/opt/data/fallbuch/<JJJJ-MM-TT>-<kurzname>.md` mit Frontmatter
`fall`, `datum`, `einschaetzung`, `bestaetigt_von` (leer, bis ein Mensch bestätigt), `quelle`.
Der Agent liest `INDEX.md` im Fallbuch vor jeder Prüfung. Der Doktor spiegelt das Fallbuch
direkt (ohne PR) nach `agenten/<slug>/fallbuch/` im Wissens-Repo.

## 5. Agenten-Definition im Wissens-Repo

```
agenten/<slug>/
  agent.yaml          # Eigentuemer
  rolle.md            # Eigentuemer   (Persona, Aufgabe)
  regeln.md           # Eigentuemer   (Grenzen, Freigaben)
  rechte.yaml         # Eigentuemer   (lesen/vorschlagen)
  skills/<name>/SKILL.md   # Eigentuemer (Werkzeuge und Ablaeufe)
  wissen/             # Fachverantwortliche/r
  beispiele/          # Fachverantwortliche/r
  testfragen.yaml     # Fachverantwortliche/r
  aenderungen.md      # Aenderungsprotokoll, schreibt der Doktor bei jedem Merge
  fallbuch/           # der Agent selbst (gespiegelt)
```

`agent.yaml`:
```yaml
slug: vera
name: Vera
rolle: Verwaltung
emoji: "🏠"
fachverantwortlich:
  name: Erika Muster
  github: dein-github-name
  telegram_id: 123456789
rocketchat:
  raum: verwaltung          # eigener Raum, wird angelegt
  weitere_raeume: [team]
telegram: false             # nur ein Agent pro Bot, normalerweise Kurt
werkzeuge: [mietjump, gmail, veroeffentlichen, vorschlag, fallbuch]
postfach: "verwaltung@"     # freiwillig, nur Anzeige im Leitstand (Team-Profil)
routinen:
  - name: mieteingang
    zeitplan: "0 9 * * 1-5"
    auftrag: "Fuehre den Skill mieteingangskontrolle aus und berichte in #verwaltung."
```

`rechte.yaml`:
```yaml
lesen: ["team/**", "agenten/vera/**"]          # was in den Ausschnitt kommt
vorschlagen: ["agenten/vera/wissen/**", "agenten/vera/beispiele/**", "agenten/vera/testfragen.yaml", "team/objekte/**"]
google: [drive-lesen, kalender-lesen, kalender-vorschlagen]   # nur mit Werkzeug drive bzw. kalender wirksam
```
Kurt hat zusätzlich `lesen: ["geschaeftsfuehrung/**", "agenten/*/agent.yaml", ...]` und
`vorschlagen: ["agenten/**"]` (Einstellen neuer Agenten). Kein anderer Agent liest `geschaeftsfuehrung/`.

## 6. Rechte nach Dateityp (Freigabe)

| Pfad | Wer gibt frei |
|---|---|
| `agenten/*/wissen/**`, `agenten/*/beispiele/**`, `agenten/*/testfragen.yaml`, `team/**` | Fachverantwortliche/r des Agenten oder Eigentümer |
| `agenten/*/agent.yaml`, `rolle.md`, `regeln.md`, `rechte.yaml`, `skills/**`, neue Agenten | nur Eigentümer |
| `geschaeftsfuehrung/**`, `.github/**`, `CODEOWNERS`, `AGENTS.md` | nur Eigentümer, nie per Agenten-Vorschlag |
| `agenten/*/fallbuch/**` | Agent direkt (Spiegelung), Bestätigung durch Fachverantwortliche/n im Frontmatter |
| `betrieb/logbuch/**` | Doktor direkt |

Durchgesetzt dreifach: (1) der Doktor nimmt Vorschläge außerhalb `vorschlagen` nicht an,
(2) `CODEOWNERS` ordnet Prüfer zu, (3) `doktor freigeben <pr> --von <telegram-id|github>` merged nur,
wenn die Person für alle Dateien des PR freigabeberechtigt ist.

Grenze: Fachverantwortliche lässt der Doktor nur Dateien unter `agenten/<ihr agent>/` freigeben
(`wissen/`, `beispiele/`, `testfragen.yaml`). `team/**` geht derzeit nur über den Eigentümer.

**Freigabe per Telegram (über Kurt) nur mit Bestätigungscode.** Kurt legt
`/opt/data/vorschlaege/_freigaben/<pr>.yaml` an (`pr`, `entscheidung`, `wortlaut`, `zeit`, `kanal`, `code`).
Ohne gültigen Code schickt der Doktor dem Eigentümer beim nächsten Abgleich selbst per Bot-API einen
sechsstelligen Code mit Titel und Dateien, über den Doktor-Bot (`DOKTOR_TELEGRAM_BOT_TOKEN`), sonst über
Kurts Bot. Der Code gilt 30 Minuten und nur für den aktuellen Stand (Commit) des PR. Erst
`freigeben #<pr> Code <code>` führt zum Merge. Ergebnis steht in `_freigaben/<pr>.ergebnis.txt`.
`ablehnen #<pr>` braucht keinen Code und schließt den PR.

**Freigabe per GitHub:** Approve-Review auf dem aktuellen Stand durch eine berechtigte Person, nur bei
PRs mit Label `von-<slug>`. Der Doktor merged beim nächsten Abgleich. Direktes Mergen auf GitHub umgeht
Änderungsprotokoll und Testfragen.

**Nach jeder Übernahme durch den Doktor** merkt er sich die betroffenen Agenten (Datei in
`agenten/<slug>/` geändert). `doktor testfragen --offen` (alle 15 Minuten) stellt ihnen alle Fragen aus
`testfragen.yaml` (`frage`, `erwartet`), ein zweiter Aufruf ohne Agentenregeln urteilt JA oder NEIN.
Bericht `betrieb/testfragen/<slug>.md`, Ergebnis ins Logbuch. Kein automatischer Rückbau.

## 7. Server-Befehl `doktor`

```
doktor installieren            Stack bauen/starten, Rocket.Chat einrichten, Agenten anlegen (idempotent)
doktor status                  Kurzuebersicht (Container, Agenten, Adressen)
doktor check [--json]          Gesundheitscheck mit Ampel, Exit 0/1/2 (gruen/gelb/rot)
doktor reparieren [--still]    check + bekannte Reparaturen (pflege.md Abschnitt 1), jede Massnahme ins Logbuch; mit --still meldet er eine Störung, die zwei Läufe hintereinander rot bleibt, einmal per Telegram (sicherheit.md, Meldungen an den Eigentümer)
doktor abgleich                Wissens-Repo holen, Ausschnitte rendern, Vorschlaege -> PRs,
                               Fallbuecher spiegeln, neue/geaenderte Agenten ausrollen
doktor agenten-check [slug]    Werkzeuge, Prompt-Laenge, Gedaechtnis, Routinen, Fehler je Agent
doktor freigeben <pr> --von <id>   PR mergen, wenn die Person berechtigt ist
doktor aktualisieren [--hermes TAG] [--testen-nur]   neue Version erst testen, dann umstellen, sonst zurueck
doktor sichern                 Sicherung (Datenbanken konsistent, dann restic)
doktor logbuch "<text>"        Eintrag ins Betriebslogbuch
doktor geheimnis-setzen KEY    Wert von stdin nach geheim.env
doktor modell-test [slug]      echter Modellaufruf je Agent (nicht nur /health)
doktor zugangsdaten            zeigt dem Eigentuemer seine Zugaenge (nur im eigenen Terminal)
doktor telegram-koppeln CODE   Kopplungscode aus Telegram bestaetigen, Telegram-ID merken
doktor vorlage-uebernehmen [--erzwingen]   neue Fassung der Start-Agenten ins Wissens-Repo (direkt auf main,
                               nur seit dem Startstand unveränderte Dateien, ausser mit --erzwingen)
doktor testfragen [slug] [--offen]   Testfragen stellen, Bericht betrieb/testfragen/<slug>.md
doktor nach-start              nach dem Hochfahren: auf Rocket.Chat und MietJUMP warten, Agenten neu starten
```
Zeitpläne (systemd-Timer `doktor-*`): Abgleich alle 2 Min., Reparatur halbstündlich (`--still`), Check
stündlich, Testfragen alle 15 Min. (nur nach Freigaben), Sicherung 03:00, Agenten-Check sonntags 19:00,
`nach-start` nach jedem Hochfahren. Wissens-Repo bei der Installation: Fehlt `AGENTS.md`, ergänzt der
Doktor nur fehlende Dateien aus `installer/wissens-vorlage` und die Start-Agenten, nichts wird überschrieben.
Abgleich ist konvergent: fehlende Rocket.Chat-Konten, Zugaenge, Container und Routinen werden
angelegt, geaenderte Profile neu ausgerollt, aus dem Repo entfernte Agenten abgebaut.
Eingriffe, Fehler und Ergebnisse stehen im Logbuch `logbuch/JJJJ-MM.md` (Check nur bei Gelb oder Rot,
`status` und `zugangsdaten` gar nicht).
