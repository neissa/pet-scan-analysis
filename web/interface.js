// --- dossier de travail : choix, chargement en arrière-plan, reconstruction de la page ---
// Suit un chargement en cours ; à la fin, reconstruit la page (en cas d'erreur ou d'annulation l'ancien volume reste affiché).
// Renvoie le statut final ("ready", "error", "cancelled", "idle"). Pendant le chargement, « Charger » est désactivé (pas de double clic).
async function watch(rebuild = true) {
  for (;;) {
    const s = await (await fetch("/status")).json(), loading = s.status === "loading";
    for (const id of ["open", "eopen"]) { $(id).disabled = loading; $(id).title = loading ? "Chargement en cours : attendez la fin ou annulez-le" : ""; }
    if (s.message) toast(s.message, loading, s.progress, loading ? { cancel: "load" } : { ok: s.status === "cancelled" });
    if (!loading) { if (s.status === "ready") await (rebuild ? start() : afterCt()); return s.status; }
    await sleep(700);
  }
}

async function start() {
  const info = await (await fetch("/info")).json();
  // code Python changé (ou serveur d'une version précédente) : ses routes ne sont pas celles de cette page
  if (info.dev) {  // build interne : relance du serveur (le bouton attend que /info réponde de nouveau, puis recharge)
    $("restart").hidden = false;
    $("restart").onclick = async () => {
      $("restart").disabled = true; toast("Relance du serveur Python…", true);
      try { await fetch("/restart", { method: "POST" }); } catch {}
      await sleep(1500);  // l'ancien serveur s'arrête après 0,5 s : ne pas recharger sur lui
      for (let k = 0; k < 60; k++) { await sleep(500); try { if ((await fetch("/info")).status) { location.reload(); return; } } catch {} }
      $("restart").disabled = false; toast("Le serveur ne répond pas : relancez-le à la main.");
    };
  }
  if (info.stale !== false && $("stale").hidden) { $("stale").hidden = false; toast($("stale").textContent + " Sinon, certaines fonctions (dont l'évolution) répondent « Adresse inconnue »."); }
  browseOk = !!info.browse;  // sélecteur de dossier natif disponible côté serveur (tkinter)
  $("sfolder").readOnly = browseOk || !!window.PetScanAndroid;
  syncCalc(!!info.calc_cache, !!info.calc_cache_forced_off);
  srsPoll();  // liste des séances (aussi pour l'export PDF)
  if (!info.loaded) { showEmpty(info.recent || []); return watch(); }
  $("folder").value = info.folder || "";
  await build(info);
}

// Patient : cadre replié par défaut (l'identité ne s'affiche pas d'office) ; masqué s'il n'y a rien (démo).
async function loadPatient() {
  const p = await (await fetch("/patient")).json();
  window.patientInfo = p;
  sessDate.a = fmtDate(p["Date de l'examen"]); showDates();
  const keys = Object.keys(p);
  $("patient").hidden = !keys.length;
  $("patient").open = false;
  $("patientgrid").replaceChildren(...keys.flatMap(k => {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = k; dd.textContent = p[k];  // textContent : jamais d'injection HTML depuis le DICOM
    return [dt, dd];
  }));
  renderSteps();  // la date d'examen dit si cette séance est la référence
}

// Hauteur commune des images (--vh) : les 3 vues d'une ligne (largeur = hauteur × rapport d'aspect physique) remplissent la largeur.
function layout() {
  const m = document.querySelector("main");
  if (!shape) return;
  const sum = SLICES.reduce((s, v) => { const [W, H] = mmSize(v); return s + W / H; }, 0);
  const zc = matchMedia("(pointer: coarse)").matches ? 44 : 28;  // colonne du curseur de zoom (44 px au tactile)
  const free = m.clientWidth - 32 - zc - 3 * 12 - 3 * 2 - 2;  // padding, curseur de zoom, 3 écarts, bordures, marge d'arrondi
  m.style.setProperty("--vh", Math.max(120, Math.floor(free / sum)) + "px");
  drawAll();
}

const ROWNAME = { a: "A", b: "B", m: "Mix" };
const VNAME = { axial: "axiale", coronal: "coronale", sagittal: "sagittale", mip: "MIP" };
// Date de chaque lot d'images dans les légendes : JJ/MM, avec l'année (JJ/MM/AAAA) si ce n'est pas l'année en cours. Entrée : « JJ/MM/AAAA » du DICOM.
const fmtDate = d => { const m = /^(\d\d)\/(\d\d)\/(\d{4})$/.exec(d || ""); return !m ? "" : +m[3] === new Date().getFullYear() ? `${m[1]}/${m[2]}` : d; };
const sessDate = { a: "", b: "" };
function showDates() {
  for (const e of document.querySelectorAll("[data-rd]")) e.textContent = ROWNAME[e.dataset.rd] + (sessDate[e.dataset.rd] ? " " + sessDate[e.dataset.rd] : "");
}
const SPLITBAR = `<div class="splitbar"><div class="knob" role="slider" tabindex="0" aria-label="Séparation A | B" ` +
                 `aria-valuemin="0" aria-valuemax="100"></div></div>`;
// Une image (vue v, ligne r) ; la ligne mix porte la poignée de séparation A | B au-dessus de l'image.
const fig = (v, r) => `<figure class="${r === "m" ? "mix " : ""}${r === "a" ? "" : "cmponly"}"${r === "a" ? "" : " hidden"}>` +
  (r === "m" ? SPLITBAR : "") +
  `<figcaption><span${r === "m" ? ' data-rn="m"' : ` data-rd="${r}"`}>${ROWNAME[r]}</span> · ${v} ` +
  (v === "mip" && r !== "a" ? "<b>de face</b>" : `<b data-n="${v}"${r === "a" ? ` id="n-${v}"` : ""}></b>`) + `</figcaption>` +
  `<div class="wrap"><img id="img-${key(v, r)}" alt="Coupe ${VNAME[v]}, séance ${ROWNAME[r]}">` +
  (r === "m" ? `<img id="img-${v}-f" class="flipb" alt="" aria-hidden="true" hidden>` : "") +  // Alterner A / B : B recalée par-dessus
  `<canvas id="cv-${key(v, r)}"></canvas>` + (r === "m" ? `<span class="fliplab" aria-hidden="true" hidden></span>` : "") + `</div>` +
  (v === "mip" && r === "a" ? `<input type="range" id="s-mip" aria-label="Angle du MIP">` : "") + `</figure>`;

// Écran vide : carte « Ouvrir un dossier DICOM » et dossiers récents (liste vide si les récents sont désactivés dans les réglages)
function showEmpty(recent) {
  document.body.classList.add("noimg"); $("empty").hidden = false;
  $("erecentbox").hidden = !recent.length;
  $("erecent").replaceChildren(...recent.map(f => {
    const li = document.createElement("li"), b = document.createElement("button");
    b.type = "button"; b.textContent = f; b.title = "Ouvrir ce dossier";  // textContent : chemin affiché tel quel, jamais interprété
    b.onclick = () => { $("sfolder").value = f; srsAddFolder(true); };  // le pool est la seule entrée : la 1re séance prête s'affiche
    li.append(b); return li;
  }));
}
// ===== ux2 : modales natives (showModal : focus piégé, Échap ferme) ; le focus revient à l'élément qui l'avait à l'ouverture =====
function ux2Open(id) {
  const d = $(id);
  if (d.open) return;
  const from = document.activeElement;
  // le toast (progression, erreurs) passe dans la modale pour rester au premier plan, au-dessus du voile
  d.addEventListener("close", () => { document.body.append($("toast")); if (from && from.isConnected) from.focus(); }, { once: true });
  d.append($("toast"));
  d.showModal();
}
// Séances : bouton-icône du haut et « Ouvrir un dossier DICOM » de l'écran d'accueil ; reste ouverte pendant le chargement (barre globale)
$("ux2-sessbtn").onclick = $("eopen").onclick = () => ux2Open("ux2-sessions");

async function build(info) {
  document.body.classList.remove("noimg"); $("empty").hidden = true;
  $("glob").textContent = "SUVmax global : " + info.suv_max.toFixed(2);
  shape = info.shape; spacing = info.spacing;
  rev++;  // autre séance : nouvelles URL d'images (même URL = le navigateur peut resservir l'image de la séance précédente, ex. MIP de face)
  ms.length = 0; pending = null; lastMove = null; marker = null; showRes(); zeroOffsets();
  if (playTimer) { clearInterval(playTimer); playTimer = 0; }
  // grille : une ligne par séance (curseur vertical de zoom + 3 vues), puis une seule série de curseurs de coupe par colonne
  $("views").innerHTML = ROWS.map(r => `<div class="vrow${r === "a" ? "" : " cmponly"}"${r === "a" ? "" : " hidden"}>` +
      `<div class="zcol"><input type="range" class="zoomr" id="zr-${r}" min="1" max="16" step="any" value="1" ` +
      `aria-label="Zoom des vues (ligne ${ROWNAME[r]})" title="Zoom, centré sur le point courant (molette)"></div>` +
      SLICES.map(v => fig(v, r)).join("") + `</div>`).join("") +
    `<div class="vrow"><div></div>` + SLICES.map(v => `<input type="range" id="s-${v}" aria-label="Coupe ${VNAME[v]}">`).join("") + `</div>`;
  $("miprow").innerHTML = "<div></div>" + ROWS.map(r => fig("mip", r)).join("") + `<div class="miptools"><button id="play" disabled>Lecture</button> <button id="avatarbtn" type="button">Avatar 3D</button>` +
    `<p class="hint">Le curseur d'angle (ou la molette sur le MIP, 10° par cran) fait tourner le MIP de A autour de l'axe vertical ; B et le mix restent de face.</p></div>`;
  $("play").onclick = togglePlay;
  $("avatarbtn").onclick = () => {  // mêmes lésions que la page : seuil, volume mini, zones exclues, choix de validation (clé dans le fragment, non envoyée au serveur)
    $("avatarfr").src = `/avatar?thr=${$("thrmode").value === "percist" && percist.ref ? "percist" : encodeURIComponent($("thr").value)}&vmin=${parseFloat($("volmin").value) || 0}${exclQ()}#${encodeURIComponent(valKey())}`;
    $("avatardlg").showModal();
  };
  for (const z of document.querySelectorAll(".zoomr")) z.oninput = () => setZoom(+z.value);
  setupSplit();
  // couches CT : « Aucun CT » puis une couche par série du dossier
  curCt = info.ct_uid || "";
  const layers = [{ uid: "", label: "Aucun CT" }, ...(info.ct_series || []).map(c => ({ uid: c.uid,
    label: `${c.desc} · ${c.n} coupes` + (c.couverture < 0.9 ? ` · partiel (${Math.round(c.couverture * 100)} %)` : "") }))];
  $("ctlayers").replaceChildren(...layers.map(l => checkLabel("radio", l.uid, l.uid === curCt, l.label, "ctl")));
  $("lpet").checked = true;
  $("fz").hidden = !info.ct;  // pas de CT dans le dossier : pas de fusion, de mesure CT ni d'organes
  $("orgbox").hidden = !info.ct;
  $("srcbox").hidden = !info.ct;
  $("mode").value = info.ct ? "fusion" : "pet";
  $("src").value = "pet";
  syncSrc();
  for (const [v, ax] of views) {
    zoom[v] = { z: 1, x0: 0, y0: 0 };
    for (const r of ROWS) setupImg(v, r);
    const s = sliders[v] = $("s-" + v);
    if (ax !== null) {
      s.max = info.shape[ax] - 1;
      s.value = Math.floor(info.shape[ax] / 2);
    } else {  // MIP : le curseur est l'angle de rotation, de 0 à 350° par pas de 10°
      s.min = 0; s.max = 350; s.step = 10; s.value = 0;
    }
    // autocentrage : les coupes suivent, et la vue du curseur bougé est toujours rafraîchie (MIP compris)
    s.oninput = () => { if (autoCenter) recenter(); for (const w of autoCenter ? new Set([...SLICES, v]) : [v]) refreshView(w); if (document.activeElement !== s) sayCut(v); };
  }
  // comparaison : on repart de la séance A seule ; si le serveur a déjà une séance B recalée, l'interface la reprend
  cmpMode = "a"; setCmpReady(false);
  layout();
  refresh();
  lesions();
  loadPatient();
  loadRefs();
  watchOrgans();
  watchMips();
  watchCompare();
}

// position d'un pointeur en fractions de l'image affichée
const fracIn = (el, x, y) => { const b = el.getBoundingClientRect(); return [(x - b.left) / b.width, (y - b.top) / b.height]; };
// zoom z (borné) tel que le point X, Y de l'image entière reste sous la position mx, my de l'image affichée
function zoomAt(v, z, [X, Y], [mx, my]) {
  const z2 = clamp(z, 1, 16), w = 1 / z2;
  zoom[v] = { z: z2, x0: clamp(X - mx * w, 0, 1 - w), y0: clamp(Y - my * w, 0, 1 - w) };
  if (v !== "mip") syncZoom(z2);
  refreshView(v);
}
// pas de d sur le curseur d'une vue ; le MIP tourne par 10° et boucle
function stepSlider(v, d) {
  const s = sliders[v];
  s.value = v === "mip" ? ((+s.value + d * 10) % 360 + 360) % 360 : clamp(+s.value + d, 0, +s.max);
  s.dispatchEvent(new Event("input"));
}

// Événements d'une image (vue v, ligne r) : clic, survol (règle, loupe, organe), molette (coupes) et Ctrl + molette (zoom).
function setupImg(v, r) {
  const k = key(v, r), img = $("img-" + k);
  let raf = 0;
  imgBusy[k] = dirty[k] = false;
  img.onload = () => { drawCell(v, r); updateLoupe(); settled(v, r); prefetch(v, r); upgradePng(v, r); };
  img.onerror = () => settled(v, r);
  img.onclick = e => onClick(v, r, ...fracIn(img, e.clientX, e.clientY));
  // trait de la règle et loupe suivent la souris (une image par frame)
  img.onmousemove = e => {
    if (!e.touch && Date.now() - lastTouch < 800) return;  // souris synthétisées par le tactile : ignorées
    lastMove = { v, r, x: e.clientX, y: e.clientY, touch: !!e.touch };
    organTip(v, r, e.clientX, e.clientY);
    if (raf) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      if (pending && pending.v === v && pending.i === curFor(v, r) && lastMove)
        pending.cur = toFull(v, ...fracIn(img, lastMove.x, lastMove.y));
      draw(v); updateLoupe();
    });
  };
  img.onmouseleave = () => { lastMove = null; updateLoupe(); $("tip").hidden = true; };
  // Tactile : appui long = loupe ×4 qui suit le doigt, relâcher = clic à cet endroit ; un glissement avant 0,35 s reste un défilement.
  // Glisser-déposer et menu natifs de l'image sont annulés.
  img.draggable = false;
  img.ondragstart = img.oncontextmenu = e => e.preventDefault();
  let hold = 0, held = false, p0 = null, pinch = null;
  // Pincement à deux doigts : zoom et déplacement ; le point de l'image sous le milieu des doigts les suit (comme Ctrl + molette)
  const mid2 = e => { const b = img.getBoundingClientRect(), [a, c] = e.touches;
    return { mx: ((a.clientX + c.clientX) / 2 - b.left) / b.width, my: ((a.clientY + c.clientY) / 2 - b.top) / b.height,
             d: Math.hypot(a.clientX - c.clientX, a.clientY - c.clientY) }; };
  const stop = () => { clearTimeout(hold); held = false; lastMove = null; updateLoupe(); $("tip").hidden = true; };
  img.addEventListener("touchstart", e => {
    lastTouch = Date.now(); clearTimeout(hold); held = false;
    if (e.touches.length === 2) {  // début du pincement : on annule la loupe et on retient le point d'ancrage
      lastMove = null; updateLoupe();
      const m = mid2(e);
      pinch = { d0: m.d || 1, z0: zoom[v].z, anchor: toFull(v, m.mx, m.my), used: false };
      return;
    }
    if (e.touches.length !== 1) return;
    const t = e.touches[0]; p0 = [t.clientX, t.clientY];
    hold = setTimeout(() => { held = true; img.onmousemove({ clientX: p0[0], clientY: p0[1], touch: true }); updateLoupe(); }, 350);
  }, { passive: true });
  img.addEventListener("touchmove", e => {
    lastTouch = Date.now();
    if (pinch && e.touches.length === 2) {
      e.preventDefault();
      const m = mid2(e);
      pinch.used = true;
      return zoomAt(v, pinch.z0 * m.d / pinch.d0, pinch.anchor, [m.mx, m.my]);
    }
    const t = e.touches[0];
    if (!held) { if (Math.hypot(t.clientX - p0[0], t.clientY - p0[1]) > 10) clearTimeout(hold); return; }
    e.preventDefault();  // plus de défilement pendant que la loupe suit le doigt
    img.onmousemove({ clientX: t.clientX, clientY: t.clientY, touch: true });
  }, { passive: false });
  img.addEventListener("touchend", e => {
    lastTouch = Date.now();
    if (pinch) {  // fin du pincement : pas de clic synthétique ; le doigt restant ne déclenche ni loupe ni clic
      if (pinch.used) e.preventDefault();
      if (e.touches.length === 0) pinch = null;
      return clearTimeout(hold);
    }
    if (!held) return clearTimeout(hold);
    e.preventDefault();  // pas de clic synthétique en plus
    const t = e.changedTouches[0], at = fracIn(img, t.clientX, t.clientY);
    stop();
    onClick(v, r, ...at);
  });
  img.addEventListener("touchcancel", () => { pinch = null; stop(); });
  img.addEventListener("wheel", e => {
    const dy = e.deltaY || e.deltaX;  // Maj + molette : certains navigateurs passent en défilement horizontal
    if (e.ctrlKey) {  // Ctrl + molette : zoom centré sur la souris, le point sous le curseur reste fixe
      e.preventDefault();
      const at = fracIn(img, e.clientX, e.clientY);
      return zoomAt(v, zoom[v].z * (dy < 0 ? 1.25 : 0.8), toFull(v, ...at), at);
    }
    // molette seule : coupe suivante (vers le haut) ou précédente, Maj = ×10 ; MIP : angle ±10°
    const s = sliders[v];
    if (!s || s.disabled || !dy || (v === "mip" && r !== "a")) return;
    e.preventDefault();
    stepSlider(v, (dy < 0 ? 1 : -1) * (e.shiftKey ? 10 : 1));
  }, { passive: false });
}

// Ligne mix : poignée(s) au-dessus des images, toutes liées à la même position split (0..1) ; souris, doigt ou flèches (±1 %).
function setSplit(f) {
  split = Math.round(clamp(f, 0, 1) * 1000) / 1000;
  for (const k of document.querySelectorAll(".knob")) { k.style.left = split * 100 + "%"; k.setAttribute("aria-valuenow", Math.round(split * 100));
    k.setAttribute("aria-valuetext", `A ${Math.round(split * 100)} %, B ${100 - Math.round(split * 100)} %`); }
  if (!cmpReady || mixMode() !== "swipe") return;
  for (const [v] of views) { loadImg(v, "m"); drawCell(v, "m"); }
}
function setupSplit() {
  for (const bar of document.querySelectorAll(".splitbar")) {
    const at = e => { const b = bar.getBoundingClientRect(); setSplit((e.clientX - b.left) / b.width); };
    bar.onpointerdown = e => {
      e.preventDefault(); bar.setPointerCapture(e.pointerId); bar.querySelector(".knob").focus(); at(e);
      bar.onpointermove = at;
      bar.onpointerup = bar.onpointercancel = () => { bar.onpointermove = null; };
    };
    bar.querySelector(".knob").onkeydown = e => {
      const d = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1 }[e.key];
      if (!d) return;
      e.preventDefault(); setSplit(split + d / 100);
    };
  }
  setSplit(split);
}
// Ligne du bas : mix A | B (poignée visible) ou différence A − B.
function syncMix() {
  const sw = mixMode() === "swipe";
  document.querySelectorAll("[data-rn=m]").forEach(e => e.textContent = sw ? "A | B" : mixMode() === "flip" ? "A ⇄ B" : "A − B");
  document.querySelectorAll(".splitbar").forEach(e => e.hidden = !sw);
  $("diffhint").hidden = !cmpReady || mixMode() !== "diff";
  if (cmpMode === "swipe" || cmpMode === "diff") cmpMode = mixMode() === "flip" ? "a" : mixMode();
  syncFlip();
}
// Séance B prête ou non : affiche ou masque les lignes B et mix (et les MIP correspondants).
function setCmpReady(on) {
  cmpReady = on;
  document.querySelectorAll(".cmponly").forEach(e => e.hidden = !on);
  $("cmpui").hidden = !on; $("cmphint").hidden = on;
  if (!on) cmpMode = "a";
  syncMix();
}

// MIP rotatif : le serveur calcule les images (tous les 10°) en arrière-plan ; lecture et curseur s'activent quand tout est prêt.
let mipToken = 0, playTimer = 0;
async function watchMips() {
  const my = ++mipToken, play = $("play");
  mipsReady = false; syncMip(); play.textContent = "Calcul du MIP…"; bgToast("mip", "Calcul du MIP rotatif…", 0);
  for (let k = 0; k < 300 && my === mipToken; k++) {
    const r = await (await fetch("/mips")).json();
    if (my !== mipToken) return;  // une autre séance a pris le relais (et son propre toast)
    if (r.ready >= r.total) { mipsReady = true; syncMip(); play.textContent = playTimer ? "Pause" : "Lecture"; bgToast("mip", ""); return; }
    play.textContent = `Calcul du MIP… ${Math.round(100 * r.ready / r.total)} %`;
    bgToast("mip", "Calcul du MIP rotatif…", r.ready / r.total);
    await sleep(500);
  }
  if (my === mipToken) bgToast("mip", "");
}
// Alignement fin : trois curseurs (z, y, x) par séance. Chaque séance se décale indépendamment ; tableau et mesures suivent.
const AXES = [["z", "tête (+) / pieds (−)"], ["y", "arrière (+) / avant (−)"], ["x", "gauche du patient (+) / droite (−)"]];
function buildOffsets() {
  $("offs").innerHTML = ["A", "B"].map(s => `<fieldset class="layers"><legend>Séance ${s}</legend>` +
    AXES.map(([a, hint], k) => `<label class="row"><span>${a} · ${hint} <b id="o${s}${k}v">0</b></span>` +
      `<input id="o${s}${k}" type="range" min="-40" max="40" step="1" value="0"></label>`).join("") +
    `<button id="o${s}r">Remettre à zéro</button></fieldset>`).join("");
  for (const s of ["A", "B"]) {
    for (let k = 0; k < 3; k++) $(`o${s}${k}`).oninput = () => { off[s][k] = +$(`o${s}${k}`).value; offLabel(s, k); offChanged(); };
    $(`o${s}r`).onclick = () => { zeroOffsets(s); offChanged(); };
  }
}
function offLabel(s, k) {
  const v = off[s][k];
  $(`o${s}${k}v`).textContent = `${v > 0 ? "+" : ""}${v} vox ≈ ${(v * (spacing ? spacing[k] : 1.6)).toFixed(1)} mm`;
}
function zeroOffsets(s = null) {
  for (const t of s ? [s] : ["A", "B"]) for (let k = 0; k < 3; k++) { off[t][k] = 0; $(`o${t}${k}`).value = 0; offLabel(t, k); }
}
// Alignement automatique de B sur A (A reste fixe) : le serveur renvoie le nouveau décalage de B, on règle les curseurs.
// « Autour de l'affichage » : zone de ±70 mm autour des coupes affichées (précis au voxel) ; « Corps entier » : tout le volume.
// fromCenter : appelé par l'autocentrage (zone autour de l'affichage, résultat aussi en toast : section repliée possible)
async function autoAlign(fromCenter = false) {
  const btn = $("autoalign"), local = fromCenter || $("aascope").value === "local";
  btn.disabled = true; $("aamsg").textContent = "Alignement en cours…";
  if (fromCenter) toast("Autocentrage : alignement de B sur A…", true);
  try {
    const r = await (await fetch(`/autoalign?scope=${local ? "local" : "global"}&c=${cur("axial")},${cur("coronal")},${cur("sagittal")}` +
                                 `&oa=${offParam("A")}&ob=${offParam("B")}`)).json();
    if (r.error) { $("aamsg").textContent = r.error; fromCenter ? toast(r.error) : say(r.error, true); return; }
    const val = r.ob.map(v => -v), limited = val.some(v => Math.abs(v) > 40);
    for (let k = 0; k < 3; k++) { off.B[k] = clamp(val[k], -40, 40); $(`oB${k}`).value = off.B[k]; offLabel("B", k); }
    const sc = fr(r.score.toFixed(2));
    $("aamsg").textContent = `B ${r.e.every(v => v === 0) ? "déjà alignée" : "recalée de (z ; y ; x) = " + r.e.map(v => -v).join(" ; ") + " voxels"}` +
      ` — corrélation du squelette ${sc}` + (r.score < 0.3 ? " (faible : peu d'os dans la zone, essayez « Corps entier » ou une autre coupe)" : "") +
      (limited ? ". Décalage limité à ±40 voxels." : ".");
    if (fromCenter) toast("Autocentrage : " + $("aamsg").textContent, false, null, { ok: true }); else say($("aamsg").textContent);
    offChanged();
  } catch (e) { $("aamsg").textContent = OFFLINE; fromCenter ? toast(OFFLINE) : say(OFFLINE, true); }
  finally { btn.disabled = false; }
}

let offT = 0;
function offChanged() {
  refresh(); drawAll();
  clearTimeout(offT); offT = setTimeout(() => { lesions(); remeasure(); }, 350);  // tableau et mesures suivent, après une courte pause
}

// Le MIP tourné n'existe que pour la séance A (B et le mix sont de face) : curseur et lecture actifs quand les images sont prêtes.
function syncMip() {
  const s = sliders.mip;
  if (!s) return;
  s.disabled = !mipsReady; $("play").disabled = !mipsReady;
}

// Comparaison de deux séances : B, choisie dans le pool, est recalée sur A par le serveur (quelques secondes) ; on suit sa progression.
async function openCompare() {
  const id = $("srs-b").value;
  if (!id) return srsSay("Aucune autre séance prête dans la liste : ajoutez le dossier de la séance B, puis « Comparer ».", true);
  const r = await srsPost("/srs/compare", { id });
  if (r.error) return;
  if (r.started === false) return srsSay("Une comparaison est déjà en cours : attendez la fin ou annulez-la.", true);
  zeroOffsets("B");  // nouvelle séance B : son décalage manuel repart de zéro
  watchCompare();
}
// Séance A : celle du pool choisie devient la séance affichée (sans relecture si son volume complet est encore en mémoire)
async function srsShowA(id) {
  const r = await srsPost("/srs/show", { id });
  if (r.started === false) srsSay("Un chargement est déjà en cours : attendez la fin ou annulez-le.", true);
  else if (r.started) return watch();  // build() referme la modale ; -> état final du chargement ("ready"…)
}
async function watchCompare() {
  for (;;) {
    const s = await (await fetch("/cstatus")).json(), loading = s.status === "loading";
    $("cload").disabled = loading; $("cload").title = loading ? "Comparaison en cours : attendez la fin ou annulez-la" : "";
    if (loading) { toast(s.message, true, s.progress, { cancel: "compare" }); await sleep(700); continue; }
    toast(s.status === "error" || s.status === "cancelled" ? s.message : "", false, null, { ok: s.status === "cancelled" });
    setCmpReady(!!s.ready);
    sessDate.b = s.ready ? fmtDate(s.date_b) : ""; showDates();
    if (s.ready) {
      const mm = (s.shift_mm || []).map(fr).join(" ; ");
      $("cinfo").textContent = `A : ${s.date_a || "?"}${s.weight_a ? " (" + s.weight_a + ")" : ""} · B : ${s.date_b || "?"}${s.weight_b ? " (" + s.weight_b + ")" : ""}. ` +
        `B décalée de (z ; y ; x) = ${mm} mm` + (s.score != null ? `, corrélation du squelette ${fr(s.score.toFixed(2))}` : ", sans recalage (pas de CT)") +
        ". Translation seule : la tête et les membres peuvent rester décalés. Les SUV ne sont comparables que si les conditions d'acquisition sont proches." + (s.warning ? ` ⚠ ${s.warning}.` : "");
      rev++; lesions(); refresh();
    }
    return;
  }
}

function togglePlay() {
  const play = $("play");
  if (playTimer) { clearInterval(playTimer); playTimer = 0; play.textContent = "Lecture"; return; }
  play.textContent = "Pause";
  playTimer = setInterval(() => { const s = sliders.mip; s.value = (+s.value + 10) % 360; refreshView("mip"); }, reduceMotion.matches ? 1000 : 150);
}

// Après un changement de série CT : mêmes coupes, nouvelle image, organes et mesures CT recalculés.
function afterCt() { toast(""); rev++; refresh(); watchOrgans(true); remeasure(); }

// Organes : calculés par le serveur en arrière-plan ; la case s'active quand c'est prêt, avec légende et tableau.
let orgToken = 0;
async function watchOrgans(keep = false) {  // keep : remettre la surcouche si elle était active (changement de CT)
  const my = ++orgToken, box = $("orgs"), was = keep && box.checked;
  box.checked = false; box.disabled = true; $("organs").hidden = true; $("tip").hidden = true;
  nodeList = []; renderNodes(); loadNodes();  // ganglions de la nouvelle séance (ou du nouveau CT) : calculés après les organes
  bgToast("nodes", ""); bgToast("organs", "Segmentation des organes…");
  for (let k = 0; k < 180 && my === orgToken; k++) {
    const r = await (await fetch("/organs")).json();
    if (my !== orgToken) return;
    if (r.status === "unavailable") { $("orgbox").hidden = true; bgToast("organs", ""); return; }
    if (r.status === "ready") {
      bgToast("organs", ""); watchNodesToast(my, r.nodes);
      $("orgmsg").textContent = ""; $("orgbox").removeAttribute("aria-busy");
      $("orgtbl").innerHTML = "<tr><th style='text-align:left'>Organe</th><th>Volume ml</th><th>SUVmax</th><th>SUVmean</th><th>HU moyen</th></tr>" +
        r.organes.map(o => `<tr><td style="text-align:left"><span style="color:${o.couleur}">■</span> ${o.nom}</td><td>${o.volume_ml.toFixed(0)}</td>` +
                           `<td>${o.suv_max.toFixed(1)}</td><td>${o.suv_mean.toFixed(1)}</td><td>${o.hu_mean.toFixed(0)}</td></tr>`).join("");
      $("organs").hidden = false; box.disabled = false;
      showOrgMethod(r); if (r.job && r.job.running) watchOrgJob(my);
      if (was) { box.checked = true; refresh(); }
      lesions();  // la localisation des points de fixation n'est disponible qu'une fois les organes calculés
      return;
    }
    $("orgmsg").textContent = "Segmentation des organes…"; $("orgbox").setAttribute("aria-busy", "true");
    await sleep(1000);
  }
  if (my === orgToken) bgToast("organs", "");
}
// Méthode qui a produit les organes affichés, et recalcul à la demande (les précédents restent jusqu'au résultat).
function showOrgMethod(r) {
  const job = r.job, busy = !!(job && job.running);
  $("orgmethod").textContent = busy ? (job.method === "totalseg" ?
    "Calcul TotalSegmentator en cours : plusieurs minutes, bien davantage sans carte graphique. Les organes actuels restent affichés." :
    "Recalcul par les règles en cours…") : `Méthode : ${r.method === "totalseg" ? "TotalSegmentator" : "règles (rapide, approximatif)"}` +
    (r.method === "totalseg" && job && job.device ? job.device === "gpu" ? ", calculé sur la carte graphique" :
      ", calculé sur le processeur (carte graphique non détectée)" : "");
  $("orgrules").disabled = $("orgts").disabled = busy;
  $("orgerr").textContent = (job && job.error) || ""; $("orgerr").hidden = !$("orgerr").textContent;
}
async function watchOrgJob(my) {
  while (my === orgToken) {
    await new Promise(r => setTimeout(r, 2000));
    const r = await fetch("/organs").then(x => x.json()).catch(() => null);
    if (my !== orgToken || !r) continue;
    if (r.job && r.job.running) continue;
    showOrgMethod(r);
    if (!(r.job && r.job.error)) { rev++; refresh(); watchOrgans(true); }  // relit /organs : méthode et carte utilisée
    return;
  }
}
async function computeOrgans(method) {
  const res = await postJson(`/organs/compute?method=${method}`, {}), j = await res.json().catch(() => ({}));
  if (j.guide) return openTsGuide();
  if (!res.ok) { $("orgerr").textContent = j.error || "Recalcul impossible."; $("orgerr").hidden = false; return; }
  showOrgMethod({ job: { method, running: true } });
  watchOrgJob(orgToken);
}
async function openTsGuide() {
  const g = await (await fetch("/organs/guide")).json();
  $("tsbody").hidden = !g.steps.length; $("tscheck").hidden = !g.steps.length;
  $("tsmsg").textContent = g.steps.length ? "" : "TotalSegmentator n'est pas disponible sur cet appareil : utilisez NETScan sur un ordinateur.";
  $("tssteps").replaceChildren(...g.steps.map(s => {
    const li = document.createElement("li"), code = document.createElement("code"), b = document.createElement("button");
    code.textContent = s.commande; b.type = "button"; b.textContent = "Copier";
    b.setAttribute("aria-label", `Copier la commande : ${s.titre}`);
    b.onclick = () => navigator.clipboard.writeText(s.commande).then(() => { b.textContent = "Copié"; },
      () => { b.textContent = "Sélectionnez la commande"; });
    li.append(s.titre, code, b);
    return li;
  }));
  ux2Open("tsdlg");
}
$("orgrules").onclick = () => computeOrgans("regles");
$("orgts").onclick = () => computeOrgans("totalseg");
$("tscheck").onclick = async () => {
  const g = await (await fetch("/organs/guide")).json();
  $("tsmsg").textContent = g.available ? "TotalSegmentator détecté : fermez ce guide et lancez le recalcul." :
    "Toujours introuvable : vérifiez que chaque commande s'est terminée sans erreur.";
};

// Les ganglions candidats sont calculés par le serveur juste après les organes : un toast tant que ce n'est pas fini.
async function watchNodesToast(my, state) {
  for (let k = 0; k < 120 && my === orgToken && state === "computing"; k++) {
    bgToast("nodes", "Détection des ganglions candidats…");
    await sleep(1500);
    state = (await fetch("/organs").then(x => x.json()).catch(() => ({}))).nodes;
  }
  if (my === orgToken) bgToast("nodes", "");
}

// Nom de l'organe sous la souris (si la surcouche est active) ; une requête à la fois.
let tipBusy = false;
async function organTip(v, row, x, y) {
  const tip = $("tip");
  if (!$("orgs").checked) { tip.hidden = true; return; }
  if (tipBusy) return;
  tipBusy = true;
  const r = $("img-" + key(v, row)).getBoundingClientRect(), [X, Y] = toFull(v, (x - r.left) / r.width, (y - r.top) / r.height);
  try {
    const o = await (await fetch(`/organ_at?view=${v}&i=${cur(v)}&fx=${X}&fy=${Y}&oa=${offParam("A")}`)).json();
    tip.hidden = !o.nom || v === "mip"; tip.textContent = o.nom || "";
    tip.style.left = (x + 14) + "px"; tip.style.top = (y + 14) + "px";
  } finally { tipBusy = false; }
}

// Source de mesure : « Région % » pour le TEP, « Tolérance HU » pour le CT ; réglages visibles avec l'outil « Mesure auto ».
function syncSrc() {
  const ct = $("src").value === "ct";
  $("pctbox").hidden = ct; $("tolbox").hidden = !ct;
  if (tool() === "auto") alphaForMeasure($("src").value);
}
const syncTool = () => { $("autoopts").hidden = tool() !== "auto"; syncSrc(); };  // opacité du TEP (#alphabox) : toujours visible

// Opacité du TEP : un seul réglage, deux curseurs (panneau de droite et barre d'outils) gardés identiques.
function setAlpha(a) {
  $("alpha").value = $("alpha2").value = a;
  $("alphav").textContent = Math.round($("alpha").value * 100);
  refresh();
}
// Au choix de la mesure auto ou de sa source (TEP / CT) : TEP au moins 70 % pour bien le voir ; CT au plus 20 % pour voir le CT.
// Sinon on n'y touche pas, et l'utilisateur règle ensuite de 0 à 100 % comme il veut.
function alphaForMeasure(src) {
  const a = +$("alpha").value;
  if (src === "ct" ? a > 0.2 : a < 0.7) setAlpha(src === "ct" ? 0.2 : 0.7);
}

// Molette sur n'importe quel curseur (ou son libellé) : ±1 step, Maj = ×10, puis événement « input » (les oninput suivent).
// Molette vers le haut = valeur suivante (+1 coupe pour les curseurs de coupe).
document.addEventListener("wheel", e => {
  const t = e.target.type === "range" ? e.target : e.target.closest && e.target.closest("label")?.querySelector("input[type=range]");
  if (!t || t.disabled) return;  // sur une image, la molette a son propre gestionnaire (coupes, Ctrl : zoom)
  e.preventDefault();
  t.value = clamp(+t.value + ((e.deltaY || e.deltaX) < 0 ? 1 : -1) * (+t.step || 1) * (e.shiftKey ? 10 : 1), +t.min, +t.max);
  t.dispatchEvent(new Event("input", { bubbles: true }));
}, { passive: false });

// Réglages statiques (créés une seule fois)
$("vmax").oninput = $("cmap").onchange = refresh;
$("alpha").oninput = () => setAlpha($("alpha").value);
$("alpha2").oninput = () => setAlpha($("alpha2").value);
$("mode").onchange = () => { if ($("mode").value === "ct" && !$("srcbox").hidden) $("src").value = "ct"; syncSrc(); refresh(); };
$("src").onchange = syncSrc;
$("orgs").onchange = refresh;
$("mixmode").onchange = () => { syncMix(); refresh(); };
// Comparer : A est d'abord affichée si ce n'est pas déjà la séance affichée, puis B lui est comparée
$("cload").onclick = async () => {
  const a = $("srs-a").value, disp = ((srsSt || {}).sessions || []).find(s => s.displayed);
  if (a && (!disp || disp.id !== a) && await srsShowA(a) !== "ready") return;
  openCompare();
};
$("open").onclick = () => $("srs-a").value && srsShowA($("srs-a").value);
$("autoalign").onclick = () => autoAlign();
// Couches : TEP (case) et CT (une série ou aucune). Le mode d'affichage s'en déduit : TEP + CT = fusion, TEP seul, CT seul.
let curCt = "";  // série CT actuellement chargée par le serveur
const ctChosen = () => document.querySelector("input[name=ctl]:checked")?.value || "";
function syncMode() {
  const m = $("lpet").checked ? (ctChosen() ? "fusion" : "pet") : "ct";
  if (m === $("mode").value) return;  // même mode : les vues sont déjà à jour (évite un 2e rechargement)
  $("mode").value = m;
  $("mode").onchange();
}
$("lpet").onchange = () => {
  if (!$("lpet").checked && !ctChosen()) $("lpet").checked = true;  // au moins une couche visible
  syncMode();
};
$("ctlayers").onchange = async () => {
  const uid = ctChosen();
  if (!uid) { $("lpet").checked = true; return syncMode(); }  // « Aucun CT » : le TEP reste la seule couche
  if (uid !== curCt) {  // autre série : rechargement du seul CT en arrière-plan (quelques secondes)
    const r = await (await fetch("/ctseries?uid=" + encodeURIComponent(uid))).json();
    const back = () => { const b = document.querySelector(`input[name=ctl][value="${curCt}"]`); if (b) b.checked = true; };
    if (r.error || r.started === false) {
      toast(r.error || "Un chargement est déjà en cours : attendez la fin ou annulez-le.");
      return back();
    }
    if (r.started === true && await watch(false) !== "ready") return back();  // erreur ou annulation : la couche reste l'ancienne
    curCt = uid;
  }
  syncMode();
};
$("volmin").oninput = renderLesions;
// Thème : clair, sombre ou identique au système (suit le changement du système en direct) ; mémorisé dans le navigateur
const lightQ = matchMedia("(prefers-color-scheme: light)");
function applyTheme() {
  const p = localStorage.getItem("theme") || "system";
  $("theme").value = p;
  document.documentElement.dataset.theme = p === "system" ? (lightQ.matches ? "light" : "dark") : p;
}
$("theme").onchange = () => { localStorage.setItem("theme", $("theme").value); applyTheme(); };
lightQ.addEventListener("change", applyTheme);
applyTheme();
// Avatar 3D : fermer la boîte décharge la page du cadre (rendu arrêté, mémoire graphique rendue) ; ouvert, le clavier va au cadre
$("avatardlg").onclose = () => { $("avatarfr").src = "about:blank"; };
$("avatarfr").onload = () => { if ($("avatardlg").open) $("avatarfr").contentWindow.focus(); };
// Boutons − (à gauche) et + (à droite) des champs numériques (seuil, volume mini, durée du verrou) : un pas par appui, répétition en maintenant ; sans clavier
for (const b of document.querySelectorAll("button.step")) {
  const inp = $(b.dataset.for), go = () => {
    const st = +inp.step || 1, d = +b.dataset.d, dec = (String(st).split(".")[1] || "").length;
    inp.value = Math.min(inp.max !== "" ? +inp.max : Infinity, Math.max(+inp.min || 0, +(((parseFloat(inp.value) || 0) + d * st)).toFixed(dec)));
    inp.dispatchEvent(new Event("input", { bubbles: true }));
  };
  let t0 = 0, t1 = 0;
  const end = () => { clearTimeout(t0); clearInterval(t1); };
  b.onpointerdown = e => { e.preventDefault(); go(); end(); t0 = setTimeout(() => { t1 = setInterval(go, 90); }, 450); };
  b.onpointerup = b.onpointerleave = b.onpointercancel = end;
  b.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } };
}
$("thr").onchange = lesions; // Entrée ou perte du focus : tout de suite
// saisir un seuil repasse en mode manuel
$("thr").oninput = () => { $("thrmode").value = "manuel"; clearTimeout(lesTimer); lesTimer = setTimeout(lesions, 350); };  // en tapant ou avec les flèches : après une courte pause
$("thrmode").onchange = lesions;
$("pct").oninput = () => { $("pctv").textContent = $("pct").value; remeasure(); };
$("tol").oninput = () => { $("tolv").textContent = $("tol").value; remeasure(); };
// Un clic dans le champ dossier du pool ouvre le sélecteur de dossier natif : celui du serveur sur PC, celui d'Android dans
// l'application (le pont PetScanAndroid est fourni par la WebView). Au clavier (Tab), on peut toujours saisir un chemin.
let browseOk = false, browsing = false;
for (const [id, open] of [["sfolder", () => srsAddFolder()]]) {
  $(id).onclick = async () => {
    if (window.PetScanAndroid) return PetScanAndroid.pick(id);
    if (!browseOk) return;
    if (browsing) return toast("Le sélecteur de dossier est déjà ouvert (il peut être derrière cette fenêtre).", true);
    browsing = true;  // un seul dialogue à la fois (le serveur attend la fermeture de la boîte)
    toast("Choisissez le dossier dans la fenêtre qui s'ouvre…", true);
    try { const r = await (await fetch("/browse")).json(); toast(""); if (r.folder) { $(id).value = r.folder; open(); } }
    catch { toast("Sélecteur de dossier indisponible : saisissez le chemin du dossier dans le champ.", false); }
    finally { browsing = false; }
  };
}
if (window.PetScanAndroid) $("sfolder").readOnly = true;
$("sfolder").title = "Cliquer pour choisir un dossier";
// Enregistre un export (PDF, JSON). Navigateur : lien <a download>. Appli Android (WebView, où ce lien ne marche pas) :
// pont NetScanAndroid.saveFile, qui écrit dans Téléchargements ; lève une erreur si l'appli refuse.
async function saveBlob(blob, name) {
  if (!window.NetScanAndroid) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = name; a.click(); URL.revokeObjectURL(a.href);
    return;
  }
  const url = await new Promise((ok, ko) => { const f = new FileReader(); f.onload = () => ok(f.result); f.onerror = () => ko(f.error); f.readAsDataURL(blob); });
  const mime = name.endsWith(".pdf") ? "application/pdf" : "application/json";
  if (!NetScanAndroid.saveFile(name, mime, url.slice(url.indexOf(",") + 1))) throw new Error("Enregistrement refusé par l'appareil : vérifiez l'espace de stockage libre, puis réessayez.");
  toast((mime === "application/pdf" ? "PDF" : "Fichier") + " enregistré dans Téléchargements : " + name, false, null, { ok: true });
}
// Export PDF : envoie l'état de l'écran (3 coupes, zoom, réglages, mesures, infos patient) ; le serveur refait le rendu.
// La séance exportée est celle de la dernière ligne cliquée (A, B, mix A | B ou différence).
$("pdf").onclick = async () => {
  const state = {
    views: SLICES.map(v => ({ view: v, i: cur(v), z: zoom[v].z, x0: zoom[v].x0, y0: zoom[v].y0 })),
    vmax: +$("vmax").value, cmap: $("cmap").value, mode: $("mode").value, alpha: +$("alpha").value, organs: $("orgs").checked, cmp: cmpMode, split, oa: off.A.map(v => -v), ob: off.B.map(v => -v),
    measures: ms.map(m => ({ v: m.v, i: m.i, text: m.text, items: m.items })), sans_identite: $("pdfanon").checked,
  };
  const opts = ux2PdfOpts();  // ux2 : séances et lésions choisies dans la modale (ignorées par un serveur qui ne les connaît pas)
  if (!opts.seances.length) return;
  $("ux2-pdfdlg").close();  // ux2 : la modale se ferme, la progression s'affiche dans le toast
  $("pdf").disabled = true; $("pdf").textContent = "Préparation du PDF…";
  toast("Préparation du PDF (rendu des trois coupes)…", true);  // court, sans étapes : barre indéterminée, pas d'annulation
  try {
    const r = await postJson("/export.pdf", { state, patient: state.sans_identite ? {} : window.patientInfo || {},
                                              sans_identite: state.sans_identite, ...opts });
    if (!r.ok) throw new Error(await errOf(r, "Export PDF impossible : réessayez ; si l'erreur persiste, rechargez la page."));
    toast("");
    await saveBlob(await r.blob(), `tep-ct-${stamp()}-${new Date().toTimeString().slice(0, 5).replace(":", "")}.pdf`);
  } catch (e) { toast(e instanceof TypeError ? OFFLINE : e.message); }
  $("pdf").disabled = false; $("pdf").textContent = "Exporter";
};
// ===== ux2 : modale « Exporter en PDF » : séances (« a », « b », « d:AAAA-MM-JJ » des dates enregistrées du suivi) et lésions choisies =====
// Lésions : la page résout « cochées » (✓, mémorisées dans le navigateur) en liste de pics [z, y, x] (champ « peak » de /lesions,
// identifiant d'un point) ; mêmes points que le tableau (au-dessus du volume minimum).
const UX2_LES = [["aucune", "Aucune", ""], ["cochees", "Cochées (✓)", "aucun point coché"], ["toutes", "Toutes", "aucune lésion détectée"],
                 ["suivies", "Lésions suivies", "aucune carte de suivi choisie"]];  // suivies : résolues par le serveur (n° L…)
const ux2Iso = d => { const m = /^(\d\d)\/(\d\d)\/(\d{4})$/.exec(d || ""); return m ? `${m[3]}-${m[2]}-${m[1]}` : null; };
function ux2PdfLesions() {
  const vmin = parseFloat($("volmin").value) || 0, vals = valMap(), shown = lesionList.filter(l => l.mtv_ml >= vmin);
  return { aucune: [], cochees: shown.filter(l => isValid(l, vals)), toutes: shown,
           suivies: (fmap?.lesions || []).filter(l => l.status === "valide") };
}
function ux2PdfFill() {
  const exam = examDate() || "", sess = [["a", "A · " + (exam || sessDate.a || "séance affichée")]];
  if (cmpReady) sess.push(["b", "B · " + (sessDate.b || "séance comparée")]);
  for (const d of fmap?.dates_sorted || []) if (ux2Iso(d) && d !== exam && !(cmpReady && fmtDate(d) === sessDate.b)) sess.push(["d:" + ux2Iso(d), "Suivi · " + d]);
  for (const s of srsSt.sessions) if (s.status === "ready" && !s.displayed) sess.push(["s:" + s.id, "Liste · " + srsFmt(s)]);  // srs : séances de la liste
  const shownSess = cmpReady && cmpMode === "b" ? "b" : "a";  // la séance affichée est cochée par défaut
  $("ux2-pdfsess").replaceChildren(...sess.map(([v, t]) => checkLabel("checkbox", v, v === shownSess, t)));
  const L = ux2PdfLesions(), def = L.cochees.length ? "cochees" : "aucune";
  $("ux2-pdfles").innerHTML = "<legend>Lésions à inclure</legend>" + UX2_LES.map(([k, t, why]) => {
    const n = L[k].length, off = k !== "aucune" && !n;
    return `<label class="check"><input type="radio" name="ux2les" value="${k}"${k === def ? " checked" : ""}${off ? " disabled" : ""}> ` +
      `<span>${t}${k === "aucune" ? "" : ` : ${n}`}${off ? ` <small class="hint">(${why})</small>` : ""}</span></label>`;
  }).join("");
  ux2PdfSync();
}
function ux2PdfSync() {
  const none = !$("ux2-pdfsess").querySelector("input:checked");
  $("pdf").disabled = none || $("pdf").textContent !== "Exporter";  // aussi pendant la préparation d'un PDF
  $("ux2-pdfwhy").textContent = none ? "Cochez au moins une séance à exporter." : "";
}
function ux2PdfOpts() {
  const mode = document.querySelector("input[name=ux2les]:checked")?.value || "aucune";
  return { seances: [...$("ux2-pdfsess").querySelectorAll("input:checked")].map(i => i.value),
           lesions: { mode, ids: mode === "suivies" ? [] : ux2PdfLesions()[mode].map(l => l.peak) } };
}
$("ux2-pdfsess").onchange = ux2PdfSync;
for (const [id, on] of [["ux2-pdfall", true], ["ux2-pdfnone", false]])
  $(id).onclick = () => { for (const i of $("ux2-pdfsess").querySelectorAll("input")) i.checked = on; ux2PdfSync(); };
$("ux2-pdfbtn").onclick = () => { ux2PdfFill(); ux2Open("ux2-pdfdlg"); };
// ===== ux2 : autocentrage sur le curseur croisé = dernier point cliqué sur les images (ou lésion choisie : gotoLesion y met
// les coupes), jamais un repère plus ancien. Un seul zoom pour les trois coupes (curseur commun) : le plus petit côté physique
// des trois vues montre 80 mm, borné à [1, 16] ; keep : garde le zoom en cours s'il y en a un (clics suivants).
const UX2_WIN_MM = 80;
function ux2AutoZoom(keep = false) {
  if (!shape) return;
  const z = keep && zoom.axial.z > 1 ? zoom.axial.z : clamp(Math.min(...SLICES.map(v => Math.min(...mmSize(v)))) / UX2_WIN_MM, 1, 16);
  for (const v of SLICES) zoom[v] = centered(v, z);
  syncZoom(z);
  recenter();  // MIP zoomé : suit aussi
}
$("autocenter").onclick = () => {
  autoCenter = !autoCenter;
  $("autocenter").setAttribute("aria-pressed", autoCenter);
  if (autoCenter) { ux2AutoZoom(); refresh(); }  // effet dès cet appui
  if (autoCenter && cmpReady) autoAlign(true);  // A et B en comparaison : B alignée sur A autour du point centré (/autoalign local)
};
$("reset").onclick = () => { for (const [v] of views) zoom[v] = { z: 1, x0: 0, y0: 0 }; syncZoom(1); refresh(); };
$("clear").onclick = () => { ms.length = 0; pending = null; marker = null; showRes(); drawAll(); };
$("toolsel").onchange = () => { pending = null; syncTool(); showRes(); drawAll(); updateLoupe(); };
document.addEventListener("keydown", e => { if (e.key === "Escape") { pending = null; showRes(); drawAll(); } });
// Panneau de droite redimensionnable : on glisse son bord gauche ; la largeur choisie est mémorisée dans le navigateur.
const setInsp = w => { document.documentElement.style.setProperty("--insp", clamp(w, 320, 760) + "px"); drawAll(); };
if (localStorage.getItem("insp")) setInsp(+localStorage.getItem("insp"));
$("grip").onpointerdown = e => {
  e.preventDefault(); $("grip").setPointerCapture(e.pointerId);
  $("grip").onpointermove = ev => setInsp(innerWidth - ev.clientX);
  $("grip").onpointerup = () => {
    $("grip").onpointermove = null;
    localStorage.setItem("insp", parseInt(getComputedStyle(document.documentElement).getPropertyValue("--insp")));
  };
};
// --- Tablette (< 1000 px, panneau sous l'image) : hauteur du panneau réglée par la poignée #vgrip (glisser ou flèches),
// mémorisée dans le navigateur sous la clé « insph » (listée dans « Données enregistrées »). Pincement, appui long et loupe : sur l'image, inchangés.
function setInspH(h, save = true) {
  const max = Math.max(200, $("app").clientHeight - 120), v = Math.round(clamp(h, 160, max));  // l'image garde au moins 120 px
  document.documentElement.style.setProperty("--insph", v + "px");
  const g = $("vgrip");
  g.setAttribute("aria-valuemin", 160); g.setAttribute("aria-valuemax", max); g.setAttribute("aria-valuenow", v);
  g.setAttribute("aria-valuetext", `${v} pixels`);
  if (save) try { localStorage.setItem("insph", v); } catch {}
  layout();
}
try { if (localStorage.getItem("insph")) setInspH(+localStorage.getItem("insph"), false); } catch {}
$("vgrip").onpointerdown = e => {
  e.preventDefault(); $("vgrip").setPointerCapture(e.pointerId);
  $("vgrip").onpointermove = ev => setInspH($("app").getBoundingClientRect().bottom - ev.clientY, false);
  $("vgrip").onpointerup = $("vgrip").onpointercancel = () => { $("vgrip").onpointermove = null; setInspH($("inspector").offsetHeight); };
};
$("vgrip").onfocus = () => setInspH($("inspector").offsetHeight, false);  // valeur lue dès le focus (séparateur focalisable)
$("vgrip").onkeydown = e => {
  const h = $("inspector").offsetHeight, d = { ArrowUp: 24, ArrowDown: -24, PageUp: 120, PageDown: -120, Home: -1e4, End: 1e4 }[e.key];
  if (d === undefined) return;
  e.preventDefault(); setInspH(h + d);
};
// Panneau de droite affiché / masqué (case du menu Réglages, état mémorisé) ; masqué, les images prennent toute la largeur.
function setInspHidden(h) {
  $("app").classList.toggle("noinsp", h);
  $("showinsp").checked = !h;
  try { localStorage.setItem("inspHidden", h ? "1" : ""); } catch {}
}
$("showinsp").onchange = () => setInspHidden(!$("showinsp").checked);
try { setInspHidden(localStorage.getItem("inspHidden") === "1"); } catch {}
// --- Menu des réglages (roue crantée) : s'ouvre sous le bouton ; Échap, un clic ailleurs ou un 2e clic le ferment ---
function setMenu(open, refocus = false) {
  $("settings").hidden = !open;
  $("gear").setAttribute("aria-expanded", String(open));
  if (open) $("theme").focus(); else if (refocus) $("gear").focus();
}
$("gear").onclick = () => setMenu($("settings").hidden);
$("settings").onkeydown = e => { if (e.key === "Escape") { e.stopPropagation(); setMenu(false, true); } };
// menu non modal (motif « disclosure ») : il se ferme quand le focus part ailleurs (Tab), sans piéger le focus
$("settings").addEventListener("focusout", e => { if (e.relatedTarget && !e.target.closest(".menuwrap").contains(e.relatedTarget)) setMenu(false); });
document.addEventListener("pointerdown", e => { if (!$("settings").hidden && !e.target.closest(".menuwrap")) setMenu(false); });
// Données et Raccourcis : modales natives ouvertes depuis la roue (ux2Open : focus piégé, Échap ferme, focus rendu)
$("gotodata").onclick = () => { setMenu(false); ux2Open("pane-donnees"); if ($("datasec").open) loadData(); };
$("gotokeys").onclick = () => { setMenu(false); ux2ShowKeys(); };

// --- Onglets du panneau (WAI-ARIA tablist) : un seul onglet visible, focus mobile (flèches, Début, Fin), choix mémorisé ---
const TABS = [...document.querySelectorAll("#inspector [role=tab]")];
let refOpen = false;  // carte « Lésions suivies » dans Fixations : repliée par défaut
function selectTab(name, focus = false) {
  const t = TABS.find(x => x.dataset.tab === name) || TABS[0];
  for (const x of TABS) {
    const on = x === t;
    x.setAttribute("aria-selected", String(on)); x.tabIndex = on ? 0 : -1;
    $(x.getAttribute("aria-controls")).hidden = !on;
  }
  if (focus) t.focus();
  $("panes").scrollTop = 0;
  try { localStorage.setItem("insptab", t.dataset.tab); } catch {}
  // une seule carte « Lésions suivies » : ouverte dans son onglet, rendue à Fixations (repliée par défaut, état gardé) quand on y revient
  const c = $("card-ref"), inTab = c.parentElement.id === "pane-suivies";
  if (t.dataset.tab === "suivies" && !inTab) { refOpen = c.open; $("pane-suivies").prepend(c); c.open = true; }
  if (t.dataset.tab === "lesions" && inTab) { $("lescount").before(c); c.open = refOpen; }
  // sections chargées à l'ouverture : on les charge aussi quand leur onglet devient visible
  if (t.dataset.tab === "lesions" && $("nodesec").open && !nodeList.length) loadNodes();
}
for (const t of TABS) {
  t.onclick = () => selectTab(t.dataset.tab);
  t.onkeydown = e => {
    const i = TABS.indexOf(t), n = TABS.length;
    const j = { ArrowRight: i + 1, ArrowLeft: i - 1 + n, Home: 0, End: n - 1 }[e.key];
    if (j === undefined) return;
    e.preventDefault(); selectTab(TABS[j % n].dataset.tab, true);
  };
}
// Badge de compteur d'un onglet (texte vide = masqué) ; « what » : complément lu par les lecteurs d'écran
function setBadge(id, n, what, warn = false) {
  const b = $(id);
  b.hidden = !n; b.classList.toggle("warnb", warn);
  b.title = n ? `${n} ${what}` : "";  // infobulle : ce que compte le chiffre
  b.innerHTML = n ? `<span class="vh">, </span>${warn ? '<span aria-hidden="true">⚠ </span>' : ""}${n}<span class="vh"> ${esc(what)}</span>` : "";
}
