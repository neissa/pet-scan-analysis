"""Indice de pertinence d'une lésion (0–100) : trie les fixations de la plus probablement réelle à la moins probable
(fixation physiologique, bruit, excrétion, débord d'un organe voisin). HEURISTIQUE : poids fixés à la main, sans base
annotée ; ce n'est ni une probabilité calibrée ni un avis médical. Score = BASE + somme des points des critères, borné à
[0, 100] (et plafonné à EXCLU_MAX pour une lésion exclue par l'utilisateur). Un critère non évaluable vaut 0 point."""
from organs import ORGANS, PHYSIO
from petscan import EXCL_EDGE, EXCL_HEAD

LIBELLE = "indice de pertinence (heuristique, pas une probabilité calibrée ni un avis médical)"
PHYSIO_NOMS = {ORGANS[k][0] for k in PHYSIO}

# --- poids (à recalibrer sur une base annotée) ---
BASE = 50
CONTRASTE_PAR_UNITE, CONTRASTE_ZERO, CONTRASTE_MIN, CONTRASTE_MAX = 10, 1.5, -15, 20  # (SULmax / foie − 1,5) × 10
VOL_BRUIT_ML, VOL_BRUIT = 0.3, -20      # quelques voxels : bruit
VOL_PETIT_ML, VOL_PETIT = 1.0, -8
VOL_GROS_ML, VOL_OK = 50.0, 5           # 1–50 ml : taille plausible ; au-delà, 0 (plateau, organe)
# Le volume au seuil dépend du seuil (au seuil PERCIST, une vraie lésion modeste ne garde que quelques voxels) : pénalités
# « bruit » / « petit » levées si la lésion est contrastée (SULmax / foie >= VOL_CONTRASTE) ET n'est pas un pic de bruit
# d'un voxel (SULpeak / SULmax >= VOL_PIC_MIN : la boule de 1 cm³ garde l'intensité), deux critères indépendants du seuil.
VOL_CONTRASTE, VOL_PIC_MIN = CONTRASTE_ZERO, 0.5
VOL_FENETRE = -10                       # « volume limité à la fenêtre » : région qui fuit (organe, fond)
PIC_NET, PIC_NET_PTS, PIC_MOU, PIC_MOU_PTS, PLATEAU_PTS = 1.6, 8, 1.3, 3, -5  # SUVmax / SUVmean
# Pic focal intense : SUVmax très élevé ET très pointu (urine dans un uretère ou un calice, artefact), pas une lésion. Réglé sur la
# sélection d'une séance réelle : les 5 points intenses écartés (SUVmax 17-61, SUVmax/SUVmean 2,1-4,2) en relèvent, aucun des 294 points
# gardés (SUVmax <= 12, rapport < 1,6) ; le bonus « pic isolé » les favorisait avant.
SPIKE_SUV, SPIKE_Q, SPIKE_PTS = 15.0, 2.0, -30
LOC_DANS, LOC_CONTACT, LOC_PRES = -45, -35, -15  # dans / au contact / à ≤ 15 mm d'un organe à fixation physiologique
EXCRETION = -30
ZONE_EXCLUE = -50                       # pic au bord du champ ou dans la tête (champ « exclu » de la lésion, réglages « Zones exclues »)
HU_TISSU, HU_TISSU_PTS = (-200, 300), 5
HU_AIR, HU_AIR_PTS = -500, -15          # air : fixation hors tissu (recalage, artefact)
HU_OS, HU_OS_PTS = 700, -5              # os cortical dense
GANGLION_PTS = 5                        # fixation sur un ganglion candidat au CT (`nodes.py`, détection approximative)
SUIVI_VALIDE, SUIVI_PAR_DATE, SUIVI_DATES_MAX, SUIVI_REF = 25, 5, 10, 5
EXCLU_MAX = 20
CLASSES = ((65, "haute"), (40, "moyenne"), (0, "faible"))

NE = "non évalué"


def _loc(lesion):
    """Pire localisation : (points, texte). organe « dans X » / « près de X » (`viewer._organ_at_peak`), physio (`analyze`),
    contact (`measure_at`). None si aucune information d'organe."""
    if not any(k in lesion for k in ("organe", "physio", "contact")):
        return None
    org, phys, cont = lesion.get("organe"), lesion.get("physio"), lesion.get("contact")
    out = [(0, org or "hors organe physiologique")]
    if org:
        nom = org.split(" ", 1)[1] if org.startswith("dans ") else org[len("près de "):] if org.startswith("près de ") else ""
        if nom in PHYSIO_NOMS:
            out.append((LOC_DANS if org.startswith("dans ") else LOC_PRES, org))
    if phys:
        out.append((LOC_CONTACT, f"au contact : {phys}"))
    c = sorted(PHYSIO_NOMS & set(cont or ()))
    if c:
        out.append((LOC_CONTACT, "au contact : " + ", ".join(c)))
    return min(out, key=lambda t: t[0])


def score(lesion, ctx=None):
    """lesion : champs de `petscan.analyze` (suv_max, suv_mean, mtv_ml, sul_max, sul_peak, physio) et de `viewer` (organe) ou de
    `petscan.measure_at` (vol_ml, flags, contact). ctx (tout facultatif) : foie = SUL moyen de la référence foie (même unité
    que sul_max) ; hu = densité CT au pic (clé absente ou None : pas de CT) ; excretion = bool ; ganglion = bool (ganglion candidat à ≤ 10 mm,
    `nodes.node_at` ; absent : non évalué) ; suivi = {status
    ("valide"/"exclu"/None), dates (nb de dates mesurées), ref (présente à la référence)}.
    Retourne {score, brut, classe, criteres: [{nom, valeur, points}]} ; brut = somme des points (BASE comprise)."""
    ctx = ctx or {}
    cr = [{"nom": "base", "valeur": "", "points": BASE}]
    add = lambda nom, valeur, points: cr.append({"nom": nom, "valeur": valeur, "points": int(round(points))})
    flags = lesion.get("flags") or []
    loc = _loc(lesion)
    excr = bool(ctx.get("excretion") or "excrétion possible" in flags)
    debord = excr or (loc is not None and loc[0] < 0)  # près d'un organe physiologique, le SUVmax peut venir de l'organe

    foie, sm = ctx.get("foie"), lesion.get("sul_max", lesion.get("suv_max"))
    ctr = sm / foie if foie and sm is not None else None
    if ctr is not None:
        p = min(max((ctr - CONTRASTE_ZERO) * CONTRASTE_PAR_UNITE, CONTRASTE_MIN), CONTRASTE_MAX)
        add("contraste (SULmax / foie)", f"{ctr:.1f}".replace(".", ",") + (" ; bonus non retenu : débord possible" if debord and p > 0 else ""),
            min(p, 0) if debord else p)
    else:
        add("contraste (SULmax / foie)", NE + " (pas de référence foie)", 0)

    v = lesion.get("mtv_ml", lesion.get("vol_ml"))
    if v is None:
        add("volume", NE, 0)
    elif v < VOL_PETIT_ML and ctr is not None and ctr >= VOL_CONTRASTE and sm and (lesion.get("sul_peak") or 0) >= VOL_PIC_MIN * sm:
        add("volume", f"{v:.2f} ml".replace(".", ",") + " ; non pénalisé : contrastée, SULpeak / SULmax "
            + f"{lesion['sul_peak'] / sm:.2f}".replace(".", ",") + " (volume au seuil dépendant du seuil)", 0)
    else:
        add("volume", f"{v:.2f} ml".replace(".", ","), VOL_BRUIT if v < VOL_BRUIT_ML else VOL_PETIT if v < VOL_PETIT_ML
            else VOL_OK if v < VOL_GROS_ML else 0)
    if "volume limité à la fenêtre" in flags:
        add("volume limité à la fenêtre", "oui", VOL_FENETRE)

    mean = lesion.get("suv_mean")
    if mean:
        q = lesion["suv_max"] / mean
        spike = lesion["suv_max"] >= SPIKE_SUV and q >= SPIKE_Q
        add("pic isolé (SUVmax / SUVmean)", f"{q:.2f}".replace(".", ",") + (" ; bonus non retenu : pic focal intense" if spike else ""),
            0 if spike else PIC_NET_PTS if q >= PIC_NET else PIC_MOU_PTS if q >= PIC_MOU else PLATEAU_PTS)
        if spike:
            add("pic focal intense (excrétion ou artefact probable)", f"SUVmax {lesion['suv_max']:.1f}".replace(".", ","), SPIKE_PTS)
    else:
        add("pic isolé (SUVmax / SUVmean)", NE, 0)

    add("localisation", NE + " (organes non calculés)" if loc is None else loc[1], 0 if loc is None else loc[0])

    if excr:
        add("excrétion possible", "oui", EXCRETION)

    if lesion.get("exclu") in (EXCL_EDGE, EXCL_HEAD):
        add("zone exclue", lesion["exclu"], ZONE_EXCLUE)

    hu = ctx.get("hu")
    if hu is None:
        add("densité CT au pic", NE + " (pas de CT)", 0)
    else:
        add("densité CT au pic", f"{hu:.0f} HU", HU_AIR_PTS if hu < HU_AIR else HU_OS_PTS if hu > HU_OS
            else HU_TISSU_PTS if HU_TISSU[0] <= hu <= HU_TISSU[1] else 0)

    if ctx.get("ganglion") is not None:  # clé absente : ganglions candidats pas encore calculés (ou pas de CT)
        add("ganglion candidat au CT (≤ 10 mm)", "oui" if ctx["ganglion"] else "non", GANGLION_PTS if ctx["ganglion"] else 0)

    s = ctx.get("suivi")
    if s:
        if s.get("status") == "valide":
            add("validée par l'utilisateur", "oui", SUIVI_VALIDE)
        elif s.get("status") == "exclu":
            add("exclue par l'utilisateur", f"score plafonné à {EXCLU_MAX}", 0)
        n = s.get("dates") or 0
        add("persistance", f"{n} date(s)", min(max(n - 1, 0) * SUIVI_PAR_DATE, SUIVI_DATES_MAX))
        if s.get("ref"):
            add("présente à la référence", "oui", SUIVI_REF)

    brut = sum(c["points"] for c in cr)
    sc = min(max(brut, 0), 100)
    if s and s.get("status") == "exclu":
        sc = min(sc, EXCLU_MAX)
    return {"score": sc, "brut": brut, "classe": next(n for t, n in CLASSES if sc >= t), "criteres": cr}


def annotate(lesion, ctx=None):
    """Ajoute à lesion les champs pertinence, pertinence_classe, pertinence_detail (critères) ; renvoie lesion."""
    r = score(lesion, ctx)
    lesion.update(pertinence=r["score"], pertinence_classe=r["classe"], pertinence_detail=r["criteres"])
    return lesion
