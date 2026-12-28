// --- Accessibilité : coupe annoncée (polie, une fois la molette au repos) quand elle change hors de son curseur ; mouvement réduit ---
const reduceMotion = matchMedia("(prefers-reduced-motion: reduce)");
let cutT = 0;
function sayCut(v) {
  clearTimeout(cutT);
  cutT = setTimeout(() => say(v === "mip" ? `MIP ${cur(v)} degrés` : `Coupe ${VNAME[v]} ${cur(v) + 1} sur ${+sliders[v].max + 1}`), 700);
}
const views = [["axial", 0], ["coronal", 1], ["sagittal", 2], ["mip", null]];
const SLICES = ["axial", "coronal", "sagittal"];
const ROWCOL = { axial: [1, 2], coronal: [0, 2], sagittal: [0, 1], mip: [0, 2] };  // axes (ligne, colonne) de [z, y, x]
const sliders = {}, zoom = {};  // un curseur et un zoom par vue, partagés par toutes les lignes (A, B, mix)
// cmpMode : séance de la dernière ligne cliquée (a | b | swipe | diff), reprise par le PDF
let cmpMode = "a", mipsReady = false, cmpReady = false, split = 0.5;  // split : position de la séparation A | B (0..1)
// Lignes : « a » (séance A), « b » (séance B recalée), « m » (mix A | B ou différence A − B) ; id d'image : vue, vue-b, vue-m
const ROWS = ["a", "b", "m"];
const key = (v, r) => r === "a" ? v : `${v}-${r}`;
// « f » : calque B de la ligne du bas en mode « Alterner A / B » (la ligne du bas montre alors A, B par-dessus en fondu)
const rows = () => cmpReady ? (mixMode() === "flip" ? [...ROWS, "f"] : ROWS) : ["a"];
const mixMode = () => $("mixmode").value;
const rowCmp = r => r === "a" ? "a" : r === "b" || r === "f" ? "b" : mixMode() === "flip" ? "a" : mixMode();
// Décalage manuel de chaque séance (voxels, [z, y, x]) : valeur affichée = déplacement visuel de l'image vers les indices croissants
// (+z vers la tête, +y vers l'arrière, +x vers la gauche du patient). Le serveur reçoit l'opposé : out[i] = vol[i + d].
const off = { A: [0, 0, 0], B: [0, 0, 0] };
const offParam = s => off[s].map(v => -v).join(",");
let rev = 0;  // révision des données : change l'URL des images quand le CT change (même URL = le navigateur ne recharge pas)
const ms = [];  // mesures : {v, i, kind: "ruler"|"auto", source, items, text, X, Y (auto : point cliqué, fractions de l'image entière)}
let shape, spacing, pending = null;  // pending : 1er point de la règle {v, i, a, cur}
let lastTouch = 0;                  // dernier événement tactile (les souris synthétisées juste après sont ignorées)
let lastMove = null;                 // dernière position souris {v, r, x, y} pour la loupe

const cur = v => sliders[v] ? +sliders[v].value : 0;
const curFor = (v, r) => v === "mip" && r !== "a" ? 0 : cur(v);  // MIP de B et du mix : toujours de face
const tool = () => $("toolsel").value;
const mmSize = v => { const [r, c] = ROWCOL[v]; return [shape[c] * spacing[c], shape[r] * spacing[r]]; };  // [largeur, hauteur] mm
const mmDist = (v, a, b) => { const [W, H] = mmSize(v); return Math.hypot((b[0] - a[0]) * W, (b[1] - a[1]) * H); };
// fractions de l'image affichée (zoomée) <-> fractions de l'image entière
const toFull = (v, fx, fy) => [zoom[v].x0 + fx / zoom[v].z, zoom[v].y0 + fy / zoom[v].z];
const toView = (v, X, Y) => [(X - zoom[v].x0) * zoom[v].z, (Y - zoom[v].y0) * zoom[v].z];
// une ligne par mesure, avec « × » pour la supprimer ; `extra` : consigne en cours (ex. règle)
const showRes = extra => $("res").replaceChildren(...ms.map(m => {
  const row = el("div", m.text, "mrow"), x = el("button", "×", "x");
  x.title = "Supprimer cette mesure"; x.setAttribute("aria-label", x.title);
  x.onclick = () => { ms.splice(ms.indexOf(m), 1); showRes(); drawAll(); };
  row.append(x);
  return row;
}), ...(extra ? [el("div", extra)] : []));
const drawAll = () => views.forEach(([v]) => draw(v));
// Clic (X, Y fractions de l'image entière) -> positionne les coupes des autres vues.
// Coronal/sagittal/MIP ont la tête en haut : z = 1 - Y.
function pick(view, X, Y) {
  const [nz, ny, nx] = shape;
  const set = (v, n, f) => sliders[v].value = Math.min(n - 1, Math.floor(f * n));
  if (view === "axial") { set("sagittal", nx, X); set("coronal", ny, Y); }
  else if (view === "sagittal") { set("coronal", ny, X); set("axial", nz, 1 - Y); }
  else { set("sagittal", nx, X); set("axial", nz, 1 - Y); }  // coronal ou mip
  if (autoCenter) ux2AutoZoom(true);  // centré sur ce point dès le premier clic (zoom ≈ 80 mm s'il n'y en avait pas)
  refresh();
  if (autoCenter && cmpReady) autoAlign(true);  // B réalignée sur A autour du point cliqué
  if (lesionList.length) renderLesions();  // la colonne Dist. repart du nouveau point
  else if (nodeList.length) renderNodes();  // (renderLesions le fait sinon)
}

// Voxel (z, y, x) -> point [X, Y] d'une vue, en fractions de l'image entière (coronal, sagittal, MIP : tête en haut)
function voxFrac(v, z, y, x) {
  const [nz, ny, nx] = shape;
  return v === "axial" ? [(x + .5) / nx, (y + .5) / ny] : v === "sagittal" ? [(y + .5) / ny, 1 - (z + .5) / nz] : [(x + .5) / nx, 1 - (z + .5) / nz];
}
// Point du curseur croisé (coupes courantes) sur une vue
const crossCenter = v => voxFrac(v, cur("axial"), cur("coronal"), cur("sagittal"));
// Autocentrage : les vues zoomées suivent le curseur croisé (après un clic, un curseur de coupe ou la molette)
let autoCenter = false;
const recenter = () => { for (const [v] of views) if (zoom[v].z > 1) zoom[v] = centered(v, zoom[v].z); };
const centered = (v, z) => { const [cx, cy] = crossCenter(v), w = 1 / z; return { z, x0: clamp(cx - w / 2, 0, 1 - w), y0: clamp(cy - w / 2, 0, 1 - w) }; };
// Curseurs verticaux de zoom (un par ligne, synchronisés) : reflètent le dernier zoom appliqué
const syncZoom = z => { $("zr").value = z; $("zr").sync(); };  // pastille Zoom de la barre d'outils
// un seul zoom pour les trois coupes, centré sur le curseur croisé
function zoomAll(z) { for (const v of SLICES) zoom[v] = centered(v, z); syncZoom(z); }
function setZoom(z) { zoomAll(z); SLICES.forEach(refreshView); }

// fmt "jpg" : défilement (léger, mis en cache en masse) ; "png" : image au repos, sans perte
function imgUrl(v, r = "a", i = curFor(v, r), fmt = "jpg") {
  const z = zoom[v];
  return `/img?fmt=${fmt}&view=${v}&i=${i}&vmax=${$("vmax").value}&cmap=${$("cmap").value}` +
    `&mode=${$("mode").value}&alpha=${$("alpha").value}&z=${z.z}&x0=${z.x0}&y0=${z.y0}&organs=${$("orgs").checked ? 1 : 0}&r=${rev}&cmp=${rowCmp(r)}&split=${split}&oa=${offParam("A")}&ob=${offParam("B")}`;
}

// Une seule requête d'image en vol par image, la dernière demande gagne : en faisant glisser un curseur, le serveur
// ne calcule pas toutes les coupes intermédiaires (elles seraient abandonnées de toute façon).
const imgBusy = {}, dirty = {}, busyT = {}, pfT = {}, pngT = {}, isPng = {};
function settled(v, r) {
  const k = key(v, r);
  clearTimeout(busyT[k]); imgBusy[k] = false;
  if (dirty[k]) { dirty[k] = false; loadImg(v, r); }
  else { clearTimeout(slowT[k]); if (!Object.values(imgBusy).some(Boolean)) busy("img", ""); }
}
// Image lente (> 400 ms, ex. clic sur une lésion) : ligne de chargement jusqu'à son arrivée, pour ne pas croire la page figée
const slowT = {};
function loadImg(v, r, png = false) {
  const k = key(v, r);
  clearTimeout(pngT[k]);  // une nouvelle demande annule le passage au PNG en attente
  if (imgBusy[k]) { dirty[k] = true; return; }
  imgBusy[k] = true;
  isPng[k] = png;
  if (!png) { clearTimeout(slowT[k]); slowT[k] = setTimeout(() => busy("img", "Calcul de l'image…"), 400); }
  busyT[k] = setTimeout(() => settled(v, r), 8000);  // garde-fou si aucun événement load/error n'arrive
  $("img-" + k).src = imgUrl(v, r, curFor(v, r), png ? "png" : "jpg");
}
// Image arrivée en JPEG : après 250 ms sans nouvelle demande, la même image est rechargée en PNG (sans perte).
function upgradePng(v, r) {
  const k = key(v, r);
  clearTimeout(pngT[k]);
  if (!isPng[k]) pngT[k] = setTimeout(() => loadImg(v, r, true), 250);
}
function refreshView(v) {
  if (sliders[v]) {
    const t = v === "mip" ? `${cur(v)}°` : `${cur(v) + 1} / ${+sliders[v].max + 1}`;
    sliders[v].setAttribute("aria-valuetext", v === "mip" ? `${cur(v)} degrés` : `${cur(v) + 1} sur ${+sliders[v].max + 1}`);
    document.querySelectorAll(`[data-n="${v}"]`).forEach(e => e.textContent = t);
  }
  for (const r of rows()) loadImg(v, r);
}

// Préchargement : une fois la coupe affichée et la souris au repos, le serveur prépare les coupes voisines (il les met en cache).
function prefetch(v, r) {
  const k = key(v, r);
  clearTimeout(pfT[k]);
  if (v === "mip" || !sliders[v]) return;
  pfT[k] = setTimeout(() => {
    for (const d of [1, -1]) {
      const i = cur(v) + d;
      if (i >= 0 && i <= +sliders[v].max) fetch(imgUrl(v, r, i), { priority: "low" }).then(r => r.arrayBuffer()).catch(() => {});
    }
  }, 250);
}

function refresh() {
  const v = +$("vmax").value;
  $("vmax").sync();
  $("barmax").textContent = v;
  $("bar").src = "/bar?cmap=" + $("cmap").value;
  $("diffhint").textContent = `Différence A − B : rouge = hausse, bleu = baisse, échelle ±${v / 2} SUV.`;
  syncPresets();
  for (const [v] of views) refreshView(v);
}

// --- surcouche de mesures (chacune n'est visible que sur la coupe où elle a été faite, sur toutes les lignes) ---
function draw(v) { for (const r of rows()) drawCell(v, r); }
function drawCell(v, r) {
  const k = key(v, r), img = $("img-" + k), c = $("cv-" + k), i = curFor(v, r);
  if (!img || !c) return;
  c.width = img.clientWidth; c.height = img.clientHeight;
  const g = c.getContext("2d"), P = ([X, Y]) => { const [a, b] = toView(v, X, Y); return [a * c.width, b * c.height]; };
  g.font = "bold 13px system-ui"; g.lineWidth = 2;
  // étiquette au-delà du bout du segment (côté opposé à l'autre bout) pour ne pas masquer la lésion
  const label = (pt, from, text, color) => {
    const [x, y] = P(pt), [fx, fy] = P(from), w = g.measureText(text).width + 8, dx = x - fx, dy = y - fy;
    const [lx, ly] = Math.abs(dx) > Math.abs(dy) ? [dx > 0 ? x + 8 : x - 8 - w, y - 9] : [x - w / 2, dy > 0 ? y + 8 : y - 26];
    g.fillStyle = "rgba(0,0,0,.75)"; g.fillRect(lx, ly, w, 18);
    g.fillStyle = color; g.fillText(text, lx + 4, ly + 13);
  };
  const dot = (pt, color) => { const [x, y] = P(pt); g.fillStyle = color; g.beginPath(); g.arc(x, y, 3, 0, 7); g.fill(); };
  // petites barres perpendiculaires aux deux extrémités (repères de règle)
  const bars = (a, b, color) => {
    const [ax, ay] = P(a), [bx, by] = P(b), dx = bx - ax, dy = by - ay, d = Math.hypot(dx, dy) || 1, nx = -dy / d * 7, ny = dx / d * 7;
    g.strokeStyle = color; g.beginPath();
    for (const [x, y] of [[ax, ay], [bx, by]]) { g.moveTo(x - nx, y - ny); g.lineTo(x + nx, y + ny); }
    g.stroke();
  };
  const items = [];
  if (pending && pending.v === v && pending.i === i && pending.cur)
    items.push({ t: "line", a: pending.a, b: pending.cur, color: "#0f0", bars: true, text: fx(mmDist(v, pending.a, pending.cur), 1) + " mm" });
  for (const m of ms) if (m.v === v && m.i === i) items.push(...m.items);  // pour le MIP, « i » est l'angle
  for (const it of items) {
    if (it.t === "dots") { g.fillStyle = it.color; for (const p of it.pts) { const [x, y] = P(p); g.fillRect(x - 1, y - 1, 2, 2); } }
    else if (it.t === "dot") dot(it.p, it.color);
    else {
      g.globalAlpha = it.bars ? .85 : 1;  // règle : à peine transparente, sans pastilles aux extrémités
      g.strokeStyle = it.color; g.beginPath(); g.moveTo(...P(it.a)); g.lineTo(...P(it.b)); g.stroke();
      if (it.bars) bars(it.a, it.b, it.color);
      else { dot(it.a, it.color); dot(it.b, it.color); }
      g.globalAlpha = 1;
      label(it.b, it.a, it.text, it.color);
    }
  }
  drawExcl(v, g, P);
  drawMarker(v, r, g, P);
  if (r === "m" && mixMode() === "swipe") {  // trait de séparation A | B (il suit la poignée)
    const x = split * c.width;
    g.strokeStyle = "#fff"; g.lineWidth = 2; g.beginPath(); g.moveTo(x, 0); g.lineTo(x, c.height); g.stroke();
    g.font = "bold 12px system-ui"; g.fillStyle = "#fff";
    g.fillText("A", Math.max(4, x - 16), c.height - 8); g.fillText("B", Math.min(c.width - 14, x + 8), c.height - 8);
  }
}

// --- loupe ×4 : zone sous le curseur agrandie, viseur à centre vide ---
function updateLoupe() {
  const L = $("loupe"), m = lastMove;
  const img = m && $("img-" + key(m.v, m.r)), c = m && $("cv-" + key(m.v, m.r));
  fixTipAt(m);
  if (!m || !img || !img.naturalWidth || !c.width) { L.hidden = true; return; }
  const r = img.getBoundingClientRect(), S = 160, Z = 4, w = S / Z, k = img.naturalWidth / r.width;
  const cx = m.x - r.left, cy = m.y - r.top, g = L.getContext("2d");
  g.fillStyle = "#000"; g.fillRect(0, 0, S, S);
  g.drawImage(img, (cx - w / 2) * k, (cy - w / 2) * k, w * k, w * k, 0, 0, S, S);
  g.drawImage(c, cx - w / 2, cy - w / 2, w, w, 0, 0, S, S);  // mesures par-dessus
  const mid = S / 2;
  reticle(g, mid, mid, 11, 30, "#fff", 4, 2);
  L.style.left = Math.max(4, Math.min(m.x + 24 + S > innerWidth ? m.x - 24 - S : m.x + 24, innerWidth - S - 4)) + "px";  // jamais hors écran (téléphone)
  L.style.top = (m.touch ? (m.y - 40 - S < 0 ? m.y + 40 : m.y - 40 - S) : m.y + 24 + S > innerHeight ? m.y - 24 - S : m.y + 24) + "px";
  L.hidden = false;
}

// (Re)calcule une mesure auto avec les réglages courants : % de région (TEP) ou tolérance HU (CT).
async function fetchAuto(m) {
  const ct = m.source === "ct", tag = `Auto ${ct ? "CT " : ""}${m.cmp === "b" ? "séance B " : ""}${m.v} ${m.i + 1}`;
  const r = await getJson(`/measure?view=${m.v}&i=${m.i}&fx=${m.X}&fy=${m.Y}&source=${m.source}&pct=${$("pct").value}&tol=${$("tol").value}&cmp=${m.cmp || "a"}&oa=${offParam("A")}&ob=${offParam("B")}`);
  if (r.error) { m.items = []; m.text = `${tag} : ${r.error}`; return; }
  m.items = [
    { t: "dots", pts: r.boundary, color: "rgba(255,255,0,.8)" },
    { t: "line", a: r.axes[0], b: r.axes[1], color: "#0ff", text: "Longueur " + fx(r.length_mm, 1) + " mm" },
    { t: "line", a: r.perp[0], b: r.perp[1], color: "#f0f", text: "Largeur " + fx(r.width_mm, 1) + " mm" }];
  const stats = ct ? `HU moyen ${r.hu_mean.toFixed(0)}, aire ${fx(r.area_mm2 / 100, 2)} cm²`
                   : `SUVmax ${fx(r.suv_max, 2)}, SUVmean ${fx(r.suv_mean, 2)}, aire ${fx(r.area_mm2 / 100, 2)} cm²`;
  m.text = `${tag} : longueur ${fx(r.length_mm, 1)} mm × largeur ${fx(r.width_mm, 1)} mm — ${stats}`;
}

// Temps réel : si un curseur bouge pendant un calcul, on en relance un seul après (pas de file d'attente).
let measuring = false, again = false;
async function remeasure() {
  if (measuring) { again = true; return; }
  measuring = true;
  do {
    again = false;
    await Promise.all(ms.filter(m => m.kind === "auto").map(fetchAuto));
    showRes(); drawAll();
  } while (again);
  measuring = false;
}

async function onClick(v, r, fx, fy) {
  const [X, Y] = toFull(v, fx, fy), t = tool(), i = curFor(v, r);
  cmpMode = r === "m" && mixMode() === "flip" ? (flipB() ? "b" : "a") : rowCmp(r);  // Alterner A / B : la séance montrée
  if (t === "nav") {  // clic sur une cible de fixation : aller à ce point
    const c = $("cv-" + key(v, r)), l = c && fixNear(v, r, fx * c.width, fy * c.height);
    return l ? gotoLesion(l) : pick(v, X, Y);
  }
  if (t === "ruler") {
    if (!pending || pending.v !== v || pending.i !== i) { pending = { v, i, a: [X, Y], cur: [X, Y] }; showRes("Règle : cliquez le 2e point"); return draw(v); }
    const d = mmDist(v, pending.a, [X, Y]);
    ms.push({ v, i, kind: "ruler", text: `Règle ${v} ${i + 1} : ${fx(d, 1)} mm`,
              items: [{ t: "line", a: pending.a, b: [X, Y], color: "#0f0", bars: true, text: fx(d, 1) + " mm" }] });
    pending = null;
    showRes();
    return draw(v);
  }
  // ligne B : séance B ; ligne mix A | B : la séance qui est sous le point cliqué ; en différence, la séance A
  const cmp = r === "b" ? "b" : r === "m" && mixMode() === "swipe" && fx >= split ? "b" : r === "m" && mixMode() === "flip" && flipB() ? "b" : "a";
  const m = { v, i, kind: "auto", source: v === "mip" ? "pet" : $("src").value, cmp, X, Y, items: [], text: "" };
  await fetchAuto(m);
  ms.push(m);
  showRes(); draw(v);
}

// Points de fixation : un clic sur une ligne (ou Entrée) amène les 3 coupes sur le pic et pose un repère.
let lesionList = [], marker = null;  // marker = {z, y, x} (indices de voxel)
const zyx = ([z, y, x]) => ({ z, y, x });
let lesTok = 0, lesTimer = 0;
async function lesions() {
  clearTimeout(lesTimer);
  if (!isFinite(parseFloat($("thr").value))) return;  // champ vide ou en cours de saisie
  const my = ++lesTok;  // une réponse plus ancienne ne doit pas écraser une plus récente
  $("tbl").style.opacity = .5;
  ux2Thr(ux2ThrText(null), "Détection des fixations…", true);
  let p, r;
  try {
    p = await getJson("/percist");
    // seuil PERCIST si choisi et si la référence foie existe ; sinon seuil manuel
    var auto = $("thrmode").value === "percist" && p.ref;
    if (auto) $("thr").value = p.ref.seuil_suv.toFixed(2);
    if (my === lesTok) ux2Thr(ux2ThrText(p), "Détection des fixations…", true);
    r = await getJson(`/lesions?thr=${auto ? "percist" : $("thr").value}&oa=${offParam("A")}&ob=${offParam("B")}${exclQ()}`);
  } catch { if (my === lesTok) { $("tbl").style.opacity = 1; ux2Thr(ux2ThrText(p), OFFLINE, false); } return; }
  if (my !== lesTok) return;
  p.auto = auto;
  $("tbl").style.opacity = 1;
  // ux2 : reste « en cours » tant que la segmentation du foie n'a pas donné le seuil PERCIST (watchOrgans relance lesions())
  const wait = $("thrmode").value === "percist" && !!p.computing;
  if (!Array.isArray(r)) return ux2Thr(ux2ThrText(p), r.error || "Détection impossible : rechargez la page.", wait);
  ux2Thr(ux2ThrText(p), `${r.length} fixation${r.length > 1 ? "s" : ""} détectée${r.length > 1 ? "s" : ""}`, wait);
  lesionList = r; loadExclZone();
  percist = p; syncPresets();  // préréglages SUV : adaptés au foie dès que la référence est connue
  if (lesFolder !== $("folder").value) { lesFolder = $("folder").value; lesSort = LES_SORT0; }  // nouvelle séance : tri par pertinence
  lesionList.forEach((l, i) => l.n = i + 1);  // « # » = rang par SUVmax décroissant, conservé quel que soit le tri
  renderLesions();
}

// ===== ux2 : bloc d'état « Points de fixation » : seuil en cours de calcul ou utilisé (avec sa formule ou la raison du repli), puis détection =====
// Lent : la référence foie attend la segmentation des organes (/percist « computing ») ; en attendant, la détection tourne au seuil manuel.
function ux2Thr(thrHtml, det, busy) {
  $("ux2-thrline").innerHTML = thrHtml; $("ux2-detline").textContent = det;
  setBusy($("ux2-thr"), busy); $("ux2-thr").querySelector(".ux2-indet").hidden = !busy;
  $("ux2-thr").classList.toggle("busy", busy);
}
$("thrgear").onclick = () => { const o = $("detset").hidden; $("detset").hidden = !o; $("thrgear").setAttribute("aria-expanded", String(o)); };
function ux2ThrText(p) {
  const thr = esc(fr($("thr").value));
  const val = v => `<span class="thrval">${v} SUV</span>`, wait = t => `<span class="thrwait"><i class="spin" aria-hidden="true"></i><span>${t}</span></span>`;
  if ($("thrmode").value !== "percist") return `Seuil utilisé : ${val(thr)} (manuel)`;
  if (!p) return wait("Calcul du seuil PERCIST en cours : mesure de la référence foie…");
  if (p.ref) {
    const r = p.ref, u = p.unit || "SUL";
    return `Seuil utilisé : ${val(fx(+r.seuil_suv, 2))}<br><small>PERCIST : 1,5 × ${fx(+r.mean, 2)} + 2 × ${fx(+r.sd, 2)}${u === "SUV" ? "" : ` = ${fx(+r.seuil, 2)} ${esc(u)}`}</small>`;
  }
  if (p.computing) return wait(`Calcul du seuil PERCIST en cours : segmentation du foie (quelques secondes)…<br><small>En attendant, les points sont détectés au seuil manuel ${thr} SUV.</small>`);
  return `Référence foie indisponible → seuil manuel ${val(thr)}<span class="warn">${esc(p.error || p.ref_msg || "")}</span>`;
}

// Tri par colonne : clic sur l'en-tête (ou Entrée) ; un 2e clic inverse. Les valeurs manquantes (Δ % sans B, localisation) restent toujours en bas.
// Identifiant d'un point : sa position de pic (z,y,x).
const lesId = l => l.peak.join(",");
// Validation PERCIST : le serveur retire déjà les voxels des organes à fixation physiologique (et leur marge) ; un point à leur contact est seulement signalé (physio) ;
// le choix de l'utilisateur l'emporte. Champ valide absent (organes pas encore calculés) : retenu.
// Choix rangé dans la carte du patient quand elle existe (fixation écartée à cette date, op « ignore » / « unignore ») ; sinon, et pour
// ce que la carte ne sait pas dire (point retenu malgré une zone exclue, lésion suivie) ou refuse (organes indisponibles, date absente),
// dans le navigateur, par dossier.
let percist = {};
// clé du navigateur : empreinte du dossier, jamais son chemin (il peut porter un nom)
const valHash = s => { let a = 0xdeadbeef, b = 0x41c6ce57;
  for (const ch of s) { const c = ch.codePointAt(0); a = Math.imul(a ^ c, 2654435761); b = Math.imul(b ^ c, 1597334677); a ^= b >>> 15; }
  return "val:" + [a, b].map(x => (x >>> 0).toString(16).padStart(8, "0")).join(""); };
const valKey = () => valHash($("folder").value.trim());
try {  // anciennes clés « val:<chemin> » : reprises sous leur empreinte, puis effacées
  for (const k of Object.keys(localStorage)) if (k.startsWith("val:") && !/^val:[0-9a-f]{16}$/.test(k)) {
    const h = valHash(k.slice(4));
    if (lsGet(h) == null) lsSet(h, lsGet(k));
    localStorage.removeItem(k);
  }
} catch {}
// {pic: retenu ?} ; 0 : écarté dans la carte (relu d'elle à chaque fois, recopié dans le navigateur pour l'avatar 3D), false : choix du navigateur
function valMap() {
  const m = JSON.parse(lsGet(valKey()) || "{}");
  if (!fmap) return m;
  for (const id in m) if (m[id] === 0) delete m[id];
  for (const x of fmap.ignores || []) {
    if (x.date !== examDate() || (x.verdict || "ecarter") !== "ecarter" || x.source === "pilote") continue;  // écartée par un LLM : au lecteur de décider
    let best = null, bd = REF_MM;  // le point le plus proche seulement : son voisin garde son propre choix
    for (const l of lesionList) { const d = mmBetween(l.peak, x.vox || []); if (d <= bd) { bd = d; best = l; } }
    if (best) m[lesId(best)] ??= 0;
  }
  return m;
}
// décision d'un LLM sur ce point (pilote.py) : une mention, sans effet sur la case ✓
const llmDit = v => v === "revoir" ? "LLM : à revoir" : "LLM : à écarter";
const llmAvis = l => (fmap?.ignores || []).filter(x => x.source === "pilote" && x.date === examDate() && mmBetween(l.peak, x.vox || []) <= REF_MM).map(x => llmDit(x.verdict))[0] || "";
const isValid = (l, m = valMap()) => !!(m[lesId(l)] ?? l.valide ?? true);
const valSave = m => { const s = JSON.stringify(m); if (s !== (lsGet(valKey()) || "{}")) lsSet(valKey(), s); };
let valBusy = false;
async function toggleValid(l) {
  if (valBusy) return;
  if (llmPage()) {  // une mention dans la carte, jamais la case du lecteur
    if (!fmap || l.inref) toast(fmap ? `Point déjà suivi (${l.refname}) : pour l'écarter de l'avis, « Exclure » dans l'onglet Suivi.` : "Écarter un point demande une première lésion suivie : « Suivre » d'abord.");
    else {
      valBusy = true;
      try {
        const r = await refUpdate(llmAvis(l) ? "unignore" : "ignore", { vox: l.peak });
        if (r.error) toast(r.error); else if (fmap) fmap.ignores = r.ignores;
      } finally { valBusy = false; }
    }
    return renderLesions();
  }
  const m0 = valMap(), v = !isValid(l, m0), liste = lesionList, voulu = liste.map(x => x === l ? v : isValid(x, m0)), key = fkey;
  let carte = fmap && !l.inref;
  if (carte) {
    valBusy = true;
    try {
      const r = await refUpdate(v ? "unignore" : "ignore", { vox: l.peak });
      const change = fkey !== key || lesionList !== liste;  // autre séance ou autre seuil entre-temps
      if (r.error) { toast(r.error + (change ? "" : " Choix ✓ gardé dans ce navigateur seulement.")); carte = false; }  // organes ou date absents : la carte refuse, pas la case
      else if (fmap && fkey === key) fmap.ignores = r.ignores;
      if (change) return renderLesions();
      const i = carte && fres && !v ? fres.new.findIndex(n => (n.detection || n.peak).join(",") === lesId(l)) : -1;
      if (i >= 0) { fres.new.splice(i, 1); fres.new_total--; renderFollow(); }  // écartée ici : plus à revoir dans l'onglet Suivi
    } finally { valBusy = false; }
    if (carte) { delete m0[lesId(l)]; valSave(m0); }
  }
  const m = valMap();  // reste dans le navigateur ce que la carte ne donne pas : ce point, ou un voisin à moins de 10 mm dont elle a remplacé la décision
  lesionList.forEach((x, i) => { if (isValid(x, m) !== voulu[i] || x === l && !carte) m[lesId(x)] = voulu[i]; });
  valSave(m);
  renderLesionsKeepFocus(l);
}
// Tableau refait : au clavier, la ligne (ou la case ✓) reprend le focus ; à la souris non, ↑ / ↓ ne changeraient plus de coupe (tr exclu, demarrage.js)
function renderLesionsKeepFocus(l) {
  const a = document.activeElement, inTbl = $("tbl").contains(a) && a.matches(":focus-visible"), box = a?.type === "checkbox";
  renderLesions();
  if (!inTbl) return;
  const tr = $("tbl").querySelector(`tr.les[data-fid="${lesId(l)}"]`);
  (box ? tr?.querySelector('input[type="checkbox"]') : tr)?.focus();
}
// Distance (mm) entre le curseur croisé (dernier point cliqué ou point de fixation choisi) et le pic, en tenant compte des décalages de A.
const distTo = l => Math.hypot(...l.peak.map((p, k) => (p + off.A[k] - cur(SLICES[k])) * spacing[k]));
const LES_COLS =[["inref", "Réf."], ["ok", "✓"], ["n", "#"], ["pertinence", "Pertinence"], ["dist", "Dist. mm"], ["sul_peak", "SULpeak"], ["sul_max", "SULmax"], ["suv_max", "SUVmax"], ["suv_mean", "SUVmean"], ["mtv_ml", "MTV ml"], ["tlg", "TLG"],
                  ["suv_b", "SUVmax B"], ["delta_pct", "Δ %"], ["organe", "Localisation"]];
// dir : 1 croissant, -1 décroissant ; le tri est conservé quand le seuil ou les décalages changent, remis à la pertinence décroissante à chaque séance
const LES_SORT0 = { key: "pertinence", dir: -1 };
let lesSort = LES_SORT0, lesFolder = null;
// détail du score : critères et raisons (infobulle et liste repliable)
const REL = { haute: "à examiner", moyenne: "ambiguë", faible: "fond ou physio" };  // classes de relevance.py
const relPts = c => `${c.nom} : ${c.valeur}${c.effet ? ` → ${c.effet}` : ""}`;
const REL_NOTE = "Score de 0 à 100 (intensité rapportée au foie, réduite si une cause non tumorale est repérée) et classe, d'après des critères publiés : ni une probabilité ni un avis médical";
const relTxt = l => `${l.pertinence} · ${REL[l.pertinence_classe]}`;  // « 72 · à examiner »
const relCell = l => l.pertinence == null ? "<td>—</td>" : `<td class="rel rel-${l.pertinence_classe}"><details><summary title="${esc(
  REL_NOTE + "\n" + l.pertinence_detail.map(relPts).join("\n"))}"><b>${relTxt(l)}</b></summary>` +
  `<ul>${l.pertinence_detail.map(c => `<li>${esc(relPts(c))}</li>`).join("")}</ul>` +
  (iaOn && !l.inref ? `<button type="button" class="iaun" aria-label="Second avis IA pour le point n° ${l.n}" title="${IA_TIP}">Second avis IA pour ce point</button>` : "") + "</details>" +
  // proposition de l'appli (règles) et second avis IA : là où l'on décide de suivre ; jamais sur une lésion déjà suivie, jamais une décision
  (l.inref ? "" : `<span class="prop">Proposé : ${PROPOSE[l.pertinence_proposition]}</span>${l.ia ? iaBadge(l.ia).map(e => e.outerHTML || e).join("") : ""}${llmAvis(l) && ` <b>${llmAvis(l)}</b>`}`) + "</td>";
// --- Second avis par IA sur le tableau (parcours commun : iaDemande, suivi.js) : points affichés (filtre et volume minimum) non suivis,
// dans l'ordre du tableau, IA_MAX au plus ; un : cette seule ligne. La page n'envoie que des pics : le serveur relit son propre tableau ---
const IA_MAX = 8;  // avis_ia.MAX_FIX
const IA_TIP = "Montre d'abord ce qui serait envoyé : rien ne part sans votre confirmation";
function iaTable(un) {
  const tous = lesRows.filter(l => !l.inref), L = un ? [un] : tous.slice(0, IA_MAX), s = tous.length > 1 ? "s" : "";
  if (!L.length) return;
  return iaDemande({ box: $("iatblbox"), q: "?source=tableau&pics=" + L.map(l => l.peak.join(".")).join(","), liste: () => lesionList,
    sur: () => un ? ` : le point n° ${un.n} seul` : ` sur ${tous.length} affichée${s} non suivie${s}`, ordre: "dans l'ordre du tableau",
    dit: (t, err) => toast(t, { ok: !err }),
    pose(liste, avis) { for (const x of avis) { const l = liste.find(l => String(l.peak) === String(x.peak)); if (l) l.ia = x; } renderLesions(); } });
}
$("iatbl").onclick = () => iaTable();
// tablette : colonnes toujours visibles du tableau des points ; détails ouverts (par position du pic, conservés au nouveau rendu)
const LES_PRIO = new Set(["inref", "ok", "n", "pertinence", "suv_max", "organe"]), lesOpen = new Set();
function toggleDet(l) {
  const id = lesId(l);
  lesOpen.has(id) ? lesOpen.delete(id) : lesOpen.add(id);
  renderLesions();
  $("tbl").querySelector(`button[data-fid="${id}"]`)?.focus();
}
// « tr. 41 · 01/04/2026 » : coupe axiale (à partir de 1) et date de la séance où la lésion suivie a été découverte (comme tracking.origin_info)
function originTxt(l) {
  const d = l && (Object.keys(l.seen || {})[0] || (fmap && fmap.ref_date)), p = d && ((l.seen || {})[d] || (fmap && d === fmap.ref_date ? l.vox : null));
  return p ? `tr. ${+p[0] + 1} · ${esc(d)}` : "";
}
const originTag = t => t ? `<br><small title="Séance et coupe axiale où la lésion a été découverte">${t}</small>` : "";  // mention « tr. 41 · date » sous un nom
// ✓ : chaque lésion suivie à position exacte (pas approx) prend le point le plus proche d'elle, s'il est à ≤ mm ; un point n'est ✓
// que pour une lésion (le premier dans l'ordre de rp). Une position approchée (alignement de la liste) ne donne jamais ✓.
// Retourne Map point -> entrée de rp ; un passage par lésion suivie sur les points.
function matchRefs(points, rp, mm) {
  const own = new Map();
  for (const r of rp) {
    if (!r.peak || r.approx) continue;
    let best = null, bd = Infinity;
    for (const l of points) { const d = mmBetween(l.peak, r.peak); if (d < bd) { bd = d; best = l; } }
    if (best && bd <= mm && !own.has(best)) own.set(best, r);
  }
  return own;
}
function renderLesions() {
  const cc =lesionList.length && lesionList[0].suv_b !== undefined;  // séance B chargée : colonnes d'évolution
  const cols = LES_COLS.filter(([k]) => (cc || (k !== "suv_b" && k !== "delta_pct")) && (percist.sul !== false || k !== "sul_max"));  // repli SUV : SULmax = SUVmax
  if (!cols.some(([k]) => k === lesSort.key)) lesSort = LES_SORT0;  // colonne B disparue : tri par défaut
  const { key, dir } = lesSort;
  const vals = valMap(), rp = refPeaks();
  if (fmap) valSave(vals);
  const own = matchRefs(lesionList, rp, REF_MM);  // point ✓ de chaque lésion suivie (au plus un), les autres proches : « = Lx ? »
  lesionList.forEach(l => { const hit = own.get(l);
    const nr = hit ? null : rp.filter(r => r.peak && mmBetween(r.peak, l.peak) <= NEAR_MM).sort((a, b) => mmBetween(a.peak, l.peak) - mmBetween(b.peak, l.peak))[0];
    l.near = nr?.l || null; l.nearmm = nr ? mmBetween(nr.peak, l.peak) : null; l.inref = hit ? 1 : 0; l.refname = hit ? hit.l.name : ""; l.reflesion = hit ? hit.l : null; l.dist = distTo(l); l.ok = isValid(l, vals) ? 1 : 0; });
  const vmin = parseFloat($("volmin").value) || 0;
  const shown = lesionList.filter(l => volOk(l, vmin));
  // encart PERCIST : unité, référence foie, totaux des points affichés et retenus (✓)
  const u = percist.unit || "SUL", ref = percist.ref, kept = shown.filter(l => l.ok), f2 = v => fx(v, 2);
  keptN = kept.length;  // même sélection que « Définir comme référence » (retenus et au-dessus du volume minimum)
  const nextS = nextSess();
  $("tofollow").disabled = !fmap || !!$("tofollow").dataset.busy;  // busy : validation en cours (goNext), pas de double clic
  $("tofollow").textContent = !fmap ? "Cliquez Suivre sur un point pour créer les lésions suivies" : "Appliquer le suivi";
  $("tofollow").title = !fmap ? "" : `Applique le suivi à cette séance et l'enregistre, puis ${nextS ? `affiche la séance suivante (${nextS.date})` : "ouvre l'onglet Suivi (dernière séance)"}`;
  renderSteps();
  $("percist").innerHTML = (percist.error ? `<p class="warn">${esc(percist.error)}</p>` : "") +
    (percist.sul === false ? `<p class="warn">${esc(percist.label)}</p>` : percist.label ? `<span>Unité <b>${esc(percist.label)}</b></span>` : "") +
    (ref ? `<span>Référence foie (sphère ${ref.diam_mm} mm, marge ${ref.erode_mm} mm) <b>${f2(ref.mean)} ± ${f2(ref.sd)} ${u}</b></span>` +
           `<span>Seuil PERCIST (1,5 × moy. + 2 σ) <b>${f2(ref.seuil)} ${u} = ${f2(ref.seuil_suv)} SUV</b></span>` : "") +
    (percist.ref_msg ? `<span${ref ? ' class="warn"' : ""}>${esc(percist.ref_msg)}</span>` : "") +
    (percist.pool ? `<span>Pool sanguin (aorte, si foie atteint) <b>${f2(percist.pool.mean)} ± ${f2(percist.pool.sd)} ${u} → seuil (2 × moy. + 2 σ) ` +
                    `${f2(percist.pool.seuil)} ${u} = ${f2(percist.pool.seuil_suv)} SUV</b></span>` : "") +
    `<span>Total retenu (${kept.length} point${kept.length > 1 ? "s" : ""} ✓) <b>MTV ${fx(kept.reduce((s, l) => s + l.mtv_ml, 0), 1)} ml · ` +
    `TLG ${fx(kept.reduce((s, l) => s + l.tlg_sul, 0), 1)} (${u})</b></span>`;
  const rows = lesRows = shown.filter(l => lesKeep(l)).sort((a, b) => {
    const x = a[key], y = b[key], nx = x == null || x === "", ny = y == null || y === "";
    if (nx || ny) return nx - ny || a.n - b.n;
    return (typeof x === "string" ? x.localeCompare(y, "fr") : x - y) * dir || a.n - b.n;
  });
  // compteur et badge : points affichés (volume minimum, filtre de pertinence) sur tous les points détectés
  const nx = lesionList.filter(l => l.exclu).length;
  $("lescount").textContent = `${rows.length} point${rows.length > 1 ? "s" : ""} affiché${rows.length > 1 ? "s" : ""} sur ${lesionList.length}` +
    (nx ? ` · ${nx} exclu${nx > 1 ? "s" : ""} (zones exclues)` : "");
  setBadge("badge-lesions", rows.length, "points de fixation");
  const nia = rows.filter(l => !l.inref).length, kia = Math.min(nia, IA_MAX);
  $("iatbl").hidden = !iaOn || !nia;
  $("iatbl").textContent = `Second avis IA : ${kia} sur ${pl(nia, "point")}`;
  $("iatbl").title = `Second avis pour ${kia > 1 ? `les ${kia} premiers` : "le premier"} des ${pl(nia, "point")} affiché${nia > 1 ? "s" : ""} non suivi${nia > 1 ? "s" : ""}, ` +
    `dans l'ordre du tableau (${IA_MAX} au plus par envoi). ${IA_TIP}`;
  if ($("iatblbox").pour !== lesionList) { $("iatblbox").pour = null; $("iatblbox").replaceChildren(); }
  const evo = l => {  // variation de SUVmax de B vers A, en rouge si hausse > 25 %, en bleu si baisse > 25 %
    if (l.delta_pct == null) return `<td>—</td>`;
    return `<td class="${l.delta_pct > 25 ? "up" : l.delta_pct < -25 ? "down" : ""}">${l.delta_pct > 0 ? "+" : ""}${l.delta_pct.toFixed(0)}</td>`;
  };
  // localisation : vide tant que les organes ne sont pas calculés (champ absent), « — » si aucun organe proche
  const loc = l => `<td class="loc">${l.organe === undefined ? "" : l.organe == null ? "—" : esc(l.organe)}${l.exclu ? `<br><small class="warn">exclu : ${esc(l.exclu)}</small>` : ""}</td>`;
  // accessibilité : en-tête = columnheader avec aria-sort, le tri est un vrai bouton dedans ; noms avec le n° du point
  $("tbl").innerHTML = "<tr>" + cols.map(([k, t]) => sortTh(k, lesSort,
      k === "ok" ? '<span aria-hidden="true">✓</span><span class="vh">Retenu</span>' : t.replace("SUL", u),
      k === "dist" ? "Trier par distance au dernier point cliqué" : "Trier par cette colonne", k === "organe" ? "loc" : "")).join("") + "</tr>" +
    rows.map((l, i) => `<tr class="les${l.ok ? "" : " excl"}" data-i="${i}" data-fid="${lesId(l)}" tabindex="0" title="Aller à ce point de fixation" aria-label="Point n° ${l.n}${l.organe ? ", " + esc(l.organe) : ""}"><td class="refc">${l.inref ? `<span title="Lésion suivie ${esc(l.refname)}">✓ ${esc(l.refname)}</span>${originTag(originTxt(l.reflesion))}` : `<button type="button" class="refb" aria-label="Ajouter le point n° ${l.n} aux lésions suivies" title="Ajouter aux lésions suivies (nouvelle lésion, touche A)">Suivre</button>${l.near ? ` <button type="button" class="refb attach" aria-label="Le point n° ${l.n} est la lésion ${esc(l.near.name)}" title="Suggestion : ce point est peut-être la lésion suivie ${esc(l.near.name)} (à ${l.nearmm.toFixed(0)} mm)">= ${esc(l.near.name)} ?</button>` : ""}`}</td>` +
      `<td class="ok"><input type="checkbox" aria-label="Retenir le point n° ${l.n} (PERCIST)"${l.ok ? " checked" : ""} title="${l.physio ? `Au contact de ${esc(l.physio)} (fixation physiologique) : ses voxels et la marge autour sont déjà retirés. ` : ""}Coché : retenu dans les totaux ; décoché : exclu"></td>` +
      `<td>${l.n}</td>${relCell(l)}<td>${l.dist.toFixed(0)}</td><td>${fx(l.sul_peak, 2)}</td>${percist.sul !== false ? `<td>${fx(l.sul_max, 2)}</td>` : ""}<td>${fx(l.suv_max, 2)}</td>` +
      `<td>${fx(l.suv_mean, 2)}</td><td>${esc(fxVol(l.mtv_ml))}</td><td>${fx(l.tlg, 1)}</td>` +
      (cc ? `<td>${l.suv_b == null ? "hors champ" : fx(l.suv_b, 2)}</td>${evo(l)}` : "") + loc(l) + `</tr>`).join("") +
    // état vide : rien au-dessus du seuil, ou tout masqué par le filtre / le volume minimum
    (rows.length ? "" : `<tr><td class="hint" colspan="${cols.length + 2}">${!lesionList.length ? "Aucun point au-dessus du seuil : baissez le seuil (⚙)"
      : `${lesionList.length} point${lesionList.length > 1 ? "s" : ""} masqué${lesionList.length > 1 ? "s" : ""} par le filtre de pertinence ou le volume minimum`}</td></tr>`);
  // --- tablette (< 1000 px) : colonnes secondaires masquées (CSS .opt), leurs valeurs dans un détail repliable sous chaque ligne ---
  const head = $("tbl").rows[0];
  head.insertAdjacentHTML("beforeend", '<th class="evoc"><span class="vh">Évolution</span></th><th class="more"><span class="vh">Détail</span></th>');
  cols.forEach(([k], j) => { if (!LES_PRIO.has(k)) head.cells[j].classList.add("opt"); });
  for (const tr of [...$("tbl").querySelectorAll("tr.les")]) {
    const l = rows[tr.dataset.i], id = "det-" + tr.dataset.i, open = lesOpen.has(lesId(l));
    const opt = cols.map(([k, t], j) => [t, tr.cells[j], k]).filter(([, , k]) => !LES_PRIO.has(k));
    opt.forEach(([, c]) => c.classList.add("opt"));
    tr.insertAdjacentHTML("beforeend", `<td class="evo"><button type="button" class="evob ib" aria-label="Évolution du point n° ${l.n} dans les séances de la liste" ` +
      `title="Évolution : ce point à chaque date de la liste des séances, images alignées">${ico("line-chart-line")}</button></td>` +
      `<td class="more"><button type="button" data-fid="${lesId(l)}" aria-expanded="${open}" aria-controls="${id}" ` +
      `aria-label="Détail du point n° ${l.n}">${open ? "▾" : "▸"}</button></td>`);
    tr.insertAdjacentHTML("afterend", `<tr class="det" id="${id}"${open ? "" : " hidden"}><td colspan="${cols.length + 2}"><dl>` +
      opt.map(([t, c]) => `<div><dt>${esc(t.replace("SUL", u))}</dt><dd>${esc(c.textContent.trim() || "—")}</dd></div>`).join("") + "</dl></td></tr>");
  }
  // 1er clic : le plus grand d'abord (sauf #, distance et localisation, croissants)
  wireSort($("tbl"), k => { lesSort = nextSort(lesSort, k, k === "n" || k === "organe" || k === "dist"); renderLesions(); });
  for (const tr of $("tbl").querySelectorAll("tr.les")) {
    const l = rows[tr.dataset.i];
    tr.onmouseenter = tr.onfocus = () => { hover = zyx(l.peak); drawAll(); };
    tr.onmouseleave = tr.onblur = () => { hover = null; drawAll(); };
    tr.onclick = e => e.target.closest("td.rel") ? null : e.target.closest("td.more") ? toggleDet(l)
      : e.target.closest("td.evo") ? (l.reflesion ? evoLesion(l.reflesion) : evoPoint(l.peak, `Point n° ${l.n}`))
      : e.target.closest("td.refc") ? (e.target.closest("button.attach") ? (sugTip.hidden = true, attachRef(l, l.near)) : e.target.closest("button") ? addRef(l) : null)
      : e.target.closest("td.ok") ? toggleValid(l) : gotoLesion(l);
    onActivate(tr, e => tr.onclick(e));
    const un = tr.querySelector("button.iaun");  // second avis IA pour cette seule ligne (détail de la pertinence)
    if (un) un.onclick = () => iaTable(l);
    const at = tr.querySelector("button.attach");  // suggestion « = L2 ? » : vignettes du point et de la lésion, décalage
    if (at) { at.onmouseenter = at.onfocus = () => sugTipShow(at, l); at.onmouseleave = at.onblur = () => { sugTip.hidden = true; }; }
  }
  navSync("les", rows);
  if (nodeList.length) renderNodes();  // ganglions : distance au point marqué et lésion proche suivent
  renderRefCard();
  if (zoom.mip) drawAll();  // cibles des fixations sur les coupes (volume déjà construit)
}

// Infobulle d'une suggestion « = L2 ? » : coupes axiale, coronale et sagittale (±40 mm, séance affichée) du point et de la position
// de la lésion suivie sur cette séance (mesurée, ou alignée par la liste des séances), et leur décalage par axe en mm.
const sugTip = document.body.appendChild(el("div", null));
sugTip.id = "sugtip"; sugTip.hidden = true;
function sugTipShow(b, l) {
  const t = refPeaks().find(r => r.l === l.near);
  if (!t || !t.peak) return;
  const d = t.peak.map((p, k) => (p - l.peak[k]) * spacing[k]), sg = v => (v > 0 ? "+" : "") + n1(v);
  const src = (c, v) => `/pointthumb?c=${c.join(",")}&view=${v}&cmap=${$("cmap").value}&vmax=${$("vmax").value}`;
  const row = (titre, c) => `<div class="sgr"><b>${esc(titre)}</b><div>` +
    ["axial", "coronal", "sagittal"].map(v => `<img alt="${v}" src="${src(c, v)}">`).join("") + "</div></div>";
  sugTip.innerHTML = row(`Point n° ${l.n}`, l.peak) +
    row(`${l.near.name} : position ${t.approx ? "alignée par la liste des séances (approchée)" : "mesurée sur cette séance"}`, t.peak) +
    `<p>Décalage ${esc(l.near.name)} − point : ${sg(d[0])} mm cranio-caudal (z) · ${sg(d[1])} mm antéro-postérieur (y) · ` +
    `${sg(d[2])} mm latéral (x) · <b>${n1(l.nearmm ?? Math.hypot(...d))} mm</b> au total</p>`;
  sugTip.hidden = false;
  const r = b.getBoundingClientRect(), w = sugTip.offsetWidth, h = sugTip.offsetHeight;
  sugTip.style.left = Math.max(4, r.left - w - 8 > 4 ? r.left - w - 8 : Math.min(r.right + 8, innerWidth - w - 4)) + "px";  // à gauche du tableau si possible
  sugTip.style.top = Math.max(4, Math.min(r.top - h / 2, innerHeight - h - 4)) + "px";
}

function gotoLesion(l) {
  marker = zyx(l.peak);  // indices de la séance A ; affichés décalés de off.A
  const [z, y, x] = l.peak.map((p, k) => clamp(p + off.A[k], 0, shape[k] - 1));
  sliders.axial.value = z; sliders.coronal.value = y; sliders.sagittal.value = x;
  if (sliders.mip) sliders.mip.value = 0;  // le repère n'a de sens que sur le MIP de face
  // vues zoomées : on recentre sur le point pour qu'il reste visible ; avec l'autocentrage, zoom sur l'entourage de la lésion (ux2)
  if (autoCenter) ux2AutoZoom(); else recenter();
  refresh();
  renderLesionsKeepFocus(l);  // la colonne Dist. repart de ce point
}

// Ganglions candidats (/nodes, calculés après les organes) : chargés à l'ouverture de la section ; clic = aller au centre ;
// « Ajouter au suivi » = ajout de lésion existant (le serveur pose le drapeau ganglion, le bouton G du suivi prime).
let nodeList = [], nodeSort = { key: "confiance", dir: -1 }, nodeTok = 0;
const NODE_COLS = [["chaine", "Chaîne"], ["dist", "Dist. mm"], ["lesmm", "Lésion ≤ 10 mm"], ["petit_axe_mm", "Petit ax."], ["grand_axe_mm", "Grand ax."], ["suv_max", "SUVmax"], ["fixant", "Fixant"], ["confiance", "Conf."]];
const NODE_LES_MM = 10;  // même rayon que le marquage ganglion d'une lésion suivie (method_recist.mark_node)
// Lésion la plus proche du ganglion à ≤ 10 mm : lésions suivies (nom) et fixations cochées (« fix. n ») ; sinon null
function nodeLesion(c) {
  let best = null, suivi = null;  // suivi : lésion suivie la plus proche (le ganglion est déjà dans le suivi)
  const near = (nom, peak, ref) => { const d = mmBetween(c, peak); if (d > NODE_LES_MM) return;
    if (!best || d < best.mm) best = { nom, mm: d }; if (ref && (!suivi || d < suivi.mm)) suivi = { nom, mm: d }; };
  for (const x of refPeaks()) if (x.peak) near(x.l.name, x.peak, true);
  for (const l of lesRows) if (l.ok) near(`fix. ${l.n}`, l.peak);
  return best && { ...best, suivi: suivi?.nom };
}
async function loadNodes() {
  const my = ++nodeTok;
  if (!$("nodesec").open) return;
  for (let k = 0; k < 400 && my === nodeTok; k++) {
    const r = await getJson("/nodes").catch(() => ({ error: OFFLINE }));
    if (my !== nodeTok) return;
    setBusy($("nodesec"), r.status === "computing");
    if (r.error || r.status === "unavailable") { nodeList = []; renderNodes(); $("nodemsg").textContent = r.error || "Indisponible : cette séance n'a pas de CT."; return; }
    if (r.status === "ready") {
      nodeList = r.nodes; renderNodes();
      $("nodemsg").textContent = `${r.nodes.length} candidat${r.nodes.length > 1 ? "s" : ""}, dont ${r.nodes.filter(n => n.fixant).length} fixant(s) ; ` +
        `petit axe ≥ 15 mm : ${r.nodes.filter(n => n.petit_axe_mm >= 15).length}, 10–15 mm : ${r.nodes.filter(n => n.petit_axe_mm >= 10 && n.petit_axe_mm < 15).length}.`;
      return;
    }
    $("nodemsg").textContent = "Détection des ganglions candidats (après la segmentation des organes)…"; setBusy($("nodesec"), true);
    await sleep(1500);
  }
}
function renderNodes() {
  const { key, dir } = nodeSort;
  for (const n of nodeList) {
    n.dist = distTo({ peak: n.centre });
    n.axes = n.centre.map((p, k) => Math.abs(p + off.A[k] - cur(SLICES[k])) * spacing[k]);  // écart par axe (z, y, x) au point marqué
    n.les = nodeLesion(n.centre); n.lesmm = n.les ? n.les.mm : 1e9;  // sans lésion : en fin de tri croissant
  }
  const rows = [...nodeList].sort((a, b) => (typeof a[key] === "string" ? a[key].localeCompare(b[key], "fr") : a[key] - b[key]) * dir);
  $("nodetbl").innerHTML = !rows.length ? "" : "<tr>" + NODE_COLS.map(([k, t]) => sortTh(k, nodeSort, t, "Trier par cette colonne")).join("") + '<th><span class="vh">Action</span></th></tr>' +
    rows.map((n, i) => `<tr class="les" data-i="${i}" tabindex="0" title="Aller à ce ganglion candidat (${esc(n.volume_ml)} ml, ${esc(n.hu_median)} HU)">` +
      `<td class="loc">${esc(n.chaine)}</td>` +
      `<td title="Au point marqué : axial (z) ${fx(n.axes[0], 0)} mm, coronal (y) ${fx(n.axes[1], 0)} mm, sagittal (x) ${fx(n.axes[2], 0)} mm">${fx(n.dist, 0)}</td>` +
      `<td>${n.les ? `${esc(n.les.nom)} · ${fx(n.les.mm, 0)} mm` : "—"}</td><td>${n1(n.petit_axe_mm)}</td><td>${n1(n.grand_axe_mm)}</td><td>${n2(n.suv_max)}</td>` +
      `<td>${n.fixant ? "oui" : "non"}</td><td>${n2(n.confiance)}</td><td>${n.les?.suivi ? `<button disabled title="Déjà dans le suivi : ${esc(n.les.suivi)} à moins de 10 mm">Suivi : ${esc(n.les.suivi)}</button>` : `<button data-add title="Ajoute ce point à la carte de suivi, marqué ganglion" aria-label="Ajouter au suivi : ganglion ${esc(n.chaine)}, petit axe ${n1(n.petit_axe_mm)} mm">Ajouter au suivi</button>`}</td></tr>`).join("");
  wireSort($("nodetbl"), k => { nodeSort = nextSort(nodeSort, k, k === "chaine"); renderNodes(); });
  for (const tr of $("nodetbl").querySelectorAll("tr.les")) {
    const vox = rows[tr.dataset.i].centre.map(Math.round);
    tr.onclick = e => e.target.closest("button[data-add]") ? addLesion(vox) : gotoLesion({ peak: vox });
    onActivate(tr, () => gotoLesion({ peak: vox }));
  }
  navSync("node", rows);
}
$("nodesec").ontoggle = loadNodes;

// Position du repère (fractions de l'image entière) sur une vue, ou null s'il est hors de la coupe affichée.
// Avec any (survol), le point est projeté même hors de la coupe affichée ; le 3e élément dit s'il est dans la coupe.
function markerPos(v, r, m = marker, any = false) {
  if (!m) return null;
  const z = m.z + off.A[0], y = m.y + off.A[1], x = m.x + off.A[2];
  const d = { axial: cur(v) - z, coronal: cur(v) - y, sagittal: cur(v) - x }[v] ?? (sliders.mip && curFor(v, r) !== 0 ? 9 : 0);  // MIP : seulement à 0°
  if (Math.abs(d) > 1 && !(any && v !== "mip")) return null;
  return [...voxFrac(v, z, y, x), Math.abs(d) <= 1];
}

// Découpes exclues (bord du champ, tête) : hachures rouges translucides sur les coupes coronale/sagittale/axiale.
// P prend des fractions de l'image affichée (X, Y) ; z croît vers le haut des vues coronale et sagittale (Y = 1 - z/nz).
function drawExcl(v, g, P) {
  if (!exclZone || !shape || v === "mip") return;
  const [nz, ny, nx] = shape, e = exclZone.edge, hz = exclZone.head_z;
  g.save(); g.fillStyle = "rgba(255,55,95,.22)"; g.strokeStyle = "rgba(255,55,95,.9)"; g.lineWidth = 1.5; g.setLineDash([6, 4]);
  const band = (x0, y0, x1, y1) => { const [a, b] = P([x0, y0]), [c, d] = P([x1, y1]); g.fillRect(Math.min(a, c), Math.min(b, d), Math.abs(c - a), Math.abs(d - b)); };
  const line = (x0, y0, x1, y1) => { g.beginPath(); g.moveTo(...P([x0, y0])); g.lineTo(...P([x1, y1])); g.stroke(); };
  const fz = e / (nz * spacing[0]), fy = e / (ny * spacing[1]), fx = e / (nx * spacing[2]);  // bord, en fraction de chaque axe
  if (v === "axial") {
    if (e > 0) { band(0, 0, 1, fy); band(0, 1 - fy, 1, 1); band(0, fy, fx, 1 - fy); band(1 - fx, fy, 1, 1 - fy); }
    if (hz != null && cur("axial") >= hz + off.A[0]) band(0, 0, 1, 1);  // coupe entière dans la tête
  } else {
    const h = v === "coronal" ? nx : ny, fh = v === "coronal" ? fx : fy;
    if (e > 0) { band(0, 0, 1, fz); band(0, 1 - fz, 1, 1); band(0, fz, fh, 1 - fz); band(1 - fh, fz, 1, 1 - fz); }
    if (hz != null) { const Y = 1 - (hz + off.A[0]) / nz; band(0, 0, 1, Y); line(0, Y, 1, Y); }
  }
  g.restore();
}
let hover = null;  // point survolé dans le tableau {z, y, x}
// Cibles des points du tableau Fixations (onglet actif) dans la coupe affichée (±1), en pixels du calque de la vue.
// Couleurs fixes (images sombres quel que soit le thème) ; vert et orange réservés au suivi, d'où d'autres teintes que .rel-*.
let lesRows = [];  // lignes affichées du tableau (filtrées, triées)
const FIX_COL = { haute: "#bf5af2", moyenne: "#64b5ff", faible: "#a5a5aa" };
const fixColor = l => l.inref || l.trk ?"#30d158" : l.near ? "#ff9f0a" : FIX_COL[l.pertinence_classe] || FIX_COL.faible;
function fixTargets(v, r) {
  const c = $("cv-" + key(v, r));
  if (!c || $("pane-lesions").hidden) return [];
  // MIP : tout le volume se projette (des centaines de points sur un vrai TEP) : seulement les lésions suivies et les suggestions
  const keep = (v === "mip" ? lesRows.filter(l => l.inref || l.near) : lesRows).filter(l => l.ok);  // point décoché : pas de cible
  // position des lésions suivies sans point du tableau dessus (non détectées, filtrées) : pour juger une suggestion « = L2 ? »
  const trk = refPeaks().filter(t => t.peak && !lesRows.some(l => l.reflesion === t.l)).map(t => ({ trk: t.l, approx: t.approx, peak: t.peak }));
  // la lésion suivie que suggère le point sélectionné ou survolé est projetée (estompée) même hors de la coupe affichée
  const on = m => m && lesRows.find(l => l.peak[0] === m.z && l.peak[1] === m.y && l.peak[2] === m.x)?.near;
  const linked = [on(marker), on(hover)];
  return keep.concat(trk).flatMap(l => { const p = markerPos(v, r, zyx(l.peak), !!l.trk && linked.includes(l.trk)); if (!p) return [];
    const [a, b] = toView(v, p[0], p[1]); return [{ l, x: a * c.width, y: b * c.height, off: !p[2] }]; });
}
// point le plus proche à ≤ 12 px écran de (x, y), pixels du calque
const fixNear = (v, r, x, y) => fixTargets(v, r).map(t => [Math.hypot(t.x - x, t.y - y), t.l]).filter(([d]) => d <= 12).sort((a, b) => a[0] - b[0])[0]?.[1];
const fixTip = document.body.appendChild(el("div", null));
fixTip.id = "fixtip"; fixTip.hidden = true;
new MutationObserver(() => zoom.mip && drawAll()).observe($("pane-lesions"), { attributeFilter: ["hidden"] });  // cibles selon l'onglet
// infobulle du point sous le pointeur (souris ou appui long), cachée sinon
function fixTipAt(m) {
  const c = m && $("cv-" + key(m.v, m.r)), b = c && c.getBoundingClientRect(), l = b && fixNear(m.v, m.r, m.x - b.left, m.y - b.top);
  fixTip.hidden = !l;
  if (!l) return;
  fixTip.textContent = l.trk ? `Lésion suivie ${l.trk.name} · ${l.approx ? "position alignée, approchée" : "position mesurée"} · aucun point du tableau à cet endroit` : [`Point n° ${l.n}`, relTxt(l), `SULpeak ${n2(l.sul_peak)}`, l.organe,
    l.inref ? `Lésion suivie ${l.refname}` : l.near ? `Suggestion : c'est peut-être ${l.near.name} (${l.nearmm.toFixed(0)} mm)` : ""].filter(Boolean).join(" · ");
  fixTip.style.left = Math.max(4, Math.min(m.x + 14, innerWidth - fixTip.offsetWidth - 4)) + "px";
  fixTip.style.top = (m.touch ? m.y + 40 : m.y - 36) + "px";  // la loupe est en dessous (souris) ou au-dessus (doigt)
}
function drawMarker(v, r, g, P) {
  const T = fixTargets(v, r), dot = t => reticle(g, t.x, t.y, 6, 11, fixColor(t.l), 3, 1.5);
  T.filter(t => !t.l.trk).forEach(dot);
  drawRing(v, r, g, P, markerPos(v, r), "#ff375f");
  drawRing(v, r, g, P, markerPos(v, r, hover, true), "#ffd60a");
  // lésions suivies au-dessus du repère : la cible suggérée est souvent à quelques mm du point sélectionné
  for (const t of T.filter(t => t.l.trk)) { g.globalAlpha = t.off ? .6 : 1; dot(t); }
  g.globalAlpha = 1;
}
function drawRing(v, r, g, P, p, color) {
  if (!p) return;
  const [x, y] = P(p);
  g.globalAlpha = p[2] ? 1 : .5;  // hors de la coupe affichée : repère estompé
  reticle(g, x, y, 12, 26, color, 5, 2.5);
  g.globalAlpha = 1;
}

