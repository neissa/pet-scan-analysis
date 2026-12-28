// ===== srs : liste de N séances (modale « Séances ») et vue « Évolution temporelle » (series.py, routes /srs/*) =====
// Liste suivie par /srs/status (toutes les 0,7 s tant que le serveur travaille) ; ni identité ni chemin : dates, états, alignements.
let srsSt = { sessions: [], rev: 0 }, srsTimer = 0, srsWasBusy = false, srsAutoA = false, workBusy = false;
const srsFmt = s => s.date || "date inconnue";
const srsSay = (t, err) => sayIn("srs-msg", t, err);
async function srsPost(path, body = {}) {  // -> réponse JSON ; erreur : phrase du serveur affichée et annoncée
  try {
    const j = await post(path, body);
    if (j.error) srsSay(j.error, true);
    return j;
  } catch { srsSay(OFFLINE, true); return { error: OFFLINE }; }
}
// action sur la liste : si le serveur l'accepte, message (texte ou fonction de la réponse) puis liste relue ; -> réponse
async function srsDo(path, body, msg) {
  const r = await srsPost(path, body);
  if (r.ok) { if (msg) srsSay(typeof msg === "function" ? msg(r) : msg); srsPoll(); }
  return r;
}
// Liste sans l'avancement : tant qu'elle ne change pas, la liste et la barre des séances ne sont pas reconstruites
// (un bouton remplacé entre l'appui et le relâchement ne reçoit plus son clic) ; seuls l'état et la progression sont mis à jour
let srsLast = "";
const srsCle = () => JSON.stringify(srsSt.sessions.map(({ progress, ...s }) => s));
const srsEtat = s => (SRS_STATE[s.status] || s.status) + (s.status === "loading" && s.progress != null ? ` ${Math.round(s.progress * 100)} %` : "") +
  (s.displayed ? " · affichée" : "") + (s.full ? " · volume complet en mémoire" : "");
async function srsPoll() {
  clearTimeout(srsTimer);
  try { srsSt = await getJson("/srs/status"); } catch { return; }
  const cle = srsCle(), change = cle !== srsLast;
  srsLast = cle;
  srsRender(change);
  if (change) renderSteps();  // l'étape « Séance ultérieure » dépend du nombre de séances prêtes ; la barre des séances suit la liste
  // rien d'affiché et une séance prête : le serveur ouvre la 1re (State._series_ready) ; la page suit ce chargement
  // (sauf pendant l'ouverture d'un travail : le serveur attend, la page affiche directement la séance A du travail)
  if (!shape && !srsAutoA && !workBusy && srsSt.sessions.some(s => s.status === "ready")) { srsAutoA = true; srsCloseOnA(true, watch()).finally(() => { srsAutoA = false; }); }
  if (srsSt.running) srsTimer = setTimeout(srsPoll, 700);
  else if (srsWasBusy) srsSay(`${srsSt.sessions.filter(s => s.status === "ready").length} séance(s) prête(s) sur ${srsSt.sessions.length}.`);
  srsWasBusy = srsSt.running;
}
// La modale se referme d'elle-même à la seule transition « pas de A → A affichée » lancée pendant qu'elle était ouverte (jamais
// pendant un choix de sous-dossiers) ; la lecture des autres séances reste visible dans le widget de chargement « series » (srsRender)
async function srsCloseOnA(noA, done) {
  const dlg = $("ux2-sessions"), was = noA && dlg.open, st = await done;
  if (was && st === "ready" && shape && dlg.open && $("srs-multibox").hidden) dlg.close();
  return st;
}
// État d'alignement d'une séance, en une phrase (corrélation, décalage du centre, rotation retenue)
function srsAlignText(s) {
  const a = s.align || {}, mm = (a.shift_mm || []).map(fr).join(" ; ");
  if (s.status !== "ready") return "";
  return { ref: "Référence de l'alignement.", pending: "Alignement en attente…", cancelled: "Alignement annulé : « Réessayer » le relance.",
           error: "Alignement impossible : affichée sans décalage.", unaligned: "Non alignée (pas de CT)." }[a.status] ||
    `Alignée · corrélation du squelette ${n2(a.score)} · décalage (z ; y ; x) ${mm} mm` +
    (a.rigid?.applied ? ` · rotation ${a.rigid.angles.map(fr).join(" ; ")}°` : "") + ".";
}
const SRS_STATE = { pending: "En attente", loading: "Lecture", ready: "Prête", error: "Erreur", cancelled: "Annulée" };
// Options (date, « référence ») reconstruites seulement si la liste change (un menu ouvert ne se ferme pas, le choix en cours
// reste) ; val : valeur posée à la reconstruction (A : la séance affichée)
function srsOpts(sel, list, val) {
  const sig = list.map(s => s.id + srsFmt(s) + s.ref + s.displayed).join("|"), keep = sel.value;
  if (sel.dataset.sig === sig) return;
  sel.dataset.sig = sig;
  sel.replaceChildren(...list.map(s => option(s.id, srsFmt(s))));
  if (!list.length) sel.append(option("", "Aucune séance prête"));
  const v = [val, keep].find(x => list.some(s => s.id === x));
  if (v) sel.value = v;
  sel.disabled = !list.length;
}
function srsRender(change = true) {  // change faux : seule la progression bouge, la liste n'est pas reconstruite
  const list = $("srs-list"), act = document.activeElement, keep = list.contains(act) && act.dataset.k;  // focus gardé d'un rendu à l'autre
  const L = srsSt.sessions;
  if (!change) L.forEach((s, i) => {
    const li = list.children[i];
    li.querySelector(".srs-etat").textContent = srsEtat(s);
    const p = li.querySelector("progress");
    if (p && s.progress != null) p.value = s.progress;
  });
  else list.replaceChildren(...L.map(s => {
    const li = el("li"), head = el("div", null, "srs-head"), d = srsFmt(s);
    head.append(el("b", d), el("span", srsEtat(s), "srs-etat"));
    if (s.name) head.append(el("span", s.name));
    li.append(head);
    if (s.status === "loading") { const p = el("progress"); p.max = 1; if (s.progress != null) p.value = s.progress; p.setAttribute("aria-label", `Lecture de la séance du ${d}`); li.append(p); }
    if (s.status === "error") li.append(el("p", s.message, "warn"));
    if (s.status === "ready") li.append(el("p", srsAlignText(s), "hint"));
    for (const w of s.warnings || []) li.append(el("p", "⚠ " + w, "warn"));
    const acts = el("div", null, "srs-acts");
    const btn = (k, txt, label, dis = false) => { const b = el("button", txt); b.type = "button"; b.dataset.act = k; b.dataset.id = s.id; b.dataset.k = s.id + ":" + k;
      b.setAttribute("aria-label", `${label} la séance du ${d}`); b.disabled = dis; acts.append(b); };
    btn("show", s.displayed ? "Affichée" : "Afficher", "Afficher", s.status !== "ready" || !s.can_show || s.displayed);
    if (s.status === "error" || s.status === "cancelled" || ["cancelled", "error"].includes(s.align?.status)) btn("retry", "Réessayer", "Réessayer");
    if (s.date) btn("cr", "Compte rendu…", "Saisir ou lire le compte rendu du radiologue de");
    if (s.cache) btn("clean", `Vider le cache (${mo(s.cache)})`, "Vider le cache de");
    btn("rm", "Retirer", "Retirer");
    li.append(acts);
    return li;
  }));
  if (keep) list.querySelector(`[data-k="${keep}"]`)?.focus();
  const ready = L.filter(s => s.status === "ready").length, t = srsSt.task;
  $("srs-cancel").hidden = !srsSt.running;
  $("srs-reset").disabled = !L.length;
  // A et B : séances prêtes du pool (A : avec dossier, pour mesurer sur le volume natif ; B : toute autre que A)
  const R = L.filter(s => s.status === "ready"), A = R.find(s => s.displayed);
  srsOpts($("srs-a"), R.filter(s => s.can_show), A && A.id);
  srsOpts($("srs-b"), R.filter(s => !s.displayed));
  $("open").disabled = !$("srs-a").value || $("srs-a").value === (A && A.id);
  $("cload").disabled = !$("srs-b").value || !shape;
  // barre globale : par séance, lecture (0→1) puis alignement (0 ou 1) ; visible tant que le serveur travaille, la modale reste ouverte
  const part = s => (["error", "cancelled"].includes(s.status) ? 2 : (s.status === "ready" ? 1 : s.status === "loading" ? s.progress || 0 : 0) + (s.status === "ready" && s.align && s.align.status !== "pending" ? 1 : 0));
  $("srs-bar").hidden = !srsSt.running || !L.length;
  if (L.length) $("srs-bar").value = L.reduce((a, s) => a + part(s), 0) / (2 * L.length);
  // référence d'alignement : « Automatique » (la plus ancienne parmi les plus nombreuses à partager la même grille) ou une séance prête
  const rsel = $("srs-ref"), rdy = R.filter(s => s.align || s.ref), auto = L.find(s => s.ref_default);
  const rsig = rdy.map(s => s.id + srsFmt(s)).join("|") + "|" + (auto && srsFmt(auto)) + "|" + srsSt.ref_auto + "|" + srsSt.ref;
  $("srs-refrow").hidden = R.length < 2;
  if (rsel.dataset.sig !== rsig) {
    rsel.dataset.sig = rsig;
    rsel.replaceChildren(option("", "Automatique" + (auto ? ` (${srsFmt(auto)})` : "")), ...R.map(s => option(s.id, srsFmt(s))));
    rsel.value = srsSt.ref_auto ? "" : srsSt.ref;
  }
  busy("series", srsSt.running && L.length ? (t ? t.step : "Lecture des séances…") : "", t ? t.progress : null, "series");  // aussi hors de la modale
  if (srsSt.running && t) $("srs-msg").textContent = t.step + (t.progress != null ? ` ${Math.round(t.progress * 100)} %` : "");
  else if (!L.length) $("srs-msg").textContent = "Aucune séance dans la liste : ajoutez les dossiers DICOM du patient, dans n'importe quel ordre (triés par date d'examen).";
}
async function srsAddOne(folder, root) {  // -> {id} ou {error} ; root : déjà un dossier de séance (pas de recherche dans le dossier parent)
  return post("/srs/add", { folder, root }).catch(() => ({ error: OFFLINE }));
}
// Un dossier qui contient des sous-dossiers de fichiers est proposé en liste à cocher (une séance par sous-dossier) ;
// sinon c'est une séance et elle est ajoutée directement. direct : toujours une séance.
async function srsAddFolder(direct = false) {
  if (pickWait) {  // dossier choisi pour un travail (workDir), pas une séance à ajouter : le pont Android rappelle toujours srsAddFolder
    const ok = pickWait, v = $("sfolder").value.trim();
    pickWait = null; $("sfolder").value = "";
    return ok(v || null);
  }
  const f = $("sfolder").value.trim();
  if (!f) return srsSay("Choisissez un dossier (clic dans le champ) ou saisissez son chemin, puis « Ajouter des séances ».", true);
  let r = {};
  if (!direct) {
    // travail enregistré dans ce dossier : cherché et proposé d'abord, avant de parcourir les séances (un dossier inconnu répond une erreur, redite par /subdirs)
    const w = await post("/work/load", { folder: f }).catch(() => ({}));
    const file = await workPick(w.travaux || [], "Ce dossier contient le travail enregistré");
    if (file) { $("sfolder").value = ""; return workOpen({ folder: f, file }); }
    // un gros disque peut demander plusieurs secondes (en-têtes DICOM de chaque sous-dossier)
    const m = "Recherche des séances dans le dossier…";
    busy("subdirs", m); srsSay(m); $("srs-add").disabled = true;
    r = await getJson("/subdirs?folder=" + encodeURIComponent(f)).catch(() => ({ error: OFFLINE }))
      .finally(() => { busy("subdirs", ""); $("srs-add").disabled = false; });
    if (r.error) return srsSay(r.error, true);
  }
  if (!direct && !r.error && r.dirs.length && !r.single) {  // single : tep + ct du même examen = une séance
    // un examen = un patient + une date : le TEP et son CT rangés dans deux sous-dossiers ne font qu'une ligne (le dossier du TEP est ajouté)
    const nom = g => (g.date ? `${g.date.slice(6)}/${g.date.slice(4, 6)}/${g.date.slice(0, 4)}` : "Date inconnue") + " · " +
      (g.modalites.map(m => ({ PT: "TEP" }[m] || m)).join(" + ") || "?") + " · " + g.path.split(/[\\/]/).pop() + (g.separe ?" (CT dans un autre sous-dossier : lu seulement s'il est sous celui du TEP)" : "");
    const items = [{ name: "Ce dossier entier (une seule séance)", path: r.folder, on: r.own }, ...r.groupes.map(g => ({ ...g, name: nom(g), on: !r.own }))];
    $("srs-multilist").replaceChildren(...items.map(it => checkLabel("checkbox", it.path, it.on, it.name + (it.n ? ` · ${it.n} fichiers` : ""))));
    $("srs-multiall").hidden = r.groupes.length < 2;
    $("srs-multibox").hidden = false;
    return srsSay(`${r.groupes.length} examen(s) trouvé(s) (TEP et CT regroupés par patient et par date) : décochez ceux à ignorer, puis « Ajouter la sélection ».`);
  }
  const a = await srsPost("/srs/add", { folder: f, root: !!r.single });  // single : f contient tep + ct, c'est la séance
  if (a.id) { $("sfolder").value = ""; srsSay("Séance ajoutée : lecture en arrière-plan."); srsPoll(); }
}
$("srs-add").onclick = () => {
  if ((browseOk || window.PetScanAndroid) && !$("sfolder").value.trim()) return $("sfolder").click();
  if (!$("sfolder").value.trim()) $("sfolder").value = defDir;  // ni sélecteur natif ni chemin saisi : le dossier des examens du serveur
  srsAddFolder();
};
$("sfolder").onkeydown = e => { if (e.key === "Enter") srsAddFolder(); };
$("srs-multino").onclick = () => { $("srs-multibox").hidden = true; };
$("srs-multiall").onclick = () => {  // tous les examens ; « Ce dossier entier » (la 1re case) en serait un doublon
  $("srs-multilist").querySelectorAll("input").forEach((c, i) => { c.checked = i > 0; });
};
$("srs-multigo").onclick = async () => {
  const paths = [...$("srs-multilist").querySelectorAll("input")].filter(c => c.checked).map(c => c.value);  // chacun déjà un dossier de séance
  if (!paths.length) return srsSay("Cochez au moins un dossier.", true);
  $("srs-multigo").disabled = true;
  let ok = 0, errs = [];
  for (const [i, folder] of paths.entries()) {  // un par un : la lecture est séquentielle côté serveur de toute façon
    busy("srsadd", `Ajout des séances (${i + 1}/${paths.length})…`, i / paths.length);
    const r = await srsAddOne(folder, true);
    r.id ? ok++ : errs.push(r.error);
  }
  busy("srsadd", "");
  $("srs-multigo").disabled = false; $("srs-multibox").hidden = true; $("sfolder").value = "";
  srsSay(`${ok} séance(s) ajoutée(s), lecture en arrière-plan.` + (errs.length ? ` ${errs.length} refusée(s) : ${[...new Set(errs)].join(" ")}` : ""), !!errs.length);
  srsPoll();
};
$("srs-cancel").onclick = async () => { await fetch("/cancel?what=series").catch(() => {}); srsSay("Annulation… (à la fin de l'étape en cours)"); };
$("srs-reset").onclick = async () => {
  if (!await ux2dConfirm("Retirer toutes les séances de la liste ? Les dossiers DICOM ne sont pas touchés ; les alignements calculés sont oubliés.",
                         { titre: "Tout retirer", ok: "Tout retirer", danger: true })) return;
  await srsDo("/srs/reset", {}, "Liste vidée.");
};
// Compte rendu du radiologue d'une séance (texte et un fichier joint) ; enregistrement refusé : la boîte se rouvre, saisie gardée
const CR_MAX = 20 * 2 ** 20;  // comme viewer.CR_MAX
async function srsCr(id, d) {
  if (llmPage()) {  // LLM : lecture seule, identité masquée par le serveur
    const c = await getJson("/pilote/cr?id=" + id).catch(() => ({ error: OFFLINE }));
    if (c.error) return toast(c.error);
    return ux2dConfirm((c.texte || "Aucun texte saisi pour cette séance.") + (c.fichier_joint ? "\n\nUn fichier est joint : il porte l'identité, il n'est pas montré ici. Demandez son texte à l'utilisateur." : ""),
      { titre: `Compte rendu du ${d} (lecture seule, identité masquée)`, ok: "Fermer", annuler: "Retour" });
  }
  let r = await srsPost("/srs/cr", { id }), texte = r.texte, retire = false;
  let msg = "Collez ou saisissez le texte, ou joignez le fichier. Tout reste sur cet appareil ; videz le texte pour le supprimer.";
  const box = el("div", null, "cr-joint"), joint = el("div"), lab = el("label", r.fichier ? "Remplacer le fichier joint" : "Joindre un fichier"), inp = el("input");
  const ouvrir = el("button", `Ouvrir « ${r.fichier} »`), oter = el("button", "Retirer le fichier");
  const dit = t => { $("ux2dm").textContent = t; say(t, true); };
  inp.type = "file"; inp.accept = ".pdf,.jpg,.jpeg,.png,.docx";
  lab.append(" (PDF, JPEG, PNG ou Word, 20 Mo au plus)", inp);
  ouvrir.type = oter.type = "button"; joint.hidden = !r.fichier;
  ouvrir.onclick = async () => {
    try {
      const f = await postJson("/srs/cr", { id, ouvrir: true });
      if (!f.ok) return dit(await errOf(f, "Fichier joint illisible : réessayez."));
      await saveBlob(await f.blob(), r.fichier);
    } catch (e) { dit(e instanceof TypeError ? OFFLINE : e.message); }
  };
  oter.onclick = () => { retire = true; joint.hidden = true; inp.focus(); say("Le fichier sera retiré à l'enregistrement."); };
  joint.append(ouvrir, oter); box.append(joint, lab);
  while (texte != null) {
    texte = await ux2dPrompt(msg, texte, { titre: `Compte rendu du ${d}`, ok: "Enregistrer", long: true, extra: box });
    if (texte == null) return;
    const f = inp.files[0], body = { id, texte };
    if (f && f.size > CR_MAX) { msg = `Non enregistré : « ${f.name} » dépasse 20 Mo.`; continue; }
    try { if (f) body.fichier = { nom: f.name, data: await base64(f) }; else if (retire) body.fichier = null; }
    catch { msg = `Non enregistré : « ${f.name} » est illisible, choisissez-le de nouveau.`; continue; }
    const e = await srsPost("/srs/cr", body);
    if (e.ok) return srsSay(`Compte rendu du ${d} ${e.texte || e.fichier ? "enregistré" : "vide : rien n'est gardé"}${e.fichier ? `, fichier joint : ${e.fichier}` : ""}.`);
    msg = `Non enregistré : ${e.error}`;
  }
}
$("srs-list").onclick = async e => {
  const b = e.target.closest("button[data-act]");
  if (!b) return;
  const s = srsSt.sessions.find(x => x.id === b.dataset.id), d = s ? srsFmt(s) : "";
  if (b.dataset.act === "rm") {
    if (!await ux2dConfirm(`Retirer la séance du ${d} de la liste ? Le dossier DICOM n'est pas touché.`, { titre: "Retirer la séance", ok: "Retirer", danger: true })) return;
    await srsDo("/srs/remove", { id: b.dataset.id }, `Séance du ${d} retirée.`);
  } else if (b.dataset.act === "retry") {
    await srsDo("/srs/retry", { id: b.dataset.id });
  } else if (b.dataset.act === "clean") {
    if (!await ux2dConfirm(`Vider le cache disque de la séance du ${d} (${mo(s.cache)}) ? Calculs et volume complet seront refaits à la prochaine ouverture ; le dossier DICOM n'est pas touché.`,
                           { titre: "Vider le cache", ok: "Vider", danger: true })) return;
    await srsDo("/srs/clean", { id: b.dataset.id }, r => `Cache de la séance du ${d} vidé (${pl(r.deleted, "fichier")}).`);
  } else if (b.dataset.act === "cr") srsCr(b.dataset.id, d);
  else if (b.dataset.act === "show") srsShowA(b.dataset.id);
};
$("srs-ref").onchange = async () => {  // l'alignement des autres séances repart sur la nouvelle référence (suivi par le polling)
  await srsDo("/srs/ref", { id: $("srs-ref").value || null }, "Référence de l'alignement changée : réalignement en cours.");
};
$("srs-a").onchange = () => srsRender();  // « Afficher » s'active pour une autre séance que A
// ===== Travail enregistré dans un fichier : le serveur y met les dossiers, la page ses réglages =====
const wsay = (t, err) => sayIn("wmsg", t, err);
const W_FIELDS = ["thrmode", "thr", "volmin", "cmap", "vmax", "alpha", "mixmode", "pct", "tol"];
const workPage = () => ({ champs: Object.fromEntries(W_FIELDS.map(id => [id, $(id).value])), pet: $("lpet").checked, ct: ctChosen(),
  split, coupes: SLICES.map(cur), zoom: SLICES.map(v => zoom[v]), off, mesures: ms, val: valMap(), filtre: lesFilter });
const workFields = p => { for (const id of W_FIELDS) { $(id).value = p.champs[id]; $(id).sync?.(); } };
async function workApply(p) {
  if (p.ct !== curCt) {
    const b = document.querySelector(`input[name=ctl][value="${CSS.escape(p.ct)}"]`);
    if (b) { b.checked = true; await $("ctlayers").onchange(); }
  }
  $("lpet").checked = p.pet; syncMode();
  workFields(p);
  $("alpha2").value = p.champs.alpha; $("alpha2").sync();
  for (const s of ["A", "B"]) p.off[s].forEach((v, k) => { off[s][k] = v; $(`o${s}${k}`).value = v; $(`o${s}${k}`).sync(); });
  SLICES.forEach((v, k) => { sliders[v].value = p.coupes[k]; zoom[v] = p.zoom[k]; });
  syncZoom(zoom.axial.z);
  ms.splice(0, ms.length, ...p.mesures); showRes();
  lsSet(valKey(), JSON.stringify(p.val));
  setLesFilter(p.filtre); syncLesFilter();
  setSplit(p.split); syncMix(); refresh(); drawAll(); lesions();
}
// Sans boîte de fichier native (mobile, PC sans tkinter) : le travail est un fichier du dossier que l'on choisit.
let pickWait = null;  // choix de dossier Android en attente (rendu par srsAddFolder, oublié au prochain clic dans le champ dossier)
async function workDir(msg) {  // -> chemin du dossier, ou null (annulé)
  if (!window.PetScanAndroid) return ((await ux2dPrompt(msg + " Saisissez son chemin.", "", { titre: "Travail enregistré" })) || "").trim() || null;
  if (!await ux2dConfirm(msg, { titre: "Travail enregistré", ok: "Choisir le dossier" })) return null;
  return new Promise(ok => { pickWait = ok; PetScanAndroid.pick("sfolder"); });
}
// un travail parmi les fichiers .netscan d'un dossier, demandé un par un -> nom du fichier, ou null
async function workPick(files, msg) {
  for (const [i, f] of files.entries())
    if (await ux2dConfirm(`${msg} « ${f.replace(/\.netscan$/, "")} »${files.length > 1 ? ` (${i + 1}/${files.length})` : ""}. L'ouvrir ? La liste des séances et les réglages en cours seront remplacés.`,
                          { titre: "Travail enregistré", ok: "Ouvrir le travail", annuler: i + 1 < files.length ? "Un autre" : "Annuler" })) return f;
  return null;
}
$("wsave").onclick = async () => {
  if (!shape) return wsay("Rien à enregistrer : affichez d'abord une séance.", true);
  let body = { page: workPage() };
  if (!browseOk) {
    const folder = await workDir("Le travail s'enregistre dans le dossier qui contient les séances.");
    const name = folder && await ux2dPrompt("Nom du travail :", "travail", { titre: "Enregistrer le travail", ok: "Enregistrer" });
    if (!name) return;
    body = { ...body, folder, name: name.trim() };
  } else wsay("Choisissez le fichier dans la fenêtre qui s'ouvre…");
  $("wsave").disabled = true;
  let r = await post("/work/save", body).catch(() => ({ error: OFFLINE }));
  if (r.exists && await ux2dConfirm(`Le travail « ${body.name} » existe déjà dans ce dossier. Le remplacer ?`, { titre: "Enregistrer le travail", ok: "Remplacer", danger: true }))
    r = await post("/work/save", { ...body, replace: true }).catch(() => ({ error: OFFLINE }));
  $("wsave").disabled = false;
  if (r.error) return wsay(r.error, true);
  wsay(r.cancelled || r.exists ? "" : r.avertissement || `Travail « ${r.name} » enregistré.`, !!r.avertissement);  // écrit, mais incomplet
  if (r.name && !browseOk && !r.avertissement) toast(`Travail « ${r.name} » enregistré dans le dossier choisi.`, { ok: true });
};
// attend que la séance id de la liste soit lue et qu'aucun chargement de A ne soit en cours
async function workWait(id) {
  for (;;) {
    await srsPoll();
    const s = srsSt.sessions.find(x => x.id === id);
    if (!s || s.status === "error" || s.status === "cancelled") throw new Error("Une séance du travail n'a pas pu être lue (voir la liste des séances).");
    if (s.status === "ready" && !srsAutoA && (await getJson("/status")).status !== "loading") return;
    await sleep(700);
  }
}
async function workSuivi() {  // suivi des lésions du travail, rangé sous le pseudonyme local du patient ; jamais d'écrasement sans accord
  let r = await post("/work/suivi", {});
  if (r.conflict && await ux2dConfirm("Un suivi des lésions de ce patient existe déjà sur cet appareil et diffère de celui du travail. Le remplacer par celui du travail ?",
                                      { titre: "Suivi des lésions", ok: "Remplacer", danger: true })) r = await post("/work/suivi", { replace: true });
  if (r.error) toast(r.error);
  await loadRefs();
}
$("wload").onclick = async () => {
  if (!browseOk) {
    const folder = await workDir("Un travail s'ouvre depuis le dossier qui contient son fichier .netscan et ses séances.");
    if (!folder) return;
    const l = await post("/work/load", { folder }).catch(() => ({ error: OFFLINE }));
    if (l.error || !l.travaux.length) return wsay(l.error || "Aucun travail enregistré (.netscan) dans ce dossier.", true);
    const file = await workPick(l.travaux, "Travail trouvé :");
    return file && workOpen({ folder, file });
  }
  if (srsSt.sessions.length && !await ux2dConfirm("La liste des séances et les réglages en cours seront remplacés par ceux du travail.",
                                                  { titre: "Ouvrir un travail", ok: "Choisir le fichier" })) return;
  await workOpen({});
};
async function workOpen(body) {  // {} : fichier choisi dans la boîte native ; {folder, file} : travail trouvé dans un dossier ajouté
  $("wload").disabled = true; wsay(""); busy("work", "Ouverture du travail…");
  workBusy = true;
  try {
    const r = await post("/work/load", body);
    if (r.error) throw new Error(r.error);
    if (r.cancelled) return;
    await workWait(r.a);
    workFields(r.page);  // seuil et réglages posés avant l'affichage : la détection ne part pas une 1re fois avec ceux par défaut
    if (await srsShowA(r.a) !== "ready") throw new Error("La séance affichée n'a pas pu être chargée.");
    if (r.b) {
      await workWait(r.b);
      const c = await srsPost("/srs/compare", { id: r.b });
      if (c.error) throw new Error(c.error);
      await watchCompare();
    }
    if (r.suivi) await workSuivi();
    await workApply(r.page);
    // suivi d'office : celui de l'ouverture de la séance a pu passer avant que la carte du travail soit rangée, ou être effacé par sa relecture
    autoFollow(orgOk);
    $("ux2-sessions").close();
    toast(`Travail « ${r.name} » rechargé.`, { ok: true });
  } catch (e) { const t = e instanceof TypeError ? OFFLINE : e.message; wsay(t, true); toast(t); }
  finally { workBusy = false; $("wload").disabled = false; busy("work", ""); }
}
$("ux2-sessbtn").addEventListener("click", srsPoll);
$("eopen").addEventListener("click", srsPoll);
// ===== Pilotage par un LLM (pilote.py) : la page suit la séance qu'il affiche, relit la carte qu'il modifie et va au point demandé =====
const LLM_DIT = { afficher: "séance affichée", ajouter: "séance ajoutée à la liste", enregistrer: "travail enregistré", aller: "point montré", suivi: "suivi appliqué et enregistré",
  suivre: "lésion ajoutée au suivi", rattacher: "point rattaché à une lésion", ecarter: "fixation écartée", revoir: "fixation à revoir", annuler: "décision annulée",
  exclu: "lésion exclue", valide: "lésion revalidée" };
let llmBusy = false, llmPerte = "";  // llmPerte : mesures de la page effacées par le dernier changement de séance venu d'ailleurs, redites avec l'action du LLM
// page occupée ou en cours de décision (dialogue) : on attend ; d'ici là le serveur refuse une décision prise sur l'ancienne séance (pageVue)
const llmAttend = () => document.hidden || watching || workBusy || fixBusy || valBusy || followRun || rev2 || $("tofollow").dataset.busy ||
  document.querySelector('dialog[open], .lq[data-id="applyall"]');
async function llmPoll() {
  if (llmBusy || pageVue === undefined || llmAttend()) return;
  llmBusy = true;
  try {
    const r = await getJson("/pilote").catch(() => null);
    if (!r || r.vue === undefined || llmAttend()) return;
    if (r.vue !== pageVue || r.chargement) {  // la suite au prochain passage, sur la nouvelle séance
      const avant = pageVue, vide = !shape, perdu = ms.map(m => m.text);
      await (r.chargement ? watch() : start());  // start : watch() ne reconstruit rien si le dernier chargement a échoué ou été annulé
      if (pageVue === avant || vide) return;
      llmPerte = perdu.length ? ` Mesures de l'ancienne séance effacées de la page : ${perdu.join(" ; ")}.` : "";
      return toast("Séance changée hors de cette page (LLM ou autre fenêtre) : zoom, décalages et coupes remis à zéro." + llmPerte, { ok: !llmPerte });
    }
    if (r.n === llmN) return void (llmPerte = "");
    const vu = llmN; llmN = r.n;
    srsPoll();
    toast(`Action du LLM : ${LLM_DIT[r.action] || "terminée"}.${llmPerte}`, { ok: !llmPerte });
    llmPerte = "";
    if (r.suivi > vu || r.carte > vu) { refSeen = {}; await loadRefs(); loadData(); autoFollow(orgOk); }  // suivi refait : positions et nouvelles fixations d'avant l'action périmées
    if (r.aller > vu && r.vue_point === pageVue) gotoLesion({ peak: r.point });
  } finally { llmBusy = false; }
}
setInterval(llmPoll, 2000);
document.addEventListener("visibilitychange", llmPoll);
// ===== Mode guidé (#llm) : un LLM manipule la page elle-même ; encadré #llm (état en texte, aller à un point, marche à suivre) =====
// Gestes que le serveur ne peut pas attribuer (hors /ref/*, où il refuse lui-même ce qui revient au lecteur)
const LLM_RESERVE = "#gotodata, #datasec :is(button, input, select), #srs-reset, #srs-list :is([data-act=rm], [data-act=clean]), #wload, #restart, #cachedlg td button, #pdfanon, #iatbl, #ianew, .iaun";
document.addEventListener("click", e => {
  if (!llmPage() || !e.target.closest?.(LLM_RESERVE)) return;
  e.preventDefault(); e.stopImmediatePropagation();
  toast("Réservé au lecteur : demandez-le à l'utilisateur (Réglages, « Un LLM manipule cette page » à décocher).");
}, true);
const llmVox = () => SLICES.map((v, k) => cur(v) - off.A[k]);  // coupes courantes, en voxels de la séance affichée
function llmEtat() {
  if (!llmPage()) return;
  const q = [...document.querySelectorAll(".lq .lqh span")].map(e => e.textContent), d = document.querySelector("dialog[open] h2")?.textContent;
  if (!q.length && shape && orgOk !== orgToken) q.push("segmentation des organes");
  if (!q.length && (followRun || watching || valBusy || fixBusy || $("tofollow").dataset.busy)) q.push("calcul en cours");  // avant ou entre deux barres de progression
  const reste = fmap ? poolSorted().map(s => s.date).filter(x => !fmap.dates[x]) : [];  // pas #fnext : la validation des séances, au lecteur, y reste demandée
  const suite = flocked ? "Demandez à l'utilisateur de déverrouiller les données." : !fmap ? "Étape suivante : « Suivre » sur des points de l'onglet Fixations."
    : reste.length ? `Étape suivante : « Appliquer le suivi » sur les séances sans mesures (${reste.join(", ")}).` : "Toutes les séances sont mesurées : lisez l'onglet Suivi, puis laissez le lecteur vérifier et valider.";
  const t = (q.length ? `Occupé, attendez : ${q.join(" ; ")}. ` : "Prêt. ") + (d ? `Fenêtre ouverte : ${d}. ` : "") + (!shape ? "Aucune séance affichée." :
    `Séance affichée : ${examDate() || "sans date"} (${poolSorted().length} dans la liste). Point courant : ${llmVox().join(", ")} ; dimensions ${shape.join(", ")}. ` +
    `Fixations : ${lesionList.length}. Lésions suivies : ${fmap ? `${fmap.lesions.length}, mesures enregistrées aux dates ${fmap.dates_sorted.join(", ")}` : flocked ? "données verrouillées" : "aucune"}. ${suite}`);
  if ($("llmetat").textContent !== t) $("llmetat").textContent = t;
}
function llmSync() {
  const on = llmPage();
  $("llm").hidden = !on; $("llminvite").hidden = on; $("llmon").checked = on;
  for (const id of ["petsel", "fcancer", "fmethod"]) $(id).disabled = on;  // réglages du lecteur
  if (shape) loadPatient();  // identité retirée de la page, ou remise
  llmEtat();
}
$("llmon").onchange = () => { location.hash = $("llmon").checked ? "llm" : ""; };
$("llmgo").onsubmit = e => {
  e.preventDefault();
  const p = ($("llmpt").value.match(/-?\d+/g) || []).map(Number);
  if (!shape || p.length !== 3 || p.some((c, k) => c < 0 || c >= shape[k])) return toast(shape ? `Point attendu : z, y, x, entiers de 0 à ${shape.map(n => n - 1).join(", ")}.` : "Aucune séance affichée.");
  gotoLesion({ peak: p }); llmEtat();
};
addEventListener("hashchange", llmSync);
document.addEventListener("click", () => setTimeout(llmEtat));  // jamais « Prêt » resté affiché juste après un clic
setInterval(llmEtat, 500);
