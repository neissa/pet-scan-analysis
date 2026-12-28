const $ = id => document.getElementById(id);
// icône du sprite Remix Icon (décorative : le nom accessible est sur le bouton, aria-label + title)
const ico = n => `<svg class="ri" aria-hidden="true" focusable="false"><use href="#ri-${n}"/></svg>`;
// Toast : message court qui disparaît seul (erreur, ou succès si opt.ok) ; texte vide = masquer. Les calculs en cours vont dans busy().
let toastT = 0;
function toast(msg, opt = {}) {
  clearTimeout(toastT);
  $("toast").hidden = !msg; $("toast").classList.toggle("err", !opt.ok);
  if (!msg) return;
  $("toasttxt").textContent = msg; say(msg, !opt.ok);
  toastT = setTimeout(() => $("toast").hidden = true, 7000);
}
// ===== Widget de chargement : une seule file d'attente pour toutes les opérations en cours, dans l'ordre d'arrivée =====
// busy(id, msg, pct, cancel) met en file l'opération id (ou met à jour sa ligne) ; msg vide = terminée, ligne retirée.
// pct 0..1 : barre déterminée, sinon indéterminée. cancel ("load", "compare", "follow", "series", "cache", "ia") : bouton « Annuler »
// (annulation coopérative côté serveur, /cancel : l'arrêt a lieu à la fin de l'étape en cours). Chaque nouvelle étape est
// annoncée une fois (jamais chaque pourcentage) ; le compte en tête dit combien d'opérations attendent leur fin.
function busy(id, msg, pct = null, cancel = "") {
  const q = $("loadq");
  let it = [...q.children].find(e => e.dataset.id === id);
  if (!msg) { it?.remove(); return syncLoadq(); }
  if (!it) {
    it = el("div", null, "lq"); it.dataset.id = id;
    it.innerHTML = '<div class="lqh"><span></span><b aria-hidden="true"></b><button type="button" hidden>Annuler</button></div>' +
                   '<div class="bar" role="progressbar" aria-valuemin="0" aria-valuemax="100"><i></i></div>';
    const c = it.querySelector("button");
    c.onclick = async () => { c.disabled = true; c.textContent = "Annulation…"; await fetch("/cancel?what=" + c.dataset.what).catch(() => {}); };
    q.append(it);
  }
  const [txt, pc, c] = it.firstElementChild.children, bar = it.querySelector(".bar");
  if (txt.textContent !== msg) { txt.textContent = msg; bar.setAttribute("aria-label", msg); c.setAttribute("aria-label", "Annuler : " + msg); say(msg); }
  const p = setBar(bar, pct);
  pc.textContent = p == null ? "" : p + " %";
  if (c.dataset.what !== cancel) { c.dataset.what = cancel; c.disabled = false; c.textContent = "Annuler"; }
  c.hidden = !cancel;
  syncLoadq();
}
function syncLoadq() {
  const n = $("loadq").querySelectorAll(".lq").length;
  $("loadq").hidden = !n;
  $("loadqn").textContent = n > 1 ? `${n} opérations en cours` : "";
}
const sleep = ms => new Promise(r => setTimeout(r, ms));
// --- Annonces et messages d'erreur : une phrase, ce qui ne va pas puis que faire (jamais de trace technique ni de chemin) ---
function say(msg, err = false) {  // vidée puis remplie : un même message répété est relu
  const z = $(err ? "live-alert" : "live-polite");
  z.textContent = ""; setTimeout(() => z.textContent = msg, 50);
}
const OFFLINE = "Le serveur local ne répond pas : vérifiez que NETScan est lancé, puis rechargez la page.";
// requête impossible (serveur arrêté) non rattrapée ailleurs : un message plutôt qu'une page qui ne réagit plus
addEventListener("unhandledrejection", e => { if (e.reason instanceof TypeError && /fetch/i.test(e.reason.message)) toast(OFFLINE); });
// message d'une réponse en erreur (JSON du serveur), sinon `fallback`
const errOf = async (r, fallback) => (await r.json().catch(() => ({}))).error || fallback;
// message du suivi : texte visible sous les boutons, annoncé (erreur : assertive)
// texte d'état visible (id), annoncé ; err : en avertissement et annoncé en assertif
function sayIn(id, text, err = false) { $(id).textContent = text; $(id).classList.toggle("warn", err); say(text, err); }
const fsay = (text, err) => sayIn("fmsg", text, err);
// ===== ux2d : boîtes de dialogue de la page (confirmer, saisir un texte) =====
// Remplacent confirm()/prompt() natifs : dans la WebView Android sans WebChromeClient, ils renvoient false / null sans rien
// afficher, et chaque action gardée échouait en silence (« Définir comme référence »…). <dialog> modal natif : focus piégé,
// Échap = Annuler, Entrée valide (ou annule si le focus est sur Annuler, focus initial d'une action destructive), focus rendu.
let ux2dDlg = null;
function ux2dAsk(message, valeur, { titre = "Confirmer", ok = "OK", annuler = "Annuler", danger = false, long = false, extra = null } = {}) {
  let d = ux2dDlg;
  if (!d) {
    d = ux2dDlg = document.createElement("dialog");
    d.className = "ux2d"; d.setAttribute("aria-labelledby", "ux2dh"); d.setAttribute("aria-describedby", "ux2dm");
    d.innerHTML = `<form method="dialog"><h2 id="ux2dh"></h2><p id="ux2dm"></p><input id="ux2di" type="text" autocomplete="off" aria-labelledby="ux2dm">` +
      `<textarea id="ux2dt" rows="14" aria-labelledby="ux2dm"></textarea><div id="ux2dx"></div>` +
      `<div class="ux2db"><button type="button" id="ux2dc"></button><button type="submit" value="ok" id="ux2do"><span aria-hidden="true">⚠ </span><span></span></button></div></form>`;
    d.querySelector("#ux2dc").onclick = () => d.close("");
    // Échap ne jette pas un long texte modifié (le bouton Annuler le fait)
    d.addEventListener("cancel", e => { const t = d.querySelector("#ux2dt"); if (!t.hidden && t.value !== t.defaultValue) e.preventDefault(); });
    d.addEventListener("keydown", e => e.stopPropagation());  // raccourcis clavier de la page muets pendant la question
    document.body.append(d);
  }
  if (d.open) d.close("");  // une seule question à la fois : la précédente est annulée
  const [inp, autre] = (long ? ["#ux2dt", "#ux2di"] : ["#ux2di", "#ux2dt"]).map(s => d.querySelector(s)), okb = d.querySelector("#ux2do"), from = document.activeElement;
  d.querySelector("#ux2dh").textContent = titre; d.querySelector("#ux2dm").textContent = message;
  d.querySelector("#ux2dc").textContent = annuler; okb.lastChild.textContent = ok;
  okb.classList.toggle("danger", danger); okb.classList.toggle("primary", !danger);
  d.classList.toggle("long", long); autre.hidden = true;
  d.querySelector("#ux2dx").replaceChildren(...(extra ? [extra] : []));
  inp.hidden = valeur === null; inp.defaultValue = inp.value = valeur ?? "";
  d.returnValue = "";
  return new Promise(res => {
    d.addEventListener("close", () => {
      if (from && from.isConnected) from.focus();
      const yes = d.returnValue === "ok";
      res(valeur === null ? yes : yes ? inp.value : null);
    }, { once: true });
    d.showModal();
    (valeur !== null ? inp : danger ? d.querySelector("#ux2dc") : okb).focus();
  });
}
// -> Promise<boolean> ; danger : bouton rouge marqué ⚠, focus initial sur Annuler
function ux2dConfirm(message, opts) { return ux2dAsk(message, null, opts); }
// -> Promise<string|null> (null : annulé) ; long : texte de plusieurs lignes ; extra : élément ajouté sous la saisie
function ux2dPrompt(message, valeur = "", opts) { return ux2dAsk(message, String(valeur), opts); }
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const esc = s => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

// --- aide repliée derrière « ⓘ » : `cle` garde l'état ouvert quand la zone est redessinée (innerHTML) ---
const aideOuverts = new Set();
document.addEventListener("toggle", e => { const d = e.target;
  if (d.matches?.("details.aide[data-aide]")) d.open ? aideOuverts.add(d.dataset.aide) : aideOuverts.delete(d.dataset.aide); }, true);
const aide = (cle, html, titre = "Aide") => `<details class="aide" data-aide="${esc(cle)}"${aideOuverts.has(cle) ? " open" : ""}>` +
  `<summary><span aria-hidden="true">ⓘ</span> ${esc(titre)}</summary><p class="hint">${html}</p></details>`;

// --- nombres à la française, dates, requêtes : un seul endroit ---
const fr = v => String(v).replace(".", ",");
const fx = (v, d) => fr(v.toFixed(d));
const fxVol = v => v < 0.1 ? "< 0,1" : fx(v, 1);
// volume minimum (ml), même règle que relevance.vol_ok : un foyer net de l'expert sarcome reste affiché sous 0,1 ml ; un minimum relevé vaut pour tous
const volOk = (l, vmin) => l.mtv_ml >= vmin || (vmin <= 0.1 && !!l.pertinence_net);
const n1 = v => v == null ? "—" : fx(v, 1);
const n2 = v => v == null ? "—" : fx(v, 2);
const examDate = () => (window.patientInfo || {})["Date de l'examen"];  // séance affichée, « JJ/MM/AAAA »
const stamp = (d = new Date()) => { const p = n => String(n).padStart(2, "0"); return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}`; };
const getJson = url => fetch(url).then(r => r.json());
const postJson = (path, obj) => fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(obj) });
// réponse non JSON (403, 413, erreur serveur) : un message pour l'appelant plutôt qu'une promesse rejetée en silence
const RETRY = "réessayez ; si l'erreur persiste, rechargez la page.";
let llmN;  // dernière action du LLM déjà vue par la page (llmPoll)
let pageVue;  // séance affichée par cette page (`vue` de /info) : une décision prise sur une séance qui n'est plus celle du serveur est refusée
const llmPage = () => location.hash === "#llm";  // un LLM manipule cette page (seances.js) : ses actions sur la carte sont notées « pilote »
const post = (path, obj) => postJson(path, path.startsWith("/ref/") || path === "/work/save" ? { vue: pageVue, ...obj, ...(llmPage() && path.startsWith("/ref/") && { pilote: true }) } : obj)
  .then(r => r.json().catch(() => ({ error: `Réponse inattendue du serveur (code ${r.status}) : ${RETRY}` })));
// stockage du navigateur : jamais d'exception (stockage désactivé, WebView restreinte)
const lsGet = k => { try { return localStorage.getItem(k); } catch { return null; } };
const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch {} };
// aria-busy posé (calcul en cours) ou retiré
const setBusy = (e, on) => on ? e.setAttribute("aria-busy", "true") : e.removeAttribute("aria-busy");
const pl = (n, w) => `${n} ${w}${n > 1 ? "s" : ""}`;
const ko = n => fx(n / 1024, 1) + " ko";
const mo = b => b >= 2 ** 30 ? fx(b / 2 ** 30, 1) + " Go" : Math.round(b / 2 ** 20) + " Mo";
// date « JJ/MM/AAAA » du DICOM -> [jour, mois, année] (chaînes), ou null
const dmy = d => /^(\d\d)\/(\d\d)\/(\d{4})$/.exec(d || "")?.slice(1) || null;

// --- petits composants partagés ---
// barre de progression : p 0..1, ou autre chose = indéterminée (ARIA : sans valeur) ; renvoie le pourcentage ou null
function setBar(bar, p) {
  const known = typeof p === "number", pc = known ? Math.round(clamp(p, 0, 1) * 100) : null;
  bar.classList.toggle("indet", !known);
  bar.firstElementChild.style.width = known ? pc + "%" : "";
  if (known) { bar.setAttribute("aria-valuenow", pc); bar.setAttribute("aria-valuetext", pc + " %"); }
  else { bar.removeAttribute("aria-valuenow"); bar.removeAttribute("aria-valuetext"); }
  return pc;
}
function checkLabel(type, value, checked, text, name = "") {  // textContent : jamais d'HTML venu du DICOM ou d'un chemin
  const lab = document.createElement("label"), inp = document.createElement("input"), txt = document.createElement("span");
  lab.className = "check"; inp.type = type; inp.name = name; inp.value = value; inp.checked = checked; txt.textContent = text;
  lab.append(inp, " ", txt);
  return lab;
}
const option = (value, textContent) => Object.assign(document.createElement("option"), { value, textContent });
// élément avec texte (textContent : jamais interprété) et classe facultatifs
const el = (tag, txt, cls) => { const e = document.createElement(tag); if (txt != null) e.textContent = txt; if (cls) e.className = cls; return e; };
// tri d'un tableau : un 2e clic sur la même colonne inverse ; sinon croissant si up, décroissant sinon
const nextSort = (sort, k, up) => sort.key === k ? { key: k, dir: -sort.dir } : { key: k, dir: up ? 1 : -1 };
// glisser au pointeur depuis pointerdown e : move(ev) à chaque déplacement, end() au relâchement
function drag(target, e, move, end) {
  e.preventDefault(); target.setPointerCapture(e.pointerId);
  target.onpointermove = move;
  target.onpointerup = target.onpointercancel = () => { target.onpointermove = null; end?.(); };
}
// en-tête de colonne triable : columnheader avec aria-sort, le tri est un vrai bouton dedans
const sortTh = (k, sort, label, title, cls = "") => `<th data-k="${k}"${cls ? ` class="${cls}"` : ""} ` +
  `aria-sort="${k === sort.key ? (sort.dir > 0 ? "ascending" : "descending") : "none"}"><button type="button" class="sortb" title="${title}">${label}` +
  `${k === sort.key ? `<span aria-hidden="true">${sort.dir > 0 ? " ▲" : " ▼"}</span>` : ""}</button></th>`;
// Entrée ou Espace sur l'élément lui-même (pas sur ses cases et boutons, qui ont leur action native)
const onActivate = (el, fn) => el.onkeydown = e => { if ((e.key === "Enter" || e.key === " ") && e.target === el) { e.preventDefault(); fn(e); } };
// ===== Composants réutilisables =====
// Curseur (input range dans un label.row) : la valeur s'affiche dans le <b> du libellé et sert de texte lu par les lecteurs
// d'écran (aria-valuetext, avec l'unité qui suit le <b>) ; fmt(valeur) -> texte ; onInput(valeur) à chaque changement.
// inp.sync() : à appeler quand le code change la valeur (pas d'événement « input » dans ce cas).
function slider(inp, fmt = String, onInput = null) {
  const b = inp.closest("label")?.querySelector("b");
  inp.sync = () => {
    const t = String(fmt(+inp.value));
    if (b) b.textContent = t;
    inp.setAttribute("aria-valuetext", t + (b?.nextSibling?.textContent.trimEnd() || ""));
    inp.style.setProperty("--p", (inp.value - inp.min) / (inp.max - inp.min));  // part remplie (curseurs .pill)
  };
  inp.addEventListener("input", () => { inp.sync(); onInput?.(+inp.value); });
  inp.sync();
}
// Champ numérique <input type="number" data-stepper="le seuil"> entouré de boutons − (à gauche) et + (à droite) : un pas par
// appui, répétition en maintenant, sans clavier ; le nom complète les libellés (« Diminuer le seuil »).
function stepper(inp) {
  const box = el("span", null, "stepper"), what = inp.dataset.stepper;
  const btn = (d, txt, verb) => {
    const b = el("button", txt, "step"), go = () => {
      const st = +inp.step || 1, dec = (String(st).split(".")[1] || "").length;
      inp.value = Math.min(inp.max !== "" ? +inp.max : Infinity, Math.max(+inp.min || 0, +((parseFloat(inp.value) || 0) + d * st).toFixed(dec)));
      inp.dispatchEvent(new Event("input", { bubbles: true }));
    };
    b.type = "button"; b.dataset.d = d; b.title = `${verb} (maintenir : répéter)`; b.setAttribute("aria-label", `${verb} ${what}`);
    let t0 = 0, t1 = 0;
    const end = () => { clearTimeout(t0); clearInterval(t1); };
    b.onpointerdown = e => { e.preventDefault(); go(); end(); t0 = setTimeout(() => { t1 = setInterval(go, 90); }, 450); };
    b.onpointerup = b.onpointerleave = b.onpointercancel = end;
    b.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } };
    return b;
  };
  inp.replaceWith(box);
  box.append(btn(-1, "−", "Diminuer"), inp, btn(1, "+", "Augmenter"));
}
document.querySelectorAll("input[data-stepper]").forEach(stepper);
// En-têtes triables (sortTh) d'un tableau rendu : clic = onSort(clé), puis le focus revient sur l'en-tête (tableau reconstruit)
function wireSort(table, onSort) {
  for (const th of table.querySelectorAll("th[data-k]")) th.querySelector("button").onclick = () => {
    const k = th.dataset.k;
    onSort(k);
    table.querySelector(`th[data-k="${k}"] button`)?.focus();
  };
}
// viseur à centre vide : anneau et 4 branches, deux traits (noir puis couleur) pour rester visible sur tout fond
function reticle(g, x, y, r, arm, color, outer, inner) {
  for (const [col, lw] of [["#000", outer], [color, inner]]) {
    g.strokeStyle = col; g.lineWidth = lw; g.beginPath();
    g.arc(x, y, r, 0, 7);
    for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) { g.moveTo(x + dx * r, y + dy * r); g.lineTo(x + dx * arm, y + dy * arm); }
    g.stroke();
  }
}
