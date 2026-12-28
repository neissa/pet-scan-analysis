// --- Données enregistrées : inventaire sans identité (appli et navigateur), aperçu puis suppression confirmée ---
const lsKeys = () => { const k = []; try { for (let i = 0; i < localStorage.length; i++) k.push(localStorage.key(i)); } catch {} return k; };
const lsFav = () => lsKeys().filter(k => /^(fav|val):/.test(k));  // choix ✓ par dossier (et anciens favoris, effacés avec)
let dataSt = { d: null, refs: [] };  // dernier inventaire : description de chaque choix du menu de suppression
async function loadData() {
  const s = await loadSecu();
  for (const id of ["ddel", "dwhat", "xkey", "xdir", "xgo", "dcalc", "dcalcrebuild", "dia", "diacle", "diajournal"]) $(id).disabled = !s.ouvert;
  syncIa(s.ouvert ? await getJson("/settings").catch(() => ({})) : {});
  if (s.ouvert && s.verrou) { $("dcalc").disabled = true; $("dcalc").checked = false; }  // protection posée : cache non chiffré, donc inactif
  if (!s.ouvert) {
    $("dinv").innerHTML = "<li>Données verrouillées : saisissez la phrase secrète ci-dessous pour les voir.</li>";
    $("dwhat").replaceChildren(); $("xkey").replaceChildren(); $("dlist").textContent = $("dialist").textContent = ""; return;
  }
  const [d, refs] = await Promise.all([getJson("/data"), getJson("/refs")]);
  dataSt = { d, refs: refs.refs };
  $("xkey").innerHTML = refs.refs.map(r => `<option value="${r.key}">Patient ${r.key.slice(0, 8)} (réf. ${esc(r.ref_date)})</option>`).join("");
  $("xgo").disabled = !refs.refs.length;
  const favs = lsFav().length, prefs = lsKeys().length - favs;
  $("dinv").innerHTML = [
    `<b>Cartes de suivi</b> : ${pl(d.patients, "patient")} pseudonymisé${d.patients > 1 ? "s" : ""}, ${pl(d.lesions, "lésion")}, ${pl(d.dates, "date")}`,
    `<b>Fichiers de l'appli</b> : ${pl(d.fichiers.length, "fichier")}, ${ko(d.octets)}`,
    `<b>Cache de calculs</b> : ${pl(d.calc.fichiers, "fichier")}, ${ko(d.calc.octets)} (${d.calc.on ? "activé" : "désactivé"})`,
    `<b>Navigateur</b> : ${pl(favs, "liste")} de choix ✓, ${pl(prefs, "préférence")} d'affichage (thème, largeur et hauteur du panneau, panneau masqué, onglet actif, filtre des lésions)`]
    .map(t => `<li>${t}</li>`).join("");
  if (!s.verrou) $("dcalc").checked = d.calc.on;
  const keep = $("dwhat").value;
  $("dwhat").innerHTML = refs.refs.map(r => `<option value="patient:${r.key}">Carte de suivi · patient ${r.key.slice(0, 8)} (réf. ${esc(r.ref_date)})</option>`).join("") +
    `<option value="calc">Cache de calculs (organes, ganglions, MIP)</option><option value="ia_journal">Journal des envois du second avis IA</option>` +
    `<option value="ia_cle">Clé de l'API du second avis IA</option><option value="fav">Choix ✓ (navigateur)</option><option value="all">Tout effacer (appli et navigateur)</option>`;
  if ([...$("dwhat").options].some(o => o.value === keep)) $("dwhat").value = keep;
  dataPreview();
}
// Choix du menu : même présentation pour chacun, « ce que c'est », puis « sera supprimé » (fichiers de l'appli, entrées du navigateur)
function dataDesc(what, key) {
  const { refs } = dataSt, r = refs.find(x => x.key === key);
  return what === "patient" ? (r ? `Carte de suivi du patient ${key.slice(0, 8)} : ${r.n} lésion(s), ${r.dates.length} date(s), référence du ${r.ref_date}. Les comptes rendus de ce patient et leurs fichiers joints sont supprimés avec elle.` : "Carte de suivi.")
    : what === "calc" ? "Calculs gardés sur disque (organes, ganglions, MIP) des séances ouvertes dans cette session et du dossier de données de l'appli ; ils seront recalculés à la prochaine ouverture."
    : what === "fav" ? "Choix ✓ des points de fixation, gardés par le navigateur pour chaque dossier."
    : what === "ia_journal" ? "Journal des envois du second avis par IA : jour, hôte, modèle, tailles et chiffres envoyés (ni images ni clé)."
    : what === "ia_cle" ? "Clé de l'API du second avis par IA gardée par l'appli (la variable d'environnement PETSCAN_IA_KEY, elle, n'est pas touchée)."
    : "Toutes les cartes de suivi, réglages de l'appli, et tout ce que garde le navigateur (choix ✓, préférences d'affichage).";
}
async function dataPreview() {
  const [what, key] = $("dwhat").value.split(":");
  if (!what) { $("dlist").textContent = ""; return { what, key, lines: [] }; }
  const files = what === "fav" ? [] : await getJson(`/data/preview?what=${what}${key ? "&key=" + key : ""}`);
  const local = what === "fav" ? lsFav().length : what === "all" ? lsKeys().length : 0;
  const lines = files.map(f => `${f.nom} (${ko(f.octets)})`).concat(local ? [`navigateur : ${local} entrée(s)`] : []);
  const oct = files.reduce((a, f) => a + f.octets, 0);
  $("dlist").innerHTML = `<p>${esc(dataDesc(what, key))}</p><p><b>Sera supprimé</b> : ` +
    (lines.length ? `${files.length} fichier(s) de l'appli (${ko(oct)}), ${local} entrée(s) du navigateur.` : "rien (déjà vide).") + "</p>";
  $("ddel").disabled = !lines.length;
  return { what, key, lines };
}
$("dwhat").onchange = dataPreview;
$("ddel").onclick = async () => {
  const { what, key, lines } = await dataPreview();
  if (!lines.length || !await ux2dConfirm("Supprimer définitivement :\n" + lines.join("\n") + "\n\nCette suppression est irréversible.",
                                          { titre: "Supprimer les données", ok: "Supprimer", danger: true })) return;
  if (what !== "fav") {  // refus du serveur (verrou, erreur) : son message, rien d'effacé côté navigateur ni annoncé
    const r = await fetch(`/data/delete?what=${what}${key ? "&key=" + key : ""}&confirm=1`).then(rep => rep.json().catch(() => ({ error: "Réponse inattendue du serveur." })));
    if (r.error) { toast(r.error); await loadData(); return; }  // suppression peut-être partielle : inventaire relu
  }
  try { if (what === "fav") lsFav().forEach(k => localStorage.removeItem(k)); if (what === "all") localStorage.clear(); } catch {}
  say("Données supprimées.");
  applyTheme(); if (lesionList.length) renderLesions();
  await loadData(); if (shape) loadRefs();
};
// Cache de calculs : une seule case (Données), réglable avant l'ouverture d'un dossier
const CALC_BOXES = ["dcalc"];
function syncCalc(on, forced = false) {
  for (const id of CALC_BOXES) { $(id).checked = on; $(id).disabled = forced; $(id).title = forced ? "Désactivé au lancement (option --no-calc-cache)" : ""; }
}
for (const id of CALC_BOXES) $(id).onchange = async () => {
  const r = await getJson(`/settings?calc_cache=${$(id).checked ? 1 : 0}`).catch(() => ({}));
  syncCalc(!!r.calc_cache);  // sans réponse (données verrouillées) : décochée, le cache est alors inactif
  if (id === "dcalc") loadData();
};
// --- Second avis par IA (avis_ia.py) : éteint par défaut ; seule fonction de l'appli qui envoie quelque chose hors de cet appareil.
// La case dit exactement ce qui sort et vers quel hôte ; l'envoi lui-même se fait dans l'onglet Fixations ou l'onglet Suivi, après un aperçu (iaDemande, suivi.js) ---
const IA_CONSENT = "Activer le second avis par IA ?\n\nQuand vous cliquerez sur « Second avis IA » puis confirmerez l'aperçu, et seulement alors, " +
  "l'appli enverra par Internet à api.anthropic.com (API Claude d'Anthropic) :\n" +
  "• pour 8 fixations au plus par envoi (points affichés non suivis de l'onglet Fixations, ou nouvelles fixations du suivi) : des chiffres arrondis (SULpeak, SULmax, SUV moyen, volume, densité CT au pic, rapports au foie " +
  "et au sang), l'organe, les drapeaux, la classe, les critères (dont la région : os, sphère ORL, périnée, tube digestif) et la proposition de l'appli ;\n" +
  "• deux vignettes par fixation (TEP et CT, 8 cm autour du pic), sans texte incrusté.\n\n" +
  "Jamais : identité, date, dossier, nom ou note de lésion, position, machine, poids, activité. Les vignettes restent des images médicales : " +
  "elles quittent cet appareil et sont traitées et conservées par Anthropic selon les conditions du compte de votre clé. " +
  "L'avis reçu n'est ni une décision ni un avis médical.";
const iaSet = el("fieldset", null, "layers");
iaSet.innerHTML = `<legend>Second avis par IA</legend><label class="check"><input type="checkbox" id="dia" aria-describedby="diahint"> <span>Second avis par IA</span></label>` +
  `<p id="diahint" class="hint">Désactivé par défaut. Coché, un bouton « Second avis IA » apparaît dans l'onglet Fixations (points affichés non suivis) et près des nouvelles fixations du suivi : il montre d'abord ` +
  `ce qui serait envoyé, et rien ne part sans votre confirmation (ni au démarrage, ni à l'ouverture d'une séance).</p><p id="diakey" class="hint" role="status"></p>` +
  `<div class="btns"><button id="diacle" type="button">Enregistrer la clé de l'API…</button><button id="diajournal" type="button">Journal des envois</button></div>` +
  `<div id="dialist" class="hint"></div>`;
$("dcalcrebuild").parentElement.after(iaSet);
function syncIa(r) {  // r : réponse de /settings (jamais la clé, seulement sa présence) ; sans réponse : éteint
  $("dia").checked = iaOn = !!r.ia;
  $("diakey").textContent = r.cle_presente ? "Clé de l'API enregistrée (jamais affichée ni exportée)." : "Aucune clé de l'API : l'aperçu reste possible, pas l'envoi.";
  renderFixBar();
  if (lesionList.length) renderLesions();  // bouton et avis du tableau des fixations
}
getJson("/settings").then(syncIa).catch(() => {});  // au chargement : seulement le réglage local, aucun envoi
$("dia").onchange = async () => {
  const on = $("dia").checked;
  if (on && !await ux2dConfirm(IA_CONSENT, { titre: "Second avis par IA", ok: "Activer" })) { $("dia").checked = false; return; }
  syncIa(await getJson(`/settings?ia=${on ? 1 : 0}`).catch(() => ({})));
};
$("diacle").onclick = async () => {
  const c = await ux2dPrompt("Clé de l'API Claude (Anthropic). Elle est gardée dans le dossier de données de l'appli (chiffrée si le chiffrement est actif), " +
    "jamais renvoyée à la page ni exportée, et s'efface par « Supprimer… ». Si la variable d'environnement PETSCAN_IA_KEY existe, c'est elle qui sert.",
    "", { titre: "Clé de l'API du second avis", ok: "Enregistrer" });
  if (!c) return;
  const r = await post("/ia/cle", { cle: c.trim() });
  if (r.error) return toast(r.error);
  toast("Clé de l'API enregistrée.", { ok: true }); loadData();
};
$("diajournal").onclick = async () => {
  const j = await getJson("/ia/journal").catch(() => null);
  if (!Array.isArray(j)) return toast(j && j.error || OFFLINE);
  $("dialist").innerHTML = !j.length ? "<p>Aucun envoi.</p>" : `<p>${pl(j.length, "envoi")} (200 derniers gardés ; se vide par « Supprimer… », Journal des envois) :</p>` +
    j.slice().reverse().map((e, i) => `<p>${esc(e.le)} · ${esc(e.hote)} · ${esc(e.modele)} · ${pl(+e.fixations, "fixation")}, ${pl(+e.images, "vignette")}, ${ko(+e.octets)}</p>` +
      aide("ia-journal-" + i, esc(JSON.stringify(e.charge)), "Chiffres envoyés")).join("");
};
// Vider puis recalculer la séance affichée : organes, ganglions et MIP repartent de zéro (toasts d'arrière-plan)
$("dcalcrebuild").onclick = async () => {
  if (!shape || !await ux2dConfirm("Supprimer le cache de calculs des séances ouvertes, puis recalculer la séance affichée (organes, ganglions, MIP) ? Ce que TotalSegmentator a déjà calculé est gardé.",
                                   { titre: "Vider et recalculer", ok: "Vider et recalculer", danger: true })) return;
  await fetch("/data/calc");
  watchOrgans(); watchMips(); loadData();
};
// --- Suivi des caches (dialogue #cachedlg) : état par séance, recréer / supprimer par case, colonne, ligne ou tout ---
const CACHES = { volume: "Volume complet", pool: "Liste des séances", mip: "MIP", regles: "Organes (règles)", totalseg: "TotalSegmentator" };
const CACHE_ETAT = { ok: "à jour", perime: "périmé", present: "présent", absent: "absent" };
let cacheData = null, cacheWatching = false;
async function loadCaches() {
  $("cachemsg").textContent = "Lecture des caches…";
  const r = await getJson("/cache/status").catch(() => ({}));
  if (!r.seances) { $("cachemsg").textContent = r.error || OFFLINE; return; }
  cacheData = r;
  $("cachemsg").textContent = (r.seances.length ? `Total : ${mo(r.seances.reduce((a, s) => a + cacheBytes(s), 0))}.` :
    "Aucune séance dans la liste : ajoutez-en depuis « Séances ».") +
    (r.actif ? "" : " Cache désactivé : recréation impossible.") + (r.totalseg ? "" : " TotalSegmentator absent de cet appareil : un cache supprimé ne pourra pas y être recréé.");
  const run = !!r.job?.running;
  const acts = (id, g, quoi, bytes) => [["rebuild", "↻", "Recréer"], ["delete", "✕", "Supprimer"]].map(([a, sym, verbe]) =>
    `<button type="button" data-act="${a}" data-id="${id}" data-g="${g}" title="${verbe} : ${esc(quoi)}" aria-label="${verbe} : ${esc(quoi)}"` +
    `${run || (a === "rebuild" && (!r.actif || (g === "totalseg" && !r.totalseg))) || (a === "delete" && !bytes) ? " disabled" : ""}>${sym}</button>`).join("");
  const col = g => r.seances.reduce((a, s) => a + s.caches[g].octets, 0), all = r.seances.reduce((a, s) => a + cacheBytes(s), 0);
  $("cachetbl").innerHTML = !r.seances.length ? "" :
    `<tr><th>Séance</th>${Object.values(CACHES).map(n => `<th>${n}</th>`).join("")}<th>Toute la séance</th></tr>` +
    r.seances.map(s => { const d = s.date || "sans date"; return `<tr><th>${esc(d)}</th>` + Object.entries(CACHES).map(([g, n]) => {
      const c = s.caches[g];
      return `<td><span>${CACHE_ETAT[c.etat]}${c.octets ? " · " + mo(c.octets) : ""}</span>${acts(s.id, g, `${n}, séance ${d}`, c.octets)}</td>`;
    }).join("") + `<td><span>${mo(cacheBytes(s))}</span>${acts(s.id, "", `tous les caches, séance ${d}`, cacheBytes(s))}</td></tr>`; }).join("") +
    `<tr><th>Toutes les séances</th>${Object.entries(CACHES).map(([g, n]) => `<td><span>${mo(col(g))}</span>${acts("", g, `${n}, toutes les séances`, col(g))}</td>`).join("")}` +
    `<td><span>${mo(all)}</span>${acts("", "", "tous les caches, toutes les séances", all)}</td></tr>`;
  if (run) watchCacheJob();
}
const cacheBytes = s => Object.values(s.caches).reduce((a, c) => a + c.octets, 0);
async function watchCacheJob() {
  if (cacheWatching) return;
  cacheWatching = true;
  let job;
  do {
    job = (await getJson("/cache/status?job=1").catch(() => ({}))).job;
    if (job?.running) { busy("cachejob", "Caches : " + job.step, job.done / job.total, "cache"); await sleep(1500); }
  } while (job?.running);
  cacheWatching = false;
  busy("cachejob", "");
  $("cacheerr").replaceChildren(...(job?.errors || []).map(e => el("li", e))); $("cacheerr").hidden = !job?.errors.length;
  if (job) toast(job.errors.length ? "Caches recréés avec des erreurs : voir le suivi des caches." : "Recréation des caches terminée.", { ok: !job.errors.length });
  if (shape) { watchOrgans(); watchMips(); }
  if ($("cachedlg").open) loadCaches();
}
$("cacheopen").onclick = () => { ux2Open("cachedlg"); loadCaches(); };
$("cacherefresh").onclick = loadCaches;
$("cachetbl").onclick = async e => {
  const b = e.target.closest("button[data-act]");
  if (!b) return;
  const { act, id, g } = b.dataset, del = act === "delete", quoi = b.title.split(" : ")[1];
  const long = !del && (!g || g === "totalseg") && !id && cacheData.totalseg;
  if ((del || long) && !await ux2dConfirm(del ? `Supprimer ${quoi} ?` : `Recréer ${quoi} ? TotalSegmentator prend plusieurs minutes par séance dont la sortie brute n'est pas déjà gardée.`,
      { titre: del ? "Supprimer des caches" : "Recréer des caches", ok: del ? "Supprimer" : "Recréer", danger: del })) return;
  const r = await post(`/cache/${act}`, { groups: g ? [g] : Object.keys(CACHES), ids: id ? [id] : null });
  if (r.error) toast(r.error);
  else if (del) toast(`${pl(r.deleted, "fichier")} supprimé${r.deleted > 1 ? "s" : ""}.`, { ok: true });
  loadCaches();
};
$("datasec").ontoggle = () => { if ($("datasec").open) loadData(); };
// --- Protection des données : chiffrement (store.py). La phrase n'est envoyée qu'en corps POST, puis le champ est vidé. ---
async function loadSecu() {
  const s = await getJson("/secu");
  $("secu").hidden = !s.verrou;  // interface de chiffrement retirée : seulement pour une protection déjà posée (jamais bloqué)
  $("sunlock").hidden = s.ouvert;
  $("senable").hidden = true;
  $("sopenbox").hidden = !s.verrou || !s.ouvert;
  $("scrypt").disabled = !s.crypto; if (!s.crypto) $("scrypt").checked = false;
  $("scryptwhy").textContent = s.crypto ? "Clé dérivée de la phrase (scrypt), fichiers chiffrés et authentifiés (Fernet) ; sans cette case, verrou seul (fichiers en clair)."
    : "Chiffrement indisponible : bibliothèque « cryptography » absente (pip install -e .[chiffrement] ; absente aussi de l'appli Android). Verrou seul possible.";
  const fich = s.chiffre ? "fichiers chiffrés" : "fichiers en clair";
  $("sstate").textContent = !s.verrou ? "Aucune protection : fichiers en clair, panneau ouvert."
    : s.ouvert ? `Déverrouillé (${fich}) ; verrouillage après ${s.idle_min} min d'inactivité.` : `Verrouillé (${fich}) : saisissez la phrase secrète.`;
  return s;
}
async function secuPost(path, body) {
  const r = await post(path, body || {});
  $("smsg").textContent = r.error || "";
  await loadData(); if (shape) loadRefs();
  return r;
}
$("son").onclick = async () => {
  const a = $("snew").value;
  if (a !== $("snew2").value) { $("smsg").textContent = "Les deux phrases diffèrent : saisissez la même phrase dans les deux champs."; return; }
  const chiffre = $("scrypt").checked;
  if (!await ux2dConfirm(chiffre ? "Chiffrer le dossier de données (cartes de suivi, réglages) ?\n\nSi vous oubliez la phrase secrète, ces données seront " +
                         "définitivement perdues : aucune récupération n'est possible."
                       : "Verrouiller le panneau et les routes de données par une phrase secrète (fichiers laissés en clair) ?",
                         { titre: "Protéger les données", ok: chiffre ? "Chiffrer" : "Verrouiller" })) return;
  $("snew").value = $("snew2").value = "";
  await secuPost("/secu/enable", { phrase: a, chiffre, idle_min: +$("sidle").value });
};
$("sopen").onclick = () => { const p = $("sphrase").value; $("sphrase").value = ""; return secuPost("/secu/unlock", { phrase: p }); };
$("sphrase").onkeydown = e => { if (e.key === "Enter") $("sopen").click(); };
$("slock").onclick = () => secuPost("/secu/lock");
$("xgo").onclick = async () => {
  const r = await fetch(`/data/export?key=${encodeURIComponent($("xkey").value)}${$("xdir").checked ? "&dossier=1" : ""}`);
  if (!r.ok) { $("smsg").textContent = await errOf(r, "Export impossible : réessayez."); return; }
  try { await saveBlob(await r.blob(), "suivi-pseudonymise.json"); } catch (e) { $("smsg").textContent = e.message; }
};
$("soff").onclick = async () => await ux2dConfirm("Retirer la protection : plus de phrase secrète, et les fichiers chiffrés seront réécrits en clair sur le disque.",
                                                  { titre: "Retirer la protection", ok: "Retirer la protection", danger: true }) && secuPost("/secu/disable");

