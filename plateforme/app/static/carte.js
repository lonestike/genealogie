"use strict";
const NOMS = {a_faire: "à faire", en_cours: "en cours", a_valider: "à valider", complete: "complète"};
const $ = id => document.getElementById(id), svg = $("carte"), NS = "http://www.w3.org/2000/svg";
const plat = s => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[-'’]/g, " ");
const el = (t, props = {}, ...enfants) => { const e = Object.assign(document.createElement(t), props); e.append(...enfants); return e; };
let C = new Map(), choix = new Set(), filtre = null, vue;

async function charger() {
  const [contours, etats] = await Promise.all(["/api/contours", "/api/etats"].map(async u => {
    const r = await fetch(u); if (!r.ok) throw new Error(u); return r.json(); }));
  const lat0 = contours.reduce((s, c) => s + c.lat, 0) / contours.length, k = Math.cos(lat0 * Math.PI / 180);
  const xy = ([x, y]) => [x * k * 1000, -y * 1000];
  for (const c of contours) C.set(c.code, c);
  for (const e of etats.communes) Object.assign(C.get(e.code), e);
  let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
  const points = [];
  for (const c of C.values()) {
    if (c.contour.length) {
      c.forme = document.createElementNS(NS, "path");
      c.forme.setAttribute("d", c.contour.map(a => "M" + a.map(p => {
        const [x, y] = xy(p); x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y);
        return x.toFixed(1) + " " + y.toFixed(1); }).join("L") + "Z").join(""));
      svg.append(c.forme);
    } else {                                   // commune disparue avant 2015 : pas de contour connu, un point
      c.forme = document.createElementNS(NS, "circle");
      const [x, y] = xy([c.lon, c.lat]); c.forme.setAttribute("cx", x); c.forme.setAttribute("cy", y); points.push(c.forme);
    }
    c.forme.dataset.code = c.code; c.cle = plat(c.name);
  }
  svg.append(...points);
  for (const c of C.values()) {
    c.texte = document.createElementNS(NS, "text"); c.texte.textContent = c.name;
    [c.x, c.y] = xy([c.lon, c.lat]); c.texte.setAttribute("x", c.x); svg.append(c.texte);
  }
  const m = (x1 - x0) * .02;
  vue = {x: x0 - m, y: y0 - m, w: x1 - x0 + 2 * m, h: y1 - y0 + 2 * m}; vue.max = vue.w * 1.3;
  if (etats.region?.communes.length) {
    etats.region.communes.forEach(x => C.has(x) && choix.add(x)); $("voisines").checked = etats.region.voisines;
    cadrer([...choix]);
  } else {                                     // sinon, on ouvre là où du travail est commencé
    const vifs = [...C.values()].filter(c => c.status !== "a_faire").map(c => c.code); if (vifs.length) cadrer(vifs);
  }
  appliquerVue(); legende(); dessiner();
}

function cadrer(codes) {
  const b = codes.flatMap(x => [x, ...C.get(x).neighbours]).map(x => C.get(x).forme.getBBox());
  const x = Math.min(...b.map(r => r.x)), y = Math.min(...b.map(r => r.y));
  const w = Math.max(...b.map(r => r.x + r.width)) - x, h = Math.max(...b.map(r => r.y + r.height)) - y;
  Object.assign(vue, {x: x - w * .25, y: y - h * .25, w: w * 1.5, h: h * 1.5});
}
function appliquerVue() {
  svg.setAttribute("viewBox", `${vue.x} ${vue.y} ${vue.w} ${vue.h}`);
  const r = echelle();
  for (const c of svg.querySelectorAll("circle")) c.setAttribute("r", Math.min(7 * r, 9));
  const lisible = r < .32;                     // les noms n'apparaissent qu'une fois la carte assez agrandie
  svg.style.fontSize = 14 * r + "px";
  for (const c of C.values()) {
    c.texte.style.display = lisible ? "" : "none";
    if (lisible) c.texte.setAttribute("y", c.y + (c.contour.length ? 5 : 21) * r);
  }
}
const echelle = () => Math.max(vue.w / svg.clientWidth, vue.h / svg.clientHeight);
function zoomer(f, cx = svg.clientWidth / 2, cy = svg.clientHeight / 2) {
  const w = Math.min(Math.max(vue.w * f, 30), vue.max); f = w / vue.w;
  const e = echelle(), px = vue.x + vue.w / 2 + (cx - svg.clientWidth / 2) * e, py = vue.y + vue.h / 2 + (cy - svg.clientHeight / 2) * e;
  vue.x = px - (px - vue.x) * f; vue.y = py - (py - vue.y) * f; vue.w *= f; vue.h *= f; appliquerVue();
}

function legende() {
  const n = {}; for (const c of C.values()) n[c.status] = (n[c.status] || 0) + 1;
  $("legende").replaceChildren(...Object.entries(NOMS).map(([k, t]) => {
    const b = el("button", {type: "button"}, el("span", {className: "point " + k}), t[0].toUpperCase() + t.slice(1), el("b", {textContent: n[k] || 0}));
    b.setAttribute("aria-pressed", "false");
    b.onclick = () => { filtre = filtre === k ? null : k;
      [...$("legende").children].forEach((x, i) => x.setAttribute("aria-pressed", Object.keys(NOMS)[i] === filtre)); dessiner(); };
    return b; }));
}

function detail(c) {
  if (c.lots) return `${c.views_validated} vues validées sur ${c.views}`;
  return c.registers ? `${c.registers} registres repérés, inventaire à finir` : c.parent_name ? `aujourd'hui dans ${c.parent_name}` : "";
}
function dessiner() {
  const q = plat($("cherche").value.trim()), vois = new Set();
  if ($("voisines").checked) for (const x of choix) C.get(x).neighbours.forEach(v => choix.has(v) || vois.add(v));
  const ordre = {a_valider: 0, en_cours: 1, complete: 2, a_faire: 3};
  const vus = [];
  for (const c of C.values()) {
    const ok = (!filtre || c.status === filtre) && (!q || c.cle.includes(q)); if (ok) vus.push(c);
    c.forme.setAttribute("class", c.status + (ok ? "" : " loin") + (choix.has(c.code) ? " choisie" : vois.has(c.code) ? " voisine" : ""));
  }
  for (const s of [vois, choix]) for (const x of s) if (C.get(x).contour.length) svg.insertBefore(C.get(x).forme, svg.querySelector("circle"));
  vus.sort((a, b) => choix.has(b.code) - choix.has(a.code) || vois.has(b.code) - vois.has(a.code) || ordre[a.status] - ordre[b.status] || a.name.localeCompare(b.name, "fr"));
  $("choix").hidden = !choix.size; $("codes").value = [...choix].join(","); $("nvois").textContent = vois.size ? `(${vois.size})` : "";
  $("puces").replaceChildren(...[...choix].map(x => el("li", {}, el("button", {type: "button", onclick: () => basculer(x), ariaLabel: `Retirer ${C.get(x).name}`}, C.get(x).name + " ×"))));
  const max = 60;
  $("compte").textContent = !vus.length ? "Aucune commune ne correspond." : vus.length > max ? `${vus.length} communes, les ${max} premières :` : vus.length === 1 ? "1 commune" : `${vus.length} communes`;
  $("liste").replaceChildren(...vus.slice(0, max).map(c => el("li", {className: "ligne"}, el("span", {className: "point " + c.status}),
    el("a", {href: "/commune/" + c.code}, el("b", {textContent: c.name}), el("small", {textContent: [NOMS[c.status], detail(c)].filter(Boolean).join(", ")})),
    el("button", {type: "button", textContent: choix.has(c.code) ? "Retirer" : "Choisir", ariaLabel: `${choix.has(c.code) ? "Retirer" : "Choisir"} ${c.name}`, onclick: () => basculer(c.code)}))));
}
function basculer(code) { choix.has(code) ? choix.delete(code) : choix.add(code); dessiner(); }

const doigts = new Map(); let bouge = 0;
svg.addEventListener("pointerdown", e => { doigts.set(e.pointerId, e); if (doigts.size === 1) bouge = 0; });
svg.addEventListener("pointermove", e => {
  const c = C.get(e.target.dataset?.code), b = $("bulle");
  if (c && e.pointerType === "mouse" && !doigts.size) {
    b.textContent = `${c.name}, ${NOMS[c.status]}`; b.hidden = false;
    const r = svg.getBoundingClientRect();
    b.style.transform = `translate(${Math.max(0, Math.min(e.clientX - r.left + 14, r.width - b.offsetWidth - 6))}px, ${Math.max(0, e.clientY - r.top - 38)}px)`;
  } else b.hidden = true;
  const avant = doigts.get(e.pointerId); if (!avant || !vue) return;
  const autre = [...doigts.values()].find(d => d.pointerId !== e.pointerId), r = svg.getBoundingClientRect();
  if (autre) {
    const d = p => Math.hypot(p.clientX - autre.clientX, p.clientY - autre.clientY);
    zoomer(d(avant) / Math.max(d(e), 1), (e.clientX + autre.clientX) / 2 - r.left, (e.clientY + autre.clientY) / 2 - r.top); bouge = 99;
  } else {
    const dx = e.clientX - avant.clientX, dy = e.clientY - avant.clientY; bouge += Math.abs(dx) + Math.abs(dy);
    if (bouge > 5) { svg.setPointerCapture(e.pointerId); svg.classList.add("glisse"); const k = echelle(); vue.x -= dx * k; vue.y -= dy * k; appliquerVue(); }
  }
  doigts.set(e.pointerId, e);
});
for (const t of ["pointerup", "pointercancel"]) svg.addEventListener(t, e => { doigts.delete(e.pointerId); svg.classList.remove("glisse"); });
svg.addEventListener("pointerleave", () => { $("bulle").hidden = true; });
svg.addEventListener("click", e => { const x = e.target.dataset?.code; if (x && bouge <= 5) basculer(x); });
svg.addEventListener("wheel", e => { e.preventDefault(); const r = svg.getBoundingClientRect(); if (vue) zoomer(Math.exp(e.deltaY * .0015), e.clientX - r.left, e.clientY - r.top); }, {passive: false});
$("plus").onclick = () => vue && zoomer(.6); $("moins").onclick = () => vue && zoomer(1.7);
$("cherche").oninput = dessiner; $("voisines").onchange = dessiner;
addEventListener("resize", () => vue && appliquerVue());
charger().catch(() => { $("compte").textContent = "La carte n'a pas pu être chargée. Rechargez la page."; });
