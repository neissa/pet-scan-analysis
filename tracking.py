"""Suivi des lésions : où se trouve chaque lésion suivie sur une séance, et sa mesure (sans seuil global).

Extrait de viewer.py. Une seule règle de position, `origin_of` : le voxel exact d'une lésion sur la séance où elle a été
découverte ; ailleurs, `track` la recentre depuis son voxel de référence (décalage global ou rigide, raffiné sur le squelette)."""
import numpy as np

import relevance
from compare import refine_shift
from petscan import VOL_FLOOR_SUV, analyze, ct_diameter, measure_at, ureter_paths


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


NEW_SCAN, NEW_MAX = 100, 30  # nouvelles fixations : mesurées (par SUVmax décroissant), puis affichées (par pertinence)


def local_shift(ct_ref, ctv, shift, vox, spacing):
    """Décalage global raffiné autour du point vox (repère de référence) : squelette du CT dans ±80 mm (au-delà, trop loin pour
    guider la lésion), recherche à ±15 mm. Pas d'os assez proche (score < 0,5) ou pas de CT : décalage global inchangé."""
    d = tuple(int(s) for s in shift)
    if ct_ref is None or ctv is None:
        return d
    c = tuple(min(max(int(v), 0), n - 1) for v, n in zip(vox, ct_ref.shape))
    e, sc = refine_shift(ct_ref, ctv, (0, 0, 0), d, c, tuple(max(8, round(80 / s)) for s in spacing), step=1,
                         margin=max(1, round(15 / min(spacing))))
    return tuple(a + b for a, b in zip(d, e)) if sc >= 0.5 else d


def rigid_shift(rigid, shift, vox):
    """Décalage entier au point vox (repère de référence) : celui de la transformation rigide (M, off) de `refine_rigid`
    appliquée à ce point (p -> M p + off) si elle est retenue, sinon le décalage global `shift`."""
    if rigid is None:
        return tuple(int(s) for s in shift)
    v = np.asarray(vox, float)
    return tuple(int(round(d)) for d in rigid[0] @ v + rigid[1] - v)


def track(m, suv, spacing, factor=1.0, labels=None, shift=(0, 0, 0), ct_ref=None, ctv=None, thr=None, vmin=0.1, cache=None,
          ref_spacing=None, liver=None, rigid=None, tick=None, why=None, date=None, floor=VOL_FLOOR_SUV):
    """Mesure chaque lésion de la carte `m` à sa position mémorisée (indice de référence + décalage global `shift`, raffiné
    par lésion sur le squelette du CT à ±15 mm si les deux CT sont là), sans re-détection par seuil (`measure_at`).
    thr : propose aussi les nouvelles fixations (points >= thr d'au moins vmin ml, loin de toute lésion suivie).
    cache : {id: décalage raffiné}, réutilisé d'un appel à l'autre. ref_spacing : espacement de la grille de la référence s'il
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
    floor : plancher (SUV) du seuil de volume (`petscan.vol_floor`)."""
    tick = tick or (lambda step, f: None)
    why = why or (lambda p: None)
    ure = ureter_paths(labels, spacing) if labels is not None else []
    cache = {} if cache is None else cache
    rows = {}
    k = [a / b for a, b in zip(ref_spacing or spacing, spacing)]
    n = len(m["lesions"])
    for j, les in enumerate(m["lesions"]):
        tick(f"Mesure des lésions ({j + 1} sur {n})…", j / max(n, 1))
        origin = origin_of(les, date, date == m.get("ref_date"))
        if origin is not None:  # séance d'origine : le point découvert, exactement
            r = _with_ct(measure_at(suv, spacing, [int(v) for v in origin], factor, labels, ure, floor=floor), ctv, spacing)
            if r:
                r["peak"], r["shift"], r["dist_mm"] = [int(v) for v in origin], [0, 0, 0], 0.0
                r["flags"] += [w for w in [why(r["peak"])] if w]
            rows[les["id"]] = r
            continue
        vox = [v * s for v, s in zip(les["vox"], k)]
        if les["id"] not in cache:
            cache[les["id"]] = local_shift(ct_ref, ctv, rigid_shift(rigid, shift, vox), vox, spacing)
        r = _with_ct(measure_at(suv, spacing, [v + d for v, d in zip(vox, cache[les["id"]])], factor, labels, ure, floor=floor), ctv, spacing)
        if r:
            r["shift"] = [int(v) for v in cache[les["id"]]]
            r["flags"] += [w for w in [why(r["peak"])] if w]
        rows[les["id"]] = r
    new, total = [], 0
    if thr is not None:
        tick("Recherche des nouvelles fixations…", None)
        sp = np.array(spacing)
        # une lésion suivie couvre au moins 20 mm autour de son pic (davantage si elle est grosse)
        found = [(np.array(r["peak"]), max(20.0, 10 * (3 * (r["vol_ml"] or 0) / (4 * np.pi)) ** (1 / 3) + 10)) for r in rows.values() if r]
        for les in analyze(suv, float(np.prod(spacing)) / 1000, thr, spacing, factor, labels):
            p = np.array(les["peak"])
            if les["mtv_ml"] < vmin or any(np.linalg.norm((p - f) * sp) < rad for f, rad in found):
                continue
            total += 1
            if len(new) >= NEW_SCAN:  # shortcut: au-delà, comptées sans être mesurées ni dédoublonnées entre elles
                continue
            r = measure_at(suv, spacing, p, factor, labels, ure, floor=floor)
            new.append(relevance.annotate({**_vals(r), "peak": r["peak"], "exclu": why(r["peak"])}, {**(liver or {}), "hu": _hu_at(ctv, r["peak"])}))
            found.append((np.array(r["peak"]), 20.0))
    return rows, sorted(new, key=lambda n: (bool(n["exclu"]), -n["pertinence"])), total
