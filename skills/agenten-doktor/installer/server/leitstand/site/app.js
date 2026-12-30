"use strict";
// Leitstand: holt /api/lage, zeigt Entscheidungskarten, schickt Antworten an /api/antwort.
const $ = (s, w = document) => w.querySelector(s);
let lage = null, filter = "matrix";
const aufgeklappt = new Set();  // Matrix: aufgeklappte Eintraege
const haeuserAuf = new Set();  // Haeuser: aufgeklappte Haeuser
const offeneDetails = new Set();  // Karten mit aufgeklappter Lage/Vorschlag (ueberlebt das Neuzeichnen)
// Karte -> Zahl der Menschen-Nachrichten im Verlauf beim Senden. Bis eine neue erscheint, zeigt die Karte "gesendet".
const gesendet = new Map();
const menschen = k => (k.verlauf || []).filter(e => e.art === "mensch").length;

function alter(iso) {
  if (!iso) return "";
  const min = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (min < 1) return "gerade eben";
  if (min < 60) return `vor ${min} Min.`;
  const std = Math.round(min / 60);
  if (std < 24) return `vor ${std} Std.`;
  const t = Math.round(std / 24);
  return t === 1 ? "gestern" : `vor ${t} Tagen`;
}

function melden(text, fehler = false) {
  const m = $("#meldung");
  m.textContent = text; m.className = "meldung" + (fehler ? " fehler" : ""); m.hidden = false;
  clearTimeout(melden.t); melden.t = setTimeout(() => (m.hidden = true), 4000);
}

// Lage/Vorschlag: Stichpunkte mit " · " getrennt werden eine Liste (Emoji vorne bleibt als Bild stehen).
function feld(el, label, text) {
  el.textContent = "";
  if (!text) { el.hidden = true; return; }
  const b = document.createElement("b"); b.textContent = label;
  const punkte = text.split(/\s+·\s+/).map(t => t.trim()).filter(Boolean);
  if (punkte.length < 2) { b.textContent += ": "; el.append(b, document.createTextNode(text)); el.hidden = false; el.classList.remove("punkte"); return; }
  const ul = document.createElement("ul");
  punkte.forEach(p => {
    const li = document.createElement("li");
    const m = p.match(/^(\p{Extended_Pictographic}(?:\uFE0F|\u200D\p{Extended_Pictographic})*)\s*(.*)$/u);
    const bild = document.createElement("span"); bild.className = "bild"; bild.textContent = m ? m[1] : "•";
    const t = document.createElement("span"); t.textContent = m ? m[2] : p;
    li.append(bild, t); ul.append(li);
  });
  el.classList.add("punkte"); el.append(b, ul); el.hidden = false;
}

function chatLink(k) {
  return lage && lage.domain ? `https://chat.${lage.domain}/group/${encodeURIComponent(k.raum)}?msg=${encodeURIComponent(k.id)}` : "#";
}

async function antworten(k, text, knoepfe, art = "entscheidung") {
  knoepfe.forEach(b => (b.disabled = true));
  try {
    const r = await fetch("/api/antwort", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Leitstand": "1" },
      body: JSON.stringify({ karte: k.id, text, art }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.fehler || `HTTP ${r.status}`);
    gesendet.set(k.id, menschen(k));
    melden(art === "rueckfrage" ? `Rückfrage an ${k.agent_name} geschickt. Die Karte bleibt offen, die Antwort erscheint hier.`
                                : `An ${k.agent_name} geschickt. Die Rückmeldung erscheint hier.`);
    setTimeout(laden, 1500);
  } catch (e) {
    melden(`Nicht gesendet: ${e.message}`, true);
    knoepfe.forEach(b => (b.disabled = false));
  }
}

function karteBauen(k) {
  const el = $("#vorlage-karte").content.firstElementChild.cloneNode(true);
  el.classList.toggle("dringend", k.dringend);
  el.classList.toggle("beantwortet", k.status === "beantwortet");
  el.classList.toggle("rueckfrage", k.status === "rueckfrage");
  el.classList.toggle("antwort", k.status === "antwort");
  $(".marke", el).textContent = { beantwortet: "BEANTWORTET", rueckfrage: "RÜCKFRAGE GESTELLT", antwort: "ANTWORT DA" }[k.status]
    || (k.dringend ? "DRINGEND" : "ENTSCHEIDUNG");
  $(".agent", el).textContent = `${k.emoji} ${k.agent_name}`;
  $(".alter", el).textContent = alter(k.zeit);
  sternEinrichten($(".stern", el), k);
  $(".titel", el).textContent = k.titel;
  $(".vorgang", el).textContent = `Vorgang ${k.vorgang}` + (k.fruehere.length ? ` · ${k.fruehere.length} frühere Karte${k.fruehere.length > 1 ? "n" : ""} zusammengefasst` : "");
  feld($(".lage", el), "Lage", k.lage);
  feld($(".vorschlag", el), k.vorschlag_neu ? "Vorschlag (neu)" : "Vorschlag", k.vorschlag);
  const mehr = $(".mehr", el);
  mehr.hidden = !k.lage && !k.vorschlag;
  $("summary span", mehr).textContent = k.lage && k.vorschlag ? "Lage und Vorschlag" : k.lage ? "Lage" : "Vorschlag";
  if (offeneDetails.has(k.id)) mehr.open = true;
  mehr.ontoggle = () => { mehr.open ? offeneDetails.add(k.id) : offeneDetails.delete(k.id); };

  if (gesendet.has(k.id) && menschen(k) > gesendet.get(k.id)) gesendet.delete(k.id);
  const unterwegs = gesendet.has(k.id);
  const darf = lage.darf_antworten && k.status !== "beantwortet" && !unterwegs;
  const knoepfe = [];
  const opt = $(".optionen", el);
  if (darf) {
    if (k.vorschlag && !k.optionen.length) {
      const b = document.createElement("button");
      b.className = "knopf"; b.textContent = "Vorschlag annehmen";
      b.onclick = () => antworten(k, `Entscheidung: Vorschlag angenommen (${k.vorschlag}).`, knoepfe);
      opt.append(b); knoepfe.push(b);
    }
    k.optionen.forEach(o => {
      const b = document.createElement("button");
      b.className = "knopf"; b.textContent = `${o.nr}) ${o.text}`;
      b.onclick = () => antworten(k, `Entscheidung: Option ${o.nr}, ${o.text}.`, knoepfe);
      opt.append(b); knoepfe.push(b);
    });
    el.querySelectorAll(".aktionen .knopf").forEach(b => { b.onclick = () => antworten(k, b.dataset.text, knoepfe); knoepfe.push(b); });
    const form = $(".eigene", el), inp = $("input", form), frage = $(".frage", form);
    knoepfe.push($("button[type=submit]", form), frage);
    // Rückfrage und Antworten erscheinen erst, wenn etwas im Feld steht.
    const leer = () => form.classList.toggle("leer", !inp.value.trim());
    inp.addEventListener("input", leer); leer();
    form.onsubmit = ev => { ev.preventDefault(); const t = inp.value.trim(); if (t) antworten(k, t, knoepfe); };
    frage.onclick = () => {
      const t = inp.value.trim();
      if (!t) { inp.focus(); melden("Schreib erst deine Frage ins Feld, dann „Rückfrage“."); return; }
      antworten(k, t, knoepfe, "rueckfrage");
    };
  } else {
    opt.remove(); $(".aktionen", el).remove(); $(".eigene", el).remove();
  }

  const v = $(".verlauf", el);
  (k.verlauf || []).forEach(e => v.append(blase(e.art, e.rueckfrage ? { ...e, wer: `${e.wer} · Rückfrage` } : e)));
  if (unterwegs) v.append(blase("mensch", { wer: "Du", text: "Gesendet, wird gleich angezeigt.", zeit: "" }));
  else if (k.status === "rueckfrage") v.append(blase("agent", { wer: k.agent_name, text: "Noch keine Antwort auf deine Rückfrage.", zeit: "" }));
  else if (k.status === "beantwortet" && k.verlauf && k.verlauf.length && k.verlauf[k.verlauf.length - 1].art === "mensch")
    v.append(blase("agent", { wer: k.agent_name, text: "Noch keine Rückmeldung.", zeit: "" }));

  const fuss = $(".fuss", el);
  const a = document.createElement("a"); a.href = chatLink(k); a.target = "_blank"; a.rel = "noopener"; a.textContent = "Im Chat öffnen";
  fuss.append(a);
  if (!lage.darf_antworten && k.status !== "beantwortet") fuss.append(document.createTextNode(" · Nur lesen"));
  return el;
}

// Eisenhower-Achse "wichtig": der Agent kann WICHTIG in die Kopfzeile schreiben, der Inhaber setzt oder nimmt den Stern.
function sternEinrichten(b, k) {
  b.hidden = false;
  b.classList.toggle("an", !!k.wichtig);
  b.setAttribute("aria-pressed", k.wichtig ? "true" : "false");
  b.title = k.wichtig ? "Wichtig" + (k.wichtig_inhaber === null || k.wichtig_inhaber === undefined ? " (vom Agenten)" : "") : "Als wichtig markieren";
  if (!lage.darf_freigeben) { b.disabled = true; return; }
  b.onclick = async ev => {
    ev.stopPropagation();
    const neu = !k.wichtig;
    b.disabled = true;
    try {
      const r = await fetch("/api/wichtig", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Leitstand": "1" },
        body: JSON.stringify({ schluessel: k.wichtig_schluessel, wichtig: neu === !!k.wichtig_agent ? null : neu }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.fehler || `HTTP ${r.status}`);
      k.wichtig = neu; k.wichtig_inhaber = neu === !!k.wichtig_agent ? null : neu;
      zeichnen();
      laden(true);
    } catch (e) {
      melden(`Nicht gespeichert: ${e.message}`, true);
      b.disabled = false;
    }
  };
}

function blase(art, e) {
  const d = document.createElement("div"); d.className = "blase " + art;
  const s = document.createElement("small"); s.textContent = `${e.wer}${e.zeit ? " · " + alter(e.zeit) : ""}`;
  d.append(s, document.createTextNode(e.text)); return d;
}

// Entwurfskarte: zeigt, was die Postfach-Wache als Entwurf in Gmail abgelegt hat. Der Inhaber kann hier senden
// oder verwerfen; senden macht die Postfach-Wache, und nur wenn der Entwurf in Gmail noch genau so aussieht.
const ENTWURF_STAND = { wartet: "ENTWURF", gesendet: "GESENDET", abgelehnt: "VERWORFEN", geaendert: "IN GMAIL GEÄNDERT",
  "nicht-mehr-da": "NICHT MEHR DA", verfallen: "VERFALLEN", fehler: "FEHLER" };

async function entwurfEntscheiden(e, entscheidung, knoepfe) {
  if (entscheidung === "ja" && !confirm(`Diese Mail jetzt an ${e.an} senden?\n\n${e.betreff}`)) return;
  knoepfe.forEach(b => (b.disabled = true));
  try {
    const r = await fetch("/api/entwurf", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Leitstand": "1" },
      body: JSON.stringify({ id: e.id, pruefsumme: e.pruefsumme, entscheidung }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.fehler || `HTTP ${r.status}`);
    melden(entscheidung === "ja" ? `Wird gesendet an ${e.an}.` : "Verworfen. Der Entwurf bleibt in Gmail.");
    setTimeout(() => laden(true), 8000);
  } catch (err) {
    melden(`Nicht gespeichert: ${err.message}`, true);
    knoepfe.forEach(b => (b.disabled = false));
  }
}

function entwurfBauen(e) {
  const wartet = e.stand === "wartet" && !e.entschieden;
  const el = document.createElement("article"); el.className = "karte entwurf" + (wartet ? "" : " beantwortet");
  const kopf = document.createElement("div"); kopf.className = "karte-kopf";
  const marke = document.createElement("span"); marke.className = "marke";
  marke.textContent = e.entschieden && e.stand === "wartet" ? "WIRD GESENDET" : (ENTWURF_STAND[e.stand] || e.stand.toUpperCase());
  const ag = document.createElement("span"); ag.className = "agent"; ag.textContent = `${e.emoji} ${e.agent_name}`;
  const al = document.createElement("span"); al.className = "alter"; al.textContent = alter(e.zeit);
  kopf.append(marke, ag, al);
  const t = document.createElement("h3"); t.className = "titel"; t.textContent = e.betreff || "(ohne Betreff)";
  const an = document.createElement("p"); an.className = "vorgang";
  an.textContent = `An ${e.an}` + (e.grund === "antwort-an-absender" ? " · Antwort auf seine Mail" : "");
  el.title = `Prüfsumme ${e.pruefsumme.slice(0, 12)}` + (e.dmarc ? ` · DMARC ${e.dmarc}` : "");
  const text = document.createElement("pre"); text.className = "entwurftext"; text.textContent = e.text;
  el.append(kopf, t, an, text);
  if (e.ergebnis) { const p = document.createElement("p"); p.className = "lage"; p.textContent = e.ergebnis; el.append(p); }
  if (e.von && e.stand && e.stand !== "wartet") { const p = document.createElement("p"); p.className = "fuss"; p.textContent = `Entschieden von ${wer(e.von)}`; el.append(p); }
  if (wartet && lage.darf_freigeben) {
    const knoepfe = [];
    if (e.vollstaendig) {
      const ja = document.createElement("button"); ja.className = "knopf"; ja.textContent = "Senden";
      ja.onclick = () => entwurfEntscheiden(e, "ja", knoepfe); knoepfe.push(ja);
    }
    const nein = document.createElement("button"); nein.className = "knopf"; nein.textContent = "Verwerfen";
    nein.onclick = () => entwurfEntscheiden(e, "nein", knoepfe); knoepfe.push(nein);
    const opt = document.createElement("div"); opt.className = "optionen"; opt.append(...knoepfe); el.append(opt);
    if (!e.vollstaendig) { const h = document.createElement("p"); h.className = "lage"; h.textContent = "Text ist gekürzt. Bitte in Gmail prüfen und senden."; el.append(h); }
  }
  const fuss = document.createElement("div"); fuss.className = "fuss";
  const a = document.createElement("a"); a.href = "https://mail.google.com/mail/#drafts"; a.target = "_blank"; a.rel = "noopener";
  a.textContent = wartet ? "In Gmail ändern" : "In Gmail ansehen";
  fuss.append(a);
  el.append(fuss);
  return el;
}

// Nahaus-Freigabe: ein schreibender Aufruf eines Agenten, den die Nahaus-Wache erst nach Zustimmung ausfuehrt.
async function nahausEntscheiden(f, entscheidung, knoepfe) {
  knoepfe.forEach(b => (b.disabled = true));
  const kal = f.id.startsWith("K-"), web = f.id.startsWith("B-");
  try {
    const r = await fetch(kal ? "/api/kalender" : web ? "/api/browser" : "/api/nahaus", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Leitstand": "1" },
      body: JSON.stringify({ id: f.id, pruefsumme: f.pruefsumme, entscheidung }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.fehler || `HTTP ${r.status}`);
    melden(entscheidung === "ja" ? (kal ? `Freigegeben. Die Google-Wache trägt ${f.id} in den Kalender ein.`
      : web ? `Freigegeben. Die Browser-Wache klickt ${f.id} jetzt in Nahaus durch.`
      : `Freigegeben. Die Nahaus-Wache führt ${f.id} aus.`) : `${f.id} abgelehnt.`);
    setTimeout(() => laden(true), 4000);
  } catch (e) {
    melden(`Nicht gespeichert: ${e.message}`, true);
    knoepfe.forEach(b => (b.disabled = false));
  }
}

function nahausBauen(f) {
  const el = document.createElement("article"); el.className = "karte entwurf" + (f.stand === "wartet" ? "" : " beantwortet");
  const kopf = document.createElement("div"); kopf.className = "karte-kopf";
  const marke = document.createElement("span"); marke.className = "marke";
  const kal = f.id.startsWith("K-"), web = f.id.startsWith("B-");
  marke.textContent = { wartet: kal ? "TERMIN-FREIGABE" : web ? "NAHAUS IM BROWSER" : "NAHAUS-FREIGABE", "in-arbeit": "IN ARBEIT", ausgefuehrt: "AUSGEFÜHRT", abgelehnt: "ABGELEHNT", verfallen: "VERFALLEN", fehler: "FEHLER" }[f.stand] || f.stand.toUpperCase();
  const ag = document.createElement("span"); ag.className = "agent"; ag.textContent = `${f.emoji} ${f.agent_name}`;
  const al = document.createElement("span"); al.className = "alter"; al.textContent = alter(f.zeit);
  kopf.append(marke, ag, al);
  const a = argumente(f);
  const t = document.createElement("h3"); t.className = "titel"; t.textContent = freigabeTitel(f);
  const v = document.createElement("p"); v.className = "vorgang";
  v.textContent = kal ? "Neuer Termin im Verwaltungskalender" : web ? "Schritte in der Nahaus-Weboberfläche"
    : `${werkzeugName(f.werkzeug)} in Nahaus`;
  el.title = `${f.id} · Prüfsumme ${f.pruefsumme.slice(0, 12)}`;
  el.append(kopf, t, v);
  if (a && web) el.append(browserAngaben(a, f));
  else if (a) el.append(kal ? terminAngaben(a) : nahausAngaben(a));
  else if (f.argumente) { const pre = document.createElement("pre"); pre.className = "entwurftext"; pre.textContent = f.argumente; el.append(pre); }
  if (f.ergebnis) { const e = document.createElement("p"); e.className = "lage"; e.textContent = f.ergebnis; el.append(e); }
  const fuss = document.createElement("div"); fuss.className = "fuss";
  if (f.stand !== "wartet" && f.von) fuss.append(document.createTextNode(`Entschieden von ${wer(f.von)}`));
  if (f.stand === "wartet" && lage.darf_freigeben && f.vollstaendig) {
    const ja = document.createElement("button"); ja.className = "knopf"; ja.textContent = "Freigeben";
    const nein = document.createElement("button"); nein.className = "knopf"; nein.textContent = "Ablehnen";
    const knoepfe = [ja, nein];
    ja.onclick = () => nahausEntscheiden(f, "ja", knoepfe);
    nein.onclick = () => nahausEntscheiden(f, "nein", knoepfe);
    const opt = document.createElement("div"); opt.className = "optionen"; opt.append(ja, nein); el.append(opt);
  } else if (f.stand === "wartet") {
    fuss.append(document.createTextNode(lage.darf_freigeben ? "Zu groß zum Prüfen, nur Ablehnen im Chat" : "Nur lesen"));
  }
  if (fuss.childNodes.length) el.append(fuss);
  return el;
}

// Browser-Auftrag: Warum, die Schritte in Worten, nach der Ausfuehrung Verlauf und Screenshots.
const ROLLE = { button: "Knopf", link: "Link", tab: "Reiter", menuitem: "Menüpunkt", option: "Eintrag", checkbox: "Haken",
  radio: "Auswahl", combobox: "Auswahlfeld", switch: "Schalter", treeitem: "Eintrag" };
function schrittText(s) {
  if (s.aktion === "klicken") return `Klick auf ${ROLLE[s.rolle] || "Element"} „${s.ziel}“`;
  if (s.aktion === "ausfuellen") return `„${s.ziel}“ ausfüllen: „${s.wert}“`;
  if (s.aktion === "auswaehlen") return `In „${s.ziel}“ wählen: „${s.wert}“`;
  if (s.aktion === "haken") return `Haken bei „${s.ziel}“`;
  return `Warten auf „${s.ziel}“`;
}
function browserAngaben(a, f) {
  const box = document.createElement("div"); box.className = "angaben";
  if (a.warum) { const p = document.createElement("p"); p.className = "lage"; p.textContent = a.warum; box.append(p); }
  const ol = document.createElement("ol"); ol.className = "schritte";
  const stand = (f.verlauf || []).map(v => v.stand);
  (a.schritte || []).forEach((s, i) => {
    const li = document.createElement("li");
    li.textContent = (stand[i] === "ok" ? "✅ " : stand[i] === "abgebrochen" ? "⛔ " : "") + schrittText(s);
    ol.append(li);
  });
  box.append(ol);
  const z = document.createElement("div"); z.className = "angabe paar";
  z.innerHTML = "<small>Beginnt auf</small><span></span>"; z.lastChild.textContent = a.start_pfad || "";
  box.append(z);
  if (a.erwartet) {
    const e = document.createElement("div"); e.className = "angabe paar";
    e.innerHTML = "<small>Danach zu sehen</small><span></span>"; e.lastChild.textContent = a.erwartet; box.append(e);
  }
  for (let n = 1; n <= (f.bilder || 0); n++) {
    const l = document.createElement("a"); l.href = `/api/browser-bild?id=${encodeURIComponent(f.id)}&n=${n}`; l.target = "_blank";
    const img = document.createElement("img"); img.className = "bildschirm"; img.loading = "lazy"; img.src = l.href;
    img.alt = `Screenshot ${n}`; l.append(img); box.append(l);
  }
  return box;
}

// Freigaben lesbar machen: Argumente als Angaben statt JSON. Unbekanntes bleibt als Text sichtbar.
function argumente(f) {
  if (!f.argumente) return null;
  try { const a = JSON.parse(f.argumente); return a && typeof a === "object" && !Array.isArray(a) ? a : null; } catch { return null; }
}
const gross = t => t ? t.charAt(0).toUpperCase() + t.slice(1) : t;
const VERB = { post: "anlegen", create: "anlegen", put: "ändern", patch: "ändern", update: "ändern", delete: "löschen" };
const DING = { tasks: "Aufgabe", task: "Aufgabe", notes: "Notiz", comments: "Kommentar", tickets: "Ticket", contacts: "Kontakt",
  documents: "Dokument", files: "Datei", tenants: "Mieter", properties: "Objekt", units: "Einheit", appointments: "Termin",
  damages: "Schaden", defects: "Mangel", invoices: "Rechnung", contracts: "Vertrag", meters: "Zähler", readings: "Zählerstand" };
function werkzeugName(w) {
  const m = String(w || "").match(/(post|put|patch|delete|create|update)_(?:api_)?(?:v\d+_)?(.+)$/i);
  if (!m) return gross(String(w || "Nahaus-Eintrag").replace(/^nahaus[_.-]?/i, "").replace(/[_-]+/g, " "));
  const teile = m[2].split("_").filter(t => !/^\d+$/.test(t) && !/^(id|by)$/.test(t));
  const ding = teile.map(t => DING[t.toLowerCase()]).filter(Boolean).pop() || gross(teile.join(" "));
  return `${ding} ${VERB[m[1].toLowerCase()]}`;
}
function freigabeTitel(f) {
  const a = argumente(f) || {};
  if (f.id.startsWith("K-")) return a.titel || "Neuer Termin";
  const b = a.body && typeof a.body === "object" ? a.body : a;
  return b.title || b.titel || b.subject || b.name || werkzeugName(f.werkzeug);
}
const ICON = {
  zeit: '<path d="M8 2v4M16 2v4"/><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M3 10h18"/>',
  ort: '<path d="M20 10c0 6-8 12-8 12S4 16 4 10a8 8 0 0 1 16 0Z"/><circle cx="12" cy="10" r="3"/>',
  gaeste: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.9"/><path d="M16 3.1a4 4 0 0 1 0 7.8"/>',
  text: '<path d="M17 6H3M21 12H3M15 18H3"/>',
  punkt: '<circle cx="12" cy="12" r="1.5"/>',
};
function angabe(icon, text, leise = false) {
  const z = document.createElement("div"); z.className = "angabe" + (leise ? " leise" : "");
  z.innerHTML = `<svg class="i" viewBox="0 0 24 24">${ICON[icon] || ICON.punkt}</svg><span></span>`;
  z.lastChild.textContent = text; return z;
}
function zeitspanne(beginn, ende) {
  const b = new Date(beginn), e = ende ? new Date(ende) : null;
  if (isNaN(b)) return [beginn, ende].filter(Boolean).join(" bis ");
  const nurTag = /^\d{4}-\d{2}-\d{2}$/.test(String(beginn));
  const tag = b.toLocaleDateString("de-DE", { weekday: "long", day: "numeric", month: "long" });
  if (nurTag) return `${tag}, ganztägig`;
  const uhr = d => d.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" });
  if (!e || isNaN(e)) return `${tag}, ${uhr(b)} Uhr`;
  return e.toDateString() === b.toDateString() ? `${tag}, ${uhr(b)} bis ${uhr(e)} Uhr`
    : `${tag}, ${uhr(b)} Uhr bis ${e.toLocaleDateString("de-DE", { weekday: "short", day: "numeric", month: "short" })} ${uhr(e)} Uhr`;
}
function terminAngaben(a) {
  const box = document.createElement("div"); box.className = "angaben";
  box.append(angabe("zeit", zeitspanne(a.beginn, a.ende)));
  if (a.ort) box.append(angabe("ort", a.ort));
  const g = Array.isArray(a.gaeste) ? a.gaeste : [];
  box.append(angabe("gaeste", g.length ? `Lädt ein: ${g.join(", ")}` : "Ohne Gäste, niemand bekommt eine Einladung", !g.length));
  if (a.beschreibung) box.append(angabe("text", a.beschreibung));
  return box;
}
function wert(v) {
  if (v === null || v === undefined || v === "") return "";
  if (Array.isArray(v)) return v.map(wert).filter(Boolean).join(", ");
  if (typeof v === "object") return Object.entries(v).map(([k, x]) => `${feldname(k)}: ${wert(x)}`).join(" · ");
  if (v === true) return "ja";
  if (v === false) return "nein";
  return String(v);
}
const FELDNAME = { title: "Titel", description: "Beschreibung", body: "Inhalt", text: "Text", note: "Notiz", duedate: "Fällig am",
  due: "Fällig am", deadline: "Frist", assignee: "Zuständig", assigneeid: "Zuständig", assigned_to: "Zuständig", priority: "Priorität",
  status: "Status", propertyid: "Objekt", property: "Objekt", unitid: "Einheit", unit: "Einheit", contactid: "Kontakt", tenantid: "Mieter",
  category: "Kategorie", type: "Art", startdate: "Beginn", enddate: "Ende", amount: "Betrag", subject: "Betreff", name: "Name" };
const feldname = k => FELDNAME[String(k).toLowerCase().replace(/[_-]/g, "")] || FELDNAME[String(k).toLowerCase()]
  || gross(String(k).replace(/[_-]+/g, " ").replace(/([a-z])([A-Z])/g, "$1 $2").toLowerCase());
function nahausAngaben(a) {
  const box = document.createElement("div"); box.className = "angaben";
  const b = a.body && typeof a.body === "object" && !Array.isArray(a.body) ? { ...a, ...a.body } : a;
  delete b.body;
  const titel = b.title || b.titel || b.subject || b.name;
  Object.entries(b).forEach(([k, v]) => {
    if (titel && v === titel) return;  // steht schon als Ueberschrift
    const w = wert(v); if (!w) return;
    const z = document.createElement("div"); z.className = "angabe paar";
    z.innerHTML = "<small></small><span></span>";
    z.firstChild.textContent = feldname(k); z.lastChild.textContent = w;
    box.append(z);
  });
  return box;
}

function wiedervorlagenBauen(ziel, wv) {
  if (!wv.length) return;
  const h = document.createElement("h2"); h.className = "wv-kopf"; h.textContent = `Wiedervorlagen (${wv.length})`;
  const l = document.createElement("div"); l.className = "liste";
  wv.forEach(w => {
    const z = document.createElement("div"); z.className = "zeile" + (w.status === "fehler" ? " wv-fehler" : "");
    z.innerHTML = `<span class="e">⏰</span><div><b class="n"></b><span class="r"></span></div><div class="rechts"><div class="o"></div></div>`;
    $(".n", z).textContent = w.titel;
    $(".r", z).textContent = `${w.agent_name} · V-${w.vorgang}` + (w.status === "fehler" ? ` · nicht geplant: ${w.fehler}` : "");
    $(".o", z).textContent = w.faellig ? new Date(w.faellig).toLocaleString("de-DE",
      { weekday: "short", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "ohne Datum";
    l.append(z);
  });
  ziel.append(h, l);
}

function zahl(sel, n) { const e = $(sel); e.textContent = n || ""; }

// Freigaben (Mail-Entwurf, Nahaus, Termin) in einer Liste. Sie wirken nach aussen, deshalb gelten sie als wichtig.
function alleFreigaben() {
  const e = (lage.entwuerfe || []).map(x => ({ ...x, _art: "entwurf" }));
  const n = [...(lage.nahaus || []), ...(lage.kalender || []), ...(lage.browser || [])].map(x => ({ ...x, _art: "freigabe" }));
  return [...e, ...n].sort((a, b) => (b.zeit || "").localeCompare(a.zeit || ""));
}
const wartendeFreigabe = f => f._art === "entwurf" ? (f.stand === "wartet" && !f.entschieden) : f.stand === "wartet";
const bauen = k => k._art === "entwurf" ? entwurfBauen(k) : k._art === "freigabe" ? nahausBauen(k) : karteBauen(k);
const STUNDEN_LIEGT = 24;  // eine wartende Freigabe wird nach 24 Stunden dringend
const stunden = iso => iso ? (Date.now() - new Date(iso).getTime()) / 3600000 : 0;

const FELDER = [
  { id: "jetzt", name: "Jetzt", text: "wichtig und dringend" },
  { id: "planen", name: "Planen", text: "wichtig, nicht dringend" },
  { id: "schnell", name: "Kurz entscheiden", text: "dringend, nicht wichtig" },
  { id: "spaeter", name: "Später", text: "weder noch" },
];

function einordnen(k) {
  const frei = !!k._art;
  const wichtig = frei ? true : !!k.wichtig;
  const dringend = frei ? stunden(k.zeit) >= STUNDEN_LIEGT : !!k.dringend;
  return wichtig ? (dringend ? "jetzt" : "planen") : (dringend ? "schnell" : "spaeter");
}

function matrixBauen(ziel) {
  const alle = [...lage.offen, ...alleFreigaben().filter(wartendeFreigabe)];
  const m = document.createElement("div"); m.className = "matrix";
  FELDER.forEach(f => {
    const drin = alle.filter(k => einordnen(k) === f.id);
    const feld = document.createElement("section"); feld.className = "feld " + f.id;
    feld.innerHTML = `<div class="feld-kopf"><span class="ring"></span><div><b></b><small></small></div><span class="n"></span></div>`;
    $("b", feld).textContent = f.name; $("small", feld).textContent = f.text; $(".n", feld).textContent = drin.length || "";
    if (!drin.length) {
      const l = document.createElement("p"); l.className = "feld-leer"; l.textContent = "Nichts.";
      feld.append(l);
    }
    drin.forEach(k => feld.append(eintragBauen(k)));
    m.append(feld);
  });
  ziel.append(m);
}

const ALLGEMEIN = "Allgemein";

function haeuserBauen(ziel) {
  // Offene Karten je Haus (Feld objekt aus der API). Haeuser mit Dringendem zuerst, dann die mit den meisten Karten.
  const gruppen = new Map();
  lage.offen.forEach(k => {
    const h = k.objekt || ALLGEMEIN;
    if (!gruppen.has(h)) gruppen.set(h, []);
    gruppen.get(h).push(k);
  });
  const reihe = [...gruppen.entries()].sort((a, b) =>
    (a[0] === ALLGEMEIN) - (b[0] === ALLGEMEIN)
    || b[1].some(k => k.dringend) - a[1].some(k => k.dringend)
    || b[1].length - a[1].length || a[0].localeCompare(b[0], "de"));
  const m = document.createElement("div"); m.className = "haeuser";
  reihe.forEach(([haus, karten]) => {
    karten.sort((a, b) => (b.dringend - a.dringend) || String(a.zeit).localeCompare(String(b.zeit)));
    const dringend = karten.filter(k => k.dringend).length;
    const auf = haeuserAuf.has(haus);
    const feld = document.createElement("section"); feld.className = "feld haus" + (dringend ? " jetzt" : "") + (auf ? " auf" : "");
    const kopf = document.createElement("button"); kopf.type = "button"; kopf.className = "feld-kopf haus-kopf";
    kopf.setAttribute("aria-expanded", auf ? "true" : "false");
    kopf.innerHTML = `<span class="ring"></span><div><b></b><small></small></div><span class="n"></span>`
      + `<svg class="i pfeil" viewBox="0 0 24 24"><path d="m9 18 6-6-6-6"/></svg>`;
    $("b", kopf).textContent = haus;
    const aeltest = karten.reduce((x, k) => (!x || String(k.zeit) < x ? String(k.zeit) : x), "");
    $("small", kopf).textContent = (dringend ? `${dringend} dringend · ` : "") + (aeltest ? `älteste ${alter(aeltest)}` : "");
    $(".n", kopf).textContent = karten.length;
    kopf.onclick = () => { auf ? haeuserAuf.delete(haus) : haeuserAuf.add(haus); zeichnen(); };
    feld.append(kopf);
    if (auf) karten.forEach(k => feld.append(eintragBauen(k)));
    m.append(feld);
  });
  ziel.append(m);
}

function eintragBauen(k) {
  const id = k.id;
  const e = document.createElement("div"); e.className = "eintrag" + (aufgeklappt.has(id) ? " auf" : ""); e.dataset.id = id;
  const r = document.createElement("button"); r.className = "reihe"; r.type = "button";
  r.setAttribute("aria-expanded", aufgeklappt.has(id) ? "true" : "false");
  r.innerHTML = `<span class="wer"></span><span class="mitte"><span class="t"></span><span class="u"></span></span>`
    + `<svg class="i pfeil" viewBox="0 0 24 24"><path d="m9 18 6-6-6-6"/></svg>`;
  $(".wer", r).textContent = k.emoji || "🤖";
  const art = k._art === "entwurf" ? "Mail-Entwurf" : k._art === "freigabe" ? (k.id.startsWith("K-") ? "Termin-Freigabe" : "Nahaus-Freigabe")
    : k.status === "antwort" ? "Antwort da" : k.status === "rueckfrage" ? "Rückfrage gestellt" : "Entscheidung";
  $(".t", r).textContent = k._art === "entwurf" ? (k.betreff || "(ohne Betreff)") : k._art === "freigabe" ? freigabeTitel(k) : k.titel;
  const haus = filter !== "haeuser" && k.objekt ? `${k.objekt} · ` : "";
  $(".u", r).textContent = `${haus}${k.agent_name} · ${art} · ${alter(k.zeit)}`;
  r.onclick = () => { aufgeklappt.has(id) ? aufgeklappt.delete(id) : aufgeklappt.add(id); zeichnen(); };
  e.append(r);
  if (aufgeklappt.has(id)) e.append(bauen(k));
  return e;
}

function zeichnen() {
  if (!lage) return;
  const entwuerfe = lage.entwuerfe || [], nahaus = lage.nahaus || [], kalender = [...(lage.kalender || []), ...(lage.browser || [])];
  const freigaben = alleFreigaben();
  const liste = filter === "offen" || filter === "haeuser" ? lage.offen : filter === "erledigt" ? lage.erledigt
    : filter === "freigaben" ? freigaben : [...lage.offen, ...freigaben.filter(wartendeFreigabe)];
  const ziel = $("#karten"); ziel.textContent = "";
  if (filter === "matrix") matrixBauen(ziel);
  else if (filter === "haeuser") haeuserBauen(ziel);
  else liste.forEach(k => ziel.append(bauen(k)));
  if (filter === "offen" || filter === "matrix") wiedervorlagenBauen(ziel, lage.wiedervorlagen || []);
  zahl("#anzahl-freigaben", freigaben.filter(wartendeFreigabe).length);
  const h = $("#hinweis");
  const zeilen = [];
  if (!liste.length) zeilen.push({ offen: "Nichts offen. Die Agenten haben gerade keine Entscheidung für dich.",
    haeuser: "Nichts offen. In keinem Haus wartet gerade etwas auf dich.",
    matrix: "Alles erledigt. Die Agenten haben gerade nichts für dich.",
    erledigt: "Noch keine beantworteten Karten in den letzten 14 Tagen.",
    freigaben: "Keine Freigaben in den letzten 14 Tagen." }[filter]);
  if (!lage.rc_bereit) zeilen.push("Antworten ist gerade nur im Team-Chat möglich (Zugang des Leitstands fehlt).");
  if (lage.fehler && lage.fehler.length) zeilen.push("Nicht erreichbar: " + lage.fehler.join("; "));
  h.textContent = zeilen.join(" "); h.hidden = !zeilen.length;
  zahl("#anzahl-offen", lage.offen.length);
  const n = lage.offen.length + nahaus.filter(f => f.stand === "wartet").length + kalender.filter(f => f.stand === "wartet").length
    + entwuerfe.filter(e => e.stand === "wartet" && !e.entschieden).length;
  const p = $("#tab-zahl"); p.textContent = n; p.hidden = !n;
  document.title = n ? `(${n}) Leitstand` : "Leitstand";
  $(".filterknopf[data-filter=matrix]").textContent = "Priorität";

  if (profile && profile.length) { teamZeichnen(); } else {
  const team = $("#team"); team.textContent = "";
  lage.team.forEach(t => {
    const offen = lage.offen.filter(k => k.agent === t.slug).length;
    const z = document.createElement("div"); z.className = "zeile";
    z.innerHTML = `<span class="e"></span><div><b class="n"></b><span class="r"></span></div><div class="rechts"><div class="o"></div><a target="_blank" rel="noopener">Chat</a></div>`;
    $(".e", z).textContent = t.emoji; $(".n", z).textContent = t.name; $(".r", z).textContent = t.rolle;
    $(".o", z).textContent = (offen ? `${offen} offen · ` : "") + (t.letzte ? `aktiv ${alter(t.letzte)}` : "noch keine Meldung");
    $("a", z).href = lage.domain ? `https://chat.${lage.domain}/group/${encodeURIComponent(t.raum)}` : "#";
    team.append(z);
  });
  }

  const sys = $("#system"); sys.textContent = "";
  const pruef = (lage.status && lage.status.pruefungen) || [];
  if (!pruef.length) sys.innerHTML = `<p class="hinweis">Noch kein Check-Ergebnis. Der Doktor prüft stündlich.</p>`;
  pruef.forEach(p2 => {
    const z = document.createElement("div"); z.className = "zeile";
    z.innerHTML = `<span class="e"></span><div><b class="n"></b><span class="r"></span></div>`;
    $(".e", z).textContent = { gruen: "🟢", gelb: "🟡", rot: "🔴" }[p2.status] || "⚪";
    $(".n", z).textContent = p2.pruefung; $(".r", z).textContent = p2.detail;
    sys.append(z);
  });
  $("#link-chat").href = lage.domain ? `https://chat.${lage.domain}` : "#";
  const kc = $("#kopf-chat"); kc.href = lage.domain ? `https://chat.${lage.domain}` : "#"; kc.hidden = !lage.domain;
  // Abmelden gibt es nur mit dem Anmeldedienst (Google mit Passwortfeld). Bei reiner Passwort-Anmeldung
  // (Basic-Auth) vergisst der Browser das Passwort erst beim Schliessen, dann bleibt der Knopf weg.
  if (lage.benutzer) $("#konto-name").textContent = wer(lage.benutzer);
  if (anmeldedienst === null) {
    anmeldedienst = false;
    fetch("/oauth2/auth", { cache: "no-store", redirect: "manual" })
      .then(r => { anmeldedienst = r.status === 202 || r.status === 401; $("#konto").hidden = !(anmeldedienst && lage.benutzer); })
      .catch(() => {});
  } else $("#konto").hidden = !(anmeldedienst && lage.benutzer);
  const st = $("#stand");
  const pruefZeit = lage.status && lage.status.zeit ? ` · Check ${alter(lage.status.zeit)}` : "";
  st.textContent = `${lage.firma || "Agenten-Team"} · Stand ${new Date(lage.stand).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" })}${pruefZeit}`;
  st.classList.remove("alt");
}

// Team: Profile aller Agenten (vom Doktor aus dem Wissens-Repo erzeugt). Nur lesen, nichts bearbeiten.
// Galerie mit Bild, Name und Rolle; ein Klick oeffnet das Profil, darin blaettern mit Pfeilen, Wischen und Tastatur.
let profile = null;
let org = {};
let teamAblaeufe = {};  // Hinweis ueber den Ablaeufen im Profil (Entwurf der Prozessliste)
let suche = "";
let profilIndex = -1;
const TEAM_ICON = {
  links: '<path d="m15 18-6-6 6-6"/>', rechts: '<path d="m9 18 6-6-6-6"/>', zu: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  liest: '<path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/>',
  vorschlag: '<path d="M15 14c.2-1 .7-1.7 1.5-2.5 1-.9 1.5-2.2 1.5-3.5A6 6 0 0 0 6 8c0 1 .2 2.2 1.5 3.5.7.7 1.3 1.5 1.5 2.5"/><path d="M9 18h6"/><path d="M10 22h4"/>',
  freigabe: '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="m9 12 2 2 4-4"/>',
  selbst: '<path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/>',
  server: '<rect width="20" height="8" x="2" y="2" rx="2"/><rect width="20" height="8" x="2" y="14" rx="2"/><path d="M6 6h.01"/><path d="M6 18h.01"/>',
  mac: '<rect width="18" height="12" x="3" y="4" rx="2"/><path d="M2 20h20"/>',
  suche: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
  target: '<circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/>',
  euro: '<path d="M4 10h12"/><path d="M4 14h9"/><path d="M19 6a7.7 7.7 0 0 0-5.2-2A7.9 7.9 0 0 0 6 12c0 4.4 3.5 8 7.8 8 2 0 3.8-.8 5.2-2"/>',
  building: '<path d="M6 22V4a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v18Z"/><path d="M6 12H4a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2h2"/><path d="M18 9h2a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-2"/><path d="M10 6h4"/><path d="M10 10h4"/><path d="M10 14h4"/><path d="M10 18h4"/>',
  cpu: '<rect width="16" height="16" x="4" y="4" rx="2"/><rect width="6" height="6" x="9" y="9" rx="1"/><path d="M15 2v2"/><path d="M15 20v2"/><path d="M2 15h2"/><path d="M2 9h2"/><path d="M20 15h2"/><path d="M20 9h2"/><path d="M9 2v2"/><path d="M9 20v2"/>',
  briefcase: '<path d="M16 20V4a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16"/><rect width="20" height="14" x="2" y="6" rx="2"/>',
  chat: '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/>',
  glocke: '<path d="M10.268 21a2 2 0 0 0 3.464 0"/><path d="M3.262 15.326A1 1 0 0 0 4 17h16a1 1 0 0 0 .74-1.673C19.41 13.956 18 12.499 18 8A6 6 0 0 0 6 8c0 4.499-1.411 5.956-2.738 7.326"/>',
  uhr: '<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>',
};
const teamSvg = (n, k = "i") => `<svg class="${k}" viewBox="0 0 24 24" aria-hidden="true">${TEAM_ICON[n]}</svg>`;
function knoten(tag, klasse, text) {
  const e = document.createElement(tag); if (klasse) e.className = klasse; if (text != null) e.textContent = text; return e;
}
function bild(p, klasse) {
  if (p.bild) { const b = knoten("img", klasse); b.src = p.bild; b.alt = ""; b.decoding = "async"; return b; }
  const b = knoten("div", klasse + " ohne", p.name.slice(0, 1)); return b;
}
function liveInfo(p) {
  const l = lage && (lage.team || []).find(t => t.slug === p.slug);
  if (!l) return null;
  const offen = lage.offen.filter(k => k.agent === p.slug).length;
  return { offen, text: (offen ? `${offen} offen · ` : "") + (l.letzte ? `aktiv ${alter(l.letzte)}` : "noch keine Meldung"),
    chat: lage.domain ? `https://chat.${lage.domain}/group/${encodeURIComponent(l.raum)}` : "" };
}
// Organigramm: Geschaeftsfuehrung oben, darunter die Abteilungen mit ihren Agenten (wie im Organigramm des Kunden).
// Die Suche findet Namen, Rollen, Skills, Werkzeuge und Aufgaben; Enter oeffnet den ersten Treffer.
function kuerzel(name) { return name.split(/\s+/).map(w => w[0] || "").join("").slice(0, 2).toUpperCase(); }
function personKarte(p, i) {
  const k = knoten("button", "person" + (p.wo === "server" ? " server" : "")); k.type = "button";
  k.setAttribute("aria-label", `${[p.name, p.nachname].filter(Boolean).join(" ")}, ${p.rolle}: Profil öffnen`);
  const rahmen = knoten("div", "person-bild"); rahmen.append(bild(p, "foto"));
  if (p.foto) rahmen.append(knoten("span", "ki", "KI"));
  const t = knoten("div", "person-text");
  t.append(knoten("b", "", [p.name, p.nachname].filter(Boolean).join(" ")), knoten("span", "person-rolle", p.rolle));
  const l = liveInfo(p);
  const st = knoten("span", "person-stand" + (p.wo === "server" ? " live" : ""));
  st.textContent = p.wo === "server" ? (l ? "Im Chat · " + l.text : "Im Chat") : "Noch in Claude";
  t.append(st);
  k.append(rahmen, t);
  k.onclick = () => profilOeffnen(i);
  return k;
}
function geplantKarte(x) {
  const k = knoten("div", "person geplant");
  const r = knoten("div", "person-bild"); r.append(knoten("div", "foto ohne", kuerzel(x.name)));
  const t = knoten("div", "person-text");
  t.append(knoten("b", "", x.name), knoten("span", "person-rolle", x.rolle), knoten("span", "person-stand", "Geplant"));
  k.append(r, t); return k;
}
function trefferGrund(p, q) {
  const has = x => (x || "").toLowerCase().includes(q);
  if (has(p.name) || has(p.nachname) || has(p.rolle)) return "";
  const sk = (p.skills || []).find(x => has(x.name) || has(x.text)); if (sk) return "Skill: " + sk.name;
  const wz = (p.werkzeuge || []).find(has); if (wz) return "Werkzeug: " + wz;
  const pr = (p.prinzipien || []).find(has); if (pr) return "Prinzip: " + pr;
  const ab = (p.ablaeufe || []).find(x => has(x.name)); if (ab) return "Ablauf: " + ab.name;
  const r = p.rechte || {};
  const re_ = [].concat(r.liest || [], r.schlaegt_vor || [], r.nach_freigabe || [], r.darf_selbst || []).find(has); if (re_) return "Recht: " + re_;
  if (has(p.identitaet)) return "In der Aufgabe erwähnt";
  const b = (org.bereiche || []).find(x => x.id === p.bereich); if (b && has(b.titel)) return "Abteilung: " + b.titel;
  return null;
}
function teamZeichnen() {
  const team = $("#team"); team.textContent = ""; team.className = "org";
  const kopf = knoten("div", "org-suche");
  kopf.innerHTML = teamSvg("suche");
  const feld = knoten("input"); feld.type = "search"; feld.id = "team-suche"; feld.value = suche; feld.autocomplete = "off";
  feld.placeholder = "Name, Rolle oder Aufgabe suchen"; feld.setAttribute("aria-label", "Team durchsuchen");
  const zahl_ = knoten("span", "org-zahl");
  kopf.append(feld, zahl_); team.append(kopf);
  const flaeche = knoten("div", "org-flaeche"); team.append(flaeche);
  const malen = () => {
    flaeche.textContent = "";
    const q = suche.trim().toLowerCase();
    if (q) {
      const liste = knoten("div", "org-treffer");
      profile.forEach((p, i) => {
        const g = trefferGrund(p, q); if (g === null) return;
        const k = personKarte(p, i); if (g) $(".person-text", k).append(knoten("span", "person-grund", g));
        liste.append(k);
      });
      zahl_.textContent = liste.children.length === 1 ? "1 Treffer" : `${liste.children.length} Treffer`;
      flaeche.append(liste.children.length ? liste : knoten("p", "hinweis", "Kein Agent passt. Versuch eine Aufgabe, z. B. Mängel, Belege oder Fristen."));
      return;
    }
    zahl_.textContent = `${profile.length} Agenten`;
    const baum = knoten("div", "org-baum");
    if (org.spitze) {
      const sp = knoten("div", "org-spitze");
      const h = knoten("div", "org-kopf"); h.innerHTML = teamSvg("briefcase"); h.append(knoten("b", "", org.spitze.titel)); sp.append(h);
      const leute = knoten("div", "org-chefs");
      (org.spitze.personen || []).forEach(x => {
        const c = knoten("div", "chef"); c.append(knoten("span", "chef-bild", kuerzel(x.name)));
        const t = knoten("div"); t.append(knoten("b", "", x.name), knoten("span", "", x.rolle)); c.append(t); leute.append(c);
      });
      sp.append(leute);
      if (org.spitze.text) sp.append(knoten("p", "org-text", org.spitze.text));
      baum.append(sp);
    }
    const bereiche = (org.bereiche || []).length ? org.bereiche : [{ id: "", titel: "Team", icon: "", geplant: [] }];
    const reihe = knoten("div", "org-bereiche"); reihe.style.setProperty("--n", bereiche.length);
    bereiche.forEach(b => {
      const leute = profile.map((p, i) => [p, i]).filter(([p]) => b.id ? p.bereich === b.id : true);
      const sec = knoten("section", "org-bereich");
      const h = knoten("header", "org-kopf"); h.innerHTML = TEAM_ICON[b.icon] ? teamSvg(b.icon) : "";
      const ht = knoten("div"); ht.append(knoten("b", "", b.titel));
      const live = leute.filter(([p]) => p.wo === "server").length;
      ht.append(knoten("span", "", `${leute.length} ${leute.length === 1 ? "Agent" : "Agenten"}` + (live ? `, ${live} im Chat` : "")
        + ((b.geplant || []).length ? `, ${b.geplant.length} geplant` : "")));
      h.append(ht); sec.append(h);
      const l = knoten("div", "org-leute");
      leute.forEach(([p, i]) => l.append(personKarte(p, i)));
      (b.geplant || []).forEach(x => l.append(geplantKarte(x)));
      sec.append(l); reihe.append(sec);
    });
    const ohne = profile.map((p, i) => [p, i]).filter(([p]) => (org.bereiche || []).length && !org.bereiche.some(b => b.id === p.bereich));
    baum.append(reihe);
    if (ohne.length) { const l = knoten("div", "org-leute"); ohne.forEach(([p, i]) => l.append(personKarte(p, i))); baum.append(l); }
    flaeche.append(baum);
    if (profile.some(p => p.foto)) flaeche.append(knoten("p", "org-fuss", "Alle Agenten sind KI. Die Porträts sind KI-erzeugt und zeigen keine echten Menschen."));
  };
  feld.oninput = () => { suche = feld.value; malen(); };
  feld.onkeydown = e => {
    if (e.key === "Enter") { const k = $(".org-treffer .person", flaeche); if (k) k.click(); }
    if (e.key === "Escape") { suche = ""; feld.value = ""; malen(); }
  };
  malen();
  if (profilIndex >= 0) profilZeichnen(true);
}
document.addEventListener("keydown", e => {
  const f = $("#team-suche");
  if (e.key === "/" && f && document.activeElement !== f && !$("#profil").open && $("#seite-team").classList.contains("aktiv")) { e.preventDefault(); f.focus(); }
});
function abschnitt(ziel, titel, eintraege, art = "liste") {
  if (!eintraege || !eintraege.length) return;
  const s = knoten("section", "p-abschnitt"); s.append(knoten("h4", "", titel));
  if (art === "chips") {
    const c = knoten("div", "chips"); eintraege.forEach(e => c.append(knoten("span", "chip", e))); s.append(c);
  } else {
    const ul = knoten("ul", art === "skills" ? "skills" : "punkte");
    eintraege.forEach(e => {
      const li = knoten("li");
      if (typeof e === "string") li.textContent = e;
      else { li.append(knoten("b", "", e.name)); if (e.text) li.append(knoten("span", "", e.text)); }
      ul.append(li);
    });
    s.append(ul);
  }
  ziel.append(s);
}
// Chat-Raum als Link (Rocket.Chat). Ohne Domain (noch keine Lage) bleibt es Text.
function raumUrl(raum) { return lage && lage.domain && raum ? `https://chat.${lage.domain}/group/${encodeURIComponent(raum)}` : ""; }
function mitRaeumen(el, text) {
  String(text || "").split(/(#[a-z0-9][a-z0-9-]*)/).forEach((t, i) => {
    if (!t) return;
    const url = i % 2 ? raumUrl(t.slice(1)) : "";
    if (url) { const a = knoten("a", "raum", t); a.href = url; a.target = "_blank"; a.rel = "noopener"; el.append(a); }
    else el.append(document.createTextNode(t));
  });
  return el;
}
// Text mit `Code` aus regeln.md: Code als <code>, alles per textContent (kein HTML aus dem Repo).
function mitCode(el, text) {
  String(text || "").split("`").forEach((t, i) => { if (t) el.append(i % 2 ? knoten("code", "", t) : document.createTextNode(t)); });
  return el;
}
function wannAbschnitt(ziel, p) {
  const a = p.arbeitszeit || {}, weckt = a.weckt || [], plaene = a.zeitplaene || [];
  if (!weckt.length && !plaene.length) return;
  const s = knoten("section", "p-abschnitt p-wann"); s.append(knoten("h4", "", `Wann ${p.name} arbeitet`));
  const box = knoten("div", "wann");
  if (weckt.length) {
    const b = knoten("div", "wann-box");
    const h = knoten("div", "recht-kopf"); h.innerHTML = teamSvg("glocke"); h.append(knoten("b", "", "Wird geweckt durch")); b.append(h);
    const ul = knoten("ul"); weckt.forEach(x => ul.append(mitRaeumen(knoten("li"), x))); b.append(ul); box.append(b);
  }
  const b = knoten("div", "wann-box");
  const h = knoten("div", "recht-kopf"); h.innerHTML = teamSvg("uhr");
  h.append(knoten("b", "", p.wo === "server" ? "Feste Zeiten" : "Feste Zeiten auf dem Mac")); b.append(h);
  if (plaene.length) {
    const ul = knoten("ul");
    plaene.forEach(x => { const li = knoten("li"); if (x.name) li.append(knoten("b", "", x.name + ": ")); li.append(x.text); ul.append(li); });
    b.append(ul);
  } else b.append(knoten("p", "leer", "keine, arbeitet nur auf Anlass"));
  box.append(b); s.append(box); ziel.append(s);
}
function ablaeufeAbschnitt(ziel, p) {
  const liste = p.ablaeufe || []; if (!liste.length) return;
  const s = knoten("section", "p-abschnitt"); s.append(knoten("h4", "", `Abläufe (${liste.length})`));
  if (teamAblaeufe.entwurf) { const h = knoten("p", "hinweis pz-entwurf p-entwurf"); h.append(knoten("b", "", teamAblaeufe.hinweis)); s.append(h); }
  const box = knoten("div", "p-ablaeufe");
  liste.forEach(a => {
    const z = knoten("div", "p-ablauf");
    const m = knoten("div", "pz-mitte");
    m.append(knoten("b", "", a.name));
    const mit = a.agent && a.agent !== p.name ? `Agent: ${a.agent}` : "";
    m.append(knoten("span", "pz-offen", [a.wo, mit, `Verantwortlich: ${a.verantwortlich || "offen"}`].filter(Boolean).join(" · ")));
    z.append(m, knoten("span", `pz-status pz-${PZ_FARBE[a.status] || "leise"}`, a.status_text || a.status));
    box.append(z);
  });
  s.append(box); ziel.append(s);
}
function regelnAbschnitt(ziel, p) {
  const r = p.regeln || [];
  const s = knoten("section", "p-abschnitt p-regeln");
  s.append(knoten("h4", "", "Regeln"));
  if (!r.length) {
    if (p.wo === "server") return;
    s.append(knoten("p", "leer", "Stehen noch im Auftrag auf dem Mac und kommen mit dem Umzug hierher.")); ziel.append(s); return;
  }
  r.forEach(a => {
    const d = knoten("details", "regel");
    const sum = knoten("summary"); sum.innerHTML = teamSvg("rechts"); sum.append(knoten("b", "", a.titel));
    if (a.technik) sum.append(knoten("span", "regel-technik", "Technik für den Agenten"));
    d.append(sum);
    const inhalt = knoten("div", "regel-inhalt");
    (a.bloecke || []).forEach(b => {
      if (b.liste) { const ul = knoten("ul", "punkte"); b.liste.forEach(x => ul.append(mitCode(knoten("li"), x))); inhalt.append(ul); }
      else if (b.text) inhalt.append(mitCode(knoten("p"), b.text));
    });
    d.append(inhalt); s.append(d);
  });
  ziel.append(s);
}
function profilZeichnen(behalten = false) {
  const p = profile[profilIndex]; if (!p) return;
  const d = $("#profil");
  const inhalt = $("#profil-inhalt");
  // Beim Neuladen der Lage (alle 30 s) bleiben Scrollstand und aufgeklappte Regeln desselben Profils erhalten.
  const gleich = behalten && d.open && inhalt.dataset.slug === p.slug;
  const oben = gleich ? inhalt.scrollTop : 0;
  const offen = gleich ? [...inhalt.querySelectorAll("details.regel[open] summary b")].map(x => x.textContent) : [];
  inhalt.textContent = ""; inhalt.dataset.slug = p.slug;
  const kopf = knoten("header", "p-kopf");
  kopf.append(bild(p, "p-avatar"));
  const t = knoten("div", "p-titel");
  t.append(knoten("h3", "", [p.name, p.nachname].filter(Boolean).join(" ")), knoten("p", "p-rolle", p.rolle));
  const ber = (org.bereiche || []).find(b => b.id === p.bereich);
  const marken = knoten("p", "p-marken");
  if (ber) marken.append(knoten("span", "marke", ber.titel));
  marken.append(knoten("span", "marke ki-marke", p.foto ? "KI-Agent · Porträt KI-erzeugt" : "KI-Agent"));
  t.append(marken);
  const ort = knoten("p", "p-ort"); ort.innerHTML = teamSvg(p.wo === "server" ? "server" : "mac");
  ort.append(mitRaeumen(knoten("span"), p.wo_text || (p.wo === "server" ? "Server" : "Claude auf dem Agenten-Mac")));
  t.append(ort);
  const l = liveInfo(p);
  const chat = (l && l.chat) || raumUrl(ber && ber.raum);
  if (l || chat) {
    const z = knoten("p", "p-live", l ? l.text : "");
    if (chat) {
      const a = knoten("a", "", l && l.chat ? "Im Chat öffnen" : `#${ber.raum} im Chat öffnen`);
      a.href = chat; a.target = "_blank"; a.rel = "noopener"; z.append(a);
    }
    t.append(z);
  }
  kopf.append(t); inhalt.append(kopf);
  if (p.identitaet) inhalt.append(knoten("p", "p-identitaet", p.identitaet));
  wannAbschnitt(inhalt, p);
  ablaeufeAbschnitt(inhalt, p);
  const raster = knoten("div", "p-raster");
  abschnitt(raster, "Prinzipien", p.prinzipien);
  abschnitt(raster, "Skills", p.skills, "skills");
  inhalt.append(raster);
  abschnitt(inhalt, "Werkzeuge", p.werkzeuge, "chips");
  const r = p.rechte || {};
  const rechte = knoten("section", "p-abschnitt"); rechte.append(knoten("h4", "", "Rechte"));
  const rr = knoten("div", "rechte");
  [["liest", "Liest", r.liest], ["vorschlag", "Schlägt vor", r.schlaegt_vor],
   ["freigabe", "Nach deiner Freigabe", r.nach_freigabe], ["selbst", "Tut heute selbst", r.darf_selbst]].forEach(([ic, titel, liste]) => {
    const box = knoten("div", "recht " + ic);
    const h = knoten("div", "recht-kopf"); h.innerHTML = teamSvg(ic); h.append(knoten("b", "", titel)); box.append(h);
    if (liste && liste.length) { const ul = knoten("ul"); liste.forEach(x => ul.append(knoten("li", "", x))); box.append(ul); }
    else box.append(knoten("p", "leer", "nichts"));
    rr.append(box);
  });
  rechte.append(rr); inhalt.append(rechte);
  regelnAbschnitt(inhalt, p);
  if (p.quelle) inhalt.append(knoten("p", "p-quelle", "Quelle: " + p.quelle));
  $("#profil-zaehler").textContent = `${profilIndex + 1} von ${profile.length}`;
  inhalt.querySelectorAll("details.regel").forEach(x => { if (offen.includes($("summary b", x).textContent)) x.open = true; });
  if (!d.open) d.showModal();
  inhalt.scrollTop = oben;
}
function profilOeffnen(i) {
  profilIndex = (i + profile.length) % profile.length;
  history.replaceState(null, "", "#team/" + profile[profilIndex].slug);
  profilZeichnen();
}
function profilSchliessen() {
  profilIndex = -1; const d = $("#profil"); if (d.open) d.close();
  history.replaceState(null, "", "#team");
}
(function profilSteuerung() {
  const d = $("#profil"); if (!d) return;
  $("#profil-zurueck").innerHTML = teamSvg("links"); $("#profil-weiter").innerHTML = teamSvg("rechts"); $("#profil-zu").innerHTML = teamSvg("zu");
  $("#profil-zurueck").onclick = () => profilOeffnen(profilIndex - 1);
  $("#profil-weiter").onclick = () => profilOeffnen(profilIndex + 1);
  $("#profil-zu").onclick = profilSchliessen;
  d.addEventListener("cancel", e => { e.preventDefault(); profilSchliessen(); });
  d.addEventListener("click", e => { if (e.target === d) profilSchliessen(); });
  document.addEventListener("keydown", e => {
    if (!d.open) return;
    if (e.key === "ArrowLeft") profilOeffnen(profilIndex - 1);
    if (e.key === "ArrowRight") profilOeffnen(profilIndex + 1);
  });
  let x0 = null, y0 = null;
  d.addEventListener("touchstart", e => { x0 = e.touches[0].clientX; y0 = e.touches[0].clientY; }, { passive: true });
  d.addEventListener("touchend", e => {
    if (x0 === null) return;
    const dx = e.changedTouches[0].clientX - x0, dy = e.changedTouches[0].clientY - y0; x0 = null;
    if (Math.abs(dx) > 60 && Math.abs(dx) > 1.5 * Math.abs(dy)) profilOeffnen(profilIndex + (dx < 0 ? 1 : -1));
  }, { passive: true });
})();
async function teamLaden() {
  try {
    const r = await fetch("/api/team", { credentials: "same-origin", cache: "no-store" });
    if (!r.ok) return;
    const d = await r.json();
    profile = d.agenten || [];
    org = d.organigramm || {};
    teamAblaeufe = d.ablaeufe || {};
    if (!profile.length) return;
    const rang = id => { const i = (org.bereiche || []).findIndex(b => b.id === id); return i < 0 ? 99 : i; };
    profile = profile.map((p, i) => [p, i]).sort((a, b) => rang(a[0].bereich) - rang(b[0].bereich) || a[1] - b[1]).map(x => x[0]);
    teamZeichnen();
    const m = location.hash.match(/^#team\/([a-z0-9-]+)$/);
    const i = m ? profile.findIndex(p => p.slug === m[1]) : -1;
    if (i >= 0) profilOeffnen(i);
  } catch (e) { /* ohne Profile bleibt die einfache Liste */ }
}

// Prozesse: Prozessliste aus dem Wissens-Repo (team/prozesse/prozessliste.yaml), vom Doktor als prozesse.json erzeugt.
// Nur lesen: keine Schalter, keine Karten, nichts, was schreibt.
const PZ_FARBE = { live: "gruen", gebaut: "gelb", regel: "gelb", entwurf: "gelb", unklar: "gelb", fehlt: "rot", mensch: "leise", pausiert: "leise" };
function prozesseZeichnen(d) {
  const ziel = $("#prozesse-liste"); ziel.textContent = "";
  const ps = d.prozesse || [], orte = d.orte || {}, st = d.status_texte || {};
  if (!ps.length) { ziel.append(knoten("p", "hinweis", "Noch keine Prozessliste im Wissens-Repo (team/prozesse/prozessliste.yaml).")); return; }
  if (d.status !== "stable") {
    const h = knoten("p", "hinweis pz-entwurf");
    h.append(knoten("b", "", d.hinweis || "Entwurf, noch nicht bestätigt."));
    if (d.stand) h.append(knoten("span", "", " " + d.stand));
    ziel.append(h);
  }
  const zaehl = {}; ps.forEach(p => { zaehl[p.wo] = (zaehl[p.wo] || 0) + 1; });
  const offen = ps.filter(p => !p.verantwortlich || p.verantwortlich === "offen").length;
  ziel.append(knoten("p", "pz-summe", `${ps.length} Prozesse · ` + ["hermes", "mac", "beide", "nicht"].filter(w => zaehl[w])
    .map(w => `${orte[w] || w} ${zaehl[w]}`).join(" · ") + (offen ? ` · ohne Verantwortlichen ${offen}` : "")));
  const namen = (d.familien || []).map(f => f.name);
  ps.forEach(p => { if (!namen.includes(p.familie)) namen.push(p.familie); });
  namen.forEach(fam => {
    const liste = ps.filter(p => p.familie === fam); if (!liste.length) return;
    const kopf = knoten("h3", "pz-familie", fam); kopf.append(knoten("span", "", ` ${liste.length}`)); ziel.append(kopf);
    const box = knoten("div", "liste");
    liste.forEach(p => {
      const z = knoten("div", "zeile pz-zeile");
      z.append(knoten("span", "pz-id", p.id));
      const mitte = knoten("div", "pz-mitte");
      mitte.append(knoten("b", "", p.name));
      mitte.append(knoten("span", "", [p.agent, orte[p.wo] || p.wo].filter(Boolean).join(" · ")));
      mitte.append(knoten("span", "pz-offen", `Verantwortlich: ${p.verantwortlich || "offen"} · Freigabegrenze: ${p.freigabegrenze || "offen"}`));
      z.append(mitte, knoten("span", `pz-status pz-${PZ_FARBE[p.status] || "leise"}`, st[p.status] || p.status));
      box.append(z);
    });
    ziel.append(box);
  });
  const quer = d.querprobleme || [];
  if (quer.length) {
    ziel.append(knoten("h3", "pz-familie", "Querprobleme"));
    const box = knoten("div", "liste");
    quer.forEach(q => { const z = knoten("div", "zeile"); const m = knoten("div", "pz-mitte"); m.append(knoten("b", "", q.titel), knoten("span", "", q.text)); z.append(m); box.append(z); });
    ziel.append(box);
  }
  const luecken = d.luecken || [];
  if (luecken.length) {
    ziel.append(knoten("h3", "pz-familie", "Lücken"));
    const box = knoten("div", "liste");
    luecken.forEach(l => { const z = knoten("div", "zeile"); const m = knoten("div", "pz-mitte"); m.append(knoten("b", "", l.titel), knoten("span", "", (l.punkte || []).join(" · "))); z.append(m); box.append(z); });
    ziel.append(box);
  }
}
async function prozesseLaden() {
  try {
    const r = await fetch("/api/prozesse", { credentials: "same-origin", cache: "no-store" });
    if (r.ok) prozesseZeichnen(await r.json());
  } catch (e) { /* ohne Prozessliste bleibt der Hinweis stehen */ }
}

async function laden(frisch = false) {
  try {
    const r = await fetch("/api/lage" + (frisch ? "?frisch=1" : ""), { credentials: "same-origin", cache: "no-store" });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).fehler || `HTTP ${r.status}`);
    lage = await r.json();
    zeichnen();
    direktlink();
  } catch (e) {
    $("#stand").textContent = `Nicht aktuell: ${e.message}`; $("#stand").classList.add("alt");
  }
}

// Direktlinks von aussen (Chat, Seiten der Agenten): #haeuser, #haus/<Haus>, #vorgang/<V-Nummer oder Karten-ID>.
// Oeffnet "Entscheiden" in der Ansicht Haeuser, klappt Haus und Karte auf und scrollt hin. Jeder Link wirkt einmal,
// das Neuladen alle 30 Sekunden springt nicht erneut.
let linkErledigt = "";
const vnorm = s => String(s || "").toLowerCase().replace(/^v-/, "").replace(/\s+/g, "");
function direktlink() {
  const h = decodeURIComponent(location.hash || "");
  if (!lage || h === linkErledigt || !/^#(haeuser|haus\/|vorgang\/)/.test(h)) return;
  linkErledigt = h;
  const tab = $("#tab-entscheidungen"); if (tab) tab.click();
  const knopf = $(".filterknopf[data-filter=haeuser]"); if (knopf) knopf.click();
  let ziel = null;
  if (h.startsWith("#haus/")) haeuserAuf.add(h.slice(6));
  if (h.startsWith("#vorgang/")) {
    const v = vnorm(h.slice(9));
    const k = lage.offen.find(x => vnorm(x.vorgang) === v || x.id === h.slice(9)
      || (x.fruehere || []).some(f => f.id === h.slice(9)));
    if (!k) { melden("Diese Entscheidung ist nicht mehr offen. Hier siehst du alles, was noch wartet."); zeichnen(); return; }
    haeuserAuf.add(k.objekt || ALLGEMEIN); aufgeklappt.add(k.id); offeneDetails.add(k.id); ziel = k.id;
  }
  zeichnen();
  if (ziel) {
    const el = document.querySelector(`.eintrag[data-id="${CSS.escape(ziel)}"]`);
    if (el) { el.scrollIntoView({ behavior: "smooth", block: "start" }); el.classList.add("angesprungen"); setTimeout(() => el.classList.remove("angesprungen"), 2500); }
  }
}
window.addEventListener("hashchange", direktlink);

document.querySelectorAll(".tab").forEach(t => t.onclick = () => {
  document.querySelectorAll(".tab").forEach(x => x.classList.toggle("aktiv", x === t));
  document.querySelectorAll(".seite").forEach(s => s.classList.toggle("aktiv", s.id === "seite-" + t.dataset.seite));
});
document.querySelectorAll(".filterknopf").forEach(b => b.onclick = () => {
  filter = b.dataset.filter;
  document.querySelectorAll(".filterknopf").forEach(x => x.classList.toggle("aktiv", x === b));
  zeichnen();
});
$("#neu").onclick = () => laden(true);
document.addEventListener("visibilitychange", () => { if (!document.hidden) laden(); });
laden();
teamLaden();
prozesseLaden();
if (location.hash.startsWith("#team")) { const t = $("#tab-team"); if (t) t.click(); }
if (location.hash === "#prozesse") { const t = $("#tab-prozesse"); if (t) t.click(); }
setInterval(() => { if (!document.hidden) laden(); }, 30000);

// Anzeigename einer Kennung aus benutzer.json im Leitstand.
let anmeldedienst = null;  // null = noch nicht geprueft
function wer(kennung) { return (lage && lage.namen && lage.namen[kennung]) || kennung; }
