"use strict";
// Leitstand: holt /api/lage, zeigt Entscheidungskarten, schickt Antworten an /api/antwort.
const $ = (s, w = document) => w.querySelector(s);
let lage = null, filter = "offen";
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

function feld(el, label, text) {
  el.textContent = "";
  if (!text) { el.hidden = true; return; }
  const b = document.createElement("b"); b.textContent = label + ": ";
  el.append(b, document.createTextNode(text)); el.hidden = false;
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
  $(".titel", el).textContent = k.titel;
  $(".vorgang", el).textContent = `Vorgang ${k.vorgang}` + (k.fruehere.length ? ` · ${k.fruehere.length} frühere Karte${k.fruehere.length > 1 ? "n" : ""} zusammengefasst` : "");
  feld($(".lage", el), "Lage", k.lage);
  feld($(".vorschlag", el), k.vorschlag_neu ? "Vorschlag (neu)" : "Vorschlag", k.vorschlag);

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
  const kopf = document.createElement("div"); kopf.className = "kopf";
  const marke = document.createElement("span"); marke.className = "marke";
  marke.textContent = e.entschieden && e.stand === "wartet" ? "WIRD GESENDET" : (ENTWURF_STAND[e.stand] || e.stand.toUpperCase());
  const ag = document.createElement("span"); ag.className = "agent"; ag.textContent = `${e.emoji} ${e.agent_name}`;
  const al = document.createElement("span"); al.className = "alter"; al.textContent = alter(e.zeit);
  kopf.append(marke, ag, al);
  const t = document.createElement("h3"); t.className = "titel"; t.textContent = e.betreff || "(ohne Betreff)";
  const an = document.createElement("p"); an.className = "vorgang";
  an.textContent = `An ${e.an} · ` + (e.grund === "antwort-an-absender" ? `Antwort an den Absender (DMARC ${e.dmarc})` : "Adresse von der festen Liste");
  const text = document.createElement("pre"); text.className = "entwurftext"; text.textContent = e.text;
  el.append(kopf, t, an, text);
  if (e.ergebnis) { const p = document.createElement("p"); p.className = "lage"; p.textContent = e.ergebnis; el.append(p); }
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
  fuss.append(a, document.createTextNode(` · Prüfsumme ${e.pruefsumme.slice(0, 12)}`));
  el.append(fuss);
  return el;
}

// Nahaus-Freigabe: ein schreibender Aufruf eines Agenten, den die Nahaus-Wache erst nach Zustimmung ausfuehrt.
async function nahausEntscheiden(f, entscheidung, knoepfe) {
  knoepfe.forEach(b => (b.disabled = true));
  const kal = f.id.startsWith("K-");
  try {
    const r = await fetch(kal ? "/api/kalender" : "/api/nahaus", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Leitstand": "1" },
      body: JSON.stringify({ id: f.id, pruefsumme: f.pruefsumme, entscheidung }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.fehler || `HTTP ${r.status}`);
    melden(entscheidung === "ja" ? (kal ? `Freigegeben. Die Google-Wache trägt ${f.id} in den Kalender ein.`
      : `Freigegeben. Die Nahaus-Wache führt ${f.id} aus.`) : `${f.id} abgelehnt.`);
    setTimeout(() => laden(true), 4000);
  } catch (e) {
    melden(`Nicht gespeichert: ${e.message}`, true);
    knoepfe.forEach(b => (b.disabled = false));
  }
}

function nahausBauen(f) {
  const el = document.createElement("article"); el.className = "karte entwurf" + (f.stand === "wartet" ? "" : " beantwortet");
  const kopf = document.createElement("div"); kopf.className = "kopf";
  const marke = document.createElement("span"); marke.className = "marke";
  const kal = f.id.startsWith("K-");
  marke.textContent = { wartet: kal ? "TERMIN-FREIGABE" : "NAHAUS-FREIGABE", "in-arbeit": "IN ARBEIT", ausgefuehrt: "AUSGEFÜHRT", abgelehnt: "ABGELEHNT", verfallen: "VERFALLEN", fehler: "FEHLER" }[f.stand] || f.stand.toUpperCase();
  const ag = document.createElement("span"); ag.className = "agent"; ag.textContent = `${f.emoji} ${f.agent_name}`;
  const al = document.createElement("span"); al.className = "alter"; al.textContent = alter(f.zeit);
  kopf.append(marke, ag, al);
  const t = document.createElement("h3"); t.className = "titel"; t.textContent = kal ? "Termin im Verwaltungskalender anlegen" : f.werkzeug;
  const v = document.createElement("p"); v.className = "vorgang";
  v.textContent = kal ? `${f.id} · trägt in den Kalender ein, lädt die genannten Gäste ein` : `${f.id} · schreibt in Nahaus`;
  el.append(kopf, t, v);
  if (f.argumente) { const pre = document.createElement("pre"); pre.className = "entwurftext"; pre.textContent = f.argumente; el.append(pre); }
  if (f.ergebnis) { const e = document.createElement("p"); e.className = "lage"; e.textContent = f.ergebnis; el.append(e); }
  const fuss = document.createElement("div"); fuss.className = "fuss";
  if (f.stand === "wartet" && lage.darf_freigeben && f.vollstaendig) {
    const ja = document.createElement("button"); ja.className = "knopf"; ja.textContent = "Freigeben";
    const nein = document.createElement("button"); nein.className = "knopf"; nein.textContent = "Ablehnen";
    const knoepfe = [ja, nein];
    ja.onclick = () => nahausEntscheiden(f, "ja", knoepfe);
    nein.onclick = () => nahausEntscheiden(f, "nein", knoepfe);
    const opt = document.createElement("div"); opt.className = "optionen"; opt.append(ja, nein); el.append(opt);
  } else if (f.stand === "wartet") {
    fuss.append(document.createTextNode(lage.darf_freigeben ? "Zu groß zum Prüfen, nur Ablehnen im Chat · " : "Nur lesen · "));
  }
  fuss.append(document.createTextNode(`Prüfsumme ${f.pruefsumme.slice(0, 12)}`));
  el.append(fuss);
  return el;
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

function zeichnen() {
  if (!lage) return;
  const entwuerfe = lage.entwuerfe || [], nahaus = lage.nahaus || [], kalender = lage.kalender || [];
  const liste = filter === "offen" ? lage.offen : filter === "erledigt" ? lage.erledigt : filter === "nahaus" ? nahaus
    : filter === "kalender" ? kalender : entwuerfe;
  const ziel = $("#karten"); ziel.textContent = "";
  liste.forEach(k => ziel.append(filter === "entwuerfe" ? entwurfBauen(k) : (filter === "nahaus" || filter === "kalender") ? nahausBauen(k) : karteBauen(k)));
  if (filter === "offen") wiedervorlagenBauen(ziel, lage.wiedervorlagen || []);
  $("#anzahl-entwuerfe").textContent = entwuerfe.filter(e => e.stand === "wartet" && !e.entschieden).length;
  $("#anzahl-nahaus").textContent = nahaus.filter(f => f.stand === "wartet").length;
  $("#anzahl-kalender").textContent = kalender.filter(f => f.stand === "wartet").length;
  const h = $("#hinweis");
  const zeilen = [];
  if (!liste.length) zeilen.push({ offen: "Nichts offen. Die Agenten haben gerade keine Entscheidung für dich.",
    erledigt: "Noch keine beantworteten Karten in den letzten 14 Tagen.",
    entwuerfe: "Keine Entwürfe in den letzten 14 Tagen.",
    nahaus: "Keine Nahaus-Freigaben.",
    kalender: "Keine Terminvorschläge." }[filter]);
  if (!lage.rc_bereit) zeilen.push("Antworten ist gerade nur im Team-Chat möglich (Zugang des Leitstands fehlt).");
  if (lage.fehler && lage.fehler.length) zeilen.push("Nicht erreichbar: " + lage.fehler.join("; "));
  h.textContent = zeilen.join(" "); h.hidden = !zeilen.length;
  $("#anzahl-offen").textContent = lage.offen.length;
  const n = lage.offen.length + nahaus.filter(f => f.stand === "wartet").length + kalender.filter(f => f.stand === "wartet").length
    + entwuerfe.filter(e => e.stand === "wartet" && !e.entschieden).length;
  const p = $("#tab-zahl"); p.textContent = n; p.hidden = !n;
  document.title = n ? `(${n}) Leitstand` : "Leitstand";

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
  const st = $("#stand");
  const pruefZeit = lage.status && lage.status.zeit ? ` · Check ${alter(lage.status.zeit)}` : "";
  st.textContent = `${lage.firma || "Agenten-Team"} · Stand ${new Date(lage.stand).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" })}${pruefZeit}`;
  st.classList.remove("alt");
}

async function laden(frisch = false) {
  try {
    const r = await fetch("/api/lage" + (frisch ? "?frisch=1" : ""), { credentials: "same-origin", cache: "no-store" });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).fehler || `HTTP ${r.status}`);
    lage = await r.json();
    zeichnen();
  } catch (e) {
    $("#stand").textContent = `Nicht aktuell: ${e.message}`; $("#stand").classList.add("alt");
  }
}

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
setInterval(() => { if (!document.hidden) laden(); }, 30000);
