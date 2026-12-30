"""Der Stapel im Leitstand: Reihenfolge, Ansichten nach Rolle und Vertretung (nur Rechnen, kein Netz, keine Dateien).

Ein Stapel statt mehrerer Listen: die wichtigste Karte liegt oben, was liegen bleibt, rutscht nach ein paar Tagen vor.

Ansichten (daten/leitstand/benutzer.json, Feld "ansicht" je Person):
- geschaeftsfuehrung: sieht und entscheidet alles.
- verwaltung: derselbe Stapel ohne Ankauf, Finanzen und Personal. Im Stapel liegt nur, was sie entscheiden darf.

Zustaendig (wer entscheidet):
- Geschaeftsfuehrung: verborgene Bereiche, Vertraege, Betraege ueber "grenze_euro".
- Verwaltung: der Rest (Mieter, Haeuser, Schaeden vor Ort, Uebergaben, Termine).

Vertretung in beide Richtungen, damit nichts liegen bleibt:
- Verwaltung antwortet "tage_verwaltung" Tage nicht: die Karte rueckt bei der Geschaeftsfuehrung nach vorne.
- Geschaeftsfuehrung antwortet "tage_geschaeftsfuehrung" Tage nicht UND die Karte ist dringend: die Verwaltung darf
  entscheiden, auch ueber der Grenze. Ausgenommen sind verborgene Bereiche und "nie_abgeben" (Kuendigung,
  Mieterhoehung, Kaution): die warten immer auf die Geschaeftsfuehrung.

Im Zweifel gilt die engere Auslegung: unbekannte Ansicht = Verwaltung, unbekannter Agent = Geschaeftsfuehrung.
Alle Werte lassen sich in daten/leitstand/stapel.json ueberschreiben (Schluessel wie in STANDARD).
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

GF, VERWALTUNG = "geschaeftsfuehrung", "verwaltung"
ANSICHTEN = {GF: "Geschäftsführung", VERWALTUNG: "Verwaltung"}
HAUS = "Haus und Mieter"

STANDARD = {
    "grenze_euro": 500,
    "tage_verwaltung": 3,
    "tage_geschaeftsfuehrung": 2,
    "tage_liegt": 3,
    "stunden_agent": 24,
    # Gefahr fuer Menschen oder Haus: kuerzere Frist bis zur Vertretung in Stunden. 0 = keine Ausnahme, es gelten die Tage oben.
    "stunden_gefahr": 0,
    # Ab wann die Uhr fuer die Vertretung laeuft (JJJJ-MM-TT oder mit Uhrzeit), damit ein Altbestand nicht sofort wandert.
    "vertretung_ab": "",
    "portion": 10,
    # Agent -> Ansicht, zu der seine Karten gehoeren. Fehlt ein Agent hier, sieht ihn nur die Geschaeftsfuehrung.
    "agenten": {},
    # Fuer die Verwaltung unsichtbar. Wortanfaenge, gross und klein egal; "=" davor heisst: nur das ganze Wort,
    # "~" davor: nur im Titel, Vorschlag und in den Optionen (in der Lage steht das Wort oft nur nebenbei).
    "verborgen": {
        "Ankauf": ["ankauf", "exposé", "expose", "makler", "notar", "kaufvertrag", "kaufpreis", "kaufangebot",
                   "~grundbuch", "grunderwerb", "due diligence"],
        "Finanzen": ["~=bank", "~=banken", "hausbank", "darlehen", "=kredit", "=kredite", "kreditvertr", "finanzierung",
                     "umschuldung", "zinsbindung", "tilgung", "steuerberat", "finanzamt", "umsatzsteuer", "jahresabschluss", "gewerbesteuer", "beleihung"],
        "Personal": ["=gehalt", "gehaltsa", "gehaltse", "gehälter", "arbeitsvertrag", "lohnabrechnung", "krankmeldung", "personalakte"],
    },
    # Ein verborgenes Wort zaehlt nicht, wenn eines dieser Woerter im Text steht (Versicherungsmakler ist kein Ankauf).
    "ausnahmen": {"makler": ["versicherung", "police", "haftpflicht"]},
    # Gefahr fuer Menschen oder Haus: liegt vor jeder Rechnung, wenn der Agent die Karte als dringend meldet.
    "gefahr": ["gefahr", "gasleck", "gasgeruch", "gasleitung", "gasaustritt", "nullleiter", "stromschlag", "stromausfall",
               "kein strom", "rohrbruch", "wasserrohrbruch", "wasserschaden", "heizungsausfall", "heizung ausgefallen",
               "ohne heizung", "keine heizung", "brand", "einsturz", "absturz", "entstördienst", "kohlenmonoxid", "co-wert"],
    # Sichtbar, aber Sache der Geschaeftsfuehrung (Geld und Vertraege).
    "vertraege": ["mietvertrag", "vertragsänderung", "vertragsabschluss", "nachtrag zum", "aufhebungsvertrag",
                  "wartungsvertrag", "versorgungsvertrag", "rahmenvertrag"],
    # Wandert nie in die Vertretung und laesst sich nicht wegwischen, nur bewusst antippen.
    "nie_abgeben": ["kündigung", "kündigen", "gekündigt", "mieterhöhung", "miete erhöhen", "mieten erhöhen", "indexmiete",
                    "staffelmiete", "kaution"],
    # Betraege auf solchen Karten sind keine Ausgabe (Bescheinigung ueber 900 €, Zaehlerstand): sie machen sie nicht zur Chefsache.
    "geld_egal": ["mietbescheinigung", "wohnungsgeberbestätigung", "zählerfoto", "zählerstand", "zählerstände"],
}

BETRAG_RE = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+|\d{1,9})(?:,(\d{1,2}|-+))?\s*(?:(Mio|Tsd|T)\.?\s*)?(?:€|EUR\b|Euro\b)", re.I)
BETRAG_VORNE_RE = re.compile(r"(?:€|\bEUR)\s*(\d{1,3}(?:\.\d{3})+|\d{1,9})(?:,(\d{1,2}))?(?![\d])", re.I)
FRIST_RE = re.compile(r"\b(?:\w*frist\w*|bis(?:\s+zum|\s+spätestens|\s+einschließlich)?|spätestens|fällig\w*|notartermin|termin|"
                      r"besichtigung|übergabe|ablauf)\b[^\d\n]{0,18}(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})?(?!\d)", re.I)
MITTERNACHT = timedelta(hours=1)  # deutsche Zeit grob: reicht fuer "heute" und "morgen", ohne Zeitzonen-Datenbank


def regeln(roh: dict | None) -> dict:
    """Standard mit den Werten aus stapel.json. Unbrauchbare Werte werden uebergangen, nie uebernommen."""
    r = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v) for k, v in STANDARD.items()}
    for k, v in (roh if isinstance(roh, dict) else {}).items():
        if k in ("agenten", "verborgen", "ausnahmen") and isinstance(v, dict):
            if k == "agenten":
                r[k] = {str(a): str(z) for a, z in v.items()}
            else:
                r[k].update({str(b): [str(w).lower() for w in ws] for b, ws in v.items() if isinstance(ws, list)})
        elif k == "vertretung_ab" and _zeit(v):
            r[k] = str(v)
        elif k in ("vertraege", "nie_abgeben", "gefahr", "geld_egal") and isinstance(v, list):
            r[k] = [str(w).lower() for w in v]
        elif isinstance(STANDARD.get(k), int) and isinstance(v, (int, float)) and not isinstance(v, bool) \
                and (v > 0 or k == "stunden_gefahr" and v == 0):
            r[k] = v
    return r


def _zeit(s) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def text_von(k: dict) -> str:
    """Alles, was auf der Karte steht, fuer jede Kartenart (Entscheidung, Mail-Entwurf, Freigabe)."""
    teile = [k.get(f) or "" for f in ("titel", "lage", "vorschlag", "betrag", "frist", "betreff", "text", "argumente")]
    return " \n".join([str(t) for t in teile] + [str(o.get("text", "")) for o in k.get("optionen") or []])


def kern_von(k: dict) -> str:
    """Worum es geht: Titel, Vorschlag und Optionen, ohne die Lage. Dort steht oft Beiwerk ("laut Mietvertrag")."""
    if k.get("_art") == "freigabe":
        return text_von(k)
    return " \n".join([str(k.get(f) or "") for f in ("titel", "vorschlag", "betreff")]
                      + [str(o.get("text", "")) for o in k.get("optionen") or []])


def _wort(text: str, woerter: list) -> str:
    """Erstes Wort der Liste, das im Text am Wortanfang steht ("=bank" nur als ganzes Wort, nicht "Bankverbindung").
    Mailadressen und Webseiten zaehlen nicht (ankauf@firma.de ist noch kein Ankauf)."""
    text = ADRESSE_RE.sub(" ", text)
    for w in woerter:
        ganz = w.startswith("=")
        if re.search(r"(?<!\w)" + re.escape(w.lstrip("=")) + (r"(?!\w)" if ganz else ""), text, re.I):
            return w.lstrip("=")
    return ""


def betrag(text: str) -> float:
    """Hoechster Euro-Betrag im Text, sonst 0. Mehr als 100 Mio. ist ein Lesefehler und zaehlt nicht."""
    werte = []
    for m in BETRAG_RE.finditer(text or ""):
        w = float(m.group(1).replace(".", ""))
        if m.group(2) and m.group(2).isdigit():
            w += float(m.group(2)) / 10 ** len(m.group(2))
        w *= {"mio": 1_000_000, "tsd": 1000, "t": 1000}.get((m.group(3) or "").lower(), 1)
        werte.append(w)
    for m in BETRAG_VORNE_RE.finditer(text or ""):
        werte.append(float(m.group(1).replace(".", "")) + (float(m.group(2)) / 10 ** len(m.group(2)) if m.group(2) else 0))
    return max([w for w in werte if w <= 100_000_000], default=0.0)


ADRESSE_RE = re.compile(r"[\w.+-]+@[\w.-]*|\b(?:[\w-]+\.)+(?:de|net|com|org|eu|info)\b", re.I)
ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
DATUM_RE = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4}|\d{2})\b")


def frist_von(k: dict, karte_vom: datetime) -> date | None:
    """Frist der Karte. Die Zeile "Frist:" gewinnt mit vollem Datum, auch wenn es schon vorbei ist, sonst zaehlt der Text."""
    m = DATUM_RE.search(ISO_RE.sub(r"\3.\2.\1", str(k.get("frist") or "")))
    if m:
        try:
            return date(int(m.group(3)) + (2000 if len(m.group(3)) == 2 else 0), int(m.group(2)), int(m.group(1)))
        except ValueError:
            pass
    return frist("Frist " + str(k.get("frist") or ""), karte_vom) or frist(text_von({**k, "frist": ""}), karte_vom)


def frist(text: str, karte_vom: datetime) -> date | None:
    """Naechstes Datum, das mit Frist, bis, spaetestens, faellig oder Termin genannt ist. Weit weg oder lange vorbei zaehlt nicht."""
    bezug, treffer = (karte_vom + MITTERNACHT).date(), []
    for m in FRIST_RE.finditer(ISO_RE.sub(r"\3.\2.\1", text or "")):
        tag, monat, jahr = int(m.group(1)), int(m.group(2)), m.group(3)
        jahre = [int(jahr) + (2000 if len(jahr) == 2 else 0)] if jahr else [bezug.year - 1, bezug.year, bezug.year + 1]
        for j in jahre:
            try:
                d = date(j, monat, tag)
            except ValueError:
                continue
            if -1 <= (d - bezug).days <= 120:  # vor der Karte liegende Daten sind Vorgeschichte, keine Frist
                treffer.append(d)
    return min(treffer, default=None)


def verlauf_von(k: dict) -> str:
    """Was die Karte ausserdem mitbringt: fruehere Karten, Vorgeschichte, Thread. Auch dort darf nichts Verborgenes stehen."""
    return " \n".join([str(k.get("vorgeschichte") or "")] + [str(f.get("titel") or "") for f in k.get("fruehere") or []]
                      + [str(e.get("text") or "") for e in k.get("verlauf") or []])


def einordnen(k: dict, r: dict) -> dict:
    """Bereich, Zustaendigkeit und Betrag einer Karte. Haengt nicht an der Person, die gerade schaut."""
    text, kern = text_von(k), kern_von(k)
    genannt = str(k.get("bereich") or "").strip()  # "Bereich:" auf der Karte gewinnt
    bereich = next((b for b in r["verborgen"] if b.lower() == genannt.lower()), "")
    if not bereich and not genannt:
        alles = text + " \n" + verlauf_von(k)
        bereich = next((b for b, woerter in r["verborgen"].items()
                        if _wort(alles, [w for w in woerter if w[0] != "~" and not _wort(alles, r["ausnahmen"].get(w, []))])
                        or _wort(kern, [w[1:] for w in woerter if w[0] == "~"])), "")
    verborgen = bool(bereich) or r["agenten"].get(k.get("agent", "")) != VERWALTUNG
    # Anzeige: der Betrag, um den es geht (Feld "Betrag:", sonst Titel, sonst Vorschlag, sonst Lage).
    # Zustaendigkeit: ohne das Feld "Betrag:" zaehlt der hoechste Betrag auf der Karte, im Zweifel also die Geschaeftsfuehrung.
    fest = betrag(str(k.get("betrag") or ""))
    geld = fest or betrag(str(k.get("titel") or "")) or betrag(kern) or betrag(text)
    nie = bool(_wort(text, r["nie_abgeben"]))
    ausgabe = fest or (0 if _wort(str(k.get("titel") or ""), r["geld_egal"]) else betrag(text))
    gf = verborgen or ausgabe > r["grenze_euro"] or bool(_wort(kern, r["nie_abgeben"] + r["vertraege"]))
    return {"bereich": bereich or genannt[:40] or (ANSICHTEN[GF] if verborgen else HAUS), "verborgen": verborgen,
            "nie_abgeben": nie or verborgen, "wischen": not nie and k.get("_art", "karte") == "karte",
            "betrag_euro": geld, "gefahr": bool(_wort(kern, r["gefahr"])), "zustaendig": GF if gf else VERWALTUNG}


def euro(w: float) -> str:
    return f"{w:,.0f}".replace(",", ".") + " €"


def _tage(n: int, endung: str = "Tagen") -> str:
    return "1 Tag" if n == 1 else f"{n} {endung}"


def bewerten(k: dict, ansicht: str, r: dict, jetzt: datetime) -> dict:
    """Punkte und Gruende einer offenen Karte in einer Ansicht. Mehr Punkte = weiter oben.

    Frisch und dringend liegt immer vor allem, was nur liegen geblieben ist (das endet bei 95 Punkten).
    """
    e = einordnen(k, r)
    seit = _zeit(k.get("wartet_seit")) or _zeit(k.get("zeit")) or jetzt
    tage = max(0.0, (jetzt - seit).total_seconds() / 86400)
    dringend = bool(k.get("dringend"))
    punkte, gruende = 0.0, []

    ab = _zeit(r["vertretung_ab"])
    still = min(tage, max(0.0, (jetzt - ab).total_seconds() / 86400)) if ab else tage  # so lange haette jemand antworten koennen
    eilig = dringend and e["gefahr"] and r["stunden_gefahr"] and still * 24 >= r["stunden_gefahr"]
    vertretung = ""
    if e["zustaendig"] == VERWALTUNG and (still >= r["tage_verwaltung"] or eilig):
        vertretung = GF
    elif e["zustaendig"] == GF and dringend and (still >= r["tage_geschaeftsfuehrung"] or eilig) and not e["nie_abgeben"]:
        vertretung = VERWALTUNG
    entscheidbar = ansicht == GF or (not e["verborgen"] and (e["zustaendig"] == VERWALTUNG or vertretung == VERWALTUNG))

    if dringend:
        frisch = (jetzt - (_zeit(k.get("zeit")) or seit)).total_seconds() < 86400
        punkte += 160 if frisch else 100
        gruende.append({"art": "dringend", "text": "Gefahr, dringend" if e["gefahr"] else "Dringend"})
        punkte += 500 if e["gefahr"] else 0  # mehr, als alles andere zusammen ergibt
    if k.get("wichtig"):
        punkte += 60
        gruende.append({"art": "wichtig", "text": "Wichtig"})
    f = frist_von(k, _zeit(k.get("zeit")) or jetzt)
    if f:
        rest = (f - (jetzt + MITTERNACHT).date()).days
        if rest <= 7:
            # Heute und morgen zaehlt mehr als eine alte dringende Karte: danach ist es zu spaet.
            punkte += 25 if rest < -3 else 60 if rest < 0 else 110 if rest == 0 else 90 if rest == 1 else 40 if rest <= 3 else 15
            wann = (f"Frist seit {f:%d.%m.} vorbei" if rest < 0 else "Frist heute" if rest == 0 else "Frist morgen" if rest == 1
                    else f"Frist {f:%d.%m.}")
            gruende.append({"art": "frist", "text": wann})
    if e["betrag_euro"] >= 100:
        w = e["betrag_euro"]
        punkte += 55 if w >= 25_000 else 40 if w >= 5000 else 25 if w >= 1000 else 15 if w >= 500 else 5
        gruende.append({"art": "geld", "text": euro(w)})
    nachgerueckt = 30 if ansicht == GF and vertretung == GF else 0
    if tage >= r["tage_liegt"] or nachgerueckt:
        liegt = 45 + 10 * max(0, tage - r["tage_liegt"]) + nachgerueckt
        punkte += min(liegt, 80 if dringend else 95)
        if not (ansicht == GF and vertretung == GF):  # sonst steht es dort schon
            gruende.append({"art": "liegt", "text": f"Liegt seit {_tage(int(tage))}"})
    if k.get("status") == "antwort":
        punkte += 20
        gruende.append({"art": "antwort", "text": "Antwort ist da"})
    if k.get("_art") in ("entwurf", "freigabe"):
        punkte += 30  # fertig vorbereitet, es fehlt nur noch das Ja

    if ansicht == GF and e["zustaendig"] == VERWALTUNG:
        if vertretung:
            gruende.append({"art": "vertretung", "text": f"Verwaltung hat {_tage(int(still), 'Tage') if still >= 1 else 'noch'} nicht geantwortet"})
        elif not (dringend and e["gefahr"]):
            punkte -= 40
    if ansicht == VERWALTUNG and vertretung == VERWALTUNG:
        punkte += 30
        gruende.append({"art": "vertretung", "text": "Vertretung Geschäftsführung"})

    return {**e, "punkte": round(punkte, 1), "gruende": gruende, "vertretung": vertretung, "entscheidbar": entscheidbar,
            "tage": round(tage, 1)}


def wartet(k: dict) -> bool:
    if k.get("_art") == "entwurf":
        return k.get("stand") == "wartet" and not k.get("entschieden")
    return k.get("stand") == "wartet" if k.get("_art") == "freigabe" else True


def _wartet_auf_agent(k: dict, r: dict, jetzt: datetime) -> bool:
    """Rueckfrage gestellt: die Karte liegt beim Agenten. Schweigt er zu lange, kommt sie zurueck in den Stapel."""
    if k.get("status") != "rueckfrage":
        return False
    letzte = next((_zeit(e.get("zeit")) for e in reversed(k.get("verlauf") or []) if e.get("art") == "mensch"), None)
    return letzte is None or (jetzt - letzte).total_seconds() < r["stunden_agent"] * 3600


ARTEN = (("offen", "karte"), ("entwuerfe", "entwurf"), ("nahaus", "freigabe"), ("kalender", "freigabe"), ("browser", "freigabe"))


def fuer_ansicht(lage: dict, ansicht: str, r: dict, jetzt: datetime | None = None, spaeter: dict | None = None) -> dict:
    """Kopie der Lage fuer eine Ansicht: Verborgenes ist weg (nicht nur ausgeblendet), dazu "stapel" in fester Reihenfolge.

    "stapel" enthaelt nur Verweise {id, art, ...}; die Karten selbst stehen wie bisher in offen, entwuerfe, nahaus usw.
    im_stapel = diese Ansicht kann jetzt entscheiden. Der Rest folgt danach und steht nur in der Liste.
    """
    jetzt = jetzt or datetime.now(timezone.utc)
    spaeter = spaeter or {}
    aus, stapel = dict(lage), []
    for feld, art in ARTEN:
        sichtbar = []
        for k in lage.get(feld) or []:
            voll = {**k, "_art": art}
            b = bewerten(voll, ansicht, r, jetzt)
            if ansicht != GF and b["verborgen"]:
                continue
            sichtbar.append(k)
            if not wartet(voll):
                continue
            bis = _zeit(spaeter.get(k.get("id", ""), ""))
            beim_agenten = _wartet_auf_agent(voll, r, jetzt)
            stapel.append({"id": k.get("id", ""), "art": art, "quelle": feld, "beim_agenten": beim_agenten,
                           "spaeter": bis.isoformat() if bis and bis > jetzt else "",
                           "im_stapel": b["entscheidbar"] and not beim_agenten,
                           **{x: b[x] for x in ("punkte", "gruende", "bereich", "zustaendig", "vertretung", "entscheidbar",
                                                "nie_abgeben", "wischen", "betrag_euro")}})
        if feld in lage:
            aus[feld] = sichtbar
    zeiten = {k.get("id"): str(k.get("wartet_seit") or k.get("zeit") or "") for f, _ in ARTEN for k in lage.get(f) or []}
    stapel.sort(key=lambda s: (not s["im_stapel"], bool(s["spaeter"]), -s["punkte"], zeiten.get(s["id"], ""), s["id"]))
    rang = {(s["quelle"], s["id"]): i for i, s in enumerate(stapel)}
    if "offen" in lage:
        aus["offen"] = sorted(aus["offen"], key=lambda k: rang[("offen", k.get("id", ""))])
    if ansicht != GF:
        for feld in ("erledigt", "wiedervorlagen"):
            if feld in lage:
                aus[feld] = [k for k in lage[feld] or [] if not einordnen(k, r)["verborgen"]]
    aus.update({"stapel": stapel, "ansicht": ansicht, "ansicht_name": ANSICHTEN[ansicht], "portion": int(r["portion"])})
    return aus


# ---------------------------------------------------------------- Verlauf der Karte in Stichpunkten

DATUM_VORNE_RE = re.compile(r"^(\d{1,2}\.\d{1,2}\.(?:\d{2,4})?)\s*[:,]?\s*(.+)$")


def kurz(text: str, laenge: int = 110) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    t = re.sub(r"^Entscheidung:\s*", "", t)
    return t if len(t) <= laenge else t[:laenge].rsplit(" ", 1)[0].rstrip(",.;:") + " …"


def chronik(k: dict) -> list:
    """Was bisher geschah, aeltestes zuerst: Vorgeschichte des Agenten ("Verlauf:" auf der Karte), fruehere Karten
    desselben Vorgangs, diese Karte, Nachrichten im Thread. Gleiche Meldungen hintereinander werden zusammengefasst."""
    aus = []
    for p in [x.strip() for x in str(k.get("vorgeschichte") or "").split(" · ") if x.strip()]:
        m = DATUM_VORNE_RE.match(p)
        aus.append({"datum": m.group(1) if m else "", "zeit": "", "wer": "", "text": kurz(m.group(2) if m else p)})
    for f in sorted(k.get("fruehere") or [], key=lambda x: x.get("zeit", "")):
        aus.append({"datum": "", "zeit": f.get("zeit", ""), "wer": k.get("agent_name", ""), "text": kurz(f.get("titel", ""))})
    aus.append({"datum": "", "zeit": k.get("zeit", ""), "wer": k.get("agent_name", ""),
                "text": f"{k.get('agent_name') or 'Agent'} legt diese Karte vor"})
    for e in k.get("verlauf") or []:
        aus.append({"datum": "", "zeit": e.get("zeit", ""), "wer": e.get("wer", ""),
                    "text": ("Rückfrage: " if e.get("rueckfrage") else "")
                    + kurz(re.sub(r"(?i)^r(ü|ue)ckfrage\s*:?\s*", "", e.get("text", "")))})
    knapp: list = []
    for e in aus:
        if knapp and knapp[-1]["wer"] == e["wer"] and knapp[-1]["text"].lower() == e["text"].lower():
            knapp[-1]["mal"] += 1
            knapp[-1]["zuletzt"] = e["zeit"]
        else:
            knapp.append({**e, "mal": 1, "zuletzt": ""})
    return knapp
