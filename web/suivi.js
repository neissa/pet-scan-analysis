// --- Suivi multi-dates : carte de référence du patient (côté serveur, pseudonymisée), mesurée à chaque séance ---
let fkey = null, fmap = null, fres = null, refSeen = {};  // refSeen : mesures prises à l'ajout, par date puis lésion  // référence choisie, sa carte, dernier suivi appliqué à cette séance
const setKey = k => { if (k !== fkey) refSeen = {}; fkey = k; };  // autre patient : ses « L1 » ne reprennent pas les mesures du précédent
async function loadRefs() {
  const r = await getJson("/refs");
  fres = null; $("frecord").disabled = true; $("fmsg").textContent = "";
  $("frefs").innerHTML = r.refs.map(x => `<option value="${x.key}">${x.key.slice(0, 8)} · réf. ${esc(x.ref_date)} · ${x.n} lésion(s) · ${x.dates.length} date(s)</option>`).join("");
  $("frefs").hidden = $("fapply").disabled = !r.refs.length;
  const c = r.refs.find(x => x.key === r.current);
  if (c) $("frefs").value = c.key;
  frefsN = r.refs.length; flocked = !!r.locked;
  $("fbanner").textContent = r.locked ? "Données verrouillées : déverrouillez-les dans « Données enregistrées » pour voir les références."
    : c ? `Patient reconnu : ${c.n} lésion(s) suivie(s), depuis le ${c.ref_date}.`
    : r.refs.length ? "Aucun suivi reconnu pour ce patient : choisissez-en un dans la liste (même patient) ou ajoutez-lui des lésions."
    : "Aucune lésion suivie : cliquez Suivre sur des points de l'onglet Fixations, sur n'importe quelle séance.";
  setKey(r.current);
  await showMap();
}
async function showMap() {
  fmap = fkey ? await getJson("/ref?key=" + fkey) : null;
  if (fmap && fmap.error) fmap = null;
  $("freport").disabled = !fmap;
  renderRefs();
  renderFollow();
  renderThumbs();
  // positions alignées de toutes les séances : lues après coup (la page ne les attend pas), puis ＋ / ✓ et la carte à jour
  if (fmap) thumbsGet().then(renderRefs, () => {});
  await renderAnalyse();
  renderSteps();
}
// --- Lésions suivies (remplacent les favoris) : liste du patient, ajout depuis n'importe quelle séance, toujours en tête ---
const NEAR_MM = 30;  // au-delà de REF_MM et jusqu'ici : « = L2 » proposé à côté de ＋
const REF_MM = 10;  // un point détecté à ≤ 10 mm d'une lésion suivie en est la même fixation
const mmBetween = (a, b) => Math.hypot(...a.map((p, k) => (p - b[k]) * spacing[k]));
const lesStatus = l => l.status || "valide";
const refRecord = (extra = {}) => post("/ref/record", { key: fkey, ...extra });  // mesures de cette séance enregistrées à sa date
const APPLY_DLG = { titre: "Appliquer le suivi", ok: "Appliquer" };
const valOf = (d, id) => (fmap.dates[d]?.values || {})[id];  // mesure enregistrée d'une lésion à une date
const refUpdate = (op, fields) => post("/ref/update", { key: fkey, op, ...fields });  // modification de la carte du patient
// position de chaque lésion suivie sur la séance affichée : pic mesuré par le suivi, sinon sa position de référence si cette
// séance est la référence ; valeur = mesure de cette séance (suivi appliqué) ou enregistrée à sa date, sinon aucune
function refPeaks() {
  if (!fmap) return [];
  const exam = examDate(), isRef = fres ? fres.date === fmap.ref_date : !!exam && exam === fmap.ref_date;
  const al = (thumbsT && thumbsT.key === fkey && thumbsT.pos && thumbsT.pos[exam]) || {};
  return fmap.lesions.map(l => {
    const v = (fres && fres.rows[l.id]) || (isRef ? valOf(fmap.ref_date, l.id) : (refSeen[exam] || {})[l.id] || valOf(exam, l.id)) || null;
    const exact = (v && v.peak) || (l.seen || {})[exam] || (isRef ? l.vox : null);
    return { l, v, peak: exact || al[l.id] || null, approx: !exact && !!al[l.id] };  // approx : alignement de la liste, à confirmer
  });
}
// état d'une ligne de refPeaks() sur la séance affichée : [texte, classe] ; « nd » = non détectée au seuil de la page
// (aussi lu par l'avatar 3D, qui masque ces lésions par défaut)
function refState(r) {
  const thr = parseFloat($("thr").value) || 0;
  return lesStatus(r.l) === "exclu" ? [r.l.statut_par ? "exclue par le LLM" : "exclue", ""]
    : !r.peak ? ["non mesurée sur cette séance", ""]
    : r.approx ? ["≈ position alignée", ""]
    : lesionList.some(x => mmBetween(x.peak, r.peak) <= REF_MM) || (r.v && r.v.suv_max >= thr) ? ["détectée", ""] : ["non détectée au seuil", "nd"];
}
// infobulles des en-têtes de mesure (aussi dans index.html, texte d'aide du Suivi)
const TIP_SULPEAK = "SULpeak : moyenne du SUL (SUV normalisé sur la masse maigre) dans la sphère de 1 cm³ la plus intense, mesure cible de PERCIST";
const TIP_DREF = "Variation du SUVmax en % entre la dernière mesure et la séance de référence ; ligne CT d'une lésion marquée ganglion : variation de son petit axe";
const TIP_DPREC = "Variation du SUVmax en % entre la dernière mesure et la précédente ; ligne CT d'une lésion marquée ganglion : variation de son petit axe";
function renderRefCard() {
  const rp = refPeaks(), card = $("card-ref");
  card.hidden = !fmap;
  $("refrerun").hidden = !frefsN;
  if (!fmap) return;
  $("refn").textContent = `(${rp.length})`;
  const state = refState;
  // en tête de la liste : non détectées d'abord (c'est ce qu'on ne verrait pas autrement), puis par nom
  const rows = rp.map(r => ({ ...r, s: state(r) })).sort((a, b) => (b.s[1] === "nd") - (a.s[1] === "nd") || a.l.name.localeCompare(b.l.name, "fr", { numeric: true }));
  $("reftbl").innerHTML = `<tr><th>Lésion</th><th>SUVmax</th><th title="${TIP_SULPEAK}">SULpeak</th><th>État</th><th><span class="vh">Actions</span></th></tr>` + rows.map(r =>
    `<tr class="les${lesStatus(r.l) === "exclu" ? " excl" : ""}" data-id="${esc(r.l.id)}" tabindex="0" title="Aller à cette lésion"><td>${esc(r.l.name)}<br><small>${esc(r.l.organe || "")}${(r.l.pilote || []).includes(examDate()) ? " · posée par le LLM, à vérifier" : ""}${r.l.statut_par && lesStatus(r.l) !== "exclu" ? " · retenue par le LLM" : ""}</small>${originTag(originTxt(r.l))}</td>` +
    `<td>${r.v ? n2(r.v.suv_max) : "—"}</td><td>${r.v ? n2(r.v.sul_peak) : "—"}</td><td class="${r.s[1]}">${r.s[0]}</td>` +
    `<td class="ok"><button type="button" class="ib" data-op="evo" title="Évolution à chaque date" aria-label="Évolution de ${esc(r.l.name)}">${ico("line-chart-line")}</button>` +
    `<button type="button" class="ib" data-op="name" title="Renommer" aria-label="Renommer ${esc(r.l.name)}">${ico("pencil-line")}</button>` +
    `<button type="button" class="ib" data-op="${lesStatus(r.l) === "exclu" ? "valide" : "exclu"}" title="${lesStatus(r.l) === "exclu" ? "Valider" : "Exclure"}" aria-label="${lesStatus(r.l) === "exclu" ? "Valider" : "Exclure"} ${esc(r.l.name)}">${ico(lesStatus(r.l) === "exclu" ? "check-line" : "indeterminate-circle-line")}</button></td></tr>`).join("");
  for (const tr of $("reftbl").querySelectorAll("tr.les")) {
    const r = rp.find(x => x.l.id === tr.dataset.id);
    tr.onclick = async e => {
      const b = e.target.closest("button");
      if (!b) return gotoRef(r);
      if (b.dataset.op === "evo") return evoLesion(r.l);
      if (b.dataset.op === "name") return editLesion(r.l, "name");
      await refUpdate("status", { id: r.l.id, status: b.dataset.op });
      await showMap();
    };
  }
  navSync("ref", rows);
  $("refhint").textContent = fres || rp.some(r => r.peak) ? "Une lésion suivie reste listée même si elle n'est pas détectée sur cette séance : ses mesures viennent du suivi."
    : "Le bouton du bas de l'onglet Fixations mesure ces lésions sur cette séance ; « Réappliquer le suivi » refait le suivi.";
}
// clic sur une lésion suivie : position mesurée, sinon point d'ajout sur cette séance, sinon position alignée par la liste des
// séances (celle des vignettes, approchée) ; jamais un clic sans effet ni message
async function gotoRef(r) {
  const exam = examDate();
  let p = r.peak || (r.l.seen || {})[exam];
  if (!p) { busy("pos", `${r.l.name} : recherche de sa position sur cette séance…`); p = (await thumbsGet().catch(() => null))?.pos?.[exam]?.[r.l.id]; busy("pos", ""); }
  if (!p) return toast(`${r.l.name} : position inconnue sur cette séance. Appliquez le suivi (onglet Suivi).`);
  gotoLesion({ peak: p });
}
const renderRefs = () => { if (lesionList.length) return renderLesions(); renderRefCard(); if (nodeList.length) renderNodes(); };  // colonne « Réf. » et carte des lésions suivies
// après une modification de la carte : relue sans perdre le suivi appliqué ; id : lésion dont le serveur a rendu la mesure
async function reloadMap(id, measure) {
  const kept = fres;
  await showMap(); loadData();
  fres = kept;
  if (id !== undefined) keepSeen(id, measure);
  renderRefs();
}
// ＋ d'un point détecté : crée la liste de référence du patient (première lésion) ou y ajoute la lésion, intégrée d'emblée (validée).
// Ni dialogue (nom automatique, renommable dans Suivi) ni relance du suivi : la validation de la séance le fait.
function keepSeen(id, measure) {  // mesure rendue par le serveur : affichée tout de suite, avant tout suivi
  const exam = examDate();
  if (measure) (refSeen[exam] = refSeen[exam] || {})[id] = measure;
  if (fres) delete fres.rows[id];
}
async function addRef(l) {
  let r;
  if (!fmap) {
    r = await post("/ref/define", { lesions: [{ vox: l.peak }] });
    if (r.exists) r = await refUpdate("add", { key: r.key || fkey || $("frefs").value, vox: l.peak });
  } else r = await refUpdate("add", { vox: l.peak });
  if (r.error) return fsay(r.error, true);
  const kept = fres;
  await loadRefs(); loadData();
  if (kept && kept.key === fkey) { fres = kept; $("frecord").disabled = kept.date === kept.ref_date; }  // le suivi appliqué reste valable
  if (r.measure && fmap) { keepSeen(fmap.lesions[fmap.lesions.length - 1].id, r.measure); renderRefs(); }
  toast("Point ajouté aux lésions suivies.", { ok: true });
}
// le point détecté est une lésion déjà suivie (position alignée décalée, lésion étalée) : son voxel sur cette séance est mémorisé
async function attachRef(l, les) {
  const r = await refUpdate("place", { id: les.id, vox: l.peak });
  if (r.error) return fsay(r.error, true);
  await reloadMap(les.id, r.measure);
  toast(`Point rattaché à ${les.name}.`, { ok: true });
}
// --- Parcours guidé du suivi : chaque étape est « fait », « en cours » ou « bloquée » (avec sa raison), d'après les données déjà chargées ---
let frefsN = 0, flocked = false;  // nombre de références et verrou, lus dans /refs
let keptN = 0;  // points retenus (✓) de la séance affichée : mis à jour par renderLesions
const STEP_TITLES = ["Lésions suivies", "Revue des séances", "Appliquer le suivi", "Avis"];
// Couverture : pour chaque séance de la liste, est-elle vue (revue des lésions), combien de lésions y ont été ajoutées, combien y sont mesurées
function renderCover(rv) {
  const L = poolSorted(), box = $("fcoverbox");
  box.hidden = !fmap || !L.length;
  if (box.hidden) return;
  const n = fmap.lesions.filter(l => lesStatus(l) !== "exclu").length;
  $("fcover").innerHTML = "<tr><th>Séance</th><th>Vue</th><th>Lésions ajoutées ici</th><th>Lésions mesurées</th></tr>" + L.map(s => {
    const meas = fmap.dates[s.date] ? Object.values(fmap.dates[s.date].values || {}).filter(Boolean).length : null;
    return `<tr><td>${esc(s.date)}</td><td>${rv.has(s.date) ? "✓" : "—"}</td>` +
      `<td>${fmap.lesions.filter(l => (l.since || fmap.ref_date) === s.date).length}</td>` +
      `<td>${meas == null ? "pas encore : « Appliquer le suivi »" : `${meas} sur ${n}`}</td></tr>`;
  }).join("");
}
// ===== Revue globale : chaque lésion non exclue à chaque séance de la liste ; verdict gardé dans la carte (revues / absent) =====
let rev2 = null;  // {steps: [{id, date, sid}], i}
const revDone = (l, d) => (l.revues || []).includes(d) ? "vérifiée" : (l.absent || []).includes(d) ? "absente" : "";
const revSteps = () => (fmap ? fmap.lesions.filter(l => lesStatus(l) !== "exclu") : []).flatMap(l => poolSorted().map(s => ({ id: l.id, date: s.date, sid: s.id })));
const revLes = id => fmap && fmap.lesions.find(l => l.id === id);
async function revShow(i) {
  if (!rev2) return;
  rev2.i = clamp(i, 0, rev2.steps.length - 1);
  const st = rev2.steps[rev2.i], l = revLes(st.id), done = rev2.steps.filter(x => revDone(revLes(x.id) || {}, x.date)).length;
  if (!l) return revQuit();
  $("revbar").hidden = false;
  $("revtxt").textContent = `${l.name} · ${st.date}${revDone(l, st.date) ? ` (${revDone(l, st.date)})` : ""} · ${done} / ${rev2.steps.length} revues`;
  const t = thumbsT && thumbsT.key === fkey ? thumbsT : await thumbsGet().catch(() => null);
  const pos = (l.seen || {})[st.date] || t?.pos?.[st.date]?.[st.id];
  if (pos) return goDate(st.date, pos, st.sid);
  toast(`${l.name} : position inconnue le ${st.date}. Cliquez sur la lésion, puis « Replacer ici ».`);
  if (st.date !== examDate()) await srsShowA(st.sid);
}
function revStart() {
  const steps = revSteps();
  if (!steps.length) return toast("Revue : il faut au moins une lésion suivie et une séance prête.");
  rev2 = { steps, i: 0 };
  const first = steps.findIndex(x => !revDone(revLes(x.id), x.date));
  revShow(Math.max(first, 0));
}
function revQuit() { rev2 = null; $("revbar").hidden = true; }
async function revAct(op) {
  if (!rev2 || rev2.busy) return;
  if (op === "quit") return revQuit();
  if (op === "prev" || op === "next") return revShow(rev2.i + (op === "next" ? 1 : -1));
  const st = rev2.steps[rev2.i];
  if (st.date !== examDate()) return toast(`La séance du ${st.date} n'est pas encore affichée.`);
  const body = { key: fkey, op: op === "place" ? "place" : "review", id: st.id, value: op };
  if (op === "place") body.vox = SLICES.map((v, k) => +sliders[v].value - off.A[k]);
  rev2.busy = true;
  try {
    const r = await post("/ref/update", body);
    if (r.error) return toast(r.error);
    await reloadMap(op === "place" ? st.id : undefined, r.measure);
    if (rev2.i === rev2.steps.length - 1) { toast("Revue terminée.", { ok: true }); revShow(rev2.i); } else await revShow(rev2.i + 1);
  } finally { if (rev2) rev2.busy = false; }
}
$("revstart").onclick = revStart;
$("revbar").onclick = e => { const b = e.target.closest("button[data-r]"); if (b) revAct(b.dataset.r); };
function renderStrip() {
  const L = poolSorted(), bar = $("sessbar"), rv = revSet(), keep = document.activeElement?.closest?.("#sessbar button")?.dataset.id;
  $("sessmenu").hidden = L.length < 2;
  const cur = L.find(s => s.displayed);  $("sessmb").textContent = (cur ? `Séance du ${cur.date}` : "Séances") + " ▾";
  bar.innerHTML = L.map(s => {
    const n = fmap ? fmap.lesions.filter(l => (l.since || fmap.ref_date) === s.date).length : 0;
    return `<button type="button" data-id="${esc(s.id)}" aria-pressed="${!!s.displayed}" title="Séance du ${esc(s.date)}${rv.has(s.date) ? ", revue" : ", pas encore revue"}${n ? `, ${n} lésion(s) découverte(s) ici` : ""}">` +
      `${rv.has(s.date) ? "✓ " : ""}${esc(s.date)}${n ? ` +${n}` : ""}</button>`;
  }).join("");
  if (keep) bar.querySelector(`[data-id="${keep}"]`)?.focus();
}
// menu déroulant des séances (même motif que la roue : Échap, clic ailleurs ou 2e clic le ferment)
function setSessMenu(open, refocus = false) {
  $("sessbar").hidden = !open; $("sessmb").setAttribute("aria-expanded", String(open));
  if (refocus) $("sessmb").focus();
}
$("sessmb").onclick = () => setSessMenu($("sessbar").hidden);
$("sessbar").onkeydown = e => { if (e.key === "Escape") { e.stopPropagation(); setSessMenu(false, true); } };
document.addEventListener("pointerdown", e => { if (!$("sessbar").hidden && !e.target.closest("#sessmenu")) setSessMenu(false); });
$("sessbar").onclick = e => { const b = e.target.closest("button"); if (!b) return; setSessMenu(false, true); if (b.getAttribute("aria-pressed") !== "true") srsShowA(b.dataset.id); };
function stepSession(d) {
  const L = poolSorted(), i = L.findIndex(s => s.displayed), s = i >= 0 && L[i + d];
  if (s) { announce(`Séance du ${s.date}`); srsShowA(s.id); } else toast(d > 0 ? "Pas de séance suivante." : "Pas de séance précédente.");
}
function addCurrent() {  // touche A : le point de fixation courant (clic ou J / K)
  const l = lesionList.find(x => navId(x) === navId(NAV.les.cur));
  if (!l) return toast("Choisissez d'abord un point de fixation (clic ou J / K).");
  l.inref ? toast(`Déjà suivi : ${l.refname}.`) : addRef(l);
}
function renderSteps() {
  renderStrip();
  const has = !!fmap, dates = has ? fmap.dates_sorted.length : 0;
  const nReady = poolSorted().length, rv = revSet(), reviewed = poolSorted().filter(s => rv.has(s.date)).length;
  const click = id => () => $(id).click();
  renderCover(rv);
  const complete = has && fmap.dates_sorted.every(d => fmap.lesions.every(l => lesStatus(l) === "exclu" || l.id in (fmap.dates[d].values || {})));
  // par étape : [état, raison, libellé du bouton d'action, action, bouton ciblé (désactivé avec lui)]
  const st = [
    flocked ? ["bloq", "données verrouillées (Réglages › Données enregistrées)"]
      : has ? ["fait", `${fmap.lesions.length} lésion${fmap.lesions.length > 1 ? "s" : ""} de référence`]
      : ["cours", "aucune lésion suivie : cliquez Suivre sur des points de l'onglet Fixations, sur n'importe quelle séance", "Voir les fixations", () => $("tab-lesions").click()],
    !has ? ["bloq", "aucune lésion suivie"]
      : nReady < 2 ? ["cours", "ajoutez les autres séances du patient à la liste des séances", "Ouvrir les séances…", click("ux2-sessbtn")]
      : reviewed >= nReady ? ["fait", `${nReady} séances validées : suivi appliqué et enregistré`]
      : ["cours", `${reviewed} séance${reviewed > 1 ? "s" : ""} validée${reviewed > 1 ? "s" : ""} sur ${nReady} : « Appliquer le suivi » sur la séance affichée, puis passage à la suivante`, "Appliquer le suivi", () => { $("tab-lesions").click(); goNext(); }, "tofollow"],
    !has || nReady < 2 ? ["bloq", !has ? "aucune lésion suivie" : "il faut au moins deux séances"]
      : dates >= nReady && complete ? ["fait", "toutes les séances sont recalées, mesurées et enregistrées"]
      : ["cours", "recaler chaque séance, mesurer les lésions suivies (recentrées depuis leur séance d'origine) et enregistrer", "Appliquer le suivi", click("fapply"), "fapply"],
    !has ? ["bloq", "aucune lésion suivie"] : dates >= 2 ? ["fait", "avis par séance, global et dernière séance disponibles"] : ["bloq", "une seule date enregistrée"]];
  const WORD = { fait: "Fait", cours: "En cours", bloq: "Bloquée" };
  const cur = st.findIndex(([s]) => s === "cours");
  st.forEach(([s, why, cta, go, target], i) => {
    const li = $("fstep" + (i + 1)), b = li.querySelector(".steplink");
    li.dataset.s = s;
    if (i === cur) li.setAttribute("aria-current", "step"); else li.removeAttribute("aria-current");
    li.querySelector(".sm").textContent = s === "fait" ? "✓" : i + 1;
    li.querySelector("small").textContent = `${WORD[s]} : ${why}`;
    b.hidden = !(i === cur && cta);  // le bouton d'action n'existe que sur l'étape en cours
    if (!b.hidden) { b.textContent = cta; b.onclick = go; b.disabled = !!target && $(target).disabled; b.classList.add("primary"); }
  });
  $("fapply").disabled = !has || !frefsN;  // relance manuelle : toujours possible dès qu'il y a une carte
  for (const id of ["fapply", "freport"]) $(id).classList.toggle("primary", id === (cur === 2 ? "fapply" : cur < 0 && has ? "freport" : ""));
  $("fnext").textContent = cur >= 0 ? `Étape suivante : ${STEP_TITLES[cur]} — ${st[cur][1]}.` : has ? "Parcours terminé : l'avis par séance, l'avis global et le rapport de suivi sont disponibles." : "";
}
// Une ligne par lésion, une colonne par date (référence, dates enregistrées, puis cette séance si elle n'est pas enregistrée) ;
// variation du SUVmax en % par rapport à la référence et à la date précédente (dernière colonne mesurée).
function renderFollow() {
  renderFixBar(); loadBilan();
  if (!fmap) { $("ftbl").innerHTML = ""; $("fnew").replaceChildren(); $("fcurves").replaceChildren(); return; }
  const cols = fmap.dates_sorted.map(d => ({ d, vals: fmap.dates[d].values || {} }));
  if (fres && !fmap.dates[fres.date]) cols.push({ d: fres.date + " (cette séance)", vals: fres.rows, cur: true });
  const sul = fmap.unit === "SUL";
  // une colonne = 5 lignes de 20 px, toujours dans le même ordre (SUVmax, SULpeak, volume, CT, alertes) : on suit une information en lisant la ligne
  const L5 = (a, b, c, d, e) => `<div class="fc"><div>${a}</div><div>${b}</div><div>${c}</div><div>${d}</div><div>${e}</div></div>`;
  const vol = v => v.vol_ml == null ? (v.flags.includes("sous le seuil de volume") ? "&lt; seuil" : "non délimitable") : `${fx(v.vol_ml, 1)} ml`;
  const trend = (v, p) => {  // volume vs la mesure précédente de la lésion : ▲ hausse, ▼ baisse, = stable (± 25 %)
    if (!p || v.vol_ml == null || !(p.vol_ml > 0)) return "";
    // départ sous 1 ml : écart en ml (± 0,5), un pourcentage n'y a pas de sens
    const small = p.vol_ml < 1, g = small ? v.vol_ml - p.vol_ml : (v.vol_ml - p.vol_ml) / p.vol_ml * 100, lim = small ? 0.5 : 25;
    const cl = g > lim ? "tr-up" : g < -lim ? "tr-down" : "", txt = `${g > 0 ? "+" : ""}${small ? fx(g, 1) + " ml" : g.toFixed(0) + " %"}`;
    return ` <span class="${cl}" title="Volume vs la mesure précédente : ${txt}">${g > lim ? "▲" : g < -lim ? "▼" : "="} ${txt}</span>`;
  };
  const alerts = v => {  // icône + infobulle, jamais de texte dans le tableau
    const t = [...v.flags, ...(v.contact.length ? ["au contact : " + v.contact.join(", ")] : []), ...(v.dist_mm > 6 ? [`pic à ${v.dist_mm.toFixed(0)} mm de la position attendue`] : [])];
    return t.length ? `<span class="wi warn" role="img" tabindex="0" title="${esc(t.join(" ; "))}" aria-label="Avertissement : ${esc(t.join(" ; "))}">⚠</span>` : "";
  };
  const ctl = v => !("ct" in v) ? "" : !v.ct || v.ct.why ? `<span title="${esc(v.ct && v.ct.why || "Pas de CT")}"> - </span>`
    : `<span title="Diamètres au CT (plan axial, tolérance HU) : plus grand × petit axe">${n1(v.ct.long_mm)} × ${n1(v.ct.short_mm)} mm</span>`;
  const cell = (v, p, gone) => !v ? `<td>${L5("—", "", "", "", "")}</td>` : `<td>${L5(
    `<span title="SUVmax${sul ? " / SULmax" : ""}">${n2(v.suv_max)}${sul ? " / " + n2(v.sul_max) : ""}</span>`, `${n2(v.sul_peak)}`,
    `<span title="Volume à 50 % du max local, au moins foie + 2 écarts-types (2,5 SUV sans foie)">${vol(v)}</span>${trend(v, p)}`, ctl(v), (gone ? "<b>absente</b> " : "") + alerts(v))}</td>`;
  const pct = (a, b) => a && b && b.suv_max >= 0.5 ? (a.suv_max - b.suv_max) / b.suv_max * 100 : null;
  // Ganglion : évolution du petit axe au CT, seulement pour une lésion marquée ganglion et des mesures fiables aux deux dates
  const sa = v => v && v.ct && !v.ct.why ? v.ct.short_mm : null;
  const dn = (a, b) => {  // a : dernier petit axe mesuré, b : celui de la base ; couleur = repère visuel (≥ 5 mm et ≥ 20 %), pas un statut
    if (a == null || b == null || !(b > 0)) return "";
    const g = a - b, p = g / b * 100, big = Math.abs(g) >= 5 && Math.abs(p) >= 20, sg = g > 0 ? "+" : "";
    return `<span${big ? ` class="${g > 0 ? "tr-up" : "tr-down"}"` : ' style="color:var(--label)"'} title="Petit axe du ganglion au CT : ${n1(b)} → ${n1(a)} mm (${sg}${fx(g, 1)} mm, ${sg}${p.toFixed(0)} %). Couleur et flèche si l'écart atteint 5 mm et 20 %.">${big ? (g > 0 ? "▲ " : "▼ ") : ""}${sg}${p.toFixed(0)} %</span>`;
  };
  const dl = (v, ct = "") => v == null ? `<td>${L5("—", "", "", ct, "")}</td>` : `<td class="${v > 25 ? "up" : v < -25 ? "down" : ""}">${L5(`${v > 0 ? "+" : ""}${v.toFixed(0)}`, "", "", ct, "")}</td>`;
  const iref = cols.findIndex(c => c.d === fmap.ref_date);  // dates triées : la référence n'est pas forcément la 1re
  $("ftbl").innerHTML = `<tr><th>Lésion</th>${cols.map(c => `<th>${esc(c.d)}</th>`).join("")}<th title="${TIP_DREF}">Δ % réf.</th><th title="${TIP_DPREC}">Δ % préc.</th><th><span class="vh">Actions</span></th></tr>` +
    fmap.lesions.map((l, i) => {
      const vs = cols.map(c => c.vals[l.id]), k = vs.map((v, j) => v ? j : -1).filter(j => j >= 0), last = vs[k[k.length - 1]];
      const ss = l.ganglion ? vs.map(sa) : [], kn = ss.map((s, j) => s == null ? -1 : j).filter(j => j >= 0), ls = ss[kn[kn.length - 1]];
      const nref = kn.length > 1 ? dn(ls, ss[iref] ?? ss[kn[0]]) : "", nprec = kn.length > 1 ? dn(ls, ss[kn[kn.length - 2]]) : "";
      const sub = [l.organe, l.ganglion ? (l.ganglion_auto ? "ganglion (auto, à confirmer)" : "ganglion") : "", l.since !== fmap.ref_date ? "depuis " + l.since : ""].filter(Boolean).join(" · ");
      return `<tr class="les${l.status === "exclu" ? " excl" : ""}" data-i="${i}" tabindex="0" title="${esc(l.note || "Aller à cette lésion")}">` +
        `<td>${L5(`<span class="nm" title="${esc(sub)}">${esc(l.name)}</span>`, `<span class="lab" title="${TIP_SULPEAK}">SULpeak</span>`, '<span class="lab">Volume</span>', l.ganglion ? `<span class="lab" title="${l.ganglion_auto ? "Ganglion détecté automatiquement, à confirmer avec le bouton « Ganglion » de la ligne" : "Marquée ganglion : son petit axe au CT est suivi (ligne CT des colonnes Δ %)"}">CT · ganglion${l.ganglion_auto ? " ?" : ""}</span>` : '<span class="lab">CT</span>', '<span class="lab">Alertes</span>')}</td>` +
        vs.map((v, j) => cell(v, vs.slice(0, j).reverse().find(Boolean), (l.absent || []).includes(cols[j].d))).join("") + dl(k.length > 1 ? pct(last, vs[iref] || vs[k[0]]) : null, nref) + dl(k.length > 1 ? pct(last, vs[k[k.length - 2]]) : null, nprec) +
        // Ganglion : bascule directe (même op que l'ancien « G » du menu ; le serveur pose ganglion_manuel)
        `<td class="ok"><button type="button" data-op="ganglion" aria-pressed="${!!l.ganglion}" aria-label="Ganglion : ${esc(l.name)}" title="${l.ganglion ? "Marquée ganglion (RECIST : petit axe) : cliquer pour retirer" : "Marquer comme ganglion (RECIST : petit axe)"}">Ganglion</button>` +
        `<button data-op="menu" class="ib" aria-haspopup="menu" title="Actions" aria-label="Actions de ${esc(l.name)}">☰</button></td></tr>`;
    }).join("");
  for (const tr of $("ftbl").querySelectorAll("tr.les")) {
    const l = fmap.lesions[tr.dataset.i];
    tr.onclick = async e => {
      const b = e.target.closest("button"); if (e.target.closest(".wi")) return;
      if (b) return b.dataset.op === "ganglion" ? editLesion(l, "ganglion") : rowMenu(l, b);
      // clic sur la case d'une date : comme une vignette (séance de cette date affichée, trois coupes sur la lésion)
      const j = e.target.closest("td") ? [...tr.children].indexOf(e.target.closest("td")) - 1 : -1, d = cols[j] && cols[j].d;
      if (!d) return goFollow(l);
      const t = thumbsT || await thumbsGet().catch(() => null), pos = t && t.pos && t.pos[d] && t.pos[d][l.id];
      pos ? goDate(d, pos, t.srs && t.srs[d]) : goFollow(l);
    };
    tr.onkeydown = e => { if (e.key === "Enter" && e.target === tr) goFollow(l); };
  }
  $("fnew").replaceChildren(...(fres ? fres.new : []).map(n => {
    const row = el("div", null, "mrow" + (n.exclu ? " nexcl" : "")), txt = el("span", null, "txt"), rel = el("span", relTxt(n), `rel-${n.pertinence_classe}`), acts = el("span", null, "acts");
    const quoi = `nouvelle fixation SUVmax ${n2(n.suv_max)}`, prop = n.pertinence_proposition,
      memo = n.pertinence_detail.filter(c => c.nom === "déjà écartée" || c.nom === "persistance").map(c => el("small", ` · ${c.nom === "persistance" ? "" : c.nom + " "}${c.valeur}`)), revoir = n.decision === "revoir";
    rel.title = REL_NOTE + "\n" + n.pertinence_detail.map(relPts).join("\n");
    txt.append(n.exclu ? `Exclue (${n.exclu}) : ` : `Nouvelle fixation : `, rel, `, SUVmax ${n2(n.suv_max)}, SULpeak ${n2(n.sul_peak)}, ${n.vol_ml == null ? "volume non mesuré" : fx(n.vol_ml, 1) + " ml"}` + (n.flags.length ? ` (⚠ ${n.flags.join(", ")})` : ""), " ", el("span", `Proposé : ${PROPOSE[prop]}`, "prop"), ...(n.ia ? iaBadge(n.ia) : []), ...memo, revoir ? el("b", " Votre décision : à revoir") : n.pilote ? el("b", " " + llmDit(n.pilote)) : "");
    row.append(txt, acts);
    // la proposition de l'appli et la décision du lecteur restent deux choses distinctes : rien n'est décidé sans un clic par fixation
    const ok = el("button", "Accepter la proposition"), rv = el("button", "À revoir");
    ok.title = `Accepter : ${PROPOSE[prop]}, puis fixation suivante`; ok.disabled = revoir && prop === "revoir"; ok.onclick = () => decideFix(n, prop, true);
    ok.setAttribute("aria-label", `Accepter la proposition (${PROPOSE[prop]}) : ${quoi}`);
    rv.title = revoir ? "Annuler « à revoir »" : "Garder dans la liste, à revoir, puis fixation suivante"; rv.onclick = () => decideFix(n, revoir ? "annuler" : "revoir");
    rv.setAttribute("aria-pressed", String(revoir)); rv.setAttribute("aria-label", `À revoir : ${quoi}`);
    acts.append(ok, rv);
    for (const [t, i, f] of [["Voir", "eye-line", () => gotoLesion(n)], ["Évolution", "line-chart-line", () => evoPoint(n.peak, "Nouvelle fixation")],
                             ["Suivre", "check-line", () => decideFix(n, "suivre")], ["Écarter", "indeterminate-circle-line", () => decideFix(n, "ecarter")]]) {
      const b = el("button", null, "ib"); b.dataset.act = i; b.title = t; b.innerHTML = ico(i); b.onclick = f;
      acts.append(b);
      b.setAttribute("aria-label", `${t} : ${quoi}`);
    }
    return row;
  }));
  navSync("new", fres ? fres.new : []);
}
// --- Bilan des décisions (GET /bilan, toutes les cartes) : ce que l'appli classait contre ce que le lecteur a décidé. Des comptes
// bruts, jamais un taux : le lecteur voyait la proposition, et les fixations d'un même patient ne sont pas indépendantes ---
const bilanBox = el("div"); $("fcurves").before(bilanBox);
let bilanRun = 0;
async function loadBilan() {
  const run = ++bilanRun, b = await getJson("/bilan").catch(() => null);
  if (run !== bilanRun) return;  // une demande plus récente est partie
  if (!b || b.error || !(b.decisions || b.illisibles)) return bilanBox.replaceChildren();
  const D = ["suivre", "ecarter", "revoir"], s = k => k > 1 ? "s" : "", rf = b.retenues_faibles.length, he = b.hautes_ecartees.length;
  const tab = (t, noms) => Object.entries(t).map(([k, v]) => `${noms[k] || k} : ${D.map(d => v[d]).join(" / ")}`).join(" ; ");
  const cas = L => L.length ? L.map(x => `patient ${esc(x.patient)}, ${esc(x.date)}` + (x.avant !== undefined ? ` (${REL[x.avant] || "classe inconnue"} → ${REL[x.classe]}, règles v${+x.regles || 0})`
    : x.motifs.length ? ` (${x.motifs.map(esc).join(", ")})` : "")).join(" ; ") : "aucune";
  bilanBox.innerHTML = `<p class="hint">Bilan des décisions : ${pl(b.decisions, "décision")} sur ${pl(b.patients, "patient")} et ${pl(b.seances, "séance")} ` +
    `(${pl(b.seances_revues, "revue")}) : ${rf} suivie${s(rf)} classée${s(rf)} « ${REL.faible} », ${he} « ${REL.haute} » écartée${s(he)}.</p>` +
    aide("bilan", "Dernière décision de chaque fixation, sur toutes les cartes de cet appareil, la classe étant recalculée avec les règles actuelles. Ce sont des comptes, pas une mesure de justesse : " +
      "vous décidiez en voyant la proposition, et les fixations d'un même patient se ressemblent (le nombre de patients compte plus que celui des décisions). " +
      `Par classe (suivre / écarter / à revoir) : ${tab(b.classe_decision, REL)}. Par proposition : ${tab(b.proposition_decision, PROPOSE)}. ` +
      `Suivies classées « ${REL.faible} » : ${cas(b.retenues_faibles)}. « ${REL.haute} » écartées : ${cas(b.hautes_ecartees)}. ` +
      `Classe changée depuis la décision (autres règles) : ${cas(b.changements)}.` +
      (Object.values(b.ia_decision || {}).some(v => D.some(d => v[d])) ? ` Décisions prises avec un second avis IA affiché, par avis de l'IA : ${tab(b.ia_decision, IA_PROP)}.` : "") + (b.illisibles ? ` ${pl(b.illisibles, "entrée")} du journal illisible${s(b.illisibles)}, non comptée${s(b.illisibles)}.` : ""),
      "Détail du bilan");
}
// --- Revue des nouvelles fixations : l'appli propose, le lecteur décide une fixation à la fois ; la décision est gardée dans la carte ---
const PROPOSE = { suivre: "suivre", ecarter: "écarter", revoir: "à revoir" };  // relevance.PROPOSITIONS
const fixBar = el("div"); fixBar.hidden = true;
fixBar.innerHTML = `<p class="hint"></p>` + aide("revue-fix", "« Proposé » est le résultat de règles tirées de critères publiés (détail au survol de la classe) : ce n'est ni une probabilité ni un avis médical, et rien n'est décidé sans vous. " +
  "« Accepter la proposition » l'applique à cette seule fixation, puis passe à la suivante ; « Suivre », « Écarter » et « À revoir » permettent un autre choix. " +
  "Une fixation à revoir reste dans la liste ; une fixation écartée n'est plus listée à cette date (recochez ✓ dans l'onglet Fixations pour y revenir) ; aux autres dates, elle est toujours listée, avec la mention « déjà écartée le … ». " +
  "« Présente à n dates sur N » : dates de la liste des séances où ce point atteint le seuil, à titre d'information. Chaque décision est gardée dans la carte du patient avec la proposition du moment.", "Comment revoir les fixations");
$("fnew").before(fixBar);
function renderFixBar() {
  const L = fmap && fres ? fres.new : [], n = L.filter(x => !x.decision).length, tot = fres ? fres.new_total : 0;
  fixBar.hidden = !L.length && !(fmap && tot);
  fixBar.firstChild.textContent = `${pl(n, "restante")} · ${L.length} sur ${pl(tot, "nouvelle")} ${tot > 1 ? "fixations" : "fixation"}` +
    (tot > L.length ? " : réappliquez le suivi pour lister la suite" : "");
  iaBtn.hidden = !iaOn || !L.length;
  if (iaBox.pour !== fres) { iaBox.pour = null; iaBox.replaceChildren(); }  // aperçu d'un autre suivi : périmé
}
// --- Second avis par IA (avis_ia.py ; éteint par défaut, case du panneau Données) : aperçu exact de ce qui partirait, envoi sur
// confirmation seulement, puis pastille « IA : … » par fixation. Jamais une décision : classe, tri, totaux et rapport inchangés ---
const IA_PROP = { suivre: "suivre", ecarter: "écarter", revoir: "à revoir", indetermine: "indéterminé" };  // relevance.AVIS_IA
let iaOn = false;  // réglage « ia » (donnees.js : syncIa)
const iaBtn = el("button", "Second avis IA"), iaBox = el("div");
iaBtn.type = "button"; iaBtn.id = "ianew"; iaBtn.hidden = true; iaBtn.title = "Montre d'abord ce qui serait envoyé : rien ne part sans votre confirmation";
fixBar.append(iaBtn); fixBar.after(iaBox);
function iaBadge(a) {  // distincte de « Proposé : … » (règles de l'appli) ; « désaccord » : l'IA et l'appli s'opposent (suivre contre écarter)
  const s = el("span", `IA : ${IA_PROP[a.proposition]}`, "prop ia");
  s.title = `Second avis par IA, confiance ${a.confiance} : ni une décision ni un avis médical.` + a.raisons.map(r => `\n${r.sens} le suivi : ${r.critere}`).join("");
  return [" ", s, ...(a.desaccord ? [el("b", " désaccord")] : [])];
}
// Parcours commun aux nouvelles fixations du suivi (ci-dessous) et au tableau des fixations (iaTable, images.js). src : { box : où
// montrer l'aperçu (box.pour : la liste dont l'aperçu est ouvert) ; q : suite de l'adresse de l'aperçu (rien, ou les pics demandés) ;
// liste() : la liste affichée (une autre à la réponse : périmé) ; sur(a), ordre : « n fixations sur combien », dans quel ordre ;
// dit(texte, erreur) ; pose(liste, avis reçus) }
async function iaDemande(src) {
  const run = src.liste(), a = await getJson("/ia/apercu" + src.q).catch(() => ({ error: OFFLINE }));
  if (a.error) return src.dit(a.error, true);
  if (src.liste() !== run) return;  // une autre séance s'est ouverte entre-temps
  const box = src.box, dit = src.dit, ferme = () => { box.pour = null; box.replaceChildren(); };
  box.pour = run;
  const img = (b, quoi, i) => b ? `<img src="data:image/png;base64,${esc(b)}" width="96" height="96" alt="Vignette ${quoi} envoyée, fixation ${+i}">` : "";
  box.innerHTML = `<p class="hint"><b>Aperçu du second avis IA</b> : rien n'est encore parti. Seraient envoyés à ${esc(a.hote)} (modèle ${esc(a.modele)}) ` +
    `${pl(+a.fixations, "fixation")}${src.sur(a)} (${+a.plafond} au plus par envoi, ${src.ordre}, numérotées dans un ordre mélangé), ` +
    `${pl(+a.images, "vignette")} sans texte et les chiffres ci-dessous, ${ko(+a.octets)} en tout. Ni identité, ni date, ni dossier, ni nom ou note de lésion, ni position.</p>` +
    a.charge.fixations.map(x => { const g = a.vignettes.find(g => g.i === x.i) || {};
      return `<div class="mrow"><span class="txt">${esc(Object.entries(x).map(([k, c]) => `${k} : ${c && typeof c === "object" ? JSON.stringify(c) : c ?? "—"}`).join(" · "))}</span>${img(g.tep, "TEP", x.i)}${img(g.ct, "CT", x.i)}</div>`; }).join("") +
    aide("ia-consigne", esc(a.consigne), "Consigne envoyée avec ces fixations") +
    `<div class="btns"><button type="button" class="primary">Envoyer…</button><button type="button">Fermer l'aperçu</button></div>`;
  const [go, non] = box.querySelectorAll(".btns button");
  go.disabled = !a.cle_presente;
  if (!a.cle_presente) dit("Clé de l'API absente : enregistrez-la dans Réglages › Données enregistrées pour pouvoir envoyer.", true);
  non.onclick = ferme;
  box.scrollIntoView?.({ block: "nearest" });  // demandé depuis une ligne du tableau : l'aperçu est plus haut
  go.onclick = async () => {
    if (!await ux2dConfirm(`Envoyer ${pl(+a.fixations, "fixation")} (chiffres et ${pl(+a.images, "vignette")} de l'aperçu) à ${a.hote} ? Un seul envoi, sans relance ; il est noté au journal des envois.`,
                           { titre: "Second avis IA", ok: "Envoyer" })) return;
    ferme();
    busy("ia", "Second avis IA : attente de la réponse (30 s au plus)…", null, "ia");
    const r = await post("/ia/avis", { jeton: a.jeton }).catch(() => ({ error: OFFLINE }));
    busy("ia", "");
    if (r.error) return dit(r.error, true);
    if (r.cancelled) return dit("Second avis IA annulé : la réponse est ignorée (l'envoi a pu avoir lieu, voir le journal des envois).");
    if (src.liste() === run) src.pose(run, r.avis);
    const nd = r.avis.filter(x => x.desaccord).length;
    dit(r.note ? `Second avis IA sans réponse exploitable (${r.note}) : fixations marquées « indéterminé ».`
      : `Second avis IA reçu pour ${pl(r.avis.length, "fixation")}${nd ? `, dont ${nd} en désaccord avec la proposition de l'appli` : ""}. Ce n'est pas une décision : à vous de décider.`, !!r.note);
  };
}
iaBtn.onclick = () => iaDemande({ box: iaBox, q: "", liste: () => fres, sur: a => ` sur ${+a.listees}`, ordre: "les plus pertinentes d'abord", dit: fsay,
  pose(run, avis) { for (const x of avis) { const n = run.new.find(n => String(n.peak) === String(x.peak)); if (n) n.ia = x; } renderFollow(); } });
let fixBusy = false, fixAt = 0;
async function decideFix(n, d, accepte = false) {  // d : suivre, ecarter, revoir, ou annuler (revient sur « à revoir »)
  if (fixBusy || performance.now() - fixAt < 400) return;  // double clic : la fixation suivante a déjà pris la place de celle-ci
  const run = fres, i = run.new.indexOf(n), focus = $("fnew").contains(document.activeElement);
  fixBusy = true;
  try {
    const r = d === "suivre" ? await refUpdate("add", { vox: n.peak, accepte }) : d === "annuler" ? await refUpdate("unignore", { vox: n.peak })
      : await refUpdate("ignore", { vox: n.peak, verdict: d, accepte });
    if (r.error) return fsay(r.error, true);
    if (fmap && fres === run) {  // case ✓ du tableau : suit la décision, plus un ancien choix du navigateur
      fmap.ignores = r.ignores;
      const m = valMap();
      if (!llmPage()) for (const p of [n.peak, n.detection]) if (p) delete m[p.join(",")];
      valSave(m);
    }
    const llm = llmPage() && d !== "suivre";  // avis d'un LLM : la fixation reste à décider par le lecteur
    if (llm) n.pilote = d === "annuler" ? null : d; else if (d === "revoir") n.decision = d; else if (d === "annuler") delete n.decision; else { run.new.splice(i, 1); run.new_total--; }
    if (d === "suivre") {  // mesurée par le serveur au point : pas de nouveau suivi
      run.rows[r.id] = r.measure;
      await showMap(); loadData();
    } else if (fres === run) { renderFollow(); renderRefs(); }
    fsay(`Fixation SUVmax ${n2(n.suv_max)} : ${{ suivre: `suivie (${r.id})`, ecarter: "écartée", revoir: "à revoir", annuler: "décision annulée" }[d]}.`);
    if (fres === run && d !== "annuler") nextFix(d === "revoir" || llm ? i + 1 : i, focus);  // sinon : une autre séance s'est ouverte entre-temps
  } finally { fixBusy = false; fixAt = performance.now(); }
}
// fixation suivante sans décision (à partir du rang i, puis depuis le début) ; focus sur « Voir », jamais sur « Accepter »
function nextFix(i, focus) {
  const L = fres.new, k = L.findIndex((n, j) => j >= i && !n.decision), t = k >= 0 ? k : L.findIndex(n => !n.decision);
  if (t < 0) return announce("Toutes les fixations listées ont une décision.");
  navTo("new", t);
  if (focus) $("fnew").children[t].querySelector('[data-act="eye-line"]').focus({ preventScroll: true });
}
// Menu « burger » d'une lésion suivie : toutes ses actions (le tableau ne garde qu'un bouton par ligne)
function rowMenu(l, btn) {
  const old = $("rowmenu"); if (old) old.remove();
  const m = document.createElement("div"); m.id = "rowmenu"; m.setAttribute("role", "menu");
  const items = [["evo", "line-chart-line", "Évolution (images alignées)"], ["name", "pencil-line", "Renommer"], ["note", "file-edit-line", "Note libre"],
                 ["status", l.status === "exclu" ? "check-line" : "indeterminate-circle-line", l.status === "exclu" ? "Valider" : "Exclure"],
                 ...fmap.lesions.filter(x => x.id !== l.id).map(x => [`merge:${x.id}`, "", `Doublon : fusionner dans ${x.name}`]), ["remove", "delete-bin-line", "Retirer de la carte"]];
  m.innerHTML = items.map(([op, ic, t]) => `<button type="button" role="menuitem" data-op="${esc(op)}"${op === "remove" ? ' class="danger"' : ""}>${ic ? ico(ic) : '<span aria-hidden="true">⇄</span>'}${esc(t)}</button>`).join("");
  document.body.append(m);
  const r = btn.getBoundingClientRect();
  m.style.top = Math.max(8, Math.min(r.bottom + 4, innerHeight - m.offsetHeight - 8)) + "px"; m.style.left = Math.max(8, Math.min(r.right, innerWidth - 8) - m.offsetWidth) + "px";  // toujours dans l'écran (téléphone)
  const away = e => { if (!m.contains(e.target)) close(); }, key = e => { if (e.key === "Escape") { close(); btn.focus(); } };
  const close = () => { m.remove(); document.removeEventListener("pointerdown", away, true); document.removeEventListener("keydown", key, true); };
  document.addEventListener("pointerdown", away, true); document.addEventListener("keydown", key, true);
  m.onclick = e => { const b = e.target.closest("button"); if (!b) return; close(); b.dataset.op === "evo" ? evoLesion(l) : editLesion(l, b.dataset.op); };
  m.querySelector("button").focus();
}
// Position de la lésion sur la séance affichée : pic mesuré par le suivi, sinon la position de référence (séance de référence)
function goFollow(l) {
  const r = fres && fres.rows[l.id], p = !r && refPeaks().find(x => x.l.id === l.id);  // p : position enregistrée à cette date (suivi pas encore recalculé)
  if (r) gotoLesion(r); else if (p && p.peak && !p.approx) gotoLesion({ peak: p.peak }); else if (!fres || fres.date === fmap.ref_date) gotoLesion({ peak: l.vox });
}
let followRun = null;  // un seul suivi à la fois : l'ouverture d'une séance le lance d'office, un bouton cliqué pendant ce temps s'y joint
function applyFollow(ask = true) { return followRun || (followRun = applyFollow1(ask).finally(() => { followRun = null; })); }
// Séance qui vient de s'afficher : le serveur refuse le suivi tant que ses organes ne sont pas segmentés (watchOrgans : 3 min au plus)
async function waitOrgans() { for (let k = 0; k < 600 && orgOk !== orgToken; k++) await sleep(300); }
// Ouverture d'une séance d'un patient reconnu (organes prêts, jeton tok de watchOrgans) : suivi appliqué d'office, pour avoir
// positions, mesures et état « détectée / non détectée au seuil » sans clic ; rien n'est enregistré dans la carte.
async function autoFollow(tok) {
  while (followRun) await followRun.catch(() => {});  // suivi de la séance précédente encore en cours
  if (tok === orgToken && fkey && fmap && fmap.lesions.length && !fres) applyFollow(false);
}
async function applyFollow1(ask) {
  const key = $("frefs").value;
  if (!key || ask && !await ux2dConfirm(`Appliquer le suivi à cette séance ? Elle sera recalée sur les autres séances du patient, puis chaque lésion suivie y sera mesurée (au point où elle a été découverte si c'est cette séance, recentrée sinon).`,
                                        APPLY_DLG)) return;
  // --- calcul long : actions du suivi désactivées (pas de double clic), étape et avancement lus sur /fstatus, « Annuler » sûr ---
  const btns = [...document.querySelectorAll(".factions button, .fbtns button")], was = btns.map(b => b.disabled);
  btns.forEach(b => b.disabled = true); $("fapply").textContent = "Suivi en cours…";
  setBusy($("followsec"), true); fsay("Suivi en cours : recalage, puis mesure de chaque lésion.");
  let polling = true, r;
  (async () => {
    while (polling) {
      const t = await getJson("/fstatus").catch(() => null);
      if (polling && t && t.running) busy("follow", t.step, t.progress, "follow");
      await sleep(500);
    }
  })();
  try {
    r = await getJson(`/follow?key=${key}&thr=${parseFloat($("thr").value) || 2.5}&vmin=${parseFloat($("volmin").value) || 0}${exclQ()}`);
  } finally {
    polling = false; busy("follow", "");
    btns.forEach((b, i) => b.disabled = was[i]); $("fapply").textContent = "Appliquer le suivi";
    setBusy($("followsec"), false);
  }
  {
    if (r.error) { fsay(r.error, !r.cancelled); return; }
    if (examDate() && r.date !== examDate()) return;  // une autre séance s'est ouverte pendant le calcul : résultat périmé
    setKey(key); fres = r;
    $("frecord").disabled = r.date === r.ref_date;
    fsay(`Recalage : ${r.method}, décalage (z ; y ; x) = ${r.shift_mm.map(fr).join(" ; ")} mm` +
      (r.score != null ? `, corrélation du squelette ${n2(r.score)}` : "") +
      (r.rigid ? `. Rotation rigide ${r.rigid.applied ? "appliquée aux positions" : "non retenue"} : ${n2(r.rigid.before)} → ${n2(r.rigid.after)}, ` +
        `angles (z ; y ; x) ${r.rigid.angles.map(fr).join(" ; ")}°, translation ${r.rigid.shift_mm.map(fr).join(" ; ")} mm` : "") + `. ${r.new_total} nouvelle(s) fixation(s) détectée(s) (≥ ${$("thr").value} SUV), ${r.new.length} affichée(s), les « à examiner » d'abord` +
      `${r.new.some(n => n.exclu) ? `, dont ${r.new.filter(n => n.exclu).length} exclue(s) (zones exclues, en fin de liste)` : ""}.` + (r.warning ? ` ⚠ ${r.warning}.` : ""));
    await showMap();
    return true;  // suivi appliqué (goNext n'enchaîne que dans ce cas)
  }
}
// --- Revue des séances : on passe de séance en séance (ordre chronologique) pour ajouter et valider les lésions de chaque date ---
const dKey = d => String(d).split("/").reverse().join("");
const revSet = () => new Set((fmap && fmap.seances_revues) || []);
const poolSorted = () => srsSt.sessions.filter(s => s.status === "ready" && s.can_show && s.date).sort((a, b) => dKey(a.date).localeCompare(dKey(b.date)));
const nextSess = () => { const L = poolSorted(), i = L.findIndex(s => s.displayed); return i >= 0 ? L[i + 1] : undefined; };
// bouton du bas du volet Fixations « Appliquer le suivi » : suivi appliqué à la séance affichée et enregistré
// à sa date, séance marquée vue, puis séance suivante (recalée sur la référence pour voir où sont les lésions), ou le Suivi après
// la dernière ; rien n'enchaîne si le suivi échoue
async function goNext() {
  const b = $("tofollow");
  if (!fmap || b.dataset.busy) return;
  b.dataset.busy = "1"; b.disabled = true;
  try {
    if (!await applyFollow(false)) return toast($("fmsg").textContent || "Suivi non appliqué : la séance reste affichée.");
    const r = await refRecord({ reviewed: true });
    if (r.error) return toast(r.error);
    await showMap(); loadData();
    const n = nextSess();
    if (!n) { await showMap(); return $("tab-suivi").click(); }
    if (await srsShowA(n.id) === "ready") { await loadRefs(); await waitOrgans(); if (fkey && frefsN && !fres) await applyFollow(false); }  // positions et mesures des lésions suivies sur cette séance
    $("tab-lesions").click();
  } finally { delete b.dataset.busy; b.disabled = !fmap; }
}

// « Réappliquer le suivi » : relance à la main l'analyse des lésions suivies sur la séance affichée : la référence est remesurée à leurs positions, une autre séance
// est recalée puis mesurée (positions, valeurs et vignettes refaites) ; rien n'est enregistré dans la carte pour une séance ultérieure
async function rerunRef() {
  if (!fmap || !fkey) return;
  const b = $("refrerun"); b.disabled = true;
  try {
    if (await applyFollow(false)) toast("Suivi réappliqué sur la séance affichée.", { ok: true });  // sinon : la raison est déjà affichée
  } finally { b.disabled = false; }
}
$("refrerun").onclick = rerunRef;
// « Appliquer le suivi » : chaque séance de la liste est affichée, recalée sur la référence, mesurée (lésions détectées ou non) puis
// enregistrée ; la séance de départ est ré-affichée à la fin.
async function applyAll() {
  const todo = srsSt.sessions.filter(s => s.status === "ready" && s.can_show);
  if (!todo.length) return applyFollow();
  if (!await ux2dConfirm(`Appliquer le suivi à ${todo.length} séance${todo.length > 1 ? "s" : ""} de la liste ? Chacune sera affichée, recalée, mesurée aux lésions suivies puis enregistrée (nombres seulement).`,
                         APPLY_DLG)) return;
  const home = srsSt.sessions.find(s => s.displayed), done = [], failed = [];
  for (const [i, s] of todo.entries()) {
    busy("applyall", `Appliquer le suivi : séance ${i + 1} sur ${todo.length}`, i / todo.length);
    await srsPoll();  // état frais : la séance affichée a changé depuis l'itération précédente
    const fresh = srsSt.sessions.find(x => x.id === s.id) || s;
    if (!fresh.displayed && await srsShowA(s.id) !== "ready") { failed.push(s.date || s.id); continue; }
    await loadRefs();  // la page se reconstruit après l'affichage : on attend que la liste des références soit relue
    fres = null;  // jamais un suivi resté d'une autre séance : on n'enregistre que ce qui vient d'être calculé pour celle-ci
    await waitOrgans();
    if (!fres) await applyFollow(false);  // déjà fait si le suivi d'office est passé pendant l'attente
    if (fres && fres.date === s.date) {
      const r = await refRecord();
      r.error ? failed.push(`${s.date} : ${r.error}`) : done.push(s.date);
    } else failed.push(`${s.date} : ${$("fmsg").textContent.slice(0, 120) || "suivi non appliqué"}`);
    await srsPoll();
  }
  busy("applyall", "");
  if (home && !srsSt.sessions.find(s => s.displayed && s.id === home.id)) await srsShowA(home.id);
  await showMap(); loadData();
  fsay(`Suivi appliqué à ${done.length} séance${done.length > 1 ? "s" : ""}` + (failed.length ? `, ${failed.length} en échec (${failed.join(", ")})` : "") + ".", !!failed.length);
}
async function addLesion(vox) {
  if (!fkey) return fsay("Aucune référence choisie : choisissez-en une dans la liste ou définissez-en une.", true);
  const name = await ux2dPrompt("Nom de la lésion (facultatif)", "", { titre: "Ajouter une lésion", ok: "Ajouter" });
  if (name === null) return;
  const r = await refUpdate("add", { vox, name });
  if (r.error) return fsay(r.error, true);
  if (fres && fres.date !== fmap.ref_date) await applyFollow(false); else await showMap();
}
async function editLesion(l, op) {
  let body = { key: fkey, op, id: l.id };
  if (op.startsWith("merge:")) {
    const into = fmap.lesions.find(x => x.id === op.slice(6));
    if (!await ux2dConfirm(`Fusionner ${l.name} dans ${into.name} ? ${into.name} garde ses mesures et reçoit les dates qui lui manquent ; ${l.name} est retirée.`,
                           { titre: "Fusionner deux lésions", ok: "Fusionner", danger: true })) return;
    body = { key: fkey, op: "merge", id: l.id, into: into.id };
  } else if (op === "name" || op === "note") {
    const v = await ux2dPrompt(op === "name" ? "Nom de la lésion" : "Note libre", l[op] || "",
                               { titre: op === "name" ? "Nommer la lésion" : "Annoter la lésion", ok: "Enregistrer" });
    if (v === null) return;
    body.value = v;
  } else if (op === "ganglion") body.value = !l.ganglion;
  else if (op === "status") body.status = l.status === "exclu" ? "valide" : "exclu";
  else if (!await ux2dConfirm(`Retirer ${l.name} de la carte (et ses mesures de toutes les dates) ?`,
                              { titre: "Retirer la lésion", ok: "Retirer", danger: true })) return;
  const r = await post("/ref/update", body);
  if (r.error) fsay(r.error, true);
  await showMap();
}
$("tofollow").onclick = goNext;
$("fapply").onclick = applyAll;
$("fapply1").onclick = () => applyFollow();
$("frecord").onclick = async () => {
  if (!fres || !await ux2dConfirm(`Enregistrer les mesures du ${fres.date} dans la carte du patient (nombres seulement) ?`,
                                  { titre: "Enregistrer la date", ok: "Enregistrer" })) return;
  const r = await refRecord();
  fsay(r.error || `Mesures du ${fres.date} enregistrées.`, !!r.error);
  await showMap(); loadData();
};
$("frefs").onchange = () => { setKey($("frefs").value); fres = null; $("frecord").disabled = true; showMap(); };
// Méthode d'analyse : registre côté serveur (/methods), la page n'en code aucune ; choix mémorisé avec le patient,
// avis de statut (/avis) calculé sur les lésions suivies (dates enregistrées + cette séance si le suivi y est appliqué).
let mcat = null;
// Statut → symbole et ton (PERCIST et RECIST) : le code et le mot portent l'information, le symbole et la couleur la doublent
const VERDICT = { RMC: ["✓", "resp"], RC: ["✓", "resp"], RMP: ["↘", "resp"], RP: ["↘", "resp"], MMS: ["→", "stable"], MS: ["→", "stable"],
                  PMP: ["↗", "prog"], PE: ["↗", "prog"], NE: ["?", "ne"] };
async function renderAnalyse() {
  $("fanalyse").hidden = $("fmeth").hidden = !fmap;
  if (!fmap) return setBadge("badge-suivi", 0);
  mcat = mcat || await getJson("/methods");
  const a = await getJson("/avis?key=" + fkey), ch = a.choix || fmap.analyse || {};
  lastAvis = a; renderCurves(a);
  $("fcancer").innerHTML = mcat.cancers.map(c => `<option value="${c.id}">${esc(c.nom)}</option>`).join("");
  if (ch.cancer) $("fcancer").value = ch.cancer;
  fillMethods(ch.methode);
  setBadge("badge-suivi", (a.avertissements || []).length, "avertissement(s) de l'avis de statut (comparabilité des séances, conditions d'acquisition, grille) : détail dans l'encadré ⚠ de l'onglet Suivi", true);
  $("favissum").textContent = a.statut ? `Avis de statut : ${a.statut} · ${a.libelle}` : "Avis de statut";
  if (a.error) return $("favis").innerHTML = `<p class="warn">${esc(a.error)}</p>`;
  // blocs repliables : leur état ouvert survit au nouveau rendu (case « progression des non-cibles » par exemple)
  const open = s => $("favis").querySelector(s)?.open ? " open" : "", warns = a.avertissements || [];
  const [sym, tone] = VERDICT[a.statut] || ["?", "ne"], p = a.pertinence;
  const seq = a.sequence || [], lastD = (a.details || []).slice(-1)[0], sline = s => `<p class="hint"><b>${esc(s.de)} → ${esc(s.a)}</b> : ${esc(s.statut)} · ${esc(s.libelle)}. ${esc(s.texte)}` +
    (s.nouvelles && s.nouvelles.length ? `<br>Nouvelle(s) lésion(s) : ${esc(s.nouvelles.join(", "))}` : "") + "</p>";
  $("favis").innerHTML = `<p class="hint"><b>Avis global</b> depuis la première séance (${esc(fmap.ref_date)})${lastD ? ` jusqu'au ${esc(lastD.date)}` : ""}</p><div class="verdict v-${tone}"><span class="vsym" aria-hidden="true">${sym}</span>` +
    `<span class="vcode">${esc(a.statut)}</span><span class="vword">${esc(a.libelle)}</span><span class="vmeth">${esc(a.methode)}</span></div>` +
    (a.reserve ? `<p class="vres">⚠ ${esc(a.reserve)}</p>` : "") +
    // pertinence de l'avis : lésions prises en compte par la méthode (PERCIST : validées ; RECIST : cibles) sur le total suivi
    (a.couverture ? `<p class="hint cov-${esc(a.couverture.niveau)}" title="Pertinence de l'avis (heuristique) : plus la part de lésions suivies prises en compte est faible, moins l'avis représente la maladie">` +
      `Pertinence de l'avis : <b>${a.couverture.prises} / ${a.couverture.total}</b> lésions prises en compte (${a.couverture.pct} %, ${esc(a.couverture.niveau)})</p>` : "") +
    // classe de pertinence des lésions qui motivent l'avis (relevance.py, calculée par le serveur)
    (p ? `<p class="hint" title="${esc(p.libelle)}">Lésions qui motivent l'avis : ${p.lesions.map(x => `${esc(x.nom)} (${esc(x.classe)})`).join(", ")}</p>` : "") +
    (seq.length ? `<details class="subsec avseq"${open(".avseq") || " open"}><summary>Avis de séance à séance (${seq.length})</summary>${seq.map(sline).join("")}</details>` : "") +
    (a.derniere ? `<p class="hint"><b>Dernière séance, à titre d'information</b> (${esc(a.derniere.de)} → ${esc(a.derniere.a)}) : ${esc(a.derniere.statut)} · ${esc(a.derniere.libelle)}. L'avis officiel reste celui depuis la référence.</p>` : "") +
    (warns.length ? `<details class="warnbox"${open(".warnbox")}><summary>⚠ ${warns.length} avertissement${warns.length > 1 ? "s" : ""} ` +
      `(comparabilité, conditions, grille)</summary><ul>${warns.map(w => `<li>${esc(w)}</li>`).join("")}</ul></details>` : "") +
    `<details class="subsec avdet"${open(".avdet")}><summary>Détail par date${a.tableau ? " et tableau" : ""}</summary>` +
    a.details.map(d => `<p class="hint"><b>${esc(d.date)}${d.provisoire ? " (cette séance, non enregistrée)" : ""}</b> : ${esc(d.libelle)}. ${esc(d.texte)}` +
      (d.exclues.length ? `<br>Exclues du calcul : ${esc(d.exclues.join(", "))}` : "") + hetero(d.heterogeneite) +
      ("pe_non_cible" in d && !d.provisoire ? `<br><label><input type="checkbox" data-pe="${esc(d.date)}"${d.pe_non_cible ? " checked" : ""}> ` +
        "Progression sans équivoque des non-cibles (jugement du lecteur)</label>" : "") + "</p>").join("") +
    (a.tableau ? `<table aria-label="Tableau de l'avis par date"><tr>${a.tableau.colonnes.map(c => `<th>${esc(c)}</th>`).join("")}</tr>` +
      a.tableau.lignes.map(r => `<tr>${r.map(c => `<td>${esc(c)}</td>`).join("")}</tr>`).join("") + "</table>" : "") +
    `</details><p class="note">${esc(a.mention)}</p>`;
  for (const cb of $("favis").querySelectorAll("input[data-pe]")) cb.onchange = async () => {
    const r = await refUpdate("pe_non_cible", { date: cb.dataset.pe, value: cb.checked });
    if (r.error) fsay(r.error, true);
    await renderAnalyse();
  };
}
// Réponse hétérogène par lésion (SULpeak vs référence, seuils PERCIST), calculée par le serveur pour chaque date.
function hetero(h) {
  if (!h) return "";
  const n = h.comptes, l = (k, t) => n[k] ? `${n[k]} ${t}` + ` (${esc(h[k].join(", "))})` : `0 ${t}`;
  return `<br>Lésions : ${l("baisse", "en baisse")}, ${l("stable", n.stable > 1 ? "stables" : "stable")}, ${l("hausse", "en hausse")}` +
    (n.non_evaluable ? `, ${l("non_evaluable", "non évaluable(s)")}` : "") + (h.mixte ? ` <b class="warn">⚠ réponse mixte</b>` : "");
}
function fillMethods(sel) {
  const c = $("fcancer").value, cat = mcat.cancers.find(x => x.id === c);
  $("fmethod").innerHTML = mcat.methodes.filter(m => m.cancers.includes(c)).map(m =>
    `<option value="${m.id}"${m.disponible ? "" : " disabled"} title="${esc(m.note)}">${esc(m.nom)}${m.disponible ? "" : " (bientôt)"}</option>`).join("");
  $("fmethod").value = sel || (cat && cat.defaut) || "";
}
async function saveMethod() {
  const r = await refUpdate("method", { cancer: $("fcancer").value, methode: $("fmethod").value });
  if (r.error) fsay(r.error, true);
  else lesions();  // l'expert sarcome du score dépend du type de cancer
  await showMap();
}
$("fcancer").onchange = () => { fillMethods(); saveMethod(); };
$("fmethod").onchange = saveMethod;

// --- Courbes d'évolution du suivi : une valeur par date enregistrée (SVG inline, sans dépendance) ---
let lastAvis = null, fcurveMet = "sul";
const fcurveHidden = new Set();  // lésions masquées depuis la légende
const CURVE_C = ["var(--s1)", "var(--s2)", "var(--s3)", "var(--s4)", "var(--s5)", "var(--s6)"], CURVE_SH = ["circle", "square", "triangle", "diamond", "cross"], CURVE_G = ["●", "■", "▲", "◆", "✚"];
const fday = d => { const [j, m, a] = String(d).split("/").map(Number); return Date.UTC(a, m - 1, j); };
const fnum = v => fr(Math.round(v * 100) / 100);
// Marqueur : la forme distingue les séries, la couleur seule ne suffit pas
function shp(s, x, y, c) {
  const st = `style="fill:${c};stroke:${c}"`;
  return { circle: `<circle cx="${x}" cy="${y}" r="4.5" ${st}/>`, square: `<rect x="${x - 4}" y="${y - 4}" width="8" height="8" ${st}/>`,
    triangle: `<path d="M${x} ${y - 5}L${x + 5} ${y + 4}H${x - 5}Z" ${st}/>`, diamond: `<path d="M${x} ${y - 6}L${x + 6} ${y}L${x} ${y + 6}L${x - 6} ${y}Z" ${st}/>`,
    cross: `<path d="M${x - 5} ${y}H${x + 5}M${x} ${y - 5}V${y + 5}" style="fill:none;stroke:${c};stroke-width:2.5"/>` }[s];
}
// dates : "JJ/MM/AAAA" (x = temps réel) ; series : [{nom, c, sh, lw, dash, pts[i] = {v, tip, sh?} ou null (trou)}] ; y depuis 0
// W : largeur en unités SVG ; sur téléphone, celle de l'écran, pour que l'image ne soit pas réduite (texte de 12 px, jamais sous 11)
function curveSvg(id, dates, series, unit, refLine, sum, W = Math.min(480, Math.max(280, innerWidth - 32))) {
  const rot = dates.length > 4, L = rot ? 62 : 44, B = rot ? 62 : 44, H = 206 + B, R = 34, T = 16;  // dates inclinées : marges à gauche et en bas pour ne pas les couper
  const t = dates.map(fday), t0 = Math.min(...t), t1 = Math.max(...t);
  const X = i => t1 === t0 ? (L + W - R) / 2 : L + (t[i] - t0) / (t1 - t0) * (W - L - R);
  const vmax = Math.max(0, refLine ?? 0, ...series.flatMap(s => s.pts.filter(Boolean).map(p => p.v))) || 1;
  const p10 = 10 ** Math.floor(Math.log10(vmax * 1.1)), top = Math.ceil(vmax * 1.1 / p10) * p10;
  const Y = v => H - B - v / top * (H - B - T), yb = H - B + 14;
  const grid = [0, 1, 2, 3, 4].map(k => { const v = top * k / 4, y = Y(v); return `<line x1="${L}" x2="${W - R}" y1="${y}" y2="${y}" style="stroke:var(--line)"/><text x="${L - 6}" y="${y + 4}" text-anchor="end" style="fill:var(--label-2)">${fnum(v)}</text>`; }).join("");
  const axes = `<line x1="${L}" x2="${L}" y1="${T}" y2="${H - B}" style="stroke:var(--label-3)"/><line x1="${L}" x2="${W - R}" y1="${H - B}" y2="${H - B}" style="stroke:var(--label-3)"/>` +
    `<text x="${L}" y="${T - 4}" style="fill:var(--label-2)">${esc(unit)}</text>`;
  const xl = dates.map((d, i) => `<text x="${X(i)}" y="${yb}" text-anchor="${rot ? "end" : "middle"}"${rot ? ` transform="rotate(-35 ${X(i)} ${yb})"` : ""} style="fill:var(--label-2)">${esc(d)}</text>`).join("");
  const ref = refLine == null ? "" : `<line x1="${L}" x2="${W - R}" y1="${Y(refLine)}" y2="${Y(refLine)}" style="stroke:var(--label-2);stroke-dasharray:4 3"/>` +
    `<text x="${W - R}" y="${Y(refLine) - 4}" text-anchor="end" style="fill:var(--label-2)">réf. ${fnum(refLine)}</text>`;
  const body = series.map(s => {
    let d = "", pen = false;
    s.pts.forEach((p, i) => { if (p) { d += `${pen ? "L" : "M"}${X(i)} ${Y(p.v)}`; pen = true; } else pen = false; });  // valeur absente : la courbe est coupée
    return (d ? `<path d="${d}" style="fill:none;stroke:${s.c};stroke-width:${s.lw}${s.dash ? ";stroke-dasharray:5 4" : ""}"/>` : "") +
      s.pts.map((p, i) => p ? `<g>${shp(p.sh || s.sh, X(i), Y(p.v), s.c)}<title>${esc(p.tip)}</title></g>` : "").join("");
  }).join("");
  return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-labelledby="${id}" style="width:100%;max-width:${W}px;height:auto;font-size:12px">` +
    `<title id="${id}">${esc(sum)}</title>${grid}${axes}${ref}${body}${xl}</svg>`;
}
function curveTable(dates, series, unit) {
  return `<details class="subsec"><summary>Tableau des valeurs (${esc(unit)})</summary><table aria-label="Valeurs des courbes (${esc(unit)})"><tr><th>Série</th>${dates.map(d => `<th>${esc(d)}</th>`).join("")}</tr>` +
    series.map(s => `<tr><th>${esc(s.nom)}</th>${s.pts.map(p => `<td>${p ? fnum(p.v) : "—"}</td>`).join("")}</tr>`).join("") + "</table></details>";
}
function renderCurves(a) {
  const box = $("fcurves");
  if (!fmap) return box.replaceChildren();
  const dates = fmap.dates_sorted, det = ((a && a.details) || []).filter(x => !x.provisoire), byD = Object.fromEntries(det.map(x => [x.date, x]));
  const ref = (det.find(x => x.reference) || {}).reference, rd = fmap.ref_date, tgt = ref && ref[0];
  // Cible PERCIST : une valeur par date ; référence (carré), nadir repéré = dernier nadir connu (losange)
  const pk = dates.map(d => d === rd ? ref && { v: ref[1], sh: "square", tip: `${d} : référence, ${ref[0]} ${fnum(ref[1])}` }
    : byD[d] && byD[d].cible && { v: byD[d].cible[1], tip: `${d} : ${byD[d].metrique} ${fnum(byD[d].cible[1])}` });
  const nd = [...det].reverse().find(x => x.nadir), ni = nd ? dates.indexOf(nd.nadir[0]) : -1;
  if (ni >= 0 && pk[ni]) pk[ni] = { ...pk[ni], sh: "diamond", tip: pk[ni].tip + " · nadir" };
  const u1 = "SULpeak / SULmax", c1 = [{ nom: "Cible PERCIST", c: "var(--label)", sh: "circle", lw: 2.5, pts: pk }];
  const p1 = pk.some(Boolean)
    ? curveSvg("fc1", dates, c1, u1, ref && ref[1], `Cible PERCIST, ${u1} : ` + pk.map((p, i) => `${dates[i]} ${p ? fnum(p.v) : "non mesurée"}`).join(", ") +
      (ref ? `, référence ${fnum(ref[1])}` : "") + (nd ? `, nadir ${nd.nadir[0]} ${fnum(nd.nadir[1])}` : "")) + curveTable(dates, c1, u1)
    : `<p class="hint">Pas encore de date suivie : la courbe PERCIST apparaît à partir de la première date suivie (avis de statut).</p>`;
  // Lésions suivies : mesure choisie ; exclues (excrétion, contact) selon l'avis, ou retirées de la carte
  const met = fcurveMet, u2 = met === "ct" ? "mm" : met === "suv" ? "SUV" : fmap.unit;
  const what = { sul: "SULpeak (repli SULmax)", suv: "SUVmax", ct: "diamètre CT, plus grand axe (petit axe pour un ganglion)" }[met];
  const val = (p, l) => !p ? null : met === "sul" ? (p.sul_peak ?? p.sul_max ?? null) : met === "suv" ? (p.suv_max ?? null) : (p.ct && !p.ct.why ? (l.ganglion ? p.ct.short_mm : p.ct.long_mm) : null);
  const exc = l => {
    if (l.status === "exclu") return "exclue de la carte";
    const s = det.flatMap(x => x.exclues || []).find(t => t.startsWith(l.name + " (")); if (s) return s.slice(l.name.length + 2, -1);
    return dates.some(d => valOf(d, l.id)?.flags?.includes("excrétion possible")) ? "excrétion possible" : null;  // sans avis (une seule date)
  };
  const all = fmap.lesions.map((l, i) => {
    const why = exc(l);
    const pa = met === "ct" && l.ganglion ? " (petit axe)" : "";
    return { id: String(l.id), g: CURVE_G[i % 5], nom: l.name + pa + (why ? ` (exclue : ${why})` : ""), c: why ? "var(--label-3)" : CURVE_C[i % 6], sh: CURVE_SH[i % 5],
      dash: !!why, lw: why ? 1.5 : l.name === tgt ? 3.5 : 1.5,
      pts: dates.map(d => { const v = val(valOf(d, l.id), l); return v == null ? null : { v, tip: `${l.name}${pa} · ${d} : ${fnum(v)} ${u2}` }; }) };
  });
  const vis = all.filter(s => !fcurveHidden.has(s.id));
  const leg = all.map(s => { const off = fcurveHidden.has(s.id); return `<button type="button" data-lid="${esc(s.id)}" aria-pressed="${!off}" class="${off ? "off" : ""}">` +
    `<span style="color:${s.c}" aria-hidden="true">${s.g}</span> ${esc(s.nom)}</button>`; }).join("");
  const p2 = vis.some(s => s.pts.some(Boolean))
    ? curveSvg("fc2", dates, vis, u2, null, `Lésions suivies, ${what} : ` + vis.map(s => `${s.nom} : ` +
      s.pts.map((p, i) => p ? `${dates[i]} ${fnum(p.v)}` : `${dates[i]} non mesurée`).join(", ")).join(" ; ")) + curveTable(dates, vis, u2)
    : `<p class="hint">${!all.length ? "Aucune lésion suivie." : !vis.length ? "Toutes les lésions sont masquées (légende)." : "Aucune valeur enregistrée pour cette mesure."}</p>`;
  box.innerHTML = `<div class="curve"><p class="hint"><b>Cible PERCIST</b> (${u1}, une valeur par date)</p>` +
    aide("courbe-cible", "Carré : référence ; losange : nadir repéré ; trait pointillé : valeur de référence.", "Lire la courbe") + `${p1}</div>` +
    `<div class="curve"><p class="hint"><b>Lésions suivies</b></p>` + aide("courbe-lesions", "Survol d'un point = valeur et date ; cliquez une lésion dans la légende pour la masquer. " +
    `Pointillé gris : lésion exclue du calcul PERCIST (excrétion, contact d'un organe physiologique). Un trou = non mesurée à cette date.`, "Lire la courbe") +
    `<label class="row"><span>Mesure</span><select id="fcmet">${[["sul", "SULpeak (repli SULmax)"], ["suv", "SUVmax"], ["ct", "Diamètre CT (mm)"]]
      .map(([v, t]) => `<option value="${v}"${v === met ? " selected" : ""}>${t}</option>`).join("")}</select></label>` +
    `<div class="lg">${leg}</div>${p2}</div>`;
}
$("fcurves").onclick = e => {
  const b = e.target.closest("button[data-lid]");
  if (!b) return;
  const id = b.dataset.lid;
  if (fcurveHidden.has(id)) fcurveHidden.delete(id); else fcurveHidden.add(id);
  renderCurves(lastAvis);
  $("fcurves").querySelector(`[data-lid="${CSS.escape(id)}"]`)?.focus();
};
$("fcurves").onchange = e => { if (e.target.id === "fcmet") { fcurveMet = e.target.value; renderCurves(lastAvis); $("fcmet").focus(); } };

// --- Vignettes par lésion : grille lésions × dates, chargée seulement panneau ouvert (images paresseuses) ---
async function renderThumbs() {
  const box = $("fthumbgrid");
  if (!fmap || !$("fthumbs").open) return box.replaceChildren();
  setBusy(box, true);
  if (!box.firstChild) box.innerHTML = `<p class="hint" role="status">Préparation des vignettes…</p>`;
  const t = await thumbsGet().finally(() => setBusy(box, false));
  if (t.error || !t.lesions.length) return box.innerHTML = `<p class="hint">${esc(t.error || "Aucune lésion retenue.")}</p>`;
  const view = $("fthumbco").checked ? "coronal" : "axial", vn = view === "axial" ? "axiale" : "coronale";
  const img = (l, d) => vignette(thumbSrc(l.id, d, view), `${l.name}, ${d} : coupe ${vn} TEP/CT centrée sur la lésion`,
    `Aller à ${l.name} sur la séance du ${d} (trois coupes)`, { l: l.id, d });
  box.innerHTML = aide("vignettes", `Coupe ${vn} au centre de la lésion mesurée à chaque date, fusion TEP sur CT, fenêtre SUV de l'image (0 → ${esc($("vmax").value)}, curseur « Fenêtre SUV max »), ` +
    `croix au centre ; un clic sur une vignette y amène les trois coupes (la séance de cette date est affichée si elle est dans la liste). « — » : séance pas encore ouverte avec le suivi appliqué, ni dans la liste des séances avec la séance de référence (vignettes gardées en mémoire, jusqu'à la fermeture de l'application).`) +
    `<div><table aria-label="Vignettes : lésions par date"><tr><th>Lésion</th>${t.dates.map(d => `<th>${esc(d)}</th>`).join("")}</tr>` +
    t.lesions.map(l => `<tr><th>${esc(l.name)}` +
      originTag(l.origine && `tr. ${l.origine[1]} · ${esc(l.origine[0])}`) +
      `<br><button type="button" class="evob" data-l="${esc(l.id)}" title="Évolution de ${esc(l.name)} à chaque date">Évolution</button></th>` + t.dates.map(d => (t.have[d] || []).includes(l.id) ? `<td>${img(l, d)}${revDone(revLes(l.id) || {}, d) ? `<br><small>${revDone(revLes(l.id), d)}</small>` : ""}</td>`
      : `<td title="${esc(d)} : appliquez le suivi à cette séance pour sa vignette">—</td>`).join("") + "</tr>").join("") + "</table></div>";
}
// Composant unique des vignettes de la page : un bouton (le clic, géré par le conteneur, lit data-*) autour de l'image ;
// l'image porte elle-même tranche, SUVmax et date (render.thumb_png)
function vignette(src, alt, title, data) {
  return `<button type="button" class="vignette" title="${esc(title)}" ${Object.entries(data).map(([k, v]) => `data-${k}="${esc(String(v))}"`).join(" ")}>` +
    `<img loading="lazy" decoding="async" src="${src}" alt="${esc(alt)}"></button>`;
}
// load/error ne remontent pas : écouteur en capture ; l'image arrivée (ou en échec) retire le placeholder
for (const ev of ["load", "error"]) document.addEventListener(ev, e => e.target.closest?.(".vignette")?.classList.add("ok"), true);
let thumbsT = null;  // dernière grille /thumbs (positions par date, séances de la liste) : clic sur une vignette, évolution d'une lésion
const thumbsGet = () => { const key = fkey; return getJson("/thumbs?key=" + key).then(t => (thumbsT = { ...t, key })); };
const thumbSrc = (id, d, view = "axial") => `/thumb?key=${fkey}&lesion=${encodeURIComponent(id)}&date=${encodeURIComponent(d)}&view=${view}&cmap=${$("cmap").value}&vmax=${$("vmax").value}`;
$("vmax").addEventListener("change", () => { if (fmap && $("fthumbs").open) renderThumbs(); });
$("fthumbgrid").onclick = e => {
  const ev = e.target.closest("button.evob");
  if (ev) return evoLesion(fmap.lesions.find(l => l.id === ev.dataset.l) || { id: ev.dataset.l, name: ev.dataset.l });
  const b = e.target.closest("button.vignette");
  if (b && thumbsT && $("thumbdlg").open) $("thumbdlg").close();
  if (b && thumbsT) goDate(b.dataset.d, thumbsT.pos?.[b.dataset.d]?.[b.dataset.l], thumbsT.srs?.[b.dataset.d]);
};
// Agrandir : la case coronale et la grille passent dans la grande fenêtre (mêmes gestionnaires), et reviennent à la fermeture
$("fthumbbig").onclick = () => { $("thumbslot").append($("fthumbcol"), $("fthumbgrid")); ux2Open("thumbdlg"); };
$("thumbdlg").addEventListener("close", () => { $("fthumbbig").before($("fthumbcol")); $("fthumbbig").parentElement.after($("fthumbgrid")); });
// Amène les trois coupes au point pos (voxel de la séance de la date d) : sur la séance affichée tout de suite ; sinon la séance
// de la liste à cette date devient la séance affichée (sans relecture si son volume est en mémoire), puis les coupes y vont.
async function goDate(d, pos, sid) {
  if (!pos) return;
  if (d !== examDate()) {
    if (!sid) return toast(`Séance du ${d} absente de la liste des séances : ajoutez son dossier (icône dossier) pour y aller.`);
    if (await srsShowA(sid) !== "ready") return;
  }
  gotoLesion({ peak: pos });
}
// ===== Évolution par lésion : la même lésion (ou le même point) à chaque date, images alignées sur le même point anatomique,
// fenêtre SUV commune ; un clic sur une image affiche la séance de cette date avec les coupes sur le point (goDate) =====
let evoItems = [], evoRedraw = null;  // evoRedraw : refait la fenêtre ouverte (changement de plan)
const EVO_PLANE = { axial: [0, "axiale", "tr."], coronal: [1, "coronale", "cor."], sagittal: [2, "sagittale", "sag."] };  // [axe, nom, abrégé]
$("evoplane").onchange = () => evoRedraw?.();
function evoShow(title, hint, items) {  // items : [{date, src ou null, sub, pos, sid}]
  const [axis, , abbr] = EVO_PLANE[$("evoplane").value];
  evoItems = items; $("evocurve").innerHTML = "";
  $("evoh").textContent = title; $("evohint").textContent = hint;
  $("evogrid").innerHTML = items.length ? items.map((it, i) => `<figure>` + (it.src
      ? vignette(it.src, `${title}, ${it.date}`, `Afficher la séance du ${it.date} avec les trois coupes sur ce point`, { i })
      : `<div class="evonone">${esc(it.none || "hors champ")}</div>`) + `<figcaption><b>${esc(it.date)}</b><br><small>${esc([it.src && it.pos ? `${abbr} ${it.pos[axis] + 1}` : "", it.sub].filter(Boolean).join(" · "))}</small></figcaption></figure>`).join("")
    : `<p class="hint">Aucune date à montrer.</p>`;
  ux2Open("evodlg");
}
// Ouvre tout de suite la fenêtre Évolution avec des vignettes en attente (le calcul des images peut durer) ; evoShow la remplit
function evoOpen(title) {
  $("evoh").textContent = title; $("evohint").textContent = "Chargement des images…"; $("evocurve").innerHTML = "";
  $("evogrid").innerHTML = '<figure><div class="evoskel"></div></figure>'.repeat(4);
  ux2Open("evodlg");
}
$("evogrid").onclick = e => {
  const b = e.target.closest("button[data-i]");
  if (!b) return;
  const it = evoItems[b.dataset.i];
  $("evodlg").close();
  goDate(it.date, it.pos, it.sid);
};
// point de la séance affichée (voxel de A) : relu dans chaque séance prête de la liste (/srs/evo, versions réduites)
async function evoPoint(peak, name) {
  evoRedraw = () => evoPoint(peak, name);
  const view = $("evoplane").value;
  evoOpen(`Évolution · ${name}`);
  busy("evo", "Évolution : préparation des images…");
  const r = await getJson(`/srs/evo?c=${peak.join(",")}&view=${view}&cmap=${$("cmap").value}&vmax=${$("vmax").value}`).catch(() => ({ error: OFFLINE }));
  busy("evo", "");
  if (r.error) return $("evodlg").close(), toast(r.error);
  const exam = examDate();
  evoShow(`Évolution · ${name}`, `Coupe ${EVO_PLANE[view][1]} au même point anatomique dans chaque séance de la liste (alignée sur la référence), fusion TEP sur CT, ` +
    `fenêtre SUV de l'image (0 → ${fnum(r.vmax)}, curseur « Fenêtre SUV max »), croix au centre ; versions réduites (affichage seulement, pas de mesure). Un clic sur une image y amène les trois coupes.` +
    (r.exact ? "" : " ⚠ Séance affichée absente de la liste : point pris tel quel sur la grille de la référence, alignement non garanti."),
    r.items.map(it => ({ date: it.date || "date inconnue", src: it.png && "data:image/png;base64," + it.png,
      sub: [it.displayed && "affichée", it.suv_max != null ? `SUVmax ≈ ${n2(it.suv_max)}` : null].filter(Boolean).join(" · "),
      pos: it.displayed || it.date === exam ? peak : it.pos, sid: it.can_show ? it.id : null })));
}
// lésion de la carte : ses vignettes de suivi, une par date (positions recalées par le suivi ou lues dans la liste)
async function evoLesion(l) {
  evoRedraw = () => evoLesion(l);
  const view = $("evoplane").value;
  evoOpen(`Évolution · ${l.name}`);
  busy("evo", `Évolution de ${l.name} : recherche de sa position sur chaque séance…`);
  const t = await thumbsGet().catch(() => ({ error: OFFLINE })).finally(() => busy("evo", ""));
  if (t.error) return $("evodlg").close(), fsay(t.error, true);
  if (!t.lesions.some(x => x.id === l.id)) return $("evodlg").close(), fsay(`${l.name} est exclue de la carte : validez-la (✓) pour suivre son évolution.`, true);
  evoShow(`Évolution · ${l.name}`, `Coupe ${EVO_PLANE[view][1]} centrée sur la lésion à chaque date (positions recalées par le suivi, ou lues dans la liste des séances), ` +
    `fusion TEP sur CT, fenêtre SUV de l'image (0 → ${$("vmax").value}), croix au centre. « pas d'image » : séance pas encore ouverte avec le suivi appliqué ni dans la liste. ` +
    `Un clic sur une image y amène les trois coupes.`,
    t.dates.map(d => { const v = valOf(d, l.id), have = (t.have[d] || []).includes(l.id);
      return { date: d, src: have ? thumbSrc(l.id, d, view) : null, none: "pas d'image", pos: t.pos?.[d]?.[l.id], sid: t.srs?.[d],
               sub: [v ? `SUVmax ${n2(v.suv_max)}` : null, v && v.ct && !v.ct.why ? (l.ganglion ? `petit axe ${n1(v.ct.short_mm)} mm` : `CT ${n1(v.ct.long_mm)} × ${n1(v.ct.short_mm)} mm`) : null, revDone(revLes(l.id) || {}, d)].filter(Boolean).join(" · ") }; }));
  // bascule « Ganglion » après evoShow (qui remet l'aide à zéro) : même op que le bouton du tableau de suivi
  const gb = el("button", "Ganglion");
  gb.type = "button"; gb.setAttribute("aria-pressed", !!l.ganglion); gb.setAttribute("aria-label", `Ganglion : ${l.name}`);
  gb.onclick = async () => { await editLesion(l, "ganglion"); if ($("evodlg").open) evoLesion(fmap && fmap.lesions.find(x => x.id === l.id) || l); };
  $("evohint").append(el("br"), gb, " ", el("span", l.ganglion ? (l.ganglion_auto ? "Ganglion détecté automatiquement, à confirmer : petit axe au CT suivi (courbe ci-dessous, tableau de suivi, rapport PDF)." : "Marquée ganglion : petit axe au CT suivi (courbe ci-dessous, tableau de suivi, rapport PDF).") : "Lésion non marquée ganglion : cliquez si c'en est un, son petit axe au CT sera suivi."));
  $("evocurve").innerHTML = [[v => v.sul_peak, `SULpeak (${fmap.unit || "SUL"})`], [v => v.vol_ml, "Volume (ml)"],
    [v => v.ct && !v.ct.why ? (l.ganglion ? v.ct.short_mm : v.ct.long_mm) : null, l.ganglion ? "Petit axe au CT (mm), ganglion" : "Diamètre CT, plus grand axe (mm)"]].map(([f, titre], n) => {
    const pts = t.dates.map(d => { const v = valOf(d, l.id), x = v ? f(v) : null; return x == null ? null : { v: x, tip: `${d} : ${fnum(x)}` }; });
    if (!pts.some(Boolean)) return "";
    const s = [{ nom: titre, c: "var(--label)", sh: "circle", lw: 2, pts }];
    return `<p class="hint"><b>${esc(titre)}</b></p>` + curveSvg("evoc" + n, t.dates, s, titre, null,
      `${l.name}, ${titre} : ` + pts.map((p, i) => `${t.dates[i]} ${p ? fnum(p.v) : "non mesuré"}`).join(", "), $("evocurve").clientWidth || 480);
  }).join("");
}
$("fthumbs").ontoggle = renderThumbs;
$("fthumbco").onchange = renderThumbs;

// --- Rapport de suivi (PDF) : le serveur le construit sans identité à partir de la carte et de l'avis ---
$("freport").onclick = async () => {
  if (!fkey) return;
  const err = await downloadPdf($("freport"), "Préparation du rapport…", "Préparation du rapport de suivi (PDF)…", "/followup.pdf",
    { key: fkey, cmap: $("cmap").value, vmax: +$("vmax").value, view: $("fthumbco").checked ? "coronal" : "axial" },
    `suivi-${stamp()}.pdf`, "Rapport de suivi impossible : " + RETRY);
  if (err) fsay(err, true);
  $("freport").disabled = !fmap;
};

