"""Suivi des lésions : où se trouve chaque lésion suivie sur une séance, et sa mesure (sans seuil global).

Extrait de viewer.py. Une seule règle de position, `origin_of` : le voxel exact d'une lésion sur la séance où elle a été
découverte ; ailleurs, `track` la recentre depuis son voxel de référence (décalage global ou rigide, raffiné sur le squelette)."""
import os
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import relevance
from compare import refine_shift
from petscan import VOL_FLOOR_SUV, _urinary_found, analyze, ct_diameter, measure_at, ureter_paths

_FILS = max(1, min(os.cpu_count() or 1, 8))  # fils des mesures de `track` (même borne que les lectures de petscan)


def origin_of(les, date, is_ref=False):
    """Voxel exact de la lésion `les` sur la séance de cette date : celui de son ajout (champ `seen`), ou son voxel mémorisé si
    c'est la séance de référence de la carte (`is_ref`). None : séance où elle n'a pas été découverte (position à déduire)."""
    return (les.get("seen") or {}).get(date) or (les["vox"] if date and is_ref else None)


def origin_info(les, ref_date=None):
    """(date, tranche) de la séance d'origine d'une lésion : tranche = n° de coupe axiale (à partir de 1) du voxel exact ;
    None si inconnue. La date est celle de la découverte (`seen`), à défaut la séance de référence de la carte."""
    seen = les.get("seen") or {}
    d = next(iter(seen), None) or ref_date
    p = origin_of(les, d, d == ref_date) if d else None
    return (d, int(p[0]) + 1) if p is not None else None


def _vals(r):
    """Ce qui est enregistré d'une mesure : des nombres et des drapeaux, jamais d'image. "ct" : diamètres au CT (RECIST),
    None sans CT ; absent des dates enregistrées avant leur mesure (« diamètre non enregistré »)."""
    return None if r is None else {k: r[k] for k in ("suv_max", "sul_max", "sul_peak", "vol_ml", "dist_mm", "flags", "contact", "ct")
                                   if k in r}


def _with_ct(r, ctv, spacing):
    """Ajoute à la mesure TEP r le diamètre au CT à son pic (`ct_diameter`)."""
    if r is not None:
        r["ct"] = ct_diameter(ctv, spacing, r["peak"], r.get("vol_ml"))
    return r


def _hu_at(ctv, peak):
    """Densité CT médiane (3 × 3 × 3 voxels) au pic, pour l'indice de pertinence ; None sans CT."""
    return None if ctv is None else float(np.median(ctv[tuple(slice(max(0, p - 1), p + 2) for p in peak)]))


REPRIS = ("organe", "exclu", "excretion", "pertinence", "pertinence_classe", "pertinence_proposition", "pertinence_detail")
NEW_SCAN, NEW_MAX = 100, 30  # nouvelles fixations : mesurées (par SUVmax décroissant), puis affichées (par pertinence)


def local_shift(ct_ref, ctv, shift, vox, spacing):
    """Décalage global raffiné autour du point vox (repère de ct_ref) : squelette du CT dans ±80 mm (au-delà, trop loin pour
    guider la lésion), recherche à ±15 mm. Pas d'os assez proche (score < 0,5) ou pas de CT : décalage global inchangé.
    Membre qui a bougé par rapport au tronc : os tout proche seul (±60 × 45 × 45 mm) cherché à ±45 mm, retenu seulement s'il
    s'ajuste nettement mieux (+0,1) : une côte ou une vertèbre voisine ne gagne que quelques centièmes."""
    d = tuple(int(s) for s in shift)
    if ct_ref is None or ctv is None:
        return d
    c = tuple(min(max(int(v), 0), n - 1) for v, n in zip(vox, ct_ref.shape))
    e, sc = refine_shift(ct_ref, ctv, (0, 0, 0), d, c, tuple(max(8, round(80 / s)) for s in spacing), step=1,
                         margin=tuple(max(1, round(15 / s)) for s in spacing))
    near = tuple(a + b for a, b in zip(d, e)) if sc >= 0.5 else d
    half = tuple(max(8, round(mm / s)) for mm, s in zip((60, 45, 45), spacing))
    score = refine_shift(ct_ref, ctv, (0, 0, 0), near, c, half, step=1, margin=1)[1]
    if score > 0.9:  # rien ne peut faire 0,1 de mieux
        return near
    e, sc = refine_shift(ct_ref, ctv, (0, 0, 0), d, c, half, step=1, margin=tuple(max(1, round(45 / s)) for s in spacing))
    return tuple(a + b for a, b in zip(d, e)) if sc >= max(0.6, score + 0.1) else near


def rigid_shift(rigid, shift, vox):
    """Décalage entier au point vox (repère de référence) : celui de la transformation rigide (M, off) de `refine_rigid`
    appliquée à ce point (p -> M p + off) si elle est retenue, sinon le décalage global `shift`."""
    if rigid is None:
        return tuple(int(s) for s in shift)
    v = np.asarray(vox, float)
    return tuple(int(round(d)) for d in rigid[0] @ v + rigid[1] - v)


def track(m, suv, spacing, factor=1.0, labels=None, shift=(0, 0, 0), ct_ref=None, ctv=None, thr=None, vmin=0.1, cache=None,
          ref_spacing=None, liver=None, rigid=None, tick=None, why=None, date=None, floor=VOL_FLOOR_SUV, det=None):
    """Mesure chaque lésion de la carte `m` à sa position mémorisée (indice de référence + décalage global `shift`, raffiné
    par lésion sur le squelette du CT, `local_shift`, si les deux CT sont là), sans re-détection par seuil (`measure_at`).
    thr : propose aussi les nouvelles fixations (points >= thr d'au moins vmin ml ou foyers nets (`relevance.vol_ok`), loin de toute lésion suivie).
    cache : {id: décalage raffiné}, réutilisé d'un appel à l'autre ; déjà rempli pour les lésions recalées depuis leur séance
    d'origine (`followup._depuis_origine`). ref_spacing : espacement de la grille de la référence s'il
    diffère (positions converties en mm sur l'espacement de cette séance, ct_ref déjà `resample`-é ; SUV mesurées sur la
    grille native, jamais interpolées). liver : références {foie, sang} de `relevance.score` (classe des nouvelles).
    rigid : (M, off) de `refine_rigid` si retenue, appliquée aux positions mémorisées (`rigid_shift`) : TEP jamais rééchantillonné.
    Retourne ({id: mesure ou None hors champ}, [nouvelles, par pertinence décroissante], nombre de nouvelles détectées) ;
    seules les NEW_SCAN plus intenses (SUVmax) sont mesurées et triées.
    tick(étape, fraction) : appelé entre deux lésions (progression ; peut lever Cancelled pour arrêter).
    date : date de cette séance : une lésion DÉCOUVERTE à cette date (champ `seen`, voxel exact de l'ajout ; ou voxel mémorisé pour les lésions
    de la 1re séance) est mesurée et placée à son point d'origine tel quel, sans décalage ; les autres sont recentrées depuis leur origine.
    why : `petscan.excluder` ; lésion suivie en zone exclue : raison ajoutée à ses drapeaux ; nouvelle fixation : champ
    « exclu », placée après les autres (signalée, jamais supprimée).
    floor : plancher (SUV) du seuil de volume (`petscan.vol_floor`).
    det : fixations déjà détectées à ce seuil et annotées (`followup._lesions`) : une nouvelle fixation en reprend organe et
    pertinence_* (même verdict que le tableau). Sans elles : `analyze`, puis classe d'après `liver` et la densité CT seules."""
    tick = tick or (lambda step, f: None)
    why = why or (lambda p: None)
    ure = ureter_paths(labels, spacing) if labels is not None else []
    urinary = _urinary_found(labels, spacing) if labels is not None else None  # une fois pour toutes les mesures
    cache = {} if cache is None else cache
    rows = {}
    k = [a / b for a, b in zip(ref_spacing or spacing, spacing)]
    n = len(m["lesions"])
    meas = lambda p: measure_at(suv, spacing, p, factor, labels, ure, floor=floor, urinary=urinary)
    at = []  # par lésion : (point de mesure, séance d'origine ?)
    ori = {les["id"]: origin_of(les, date, date == m.get("ref_date")) for les in m["lesions"]}
    pos = {les["id"]: [v * s for v, s in zip(les["vox"], k)] for les in m["lesions"] if ori[les["id"]] is None}
    todo = [i for i in pos if i not in cache]
    # Recentrages indépendants, sur plusieurs fils (la FFT libère le GIL) : mêmes décalages ; `tick` reste appelé lésion par lésion
    ex = ThreadPoolExecutor(_FILS)
    try:
        got = ex.map(lambda i: local_shift(ct_ref, ctv, rigid_shift(rigid, shift, pos[i]), pos[i], spacing), todo)
        for j, les in enumerate(m["lesions"]):
            tick(f"Mesure des lésions ({j + 1} sur {n})…", j / max(n, 1))
            i = les["id"]
            if ori[i] is not None:  # séance d'origine : le point découvert, exactement
                at.append(([int(v) for v in ori[i]], True))
                continue
            if i not in cache:
                cache[i] = next(got)
            at.append(([v + d for v, d in zip(pos[i], cache[i])], False))
    finally:
        ex.shutdown(cancel_futures=True)  # annulation : les recentrages pas encore lancés ne partent pas
    # Mesures indépendantes, sur plusieurs fils (scipy libère le GIL) : mêmes valeurs, ~3 fois plus vite sur 40 lésions réelles
    with ThreadPoolExecutor(_FILS) as ex:
        for les, (p, exact), r in zip(m["lesions"], at, ex.map(lambda a: _with_ct(meas(a[0]), ctv, spacing), at)):
            if r:
                r["pos"] = [int(round(v)) for v in p]  # point recalé, avant que la mesure ne se recentre sur le voxel le plus chaud : centre des vignettes
                if exact:
                    r["peak"], r["shift"], r["dist_mm"] = p, [0, 0, 0], 0.0
                else:
                    r["shift"] = [int(v) for v in cache[les["id"]]]
                r["flags"] += [w for w in [why(r["peak"])] if w]
            rows[les["id"]] = r
    new, total = [], 0
    if thr is not None:
        tick("Recherche des nouvelles fixations…", None)
        sp = np.array(spacing)
        # une lésion suivie couvre au moins 20 mm autour de son pic (davantage si elle est grosse)
        found = [(np.array(r["peak"]), max(20.0, 10 * (3 * (r["vol_ml"] or 0) / (4 * np.pi)) ** (1 / 3) + 10)) for r in rows.values() if r]
        near = lambda p: any(np.linalg.norm((p - f) * sp) < rad for f, rad in found)
        par_pic = det is not None and {tuple(les["peak"]): les for les in det}
        if det is None:
            det = analyze(suv, float(np.prod(spacing)) / 1000, thr, spacing, factor, labels, peak=False)
        # Mesurées d'avance sur plusieurs fils : les NEW_SCAN premières candidates loin des lésions suivies. La boucle garde sa
        # règle (candidate proche d'une nouvelle déjà retenue : écartée) et reprend ces mesures ; les rares suivantes se mesurent en série.
        ahead = [i for i, les in enumerate(det) if relevance.vol_ok(les, vmin) and not near(np.array(les["peak"]))][:NEW_SCAN]
        with ThreadPoolExecutor(_FILS) as ex:
            pre = dict(zip(ahead, ex.map(lambda i: meas(np.array(det[i]["peak"])), ahead)))
        for i, les in enumerate(det):
            p = np.array(les["peak"])
            if not relevance.vol_ok(les, vmin) or near(p):
                continue
            total += 1
            if len(new) >= NEW_SCAN:  # shortcut: au-delà, comptées sans être mesurées ni dédoublonnées entre elles
                continue
            r = pre[i] if i in pre else meas(p)
            n = {**_vals(r), "peak": r["peak"], "exclu": why(r["peak"])}
            if par_pic:  # la mesure se recentre à ≤ 12 mm : parfois sur le pic d'une autre fixation du tableau
                src = par_pic.get(tuple(r["peak"]), les)
                new.append({**n, "detection": src["peak"], **{k: src[k] for k in REPRIS if k in src}})
            else:
                new.append(relevance.annotate(n, {**(liver or {}), "hu": _hu_at(ctv, r["peak"])}))
            found.append((np.array(r["peak"]), 20.0))
    return rows, sorted(new, key=lambda n: (bool(n["exclu"]), -n["pertinence"])), total
