"use strict";
// Der Stapel: eine Karte nach der anderen, die wichtigste oben. Reihenfolge, Gruende und Rechte kommen fertig vom Server
// (Feld "stapel" in /api/lage), hier wird nur gezeigt. Laedt vor app.js und nutzt dessen Helfer.
const SPAETER = "spaeter", ANNEHMEN = "annehmen";
const BEDENKZEIT = 5000;  // so lange laesst sich "Vorschlag annehmen" per Wisch zuruecknehmen
const weg = new Map();  // Karten, die hier gerade entschieden wurden, bis der Server es bestaetigt: Schluessel -> Zeit
let obenauf = "";  // Schluessel der Karte, die gerade oben liegt. Sie bleibt liegen, auch wenn etwas Dringenderes dazukommt.
let geschafft = 0, runde = 0;  // in dieser Runde erledigt oder zurueckgelegt; Groesse der Runde
let pause = false, gezeichnet = "";
let ansichtWunsch = sessionStorage.getItem("ansicht") || "";

const schluessel = s => `${s.quelle}:${s.id}`;
const QUELLE = { offen: "offen", entwuerfe: "entwuerfe", nahaus: "nahaus", kalender: "kalender", browser: "browser" };
function karteZu(s) {
  const k = (lage[QUELLE[s.quelle]] || []).find(x => x.id === s.id);
  return k ? { ...k, _art: s.art === "karte" ? undefined : s.art } : null;
}
function eintragZu(k) {
  return (lage.stapel || []).find(s => s.id === k.id && (s.art === "karte") === !k._art) || null;
}
// Ohne Eintrag (alte Schnittstelle, erledigte Karte) gelten allein die Rechte der Person.
const entscheidbar = k => { const s = eintragZu(k); return !s || s.entscheidbar; };
function imStapel() {
  const jetzt = Date.now();
  for (const [k, z] of weg) if (jetzt - z > 90000) weg.delete(k);
  return (lage.stapel || []).filter(s => s.im_stapel && !s.spaeter && !weg.has(schluessel(s)));
}

const S_ICON = {
  dringend: '<path d="M12 9v4"/><path d="M12 17h.01"/><path d="m21.7 18-8-14a2 2 0 0 0-3.4 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.7-3Z"/>',
  frist: '<path d="M8 2v4M16 2v4"/><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M3 10h18"/>',
  geld: '<path d="M4 10h12"/><path d="M4 14h9"/><path d="M19 6a7.7 7.7 0 0 0-5.2-2A7.9 7.9 0 0 0 6 12c0 4.4 3.5 8 7.8 8 2 0 3.8-.8 5.2-2"/>',
  liegt: '<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>',
  vertretung: '<path d="m16 3 4 4-4 4"/><path d="M20 7H4"/><path d="m8 21-4-4 4-4"/><path d="M4 17h16"/>',
  wichtig: '<path d="M12 2l3.1 6.3 6.9 1-5 4.9 1.2 6.8L12 17.8 5.8 21l1.2-6.8-5-4.9 6.9-1z"/>',
  antwort: '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/>',
  haus: '<path d="M3 10.2 12 3l9 7.2V20a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1Z"/>',
  spaeter: '<path d="m12 19-7-7 7-7"/><path d="M19 12H5"/>',
  haken: '<path d="M20 6 9 17l-5-5"/>',
};
const sSvg = n => `<svg class="i" viewBox="0 0 24 24" aria-hidden="true">${S_ICON[n]}</svg>`;

function gruendeBauen(s, hoechstens = 4) {
  const z = knoten("div", "gruende");
  (s.gruende || []).slice(0, hoechstens).forEach(g => {
    const c = knoten("span", "grund " + g.art);
    if (S_ICON[g.art]) c.innerHTML = sSvg(g.art);
    c.append(document.createTextNode(g.text)); z.append(c);
  });
  return z;
}

// "Bisher": was in diesem Vorgang schon geschah, mit Datum. Aeltere Punkte sind eingeklappt.
const TAG = iso => iso ? new Date(iso).toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit" }) + "." : "";
const tagKurz = iso => TAG(iso).replace(/\.\.$/, ".");
function bisherBauen(k) {
  const punkte = k.chronik || [];
  if (punkte.length < 2) return null;  // nur diese Karte: nichts zu erzaehlen
  const box = knoten("section", "bisher"); box.append(knoten("h4", "", "Bisher"));
  const ol = knoten("ol", "");
  const zeigen = 4, alt = Math.max(0, punkte.length - zeigen);
  punkte.forEach((p, i) => {
    const li = knoten("li", i < alt ? "alt" : "");
    li.append(knoten("time", "", p.datum || tagKurz(p.zeit)));
    const t = knoten("span", "", p.text + (p.mal > 1 ? ` (${p.mal} Mal gemeldet, zuletzt ${tagKurz(p.zuletzt)})` : ""));
    if (p.wer && p.wer !== k.agent_name) t.prepend(knoten("b", "", p.wer + ": "));
    li.append(t); ol.append(li);
  });
  box.append(ol);
  if (alt) {
    const b = knoten("button", "mehr-alt", alt === 1 ? "1 älteren Punkt zeigen" : `${alt} ältere Punkte zeigen`); b.type = "button";
    b.onclick = () => { ol.classList.add("alles"); b.remove(); };
    box.append(b);
  }
  return box;
}

// Eine Karte in voller Groesse. Knoepfe, Rueckfrage und Chat kommen aus denselben Bausteinen wie in der Liste.
function grosseKarte(s, k) {
  const el = bauen(k);
  el.classList.add("gross");
  el.dataset.schluessel = schluessel(s);
  const kopf = $(".karte-kopf", el), titel = $(".titel", el);
  kopf.before(gruendeBauen(s));
  const ort = knoten("p", "ort");
  ort.innerHTML = sSvg("haus");
  ort.append(document.createTextNode([k.objekt || s.bereich, `${k.emoji || ""} ${k.agent_name || ""}`.trim(), alter(k.zeit)].filter(Boolean).join(" · ")));
  titel.after(ort);
  const mehr = $(".mehr", el); if (mehr) { mehr.open = true; mehr.ontoggle = null; }
  const chr = k._art ? null : bisherBauen(k);
  if (chr) ($(".lage", el) || ort).after(chr);
  if (annehmbar(s, k) && !(k.optionen || []).length) { const o = $(".optionen", el); if (o) o.remove(); }  // derselbe Knopf steht unten
  const v = $(".verlauf", el);
  if (v && v.childNodes.length) {
    const d = knoten("details", "chat"); const z = v.childNodes.length;
    d.append(knoten("summary", "", z === 1 ? "Chat zu dieser Karte (1)" : `Chat zu dieser Karte (${z})`)); v.before(d); d.append(v);
    d.open = k.status === "antwort" || k.status === "rueckfrage";
  }
  return el;
}

function stapelBauen(ziel) {
  const liste = imStapel();
  if (!runde) runde = Math.min(lage.portion || 10, liste.length);
  if (!liste.length) { gezeichnet = ""; obenauf = ""; ziel.textContent = ""; ziel.append(leerBauen()); return; }
  if (pause) { gezeichnet = ""; ziel.textContent = ""; ziel.append(pauseBauen(liste.length)); return; }
  let s = liste.find(x => schluessel(x) === obenauf);
  if (!s) {
    if (obenauf && !weg.has(obenauf)) { anderswoEntschieden(obenauf); window.scrollTo({ top: 0 }); }
    s = liste[0]; obenauf = schluessel(s);
  }
  const k = karteZu(s);
  if (!k) { weg.set(schluessel(s), Date.now()); obenauf = ""; return stapelBauen(ziel); }
  const danach = liste.filter(x => x !== s);
  // Unveraendert: stehen lassen, damit beim Neuladen alle 30 Sekunden kein angefangener Text und keine Stelle verloren geht.
  const bild = JSON.stringify([s, k, danach.slice(0, 4).map(schluessel), liste.length, geschafft, runde, lage.ansicht, lage.darf_antworten,
    lage.darf_freigeben, gesendet.has(k.id)]);
  if (bild === gezeichnet && $(".stapel", ziel)) return;
  const eingabe = $(".stapel .eigene input", ziel);
  const text = eingabe && eingabe.closest("[data-schluessel]")?.dataset.schluessel === obenauf ? eingabe.value : "";
  const fokus = text && document.activeElement === eingabe;
  gezeichnet = bild;
  ziel.textContent = "";

  const w = knoten("div", "stapel");
  w.append(fortschrittBauen(liste.length));
  const buehne = knoten("div", "buehne" + (danach.length > 1 ? " drei" : danach.length ? " zwei" : ""));
  const el = grosseKarte(s, k);
  buehne.append(knoten("div", "wink links", "Später"), knoten("div", "wink rechts", "Annehmen"), el);
  w.append(buehne, leisteBauen(s, k));
  if (danach.length) w.append(danachBauen(danach.slice(0, 4), danach.length));
  ziel.append(w);
  wischenEinrichten(el, buehne, s, k);
  if (text) {
    const neu = $(".eigene input", el);
    if (neu) { neu.value = text; neu.dispatchEvent(new Event("input")); if (fokus) neu.focus(); }
  }
}

function fortschrittBauen(rest) {
  const z = knoten("div", "fortschritt");
  const nr = Math.min(geschafft + 1, runde);
  z.append(knoten("b", "", `Karte ${nr} von ${runde}`));
  if (rest > runde - geschafft) z.append(knoten("span", "", `${rest} im Stapel`));
  const b = knoten("div", "balken"); b.setAttribute("aria-hidden", "true");
  for (let i = 0; i < runde; i++) b.append(knoten("i", i < geschafft ? "voll" : i === geschafft ? "jetzt" : ""));
  z.append(b); return z;
}

const annehmbar = (s, k) => !!(s.wischen && !k._art && k.vorschlag && lage.darf_antworten && s.entscheidbar && !gesendet.has(k.id));
function leisteBauen(s, k) {
  const z = knoten("div", "stapel-leiste");
  const l = knoten("button", "rundknopf"); l.type = "button"; l.innerHTML = sSvg("spaeter"); l.append(document.createTextNode("Später"));
  l.title = "Nach hinten legen. Die Karte kommt von selbst wieder."; l.onclick = () => zurueckstellen(s);
  z.append(l);
  if (annehmbar(s, k)) {
    const r = knoten("button", "rundknopf stark"); r.type = "button"; r.title = "Vorschlag annehmen"; r.append(document.createTextNode("Annehmen"));
    r.insertAdjacentHTML("beforeend", sSvg("haken")); r.onclick = () => annehmen(s, k); z.append(r);
  } else if (!k._art && k.vorschlag && s.nie_abgeben && s.entscheidbar) {
    z.append(knoten("span", "bewusst", "Bitte auf der Karte auswählen"));
  }
  return z;
}

function danachBauen(liste, anzahl) {
  const box = knoten("section", "danach"); box.append(knoten("h4", "", "Danach"));
  liste.forEach(s => {
    const k = karteZu(s); if (!k) return;
    const b = knoten("button", "danach-karte"); b.type = "button";
    b.append(knoten("b", "", titelVon(k)), gruendeBauen(s, 2));
    b.onclick = () => { obenauf = schluessel(s); gezeichnet = ""; zeichnen(); window.scrollTo({ top: 0, behavior: "smooth" }); };
    box.append(b);
  });
  if (anzahl > liste.length) {
    const a = knoten("button", "alle-zeigen", `Alle ${anzahl + 1} ansehen`); a.type = "button";
    a.onclick = () => $(".filterknopf[data-filter=alle]").click(); box.append(a);
  }
  return box;
}

function pauseBauen(rest) {
  const z = knoten("div", "stapel-pause"); z.innerHTML = `<span class="kreis">${sSvg("haken")}</span>`;
  z.append(knoten("h3", "", `${geschafft} Karten durch.`), knoten("p", "", rest === 1 ? "Eine liegt noch im Stapel." : `Noch ${rest} im Stapel. Die wichtigsten hast du gesehen.`));
  const b = knoten("button", "knopf", `Nächste ${Math.min(lage.portion || 10, rest)}`); b.type = "button";
  b.onclick = () => { pause = false; geschafft = 0; runde = 0; zeichnen(); };
  z.append(b); return z;
}
function leerBauen() {
  const spaeter = (lage.stapel || []).filter(s => s.im_stapel && s.spaeter).length;
  const agent = (lage.stapel || []).filter(s => s.beim_agenten).length;
  const z = knoten("div", "stapel-pause"); z.innerHTML = `<span class="kreis">${sSvg("haken")}</span>`;
  z.append(knoten("h3", "", spaeter ? "Für jetzt durch." : "Alles entschieden."));
  const t = [spaeter && `${spaeter} zurückgelegt, kommt von selbst wieder`, agent && `${agent} wartet auf eine Antwort des Agenten`].filter(Boolean);
  z.append(knoten("p", "", t.length ? t.join(" · ") : "Gerade wartet nichts auf dich."));
  if (spaeter) {
    const b = knoten("button", "knopf", "Zurückgelegte ansehen"); b.type = "button";
    b.addEventListener("click", () => document.querySelector('.filterknopf[data-filter="alle"]')?.click()); z.append(b);
  }
  geschafft = 0; runde = 0;
  return z;
}

// ---- Bewegen
function naechste(s, richtung = "") {
  const el = document.querySelector(`.buehne [data-schluessel="${CSS.escape(schluessel(s))}"]`);
  weg.set(schluessel(s), Date.now());
  if (obenauf === schluessel(s)) obenauf = "";
  geschafft++;
  if (runde && geschafft >= runde && imStapel().length) pause = true;
  gezeichnet = "";
  const weiter = () => { if (filter === "stapel") { zeichnen(); window.scrollTo({ top: 0 }); } };
  if (!el || filter !== "stapel") return weiter();
  el.classList.add("fliegt", richtung === SPAETER ? "nach-links" : "nach-rechts");
  setTimeout(weiter, matchMedia("(prefers-reduced-motion:reduce)").matches ? 0 : 220);
}
function zuruecklegen(s) {  // etwas ging schief oder wurde zurueckgenommen: Karte wieder obenauf
  weg.delete(schluessel(s)); obenauf = schluessel(s); geschafft = Math.max(0, geschafft - 1); pause = false; gezeichnet = "";
  if (filter === "stapel") zeichnen();
}
function nachEntscheidung(k) {  // aus app.js, sobald der Server eine Entscheidung angenommen hat
  const s = eintragZu(k); if (!s || filter !== "stapel") return;
  if (!weg.has(schluessel(s))) naechste(s, ANNEHMEN);
}
function anderswoEntschieden(alt) {
  const id = alt.slice(alt.indexOf(":") + 1);
  const k = (lage.erledigt || []).find(x => x.id === id);
  if (k && k.mensch) melden(`„${k.titel}“ hat gerade ${k.mensch.wer || "jemand"} entschieden. Weiter mit der nächsten.`);
}

async function zurueckstellen(s, zurueck = false) {
  if (!zurueck) naechste(s, SPAETER);
  try {
    const r = await fetch("/api/spaeter", { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Leitstand": "1" }, body: JSON.stringify({ id: s.id, quelle: s.quelle, zurueck }) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.fehler || `HTTP ${r.status}`);
    if (zurueck) { s.spaeter = ""; return; }
    s.spaeter = d.bis;
    const bis = new Date(d.bis);
    meldenMit(`Zurückgelegt bis ${bis.toDateString() === new Date().toDateString() ? "heute" : "morgen"}, ${bis.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" })} Uhr.`,
      "Zurückholen", () => { s.spaeter = ""; zurueckstellen(s, true); zuruecklegen(s); });
  } catch (e) { melden(`Nicht gespeichert: ${e.message}`, true); zuruecklegen(s); }
}

// "Vorschlag annehmen" loest im Betrieb echte Schritte aus. Deshalb gibt es fuenf Sekunden zum Zuruecknehmen.
// Wird die Seite vorher geschlossen, geht die Entscheidung sofort raus, sie verschwindet nie still.
let schwebend = null;
function annehmen(s, k) {
  abschicken();
  const text = `Entscheidung: Vorschlag angenommen (${k.vorschlag}).`;
  schwebend = { s, k, text, uhr: setTimeout(abschicken, BEDENKZEIT) };
  naechste(s, ANNEHMEN);
  meldenMit(`Angenommen: ${k.titel}`, "Rückgängig", () => { if (!schwebend || schwebend.s !== s) return; clearTimeout(schwebend.uhr); schwebend = null; zuruecklegen(s); }, BEDENKZEIT);
}
function abschicken() {
  if (!schwebend) return;
  const { s, k, text, uhr } = schwebend; clearTimeout(uhr); schwebend = null;
  antworten(k, text, [], "entscheidung", () => zuruecklegen(s));
}
window.addEventListener("pagehide", abschicken);

function meldenMit(text, knopf, tun, dauer = 5000) {
  melden(text); const m = $("#meldung");
  const b = knoten("button", "meldung-knopf", knopf); b.type = "button"; b.onclick = () => { m.hidden = true; tun(); }; m.append(b);
  clearTimeout(melden.t); melden.t = setTimeout(() => (m.hidden = true), dauer);
}

// Wischen mit dem Finger: links = spaeter, rechts = Vorschlag annehmen. Maus und Tastatur nehmen die Knoepfe.
function wischenEinrichten(el, buehne, s, k) {
  let x0 = 0, y0 = 0, dx = 0, aktiv = false, quer = false;
  const rechts = annehmbar(s, k);
  el.addEventListener("pointerdown", e => {
    if (e.pointerType === "mouse" || e.target.closest("input,textarea,.entwurftext,summary")) return;
    x0 = e.clientX; y0 = e.clientY; dx = 0; aktiv = true; quer = false;
  });
  el.addEventListener("pointermove", e => {
    if (!aktiv) return;
    dx = e.clientX - x0;
    if (!quer) {
      if (Math.abs(e.clientY - y0) > 12 && Math.abs(e.clientY - y0) > Math.abs(dx)) { aktiv = false; return; }
      if (Math.abs(dx) < 12) return;
      quer = true; el.setPointerCapture(e.pointerId); el.classList.add("zieht");
    }
    const zug = dx > 0 && !rechts ? dx / 5 : dx;
    el.style.transform = `translateX(${zug}px) rotate(${zug / 28}deg)`;
    buehne.style.setProperty("--links", dx < 0 ? Math.min(1, -dx / 110) : 0);
    buehne.style.setProperty("--rechts", dx > 0 && rechts ? Math.min(1, dx / 110) : 0);
  });
  const ende = e => {
    if (!aktiv) return; aktiv = false;
    el.classList.remove("zieht"); el.style.transform = ""; buehne.style.removeProperty("--links"); buehne.style.removeProperty("--rechts");
    if (!quer || e.type === "pointercancel") return;
    el.addEventListener("click", c => { c.stopPropagation(); c.preventDefault(); }, { capture: true, once: true });
    setTimeout(() => el.dispatchEvent(new Event("click")), 0);  // Sperre wieder loesen, falls kein Klick folgt
    if (dx < -110) zurueckstellen(s);
    else if (dx > 110 && rechts) annehmen(s, k);
    else if (dx > 110 && s.entscheidbar) melden(s.nie_abgeben ? "Das entscheidest du bewusst: bitte auf der Karte auswählen." : "Bitte auf der Karte auswählen.");
  };
  el.addEventListener("pointerup", ende); el.addEventListener("pointercancel", ende);
}

// ---- Liste "Alle" und Umschalter der Ansicht
const titelVon = k => k._art === "entwurf" ? (k.betreff || "(ohne Betreff)") : k._art === "freigabe" ? freigabeTitel(k) : k.titel;
function alleBauen(ziel) {
  const alle = (lage.stapel || []).filter(s => !weg.has(schluessel(s)));
  const teile = [
    ["Im Stapel", alle.filter(s => s.im_stapel && !s.spaeter)],
    ["Zurückgelegt", alle.filter(s => s.im_stapel && s.spaeter)],
    ["Wartet auf den Agenten", alle.filter(s => s.beim_agenten)],
    ["Entscheidet die Geschäftsführung", alle.filter(s => !s.entscheidbar && !s.beim_agenten)],
  ];
  teile.forEach(([name, liste]) => {
    if (!liste.length) return;
    const h = knoten("h2", "wv-kopf", `${name} (${liste.length})`), box = knoten("div", "feld");
    liste.forEach(s => { const k = karteZu(s); if (k) box.append(eintragBauen(k)); });
    ziel.append(h, box);
  });
  if (!alle.length) ziel.append(leerBauen());
}
function ansichtZeichnen() {
  const z = $("#ansicht"); const liste = lage.ansichten || [];
  z.hidden = liste.length < 2; z.textContent = "";
  liste.forEach(a => {
    const b = knoten("button", lage.ansicht === a.id ? "aktiv" : "", a.name); b.type = "button";
    b.setAttribute("aria-pressed", lage.ansicht === a.id ? "true" : "false");
    b.onclick = () => {
      ansichtWunsch = a.id; sessionStorage.setItem("ansicht", a.id);
      obenauf = ""; geschafft = 0; runde = 0; pause = false; gezeichnet = ""; laden();
    };
    z.append(b);
  });
}
