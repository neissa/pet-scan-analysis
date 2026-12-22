// ===== Préréglages de fenêtre SUV : valeurs fixes, ou multiples du SUV moyen du foie quand la référence PERCIST est connue =====
const VPRESETS = { corps: ["Corps entier", 5, 2.5], foie: ["Foie", 3, 1.5], cerveau: ["Cerveau", 10, null], lesions: ["Lésions", 8, 4] };  // [nom, défaut, × foie]
const liverSuv = () => { const r = percist.ref; return r && r.seuil ? r.mean * r.seuil_suv / r.seuil : null; };  // SUL -> SUV (même facteur que le seuil)
const vpValue = k => { const [, d, f] = VPRESETS[k], L = liverSuv(); return f && L ? clamp(Math.round(L * f * 2) / 2, 1, 30) : d; };  // pas du curseur : 0,5
function syncPresets() {
  const v = +$("vmax").value, L = liverSuv();
  for (const b of document.querySelectorAll("[data-vp]")) {
    const x = vpValue(b.dataset.vp);
    b.setAttribute("aria-pressed", String(x === v));
    b.title = `Fenêtre SUV max ${fr(x)}`;
  }
  $("vphint").textContent = L ? `Préréglages adaptés au foie (SUV moyen ${fx(L, 1)} : corps × 2,5, foie × 1,5, lésions × 4 ; cerveau 10).`
                              : "Préréglages fixes (référence foie inconnue) : 5, 3, 10 et 8 SUV.";
}
const setPreset = k => { $("vmax").value = vpValue(k); refresh(); };
for (const b of document.querySelectorAll("[data-vp]")) b.onclick = () => setPreset(b.dataset.vp);

// ===== Filtre de pertinence des points de fixation : classe (toutes / moyennes et hautes / hautes) et physiologiques masqués =====
// Mémorisé dans le navigateur (clé « lesfilter », listée dans « Données enregistrées ») ; J/K suivent les lignes affichées.
// edge, head, headh, bone, spleen : zones exclues (exclQ, côté serveur)
const LESF0 = { rel: "all", physio: false, edge: 5, head: false, headh: 0, bone: false, spleen: false };
let lesFilter = LESF0;
try { lesFilter = { ...LESF0, ...JSON.parse(lsGet("lesfilter") || "{}") }; } catch {}
// physiologique : au contact d'un organe à fixation physiologique, ou critère « localisation » / « excrétion possible » pénalisé
const isPhysio = l => !!l.physio || (l.pertinence_detail || []).some(c => c.effet && (c.nom === "localisation" || c.nom === "excrétion possible"));
const lesKeep = l => ({ all: true, high: l.pertinence_classe === "haute",
                        mid: l.pertinence_classe === "haute" || l.pertinence_classe === "moyenne" })[lesFilter.rel] && !(lesFilter.physio && isPhysio(l));
let exclZone = null;  // {edge mm, head_z} : découpes dessinées sur les vues
async function loadExclZone() {
  try { exclZone = await getJson(`/exclzone?${exclQ().slice(1)}`); } catch { exclZone = null; }
  if (typeof drawAll === "function") drawAll();
}
const exclQ = () => `&edge=${lesFilter.edge}&head=${lesFilter.head ? 1 : 0}&head_mm=${lesFilter.headh}&bone=${lesFilter.bone ? 1 : 0}&spleen=${lesFilter.spleen ? 1 : 0}`;
function setLesFilter(f) {
  lesFilter = { ...lesFilter, ...f };
  lsSet("lesfilter", JSON.stringify(lesFilter));
  if (lesionList.length) renderLesions();
}
function syncLesFilter() {  // champs du filtre d'après lesFilter (démarrage, travail rechargé)
  for (const r of document.querySelectorAll("input[name=relf]")) r.checked = r.value === lesFilter.rel;
  $("hidephysio").checked = lesFilter.physio;
  $("exedge").value = lesFilter.edge; $("exhead").checked = lesFilter.head; $("exheadmm").value = lesFilter.headh; $("exbone").checked = lesFilter.bone; $("exspleen").checked = lesFilter.spleen;
}
syncLesFilter();
for (const r of document.querySelectorAll("input[name=relf]")) r.onchange = () => setLesFilter({ rel: r.value });
$("hidephysio").onchange = () => setLesFilter({ physio: $("hidephysio").checked });
const exclInputs = () => ({ edge: Math.max(0, parseFloat($("exedge").value) || 0), head: $("exhead").checked,
                           headh: Math.max(0, parseFloat($("exheadmm").value) || 0) });
// zones exclues : relance la détection (le serveur signale les points exclus) ; le suivi en tient compte au prochain « Appliquer »
$("exedge").onchange = $("exhead").onchange = $("exheadmm").onchange = $("exbone").onchange = $("exspleen").onchange = () => {
  setLesFilter({ ...exclInputs(), bone: $("exbone").checked, spleen: $("exspleen").checked });
  if (lesionList.length) lesions();
};
// aperçu en direct pendant la frappe ou les flèches : les découpes se redessinent tout de suite (la détection est relancée au « change »)
let exclT = 0;
for (const id of ["exedge", "exheadmm", "exhead"]) $(id).oninput = () => {
  lesFilter = { ...lesFilter, ...exclInputs() };
  if (exclZone) { exclZone.edge = lesFilter.edge; drawAll(); }  // bord : calcul local, instantané
  cancelAnimationFrame(exclT); exclT = requestAnimationFrame(loadExclZone);  // tête : indice z calculé par le serveur (cerveau segmenté)
};

// ===== Navigation entre lésions (J / K, ◀ ▶) : ordre courant du tableau (trié, filtré), même action que le clic sur la ligne =====
// seq : ordre figé au début de la navigation ; il n'est pas refait pendant un saut (le tri « Dist. » change à chaque point visité),
// seulement quand le tableau change pour une autre raison (tri, filtre, seuil, clic sur une ligne).
const NAV = {
  ref: { box: "reftbl", what: "Lésion suivie", go: r => gotoRef(r), tip: r => r.l.name },
  les: { box: "tbl", what: "Point de fixation", go: l => gotoLesion(l), tip: l => `SUVmax ${n2(l.suv_max)}${l.organe ? ", " + l.organe : ""}` },
  node: { box: "nodetbl", what: "Ganglion candidat", go: n => gotoLesion({ peak: n.centre.map(Math.round) }), tip: n => `${n.chaine}, petit axe ${n1(n.petit_axe_mm)} mm` },
  new: { box: "fnew", what: "Nouvelle fixation", go: n => gotoLesion(n), tip: n => `SUVmax ${n2(n.suv_max)}` },
};
for (const n of Object.values(NAV)) Object.assign(n, { seq: [], rows: [], cur: null });
let navMoving = false, navActive = null;
const navId = o => o && String(o.l ? o.l.id : o.peak || o.centre);  // même point d'un rendu à l'autre (les objets sont recréés au rechargement)
const announce = t => { $("navlive").textContent = ""; setTimeout(() => $("navlive").textContent = t, 30); };  // vidé puis rempli : relu même si identique
const navEls = n => n.box === "fnew" ? [...$("fnew").children] : [...$(n.box).querySelectorAll("tr.les")];
function navSync(name, rows) {
  const n = NAV[name];
  n.rows = rows;
  if (!navMoving) n.seq = rows;
  navMark(name);
}
function navMark(name) {
  const n = NAV[name], id = navId(n.cur), bar = document.querySelector(`.lnav[data-nav="${name}"]`);
  navEls(n).forEach((el, k) => {
    const on = !!id && navId(n.rows[el.dataset.i ?? k]) === id;
    el.classList.toggle("navcur", on);
    if (on) el.setAttribute("aria-current", "true"); else el.removeAttribute("aria-current");
  });
  const i = n.seq.findIndex(o => navId(o) === id);
  if (name === "new") bar.hidden = !n.seq.length;
  bar.querySelector(".lpos").textContent = n.seq.length ? `${i < 0 ? "–" : i + 1} / ${n.seq.length}` : "aucun";
  for (const b of bar.querySelectorAll("button")) b.disabled = !n.seq.length;
}
// Liste visée par J / K : la dernière utilisée si son onglet est visible, sinon celle de l'onglet affiché
function navTarget() {
  const tab = document.querySelector("#inspector [role=tab][aria-selected=true]")?.dataset.tab;
  const vis = name => !!$(NAV[name].box).offsetParent;  // onglet affiché et section dépliée
  if (navActive && vis(navActive) && NAV[navActive].seq.length) return navActive;
  // Suivi : nouvelles fixations s'il y en a, sinon la carte des lésions suivies (en tête de l'onglet)
  return tab === "suivi" ? (fmap && fres && NAV.new.seq.length ? "new" : "ref") : "les";
}
function navStep(d, name = navTarget()) {
  const n = NAV[name];
  // listes vidées au changement de séance ou de patient, sans nouveau rendu du tableau
  if ({ les: !lesionList.length, ref: !fmap, new: !(fmap && fres), node: !nodeList.length }[name]) n.seq = [];
  if (!n.seq.length) { navMark(name); return announce(`${n.what} : aucun dans le tableau affiché`); }
  let i = n.seq.findIndex(o => navId(o) === navId(n.cur));
  i = i < 0 ? (d > 0 ? 0 : n.seq.length - 1) : clamp(i + d, 0, n.seq.length - 1);
  navTo(name, i, d);
}
function navTo(name, i, d = 1) {  // va à la ligne i de la liste
  const n = NAV[name];
  n.cur = n.seq[i]; navActive = name;
  navMoving = true;
  try { n.go(n.cur); } finally { navMoving = false; }
  navMark(name);
  const el = navEls(n).find(e => e.classList.contains("navcur"));
  if (el) el.scrollIntoView({ block: "nearest" });
  const end = d > 0 ? i === n.seq.length - 1 : i === 0;  // bornes : on s'arrête, pas de retour au début
  announce(`${n.what} ${i + 1} sur ${n.seq.length}${end ? (d > 0 ? " (dernier)" : " (premier)") : ""} : ${n.tip(n.cur)}`);
}
for (const bar of document.querySelectorAll(".lnav")) bar.onclick = e => { const b = e.target.closest("button[data-d]"); if (b) navStep(+b.dataset.d, bar.dataset.nav); };
// un clic (ou le focus) dans un tableau en fait la liste de J / K ; un clic sur une ligne en fait le point de départ
for (const [name, n] of Object.entries(NAV)) {
  $(n.box).addEventListener("focusin", () => { navActive = name; });
  $(n.box).addEventListener("click", e => {
    navActive = name;
    const el = e.target.closest(n.box === "fnew" ? "#fnew > *" : "tr.les");
    if (!el || e.target.closest("td.ok, td.rel, td.refc, button[data-add]")) return;
    if (n.box === "fnew" && !e.target.closest('button[data-act="eye-line"]')) return;  // bouton « Voir » (icône)
    n.cur = n.rows[el.dataset.i ?? navEls(n).indexOf(el)];
    n.seq = n.rows; navMark(name);
  }, true);  // capture : avant le clic de la ligne, qui refait le tableau
}

// ===== Alterner A / B (contrôle du recalage) : la ligne du bas montre A, et B recalée (calque « f ») par-dessus avec l'opacité du fondu.
// Les deux images restent chargées : la bascule est instantanée. Clignotement : une image toutes les 0,5 s (sous le seuil de 3 flashs/s),
// jamais automatique si le système demande moins d'animations (prefers-reduced-motion).
let flipFade = 0, flipTimer = 0;
const flipB = () => flipFade >= 0.5;
const flipText = () => flipFade === 0 ? "A" + (sessDate.a ? " " + sessDate.a : "") : flipFade === 1 ? "B" + (sessDate.b ? " " + sessDate.b : "")
  : `A → B ${Math.round(flipFade * 100)} %`;
function setFade(f) {
  flipFade = clamp(Math.round(f * 20) / 20, 0, 1);
  $("flipfade").value = flipFade;
  $("flipfade").sync();
  for (const e of document.querySelectorAll("img.flipb")) e.style.opacity = flipFade;
  for (const e of document.querySelectorAll(".fliplab")) e.textContent = flipText();
}
function useFlip() { if (mixMode() !== "flip") { $("mixmode").value = "flip"; $("mixmode").onchange(); } }
function flipToggle(say = true) {
  if (!cmpReady) return say && announce("Alterner A / B : chargez d'abord une séance B (« Comparer »).");
  useFlip(); setFade(flipB() ? 0 : 1);
  if (say) announce(flipB() ? "Séance B recalée" : "Séance A");
}
function setBlink(on) {
  clearInterval(flipTimer); flipTimer = 0;
  on = on && cmpReady && !reduceMotion.matches;
  $("flipblink").checked = on;
  if (on) { useFlip(); flipTimer = setInterval(() => flipToggle(false), 500); }
}
// état des contrôles : mode du bas, séance B, réduction des animations
function syncFlip() {
  const on = cmpReady && mixMode() === "flip";
  for (const e of document.querySelectorAll("img.flipb, .fliplab")) e.hidden = !on;
  if (!on && flipTimer) setBlink(false);
  $("flipblink").disabled = reduceMotion.matches;
  $("fliphint").textContent = reduceMotion.matches ? "Clignotement désactivé : le système demande de réduire les animations ; alternez avec le bouton ou la touche B."
    : "Même coupe, A puis B recalée : un contour qui saute signale un décalage à corriger (« Alignement fin »).";
  setFade(flipFade);
}
$("flipbtn").onclick = () => flipToggle();
$("flipblink").onchange = () => setBlink($("flipblink").checked);
slider($("flipfade"), flipText, v => { setBlink(false); useFlip(); setFade(v); });
reduceMotion.addEventListener("change", () => { if (reduceMotion.matches) setBlink(false); syncFlip(); });
// calque B : fin de chargement (une seule requête en vol par image, comme les autres images)
for (const ev of ["load", "error"]) document.addEventListener(ev, e => {
  if (e.target.classList?.contains("flipb")) settled(e.target.id.slice(4, -2), "f");
}, true);

