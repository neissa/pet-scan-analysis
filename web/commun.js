const $ = id => document.getElementById(id);
// icône du sprite Remix Icon (décorative : le nom accessible est sur le bouton, aria-label + title)
const ico = n => `<svg class="ri" aria-hidden="true" focusable="false"><use href="#ri-${n}"/></svg>`;
// Toast : busy = calcul en cours (reste affiché) ; sinon message qui disparaît seul (erreur, ou succès si opt.ok). Texte vide = masquer.
// opt.cancel : "load" | "compare" | "follow" = bouton « Annuler » (annulation coopérative côté serveur, /cancel)
let toastT = 0;
function toast(msg, busy = false, pct = null, opt = {}) {  // pct : avancement 0..1 renvoyé par le serveur (null = barre indéterminée)
  clearTimeout(toastT);
  const bar = $("toast").querySelector(".bar"), p = setBar(bar, busy ? pct : null);
  $("toast").hidden = !msg; $("toast").classList.toggle("err", !busy && !opt.ok);
  bar.hidden = !busy;
  if ($("toasttxt").textContent !== (msg || "")) { $("toasttxt").textContent = msg || ""; if (msg) say(msg, !busy && !opt.ok); }  // même étape : rien de neuf à annoncer
  $("toastpct").textContent = p == null ? "" : p + " %";
  const c = $("tcancel"), show = busy && !!opt.cancel;
  if (!show || c.dataset.what !== opt.cancel) { c.disabled = false; c.textContent = "Annuler"; }
  c.hidden = !show; c.dataset.what = show ? opt.cancel : "";
  if (msg && !busy) toastT = setTimeout(() => $("toast").hidden = true, 7000);
}
// Toast d'une opération d'arrière-plan (id : "mip", "organs", "nodes"), indépendant du toast principal ; msg vide = le retirer.
// pct 0..1 : barre déterminée, sinon indéterminée. Annoncé une seule fois (à l'apparition), pas à chaque pourcentage.
function bgToast(id, msg, pct = null) {
  let el = $("bg-" + id);
  if (!msg) { if (el) el.remove(); return; }
  if (!el) {
    el = document.createElement("div"); el.id = "bg-" + id; el.className = "bgi";
    el.innerHTML = '<span></span><div class="bar" role="progressbar" aria-label="Avancement"><i></i></div>';
    $("bgt").append(el); say(msg);
  }
  const p = setBar(el.querySelector(".bar"), pct);
  el.firstElementChild.textContent = p == null ? msg : `${msg} ${p} %`;
}
$("tcancel").onclick = async () => {
  const c = $("tcancel");
  c.disabled = true; c.textContent = "Annulation…";  // l'arrêt a lieu à la fin de l'étape en cours (lot de fichiers, lésion)
  await fetch("/cancel?what=" + c.dataset.what).catch(() => {});
};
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
function fsay(text, err = false) { $("fmsg").textContent = text; $("fmsg").classList.toggle("warn", err); say(text, err); }
// ===== ux2d : boîtes de dialogue de la page (confirmer, saisir un texte) =====
// Remplacent confirm()/prompt() natifs : dans la WebView Android sans WebChromeClient, ils renvoient false / null sans rien
// afficher, et chaque action gardée échouait en silence (« Définir comme référence »…). <dialog> modal natif : focus piégé,
// Échap = Annuler, Entrée valide (ou annule si le focus est sur Annuler, focus initial d'une action destructive), focus rendu.
let ux2dDlg = null;
function ux2dAsk(message, valeur, { titre = "Confirmer", ok = "OK", annuler = "Annuler", danger = false } = {}) {
  let d = ux2dDlg;
  if (!d) {
    d = ux2dDlg = document.createElement("dialog");
    d.className = "ux2d"; d.setAttribute("aria-labelledby", "ux2dh"); d.setAttribute("aria-describedby", "ux2dm");
    d.innerHTML = `<form method="dialog"><h2 id="ux2dh"></h2><p id="ux2dm"></p><input id="ux2di" type="text" autocomplete="off" aria-labelledby="ux2dm">` +
      `<div class="ux2db"><button type="button" id="ux2dc"></button><button type="submit" value="ok" id="ux2do"><span aria-hidden="true">⚠ </span><span></span></button></div></form>`;
    d.querySelector("#ux2dc").onclick = () => d.close("");
    d.addEventListener("keydown", e => e.stopPropagation());  // raccourcis clavier de la page muets pendant la question
    document.body.append(d);
  }
  if (d.open) d.close("");  // une seule question à la fois : la précédente est annulée
  const inp = d.querySelector("#ux2di"), okb = d.querySelector("#ux2do"), from = document.activeElement;
  d.querySelector("#ux2dh").textContent = titre; d.querySelector("#ux2dm").textContent = message;
  d.querySelector("#ux2dc").textContent = annuler; okb.lastChild.textContent = ok;
  okb.classList.toggle("danger", danger); okb.classList.toggle("primary", !danger);
  inp.hidden = valeur === null; inp.value = valeur ?? "";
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
// -> Promise<string|null> (null : annulé)
function ux2dPrompt(message, valeur = "", opts) { return ux2dAsk(message, String(valeur), opts); }
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const esc = s => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

// --- nombres à la française, dates, requêtes : un seul endroit ---
const fr = v => String(v).replace(".", ",");
const fx = (v, d) => fr(v.toFixed(d));
const n1 = v => v == null ? "—" : fx(v, 1);
const n2 = v => v == null ? "—" : fx(v, 2);
const examDate = () => (window.patientInfo || {})["Date de l'examen"];  // séance affichée, « JJ/MM/AAAA »
const stamp = (d = new Date()) => { const p = n => String(n).padStart(2, "0"); return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}`; };
const postJson = (path, obj) => fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(obj) });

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
// en-tête de colonne triable : columnheader avec aria-sort, le tri est un vrai bouton dedans
const sortTh = (k, sort, label, title, cls = "") => `<th data-k="${k}"${cls ? ` class="${cls}"` : ""} ` +
  `aria-sort="${k === sort.key ? (sort.dir > 0 ? "ascending" : "descending") : "none"}"><button type="button" class="sortb" title="${title}">${label}` +
  `${k === sort.key ? `<span aria-hidden="true">${sort.dir > 0 ? " ▲" : " ▼"}</span>` : ""}</button></th>`;
// Entrée ou Espace sur l'élément lui-même (pas sur ses cases et boutons, qui ont leur action native)
const onActivate = (el, fn) => el.onkeydown = e => { if ((e.key === "Enter" || e.key === " ") && e.target === el) { e.preventDefault(); fn(e); } };
// viseur à centre vide : anneau et 4 branches, deux traits (noir puis couleur) pour rester visible sur tout fond
function reticle(g, x, y, r, arm, color, outer, inner) {
  for (const [col, lw] of [["#000", outer], [color, inner]]) {
    g.strokeStyle = col; g.lineWidth = lw; g.beginPath();
    g.arc(x, y, r, 0, 7);
    for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) { g.moveTo(x + dx * r, y + dy * r); g.lineTo(x + dx * arm, y + dy * arm); }
    g.stroke();
  }
}
