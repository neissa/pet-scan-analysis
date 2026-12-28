"""Fenêtre « Caches » : recréation des caches disque d'une ou plusieurs séances de la liste, en arrière-plan, une à la fois.
Les dossiers viennent de la liste des séances du serveur, jamais de la page. Un échec garde le cache précédent."""
import sys
import threading
import types
from pathlib import Path

import calc_cache
import totalseg
from nodes import detect_nodes
from organs import segment_organs
from patient import pet_files_of
from petscan import ct_choices, ct_series, default_ct_uid, liver_reference, load_ct, load_suv, n_workers
from render import ANGLES, mip_frames
from series import factor, forget_headers, reduce

NOMS = {"volume": "volume complet", "pool": "liste des séances", "mip": "MIP", "regles": "organes (règles)",
        "totalseg": "organes TotalSegmentator"}


def sessions(state, ids=None):
    return [s for s in state.series.sorted() if s["folder"] and (ids is None or s["id"] in ids)]


def status(state):
    job = state.cjob
    return {"actif": calc_cache.enabled(), "totalseg": totalseg.python() is not None,
            "job": job and dict(job, errors=list(job["errors"])),
            "seances": [{"id": s["id"], "date": s["date"], "caches": calc_cache.inventory(s["folder"])} for s in sessions(state)]}


def start(state, ids, groups):
    """Lance la recréation ; rend un message si ce n'est pas possible."""
    if state.cjob and state.cjob["running"]:
        return "Une recréation des caches est déjà en cours."
    if not calc_cache.enabled():
        return "Le cache de calculs est désactivé : cochez « Garder les calculs » dans Données enregistrées."
    if totalseg.python() is None:
        groups = [g for g in groups if g != "totalseg"]
    # séance pas encore lue (en attente, annulée, en erreur) : date et patient inconnus, à ne pas écrire dans le cache
    todo = [s for s in sessions(state, ids) if s.get("status", "ready") == "ready"]
    if not groups or not todo:
        return "Rien à recréer : aucune séance prête dans la liste, ou TotalSegmentator absent de cet appareil."
    groups = [g for g in NOMS if g in groups]  # ordre fixe : le volume d'abord
    state.cancel["cache"].clear()
    state.cjob = {"running": True, "done": 0, "total": len(todo) * len(groups), "step": "Préparation…", "errors": []}
    threading.Thread(target=_run, args=(state, state.cjob, todo, groups), daemon=True).start()
    return None


def _run(state, job, todo, groups):
    try:
        for s in todo:
            if state.cancel["cache"].is_set():
                break
            _session(state, job, s, groups)
            forget_headers(s["folder"])
            vol = state.vol
            if vol is not None and vol[4] == s["folder"]:
                state.reload_calc()  # la séance affichée relit ce qui vient d'être écrit
    finally:
        job["running"] = False
        state.cancel["cache"].clear()


def _session(state, job, s, groups):
    folder, date = s["folder"], s["date"] or "séance sans date"
    try:
        job["step"] = f"{date} : lecture de la séance…"
        fp = calc_cache.fingerprint(folder)
        z = None if "volume" in groups else calc_cache.load_full(folder, fp)
        if z is not None:
            suv, sp, ct, uid = z["suv"], z["spacing"], z["ct"], z["uid"]
        else:
            suv, sp, origin = load_suv(folder)
            cts = ct_series(folder)
            uid = default_ct_uid(cts, origin) if cts else None
            ct = load_ct(folder, suv.shape, sp, origin, uid, cts)
    except (Exception, SystemExit):  # dossier déplacé ou illisible
        job["errors"].append(f"{date} : séance illisible.")
        job["done"] += len(groups)
        return
    for g in groups:
        if state.cancel["cache"].is_set():
            return
        job["step"] = f"{date} : {NOMS[g]}…"
        ok = True
        try:
            if g == "volume":
                ok = calc_cache.save_full(folder, fp, suv, ct, sp, origin, uid, ct_choices(cts, origin) if cts else [], pet_files_of(folder), force=True)
            elif g == "pool":
                k = factor(suv.shape, ct is not None)
                q, c = reduce(suv, ct, k)
                ok = calc_cache.save_reduced(folder, fp, q, c, {"spacing": [float(v) for v in sp], "shape": list(suv.shape), "k": k,
                                                                "suv_max": float(suv.max()), "date": s["date"], "pid": s["pid"]})
                if ok:
                    calc_cache.delete(folder, g, ("align",))  # le recalage du suivi, que rien ne recrée ici, est gardé
                    state.series.retry(s["id"])  # réalignement, qui réécrit son cache
            elif g == "mip":
                k = 1 if n_workers() > 1 else 2
                ok = calc_cache.save_mips(folder, fp, dict(mip_frames(suv[:, ::k, ::k], [a for a in ANGLES if a])))
            elif ct is None:
                job["errors"].append(f"{date} : pas de CT, {NOMS[g]} impossibles.")
            else:
                _organs(folder, uid, suv, ct, sp, g)
            if not ok:
                job["errors"].append(f"{date} : {NOMS[g]} non enregistré (espace disque insuffisant ou dossier protégé) ; le cache précédent est gardé.")
        except RuntimeError as e:  # motif lisible de TotalSegmentator
            job["errors"].append(f"{date} : {e}")
        except Exception:
            job["errors"].append(f"{date} : {NOMS[g]} impossible.")
        job["done"] += 1


def _organs(folder, uid, suv, ct, sp, method):
    res = totalseg.segment(suv, ct, sp, totalseg.kept(folder)) if method == "totalseg" else segment_organs(suv, ct, sp)
    fp = calc_cache.fingerprint(folder, uid)
    before = calc_cache.active_method(folder, fp, uid)
    calc_cache.drop(folder, f"nodes_{method}", uid)
    calc_cache.save_organs(folder, fp, res, uid)
    ref = liver_reference(suv, res[0], sp)
    calc_cache.save_nodes(folder, fp, detect_nodes(ct, suv, sp, res[0], ref["mean"] if ref else None), method, uid)
    if before == "totalseg":  # recréer les règles ne change pas la représentation rouverte
        calc_cache.set_active(folder, fp, before, uid)


def main(roots):
    """`python rebuild.py <dossier> ...` : organes TotalSegmentator des séances de ces dossiers, écrits dans le cache de calculs
    (conteneur « totalseg » de compose.yaml). Une séance déjà calculée (cache relisible) ou sans CT est passée. Rend le nombre d'échecs."""
    from viewer import subdirs  # à l'usage : viewer importe ce module
    if totalseg.python() is None:
        sys.exit("TotalSegmentator n'est pas installé ici.")
    if not calc_cache.enabled():
        sys.exit("Le cache de calculs est désactivé (ou le dossier de données est protégé) : rien ne serait gardé.")
    state = types.SimpleNamespace(cancel={"cache": threading.Event()})  # ce que _session lit de State
    job = {"step": "", "errors": [], "done": 0}
    for root in roots:
        r = subdirs(root)
        if "error" in r:
            job["errors"].append(f"{root} : {r['error']}")
            continue
        # shortcut: un seul niveau (le dossier est une séance, ou chaque sous-dossier en est une) ; le regroupement fin de la page (viewer._groups) n'est pas repris
        for f in [root] if r["single"] or not r["dirs"] else [d["path"] for d in r["dirs"]]:
            name = Path(f).name
            try:
                uids = list(ct_series(f))
            except (Exception, SystemExit):
                uids = []
            if not uids:
                print(f"{name} : passé (pas de CT, ou pas une séance).", flush=True)
                continue

            def done():  # relisible par la visionneuse, pour une des séries CT (l'état de `inventory` ne suffit pas sans volume complet)
                sig = calc_cache.signature(f)
                return any(calc_cache.load_organs(f, calc_cache.fingerprint(f, u, sig), "totalseg", u, sig) is not None for u in uids)
            if done():
                print(f"{name} : déjà calculé.", flush=True)
                continue
            print(f"{name} : calcul…", flush=True)
            n = len(job["errors"])
            _session(state, job, {"folder": f, "date": name, "pid": None}, ["totalseg"])
            if len(job["errors"]) == n and not done():  # écriture refusée (disque plein) ou manifeste réécrit par une visionneuse ouverte
                job["errors"].append(f"{name} : organes calculés mais non enregistrés ; relancez, visionneuse fermée sur cette séance.")
            forget_headers(f)
            print(f"{name} : " + ("échec." if len(job["errors"]) > n else f"fait ({totalseg.last.device or 'sortie déjà gardée, ou appareil inconnu'})."), flush=True)
    for e in job["errors"]:
        print(e, file=sys.stderr, flush=True)
    return len(job["errors"])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["/data"]) and 1)
