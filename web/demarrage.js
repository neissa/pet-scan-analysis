// ===== Raccourcis clavier de lecture : jamais pendant la saisie (champ, liste), ni avec Ctrl / Alt / Cmd (navigateur, lecteur d'écran) =====
const typing = t => t.isContentEditable || t.tagName === "TEXTAREA" || t.tagName === "SELECT" ||
  t.tagName === "INPUT" && !/^(checkbox|radio|range|button|submit|reset)$/.test(t.type);
// Liste affichée par l'aide (touche ?) ; « / » et « + » restent du texte, le reste devient des touches
const KEYS = [
  ["Image", [["↑ / ↓", "Coupe suivante / précédente de la vue survolée ou cliquée (Maj : ×10 ; MIP : ±10°)"], ["Page↑ / Page↓", "10 coupes plus loin / plus près"],
             ["+ / −", "Zoom avant / arrière des trois coupes"], ["0", "Réinitialiser le zoom"],
             ["N", "Outil Naviguer"], ["R", "Outil Règle"], ["M", "Outil Mesure auto"], ["Échap", "Annuler la règle en cours"]]],
  ["Fenêtre SUV", [["1 / 2 / 3 / 4", "Préréglage corps entier, foie, cerveau, lésions"], ["< / >", "SUV max − / + 0,5"]]],
  ["Fixations", [["J / K", "Point suivant / précédent dans l'ordre du tableau (aussi ganglions et nouvelles fixations : dernier tableau utilisé)"],
               ["Entrée", "Sur une ligne du tableau : y amener les trois coupes"]]],
  ["Suivi", [["A", "Ajouter le point de fixation courant aux lésions suivies"], ["S / Maj+S", "Séance suivante / précédente"], ["V", "Valider la séance et appliquer le suivi"], ["O / P / X", "Revue des lésions : OK / replacer ici / absente"]]],
  ["Comparaison", [["B", "Alterner A / B sur la ligne du bas (contrôle du recalage)"]]],
  ["Souris", [["Molette", "Coupe suivante / précédente (Maj : ×10)"], ["Ctrl + Molette", "Zoom sous la souris"]]],
  ["Aide", [["?", "Afficher ces raccourcis"]]],
];
$("keylist").innerHTML = KEYS.map(([g, ks]) => `<h3>${g}</h3><table>` + ks.map(([k, d]) => `<tr><td>${k.split(" ").map(t => t === "/" || t === "+" ? ` ${t} ` :
  `<kbd>${esc(t)}</kbd>`).join("")}</td><td>${esc(d)}</td></tr>`).join("") + "</table>").join("");
// ux2 : touche ? (ou roue des réglages) = modale « Raccourcis clavier », aussi sur l'écran d'accueil
function ux2ShowKeys() { ux2Open("pane-raccourcis"); }
// vue visée par les flèches : celle sous la souris, sinon la dernière cliquée, sinon l'axiale
let kbView = "axial";
document.addEventListener("pointerdown", e => { const im = e.target.closest?.(".wrap img"); if (im) kbView = im.id.slice(4).split("-")[0]; });
function stepSlice(d) {  // comme la molette : MIP = angle de A par pas de 10°
  const v = lastMove?.v || kbView;
  if (sliders[v] && !sliders[v].disabled) stepSlider(v, d);
}
const setTool = t => { $("toolsel").value = t; $("toolsel").onchange(); announce("Outil " + $("toolsel").selectedOptions[0].textContent); };
const stepVmax = d => { $("vmax").value = clamp(+$("vmax").value + d, 1, 30); refresh(); };
document.addEventListener("keydown", e => {
  if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || typing(e.target) || document.querySelector("dialog[open]")) return;  // ux2 : rien derrière une modale ouverte
  if (e.key === "?") { e.preventDefault(); return ux2ShowKeys(); }
  if (!shape || document.body.classList.contains("noimg")) return;
  const t = e.target, k = e.key.length === 1 ? e.key.toLowerCase() : e.key, x10 = e.shiftKey ? 10 : 1;
  // flèches et pages : partout sauf sur les contrôles qui s'en servent (curseurs, boutons radio, onglets, poignée A | B, lignes de tableau)
  const free = !t.matches?.("input[type=range], input[type=radio], [role=tab], [role=slider], tr, .pane");  // .pane : son contenu défile
  const nav = free && { ArrowUp: () => stepSlice(x10), ArrowDown: () => stepSlice(-x10), PageUp: () => stepSlice(10), PageDown: () => stepSlice(-10) }[e.key];
  // chiffres par position (e.code) : mêmes touches en AZERTY (sans Maj) et en QWERTY
  const dig = { Digit0: "0", Numpad0: "0", Digit1: "corps", Numpad1: "corps", Digit2: "foie", Numpad2: "foie",
                Digit3: "cerveau", Numpad3: "cerveau", Digit4: "lesions", Numpad4: "lesions" }[e.code];
  const act = nav || {
    j: () => navStep(1), k: () => navStep(-1), b: () => flipToggle(),
    o: () => revAct("ok"), p: () => revAct("place"), x: () => revAct("absent"),
    a: () => addCurrent(), s: () => stepSession(e.shiftKey ? -1 : 1), v: () => $("tofollow").click(),
    n: () => setTool("nav"), r: () => setTool("ruler"), m: () => setTool("auto"),
    "+": () => setZoom(clamp(zoom.axial.z * 1.25, 1, 16)), "=": () => setZoom(clamp(zoom.axial.z * 1.25, 1, 16)),
    "-": () => setZoom(clamp(zoom.axial.z * 0.8, 1, 16)), "<": () => stepVmax(-0.5), ">": () => stepVmax(0.5),
  }[k] || (dig === "0" ? () => $("reset").click() : dig ? () => setPreset(dig) : null);
  if (!act) return;
  e.preventDefault(); act();
});

new ResizeObserver(layout).observe(document.querySelector("main"));  // fenêtre, panneau ou roue crantée : les images suivent la largeur
syncTool();
buildOffsets();
let tab0 = "image"; try { tab0 = localStorage.getItem("insptab") || tab0; } catch {}
selectTab(tab0);
renderSteps();
start();
