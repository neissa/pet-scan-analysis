"""Mesure du score de pertinence sur la base FDG-PET-CT-Lesions du TCIA (autoPET), version « Defaced », en DICOM.

    python scripts/mesure_score.py "<…/fdg_pet_ct_lesions>" "<dossier des résultats>" [--regles] [--lot reglage] [--max 40]

Un dossier par examen (<patient>/<examen>/<séries>), avec une série TEP, une série CT et une segmentation des lésions. Même code
que l'appli : lecture, seuil PERCIST, organes, `followup._lesions`. Une fixation est « annotée » si son pic, à un voxel près, est
dans une lésion dessinée. Au-dessus de la base du cou, TEP et CT sont masqués (TEP à 0) : les lésions qui y sont dessinées ne
comptent pas, et la règle « sphère ORL » n'est donc presque pas mesurée.

Les patients sont répartis une fois pour toutes en deux lots, d'après leur identifiant : « reglage » (un quart), à utiliser pour
ajuster les facteurs de `relevance.py`, et « controle », pour annoncer un résultat. Une mesure interrompue reprend. La sortie
brute de TotalSegmentator est gardée dans le dossier des résultats (« …-totalseg.npz ») : elle ne dépend d'aucune règle de
l'appli, le modèle ne tourne donc qu'une fois par examen."""
import argparse
import hashlib
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pydicom
from scipy import ndimage

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import followup  # noqa: E402
import organs  # noqa: E402
import petscan  # noqa: E402
import relevance  # noqa: E402
import totalseg  # noqa: E402
from patient import read_sul  # noqa: E402
from viewer import State  # noqa: E402

VOL_MIN, SEUIL = 0.1, 2.5  # ml : volume minimum par défaut de la page ; SUV : seuil sans référence foie
SEG = "*Segmentation*"  # nom de la série des lésions
# empreinte des règles dans le nom des résultats : un facteur retouché ne relit jamais ceux d'avant (VERSION ne suit que les classes)
REGLES = hashlib.sha256(b"".join(Path(m.__file__).read_bytes() for m in (relevance, followup, organs, totalseg, petscan))).hexdigest()[:8]


def lot(patient):
    return "reglage" if hashlib.sha256(patient.encode()).digest()[0] % 4 == 0 else "controle"


def lire_seg(dossier, forme, spacing, origine):
    """Lésions dessinées (booléens [z, y, x]) d'un DICOM SEG posé sur la grille du TEP ; ValueError s'il n'y est pas."""
    ds = pydicom.dcmread(next(Path(dossier).glob("*.dcm")))
    zs, y0, x0 = origine
    pos = np.array([[float(v) for v in f.PlanePositionSequence[0].ImagePositionPatient] for f in ds.PerFrameFunctionalGroupsSequence])
    sens = [round(float(v)) for v in ds.SharedFunctionalGroupsSequence[0].PlaneOrientationSequence[0].ImageOrientationPatient]
    if [abs(v) for v in sens] != [1, 0, 0, 0, 1, 0]:
        raise ValueError("segmentation non axiale")
    # une partie de la base est écrite lignes inversées : l'origine est alors celle de la dernière ligne du TEP
    pos[:, :2] += min(sens[0], 0) * (ds.Columns - 1) * spacing[2], min(sens[4], 0) * (ds.Rows - 1) * spacing[1]
    k = abs(np.asarray(zs)[None, :] - pos[:, 2:]).argmin(axis=1)
    if (ds.Rows, ds.Columns) != tuple(forme[1:]) or (abs(np.asarray(zs)[k] - pos[:, 2]) > spacing[0] / 2).any() \
            or (abs(pos[:, :2] - (x0, y0)) > (spacing[2] / 2, spacing[1] / 2)).any():
        raise ValueError("la segmentation n'est pas sur la grille du TEP")
    out = np.zeros(forme, bool)
    np.logical_or.at(out, k, ds.pixel_array.reshape(-1, *forme[1:])[:, ::sens[4], ::sens[0]] > 0)
    return out


def examen(suv, ct, seg, spacing, organes, sul=None):
    """Fixations de l'appli, avec leur score et `y` (pic dans une lésion annotée), et part des lésions annotées qu'elles touchent.
    masquees : lésions dessinées dont aucun voxel n'est visible (zone masquée, TEP à 0)."""
    st = State()
    st.set(suv, spacing, ct, sul=sul)
    st.organs = organes
    ref = st.liver_ref(suv, organes[0], spacing)
    voisins = np.ones((3, 3, 3))
    n_seg, n = ndimage.label(seg & (suv > 0), voisins)
    toutes, t = ndimage.label(seg, voisins)
    masquees = t - np.unique(toutes[n_seg > 0]).size
    out, vues = [], set()
    for l in followup._lesions(st, st.vol, ref["seuil_suv"] if ref else SEUIL):
        if l["mtv_ml"] < VOL_MIN:
            continue
        ici = set(np.unique(n_seg[tuple(slice(max(0, p - 1), p + 2) for p in l["peak"])]).tolist()) - {0}
        vues |= ici
        out.append({"score": l["pertinence"], "classe": l["pertinence_classe"], "suv_max": float(l["suv_max"]), "organe": l.get("organe"),
                    "peak": [int(p) for p in l["peak"]], "motifs": relevance.motifs(l["pertinence_detail"]), "y": bool(ici)})
    return {"foie": bool(ref), "annotees": int(n), "masquees": int(masquees), "touchees": len(vues), "fixations": out}


def organes_ts(suv, ct, spacing, garde):
    """Organes par TotalSegmentator ; sa sortie brute est écrite dans `garde` au premier calcul, puis relue."""
    def source(ct, spacing):
        if not garde.exists():
            tmp = garde.with_suffix(".tmp.npz")
            np.savez_compressed(tmp, labels=totalseg._run(ct, spacing))
            os.replace(tmp, garde)  # une écriture coupée ne laisse pas de fichier abîmé
        with np.load(garde) as z:
            return z["labels"]
    return totalseg.segment(suv, ct, spacing, source)


def mesurer(dossier, resultats, regles):
    """Résultat d'un examen, relu s'il est déjà fait ; {"erreur"} si l'examen est incomplet ou illisible (il n'arrête pas les autres)."""
    d, patient = Path(dossier), Path(dossier).parent.name
    nom = f"{patient}_{d.name[-5:]}"
    r = Path(resultats) / f"{nom}{'-regles' if regles else ''}-{REGLES}.json"
    if r.exists():
        return json.loads(r.read_text(encoding="utf-8"))
    try:
        series = [s for s in d.iterdir() if s.is_dir()]
        if len(series) < 3 or any(not any(s.iterdir()) or any(s.glob("*.tmp")) for s in series):
            raise ValueError("téléchargement incomplet")
        suv, sp, origine = petscan.load_suv(d)
        ct = petscan.load_ct(d, suv.shape, sp, origine)
        seg = lire_seg(next(d.glob(SEG)), suv.shape, sp, origine)
        org = organs.segment_organs(suv, ct, sp) if regles else organes_ts(suv, ct, sp, Path(resultats) / f"{nom}-totalseg.npz")
        x = {"patient": patient, **examen(suv, ct, seg, sp, org, read_sul(d))}
        r.write_text(json.dumps(x, ensure_ascii=False), encoding="utf-8")
        return x
    except (Exception, SystemExit) as e:  # SystemExit : refus de lecture de petscan, avec sa raison
        return {"erreur": f"{type(e).__name__} : {e}"}


def precision(fixations, cle):
    """Précision moyenne du classement : 1 si toutes les fixations annotées sont en tête ; None s'il n'y en a pas."""
    y = np.array([f["y"] for f in sorted(fixations, key=cle, reverse=True)], bool)
    return float((np.cumsum(y) / np.arange(1, y.size + 1))[y].mean()) if y.any() else None


def bilan(examens):
    """Texte du résultat. Intervalles à 95 % : tirage des patients avec remise (les examens d'un patient ne sont pas indépendants)."""
    cles = {"score": lambda f: (f["score"], f["suv_max"]), "SUVmax seul": lambda f: f["suv_max"]}
    avec = [x for x in examens if any(f["y"] for f in x["fixations"])]
    lignes = [f"{len(examens)} examens de {len({x['patient'] for x in examens})} patients, dont {len(avec)} avec au moins une lésion annotée détectée",
              f"lésions annotées touchées par une fixation : {sum(x['touchees'] for x in examens)} / {sum(x['annotees'] for x in examens)}"
              f" ({sum(x['masquees'] for x in examens)} autres dans la zone masquée, non comptées)"]
    alea = np.random.default_rng(0)
    for nom, cle in cles.items() if avec else ():
        par = {}
        for x in avec:
            par.setdefault(x["patient"], []).append(precision(x["fixations"], cle))
        ap = np.array([np.mean(v) for v in par.values()])
        bas, haut = np.percentile(ap[alea.integers(0, ap.size, (2000, ap.size))].mean(axis=1), (2.5, 97.5))
        tri = [sorted(x["fixations"], key=cle, reverse=True) for x in avec]
        dix = [f["y"] for t in tri for f in t[:10]]
        lignes.append(f"tri par {nom} : précision moyenne par patient {ap.mean():.2f} [{bas:.2f} ; {haut:.2f}], première place annotée "
                      f"{sum(t[0]['y'] for t in tri)} / {len(tri)}, non annotées dans les 10 premières {dix.count(False)} / {len(dix)}")
    toutes = [f for x in examens for f in x["fixations"]]
    for c, lib in relevance.CLASSES.items():
        k = [f["y"] for f in toutes if f["classe"] == c]
        lignes.append(f"« {lib} » : {k.count(True)} annotées, {k.count(False)} non annotées")
    sans = [x for x in examens if not x["annotees"] and not x["masquees"]]
    if sans:
        lignes.append(f"examens sans lésion : {sum(any(f['classe'] == 'haute' for f in x['fixations']) for x in sans)} / {len(sans)} ont au moins une fixation « à examiner »")
    return "\n".join(lignes)


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("examens", type=Path)
    a.add_argument("resultats", type=Path)
    a.add_argument("--regles", action="store_true", help="organes par règles au lieu de TotalSegmentator")
    a.add_argument("--lot", choices=("reglage", "controle"), help="un seul des deux lots de patients")
    a.add_argument("--max", type=int, default=None, help="nombre d'examens au plus")
    a.add_argument("--processus", type=int, default=1, help="examens lus en même temps (environ 3 Go de mémoire vive chacun ; 1 avec TotalSegmentator)")
    a = a.parse_args()
    a.resultats.mkdir(parents=True, exist_ok=True)
    D = [d for d in sorted({s.parent for s in a.examens.glob("*/*/" + SEG)}) if a.lot in (None, lot(d.parent.name))][:a.max]
    lus = []
    with ProcessPoolExecutor(a.processus) as ex:
        for d, x in zip(D, ex.map(mesurer, D, [a.resultats] * len(D), [a.regles] * len(D))):
            print(f"{d.parent.name} {d.name[-5:]} : " + (f"ignoré ({x['erreur']})" if "erreur" in x else f"{len(x['fixations'])} fixations"), flush=True)
            lus += [] if "erreur" in x else [x]
    print(bilan(lus) if lus else "Aucun examen lu : donnez le dossier qui contient un dossier par patient.")


if __name__ == "__main__":
    main()
