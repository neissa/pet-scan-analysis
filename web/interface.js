// --- dossier de travail : choix, chargement en arrière-plan, reconstruction de la page ---
// Suit un chargement en cours ; à la fin, reconstruit la page (en cas d'erreur ou d'annulation l'ancien volume reste affiché).
// Renvoie le statut final ("ready", "error", "cancelled", "idle"). Pendant le chargement, « Charger » est désactivé (pas de double clic).
let watching = 0;  // chargements suivis par cette page (llmPoll n'en ajoute pas)
const watch = (rebuild = true) => { watching++; return watch1(rebuild).finally(() => watching--); };
async function watch1(rebuild) {
  for (;;) {
    const s = await getJson("/status"), loading = s.status === "loading";
    for (const id of ["open", "eopen"]) { $(id).disabled = loading; $(id).title = loading ? "Chargement en cours : attendez la fin ou annulez-le" : ""; }
    if (loading) busy("load", s.message || "Chargement…", s.progress, "load");
    else { busy("load", ""); if (s.message) toast(s.message, { ok: s.status === "cancelled" }); }
    if (!loading) { if (s.status === "ready") await (rebuild ? start() : afterCt()); return s.status; }
    await sleep(700);
  }
}

async function start() {
  const info = await getJson("/info");
  pageVue = info.vue; llmN ??= info.pilote;
  // code Python changé (ou serveur d'une version précédente) : ses routes ne sont pas celles de cette page
  if (info.dev) {  // build interne : relance du serveur (le bouton attend que /info réponde de nouveau, puis recharge)
    $("restart").hidden = false;
    $("restart").onclick = async () => {
      $("restart").disabled = true; busy("restart", "Relance du serveur Python…");
      try { await fetch("/restart", { method: "POST" }); } catch {}
      await sleep(1500);  // l'ancien serveur s'arrête après 0,5 s : ne pas recharger sur lui
      for (let k = 0; k < 60; k++) { await sleep(500); try { if ((await fetch("/info")).status) { location.reload(); return; } } catch {} }
      $("restart").disabled = false; busy("restart", ""); toast("Le serveur ne répond pas : relancez-le à la main.");
    };
  }
  if (info.stale !== false && $("stale").hidden) { $("stale").hidden = false; toast($("stale").textContent + " Sinon, certaines fonctions (dont l'évolution) répondent « Adresse inconnue »."); }
  browseOk = !!info.browse; defDir = info.dossier || "";  // sélecteur de dossier natif disponible côté serveur (tkinter)
  $("sfolder").readOnly = browseOk || !!window.PetScanAndroid;
  $("whow").hidden = browseOk;  // sans boîte de fichier native : le travail se range dans un dossier choisi (seances.js, workDir)
  syncCalc(!!info.calc_cache, !!info.calc_cache_forced_off);
  srsPoll();  // liste des séances (aussi pour l'export PDF)
  if (!info.loaded) { showEmpty(); return watch(); }
  $("folder").value = info.folder || "";
  await build(info);
}

// Patient : cadre replié par défaut (l'identité ne s'affiche pas d'office) ; masqué s'il n'y a rien (démo).
async function loadPatient() {
  const p = await getJson("/patient");
  window.patientInfo = p;
  sessDate.a = fmtDate(p["Date de l'examen"]); showDates();
  const keys = llmPage() ? [] : Object.keys(p);  // mode LLM : l'identité n'est pas écrite dans la page, même dans une fenêtre fermée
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
// Zone d'images étroite (main.one : téléphone, ou panneau de droite élargi jusqu'à laisser ≤ 600 px) : une seule orientation (main[data-ori]) ; en comparaison, A, B et mix côte à côte si chacune garde 110 px, sinon empilées.
// Écran compact (COMPACT, aussi le téléphone en paysage) : l'image et son curseur de coupe tiennent dans la hauteur visible de main.
const COMPACT = matchMedia("(max-width: 600px), (max-height: 500px) and (max-width: 1000px)");
function layout() {
  const m = document.querySelector("main");
  if (!shape) return;
  const cs = getComputedStyle(m), padX = parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight);
  const sh = matchMedia("(pointer: coarse)").matches ? 28 : 16;  // hauteur du curseur de coupe (28 px au tactile)
  const one = COMPACT.matches || m.clientWidth <= 600, n = cmpReady ? 3 : 1;
  let vh, side = false;
  if (!one) {
    const sum = SLICES.reduce((s, v) => { const [W, H] = mmSize(v); return s + W / H; }, 0);
    vh = (m.clientWidth - padX - 2 * 12 - 3 * 2 - 2) / sum;  // padding, 2 écarts, bordures, marge d'arrondi
  } else {
    const [W, H] = mmSize(m.dataset.ori), avail = m.clientWidth - padX - 2;
    const per = (avail - (n - 1) * 12) / n - 2;  // largeur d'une image côte à côte (écarts de 12 px, bordures de 2 px)
    side = n > 1 && per + 2 >= 110;
    vh = (side ? per : avail - 2) / (W / H);
  }
  const fit = one ? vh : 120;  // écran compact : le plancher de 120 px ne dépasse jamais la hauteur qui remplit la largeur (sinon défilement de côté)
  // paysage seulement (en portrait l'image prend toute la largeur, main défile) : curseur de coupe (16 ou 28 px) + 30 px d'écart, de marge ou de place réservée à la poignée du MIP
  if (COMPACT.matches && innerWidth > 600)
    vh = Math.min(vh, m.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom) - $("orisel").offsetHeight - 8 - sh - 30);
  m.classList.toggle("one", one); m.classList.toggle("side", side);
  $("views").style.gridTemplateColumns = one && !side ? "max-content" : "";
  m.style.setProperty("--vh", Math.floor(Math.max(Math.min(120, fit), vh)) + "px");
  drawAll();
}
// Orientation affichée sur téléphone (contrôle segmenté #orisel), mémorisée dans le navigateur (clé « ori »)
function setOri(v) {
  const m = document.querySelector("main");
  m.dataset.ori = ["axial", "coronal", "sagittal", "mip"].includes(v) ? v : "axial";
  document.querySelector(`input[name=ori][value=${m.dataset.ori}]`).checked = true;
}
setOri(lsGet("ori"));
$("orisel").onchange = e => { setOri(e.target.value); lsSet("ori", e.target.value); layout(); };
const LOAD_BUSY = "Un chargement est déjà en cours : attendez la fin ou annulez-le.";
const ROWNAME = { a: "A", b: "B", m: "Mix" };
const VNAME = { axial: "axiale", coronal: "coronale", sagittal: "sagittale", mip: "MIP" };
// Date de chaque lot d'images dans les légendes : JJ/MM, avec l'année (JJ/MM/AAAA) si ce n'est pas l'année en cours. Entrée : « JJ/MM/AAAA » du DICOM.
const fmtDate = d => { const m = dmy(d); return !m ? "" : +m[2] === new Date().getFullYear() ? `${m[0]}/${m[1]}` : d; };
const sessDate = { a: "", b: "" };
function showDates() {
  for (const e of document.querySelectorAll("[data-rd]")) e.textContent = ROWNAME[e.dataset.rd] + (sessDate[e.dataset.rd] ? " " + sessDate[e.dataset.rd] : "");
}
const SPLITBAR = `<div class="splitbar"><div class="knob" role="slider" tabindex="0" aria-label="Séparation A | B" ` +
                 `aria-valuemin="0" aria-valuemax="100"></div></div>`;
// Une image (vue v, ligne r) ; la ligne mix porte la poignée de séparation A | B au-dessus de l'image.
const fig = (v, r) => `<figure data-v="${v}" class="${r === "m" ? "mix " : ""}${r === "a" ? "" : "cmponly"}"${r === "a" ? "" : " hidden"}>` +
  (r === "m" ? SPLITBAR : "") +
  `<figcaption><span${r === "m" ? ' data-rn="m"' : ` data-rd="${r}"`}>${ROWNAME[r]}</span> · ${v} ` +
  (v === "mip" && r !== "a" ? "<b>de face</b>" : `<b data-n="${v}"${r === "a" ? ` id="n-${v}"` : ""}></b>`) + `</figcaption>` +
  `<div class="wrap"><img id="img-${key(v, r)}" alt="Coupe ${VNAME[v]}, séance ${ROWNAME[r]}">` +
  (r === "m" ? `<img id="img-${v}-f" class="flipb" alt="" aria-hidden="true" hidden>` : "") +  // Alterner A / B : B recalée par-dessus
  `<canvas id="cv-${key(v, r)}"></canvas>` + (r === "m" ? `<span class="fliplab" aria-hidden="true" hidden></span>` : "") + `</div>` +
  (v === "mip" && r === "a" ? `<input type="range" id="s-mip" aria-label="Angle du MIP">` : "") + `</figure>`;

// Écran vide : carte « Ouvrir un dossier DICOM »
function showEmpty() { document.body.classList.add("noimg"); $("empty").hidden = false; }
// ===== ux2 : modales natives (showModal : focus piégé, Échap ferme) ; le focus revient à l'élément qui l'avait à l'ouverture =====
function ux2Open(id) {
  const d = $(id);
  if (d.open) return;
  const from = document.activeElement;
  // toast et widget de chargement passent dans la modale pour rester au premier plan, au-dessus du voile
  d.addEventListener("close", () => { document.body.append($("toast"), $("loadq")); if (from && from.isConnected) from.focus(); }, { once: true });
  d.append($("toast"), $("loadq"));
  d.showModal();
}
// Séances : bouton-icône du haut et « Ouvrir un dossier DICOM » de l'écran d'accueil ; reste ouverte pendant le chargement (barre globale)
$("ux2-sessbtn").onclick = () => ux2Open("ux2-sessions");
// accueil : la modale (liste à cocher, progression) puis tout de suite le sélecteur de dossier natif s'il existe (PC, Android)
$("eopen").onclick = () => { ux2Open("ux2-sessions"); if (browseOk || window.PetScanAndroid) $("sfolder").click(); };

async function build(info) {
  document.body.classList.remove("noimg"); $("empty").hidden = true;
  $("glob").textContent = "SUVmax global : " + n2(info.suv_max);
  shape = info.shape; spacing = info.spacing;
  rev++;  // autre séance : nouvelles URL d'images (même URL = le navigateur peut resservir l'image de la séance précédente, ex. MIP de face)
  ms.length = 0; pending = null; lastMove = null; marker = null; showRes(); zeroOffsets();
  lesionList = []; lesRows = []; $("tbl").replaceChildren(); $("iatbl").hidden = true; $("iatblbox").pour = null; $("iatblbox").replaceChildren();  // points de l'ancienne séance : plus cliquables avant la réponse de /lesions (lesions() plus bas)
  if (playTimer) { clearInterval(playTimer); playTimer = 0; }
  // grille : une ligne par séance (3 vues), puis une seule série de curseurs de coupe par colonne ; le zoom est dans la barre d'outils (#zr)
  $("views").innerHTML = ROWS.map(r => `<div class="vrow${r === "a" ? "" : " cmponly"}"${r === "a" ? "" : " hidden"}>` +
      SLICES.map(v => fig(v, r)).join("") + `</div>`).join("") +
    `<div class="vrow">` + SLICES.map(v => `<input type="range" id="s-${v}" data-v="${v}" aria-label="Coupe ${VNAME[v]}">`).join("") + `</div>`;
  $("miprow").innerHTML = ROWS.map(r => fig("mip", r)).join("") + `<div class="miptools"><button id="play" disabled>Lecture</button> <button id="avatarbtn" type="button">Avatar 3D</button>` +
    `<p class="hint">Le curseur d'angle (ou la molette sur le MIP, 10° par cran) fait tourner le MIP de A autour de l'axe vertical ; B et le mix restent de face.</p></div>`;
  $("play").onclick = togglePlay;
  $("avatarbtn").onclick = () => {  // mêmes lésions que la page : seuil, volume mini, zones exclues, choix de validation (clé dans le fragment, non envoyée au serveur)
    $("avatarfr").src = `/avatar?thr=${$("thrmode").value === "percist" && percist.ref ? "percist" : encodeURIComponent($("thr").value)}&vmin=${parseFloat($("volmin").value) || 0}${exclQ()}` +
      // mêmes palette, fenêtre SUV, couches et opacité que les coupes de la page (onglet Image)
      `&cmap=${$("cmap").value}&vmax=${$("vmax").value}&mode=${$("mode").value}&alpha=${$("alpha").value}&organs=${$("orgs").checked ? 1 : 0}#${encodeURIComponent(valKey())}`;
    $("avatardlg").showModal();
  };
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
  loadPetSeries();
  const refs = loadRefs();
  watchOrgans().then(async tok => { if (tok) { await refs; autoFollow(tok); } });  // le suivi attend les organes (urine écartée)
  watchMips();
  watchCompare();
}

// Série TEP : sa reconstruction est toujours annoncée ; au choix s'il y en a plusieurs, et ce choix vaut pour toutes les séances
const PET_AIDE = "Les mêmes données brutes peuvent être reconstruites de plusieurs façons ; l'image et les SUV changent." +
  "<br><b>OSEM</b> (GE : VPHD, VUE Point HD) : méthode itérative classique, arrêtée après quelques itérations puis lissée ; " +
  "la plus répandue dans les publications, mais le SUVmax y est sensible au bruit." +
  "<br><b>VPHDS</b>, VPFX… : OSEM avec correction de la résolution (le S : SharpIR) ou temps de vol (FX) : petits foyers plus nets, SUVmax souvent plus haut." +
  "<br><b>Q.Clear</b> (BSREM, code QCHD) : itère jusqu'à convergence en pénalisant le bruit ; la force du lissage (β, par exemple 850) " +
  "change les SUV : plus β est grand, plus l'image est lisse et le SUVmax bas." +
  "<br><b>DL</b> (HPDL…) : traitement par apprentissage profond ajouté à la reconstruction (Precision DL chez GE)." +
  "<br><b>À retenir</b> : entre deux reconstructions d'une même séance, le SUVmax peut différer de plus de 20 %. " +
  "Comparez les dates d'un suivi avec la même reconstruction.";
let curRecon = "";
async function loadPetSeries() {
  $("petbox").hidden = true;
  const r = await getJson("/petseries");
  if (!r.choices || !r.choices.length) return;  // démo, dossier déplacé
  curRecon = r.current;
  $("petsel").replaceChildren(...r.choices.map(c => new Option(c.recon && c.recon !== c.desc ? `${c.desc} (${c.recon})` : c.desc, c.recon, false, c.recon === curRecon)));
  $("petsel").disabled = r.choices.length < 2;
  $("petaide").innerHTML = aide("pet-recon", PET_AIDE, "Différences entre les reconstructions");
  $("petbox").hidden = false;
}
$("petsel").onchange = async () => {
  const r = await getJson("/petseries?recon=" + encodeURIComponent($("petsel").value));
  if (r.error || r.started === false) { toast(r.error || LOAD_BUSY); $("petsel").value = curRecon; return; }
  toast("Série TEP changée : les séances de la liste sont relues ; remesurez les dates déjà enregistrées.", { ok: true });
  srsPoll();
  await watch();
};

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
    bar.onpointerdown = e => { drag(bar, e, at); bar.querySelector(".knob").focus(); at(e); };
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
  layout();  // téléphone : 1 ou 3 images par orientation (côte à côte ou empilées)
}

// MIP rotatif : le serveur calcule les images (tous les 10°) en arrière-plan ; lecture et curseur s'activent quand tout est prêt.
let mipToken = 0, playTimer = 0;
async function watchMips() {
  const my = ++mipToken, play = $("play");
  mipsReady = false; syncMip(); play.textContent = "Calcul du MIP…"; busy("mip", "Calcul du MIP rotatif…", 0);
  for (let k = 0; k < 300 && my === mipToken; k++) {
    const r = await getJson("/mips");
    if (my !== mipToken) return;  // une autre séance a pris le relais (et son propre toast)
    if (r.ready >= r.total) { mipsReady = true; syncMip(); play.textContent = playTimer ? "Pause" : "Lecture"; busy("mip", ""); return; }
    play.textContent = `Calcul du MIP… ${Math.round(100 * r.ready / r.total)} %`;
    busy("mip", "Calcul du MIP rotatif…", r.ready / r.total);
    await sleep(500);
  }
  if (my === mipToken) busy("mip", "");
}
// Alignement fin : trois curseurs (z, y, x) par séance. Chaque séance se décale indépendamment ; tableau et mesures suivent.
const AXES = [["z", "tête (+) / pieds (−)"], ["y", "arrière (+) / avant (−)"], ["x", "gauche du patient (+) / droite (−)"]];
function buildOffsets() {
  $("offs").innerHTML = ["A", "B"].map(s => `<fieldset class="layers"><legend>Séance ${s}</legend>` +
    AXES.map(([a, hint], k) => `<label class="row"><span>${a} · ${hint} <b>0</b></span>` +
      `<input id="o${s}${k}" type="range" min="-40" max="40" step="1" value="0"></label>`).join("") +
    `<button id="o${s}r">Remettre à zéro</button></fieldset>`).join("");
  for (const s of ["A", "B"]) {
    for (let k = 0; k < 3; k++) slider($(`o${s}${k}`), v => `${v > 0 ? "+" : ""}${v} vox ≈ ${fx(v * (spacing ? spacing[k] : 1.6), 1)} mm`,
                                     v => { off[s][k] = v; offChanged(); });
    $(`o${s}r`).onclick = () => { zeroOffsets(s); offChanged(); };
  }
}
function zeroOffsets(s = null) {
  for (const t of s ? [s] : ["A", "B"]) for (let k = 0; k < 3; k++) { off[t][k] = 0; $(`o${t}${k}`).value = 0; $(`o${t}${k}`).sync(); }
}
// Alignement automatique de B sur A (A reste fixe) : le serveur renvoie le nouveau décalage de B, on règle les curseurs.
// « Autour de l'affichage » : zone de ±70 mm autour des coupes affichées (précis au voxel) ; « Corps entier » : tout le volume.
// fromCenter : appelé par l'autocentrage (zone autour de l'affichage, résultat aussi en toast : section repliée possible)
async function autoAlign(fromCenter = false) {
  const btn = $("autoalign"), local = fromCenter || $("aascope").value === "local";
  btn.disabled = true; $("aamsg").textContent = "Alignement en cours…";
  if (fromCenter) busy("align", "Autocentrage : alignement de B sur A…");
  try {
    const r = await getJson(`/autoalign?scope=${local ? "local" : "global"}&c=${cur("axial")},${cur("coronal")},${cur("sagittal")}` +
                                 `&oa=${offParam("A")}&ob=${offParam("B")}`);
    if (r.error) { $("aamsg").textContent = r.error; fromCenter ? toast(r.error) : say(r.error, true); return; }
    const val = r.ob.map(v => -v), limited = val.some(v => Math.abs(v) > 40);
    for (let k = 0; k < 3; k++) { off.B[k] = clamp(val[k], -40, 40); $(`oB${k}`).value = off.B[k]; $(`oB${k}`).sync(); }
    const sc = fx(r.score, 2);
    $("aamsg").textContent = `B ${r.e.every(v => v === 0) ? "déjà alignée" : "recalée de (z ; y ; x) = " + r.e.map(v => -v).join(" ; ") + " voxels"}` +
      ` — corrélation du squelette ${sc}` + (r.score < 0.3 ? " (faible : peu d'os dans la zone, essayez « Corps entier » ou une autre coupe)" : "") +
      (limited ? ". Décalage limité à ±40 voxels." : ".");
    if (fromCenter) toast("Autocentrage : " + $("aamsg").textContent, { ok: true }); else say($("aamsg").textContent);
    offChanged();
  } catch (e) { $("aamsg").textContent = OFFLINE; fromCenter ? toast(OFFLINE) : say(OFFLINE, true); }
  finally { btn.disabled = false; busy("align", ""); }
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
  $("ux2-sessions").close();  // la comparaison se voit sous la modale ; sa progression est dans le widget « compare »
  watchCompare();
}
// Séance A : celle du pool choisie devient la séance affichée (sans relecture si son volume complet est encore en mémoire)
async function srsShowA(id) {
  const noA = !shape;
  watching++;  // dès l'envoi : llmPoll ne suit pas ce chargement une seconde fois
  try {
    const r = await srsPost("/srs/show", { id });
    if (r.started === false) srsSay(LOAD_BUSY, true);
    else if (r.started) return await srsCloseOnA(noA, watch());  // -> état final du chargement ("ready"…)
  } finally { watching--; }
}
async function watchCompare() {
  for (;;) {
    const s = await getJson("/cstatus"), loading = s.status === "loading";
    $("cload").disabled = loading; $("cload").title = loading ? "Comparaison en cours : attendez la fin ou annulez-la" : "";
    if (loading) { busy("compare", s.message || "Comparaison…", s.progress, "compare"); await sleep(700); continue; }
    busy("compare", "");
    if (s.status === "error" || s.status === "cancelled") toast(s.message, { ok: s.status === "cancelled" });
    setCmpReady(!!s.ready);
    sessDate.b = s.ready ? fmtDate(s.date_b) : ""; showDates();
    if (s.ready) {
      const mm = (s.shift_mm || []).map(fr).join(" ; ");
      $("cinfo").textContent = `A : ${s.date_a || "?"}${s.weight_a ? " (" + s.weight_a + ")" : ""} · B : ${s.date_b || "?"}${s.weight_b ? " (" + s.weight_b + ")" : ""}. ` +
        `B décalée de (z ; y ; x) = ${mm} mm` + (s.score != null ? `, corrélation du squelette ${fx(s.score, 2)}` : ", sans recalage (pas de CT)") +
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
// (suivi d'office : seulement s'il n'a pas encore été appliqué à cette séance, ex. travail rouvert sur une autre série CT)
function afterCt() { rev++; refresh(); watchOrgans(true).then(tok => tok && autoFollow(tok)); remeasure(); }

// Organes : calculés par le serveur en arrière-plan ; la case s'active quand c'est prêt, avec légende et tableau.
let orgToken = 0, orgOk = 0;  // orgOk : jeton de la séance dont les organes sont prêts (ou indisponibles)
async function watchOrgans(keep = false) {  // keep : remettre la surcouche si elle était active (changement de CT)
  const my = ++orgToken, box = $("orgs"), was = keep && box.checked;
  box.checked = false; box.disabled = true; $("organs").hidden = true; $("tip").hidden = true;
  nodeList = []; renderNodes(); loadNodes();  // ganglions de la nouvelle séance (ou du nouveau CT) : calculés après les organes
  busy("nodes", ""); busy("organs", "Segmentation des organes…"); $("orgfail")?.remove();
  for (let k = 0; k < 180 && my === orgToken; k++) {
    const r = await getJson("/organs");
    if (my !== orgToken) return;
    if (r.job?.running) k = 0;  // nouvel essai après un échec : TotalSegmentator prend plusieurs minutes
    if (r.status === "unavailable") {
      $("orgbox").hidden = !r.message;  // sans message : pas de CT
      $("orgmsg").textContent = ""; setBusy($("orgbox"), false); busy("organs", "");
      if (r.message) { orgFailed(r); lesions(); }  // le seuil PERCIST n'est plus « en cours » : repli sur le seuil manuel annoncé
      return orgOk = my;
    }
    if (r.status === "ready") {
      busy("organs", ""); watchNodesToast(my, r.nodes);
      $("orgmsg").textContent = ""; setBusy($("orgbox"), false);
      $("orgtbl").innerHTML = "<tr><th style='text-align:left'>Organe</th><th>Volume ml</th><th>SUVmax</th><th>SUVmean</th><th>HU moyen</th></tr>" +
        // nom et couleur viennent du cache disque du dossier (texte non fiable) : échappés, couleur réduite à #rrggbb
        r.organes.map(o => `<tr><td style="text-align:left"><span style="color:${/^#[0-9a-f]{6}$/i.test(o.couleur) ? o.couleur : "currentColor"}">■</span> ${esc(o.nom)}</td><td>${o.volume_ml.toFixed(0)}</td>` +
                           `<td>${fx(o.suv_max, 1)}</td><td>${fx(o.suv_mean, 1)}</td><td>${o.hu_mean.toFixed(0)}</td></tr>`).join("");
      $("organs").hidden = false; box.disabled = false;
      showOrgMethod(r); if (r.job && r.job.running) watchOrgJob(my);
      if (was) { box.checked = true; refresh(); }
      lesions();  // la localisation des points de fixation n'est disponible qu'une fois les organes calculés
      return orgOk = my;  // jeton : organes prêts pour cette séance (rien si une autre a pris la place)
    }
    $("orgmsg").textContent = "Segmentation des organes…"; setBusy($("orgbox"), true);
    await sleep(1000);
  }
  if (my === orgToken) busy("organs", "");
}
// Segmentation échouée : le motif et un nouvel essai, puis le suivi d'office qui attendait les organes
function orgFailed(r) {
  const p = el("p", ((r.job && r.job.error) || r.message) + " ", "warn"), b = el("button", "Réessayer");
  p.id = "orgfail"; b.type = "button"; b.setAttribute("aria-label", "Réessayer la segmentation des organes");
  b.onclick = async () => {
    b.disabled = true;
    const tok = await computeOrgans("regles");  // comme à l'ouverture : les règles d'abord ; TotalSegmentator, s'il est choisi, suit en arrière-plan
    b.disabled = false;
    if (tok) autoFollow(tok);
  };
  p.append(b); $("orgbox").after(p); toast(p.firstChild.textContent.trim());
}
// Représentation affichée (bouton enfoncé) et choix pour toutes les séances (les organes actuels restent jusqu'au résultat).
function showOrgMethod(r) {
  const job = r.job, busy = !!(job && job.running);
  $("orgmethod").textContent = busy ? (job.method === "totalseg" ?
    "Calcul TotalSegmentator en cours : plusieurs minutes, bien davantage sans carte graphique. Les organes actuels restent affichés." :
    "Calcul par les règles en cours…") : `Méthode : ${r.method === "totalseg" ? "TotalSegmentator" : "règles (rapide, approximatif)"}` +
    (r.method === "totalseg" && job && job.device ? job.device === "gpu" ? ", calculé sur la carte graphique" :
      ", calculé sur le processeur (carte graphique non détectée)" : "") +
    (r.pref === "totalseg" && !r.totalseg ? " ; TotalSegmentator est choisi mais introuvable" : "");
  if (r.method) { $("orgrules").setAttribute("aria-pressed", r.method === "regles"); $("orgts").setAttribute("aria-pressed", r.method === "totalseg"); }
  $("orgrules").disabled = $("orgts").disabled = busy;
  $("orgerr").textContent = (job && job.error) || ""; $("orgerr").hidden = !$("orgerr").textContent;
}
async function watchOrgJob(my) {
  while (my === orgToken) {
    await sleep(2000);
    const r = await getJson("/organs").catch(() => null);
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
  if (!res.ok) {
    $("orgerr").textContent = j.error || "Changement impossible."; $("orgerr").hidden = false;
    if ($("organs").hidden) toast($("orgerr").textContent);  // nouvel essai après un échec : bloc des organes masqué
    return;
  }
  return watchOrgans(true);  // relit /organs : représentation affichée, ou calcul en cours à suivre
}
async function openTsGuide() {
  const g = await getJson("/organs/guide");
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
  const g = await getJson("/organs/guide");
  $("tsmsg").textContent = g.available ? "TotalSegmentator détecté : fermez ce guide et choisissez TotalSegmentator." :
    "Toujours introuvable : vérifiez que chaque commande s'est terminée sans erreur.";
};

// Les ganglions candidats sont calculés par le serveur juste après les organes : un toast tant que ce n'est pas fini.
async function watchNodesToast(my, state) {
  for (let k = 0; k < 120 && my === orgToken && state === "computing"; k++) {
    busy("nodes", "Détection des ganglions candidats…");
    await sleep(1500);
    state = (await getJson("/organs").catch(() => ({}))).nodes;
  }
  if (my === orgToken) busy("nodes", "");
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
    const o = await getJson(`/organ_at?view=${v}&i=${cur(v)}&fx=${X}&fy=${Y}&oa=${offParam("A")}`);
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
  for (const id of ["alpha", "alpha2"]) { $(id).value = a; $(id).sync(); }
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
$("cmap").onchange = refresh;
slider($("vmax"), fr, refresh);
for (const id of ["alpha", "alpha2"]) slider($(id), v => Math.round(v * 100), setAlpha);
slider($("zr"), z => fx(z, 1), setZoom);
$("mode").onchange = () => { if ($("mode").value === "ct" && !$("srcbox").hidden) $("src").value = "ct"; syncSrc(); refresh(); };
$("src").onchange = syncSrc;
$("orgs").onchange = refresh;
$("mixmode").onchange = () => { syncMix(); refresh(); };
// Comparer : A est d'abord affichée si ce n'est pas déjà la séance affichée, puis B lui est comparée
$("cload").onclick = async () => {
  const a = $("srs-a").value, disp = srsSt.sessions.find(s => s.displayed);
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
    const r = await getJson("/ctseries?uid=" + encodeURIComponent(uid));
    const back = () => { const b = document.querySelector(`input[name=ctl][value="${curCt}"]`); if (b) b.checked = true; };
    if (r.error || r.started === false) {
      toast(r.error || LOAD_BUSY);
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
  const p = lsGet("theme") || "system";
  $("theme").value = p;
  document.documentElement.dataset.theme = p === "system" ? (lightQ.matches ? "light" : "dark") : p;
}
$("theme").onchange = () => { lsSet("theme", $("theme").value); applyTheme(); };
lightQ.addEventListener("change", applyTheme);
applyTheme();
// Avatar 3D : fermer la boîte décharge la page du cadre (rendu arrêté, mémoire graphique rendue) ; ouvert, le clavier va au cadre
$("avatardlg").onclose = () => { $("avatarfr").src = "about:blank"; };
$("avatarfr").onload = () => { if ($("avatardlg").open) $("avatarfr").contentWindow.focus(); };
$("thr").onchange = lesions; // Entrée ou perte du focus : tout de suite
// saisir un seuil repasse en mode manuel
$("thr").oninput = () => { $("thrmode").value = "manuel"; clearTimeout(lesTimer); lesTimer = setTimeout(lesions, 350); };  // en tapant ou avec les flèches : après une courte pause
$("thrmode").onchange = lesions;
slider($("pct"), String, remeasure);
slider($("tol"), String, remeasure);
// Un clic dans le champ dossier du pool ouvre le sélecteur de dossier natif : celui du serveur sur PC, celui d'Android dans
// l'application (le pont PetScanAndroid est fourni par la WebView). Au clavier (Tab), on peut toujours saisir un chemin.
let browseOk = false, browsing = false, defDir = "";  // defDir : dossier proposé par le serveur sans sélecteur natif (Docker)
$("sfolder").onclick = async () => {
  pickWait = null;  // un choix de dossier de travail annulé ne détourne pas cet ajout de séance
  if (window.PetScanAndroid) return PetScanAndroid.pick("sfolder");
  if (!browseOk) return;
  if (browsing) return toast("Le sélecteur de dossier est déjà ouvert (il peut être derrière cette fenêtre).");
  browsing = true;  // un seul dialogue à la fois (le serveur attend la fermeture de la boîte)
  busy("browse", "Choisissez le dossier dans la fenêtre qui s'ouvre…");
  try { const r = await getJson("/browse"); busy("browse", ""); if (r.folder) { $("sfolder").value = r.folder; srsAddFolder(); } }
  catch { toast("Sélecteur de dossier indisponible : saisissez le chemin du dossier dans le champ."); }
  finally { browsing = false; busy("browse", ""); }
};
if (window.PetScanAndroid) $("sfolder").readOnly = true;
$("sfolder").title = "Cliquer pour choisir un dossier";
// contenu d'un fichier ou d'un Blob en base64 (sans préfixe data:)
const base64 = blob => new Promise((ok, ko) => { const f = new FileReader(); f.onload = () => ok(f.result.slice(f.result.indexOf(",") + 1)); f.onerror = () => ko(f.error); f.readAsDataURL(blob); });
// Enregistre un export (PDF, JSON) ou un fichier joint. Navigateur : lien <a download>. Appli Android (WebView, où ce lien ne marche pas) :
// pont NetScanAndroid.saveFile, qui écrit dans Téléchargements ; lève une erreur si l'appli refuse.
async function saveBlob(blob, name) {
  if (!window.NetScanAndroid) {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = name; a.click(); URL.revokeObjectURL(a.href);
    return;
  }
  const mime = blob.type.split(";")[0];
  if (!NetScanAndroid.saveFile(name, mime, await base64(blob))) throw new Error("Enregistrement refusé par l'appareil : vérifiez l'espace de stockage libre, puis réessayez.");
  toast((mime === "application/pdf" ? "PDF" : "Fichier") + " enregistré dans Téléchargements : " + name, { ok: true });
}
// PDF construit par le serveur (POST de body sur path) puis enregistré sous name : bouton occupé (texte label) et ligne
// indéterminée du widget de chargement (court, sans étapes : pas d'annulation) ; -> message d'erreur, ou null si enregistré
async function downloadPdf(btn, label, msg, path, body, name, fail) {
  const was = btn.textContent;
  btn.disabled = true; btn.textContent = label; busy(path, msg);
  try {
    const r = await postJson(path, body);
    if (!r.ok) throw new Error(await errOf(r, fail));
    await saveBlob(await r.blob(), name);
    return null;
  } catch (e) { return e instanceof TypeError ? OFFLINE : e.message; }
  finally { btn.disabled = false; btn.textContent = was; busy(path, ""); }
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
  $("ux2-pdfdlg").close();  // ux2 : la modale se ferme, la progression s'affiche dans le widget de chargement
  const err = await downloadPdf($("pdf"), "Préparation du PDF…", "Préparation du PDF (rendu des trois coupes)…", "/export.pdf",
    { vue: pageVue, state, patient: state.sans_identite ? {} : window.patientInfo || {}, sans_identite: state.sans_identite, ...opts },
    `tep-ct-${stamp()}-${new Date().toTimeString().slice(0, 5).replace(":", "")}.pdf`, "Export PDF impossible : " + RETRY);
  if (err) toast(err);
};
// ===== ux2 : modale « Exporter en PDF » : séances (« a », « b », « d:AAAA-MM-JJ » des dates enregistrées du suivi) et lésions choisies =====
// Lésions : la page résout « cochées » (✓, mémorisées dans le navigateur) en liste de pics [z, y, x] (champ « peak » de /lesions,
// identifiant d'un point) ; mêmes points que le tableau (au-dessus du volume minimum).
const UX2_LES = [["aucune", "Aucune", ""], ["cochees", "Cochées (✓)", "aucun point coché"], ["toutes", "Toutes", "aucune lésion détectée"],
                 ["suivies", "Lésions suivies", "aucune carte de suivi choisie"]];  // suivies : résolues par le serveur (n° L…)
const ux2Iso = d => { const m = dmy(d); return m ? `${m[2]}-${m[1]}-${m[0]}` : null; };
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
  zoomAll(z);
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
const setInsp = w => { document.documentElement.style.setProperty("--insp", clamp(w, 320, Math.max(760, innerWidth - 360)) + "px"); drawAll(); };
if (lsGet("insp")) setInsp(+lsGet("insp"));
$("grip").onpointerdown = e => drag($("grip"), e, ev => setInsp(innerWidth - ev.clientX),
  () => lsSet("insp", parseInt(getComputedStyle(document.documentElement).getPropertyValue("--insp"))));
// --- Tablette (< 1000 px, panneau sous l'image) : hauteur du panneau réglée par la poignée #vgrip (glisser ou flèches),
// mémorisée dans le navigateur sous la clé « insph » (listée dans « Données enregistrées »). Pincement, appui long et loupe : sur l'image, inchangés.
function setInspH(h, save = true) {
  const max = Math.max(200, $("app").clientHeight - 120), v = Math.round(clamp(h, 160, max));  // l'image garde au moins 120 px
  document.documentElement.style.setProperty("--insph", v + "px");
  const g = $("vgrip");
  g.setAttribute("aria-valuemin", 160); g.setAttribute("aria-valuemax", max); g.setAttribute("aria-valuenow", v);
  g.setAttribute("aria-valuetext", `${v} pixels`);
  if (save) lsSet("insph", v);
  layout();
}
if (lsGet("insph")) setInspH(+lsGet("insph"), false);
// panneau replié (onglet touché deux fois) : glisser la poignée ou ses touches le déplient
const unfold = () => { if ($("app").classList.contains("inspmin")) setInspMin(false); };
// glissée sous 100 px : le panneau se réduit à sa barre d'onglets (setInspMin), la hauteur mémorisée ne change pas
const folded = () => $("app").classList.contains("inspmin");
$("vgrip").onpointerdown = e => drag($("vgrip"), e, ev => {
  const h = $("app").getBoundingClientRect().bottom - ev.clientY;
  if (h < 100) { if (!folded()) setInspMin(true); } else { unfold(); setInspH(h, false); }
}, () => { if (!folded()) setInspH($("inspector").offsetHeight); });
$("vgrip").onfocus = () => setInspH($("inspector").offsetHeight, false);  // valeur lue dès le focus (séparateur focalisable)
$("vgrip").onkeydown = e => {
  const h = $("inspector").offsetHeight, d = { ArrowUp: 24, ArrowDown: -24, PageUp: 120, PageDown: -120, Home: -1e4, End: 1e4 }[e.key];
  if (d === undefined) return;
  e.preventDefault();
  if (d < 0 && (h <= 160 || e.key === "Home")) return folded() || setInspMin(true);  // déjà au minimum : réduit aux onglets
  unfold(); setInspH(h + d);
};
// Panneau de droite affiché / masqué (case du menu Réglages, état mémorisé) ; masqué, les images prennent toute la largeur.
function setInspHidden(h) {
  $("app").classList.toggle("noinsp", h);
  $("showinsp").checked = !h;
  lsSet("inspHidden", h ? "1" : "");
}
$("showinsp").onchange = () => setInspHidden(!$("showinsp").checked);
setInspHidden(lsGet("inspHidden") === "1");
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
function selectTab(name, focus = false) {
  const t = TABS.find(x => x.dataset.tab === name) || TABS[0];
  for (const x of TABS) {
    const on = x === t;
    x.setAttribute("aria-selected", String(on)); x.tabIndex = on ? 0 : -1;
    $(x.getAttribute("aria-controls")).hidden = !on;
  }
  if (focus) t.focus();
  $("panes").scrollTop = 0;
  lsSet("insptab", t.dataset.tab);
  // sections chargées à l'ouverture : on les charge aussi quand leur onglet devient visible
  if (t.dataset.tab === "lesions" && $("nodesec").open && !nodeList.length) loadNodes();
}
// Panneau sous l'image (≤ 1000 px) : toucher l'onglet déjà ouvert replie le panneau à sa barre d'onglets, le toucher encore le déplie ;
// mémorisé (clé « inspmin »). Les images suivent (ResizeObserver de main -> layout()).
const PANEL_UNDER = matchMedia("(max-width: 1000px)");
function setInspMin(on) {
  $("app").classList.toggle("inspmin", on);
  for (const x of TABS) x.setAttribute("aria-expanded", String(!on));
  lsSet("inspmin", on ? "1" : "");
}
for (const t of TABS) {
  t.onclick = () => {
    if (t.getAttribute("aria-selected") === "true" && PANEL_UNDER.matches) return setInspMin(!$("app").classList.contains("inspmin"));
    setInspMin(false); selectTab(t.dataset.tab);
  };
  t.onkeydown = e => {
    const i = TABS.indexOf(t), n = TABS.length;
    const j = { ArrowRight: i + 1, ArrowLeft: i - 1 + n, Home: 0, End: n - 1 }[e.key];
    if (j === undefined) return;
    e.preventDefault(); setInspMin(false); selectTab(TABS[j % n].dataset.tab, true);
  };
}
setInspMin(lsGet("inspmin") === "1");
// Badge de compteur d'un onglet (texte vide = masqué) ; « what » : complément lu par les lecteurs d'écran
function setBadge(id, n, what, warn = false) {
  const b = $(id);
  b.hidden = !n; b.classList.toggle("warnb", warn);
  b.title = n ? `${n} ${what}` : "";  // infobulle : ce que compte le chiffre
  b.innerHTML = n ? `<span class="vh">, </span>${warn ? '<span aria-hidden="true">⚠ </span>' : ""}${n}<span class="vh"> ${esc(what)}</span>` : "";
}
