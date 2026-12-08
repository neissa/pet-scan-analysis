"""Cache disque facultatif (activé par défaut, décochable avant d'ouvrir un dossier) des calculs d'une séance : organes, ganglions candidats, MIP rotatif.
Emplacement : `.netscan_cache/` dans le dossier de la séance (le niveau qui contient le TEP et le CT quand ils sont côte à côte ; `viewer.session_root`) s'il est modifiable, sinon `<dossier de données>/cache/<empreinte
du chemin>/` (store.DIR). Ce sont des données dérivées du patient : rien n'est écrit si l'option est décochée ou forcée (`--no-calc-cache`), et jamais
quand une protection (verrou ou chiffrement) du dossier de données est active. Un résultat n'est relu que si l'empreinte du
dossier (nombre, taille et date des fichiers), de la série CT et de ALGO_VERSION n'a pas changé. Se vide depuis « Données »."""
import hashlib
import json
import os
import shutil
from pathlib import Path

import numpy as np

import petscan
import store

ALGO_VERSION = 8  # à incrémenter à chaque changement de organs.py, nodes.py ou du calcul du MIP : les anciens résultats sont ignorés
NAME = ".netscan_cache"
MANIFEST = "manifest.json"


FORCED_OFF = bool(os.environ.get("PETSCAN_NO_CALC_CACHE"))  # désactivé au lancement (--no-calc-cache) : la case de la page n'y change rien


def enabled():
    """Option cochée (par défaut) et aucune protection du dossier de données (les fichiers du cache ne sont pas chiffrés)."""
    try:
        return not FORCED_OFF and store._secu() is None and bool(store.config().get("calc_cache"))
    except store.Locked:
        return False


def _signature(folder):
    n = size = mt = 0
    stack = [str(folder)]
    while stack:
        with os.scandir(stack.pop()) as it:
            for e in it:
                if e.is_dir(follow_symlinks=False):
                    if e.name != NAME:
                        stack.append(e.path)
                elif e.is_file(follow_symlinks=False):
                    st = e.stat()
                    n, size, mt = n + 1, size + st.st_size, max(mt, st.st_mtime_ns)
    return f"{n}|{size}|{mt}"


def fingerprint(folder, uid=None):
    """Empreinte du dossier + série CT (uid) + version des algorithmes ; None si le cache est inactif ou le dossier illisible
    (séance de démonstration, dossier déplacé)."""
    if not enabled() or not folder or not os.path.isdir(folder):
        return None
    try:
        pref = petscan.pet_pref()  # autre reconstruction TEP préférée : autre volume, donc autre empreinte
        return hashlib.sha256(f"{ALGO_VERSION}|{uid}|{_signature(folder)}{pref and '|' + pref}".encode()).hexdigest()
    except OSError:
        return None


def _inside(folder):
    return Path(folder) / NAME


def _outside(folder):
    return store.DIR / "cache" / hashlib.sha256(os.path.realpath(folder).encode()).hexdigest()[:16]


def _manifest(d):
    try:
        return json.loads((d / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _slot(folder):
    """Dossier d'écriture : à côté du TEP s'il est modifiable (essai réel : un disque en lecture seule échoue ici), sinon dans store.DIR."""
    d = _inside(folder)
    try:
        d.mkdir(exist_ok=True)
        probe = d / ".probe"
        probe.write_bytes(b"")
        probe.unlink()
        return d
    except OSError:
        d = _outside(folder)
        d.mkdir(parents=True, exist_ok=True)
        return d


def _atomic(path, write):
    tmp = path.with_name(path.name + ".tmp")
    write(tmp)
    os.replace(tmp, path)


def _savez(path, arrays):
    with open(path, "wb") as f:
        np.savez_compressed(f, **arrays)


def save(folder, kind, fp, **arrays):
    """Enregistre `arrays` (tableaux numpy) sous `kind`. Sans effet si le cache est inactif ; disque plein ou lecture seule : on garde seulement la mémoire."""
    if not fp:
        return
    try:
        d = _slot(folder)
        _atomic(d / f"{kind}.npz", lambda p: _savez(p, arrays))
        m = _manifest(d)
        m[kind] = fp
        _atomic(d / MANIFEST, lambda p: p.write_text(json.dumps(m), encoding="utf-8"))
    except OSError:
        pass


def load(folder, kind, fp):
    """{nom: tableau} enregistré sous `kind` si son empreinte est `fp`, sinon None."""
    if not fp:
        return None
    for d in (_inside(folder), _outside(folder)):
        if _manifest(d).get(kind) == fp:
            try:
                with np.load(d / f"{kind}.npz", allow_pickle=False) as z:
                    return {k: z[k] for k in z.files}
            except (OSError, ValueError):
                return None
    return None


# --- volume complet (affichage d'une séance sans relire le DICOM) ---
# Deux fichiers .npy bruts, sans compression (relire 370 Mo prend ~0,1 s contre ~8 s de lecture DICOM + rééchantillonnage du CT) : SUV
# float32 sans perte et CT int16. Aucune identité : le patient et le facteur SUL sont relus dans les en-têtes (0,3 s). Le disque peut
# être plein : on n'écrit que s'il reste le double de la taille, et un échec laisse seulement le cache absent.
def _npy(path, a):
    with open(path, "wb") as f:
        np.save(f, a)


def full_cached(folder, fp):
    return bool(fp) and any(_manifest(d).get("full") == fp for d in (_inside(folder), _outside(folder)))


def save_full(folder, fp, suv, ct, spacing, origin, uid, choices, pet=None):
    """Enregistre le volume complet : suv (float32), ct (int16 ou None) et ce qu'il faut pour le remonter sans le DICOM (espacement,
    origine DICOM, série CT choisie, séries CT proposées). Sans effet si le cache est inactif, déjà écrit ou si le disque est trop juste."""
    if not fp or full_cached(folder, fp):
        return
    try:
        d = _slot(folder)
        need = suv.nbytes + (0 if ct is None else ct.nbytes)
        if shutil.disk_usage(d).free < 2 * need:
            return
        _atomic(d / "full_suv.npy", lambda t: _npy(t, np.ascontiguousarray(suv, np.float32)))
        if ct is not None:
            _atomic(d / "full_ct.npy", lambda t: _npy(t, np.ascontiguousarray(ct, np.int16)))
        meta = {"spacing": [float(v) for v in spacing], "origin": [[float(v) for v in origin[0]], float(origin[1]), float(origin[2])],
                "uid": uid, "has_ct": ct is not None, "choices": choices, "pet": pet or {}}
        _atomic(d / "full.json", lambda t: t.write_text(json.dumps(meta), encoding="utf-8"))
        m = _manifest(d)
        m["full"] = fp
        _atomic(d / MANIFEST, lambda t: t.write_text(json.dumps(m), encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        pass


def open_full(folder, fp):
    """Volume complet en lecture seule, projeté en mémoire (np.memmap : seul ce qu'on lit est chargé, quelques ko pour une vignette) :
    {suv, ct (ou None), spacing} ou None. À lâcher (del) dès que le recadrage est fait : Windows verrouille un fichier projeté."""
    if not fp:
        return None
    for d in (_inside(folder), _outside(folder)):
        if _manifest(d).get("full") == fp:
            try:
                meta = json.loads((d / "full.json").read_text(encoding="utf-8"))
                return {"suv": np.load(d / "full_suv.npy", mmap_mode="r"), "spacing": tuple(meta["spacing"]),
                        "ct": np.load(d / "full_ct.npy", mmap_mode="r") if meta["has_ct"] else None}
            except (OSError, ValueError, KeyError):
                return None
    return None


def set_pet(folder, fp, pet):
    """Ajoute le fichier PET de référence à un volume complet écrit sans elle (ancienne version) : relu vite ensuite."""
    for d in (_inside(folder), _outside(folder)):
        if _manifest(d).get("full") == fp:
            try:
                meta = json.loads((d / "full.json").read_text(encoding="utf-8"))
                meta["pet"] = pet
                _atomic(d / "full.json", lambda t: t.write_text(json.dumps(meta), encoding="utf-8"))
            except (OSError, ValueError):
                pass
            return


def load_full(folder, fp):
    """{suv, ct (ou None), spacing, origin, uid, choices} enregistrés sous l'empreinte `fp`, sinon None."""
    if not fp:
        return None
    for d in (_inside(folder), _outside(folder)):
        if _manifest(d).get("full") == fp:
            try:
                meta = json.loads((d / "full.json").read_text(encoding="utf-8"))
                suv = np.load(d / "full_suv.npy")
                ct = np.load(d / "full_ct.npy") if meta["has_ct"] else None
                o = meta["origin"]
                return {"suv": suv, "ct": ct, "spacing": tuple(meta["spacing"]), "origin": (np.array(o[0]), o[1], o[2]),
                        "uid": meta["uid"], "choices": meta["choices"], "pet": meta.get("pet", {})}
            except (OSError, ValueError, KeyError):
                return None
    return None


# --- les trois résultats ---

def drop(folder, kind):
    """Oublie le résultat `kind` (périmé : les organes dont il dépend ont été recalculés)."""
    if not folder or not os.path.isdir(folder):
        return
    for d in (_inside(folder), _outside(folder)):
        m = _manifest(d)
        if m.pop(kind, None) is not None:
            try:
                _atomic(d / MANIFEST, lambda p: p.write_text(json.dumps(m), encoding="utf-8"))
            except OSError:
                pass


def method_of(res):
    """Méthode qui a produit `res` : (labels, infos, detail) vient de TotalSegmentator, (labels, infos) des règles."""
    return "totalseg" if len(res) > 2 else "regles"


def _copy_key(folder, uid):
    """Empreinte sans les dates des fichiers : un calcul TotalSegmentator fait sur un ordinateur reste lisible après copie du
    dossier (tablette), où la copie change les dates. Nombre et taille des fichiers, série CT et ALGO_VERSION doivent concorder."""
    try:
        pref = petscan.pet_pref()
        return hashlib.sha256(f"copie|{ALGO_VERSION}|{uid}|{_signature(folder).rsplit('|', 1)[0]}{pref and '|' + pref}".encode()).hexdigest()
    except OSError:
        return None


def set_active(folder, fp, method):
    """Note la méthode des organes à rouvrir, si son résultat est à jour."""
    for d in (_inside(folder), _outside(folder)):
        mf = _manifest(d)
        if fp and mf.get(f"organs_{method}") == fp:
            mf["organs_actif"] = method
            try:
                _atomic(d / MANIFEST, lambda p: p.write_text(json.dumps(mf), encoding="utf-8"))
            except OSError:
                pass
            return


def save_organs(folder, fp, res, uid=None):
    """Les deux méthodes sont gardées côte à côte (`organs_regles`, `organs_totalseg`) ; la dernière calculée est celle qu'on rouvre."""
    m = method_of(res)
    extra = {"detail": res[2]} if len(res) > 2 else {}
    save(folder, f"organs_{m}", fp, labels=res[0], info=np.array(json.dumps(res[1])), **extra)
    set_active(folder, fp, m)
    if fp and m == "totalseg":
        for d in (_inside(folder), _outside(folder)):
            mf = _manifest(d)
            if mf.get("organs_totalseg") == fp:
                mf["organs_totalseg_copie"] = _copy_key(folder, uid)
                try:
                    _atomic(d / MANIFEST, lambda p: p.write_text(json.dumps(mf), encoding="utf-8"))
                except OSError:
                    pass
                return


def active_method(folder, fp):
    """Méthode des derniers organes calculés pour cette empreinte ("regles" à défaut)."""
    for d in (_inside(folder), _outside(folder)):
        mf = _manifest(d)
        if mf.get("organs_actif") in ("regles", "totalseg") and mf.get(f"organs_{mf['organs_actif']}") == fp:
            return mf["organs_actif"]
    return "regles"


def _load_copied(folder, uid):
    key = _copy_key(folder, uid)
    for d in (_inside(folder), _outside(folder)):
        if key and _manifest(d).get("organs_totalseg_copie") == key:
            try:
                with np.load(d / "organs_totalseg.npz", allow_pickle=False) as z:
                    return {k: z[k] for k in z.files}
            except (OSError, ValueError):
                return None
    return None


def load_organs(folder, fp, method=None, uid=None):
    """Organes de `method` ; sans méthode, les derniers calculés. TotalSegmentator : aussi depuis un dossier copié."""
    z = load(folder, f"organs_{method or active_method(folder, fp)}", fp)
    if not z and not method:
        z = load(folder, "organs", fp)  # cache écrit avant la séparation par méthode
    if not z and fp and method != "regles":
        z = _load_copied(folder, uid)
    if not z:
        return None
    res = (z["labels"], {int(k): v for k, v in json.loads(str(z["info"])).items()})
    return (*res, z["detail"]) if "detail" in z else res


def save_nodes(folder, fp, nodes, method="regles"):
    save(folder, f"nodes_{method}", fp, nodes=np.array(json.dumps(nodes)))


def load_nodes(folder, fp, method="regles"):
    z = load(folder, f"nodes_{method}", fp)
    return z and json.loads(str(z["nodes"]))


def save_mips(folder, fp, frames):
    save(folder, "mips", fp, **{str(a): f for a, f in frames.items()})


def load_mips(folder, fp):
    z = load(folder, "mips", fp)
    return z and {int(a): f for a, f in z.items()}


def save_reduced(folder, fp, q, c, meta):
    """Séance réduite du pool (`series.reduce` : TEP uint8, CT uint8 ou None) et ses nombres (espacement, forme, k, SUV max).
    Changer `series.reduce`, `factor` ou les constantes de réduction demande d'incrémenter ALGO_VERSION."""
    save(folder, "reduced", fp, suv=q, ct=np.zeros(0, np.uint8) if c is None else c, meta=np.array(json.dumps(meta)))


def load_reduced(folder, fp):
    """(q, c ou None, meta) ou None."""
    z = load(folder, "reduced", fp)
    return z and (z["suv"], z["ct"] if z["ct"].size else None, json.loads(str(z["meta"])))


def align_key(fp_session, fp_ref):
    """Empreinte d'un alignement : la séance ET la référence sur lesquelles il a été calculé ; None si l'une est inconnue."""
    return hashlib.sha256(f"{fp_session}|{fp_ref}".encode()).hexdigest() if fp_session and fp_ref else None


def save_align(folder, key, A, b, info):
    save(folder, "align", key, A=np.asarray(A, float), b=np.asarray(b, float), info=np.array(json.dumps(info, default=float)))


def load_align(folder, key):
    """(A, b, info) ou None."""
    z = load(folder, "align", key)
    return z and (z["A"], z["b"], json.loads(str(z["info"])))


# --- gestion (panneau « Données ») : les dossiers viennent du serveur (séances ouvertes), jamais de la page ---

GROUPS = {"volume": ("full",), "pool": ("reduced", "align"), "mip": ("mips",), "regles": ("organs_regles", "nodes_regles"),
          "totalseg": ("organs_totalseg", "nodes_totalseg")}


def _files_of(kind):
    return ("full_suv.npy", "full_ct.npy", "full.json") if kind == "full" else (f"{kind}.npz",)


def inventory(folder):
    """{groupe: {etat, octets}} du cache d'un dossier. etat : "absent", "ok" (à jour), "perime" (dossier ou version changés)
    ou "present" (non vérifiable : série CT inconnue sans volume complet)."""
    dirs = [d for d in (_inside(folder), _outside(folder)) if d.is_dir()]
    marks = [_manifest(d) for d in dirs]
    uid, known = None, False
    for d in dirs:
        try:
            uid, known = json.loads((d / "full.json").read_text(encoding="utf-8"))["uid"], True
            break
        except (OSError, ValueError, KeyError):
            pass
    fp, fpo = fingerprint(folder), fingerprint(folder, uid)
    out = {}
    for group, kinds in GROUPS.items():
        size = 0
        for d in dirs:
            for name in (n for k in kinds for n in _files_of(k)):
                try:
                    size += (d / name).stat().st_size
                except OSError:
                    pass
        main = kinds[0]
        want = fpo if group in ("regles", "totalseg") else fp
        etat = "absent"
        if size:
            etat = "ok" if want and any(m.get(main) == want for m in marks) else "perime"
            if etat == "perime" and group == "totalseg" and any(m.get("organs_totalseg_copie") == _copy_key(folder, uid) for m in marks):
                etat = "ok"
            if etat == "perime" and group in ("regles", "totalseg") and not known:
                etat = "present"
        out[group] = {"etat": etat, "octets": size}
    return out


def delete(folder, group):
    """Supprime un groupe de `GROUPS` pour ce dossier ; renvoie le nombre de fichiers supprimés."""
    n = 0
    for d in (_inside(folder), _outside(folder)):
        if not d.is_dir():
            continue
        m = _manifest(d)
        for kind in GROUPS[group]:
            m.pop(kind, None)
            m.pop(f"{kind}_copie", None)
            for name in _files_of(kind):
                try:
                    (d / name).unlink()
                    n += 1
                except OSError:
                    pass
        try:
            _atomic(d / MANIFEST, lambda p: p.write_text(json.dumps(m), encoding="utf-8"))
        except OSError:
            pass
    return n

def _dirs(folders):
    out = [d for f in folders if f for d in (_inside(f), _outside(f)) if d.is_dir()]
    cache = store.DIR / "cache"
    if cache.is_dir():
        out += [d for d in cache.iterdir() if d.is_dir() and d not in out]
    return out


def files(folders):
    """[{nom, octets}] des fichiers du cache (nom : dernier segment du dossier, jamais le chemin complet)."""
    out = []
    for d in _dirs(folders):
        owner = d.parent.name if d.name == NAME else d.name
        out += [{"nom": f"{owner}/{p.name}", "octets": p.stat().st_size} for p in sorted(d.iterdir()) if p.is_file()]
    return out


def folder_bytes(folder):
    """Octets du cache d'UN dossier (à côté du TEP et dans store.DIR), sans parcourir le reste."""
    n = 0
    for d in (_inside(folder), _outside(folder)):
        try:
            n += sum(p.stat().st_size for p in d.iterdir() if p.is_file())
        except OSError:
            pass
    return n


def clean_folder(folder):
    """Supprime le cache de CE dossier seulement (à côté du TEP et dans store.DIR) ; renvoie le nombre de fichiers."""
    n = 0
    for d in (_inside(folder), _outside(folder)):
        if d.is_dir():
            n += sum(1 for p in d.iterdir() if p.is_file())
            shutil.rmtree(d, ignore_errors=True)
    return n


def clean(folders):
    """Supprime tout le cache des `folders` (à côté du TEP et dans store.DIR) et celui de store.DIR ; renvoie le nombre de fichiers."""
    n = len(files(folders))
    for d in _dirs(folders):
        shutil.rmtree(d, ignore_errors=True)
    return n
