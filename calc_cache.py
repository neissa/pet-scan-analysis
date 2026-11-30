"""Cache disque facultatif (activé par défaut, décochable avant d'ouvrir un dossier) des calculs d'une séance : organes, ganglions candidats, MIP rotatif.
Emplacement : `.netscan_cache/` à côté du TEP (le dossier ouvert) s'il est modifiable, sinon `<dossier de données>/cache/<empreinte
du chemin>/` (store.DIR). Ce sont des données dérivées du patient : rien n'est écrit si l'option est décochée ou forcée (`--no-calc-cache`), et jamais
quand une protection (verrou ou chiffrement) du dossier de données est active. Un résultat n'est relu que si l'empreinte du
dossier (nombre, taille et date des fichiers), de la série CT et de ALGO_VERSION n'a pas changé. Se vide depuis « Données »."""
import hashlib
import json
import os
import shutil
from pathlib import Path

import numpy as np

import store

ALGO_VERSION = 2 # à incrémenter à chaque changement de organs.py, nodes.py ou du calcul du MIP : les anciens résultats sont ignorés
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
        return hashlib.sha256(f"{ALGO_VERSION}|{uid}|{_signature(folder)}".encode()).hexdigest()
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


# --- les trois résultats ---

def save_organs(folder, fp, res):
    save(folder, "organs", fp, labels=res[0], info=np.array(json.dumps(res[1])))


def load_organs(folder, fp):
    z = load(folder, "organs", fp)
    return z and (z["labels"], {int(k): v for k, v in json.loads(str(z["info"])).items()})


def save_nodes(folder, fp, nodes):
    save(folder, "nodes", fp, nodes=np.array(json.dumps(nodes)))


def load_nodes(folder, fp):
    z = load(folder, "nodes", fp)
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


def clean(folders):
    """Supprime tout le cache des `folders` (à côté du TEP et dans store.DIR) et celui de store.DIR ; renvoie le nombre de fichiers."""
    n = len(files(folders))
    for d in _dirs(folders):
        shutil.rmtree(d, ignore_errors=True)
    return n
