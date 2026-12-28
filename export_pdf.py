"""Export PDF (A4) de l'état affiché : les 3 coupes avec leurs mesures, les infos patient, la liste des mesures.
Le PDF est construit en mémoire et renvoyé au navigateur : rien n'est écrit sur disque."""
import io
import math
import textwrap
from datetime import datetime

import numpy as np
from matplotlib import image as mpimg
from matplotlib.figure import Figure

from relevance import CLASSES

VIEWS = ("axial", "coronal", "sagittal")
W, H, M = 8.27, 11.69, 0.6  # page A4 et marge, en pouces


def _check(state):
    """Valide l'état envoyé par la page ; ValueError si invalide."""
    views = state["views"]
    if [v["view"] for v in views] != list(VIEWS):
        raise ValueError("vues attendues : axial, coronal, sagittal")
    for v in views:
        int(v["i"])
        if not 1 <= float(v["z"]) <= 32:
            raise ValueError("zoom hors limites")
    float(state["vmax"]), float(state["alpha"])
    str(state["cmap"]), str(state["mode"])
    if len(state.get("measures", [])) > 200:
        raise ValueError("trop de mesures")


def _box(v):
    w = 1 / float(v["z"])
    return (min(max(float(v["x0"]), 0), 1 - w), min(max(float(v["y0"]), 0), 1 - w), w)


def _draw_items(ax, items, box, size):
    """Dessine les mesures (coordonnées en fractions de l'image entière) sur un axe de size=(largeur, hauteur) pouces."""
    x0, y0, w = box
    P = lambda p: ((float(p[0]) - x0) / w, 1 - (float(p[1]) - y0) / w)  # -> coordonnées de l'axe (y vers le haut)
    for it in items:
        t = it.get("t")
        if t == "dots" and it.get("pts"):
            xs, ys = zip(*[P(p) for p in it["pts"]])
            ax.plot(xs, ys, ".", ms=1.2, color="yellow", transform=ax.transAxes)
        elif t == "line":
            a, b = P(it["a"]), P(it["b"])
            col = it["color"] if str(it.get("color", "")).startswith("#") else "white"
            ax.plot([a[0], b[0]], [a[1], b[1]], "-", lw=0.9, color=col, transform=ax.transAxes)
            dx, dy = (b[0] - a[0]) * size[0], (b[1] - a[1]) * size[1]  # en pouces, pour des barres vraiment perpendiculaires
            d = math.hypot(dx, dy) or 1
            nx, ny = -dy / d * 0.035 / size[0], dx / d * 0.035 / size[1]
            if it.get("bars"):
                for p in (a, b):
                    ax.plot([p[0] - nx, p[0] + nx], [p[1] - ny, p[1] + ny], "-", lw=0.9, color=col, transform=ax.transAxes)
            right = b[0] < 0.55  # étiquette vers l'intérieur de l'image : jamais coupée par le bord
            ax.text(b[0] + (0.02 if right else -0.02), min(max(b[1], 0.04), 0.96), str(it.get("text", ""))[:60],
                    transform=ax.transAxes, fontsize=5.5, color=col, ha="left" if right else "right", va="center",
                    bbox=dict(facecolor="black", alpha=0.7, pad=1, edgecolor="none"))


def _watermark(fig):
    for fx in (0.22, 0.5, 0.78):  # filigrane sous les images (zorder -1), en diagonale
        for fy in (0.12, 0.3, 0.5, 0.7, 0.88):
            fig.text(fx, fy, "NETScan · Recherche uniquement · Pas un dispositif médical", fontsize=9, rotation=25, ha="center", va="center",
                     color="#808080", alpha=0.18, zorder=-1)


def build_pdf(render, shape, state, patient=None, sections=None):
    """render(view, i, vmax, cmap, mode, alpha, box) -> PNG (octets) du rendu à l'écran ; shape = (nz, ny, nx).
    state : {views: [{view, i, z, x0, y0} x3], vmax, cmap, mode, alpha, measures: [{v, i, text, items}]}.
    patient : {libellé: valeur} (omis s'il est vide, ou si state["sans_identite"], vrai par défaut).
    sections : {sections: [section par séance, voir `_section`], total} ; pages en plus, sans identité.
    Retourne les octets du PDF."""
    from matplotlib.backends.backend_pdf import PdfPages
    buf = io.BytesIO()
    with PdfPages(buf, metadata={"Title": "Compte rendu TEP/CT", "Author": "", "Creator": "NETScan"}) as pdf:
        for f in pdf_figures(render, shape, state, patient, sections):
            pdf.savefig(f)
    return buf.getvalue()


def pdf_figures(render, shape, state, patient=None, sections=None):
    """Pages (Figures matplotlib) de `build_pdf` : la page des coupes, puis les sections demandées."""
    _check(state)
    patient = {} if state.get("sans_identite", True) else {str(k)[:60]: str(v)[:120] for k, v in (patient or {}).items()}
    fig = Figure(figsize=(W, H))
    fig.text(M / W, 1 - 0.7 / H, "Compte rendu TEP/CT", fontsize=16, fontweight="bold", va="center")
    fig.text(1 - M / W, 1 - 0.7 / H, datetime.now().strftime("Exporté le %d/%m/%Y à %H:%M"), fontsize=8, ha="right", va="center", color="#555")
    _watermark(fig)
    y = 1.05  # position courante depuis le haut de la page, en pouces

    if patient:
        fig.text(M / W, 1 - y / H, "Patient", fontsize=10, fontweight="bold", va="top")
        y += 0.28
        rows = math.ceil(len(patient) / 2)
        for k, (label, value) in enumerate(patient.items()):
            col, row = divmod(k, rows)
            x = M + col * (W - 2 * M) / 2
            fig.text(x / W, 1 - (y + row * 0.19) / H, f"{label} :", fontsize=7.5, color="#555", va="top")
            fig.text((x + 1.35) / W, 1 - (y + row * 0.19) / H, value, fontsize=7.5, va="top")
        y += rows * 0.19 + 0.25

    imgs = []
    for v in state["views"]:
        png = render(v["view"], int(v["i"]), float(state["vmax"]), state["cmap"], state["mode"], float(state["alpha"]), _box(v))
        imgs.append(mpimg.imread(io.BytesIO(png), format="png"))
    aspects = [im.shape[1] / im.shape[0] for im in imgs]
    gap = 0.2
    h = min((W - 2 * M - 2 * gap) / sum(aspects), 3.8)  # même hauteur pour les 3 vues
    x = M + (W - 2 * M - 2 * gap - h * sum(aspects)) / 2
    n = {"axial": shape[0], "coronal": shape[1], "sagittal": shape[2]}
    for v, im, a in zip(state["views"], imgs, aspects):
        ax = fig.add_axes([x / W, 1 - (y + h) / H, h * a / W, h / H])
        ax.imshow(im, aspect="auto", interpolation="bilinear")
        ax.set_xticks([]); ax.set_yticks([])
        for s in ax.spines.values():
            s.set_edgecolor("#999")
        for m in state.get("measures", []):  # mesures posées sur cette vue et cette coupe
            if m.get("v") == v["view"] and int(m.get("i", -1)) == int(v["i"]):
                _draw_items(ax, m.get("items", []), _box(v), (h * a, h))
        fig.text((x + h * a / 2) / W, 1 - (y + h + 0.08) / H, f"{v['view']} {int(v['i']) + 1} / {n[v['view']]}",
                 fontsize=8, ha="center", va="top")
        x += h * a + gap
    y += h + 0.4

    cb = fig.add_axes([M / W, 1 - (y + 0.12) / H, 2.6 / W, 0.12 / H])  # barre de couleurs SUV
    cb.imshow(np.linspace(0, 1, 256)[None, :], aspect="auto", cmap=state["cmap"])
    cb.set_xticks([]); cb.set_yticks([])
    fig.text((M + 2.7) / W, 1 - (y + 0.06) / H, f"SUV 0 → {float(state['vmax']):g}   (affichage : {state['mode']})", fontsize=7.5, va="center")
    y += 0.4

    fig.text(M / W, 1 - y / H, "Mesures", fontsize=10, fontweight="bold", va="top")
    y += 0.26
    lines = [textwrap.fill(f"• {m.get('text', '')}"[:400], 105, subsequent_indent="   ") for m in state.get("measures", [])] or ["Aucune mesure."]
    for ln in lines[:28]:
        fig.text(M / W, 1 - y / H, ln, fontsize=7.5, va="top")
        y += 0.16 * (ln.count("\n") + 1)
    if len(lines) > 28:
        fig.text(M / W, 1 - y / H, f"… {len(lines) - 28} autres mesures non listées", fontsize=7.5, va="top", color="#555")

    fig.text(0.5, 0.5 * M / H, "Recherche — ne constitue pas un dispositif médical.", fontsize=7, ha="center", color="#777")
    if not sections:
        return [fig]
    pg = _Pages(n=1)
    secs, total = sections["sections"][:PDF_SESSIONS_MAX], sections["total"]
    if total > len(secs):
        pg.text(f"{len(secs)} premières séances sur {total} demandées (plafond de {PDF_SESSIONS_MAX}) : les suivantes ne sont pas exportées.",
                color="#b00", gap=0.1)
    for k, sec in enumerate(secs):
        if k:
            pg.new()
        _section(pg, sec)
    th = _by_lesion(secs)
    if th:
        pg.new()
        _thumbs(pg, th, "Vignettes par lésion, séances côte à côte",
                "Une ligne par lésion (n° des tableaux ci-dessus), une colonne par séance exportée ; coupe axiale au point de la lésion, "
                "fenêtre propre à chaque section. « — » : vignette absente pour cette séance.")
    return [fig] + pg.figs


def _by_lesion(secs):
    """Planche `_thumbs` des sections qui ont des vignettes, quand il y en a au moins deux : lignes = n° de lésion (dans
    l'ordre de première apparition), colonnes = sections ; None sinon."""
    secs = [s for s in secs if s.get("thumbs") and s.get("rows")]
    if len(secs) < 2:
        return None
    cells = [{str(r["n"]): r.get("png") for r in s["rows"][:PDF_LESIONS_MAX] if not r.get("absente")} for s in secs]
    ns = list(dict.fromkeys(n for c in cells for n, p in c.items() if p))
    return ns and {"dates": [str(s.get("col") or s["titre"])[:16] for s in secs], "rows": [(f"n° {n}", [c.get(n) for c in cells]) for n in ns]}


# --- Sections par séance de l'export (corps `seances` / `lesions` de POST /export.pdf). Les lignes viennent du serveur
# (`viewer`) sans identité : rang ou numéro L… de la carte, organe segmenté, nombres, drapeaux, dates d'examen ; vignettes PNG. ---
PDF_LESIONS_MAX, PDF_SESSIONS_MAX = 60, 12  # plafonds, signalés dans le PDF quand ils coupent
THUMB_COLS = 4                              # vignettes : 4 par ligne, à la suite tant que la page a de la place


def _grid(pg, items, title):
    """Planche de vignettes (lignes de 4, page neuve quand une ligne ne tient plus) ; items = [(légende, PNG ou None)]."""
    c, row = 1.55, 1.55 + 0.36
    gap = (W - 2 * M - THUMB_COLS * c) / (THUMB_COLS - 1)
    for k, (cap, png) in enumerate(items):
        if k == 0:
            pg.need(0.3 + row)  # titre et première ligne sur la même page
            pg.text(title, size=10, fontweight="bold", gap=0.08)
        elif k % THUMB_COLS == 0:
            pg.y += row
            if pg.y + row > H - M:
                pg.new()
                pg.text(title + " (suite)", size=10, fontweight="bold", gap=0.08)
        x = M + (k % THUMB_COLS) * (c + gap)
        ax = pg.fig.add_axes([x / W, 1 - (pg.y + c) / H, c / W, c / H])
        _vignette(ax, png)
        pg.fig.text((x + c / 2) / W, 1 - (pg.y + c + 0.05) / H, cap, fontsize=6.5, ha="center", va="top")
    if items:
        pg.y += row + 0.1


def _cells(pg, cols, cells, widths, per=25):
    """Tableau par blocs de `per` lignes (une ligne ≈ 0,22 pouce), sur autant de pages que nécessaire."""
    for k in range(0, len(cells), per):
        part = cells[k:k + per]
        ax = pg.axes(0.22 * (len(part) + 1))
        ax.axis("off")
        t = ax.table(cellText=part, colLabels=cols, colWidths=widths, loc="upper center", cellLoc="center", bbox=[0, 0, 1, 1])
        t.auto_set_font_size(False)
        t.set_fontsize(6.5)
        pg.y += 0.12


def _section(pg, sec):
    """sec = {titre, resume, note?, rows (None : pas de lésions demandées), total, thumbs (None : vignettes indisponibles,
    avec thumbs_note)} ; ligne = {n, loc, suv_max, sul_peak, vol_ml, pertinence, classe, flags, delta?, png?, absente?}."""
    pg.text(sec["titre"], size=11, fontweight="bold", gap=0.04)
    pg.text(sec["resume"], size=8, gap=0.05)
    if sec.get("note"):
        pg.text(sec["note"], color="#b00", gap=0.05)
    rows = sec.get("rows")
    if rows is None:
        return
    rows, total = rows[:PDF_LESIONS_MAX], sec.get("total", len(rows))
    if total > len(rows):
        pg.text(f"{len(rows)} premières lésions sur {total} (plafond de {PDF_LESIONS_MAX}) : les suivantes sont à consulter à l'écran.",
                color="#b00", gap=0.05)
    if not rows:
        return pg.text("Aucune lésion à exporter pour cette séance.", color="#555")
    pg.text("Pertinence : score de 0 à 100 et classe, d'après des critères publiés (ni une probabilité ni un avis médical). physio : au contact d'un organe à fixation "
            "physiologique ; excrétion possible : près du trajet urinaire.", size=6.5, color="#555", gap=0.05)
    pct = lambda v: "—" if v is None else f"{v:+.0f} %"
    delta = any("delta" in r for r in rows)
    cols = ["n°", "Localisation", "SUVmax", "SULpeak", "Volume (ml)", "Pertinence", "Drapeaux"] + (["Δ % A → B"] if delta else [])
    cells = []
    for r in rows:
        if r.get("absente"):
            cells.append([str(r["n"]), r.get("why") or "lésion non retrouvée à ce seuil"] + ["—"] * (len(cols) - 2))
            continue
        cells.append([str(r["n"]), str(r.get("loc") or "—")[:32], _f2(r.get("suv_max")), _f2(r.get("sul_peak")), _f2(r.get("vol_ml")),
                      f"{r['pertinence']} · {CLASSES[r['classe']].replace('physiologique', 'physio')}" if r.get("classe") in CLASSES and r.get("pertinence") is not None else "—",
                      ", ".join(r.get("flags") or [])[:44] or "—"] + ([pct(r.get("delta"))] if delta else []))
    _cells(pg, cols, cells, [0.06, 0.25, 0.09, 0.09, 0.1, 0.16, 0.25] if not delta else [0.05, 0.21, 0.08, 0.08, 0.09, 0.16, 0.22, 0.11])
    if sec.get("thumbs") is None:
        return pg.text(sec.get("thumbs_note") or "Vignette non disponible pour cette date.", color="#555", gap=0.05)
    shown = [r for r in rows if not r.get("absente")]
    _grid(pg, [(f"n° {r['n']} · SUVmax {_f2(r.get('suv_max'))}\n{str(r.get('loc') or '—')[:28]}", r.get("png")) for r in shown],
          f"{sec['titre']} : vignettes TEP/CT ({sec['thumbs']})")


# --- Rapport de suivi : avis de statut, courbes, tableau par date, vignettes. Sans identité : ni nom, ni identifiant, ni
# naissance, ni chemin, ni pseudonyme ; seules les dates d'examen (JJ/MM/AAAA) et les nombres mesurés y figurent. ---
COLORS = ["#1f77b4", "#ff7f0e", "#2ca02c", "#9467bd", "#d62728", "#8c564b"]
MARKS = ["o", "s", "^", "D", "P"]
THUMB_MAX = 6  # vignettes dans le PDF : colonnes (dates) par bloc ; au-delà, bloc suivant en dessous
_f2 = lambda v: "—" if v is None else f"{v:.2f}".replace(".", ",")


class _Pages:
    """Pages A4 remplies de haut en bas (y en pouces depuis le haut) ; nouvelle page quand la place manque.
    `land` : les pages suivantes sont en paysage (planche de vignettes à beaucoup de dates) ; w, h : taille de la page courante."""

    def __init__(self, n=0):
        self.fig, self.n, self.figs, self.land = None, n, [], False  # n : pages déjà produites avant (numérotation)
        self.new()

    def new(self):
        self.n += 1
        self.w, self.h = (H, W) if self.land else (W, H)
        self.fig = f = Figure(figsize=(self.w, self.h))
        self.figs.append(f)
        _watermark(f)
        f.text(0.5, 0.5 * M / self.h, f"Recherche uniquement — aide à la lecture, pas un avis médical ni un dispositif médical · page {self.n}",
               fontsize=7, ha="center", color="#777")
        self.y = M

    def need(self, h):
        if self.y + h > self.h - M:
            self.new()

    def text(self, s, size=7.5, width=118, gap=0.0, **kw):
        for ln in textwrap.wrap(str(s), int(width * 7.5 / size), subsequent_indent="   ") or [""]:
            self.need(size / 72 * 1.45)
            self.fig.text(M / self.w, 1 - self.y / self.h, ln, fontsize=size, va="top", **kw)
            self.y += size / 72 * 1.45
        self.y += gap

    def axes(self, h, w=None, x=M):
        self.need(h)
        ax = self.fig.add_axes([x / self.w, 1 - (self.y + h) / self.h, (w or self.w - 2 * M) / self.w, h / self.h])
        self.y += h
        return ax


def _xs(dates):
    """Abscisses en jours réels (dates JJ/MM/AAAA) ; rang de la date si l'une est illisible."""
    try:
        t = [datetime.strptime(d, "%d/%m/%Y") for d in dates]
        return [(x - t[0]).days for x in t]
    except ValueError:
        return list(range(len(dates)))


def _xaxis(ax, xs, dates, unit):
    ax.set_xticks(xs)
    ax.set_xticklabels(dates, fontsize=6.5, rotation=30 if len(dates) > 4 else 0, ha="right" if len(dates) > 4 else "center")
    ax.tick_params(axis="y", labelsize=6.5)
    ax.set_ylabel(unit, fontsize=7)
    ax.set_ylim(bottom=0)
    if len(xs) == 1:
        ax.set_xlim(xs[0] - 1, xs[0] + 1)
    ax.grid(axis="y", color="#ddd", lw=0.5)


def _curves(pg, m, rec, det):
    """Même logique que le panneau de courbes de la page : cible PERCIST (référence, nadir) puis lésions suivies (SULpeak,
    repli SULmax) ; dates enregistrées seulement."""
    byd, rd = {x["date"]: x for x in det}, m["ref_date"]
    ref = next((x["reference"] for x in det if "reference" in x), None)
    xs, nan = _xs(rec), float("nan")
    pg.text("Courbes d'évolution (dates enregistrées)", size=10, fontweight="bold", gap=0.05)
    pk = [ref[1] if d == rd and ref else byd[d]["cible"][1] if "cible" in byd.get(d, {}) else None for d in rec]
    if any(v is not None for d, v in zip(rec, pk) if d != rd):
        pg.y += 0.2  # place du titre de l'axe
        ax = pg.axes(2.0, w=W - 2 * M - 1.6, x=M + 0.5)
        ax.plot(xs, [nan if v is None else v for v in pk], "-o", color="#222", lw=2, ms=4, label="Cible PERCIST")
        if ref:
            ax.axhline(ref[1], color="#666", ls="--", lw=0.8, label=f"référence {_f2(ref[1])}")
            if rd in rec:
                ax.plot([xs[rec.index(rd)]], [ref[1]], "s", color="#222", ms=6)
        nd = next((x["nadir"] for x in reversed(det) if x.get("nadir")), None)
        if nd and nd[0] in rec:
            ax.plot([xs[rec.index(nd[0])]], [nd[1]], "D", color="#d62728", ms=7, label=f"nadir {nd[0]} ({_f2(nd[1])})")
        _xaxis(ax, xs, rec, "SULpeak / SULmax")
        ax.set_title("Cible PERCIST (carré : référence, losange : nadir)", fontsize=8)
        ax.legend(fontsize=6, loc="best")
        pg.y += 0.55
    else:
        pg.text("Cible PERCIST : pas encore de date suivie enregistrée (ou méthode sans cible SUV).", color="#555", gap=0.1)
    tgt = ref and ref[0]
    excl = [t for x in det for t in x.get("exclues", [])]
    ax, any_pt = None, False
    for i, l in enumerate(m["lesions"]):
        vs = [((m["dates"][d].get("values") or {}).get(l["id"]) or {}) for d in rec]
        ys = [v.get("sul_peak", v.get("sul_max")) for v in vs]
        why = "exclue de la carte" if l.get("status") == "exclu" else next(
            (t[len(l["name"]) + 2:-1] for t in excl if t.startswith(l["name"] + " (")), None) or (
            "excrétion possible" if any("excrétion possible" in v.get("flags", []) for v in vs) else None)
        if all(y is None for y in ys):
            continue
        if ax is None:
            pg.y += 0.2
            ax = pg.axes(2.3, w=W - 2 * M - 1.6, x=M + 0.5)
        any_pt = True
        ax.plot(xs, [nan if y is None else y for y in ys], marker=MARKS[i % 5], ms=4, color="#999" if why else COLORS[i % 6],
                ls="--" if why else "-", lw=2.5 if l["name"] == tgt else 1.2, label=str(l["name"])[:30] + (f" (exclue : {why})" if why else ""))
    if any_pt:
        _xaxis(ax, xs, rec, m.get("unit") or "SUL")
        ax.set_title("Lésions suivies : SULpeak (repli SULmax) ; pointillé gris = exclue du calcul", fontsize=8)
        ax.legend(fontsize=5.5, loc="upper left", bbox_to_anchor=(1.01, 1), frameon=False)
        pg.y += 0.55
    else:
        pg.text("Lésions suivies : aucune valeur enregistrée.", color="#555", gap=0.1)


def _pct(a, b):
    return (a["suv_max"] - b["suv_max"]) / b["suv_max"] * 100 if a and b and b["suv_max"] >= 0.5 else None


def _short(v):
    """Petit axe au CT (mm) d'une mesure enregistrée ; None sans CT, sans diamètre enregistré ou si la mesure n'est pas fiable."""
    ct = (v or {}).get("ct")
    return ct["short_mm"] if ct and "why" not in ct else None


def _table(pg, m, dates):
    """Tableau de suivi : une ligne par lésion, une colonne par date ; SUVmax · SULpeak, Δ % du SUVmax vs référence et vs
    date précédente mesurée (comme le tableau de la page). Lésion marquée ganglion : petit axe au CT et Δ % vs sa première
    date mesurée. Par blocs de 6 dates."""
    order = list(dates)
    pg.text(f"Tableau de suivi ({len(order)} date(s) ; SUVmax · SULpeak ; Δ % du SUVmax vs référence et vs date précédente)",
            size=10, fontweight="bold", gap=0.05)
    pc = lambda v: "—" if v is None else f"{v:+.0f} %"
    rows, node = [], False  # une lésion marquée ganglion a un petit axe mesuré : troisième ligne dans ses cases, lignes plus hautes
    for l in m["lesions"]:
        vs = [(dates[d].get("values") or {}).get(l["id"]) for d in order]
        # référence de la carte (pas forcément la première date), ou première date mesurée (nouvelle lésion)
        base = ((dates.get(m["ref_date"]) or {}).get("values") or {}).get(l["id"]) or next((v for v in vs if v), None)
        ss = [_short(v) if l.get("ganglion") else None for v in vs]
        i0 = next((i for i, s in enumerate(ss) if s), None)  # première date où le petit axe est mesuré
        cells, tones, prev = [], [], None
        for i, v in enumerate(vs):
            sym, tone = _trend(v, base) or ("", "black")
            cells.append("—" if not v else f"{sym + ' ' if sym else ''}{_f2(v.get('suv_max'))} · pk {_f2(v.get('sul_peak'))}" +
                         (" !" if v.get("flags") else "") + (" ‡" if v.get("retro") else "") +
                         f"\nréf {pc(_pct(v, base) if v is not base else None)} · préc {pc(_pct(v, prev))}")
            if ss[i] is not None:
                node = True
                pa = f"{ss[i]:.1f}".replace(".", ",")
                # sans « mm » (dans la légende) : la ligne tient dans une case à 6 dates
                cells[-1] += f"\npa {pa}" + (f" · réf {pc((ss[i] - ss[i0]) / ss[i0] * 100)}" if i0 is not None and i != i0 else "")
            tones.append(tone)
            prev = v or prev
        rows.append((str(l["name"])[:22] + (" (exclue)" if l.get("status") == "exclu" else ""), cells, tones))
    if not rows:
        return pg.text("Aucune lésion suivie.", color="#555")
    for k in range(0, len(order), 6):
        cols = [d + (" *" if dates[d].get("provisoire") else "") for d in order[k:k + 6]]
        ax = pg.axes(0.25 + (0.46 if node else 0.34) * (len(rows) + 1), w=W - 2 * M - 1.2, x=M + 1.2)
        ax.axis("off")
        t = ax.table(cellText=[c[k:k + 6] for _, c, _ in rows], rowLabels=[n for n, _, _ in rows], colLabels=cols, loc="upper center",
                     cellLoc="center", bbox=[0, 0, 1, 1])
        t.auto_set_font_size(False)
        t.set_fontsize(6)
        for i, (_, _, tones) in enumerate(rows):  # couleur de la tendance, toujours doublée de sa flèche
            for j, tone in enumerate(tones[k:k + 6]):
                t[i + 1, j].get_text().set_color(tone)
        pg.y += 0.15
    pg.text(("pa : petit axe au CT (mm) d'une lésion marquée ganglion, Δ % vs la première date où il est mesuré ; " if node else "") +
            "pk : SULpeak ; ! : drapeau (excrétion possible, contact, fenêtre) ; * : séance affichée, non enregistrée ; "
            "‡ : lésion ajoutée à la carte après cette date, relue au même point (séance affichée, ou SUVmax de la liste de séances "
            "en version réduite), jamais comptée dans l'avis.", size=6.5, color="#555", gap=0.03)
    pg.text("Tendance vs référence (ou première date mesurée pour une nouvelle lésion), seuils PERCIST (≥ 30 % et ≥ 0,8 du SULpeak, "
            "SULmax sous 1 ml, SUVmax à défaut) : ↑ hausse (rouge), ↓ baisse (bleu), → stable (gris).", size=6.5, color="#555", gap=0.15)


TREND = {"hausse": ("↑", "#c0201a"), "baisse": ("↓", "#0a5fc2"), "stable": ("→", "#555555")}  # couleurs des statuts de la page


def _trend(v, b):
    """(flèche, couleur) de la mesure v vs la base b, mêmes seuils que `methods.heterogeneite` ; None pour la base elle-même
    ou sans mesure comparable."""
    if not v or not b or v is b:
        return None
    ks = ("sul_peak" if min((x["vol_ml"] or 1) if "vol_ml" in x else 0 for x in (v, b)) >= 1 else "sul_max", "suv_max")
    k = next((k for k in ks if v.get(k) is not None and b.get(k) is not None), None)
    if k is None or b[k] <= 0:
        return None
    d = v[k] - b[k]
    p = d / b[k] * 100
    return TREND["hausse" if p >= 30 and d >= 0.8 else "baisse" if p <= -30 and d <= -0.8 else "stable"]


def _vignette(ax, png):
    """Composant unique des vignettes du PDF : l'image (`thumb_png`) ou « — » si absente."""
    ax.set_xticks([]); ax.set_yticks([])
    if png:
        ax.imshow(mpimg.imread(io.BytesIO(png), format="png"), interpolation="bilinear")
    else:
        ax.text(0.5, 0.5, "—", ha="center", va="center", fontsize=9, color="#777", transform=ax.transAxes)


def _thumbs(pg, th, title="Vignettes TEP/CT par lésion", legend=None):
    """Planche de vignettes, une lésion par ligne et ses dates côte à côte : colonnes par blocs de THUMB_MAX dates, en-tête
    des dates répété à chaque bloc et à chaque page ; th = {dates, rows: [(nom, [PNG ou None])], vmax, total?} ou {note}."""
    if th and not th.get("note") and th.get("rows") and len(th["dates"]) > THUMB_MAX:  # trop de séances pour la largeur du portrait
        pg.land = True
        pg.new()
    pg.need(1.6)  # titre et première ligne sur la même page
    pg.text(title, size=10, fontweight="bold", gap=0.05)
    if not th or th.get("note") or not th.get("rows"):
        return pg.text((th or {}).get("note") or "Vignettes indisponibles.", color="#555", gap=0.1)
    pg.text(legend or f"Coupe {'coronale' if th.get('view') == 'coronal' else 'axiale'} au centre de la lésion mesurée à chaque date, fusion TEP sur CT, fenêtre SUV 0 → "
            f"{_f2(th.get('vmax'))}, repère au centre. « — » : séance ni ouverte avec le suivi dans cette session, ni dans la liste "
            "des séances.", size=6.5, color="#555", gap=0.05)
    if th.get("total", 0) > len(th["rows"]):
        pg.text(f"{len(th['rows'])} premières lésions sur {th['total']} : les suivantes sont à consulter à l'écran.", color="#b00", gap=0.05)
    c, lab, gap = 0.95, 1.1, 0.08
    per = int((pg.w - 2 * M - lab + gap) / (c + gap)) if pg.land else THUMB_MAX  # colonnes par bloc (9 en paysage)
    for k in range(0, len(th["dates"]), per):
        cols = th["dates"][k:k + per]

        def head():
            for j, d in enumerate(cols):
                pg.fig.text((M + lab + j * (c + gap) + c / 2) / pg.w, 1 - pg.y / pg.h, d, fontsize=6.5, ha="center", va="top")
            pg.y += 0.17

        pg.need(0.17 + c + gap)
        head()
        for name, pngs, *sub in th["rows"]:
            if pg.y + c + gap > pg.h - M:
                pg.new()
                head()
            pg.fig.text(M / pg.w, 1 - (pg.y + c / 2) / pg.h, str(name)[:18], fontsize=6.5, va="center" if not sub or not sub[0] else "bottom")
            if sub and sub[0]:  # tranche et date d'origine sous le nom
                pg.fig.text(M / pg.w, 1 - (pg.y + c / 2) / pg.h, str(sub[0]), fontsize=5, va="top", color="#555555")
            for j, png in enumerate(pngs[k:k + len(cols)]):
                ax = pg.fig.add_axes([(M + lab + j * (c + gap)) / pg.w, 1 - (pg.y + c) / pg.h, c / pg.w, c / pg.h])
                _vignette(ax, png)
            pg.y += c + gap
        pg.y += 0.1


def followup_figures(m, avis, dates=None, thumbs=None):
    """Pages (Figures matplotlib) du rapport de suivi. m : carte de lésions (store) ; avis : `methods.avis` ; dates :
    {date: mesures} dans l'ordre chronologique (séance affichée provisoire comprise), par défaut celles de la carte ;
    thumbs : planche de `_thumbs`. Seuls les champs listés sont lus : le dossier, l'origine et le pseudonyme de la carte jamais."""
    from methods import CANCERS, MENTION
    from store import date_key
    dates = dates or {d: m["dates"][d] for d in sorted(m["dates"], key=date_key)}
    rec = [d for d in dates if d in m["dates"] and not dates[d].get("provisoire")]
    det = [x for x in avis.get("details", []) if not x.get("provisoire")]
    pg = _Pages()
    pg.fig.text(M / W, 1 - 0.7 / H, "Rapport de suivi TEP/CT", fontsize=16, fontweight="bold", va="center")
    pg.fig.text(1 - M / W, 1 - 0.7 / H, datetime.now().strftime("Exporté le %d/%m/%Y à %H:%M"), fontsize=8, ha="right", va="center", color="#555")
    pg.y = 1.05
    ch = avis.get("choix") or {}
    pg.text(f"Méthode d'analyse : {avis.get('methode', '—')} · Type de cancer : {CANCERS.get(ch.get('cancer'), ch.get('cancer') or '—')}", size=9)
    pg.text(f"Référence : {m['ref_date']} · {len(dates)} date(s) d'examen : {', '.join(dates)} · "
            f"{sum(l.get('status') == 'valide' for l in m['lesions'])} lésion(s) suivie(s) retenue(s) sur {len(m['lesions'])}", size=8, gap=0.12)
    pg.text("Avis de statut", size=10, fontweight="bold", gap=0.03)
    if avis.get("error"):
        pg.text(avis["error"], color="#b00", gap=0.1)
    else:
        pg.text(f"{avis.get('libelle', '—')} ({avis.get('statut', '—')}) à la dernière date", size=9, fontweight="bold", gap=0.04)
        p = avis.get("pertinence")
        if p:
            pg.text("Lésions qui motivent l'avis : " + ", ".join(f"{x['nom']} ({x['classe']})" for x in p["lesions"]) + f" ; {p['libelle']}", size=8, gap=0.03)
        if avis.get("reserve"):
            pg.text(avis["reserve"], size=8, fontweight="bold", gap=0.04)
        for x in avis.get("details", []):
            h = x.get("heterogeneite") or {}
            n = h.get("comptes") or {}
            pg.text(f"• {x['date']}{' (séance affichée, non enregistrée)' if x.get('provisoire') else ''} : {x['libelle']} ({x['statut']}). "
                    f"{x.get('texte', '')}." + (f" Exclues du calcul : {', '.join(x['exclues'])}." if x.get("exclues") else "") +
                    (f" Lésions : {n.get('baisse', 0)} en baisse, {n.get('stable', 0)} stable(s), {n.get('hausse', 0)} en hausse"
                     + (" — réponse mixte." if h.get("mixte") else ".") if n else ""), gap=0.03)
    pg.text(avis.get("mention") or MENTION, size=7, color="#555", fontstyle="italic", gap=0.15)
    _curves(pg, m, rec, det)
    _table(pg, m, dates)
    _thumbs(pg, thumbs)
    if pg.land:  # la suite (avertissements) repart en portrait
        pg.land = False
        pg.new()
    pg.text("Avertissements de comparabilité", size=10, fontweight="bold", gap=0.03)
    for w in avis.get("avertissements", []) or ["Aucun."]:
        pg.text(f"• {w}")
    return pg.figs


def build_followup_pdf(m, avis, dates=None, thumbs=None):
    """Octets du PDF A4 (plusieurs pages) du rapport de suivi, construit en mémoire ; voir `followup_figures`."""
    from matplotlib.backends.backend_pdf import PdfPages
    buf = io.BytesIO()
    with PdfPages(buf, metadata={"Title": "Rapport de suivi TEP/CT", "Author": "", "Creator": "NETScan"}) as pdf:
        for f in followup_figures(m, avis, dates, thumbs):
            pdf.savefig(f)
    return buf.getvalue()
