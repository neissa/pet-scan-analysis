"""Suivi des lésions, vignettes, avis, rapport PDF et carte patient : fonctions sur l'état du serveur (`state`), sans requête HTTP."""

import base64
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import calc_cache
import methods
import relevance
import store
from compare import estimate_shift, refine_rigid, resample, same_grid
from export_pdf import PDF_LESIONS_MAX, PDF_SESSIONS_MAX, _f2, build_followup_pdf
from method_recist import mark_node
from nodes import node_at
from organs import BONES
from petscan import URINARY, _seg_dist, _urinary_found, analyze, blood_pool_reference, excluder, measure_at, ureter_paths, vol_floor
from render import CMAPS, _add_b, _organ_at_peak, thumb_png
from series import _pid
from totalseg import shown
from thumbs import _THUMBS, _THUMBS_LOCK, _full_crop, _same_folder, _thumb_put, series_crop, series_thumb, thumb_crop
from tracking import _FILS, NEW_MAX, _hu_at, _vals, _with_ct, local_shift, origin_info, origin_of, rigid_shift, track


def _where(org, spacing, peak):
    """Organe d'un point (« dans X », « près de X »), avec les noms de la méthode qui a produit les organes `org`."""
    lab, names, bones = shown(org)
    return _organ_at_peak(lab, spacing, peak, names=names, bones=bones)


def to_mm(vox, origin, spacing):
    """Indice (z,y,x) -> coordonnées DICOM (x, y, z) en mm ; origin = (z0, y0, x0) en mm, None (démo) = 0."""
    o = origin or (0.0, 0.0, 0.0)
    return [o[2] + vox[2] * spacing[2], o[1] + vox[1] * spacing[1], o[0] + vox[0] * spacing[0]]


NO_REF = "Référence introuvable : elle a peut-être été supprimée. Choisissez-en une autre dans la liste de l'onglet Suivi."


def _vmax(req):
    """Fenêtre SUV de l'image affichée (curseur de la page), None si absente ou invalide : alors la fenêtre commune des vignettes."""
    try:
        return min(max(float(req["vmax"]), 0.5), 100.0)
    except (KeyError, TypeError, ValueError):
        return None


def _view(req):
    return "coronal" if isinstance(req, dict) and req.get("view") == "coronal" else "axial"


def _cmap(req, default="hot"):
    """Palette demandée par la page (la même que les images affichées), si elle est connue ; sinon `default`."""
    c = req.get("cmap") if isinstance(req, dict) else None
    return c if c in CMAPS else default


def _session(state, vol):
    """(organes ou None, date de l'examen, message d'erreur) de la séance courante, pour mesurer aux positions mémorisées."""
    org = state.organs
    if vol[2] is not None and org is None:  # sans organes, l'urine de la vessie et des reins ne serait pas écartée
        if state.org_failed is vol:
            return None, None, "Organes indisponibles sur cette séance (segmentation impossible) : suivi refusé, l'urine ne serait pas écartée. Essayez une autre série CT."
        return None, None, "Segmentation des organes en cours : réessayez dans quelques secondes."
    date = vol[3].get("Date de l'examen")
    if not date:
        return None, None, "Date de l'examen absente des fichiers DICOM : le suivi en a besoin. Ouvrez une séance qui la contient."
    return (org[0] if org else None), date, None

def _why(state, vol, labels, q):
    """`petscan.excluder` réglé par la page : edge (mm, défaut 5, 0 = désactivé), head=1 (tête, head_mm si pas de
    cerveau segmenté), bone=1 (moelle osseuse) et spleen=1 (rate), pegfilgrastim."""
    return excluder(vol[0].shape, vol[1], labels, float(q.get("edge", 5)), q.get("head") == "1", q.get("bone") == "1", q.get("spleen") == "1",
                    float(q.get("head_mm", 0)), state._body_of(vol) if q.get("head") == "1" and not float(q.get("head_mm", 0)) and vol[2] is not None else None)


def _site(suv, spacing, labels, factor):
    """Fonction fixation -> {orl, perinee, os, moelle} : sites où une fixation normale ou réactionnelle est habituelle, repérés
    d'après les os, les poumons et la vessie segmentés (un repère absent : site jamais déclaré)."""
    sp, s2 = np.array(spacing), labels[::2, ::2, ::2]
    rachis, vessie = s2 == 16, np.flatnonzero((s2 == 8).any(axis=(1, 2)))
    poumons = np.flatnonzero(np.isin(s2, (1, 2)).any(axis=(1, 2)))
    moelle = float(np.median(suv[::2, ::2, ::2][rachis])) * factor if rachis.any() else None
    axe = {int(z): 2 * float(np.median(np.flatnonzero((s2[z] == 16).any(axis=0)))) for z in np.flatnonzero(rachis.any(axis=(1, 2)))}
    boule = lambda p, mm: tuple(slice(max(0, int(c) - r), max(0, int(c) + r + 1)) for c, r in zip(p, np.ceil(mm / sp).astype(int)))

    def site(l):
        p = l["peak"]
        if not axe:
            return {"orl": False, "perinee": False, "os": False, "moelle": None}
        mid = axe[min(axe, key=lambda z: abs(2 * z - p[0]))]  # ligne médiane : rachis de la coupe la plus proche
        dx, au_pic = (p[2] - mid) * sp[2], int(labels[tuple(p)])
        b = boule((p[0], p[1], round(2 * mid - p[2])), 12)  # côté opposé (amygdales, glandes salivaires), sans cerveau ni os
        jumeau = suv[b][~np.isin(labels[b], (9, *BONES))]
        orl = bool(poumons.size and p[0] > 2 * poumons[-1] and au_pic not in (9, 16, 17, 18) and (
            abs(dx) <= 25 or jumeau.size > 0 and l["suv_max"] <= 1.5 * float(jumeau.max())))
        perinee = bool(vessie.size and 0 < (2 * vessie[0] - p[0]) * sp[0] <= 150 and au_pic not in BONES and abs(dx) <= 40)
        os_ = not orl and not perinee and bool(np.isin(labels[boule(p, 4)], BONES).any())
        return {"orl": orl, "perinee": perinee, "os": os_, "moelle": moelle}
    return site


def _contraste(suv, sp, p):
    """SUV du pic sur le SUV médian entre 15 et 30 mm autour (air exclu) ; None si rien à comparer."""
    lo, hi = (np.array(p) + s * np.ceil(30 / sp).astype(int) for s in (-1, 1))
    b = tuple(slice(max(0, a), z + 1) for a, z in zip(lo, hi))
    v = suv[b]
    d2 = sum(((np.arange(n) + s.start - c) * h).reshape([-1 if i == k else 1 for i in range(3)]) ** 2 for k, (n, s, c, h) in enumerate(zip(v.shape, b, p, sp)))
    fond = v[(d2 > 15 ** 2) & (d2 < 30 ** 2) & (v > 0.05)]
    return float(suv[tuple(p)] / np.median(fond)) if fond.size else None


def _sarcome(patient):
    """Vrai si la carte du patient porte le type de cancer « dsrct » : seul cas où l'expert sarcome abdominal de `relevance` s'active."""
    try:
        key = store.patient_key(patient or {})
        return ((key and store.load_map(key) or {}).get("analyse") or {}).get("cancer") == "dsrct"
    except (store.Locked, OSError, ValueError):  # données verrouillées ou carte illisible : règles communes
        return False


def _ctx(state, vol, q=None):
    """Contexte commun de `relevance.score` (tableau, nouvelles fixations, décisions) : (ctx, note). ctx(fixation) = entrées
    {foie, sang, hu, excretion, ganglion, orl, perinee, os, moelle, contraste} ; note(fixation) pose sur elle organe, exclu, excretion et pertinence_*.
    fixation : au moins peak et suv_max ; q : zones exclues (`_why`)."""
    (suv, spacing, ctv), org, sp = vol[:3], state.organs, np.array(vol[1])
    labels = org[0] if org is not None else None
    refs, why = _refs(state, vol, labels), _why(state, vol, labels, q or {})
    ure = ureter_paths(labels, spacing) if labels is not None else []
    urinary = labels is not None and _urinary_found(labels, spacing)
    nd = state.nodes_of(vol, labels, compute=False) if labels is not None else None  # sans attendre leur calcul
    h, sarcome = [int(np.ceil(50 / s)) for s in spacing], (q or {}).get("carte", True) and _sarcome(vol[3])
    site = _site(suv, spacing, labels, state.sul["factor"]) if labels is not None else lambda l: {}

    def excretion(p, vmax):  # même règle que le drapeau « excrétion possible » de `petscan.measure_at` (20 mm, 20 SUV, 50 mm)
        if labels is None:
            return vmax > 20
        lo = [max(0, c - k) for c, k in zip(p, h)]
        uri = np.argwhere(np.isin(labels[tuple(slice(l, c + k + 1) for l, c, k in zip(lo, p, h))], URINARY))
        du = float(np.sqrt((((uri + lo - p) * sp) ** 2).sum(axis=1).min())) if uri.size else np.inf
        return bool(du < 20 or vmax > 20 and (du < 50 or not urinary) or any(_seg_dist(np.array(p) * sp, a, b) < 20 for a, b in ure))

    def ctx(l):
        return {**refs, "hu": _hu_at(ctv, l["peak"]), "excretion": excretion(l["peak"], l["suv_max"]), **site(l),
                **({} if nd is None else {"ganglion": node_at(nd, l["peak"], spacing) is not None}),
                **({"contraste": _contraste(suv, sp, l["peak"])} if sarcome else {})}

    def note(l):
        if labels is not None:
            l["organe"] = _where(org, spacing, l["peak"])
        l["exclu"], c = why(l["peak"]), ctx(l)
        l["excretion"] = c["excretion"]
        return relevance.annotate(l, c)
    return ctx, note

def _sur_grille(ct, sp, spacing):
    """CT d'espacement sp ramené à `spacing` (même origine) ; None sans CT."""
    return ct if ct is None or same_grid(sp, spacing) else resample(ct, sp, spacing, order=1, fill=-1000)

def _origine(state, m, l, patient):
    """(séance de la liste, voxel) où la lésion a été découverte, si ce n'est pas la référence et que son CT est lisible ; sinon None."""
    seen = l.get("seen") or {}
    if m["ref_date"] in seen:
        return None
    pool = {s["date"]: s for s in state.series.ready() if s["folder"] and s.get("ct") is not None and s["pid"] == _pid(patient)}
    return next(((pool[d], p) for d, p in seen.items() if d in pool), None)

def _depuis_origine(state, m, vol, f, ori, tick):
    """Recalage propre de chaque lésion de `ori` {id: `_origine`}, de sa séance d'origine vers la séance affichée, ajouté à
    f["cache"] : son voxel de référence n'est qu'une position déduite, fausse de 1 à 2 cm sur un membre, qui ne sert ici que de départ."""
    spacing, ctv = np.array(vol[1]), vol[2]
    todo = [l for l in m["lesions"] if l["id"] in ori and l["id"] not in f["cache"]]
    for s in {ori[l["id"]][0]["id"]: ori[l["id"]][0] for l in todo}.values():  # un seul CT d'origine en mémoire à la fois
        step = f"Recalage des lésions découvertes le {s['date']}…"
        tick(step)
        ct = (s.get("full") or {}).get("ct")
        if ct is None:
            garde = state._refct  # le CT de la référence reste celui gardé par `ref_ct`
            ct = state.ref_ct(s["folder"], lambda p: tick(step, p))
            state._refct = garde
        ct = _sur_grille(ct, s["spacing"], vol[1])
        if ct is None:
            continue

        def un(l):
            p = np.array(l["vox"]) * (m.get("spacing") or vol[1]) / spacing
            o = np.array(ori[l["id"]][1]) * s["spacing"] / spacing
            d = np.rint(p + rigid_shift(f["rigid"], f["shift"], p) - o).astype(int)
            return tuple(int(v) for v in np.rint(o + local_shift(ct, ctv, d, o, vol[1]) - p))
        ls = [l for l in todo if ori[l["id"]][0] is s]
        with ThreadPoolExecutor(_FILS) as ex:
            for l, d in zip(ls, ex.map(un, ls)):
                f["cache"][l["id"]], f["vox"][l["id"]] = d, [*l["vox"], s["date"], *ori[l["id"]][1]]

def _follow(state, vol, key, thr, vmin, q=None):
    """Applique la carte de référence `key` à la séance courante (recalage puis mesure de chaque lésion mémorisée)."""
    m = store.load_map(key)
    if not m:
        return {"error": NO_REF}
    suv, spacing, ctv, patient, folder = vol
    labels, date, err = _session(state, vol)
    if err:
        return {"error": err}
    def tick(step, frac=None):  # étape affichée par /fstatus ; point d'annulation coopératif (/cancel?what=follow)
        state.check("follow")
        state.ftask = {"step": step, "progress": frac}

    f = state.follow
    sp_ref = tuple(m.get("spacing") or spacing)
    regrid = not same_grid(sp_ref, spacing)
    # Recalage gardé dans le cache disque de la séance (séance + CT choisi + référence) : à la réouverture, le suivi se réapplique
    # sans relire le CT de référence. La clé ne contient pas le pseudonyme local du patient : un recalage fait sur un autre
    # appareil est repris avec les séances copiées. Le décalage d'une lésion n'est repris que s'il vient du même voxel de
    # référence et du même point d'origine ; une lésion ajoutée ou replacée depuis est seule recentrée (recalage global gardé, CT
    # relu pour elle). Calculé depuis la référence faute de séance d'origine dans la liste, il est refait quand elle y est.
    fp_ref = calc_cache.fingerprint(m.get("folder"))
    ck = calc_cache.align_key(state.fp(folder, (state.cts or {}).get("uid")), fp_ref) if date != m["ref_date"] else None
    les = {l["id"]: l for l in m["lesions"]}
    ori = {i: o for i, l in les.items() if ctv is not None and origin_of(l, date, date == m["ref_date"]) is None
           and (o := _origine(state, m, l, patient))}
    if not (f and f["key"] == key and f["vol"] is suv):
        hit = calc_cache.load_follow(folder, ck)
        f = hit and {"key": key, "vol": suv, "ct_ref": None, "disk": True, "saved": hit["vox"], **hit}
    if f:
        bon = lambda l, v: v[:3] == l["vox"] and ((l.get("seen") or {}).get(v[3]) == v[4:] if len(v) > 3 else l["id"] not in ori)
        f["vox"] = {i: v for i, v in f["vox"].items() if i in les and bon(les[i], v)}
        f["cache"] = {i: d for i, d in f["cache"].items() if i in f["vox"]}

    def ref_ct():  # CT de la référence, sur l'espacement de cette séance (même origine)
        tick("Lecture du CT de la référence…")
        c = state.ref_ct(m["folder"], lambda p: tick("Lecture du CT de la référence…", p)) if ctv is not None and m.get("folder") else None
        return _sur_grille(c, sp_ref, spacing)
    if f is None:  # recalage global une seule fois par séance et par référence
        ct_ref = rig = rinfo = None
        if date == m["ref_date"]:
            shift, score, method = (0, 0, 0), None, "séance de référence"
        else:
            ct_ref = ref_ct()
            if ct_ref is not None:
                tick("Recalage sur le squelette (CT)…")
                shift, score = estimate_shift(ct_ref, ctv)
                tick("Recalage fin (rotation)…")
                method = "squelette (CT)"
                rig, rinfo = refine_rigid(ct_ref, ctv, shift, spacing)  # retenue seulement si nettement meilleure
                rig = rig if rinfo["use"] else None
            else:  # dossier de référence absent ou sans CT : coordonnées DICOM seules
                o_ref, o_cur = m.get("origin") or (0, 0, 0), state.origin or (0, 0, 0)
                shift, score = tuple(round((a - b) / s) for a, b, s in zip(o_ref, o_cur, spacing)), None
                method = "coordonnées DICOM (CT de référence indisponible)"
        f = {"key": key, "vol": suv, "shift": tuple(int(s) for s in shift), "score": score, "method": method,
             "ct_ref": ct_ref, "cache": {}, "vox": {}, "rigid": rig, "rigid_info": rinfo}
    _depuis_origine(state, m, vol, f, ori, tick)
    if f["ct_ref"] is None and f.get("disk") and any(origin_of(l, date, False) is None and l["id"] not in f["cache"] for l in m["lesions"]):
        f["ct_ref"] = ref_ct()
    det = None
    if thr is not None:  # nouvelles fixations : mêmes détections et même contexte que le tableau
        last = getattr(state, "les_last", None)
        if last and last[0] is suv and abs(last[1] - thr) < 0.0051:  # la page envoie le seuil affiché (2 décimales) : celui du tableau
            thr = last[1]
        tick("Recherche des nouvelles fixations…")
        det = _lesions(state, vol, thr, q)
    rows, new, total = track(m, suv, spacing, state.sul["factor"], labels, f["shift"], f["ct_ref"], ctv, thr, vmin, f["cache"],
                             sp_ref if regrid else None, _refs(state, vol, labels), f["rigid"], tick,
                             why=_why(state, vol, labels, q or {}), date=date, floor=_floor(state, vol, labels), det=det)
    state.check("follow")  # annulé à la toute fin : le suivi précédent reste en place
    f["vox"] = {i: f["vox"].get(i, list(les[i]["vox"])) for i in f["cache"]}
    if ck and f.get("saved") != f["vox"]:
        calc_cache.save_follow(folder, ck, f, f["vox"])
        f["saved"] = f["vox"]
    kept = []
    for n in new:  # décision du lecteur à cette date : « écartée » n'est plus proposée, « à revoir » reste dans la liste, marquée
        x = _decidee(m, date, n["peak"], spacing)
        llm = x and x.get("source") == "pilote"
        if llm:  # décision d'un LLM : la fixation reste à décider par le lecteur, avec cette mention
            n["pilote"] = x["verdict"]
        elif x and x.get("verdict") == "revoir":
            n["decision"] = "revoir"
        if not x or llm or "decision" in n:
            kept.append(n)
    new, total = kept, total - (len(new) - len(kept))
    for n in new:  # second avis IA déjà reçu sur cette séance (avis_ia) : réaffiché tel quel, sans effet sur l'ordre ni sur les totaux
        if tuple(n["peak"]) in f.get("ia", ()):
            n["ia"] = f["ia"][tuple(n["peak"])]
    _memoire(state, vol, m, date, new[:NEW_MAX], f, thr)
    f.update(rows=rows, date=date, new=new, det=det, q=q)  # new, det, q : ce que le lecteur a sous les yeux quand il décide (`_juge`)
    state.follow = f  # seulement une fois complet : une annulation laisse le suivi précédent intact
    # chaque « Appliquer le suivi » refait la capture de chaque lésion à cette date, tout de suite (sans attendre que la page les demande :
    # elle peut avoir changé de séance entre-temps)
    _thumb_put(key, date, {i: thumb_crop(suv, ctv, spacing, r.get("pos", r["peak"]), r["suv_max"]) for i, r in rows.items() if r}, rows)
    mm, ri = (lambda sp: " × ".join(f"{v:.2f}".replace(".", ",") for v in sp)), f["rigid_info"]
    warn = (f"Grille différente de la référence ({mm(sp_ref)} → {mm(spacing)} mm) : CT de référence rééchantillonné "
            "(linéaire) pour le recalage et positions converties en mm ; SUV mesurées sur la grille native de cette séance "
            "(non interpolées), mais SUVmax et volume dépendent de la taille du voxel (volume partiel)") if regrid else None
    return {"warning": warn, "date": date, "ref_date": m["ref_date"], "shift_mm": [round(s * v, 1) for s, v in zip(f["shift"], spacing)],
            "score": f["score"], "method": f["method"], "unit": state.sul["unit"], "new": new[:NEW_MAX], "new_total": total,
            "rows": {k: r and {**_vals(r), "peak": r["peak"], "shift": r["shift"], "pos": r.get("pos", r["peak"])} for k, r in rows.items()},
            "rigid": ri and {"before": round(ri["before"], 3), "after": round(ri["after"], 3), "applied": f["rigid"] is not None,
                             "angles": [round(a, 1) for a in ri["angles"]], "shift_mm": [round(v, 1) for v in ri["shift_mm"]]}}

def _memoire(state, vol, m, date, new, f, thr):
    """Ce que les autres séances disent des nouvelles fixations affichées, sans toucher à leur classe ni en retirer une :
    « déjà écartée » par le lecteur à une autre date, à ≤ 15 mm du même point (l'appli propose alors d'écarter) ; « persistance » :
    dates de la liste des séances où ce point atteint le seuil `thr` (information seule)."""
    spacing = np.array(vol[1])
    deja = []  # (position sur cette séance, date) : par le recalage de la référence, comme une lésion suivie
    for x in m.get("ignores", []):
        rv = x.get("ref_vox") or (x["vox"] if x["date"] == m["ref_date"] else None)
        if x["date"] != date and x.get("verdict", "ecarter") == "ecarter" and x.get("source") != "pilote" and rv:  # un LLM n'est pas le lecteur
            p = np.array(rv) * (m.get("spacing") or vol[1]) / spacing
            deja.append((p + rigid_shift(f["rigid"], f["shift"], p), x["date"]))
    se = state.series
    r, affichee = se.ref(), se.displayed(vol[4])
    calee = lambda s: s is r or bool(s.get("T")) and s["T"][0] == r["id"]  # sinon grilles superposées : le point n'est pas le même
    for n in new:
        dates = [d for p, d in deja if np.linalg.norm((p - n["peak"]) * spacing) <= 15]
        cr = []
        if dates:
            cr.append({"nom": "déjà écartée", "valeur": "le " + max(dates, key=store.date_key), "effet": ""})
            n["pertinence_proposition"] = "ecarter"
        vues = {}
        for s, v, _ in _point_history(state, vol, n["peak"]) if affichee and calee(affichee) else []:
            if v is not None and s["date"] and calee(s):
                vues[s["date"]] = vues.get(s["date"], False) or v >= thr
        if len(vues) > 1:
            k = sum(vues.values())
            cr.append({"nom": "persistance", "valeur": f"présente à {k} date{'s' if k > 1 else ''} sur {len(vues)}", "effet": ""})
        n["pertinence_detail"] = n["pertinence_detail"] + cr  # copie : la liste est celle du tableau

def _lesions(state, vol, thr, q=None):
    """Points de fixation de la séance A au seuil `thr` (SUV) : organe, classe de pertinence ; sans la séance B.
    q : zones exclues (`_why`) : lésion signalée (champ « exclu ») et non retenue par défaut (valide False)."""
    suv, spacing = vol[:2]
    org = state.organs  # organes pas encore calculés : pas de champs « organe » ni « physio »
    # `analyze` (1 à 5 s) ne dépend que du volume, du seuil, des organes et du facteur SUL : les réglages de zones exclues ou le
    # volume minimum, qui relancent /lesions à chaque frappe, la réutilisent (copie : les champs ajoutés ensuite ne s'y accumulent pas)
    ck = (id(suv), round(float(thr), 4), id(org[0]) if org is not None else None, state.sul["factor"])
    hit = state._les_cache.get(ck)
    if hit is None:
        hit = analyze(suv, float(np.prod(spacing)) / 1000, thr, spacing, state.sul["factor"], org[0] if org is not None else None)
        state._les_cache = {**dict(list(state._les_cache.items())[-5:]), ck: (suv, org, hit)}  # garde suv et org : leurs id restent valides
        hit = state._les_cache[ck]
    les = [dict(l) for l in hit[2]]
    note = _ctx(state, vol, q)[1]
    for lesion in les:
        if note(lesion)["exclu"]:
            lesion["valide"] = False
    return les

def _ia_lignes(state, org, suv, thr, les):
    """Le tableau `les` de la requête (jamais `les_last` relu : un autre /lesions a pu le remplacer) tel qu'il part à la page : chaque ligne avec le second avis IA (avis_ia) déjà reçu pour son
    pic, gardé dans `state.ia_tab` tant que le tableau porte sur la même séance, le même seuil et les mêmes organes. Copies :
    `les_last` (PDF, décisions) ne porte jamais l'avis ; « désaccord » est relu contre la proposition affichée."""
    t = state.ia_tab
    if not (t and t["vol"] is suv and t["thr"] == thr and t["org"] is org):
        t = state.ia_tab = {"vol": suv, "thr": thr, "org": org, "avis": {}}
    avis = lambda l: t["avis"].get(tuple(l["peak"]))
    return [{**l, "ia": {**a, "desaccord": {a["proposition"], l["pertinence_proposition"]} == {"suivre", "ecarter"}}} if (a := avis(l)) else l for l in les]

def _suivis_tableau(state, vol, les):
    """{pic: n° de lésion} des points du tableau `les` qui sont des lésions suivies : pour chaque position connue sur la séance affichée (pic du suivi
    appliqué, sinon point d'origine ou pic enregistré à cette date), le point le plus proche s'il est à ≤ 10 mm, comme la colonne
    « Réf. » de la page (`matchRefs`). Vide sans carte."""
    f = state.follow
    f = f if f and f["vol"] is vol[0] and "rows" in f else None
    key = f["key"] if f else store.patient_key(vol[3])
    m = key and store.load_map(key)
    if not m or not les:
        return {}
    date, pics, out = vol[3].get("Date de l'examen"), np.array([l["peak"] for l in les]), {}
    vals = (m["dates"].get(date) or {}).get("values") or {}
    for l in m["lesions"]:
        p = ((f["rows"].get(l["id"]) if f else None) or {}).get("peak") or origin_of(l, date, date == m["ref_date"]) or (vals.get(l["id"]) or {}).get("peak")
        if p:
            d = np.linalg.norm((pics - p) * vol[1], axis=1)
            if d.min() <= 10:
                out[tuple(les[int(d.argmin())]["peak"])] = l["id"]
    return out

def _pilote_fixations(state, vol, thr, q):
    """Fixations de la séance affichée pour le pilote (pilote.py) : liste blanche de champs, avec la lésion suivie et la décision
    déjà prise au même point ; volume minimum q["vmin"] appliqué ici, car « foyer net » trahirait le type de cancer. Ne touche pas à `les_last` : le tableau de la page, le PDF et le second avis IA restent les siens."""
    tous = _lesions(state, vol, thr, q)
    les = [l for l in tous if relevance.vol_ok(l, float(q.get("vmin", 0)))]
    suivis, date = _suivis_tableau(state, vol, les), vol[3].get("Date de l'examen")
    key = store.patient_key(vol[3])
    m = key and store.load_map(key)
    out = []
    for l in les:
        x = _decidee(m, date, l["peak"], np.array(vol[1])) if m else None
        out.append({"point": l["peak"], "suv_max": l["suv_max"], "sul_peak": l.get("sul_peak"), "volume_ml": l["mtv_ml"], "organe": l.get("organe"),
                    "score": l["pertinence"], "classe": relevance.CLASSES[l["pertinence_classe"]],
                    "proposition": l["pertinence_proposition"], "excretion_possible": l["excretion"],
                    "zone_exclue": l["exclu"], "suivie": suivis.get(tuple(l["peak"])), "decision": x and x.get("verdict", "ecarter"),
                    "decision_par": x and ("pilote" if x.get("source") == "pilote" else "lecteur")})
    return {"fixations": out, "sous_le_volume_min": len(tous) - len(les)}

def _liver(state, vol, labels):
    """Référence foie (`liver_reference`) ; None sans organes ou sans foie exploitable."""
    try:
        return (labels is not None and state.liver_ref(vol[0], labels, vol[1])) or None
    except Exception:
        return None

def _refs(state, vol, labels):
    """Références de `relevance.score` : {foie, sang} = {mean, sd} en SUL, None si introuvables."""
    try:
        sang = None if labels is None else blood_pool_reference(vol[0], labels, vol[1], state.sul["factor"])
    except Exception:
        sang = None
    return {"foie": _liver(state, vol, labels), "sang": sang}

def _floor(state, vol, labels):
    """Plancher (SUV) du seuil de volume des lésions suivies sur cette séance."""
    return vol_floor(_liver(state, vol, labels), state.sul["factor"])

def _cond(state, vol, labels):
    """Conditions de la séance enregistrées avec ses mesures (comparabilité des dates) : en-têtes d'acquisition sans
    identité, unité (SUL ou repli SUV) et référence foie (moyenne, écart-type)."""
    try:
        ref = labels is not None and state.liver_ref(vol[0], labels, vol[1])
    except Exception:
        ref = None
    return {"acq": {k: vol[3][k] for k in ("Activité injectée", "Poids", "Incorporation", "Machine", "Reconstruction") if k in vol[3]},
            "unit": state.sul["unit"], "liver": {"mean": ref["mean"], "sd": ref["sd"]} if ref else None}

def _pool_ok(state, m, folder):
    """Séance affichée ET référence de la carte prêtes dans la liste de séances (alignement connu)."""
    se, r = state.series, state.series.ref()
    return r is not None and r["status"] == "ready" and se.displayed(m.get("folder")) is not None and se.displayed(folder) is not None

def _avis_dates(state, vol, key):
    """(carte `key` ou None, {date: mesures} chronologique) : dates enregistrées, plus cette séance si le suivi y est
    appliqué sans être enregistré (marquée provisoire)."""
    m = store.load_map(key)
    if not m:
        return None, {}
    dates = dict(m["dates"])
    f = getattr(state, "follow", None)  # absent tant qu'aucune séance n'est chargée
    if vol and f and f["key"] == key and f["vol"] is vol[0] and "rows" in f and f["date"] not in dates:
        labels = state.organs[0] if state.organs else None
        dates[f["date"]] = {"values": {k: _vals(r) for k, r in f["rows"].items()}, **_cond(state, vol, labels), "provisoire": True,
                            "spacing": list(vol[1])}  # contrôle de grille de methods.avis appliqué aussi à cette séance
    return m, {d: dates[d] for d in sorted(dates, key=store.date_key)}

def _avis(state, vol, key, methode=None, anonyme=False):
    """Avis de la méthode choisie pour la carte `key` (voir `_avis_dates`) ; methode : une autre, sans l'enregistrer."""
    m, dates = _avis_dates(state, vol, key)
    if not m:
        return {"error": NO_REF}
    if anonyme:
        m, dates = _sans_texte(m, dates)
    if methode:
        m = {**m, "analyse": methods.choose((m.get("analyse") or {}).get("cancer", "general"), methode)}
    return methods.avis(m, dates)

def _sans_texte(m, dates):
    """(carte, dates) sans texte libre, pour un avis lisible hors de l'appareil (pilote.py) : lésions nommées par leur numéro, textes
    limités au vocabulaire de l'export (`store._pseudo`), machine et reconstruction (en-têtes DICOM) remplacées par un rang."""
    rangs = {}

    def rang(k, v):
        r = rangs.setdefault(k, {})
        return r.setdefault(v, f"n° {len(r) + 1}")

    def mesure(v):  # raison d'un diamètre CT non fiable : retirée par `_pseudo`, sans elle la mesure passerait pour fiable
        return v and {**store._pseudo(v), **({"ct": {"why": "mesure CT non fiable"}} if (v.get("ct") or {}).get("why") else {})}
    out = {d: {**store._pseudo(e), "values": {i: mesure(v) for i, v in e["values"].items()},
               "acq": {**store._pseudo(e.get("acq") or {}), **{k: rang(k, v) for k, v in (e.get("acq") or {}).items() if k in ("Machine", "Reconstruction")}}}
           for d, e in dates.items() if store._DATE.match(d)}
    return {**store._pseudo({k: v for k, v in m.items() if k != "folder"}), "lesions": [{**store._pseudo(l), "name": l["id"]} for l in m["lesions"] if store._TXT["id"].match(l["id"])]}, out

# --- rapport PDF du suivi (POST /followup.pdf) : construit sans identité à partir de la carte et de l'avis ---
def _followup_pdf(state, req, vol):
    """(octets du PDF, None) ou (None, message d'erreur)."""
    key = str(req["key"])
    m, dates = _avis_dates(state, vol, key)
    if not m:
        return None, NO_REF
    return build_followup_pdf(m, methods.avis(m, dates), _retro(state, m, key, dates, vol), _thumb_sheet(state, vol, key, _cmap(req), _vmax(req), _view(req))), None

def _pic_mesure(m, l, date, is_ref):
    """Voxel du pic MESURÉ (`measure_at`, organes physiologiques exclus) de la lésion sur la séance de cette date, ou None :
    celui noté quand le lecteur y a choisi un point (champ `pic` : définition, ajout, « replacer ici ») ; carte d'avant ce champ :
    son voxel mémorisé, sur la séance de référence où elle a été découverte. None pour un voxel ramené par le recalage."""
    p = (l.get("pic") or {}).get(date)
    return p or (l["vox"] if is_ref and l.get("since", m["ref_date"]) == m["ref_date"] else None)


def _srs_reads(state, m):
    """{date: (séance de la liste, {id: (SUVmax d'affichage, voxel réduit, position en voxels pleins, position connue) ou
    (None, None, position, connue)})} : lésions retenues de la carte relues dans chaque séance prête de la liste, enregistrée
    dans la carte ou non (vignettes côte à côte de toutes les séances ; `_retro` n'en lit que les dates de la carte). SUVmax lu
    à 1 voxel près au pic mesuré quand il est connu (`_pic_mesure` : un point cliqué à quelques mm du pic n'est pas sous-estimé,
    et un organe physiologique voisin plus chaud n'est pas lu), sinon à ≤ 12 mm de la position. Seulement si la séance de
    référence de la carte (même dossier) est dans la liste ; sinon {}."""
    se = state.series
    r = se.ref()
    if r is None or r["status"] != "ready" or se.displayed(m.get("folder")) is None:
        return {}
    les = [l for l in m["lesions"] if l.get("status") == "valide" and l.get("vox")]
    out = {}
    for s in se.ready():
        if s["date"] and s["date"] not in out:
            A, b = se.transform(s)
            # position connue : point choisi par le lecteur à cette date (seen), ou voxel mémorisé de la carte si c'est la séance de
            # référence ; sinon ramenée par l'alignement de la liste de séances (approchée, à ± quelques mm)
            is_ref = s["date"] == m["ref_date"] or _same_folder(s["folder"], m.get("folder"))
            ex = {l["id"]: s["date"] in l.get("seen", {}) or is_ref for l in les}  # connue : la vignette y reste centrée (`_pool_crops`)
            by_date = {x["date"]: x for x in se.ready() if x["date"]}

            def from_origin(l):  # point d'origine (séance où la lésion est découverte) -> séance visée, par les alignements de la liste
                o = next((d for d in l.get("seen", {}) if d in by_date), None)
                if o is None:
                    return A @ np.asarray(se.to_ref(l["vox"], m["folder"])[0], float) + b
                Ao, bo = se.transform(by_date[o])
                return A @ np.linalg.solve(Ao, np.asarray(l["seen"][o], float) - bo) + b
            # point recalé par le suivi enregistré à cette date : plus juste que l'alignement de la liste, et tenu pour connu
            rec = {i: v["pos"] for i, v in ((m["dates"].get(s["date"]) or {}).get("values") or {}).items() if v and v.get("pos")}
            qs = {l["id"]: np.asarray(o, float) if (o := origin_of(l, s["date"], is_ref)) is not None else
                  np.asarray(rec[l["id"]], float) if l["id"] in rec else from_origin(l) for l in les}
            ex = {i: e or i in rec for i, e in ex.items()}
            reads = {}
            for l in les:  # (SUVmax, voxel réduit, voxel plein, position connue) : valeur au pic mesuré, vignette centrée sur q (le point choisi)
                q, p = qs[l["id"]], _pic_mesure(m, l, s["date"], is_ref)
                v, c = se.max_at(s, q, 12)
                reads[l["id"]] = (v if p is None else se.max_at(s, p, 0.1)[0], c, q, ex[l["id"]])
            out[s["date"]] = (s, reads)
    return out

def _retro(state, m, key, dates, vol):
    """Copie de `dates` (PDF seulement : l'avis reste calculé sur les valeurs enregistrées) où chaque lésion retenue sans
    valeur à une date (ajoutée à la carte après elle, typiquement une nouvelle fixation validée) est relue au même
    point : mesurée en entier si cette date est la séance affichée avec le suivi appliqué, sinon SUVmax d'affichage
    de la séance de la liste à cette date (`_srs_reads`). Valeur relue marquée "retro" (source, courte)."""
    f = getattr(state, "follow", None)
    fr = f["rows"] if vol and f and f["key"] == key and f["vol"] is vol[0] and "rows" in f else {}
    srs = _srs_reads(state, m)
    out = {}
    for d, e in dates.items():
        vals = dict(e.get("values") or {})
        for l in m["lesions"]:
            if l.get("status") != "valide" or l["id"] in vals:  # None enregistré = hors champ : mesuré, pas relu
                continue
            v = (srs.get(d, (None, {}))[1].get(l["id"]) or (None,))[0]
            if fr and f["date"] == d and fr.get(l["id"]):
                vals[l["id"]] = {**_vals(fr[l["id"]]), "retro": "relue (séance affichée)"}
            elif v is not None:
                vals[l["id"]] = {"suv_max": v, "retro": "relue (liste, version réduite)"}
        out[d] = {**e, "values": vals}
    return out

def _point_history(state, vol, p):
    """[(séance, SUVmax d'affichage à ≤ 12 mm, voxel réduit)] du point p (voxel de la séance affichée) dans chaque séance prête de
    la liste, au même point anatomique (séance affichée -> référence -> séance) ; (séance, None, None) hors champ ; [] sans liste prête."""
    se = state.series
    r = se.ref()
    if r is None or r["status"] != "ready":
        return []
    pr, out = np.asarray(se.to_ref(p, vol[4])[0], float), []
    for s in se.ready():
        A, b = se.transform(s)
        q = A @ pr + b
        inside = all(-0.5 <= v <= n - 0.5 for v, n in zip(q, s["shape"]))
        out.append((s, *(se.max_at(s, q) if inside else (None, None))))
    return out

def _evo(state, vol, p, cmap="hot", vmax=None, view="axial"):
    """Vignette (plan `view`) du point p (voxel de la séance affichée) dans chaque séance prête de la liste, au même point
    anatomique (séance affichée -> référence -> séance, `Series.transform`), fenêtre SUV commune : {items [{id, date,
    ref, displayed, can_show, pos (voxel de la séance), suv_max, png (base64) ou None hors champ}], vmax, exact}."""
    se = state.series
    r, hist = se.ref(), _point_history(state, vol, p)
    if not hist:
        return {"error": "Aucune séance prête dans la liste : ajoutez les dossiers du patient (icône dossier), puis réessayez."}
    disp, got = se.displayed(vol[4]), [(s, v, c and series_crop(s, c, v)) for s, v, c in hist]
    vmax = vmax or max([v for _, v, _ in got if v is not None] + [1.0])  # vmax : fenêtre SUV de la page
    return {"exact": disp is not None, "vmax": vmax, "items": [
        {"id": s["id"], "date": s["date"], "ref": s is r, "displayed": s is disp, "can_show": bool(s["folder"]),
         "pos": crop and crop["pos"], "suv_max": v,
         "png": crop and base64.b64encode(thumb_png(crop, view, vmax, cmap)).decode()} for s, v, crop in got]}

# --- vignettes par lésion : grille (lésions retenues × dates) et planche du PDF ---
_POOL_LOCK = threading.Lock()
_POOL_CROPS = {}  # signature -> {date: {id: recadrage}} : dernières grilles de la liste des séances (au plus 4)

def _pool_crops(state, m, key):
    """Recadrages des lésions retenues de `m` dans chaque séance de la liste (`_srs_reads` + lecture du volume complet) : coûteux
    (~0,04 s par lésion et par date) et redemandés par /thumbs puis par chaque /thumb, donc gardés tant que la liste (`rev`),
    la carte (lésions, positions, dates vues) et la référence ne changent pas."""
    sig = (key, state.series.rev, m.get("folder"), m.get("ref_date"),
           repr([(l["id"], l.get("status"), l.get("vox"), sorted(l.get("seen", {}).items()), sorted(l.get("pic", {}).items())) for l in m["lesions"]]),
           repr({d: {i: v.get("pos") for i, v in (e.get("values") or {}).items() if v} for d, e in m["dates"].items()}))
    with _POOL_LOCK:  # deux demandes simultanées (ouverture d'un travail) : la seconde attend le calcul de la première
        hit = _POOL_CROPS.get(sig)
        if hit is not None:
            return hit
        out = {}
        for d, (s, reads) in _srs_reads(state, m).items():
            c = out[d] = {}
            for i, (v, p, q, exact) in reads.items():
                if p is not None:  # SUVmax écrit : celui relu par la liste (`_srs_reads` : au pic mesuré, sinon à ≤ 12 mm), jamais la valeur du seul voxel centré
                    fc = _full_crop(s, q, 0 if exact else 6)
                    c[i] = {**fc, "suv_max": v} if fc else series_crop(s, p, v)
        while len(_POOL_CROPS) >= 4:
            _POOL_CROPS.pop(next(iter(_POOL_CROPS)))
        _POOL_CROPS[sig] = out
        return out

def _thumb_grid(state, vol, key):
    """Capte les vignettes de la séance affichée si le suivi de `key` y est appliqué, puis renvoie la grille connue :
    {dates (de la carte + séances captées), lesions [{id, name}], have {date: [ids]}, vmax (fenêtre SUV commune),
    crops {(date, id): recadrage}} ; None si la carte n'existe pas (ses vignettes sont alors oubliées). Les cases
    encore vides des dates de la carte sont remplies depuis la liste de séances quand c'est possible (`_srs_reads`).
    Redemandée pour chaque image : la dernière grille est gardée tant que rien de ce qui la compose n'a changé."""
    m = store.load_map(key)
    with _THUMBS_LOCK:
        if not m:
            for k in [k for k in _THUMBS if k[0] == key]:
                del _THUMBS[k]
            return None
        f = getattr(state, "follow", None)
        if vol and f and f["key"] == key and f["vol"] is vol[0] and "rows" in f:
            cur = _THUMBS.get((key, f["date"]))
            if not cur or cur[0] is not f["rows"]:  # nouveau suivi appliqué : nouvelles positions
                _thumb_put(key, f["date"], {i: thumb_crop(vol[0], vol[2], vol[1], r.get("pos", r["peak"]), r["suv_max"])
                                            for i, r in f["rows"].items() if r}, f["rows"])
        caps = [(d, v) for (k, d), v in _THUMBS.items() if k == key]
    suivi = bool(vol and f and f["key"] == key and f["vol"] is vol[0] and "rows" in f)
    sig, last = (key, m, state.series.rev, suivi), getattr(state, "_grille", None)
    if last and last[0] == sig and last[1] is vol and len(last[2]) == len(caps) and all(a[0] == b[0] and a[1] is b[1] for a, b in zip(last[2], caps)):
        return last[3]
    got = {d: dict(c) for d, (_, c) in caps}
    d0 = vol[3].get("Date de l'examen") if vol else None
    if d0 and not suivi:  # sans suivi : lésions ajoutées depuis cette séance
        for l in m["lesions"]:
            p = origin_of(l, d0, d0 == m["ref_date"])  # séance d'origine : voxel exact
            if p and l.get("status") == "valide" and l["id"] not in got.get(d0, {}):
                got.setdefault(d0, {})[l["id"]] = thumb_crop(vol[0], vol[2], vol[1], p, float(vol[0][tuple(p)]))
    for d, pc in _pool_crops(state, m, key).items():
        c = got.setdefault(d, {})
        for i, crop in pc.items():
            c.setdefault(i, crop)
    les = [l for l in m["lesions"] if l.get("status") == "valide"]
    # chaque vignette porte sa date et le SUVmax de la lésion à cette date (enregistré dans la carte s'il l'est)
    rec = lambda d, i: (((m["dates"].get(d) or {}).get("values") or {}).get(i) or {}).get("suv_max")
    crops = {(d, l["id"]): {**c[l["id"]], "date": d, **({"suv_max": rec(d, l["id"])} if rec(d, l["id"]) is not None else {})}
             for d, c in got.items() for l in les if l["id"] in c}
    # une SEULE fenêtre SUV pour toutes les vignettes (lésions et dates comparables d'un coup d'œil) : le plus grand SUVmax des recadrages
    gmax = max([c["suv_max"] for c in crops.values()] + [1.0])
    vm = {l["id"]: gmax for l in les}  # "vmaxes" gardé par lésion pour les appelants, identique pour toutes
    grid = {"dates": sorted(set(m["dates"]) | set(got), key=store.date_key), "lesions": [{"id": l["id"], "name": l["name"], "origine": origin_info(l, m.get("ref_date"))} for l in les],
            "have": {d: [l["id"] for l in les if l["id"] in c] for d, c in got.items()}, "crops": crops, "vmaxes": vm,
            "vmax": gmax}
    state._grille = (sig, vol, caps, grid)
    return grid

def _origin_txt(o):
    """« tr. 123 · 01/01/2026 » : tranche TEP et date de la séance d'origine d'une lésion ; "" si inconnue."""
    return f"tr. {o[1]} · {o[0]}" if o else ""

def _thumb_sheet(state, vol, key, cmap="hot", vmax=None, view="axial"):
    """Planche du PDF (`export_pdf._thumbs`) : une ligne par lésion, une colonne par date (par blocs de THUMB_MAX dates),
    au plus PDF_LESIONS_MAX lésions."""
    g = _thumb_grid(state, vol, key)
    if not g or not g["crops"]:
        return {"note": "Aucune vignette pour cette carte : ouvrez une de ses séances avec le suivi appliqué, ou ajoutez sa "
                        "séance de référence et ses autres séances à la liste des séances."}
    vm = vmax or g["vmax"]  # mêmes vignettes qu'à l'écran : fenêtre SUV du curseur, palette et coupe choisies dans la page
    png = lambda d, l: (d, l["id"]) in g["crops"] and thumb_png(g["crops"][(d, l["id"])], view, vm, cmap)
    les = g["lesions"][:PDF_LESIONS_MAX]
    return {"dates": g["dates"], "vmax": vm, "view": view, "rows": [(l["name"], [png(d, l) or None for d in g["dates"]], _origin_txt(l.get("origine"))) for l in les],
            "total": len(g["lesions"])}

# --- sections par séance de l'export PDF (POST /export.pdf, corps `seances` et `lesions`). Sans identité quoi qu'il
# arrive : rangs, numéros de lésion (L1…), organes segmentés, dates d'examen et nombres, jamais un nom de lésion
# saisi, un dossier ni un en-tête patient ---
def _pdf_lesions(state, vol):
    """(seuil, lésions) : le tableau affiché (dernier /lesions de cette séance), sinon recalculé au seuil 2,5."""
    last = getattr(state, "les_last", None)
    return last[1:] if last and last[0] is vol[0] else (2.5, _lesions(state, vol, 2.5))

def _pdf_suivies(state, vol, m, key):
    """Lésions retenues de la carte `m` sur la séance affichée, au format des lignes de /lesions : [(n° L…, lésion ou
    None)]. Position et mesures du suivi appliqué à cette séance, sinon celles de la référence si c'en est la date ;
    None : lésion non localisée sur cette séance (suivi non appliqué, hors champ)."""
    if not m:
        return []
    f = getattr(state, "follow", None)
    rows = f["rows"] if f and f["key"] == key and f["vol"] is vol[0] and "rows" in f else None
    ref = m["dates"][m["ref_date"]]["values"] if vol[3].get("Date de l'examen") == m["ref_date"] else {}
    out = []
    for l in m["lesions"]:
        if l.get("status") != "valide":
            continue
        r = rows.get(l["id"]) if rows is not None else ref.get(l["id"]) and {**ref[l["id"]], "peak": l["vox"]}
        out.append((l["id"], r and {**r, "mtv_ml": r.get("vol_ml"), "organe": l.get("organe")}))
    return out

def _pdf_sections(state, vol, seances, mode, ids, rel, cmap="hot"):
    """{sections, total} pour `export_pdf._section` : une section par séance demandée ("a", "b", "d:AAAA-MM-JJ"),
    au plus PDF_SESSIONS_MAX calculées. Lésions choisies par leur pic [z, y, x] (champ `peak` de /lesions)."""
    suv, spacing, ctv, patient = vol[:4]
    thr, les = _pdf_lesions(state, vol)
    m, dates, st, lock, key = None, {}, {}, None, None
    try:
        key = store.patient_key(patient)
        m, dates = _avis_dates(state, vol, key) if key else (None, {})
        if m:
            st = {x["date"]: f"{x['libelle']} ({x['statut']})" for x in methods.avis(m, dates).get("details", []) if "date" in x}
            dates = _retro(state, m, key, dates, vol)  # après l'avis : valeurs relues affichées, jamais comptées
    except store.Locked:
        lock = "Carte de suivi non lue : données verrouillées (Réglages › Données enregistrées)."
    statut = lambda d: f" · statut : {st[d]}" if d in st else ""
    if mode == "toutes":
        sel = list(enumerate(les, 1))
    elif mode == "suivies":  # lésions retenues de la carte, à leur position dans la séance affichée (n° L…)
        sel = _pdf_suivies(state, vol, m, key)
    else:  # pic exact, sinon à 1 voxel près (seuil changé) ; introuvable : ligne « non retrouvée », pas une erreur
        sel = []
        for p in ids if mode != "aucune" else []:
            near = [k for k, l in enumerate(les, 1) if l["peak"] == p] or \
                   [k for k, l in enumerate(les, 1) if max(abs(a - b) for a, b in zip(l["peak"], p)) <= 1]
            sel.append((near[0], les[near[0] - 1]) if near else (None, None))
    cut = sel[:PDF_LESIONS_MAX]
    png = lambda s, c, p, v, d: thumb_png(thumb_crop(s, c, spacing, p, v, d if d != "—" else None), "axial", max(v or 0.0, 1.0), cmap)
    flags = lambda l: list(l.get("flags") or []) + ([f"physio ({l['physio']})"] if l.get("physio") else []) + \
        (["excrétion possible"] if l.get("excretion") else [])
    row = lambda k, l: {"n": k, "loc": l.get("organe"), "suv_max": l["suv_max"], "sul_peak": l.get("sul_peak"), "vol_ml": l["mtv_ml"],
                        "pertinence": l.get("pertinence"), "classe": l.get("pertinence_classe"), "flags": flags(l)}
    gone = lambda k: {"n": k or "—", "absente": True,  # k : n° L… d'une lésion suivie non localisée sur la séance affichée
                      **({"why": "lésion suivie non localisée (suivi non appliqué à la séance affichée)"} if k else {})}
    out, g = [], None
    for sid in seances[:PDF_SESSIONS_MAX]:
        if sid == "a":
            d = patient.get("Date de l'examen") or "—"
            out.append({"titre": f"Séance A (affichée) · {d}", "col": d, "total": len(sel), "thumbs": "coupe axiale au pic, fenêtre SUV 0 → SUVmax",
                        "resume": f"SUVmax {_f2(float(suv.max()))} · {len(les)} point(s) de fixation ≥ {_f2(thr)} SUV{statut(d)}",
                        "rows": None if mode == "aucune" else [gone(k) if l is None else {**row(k, l), "png": png(suv, ctv, l["peak"], l["suv_max"], d)}
                                                               for k, l in cut]})
        elif sid == "b":
            cb = state.cmp
            if not cb:
                out.append({"titre": "Séance B", "resume": "Séance B non chargée : section vide.", "rows": None})
                continue
            d = (cb.get("patient") or {}).get("Date de l'examen") or "—"
            rows = None
            if mode != "aucune":  # lésions de A relues dans B (max à ≤ 12 mm du même point, `_add_b`)
                rows = []
                for k, l in cut:
                    if l is None:
                        rows.append(gone(k))
                        continue
                    sb = _add_b([{"peak": l["peak"], "suv_max": l["suv_max"]}], cb["suv"], spacing, rel=rel, native=cb.get("native"))[0]["suv_b"]
                    rows.append({"n": k, "loc": l.get("organe"), "suv_max": sb, "delta": (sb - l["suv_max"]) / l["suv_max"] * 100 if sb is not None and l["suv_max"] >= 0.5 else None,
                                 "png": png(cb["suv"], cb["ctv"], [p + r for p, r in zip(l["peak"], rel)], sb, d)})
            out.append({"titre": f"Séance B (comparaison) · {d}", "col": f"B {d}", "rows": rows, "total": len(sel), "thumbs": "coupe axiale de B au point de A",
                        "resume": f"SUVmax {_f2(float(cb['suv'].max()))}{statut(d)} ; lésions de A relues dans B : SUVmax à ≤ 12 mm du "
                                  "même point (recalage par translation), SULpeak et volume non mesurés"})
        elif sid.startswith("s:"):  # séance de la liste (series.py) : lésions de A relues au même point aligné
            se = state.series
            s, ref = se.get(sid[2:]), se.ref()
            if s is None or s["status"] != "ready" or ref is None or ref["status"] != "ready":
                out.append({"titre": "Séance de la liste", "resume": "Séance absente de la liste ou pas encore chargée : section vide.", "rows": None})
                continue
            d, a = s["date"] or "—", s["align"] if s["align"] and s["align"].get("ref") == ref["id"] else {}
            al = ("référence de la liste" if s is ref else f"alignée sur la référence (corrélation du squelette {_f2(a['score'])})"
                  if a.get("status") == "aligned" else "non alignée sur la référence (affichée sans décalage)")
            rows = None
            if mode != "aucune":
                rows, (A, bb) = [], se.transform(s)
                for k, l in cut:
                    if l is None:
                        rows.append(gone(k))
                        continue
                    v, c = se.max_at(s, A @ np.asarray(se.to_ref(l["peak"], vol[4])[0], float) + bb)
                    rows.append({"n": k, "loc": l.get("organe"), "suv_max": v, "png": c and series_thumb(s, c, v),
                                 "delta": (v - l["suv_max"]) / l["suv_max"] * 100 if v is not None and l["suv_max"] >= 0.5 else None})
            out.append({"titre": f"Séance du {d} (liste des séances)" + (" · référence" if s is ref else ""), "col": f"{d} (liste)",
                        "rows": rows, "total": len(sel),
                        "thumbs": "coupe axiale de la séance au point aligné (version réduite)",
                        "resume": f"SUVmax {_f2(s['suv_max'])} · {al}{statut(d)} ; lésions de A relues au même point aligné : SUVmax "
                                  "d'affichage à ≤ 12 mm (version réduite, ± 0,1 SUV), SULpeak et volume non mesurés"
                                  + ("" if se.displayed(vol[4]) else " ; ⚠ séance affichée absente de la liste : positions approchées")})
        else:
            d = "/".join(reversed(sid[2:].split("-")))  # AAAA-MM-JJ -> JJ/MM/AAAA (clés de la carte)
            if lock or d not in dates:
                out.append({"titre": f"Date {d}", "resume": lock or "Date absente de la carte de suivi de ce patient : section vide.", "rows": None})
                continue
            vals, g = dates[d].get("values") or {}, g or _thumb_grid(state, vol, key) or {"crops": {}, "vmax": 1.0}
            les_m = [l for l in m["lesions"] if vals.get(l["id"])]
            rows = None if mode == "aucune" else [
                {"n": l["id"], "loc": l.get("organe"), "suv_max": vals[l["id"]].get("suv_max"), "sul_peak": vals[l["id"]].get("sul_peak"),
                 "vol_ml": vals[l["id"]].get("vol_ml"),
                 "flags": (vals[l["id"]].get("flags") or []) + ([vals[l["id"]]["retro"]] if vals[l["id"]].get("retro") else []),
                 "png": thumb_png(g["crops"][(d, l["id"])], "axial", g.get("vmaxes", {}).get(l["id"], g["vmax"]), cmap) if (d, l["id"]) in g["crops"] else None} for l in les_m]
            out.append({"titre": f"Date {d} · carte de suivi" + (" (référence)" if d == m["ref_date"] else "") + (" *" if dates[d].get("provisoire") else ""),
                        "col": d,
                        "resume": f"{len(les_m)} lésion(s) suivie(s) mesurée(s) · SUVmax {_f2(max([vals[l['id']]['suv_max'] for l in les_m], default=None))}"
                                  f"{statut(d)} ; toutes les lésions de la carte (n° L…), valeurs enregistrées",
                        "rows": rows, "total": len(les_m), "thumbs": "coupe axiale, fenêtre SUV commune" if any(r["png"] for r in rows or []) else None,
                        "thumbs_note": "Vignette non disponible pour cette date (séance non ouverte avec le suivi appliqué depuis le lancement)."})
    return {"sections": out, "total": len(seances)}

def _revue(les, date, value):
    """value : « ok » (position vérifiée), « absent » (lésion disparue à cette date) ou None (revue annulée)."""
    for k, hit in (("revues", value == "ok"), ("absent", value == "absent")):
        dates = [d for d in les.get(k, []) if d != date] + ([date] if hit else [])
        if dates:
            les[k] = dates
        else:
            les.pop(k, None)

def _pres(m, date, vox, spacing, mm=10):
    """[(distance, décision)] des fixations écartées ou à revoir de la carte à cette date, à ≤ mm du voxel, la plus proche d'abord."""
    d = [(float(np.linalg.norm((np.array(x["vox"]) - vox) * spacing)), x) for x in m.get("ignores", []) if x["date"] == date]
    return sorted((c for c in d if c[0] <= mm), key=lambda c: c[0])

def _decidee(m, date, vox, spacing):
    return next((x for _, x in _pres(m, date, vox, spacing)), None)

def _oublier(m, date, vox, spacing):
    """Retire la décision précédente au même endroit (changer d'avis) ; vrai s'il y en avait une."""
    old = [x for _, x in _pres(m, date, vox, spacing)]
    m["ignores"] = [x for x in m.get("ignores", []) if not any(x is o for o in old)]
    return bool(old)

def _juge(state, vol):
    """Fonction voxel de la séance affichée -> {classe, motifs, proposition, entree} de la fixation que le lecteur y voit (nouvelle
    fixation du suivi, sinon point du tableau, sinon mesure en ce point), ou None hors de l'image. Rien ne vient de la page."""
    f, last = state.follow, getattr(state, "les_last", None)
    f = f if f and f["vol"] is vol[0] and "new" in f else {}
    ctx, note = _ctx(state, vol, f.get("q"))
    tableau, det = (last[2] if last and last[0] is vol[0] else []), f.get("det") or []
    t = getattr(state, "ia_tab", None)  # avis reçus sur le tableau des fixations, s'il est toujours celui de cette séance
    ia_tab = t["avis"] if t and tableau and t["vol"] is vol[0] and t["thr"] == last[1] else {}

    def juge(vox):
        n = next((n for n in f.get("new", []) if n["peak"] == vox), None)
        p = n["detection"] if n and "detection" in n else vox
        # nouvelle fixation : d'abord les détections du suivi, celles que la liste affiche (le seuil du tableau a pu changer depuis)
        l = next((l for l in (det + tableau if n else tableau + det) if l["peak"] == p), None)
        if l is None:
            r = measure_at(vol[0], vol[1], vox, state.sul["factor"], state.organs[0] if state.organs else None)
            if r is None:
                return None
            l = note(r)
        e = relevance.entree(l, ctx(l))
        s = relevance.score(**e)
        # second avis IA connu du lecteur au moment de décider (jamais envoyé par la page) : celui du suivi, sinon celui du tableau
        ia = f.get("ia", {}).get(tuple(vox)) or ia_tab.get(tuple(p))
        return {"classe": s["classe"], "motifs": relevance.motifs(s["criteres"]), "entree": e, **({"ia": ia["proposition"]} if ia else {}),
                "proposition": n["pertinence_proposition"] if n else s["proposition"]}  # celle de la liste : tient compte des autres dates
    return juge

def _journal(m, date, vox, decision, v, accepte=False, pilote=False):
    """Ajoute la décision au journal de la carte (ajout seul : une décision changée en ajoute une autre). source : « proposition »
    si le lecteur a accepté celle de l'appli, « pilote » si un LLM a décidé (pilote.py), « lecteur » sinon. proposition : celle affichée, que `entree` seule ne redonne pas
    toujours (« déjà écartée » à une autre date). ia : second avis par IA connu à ce moment (relevance.AVIS_IA), pour le bilan."""
    m.setdefault("decisions", []).append({**({"ia": v["ia"]} if v.get("ia") in relevance.AVIS_IA else {}),
        "date": date, "vox": vox, "decision": decision, "source": "pilote" if pilote else "proposition" if accepte and decision == v["proposition"] else "lecteur",
        "proposition": v["proposition"], "classe": v["classe"], "entree": v["entree"], "regles": relevance.VERSION, "algo": calc_cache.ALGO_VERSION, "le": time.strftime("%d/%m/%Y")})

def _affine_ref(state, m, vol, cur, v, f):
    """Voxel v de la référence donné par le recalage global pour le point `cur` de la séance affichée, affiné sur l'os autour de ce
    point (`local_shift`, de cette séance vers la référence) ; inchangé sans CT ou sans os proche."""
    if vol[2] is None or not m.get("folder"):
        return v
    sp, sp_ref = np.array(vol[1]), m.get("spacing") or vol[1]
    ct = f["ct_ref"] if f and f.get("ct_ref") is not None else _sur_grille(state.ref_ct(m["folder"]), sp_ref, vol[1])
    d = tuple(int(x) for x in np.rint(np.array(v) * sp_ref / sp - cur))
    e = local_shift(vol[2], ct, d, cur, vol[1])
    return v if e == d else [int(x) for x in np.rint((np.array(cur) + e) * sp / sp_ref)]

def _to_ref_vox(state, m, vol, date, cur, f):
    """Voxel `cur` de la séance affichée -> voxel de la séance de la carte `m`, par le recalage global (`_affine_ref` le précise) ;
    None si aucun recalage n'est connu. f : suivi appliqué à cette séance, ou None (alors l'alignement de la liste de séances)."""
    if date == m["ref_date"]:
        return list(cur)
    if f:
        d = rigid_shift(f.get("rigid"), f["shift"], [c - s for c, s in zip(cur, f["shift"])])
        return [int(round((c - s) * b / a)) for c, s, a, b in zip(cur, d, m.get("spacing") or vol[1], vol[1])]
    if not _pool_ok(state, m, vol[4]):
        return None
    se = state.series  # séance affichée -> référence de la liste -> séance de la carte, qui peut être une autre
    c = se.displayed(m["folder"])
    (A, b), (Ac, bc) = se.transform(se.displayed(vol[4])), se.transform(c)
    return [int(min(max(round(v), 0), n - 1)) for v, n in zip(Ac @ np.linalg.solve(A, np.asarray(cur, float) - b) + bc, c["shape"])]

def _forget(m, key, f, lid):
    """Lésion retirée ou fusionnée : plus de ligne de suivi ni de vignette, et son numéro n'est jamais redonné."""
    m["last_id"] = max(m.get("last_id", 0), int(lid[1:]) if lid[1:].isdecimal() else 0)
    if f:
        f["rows"].pop(lid, None)
    with _THUMBS_LOCK:
        for k in [k for k, (_, c) in _THUMBS.items() if k[0] == key and lid in c]:
            _THUMBS[k] = (_THUMBS[k][0], {i: c for i, c in _THUMBS[k][1].items() if i != lid})

_CARTE = threading.Lock()  # lecture, modification et écriture d'une carte d'un bloc : pas de mise à jour perdue entre deux requêtes

def _ref_post(state, path, req, vol):
    with _CARTE:
        return _ref_maj(state, path, req, vol)

def _ref_maj(state, path, req, vol):
    """Carte de référence : définition (/ref/define), modification (/ref/update), ajout d'une date (/ref/record)."""
    suv, spacing, ctv, patient, folder = vol
    pilote = req.get("pilote") is True  # demandé par un LLM (pilote.py, ou la page en mode #llm) : jamais une décision ni une vérification du lecteur
    if pilote and path == "/ref/update" and req.get("op") not in ("add", "place", "ignore", "unignore", "status"):
        return {"error": "Réservé au lecteur : un LLM ne peut pas faire cette modification du suivi."}
    if path == "/ref/update" and req.get("op") == "method":  # type de cancer + méthode, mémorisés avec le patient
        m = store.load_map(req["key"])
        if not m:
            return {"error": NO_REF}
        m["analyse"] = methods.choose(req["cancer"], req["methode"])
        store.save_map(req["key"], m)
        return {"ok": True}
    labels, date, err = _session(state, vol)
    if err:
        return {"error": err}
    ure = ureter_paths(labels, spacing) if labels is not None else []
    floor = _floor(state, vol, labels)
    meas = lambda vox: _with_ct(measure_at(suv, spacing, vox, state.sul["factor"], labels, ure, floor=floor), ctv, spacing)
    org = state.organs
    organ = lambda p: _where(org, spacing, p) if labels is not None and org is not None else None
    text = lambda v: str(v or "").strip()[:200]
    # drapeau ganglion automatique : ganglion candidat déjà calculé à ≤ 10 mm (le choix manuel prime, `mark_node`)
    nd = state.nodes_of(vol, labels, compute=False) if labels is not None else None
    node = lambda les, p: mark_node(les, node_at(nd, p, spacing))
    if path == "/ref/define":
        key = store.patient_key(patient, create=True)
        if not key:
            return {"error": "Identifiant du patient absent des fichiers DICOM : impossible de créer une référence pour cette séance."}
        if store.load_map(key) and (pilote or not req.get("replace")):
            return {"exists": True}
        lesions, values, crops, neuf, juge = [], {}, {}, {}, _juge(state, vol)
        for v in req["lesions"]:
            r = meas(v["vox"])
            if r is None:
                continue
            lid = f"L{len(lesions) + 1}"
            lesions.append({"id": lid, "name": text(v.get("name")) or lid, "note": "", "status": "valide", "vox": r["peak"],
                            "mm": to_mm(r["peak"], state.origin, spacing), "organe": organ(r["peak"]), "since": date,
                            "seen": {date: [int(c) for c in v["vox"]]},  # seen : point choisi dans la séance où la lésion est découverte (comme « add »)
                            "pic": {date: r["peak"]}})  # pic mesuré autour de ce point : valeur lue par la liste des séances (`_pic_mesure`)
            if pilote:
                lesions[-1]["pilote"] = [date]
            node(lesions[-1], r["peak"])
            if v := juge([int(c) for c in v["vox"]]):
                lesions[-1]["propose"] = {k: v[k] for k in ("classe", "motifs")}
                _journal(neuf, date, lesions[-1]["seen"][date], "suivre", v, pilote=pilote)
            values[lid] = _vals(r)
            crops[lid] = thumb_crop(suv, ctv, spacing, r["peak"], r["suv_max"])
        if req["lesions"] and not lesions:  # rien de mesurable : pas de carte vide, qui fixerait la séance de référence
            return {"error": "Point hors de l'image : cliquez dans le volume, puis réessayez."}
        store.save_map(key, {"version": 1, "ref_date": date, "folder": folder, "origin": list(state.origin or (0, 0, 0)),
                             "spacing": list(spacing), "unit": state.sul["unit"], "lesions": lesions, **neuf,
                             "dates": {date: {"values": values, **_cond(state, vol, labels)}}})
        _thumb_put(key, date, crops, "ref", reset=True)  # carte (re)créée : vignettes de l'ancienne oubliées
        state.follow = None
        return {"key": key, "n": len(lesions)}
    key = req["key"]
    m = store.load_map(key)
    if not m:
        return {"error": NO_REF}
    f = state.follow
    followed = f and f["key"] == key and f["vol"] is suv and "rows" in f

    def a_revoir():  # contenu de la séance changé par un LLM : la validation du lecteur portait sur l'ancien
        if pilote and date in m.get("seances_revues", []):
            m["seances_revues"].remove(date)
    if path == "/ref/record":
        if not followed:
            return {"error": "Suivi pas encore appliqué à cette séance : cliquez d'abord sur « Appliquer le suivi »."}
        why = _why(state, vol, labels, f.get("q") or {})
        for l in m["lesions"]:  # ajoutée ici depuis le dernier suivi : mesurée à son point, comme `track` sur la séance d'origine
            if l["id"] not in f["rows"] and (p := origin_of(l, date)) and (r := meas(p)):
                f["rows"][l["id"]] = {**r, "flags": r["flags"] + ([w] if (w := why(p)) else []), "peak": p, "shift": [0, 0, 0], "dist_mm": 0.0}
        avant = m["dates"].get(date, {})
        kept = {k: v for k, v in avant.items() if k == "pe_non_cible"}  # jugement du lecteur : survit à la remesure
        m["dates"][date] = {**kept, "shift": list(f["shift"]), "score": f["score"], "spacing": list(spacing),
                         # peak, shift : position de la lésion à cette date, affichée à la réouverture avant tout calcul ; pos : point recalé
                         # (même endroit anatomique à chaque date), centre de sa vignette
                         "values": {l["id"]: (r := f["rows"][l["id"]]) and {**_vals(r), "peak": r["peak"], "shift": r["shift"], "pos": r.get("pos", r["peak"])}
                                    for l in m["lesions"] if l["id"] in f["rows"]},
                         **_cond(state, vol, labels)}
        if json.dumps(avant.get("values"), sort_keys=True) != json.dumps(m["dates"][date]["values"], sort_keys=True):  # en JSON : tuples et listes égaux
            a_revoir()
        if req.get("reviewed") and not pilote:  # « Valider la séance » : sa revue est terminée
            m["seances_revues"] = sorted(set(m.get("seances_revues", [])) | {date}, key=store.date_key)
        for l in m["lesions"]:
            if f["rows"].get(l["id"]):
                node(l, f["rows"][l["id"]]["peak"])
    elif pilote and req["op"] in ("add", "ignore", "unignore") and any(x.get("source") != "pilote" for _, x in _pres(m, date, [int(v) for v in req["vox"]], spacing)):
        return {"error": "Le lecteur a déjà décidé de cette fixation : à lui de changer d'avis, dans la page."}  # toutes celles que `_oublier` retirerait
    elif pilote and req["op"] in ("add", "ignore") and (deja := _suivis_tableau(state, vol, [{"peak": [int(v) for v in req["vox"]]}])):  # la page, elle, montre ✓ au lecteur
        return {"error": f"Point déjà suivi : {next(iter(deja.values()))} est à 10 mm au plus. Pour l'exclure de l'avis : statuer."}
    elif req["op"] == "add":  # point courant de la séance affichée (clic, ou nouvelle fixation validée)
        cur = [int(v) for v in req["vox"]]
        lid = f"L{1 + max([int(l['id'][1:]) for l in m['lesions']] + [m.get('last_id', 0)])}"
        v = _juge(state, vol)(cur)
        if v is None:
            return {"error": "Point hors de l'image : cliquez dans le volume, puis réessayez."}
        les = {"id": lid, "name": text(req.get("name")) or lid, "note": "", "status": "valide",
               "organe": organ(cur), "since": date, "seen": {date: cur}}  # seen : voxel exact dans la séance d'où la lésion est ajoutée (vignette fidèle)
        if pilote:
            les["pilote"] = [date]  # dates où la position vient d'un LLM : à vérifier par le lecteur
        node(les, cur)
        les["propose"] = {k: v[k] for k in ("classe", "motifs")}  # ce que l'appli proposait ; la décision est l'ajout lui-même
        if date == m["ref_date"]:
            r = meas(cur)
            les["vox"] = r["peak"]
            m["dates"][date]["values"][lid] = _vals(r)
            _thumb_put(key, date, {lid: thumb_crop(suv, ctv, spacing, r["peak"], r["suv_max"])})
        elif (p := _to_ref_vox(state, m, vol, date, cur, f if followed else None)) is not None:
            les["vox"] = _affine_ref(state, m, vol, cur, p, f if followed else None)
        else:
            return {"error": "Suivi pas encore appliqué à cette séance : ajoutez-la à la liste des séances (la référence du patient doit y être), ou appliquez le suivi."}
        les["mm"] = to_mm(les["vox"], m.get("origin"), m.get("spacing") or spacing)
        m["lesions"].append(les)
        a_revoir()
        _oublier(m, date, cur, spacing)
        _journal(m, date, cur, "suivre", v, req.get("accepte") is True, pilote)
        seen = meas(cur)  # mesure au point, rendue à la page : la liste affiche tout de suite l'info de la séance d'où l'ajout est fait
        les["pic"] = {date: seen["peak"]}
        if followed:
            _thumb_put(key, date, {lid: thumb_crop(suv, ctv, spacing, cur, seen["suv_max"])})
        store.save_map(key, m)
        return {"ok": True, "id": lid, "ignores": m["ignores"], "unit": state.sul["unit"], "measure": {**_vals(seen), "peak": seen["peak"]}}
    elif req["op"] == "place":  # « c'est cette lésion » / « replacer ici » : voxel exact de la lésion sur la séance affichée
        les = {l["id"]: l for l in m["lesions"]}[req["id"]]
        cur = [int(v) for v in req["vox"]]
        r = meas(cur)
        if r is None:
            return {"error": "Point hors de l'image : cliquez dans le volume, puis réessayez."}
        if pilote and date in les.get("absent", []):
            return {"error": "Le lecteur a déclaré cette lésion absente à cette date : à lui de revenir sur ce verdict, dans la page."}
        les.setdefault("pic", {})[date] = r["peak"]  # pic mesuré autour du point choisi (`_pic_mesure`), avant de garder ce point
        r.update(peak=cur, shift=[0, 0, 0], dist_mm=0.0)  # comme `track` sur une séance d'origine
        if not les.get("seen"):  # carte ancienne : la découverte reste à la référence, en tête de `seen` (`origin_info`)
            les["seen"] = {m["ref_date"]: les["vox"]}
        les["seen"][date] = cur
        a_revoir()
        _revue(les, date, None if pilote else "ok")  # déplacée par un LLM : l'ancienne vérification ne vaut plus, la nouvelle reste à faire
        poses = [d for d in les.pop("pilote", []) if d != date] + ([date] if pilote else [])
        if poses:
            les["pilote"] = poses
        if date == m["ref_date"]:
            les["vox"], les["mm"] = cur, to_mm(cur, m.get("origin"), m.get("spacing") or spacing)
        if date in m["dates"]:
            m["dates"][date]["values"][les["id"]] = _vals(r)
        if followed:
            f["rows"][les["id"]] = r
        _thumb_put(key, date, {les["id"]: thumb_crop(suv, ctv, spacing, cur, r["suv_max"])})
        store.save_map(key, m)
        return {"ok": True, "unit": state.sul["unit"], "measure": {**_vals(r), "peak": cur}}
    elif req["op"] == "review" and req["value"] in ("ok", "absent", None):  # verdict du lecteur sur la séance affichée
        les = {l["id"]: l for l in m["lesions"]}[req["id"]]
        _revue(les, date, req["value"])
        if req["value"] and date in les.get("pilote", []):  # position posée par un LLM : jugée par le lecteur
            les["pilote"].remove(date)
    elif req["op"] == "merge":  # deux entrées pour la même lésion : `into` garde ses mesures et reçoit les dates qui lui manquent
        by = {l["id"]: l for l in m["lesions"]}
        src, dst = by[req["id"]], by[req["into"]]
        if src is dst:
            raise ValueError("fusion d'une lésion avec elle-même")
        if not dst.get("seen"):
            dst["seen"] = {m["ref_date"]: dst["vox"]}
        for d, p in (src.get("seen") or {m["ref_date"]: src["vox"]}).items():
            if d not in dst["seen"]:  # le point de `src` à cette date, avec son pic mesuré
                dst["seen"][d] = p
                if pk := _pic_mesure(m, src, d, d == m["ref_date"]):
                    dst.setdefault("pic", {})[d] = pk
                if d in src.get("pilote", []):  # toujours à vérifier par le lecteur
                    dst.setdefault("pilote", []).append(d)
        for k, other in (("revues", "absent"), ("absent", "revues")):
            add = [d for d in src.get(k, []) if d not in dst.get(other, []) and d not in dst.get(k, [])]
            if add:
                dst[k] = dst.get(k, []) + add
        for e in m["dates"].values():
            v = e["values"].pop(src["id"], None)
            if v and not e["values"].get(dst["id"]):
                e["values"][dst["id"]] = v
        dst["since"] = min(dst.get("since", m["ref_date"]), src.get("since", m["ref_date"]), key=store.date_key)
        m["lesions"].remove(src)
        _forget(m, key, f if followed else None, src["id"])
    elif req["op"] == "ignore" and req.get("verdict", "ecarter") in ("ecarter", "revoir"):  # fixation écartée, ou à revoir, sur la séance affichée
        cur, verdict = [int(v) for v in req["vox"]], req.get("verdict", "ecarter")
        v = _juge(state, vol)(cur)
        if v is None:
            return {"error": "Point hors de l'image : cliquez dans le volume, puis réessayez."}
        _oublier(m, date, cur, spacing)
        rv = _to_ref_vox(state, m, vol, date, cur, f if followed else None)  # même point à la référence : reconnu aux autres dates
        m["ignores"].append({"date": date, "vox": cur, "verdict": verdict, "classe": v["classe"], "motifs": v["motifs"], **({"ref_vox": rv} if rv else {}),
                             **({"source": "pilote"} if pilote else {})})
        _journal(m, date, cur, verdict, v, req.get("accepte") is True, pilote)
        store.save_map(key, m)
        return {"ok": True, "ignores": m["ignores"]}
    elif req["op"] == "unignore":  # décision annulée : la fixation est de nouveau proposée
        cur = [int(v) for v in req["vox"]]
        retiree = _oublier(m, date, cur, spacing)
        if pilote and not retiree:
            return {"error": "Aucune décision à annuler à ce point."}
        if retiree and (v := _juge(state, vol)(cur)):
            _journal(m, date, cur, "annuler", v, pilote=pilote)
        store.save_map(key, m)
        return {"ok": True, "ignores": m["ignores"]}
    elif req["op"] == "pe_non_cible":  # RECIST : progression sans équivoque des non-cibles, jugée par le lecteur
        m["dates"][req["date"]]["pe_non_cible"] = bool(req["value"])
    else:
        les = {l["id"]: l for l in m["lesions"]}[req["id"]]
        if req["op"] == "remove":
            m["lesions"].remove(les)
            for d in m["dates"].values():
                d["values"].pop(les["id"], None)
            _forget(m, key, f if followed else None, les["id"])
        elif req["op"] == "status" and req["status"] in ("valide", "exclu"):
            avant = les.get("status", "valide")
            if pilote and avant == "exclu" and les.get("statut_par") != "pilote":
                return {"error": "Le lecteur a exclu cette lésion : à lui de changer d'avis, dans la page."}
            les["status"] = req["status"]
            if not pilote:
                les.pop("statut_par", None)
            elif avant != req["status"]:
                les["statut_par"] = "pilote"
        elif req["op"] == "ganglion":  # RECIST : ganglion mesuré au petit axe (aucun organe « ganglion » segmenté)
            les["ganglion"], les["ganglion_manuel"] = bool(req["value"]), True  # choix manuel : prime sur la détection
            les.pop("ganglion_auto", None)
        elif req["op"] in ("name", "note"):
            les[req["op"]] = text(req["value"]) or (les["id"] if req["op"] == "name" else "")  # jamais sans nom
        else:
            raise ValueError("opération inconnue")
    store.save_map(key, m)
    return {"ok": True}
