"""Cache disque facultatif (activé par défaut, décochable avant d'ouvrir un dossier) des calculs d'une séance : organes, ganglions candidats, MIP rotatif.
Emplacement : `.netscan_cache/` dans le dossier de la séance (le niveau qui contient le TEP et le CT quand ils sont côte à côte ; `viewer.session_root`) s'il est modifiable, sinon `<dossier de données>/cache/<empreinte
du chemin>/` (store.DIR). Ce sont des données dérivées du patient : rien n'est écrit si l'option est décochée ou forcée (`--no-calc-cache`), et jamais
quand une protection (verrou ou chiffrement) du dossier de données est active. Un résultat n'est relu que si l'empreinte du
dossier (nombre, taille et date des fichiers), de la série CT et de ALGO_VERSION n'a pas changé. Se vide depuis « Données »."""
import hashlib
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

import numpy as np

import petscan
import store

ALGO_VERSION = 9  # à incrémenter à chaque changement de organs.py, nodes.py ou du calcul du MIP : les anciens résultats sont ignorés
SUIVI = "+2"  # version du recalage par lésion du suivi (`tracking.local_shift`, `followup._depuis_origine`) : ne périme que les `follow@`, pas les autres caches
NAME = ".netscan_cache"
MANIFEST = "manifest.json"


ts_version = lambda: None  # version majeure de TotalSegmentator sur cet appareil, None s'il n'y est pas (branché par totalseg)
FORCED_OFF = bool(os.environ.get("PETSCAN_NO_CALC_CACHE"))  # désactivé au lancement (--no-calc-cache) : la case de la page n'y change rien


def enabled():
    """Option cochée (par défaut) et aucune protection du dossier de données (les fichiers du cache ne sont pas chiffrés)."""
    try:
        return not FORCED_OFF and store._secu() is None and bool(store.config().get("calc_cache"))
    except store.Locked:
        return False


# fichiers que le système ajoute ou réécrit (icône, vue de l'Explorateur, vignettes) : pas des données de la séance ; les compter
# invalidait tous les caches d'un SSD dès que Windows écrivait un desktop.ini (séances relues en entier depuis la tablette)
_OS_JUNK = {"desktop.ini", "thumbs.db", ".ds_store"}


def _signature(folder):
    n = size = mt = 0
    stack = [str(folder)]
    while stack:
        with os.scandir(stack.pop()) as it:
            for e in it:
                if e.is_dir(follow_symlinks=False):
                    if e.name != NAME:
                        stack.append(e.path)
                elif e.is_file(follow_symlinks=False) and e.name.lower() not in _OS_JUNK:
                    st = e.stat()
                    n, size, mt = n + 1, size + st.st_size, max(mt, st.st_mtime_ns)
    # date arrondie aux 2 s supérieures, comme sur une carte FAT/exFAT : une copie PC -> carte SD garde l'empreinte (et le cache)
    return f"{n}|{size}|{-(-mt // 2_000_000_000) * 2_000_000_000}"


def _pref(folder, sig):
    """Reconstruction TEP préférée ; sans réglage sur cet appareil, celle avec laquelle ce dossier a été lu (cache écrit sur le PC,
    relu sur la tablette) devient le réglage : mêmes SUV, et l'empreinte du PC concorde au lieu de tout relire."""
    pref = petscan.pet_pref()
    if pref:
        return "" if _read_as(folder, sig, pref) else pref
    for d in (_inside(folder), _outside(folder)):
        try:
            recon = json.loads((d / "full.json").read_text(encoding="utf-8")).get("pet", {}).get("recon")
        except (OSError, ValueError, AttributeError):
            continue
        if recon and isinstance(recon, str):
            try:
                store.set_config(pet_recon=recon)
            except store.Locked:
                pass
            return recon
    return ""


_READ_AS = {}  # (dossier, signature, réglage) -> bool : un en-tête lu une fois par dossier


def _read_as(folder, sig, pref):
    """Volume complet à jour écrit sans réglage (empreinte sans reconstruction) mais avec la reconstruction réglée depuis : le
    cache reste valable ; sans cela, un appareil qui adopte un réglage relisait tout le DICOM de ses autres dossiers."""
    key = (str(folder), sig, pref)
    if key not in _READ_AS:
        base, ok = hashlib.sha256(f"{ALGO_VERSION}|None|{sig}".encode()).hexdigest(), False
        for d in (_inside(folder), _outside(folder)):
            if _manifest(d).get("full") != base:
                continue
            try:
                pet = json.loads((d / "full.json").read_text(encoding="utf-8")).get("pet") or {}
                recon = pet.get("recon")
                if recon is None and pet.get("file"):
                    p = petscan.inside(folder, pet["file"])  # chemin relu du disque : jamais hors du dossier
                    h = p and petscan._header(p)
                    recon = h and str(h.get("ReconstructionMethod", "") or "").strip()
                ok = recon == pref
            except (OSError, ValueError, AttributeError):
                pass
            break
        _READ_AS[key] = ok
    return _READ_AS[key]


def _note_recon(folder, fp):
    """Volume complet à jour écrit sans la reconstruction choisie (≤ 1.1.1) : la lit dans l'en-tête de son fichier PET de
    référence (un seul fichier, de la série lue) et la note, pour qu'une tablette sans réglage la reprenne."""
    for d in (_inside(folder), _outside(folder)):
        if _manifest(d).get("full") != fp:
            continue
        try:
            meta = json.loads((d / "full.json").read_text(encoding="utf-8"))
            pet = meta.get("pet") or {}
            if "recon" in pet or not pet.get("file"):
                return
            p = petscan.inside(folder, pet["file"])
            h = p and petscan._header(p)
            if h is None:
                return
            meta["pet"] = {**pet, "recon": str(h.get("ReconstructionMethod", "") or "").strip()}
            _atomic(d / "full.json", lambda t: t.write_text(json.dumps(meta), encoding="utf-8"))
        except (OSError, ValueError, AttributeError):
            pass
        return


def fingerprint(folder, uid=None, sig=None):
    """Empreinte du dossier + série CT (uid) + version des algorithmes ; None si le cache est inactif ou le dossier illisible
    (séance de démonstration, dossier déplacé). sig : `signature` déjà lue (évite un nouveau parcours du dossier)."""
    if not enabled() or not folder or not os.path.isdir(folder):
        return None
    try:
        sig = sig or _signature(folder)
        pref = _pref(folder, sig)  # autre reconstruction TEP préférée : autre volume, donc autre empreinte
        fp = hashlib.sha256(f"{ALGO_VERSION}|{uid}|{sig}{pref and '|' + pref}".encode()).hexdigest()
    except OSError:
        return None
    if pref and uid is None:
        _note_recon(folder, fp)
    return fp


def signature(folder):
    """Fichiers du dossier (nombre, taille, date), à passer à `fingerprint` ; None si le cache est inactif ou le dossier illisible."""
    if not enabled() or not folder or not os.path.isdir(folder):
        return None
    try:
        return _signature(folder)
    except OSError:
        return None


def _inside(folder):
    return Path(folder) / NAME


def _outside(folder):
    return store.DIR / "cache" / hashlib.sha256(os.path.realpath(folder).encode()).hexdigest()[:16]


_LOCK = threading.RLock()  # les fils (volume, liste, MIP, organes) mettent le manifeste à jour en même temps


def _read(d):
    """Manifeste de d ; {} s'il n'existe pas ou s'il est abîmé (coupure pendant l'écriture : à réécrire) ; None s'il existe mais
    reste illisible (Windows refuse la lecture pendant un os.replace d'un autre fil) : en écrire un à partir de {} effaçait toutes
    les autres entrées (organes TotalSegmentator perdus)."""
    for i in range(5):
        try:
            with _LOCK:  # Windows refuse de remplacer un fichier en cours de lecture (`_edit`) : l'entrée écrite était perdue
                m = json.loads((d / MANIFEST).read_text(encoding="utf-8"))
            return m if isinstance(m, dict) else {}
        except (FileNotFoundError, ValueError):
            return {}
        except OSError:
            time.sleep(0.05 * (i + 1))
    return None


def _manifest(d):
    return _read(d) or {}


def _edit(d, change):
    """Lit, modifie (change(m) ; False : rien à écrire) et réécrit le manifeste de d, un fil à la fois ; rend ce qu'a rendu change."""
    with _LOCK:
        m = _read(d) if d.is_dir() else None
        if m is None:
            return False
        r = change(m)
        if r is not False:
            try:
                _atomic(d / MANIFEST, lambda p: p.write_text(json.dumps(m), encoding="utf-8"))
            except OSError:
                return False
        return r


def _slot(folder):
    """Dossier d'écriture : à côté du TEP s'il est modifiable (essai réel : un disque en lecture seule échoue ici), sinon dans store.DIR."""
    d = _inside(folder)
    try:
        d.mkdir(exist_ok=True)
        probe = d / f".probe-{os.getpid()}-{threading.get_ident()}"  # un par fil : sinon l'un efface celui de l'autre, qui part dans le repli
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


_KIND_LOCKS = {}  # {(dossier de cache, résultat): verrou} : deux fils n'écrivent jamais le même résultat en même temps


def _kind_lock(d, kind):
    return _KIND_LOCKS.setdefault((str(d), kind), threading.RLock())


def _commit(d, kind, fp, writes):
    """Écrit les fichiers {nom: écriture(chemin)} de `kind` puis note `fp` ; True si c'est fait. Tout est d'abord écrit à côté (un
    échec garde l'ancien résultat), puis l'entrée d'une autre empreinte est retirée avant le premier remplacement : jamais de
    nouvelles données annoncées sous l'ancienne empreinte."""
    tmps = [d / f"{name}.tmp" for name in writes]
    with _kind_lock(d, kind):
        try:
            for tmp, write in zip(tmps, writes.values()):
                write(tmp)
            old = _edit(d, lambda m: m.get(kind) not in (None, fp) and m.pop(kind))
            if _manifest(d).get(kind) not in (None, fp):
                return False
            for n, (tmp, name) in enumerate(zip(tmps, writes)):
                try:
                    os.replace(tmp, d / name)
                except OSError:  # fichier projeté par une lecture (Windows) : rien n'est remplacé, l'ancien résultat reste le sien
                    if not n and old:
                        _edit(d, lambda m: m.setdefault(kind, old))
                    raise
            return _edit(d, lambda m: m.update({kind: fp})) is not False
        finally:
            for tmp in tmps:
                try:
                    tmp.unlink()
                except OSError:  # déjà mis en place
                    pass


def save(folder, kind, fp, **arrays):
    """Enregistre `arrays` (tableaux numpy) sous `kind` ; True si c'est fait. Sans effet si le cache est inactif (l'empreinte a pu être
    calculée avant que l'option soit décochée) ; disque plein ou lecture seule : on garde seulement la mémoire."""
    if not fp or not enabled():
        return False
    try:
        return _commit(_slot(folder), kind, fp, {f"{kind}.npz": lambda p: _savez(p, arrays)})
    except OSError:
        return False


def load(folder, kind, fp):
    """{nom: tableau} enregistré sous `kind` si son empreinte est `fp`, sinon None."""
    if not fp:
        return None
    for d in (_inside(folder), _outside(folder)):
        if _manifest(d).get(kind) == fp:
            try:
                with np.load(d / f"{kind}.npz", allow_pickle=False) as z:
                    return {k: z[k] for k in z.files}
            except Exception:  # fichier abîmé (copie sur carte SD : BadZipFile « Bad CRC-32 », EOFError) : recalculé, pas d'échec muet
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


def room_for_full(folder, need):
    """Place pour un volume complet de `need` octets : il doit rester le double, l'ancien volume (remplacé) compté comme libre.
    Faux si le cache est inactif, sans rien créer dans le dossier de la séance."""
    if not enabled():
        return False
    d = _slot(folder)
    old = sum((d / n).stat().st_size for n in _files_of(d, "full") if (d / n).is_file())
    return shutil.disk_usage(d).free + old >= 2 * need


def save_full(folder, fp, suv, ct, spacing, origin, uid, choices, pet=None, force=False):
    """Enregistre le volume complet : suv (float32), ct (int16 ou None) et ce qu'il faut pour le remonter sans le DICOM (espacement,
    origine DICOM, série CT choisie, séries CT proposées) ; True s'il est sur disque. Sans effet si le cache est inactif, si le disque est trop juste ou si le
    volume est déjà écrit (sauf force : recréation)."""
    if not fp or not enabled():
        return False
    try:
        d = _slot(folder)
        meta = {"spacing": [float(v) for v in spacing], "origin": [[float(v) for v in origin[0]], float(origin[1]), float(origin[2])],
                "uid": uid, "has_ct": ct is not None, "choices": choices, "pet": pet or {}}
        writes = {"full_suv.npy": lambda t: _npy(t, np.ascontiguousarray(suv, np.float32)),
                  "full_ct.npy": lambda t: _npy(t, np.ascontiguousarray(ct, np.int16)),
                  "full.json": lambda t: t.write_text(json.dumps(meta), encoding="utf-8")}
        if ct is None:
            del writes["full_ct.npy"]
        with _kind_lock(d, "full"):  # deux lectures du même dossier : la seconde trouve le volume déjà écrit
            if full_cached(folder, fp) and not force:
                return True
            return room_for_full(folder, suv.nbytes + (0 if ct is None else ct.nbytes)) and _commit(d, "full", fp, writes)
    except (OSError, ValueError, TypeError):
        return False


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


def full_ct(folder, fp):
    """CT seul du volume complet enregistré sous `fp` (CT de la référence du suivi : ~0,1 s au lieu de relire le DICOM), sinon None."""
    for d in (_inside(folder), _outside(folder)) if fp else ():
        if _manifest(d).get("full") == fp:
            try:
                return np.load(d / "full_ct.npy") if json.loads((d / "full.json").read_text(encoding="utf-8"))["has_ct"] else None
            except (OSError, ValueError, KeyError):
                return None
    return None


# --- les trois résultats ---

def _k(kind, uid=None):
    """Nom du résultat `kind` pour la série CT `uid` : chaque série garde ses organes et ganglions (une seule fiche par type
    faisait qu'afficher une autre série CT écrasait ceux de la première)."""
    return f"{kind}@{hashlib.sha1(uid.encode()).hexdigest()[:8]}" if uid else kind


def _load_uid(folder, kind, fp, uid):
    """`kind` de la série `uid`, ou à défaut celui écrit avant la séparation par série (l'empreinte contient la série : s'il est à jour, c'est la bonne)."""
    return load(folder, _k(kind, uid), fp) or (load(folder, kind, fp) if uid else None)


def drop(folder, kind, uid=None):
    """Oublie le résultat `kind` (périmé : les organes dont il dépend ont été recalculés)."""
    if not folder or not os.path.isdir(folder):
        return
    for d in (_inside(folder), _outside(folder)):
        _edit(d, lambda m: (m.pop(_k(kind, uid), None) is not None) | (m.pop(kind, None) is not None))


def method_of(res):
    """Méthode qui a produit `res` : (labels, infos, detail) vient de TotalSegmentator, (labels, infos) des règles."""
    return "totalseg" if len(res) > 2 else "regles"


def _copy_key(folder, uid, sig=None):
    """Empreinte sans les dates des fichiers : un calcul TotalSegmentator fait sur un ordinateur reste lisible après copie du
    dossier (tablette), où la copie change les dates. Nombre et taille des fichiers, série CT et ALGO_VERSION doivent concorder."""
    try:
        sig = sig or _signature(folder)
        pref = _pref(folder, sig)
        return hashlib.sha256(f"copie|{ALGO_VERSION}|{uid}|{sig.rsplit('|', 1)[0]}{pref and '|' + pref}".encode()).hexdigest()
    except OSError:
        return None


def set_active(folder, fp, method, uid=None):
    """Note la méthode des organes à rouvrir, si son résultat est à jour."""
    def change(m):
        if fp not in (m.get(_k(f"organs_{method}", uid)), m.get(f"organs_{method}")):
            return False
        m["organs_actif"] = method
        return True
    for d in (_inside(folder), _outside(folder)):
        if fp and _edit(d, change):
            return


def save_organs(folder, fp, res, uid=None, sig=None):
    """Les deux méthodes sont gardées côte à côte (`organs_regles`, `organs_totalseg`) ; la dernière calculée est celle qu'on rouvre."""
    m = method_of(res)
    extra = {"detail": res[2], "version": np.array(ts_version() or "")} if len(res) > 2 else {}
    save(folder, _k(f"organs_{m}", uid), fp, labels=res[0], info=np.array(json.dumps(res[1])), **extra)
    set_active(folder, fp, m, uid)
    if fp and m == "totalseg":
        key = _copy_key(folder, uid, sig)

        def change(m):
            if m.get(_k("organs_totalseg", uid)) != fp:
                return False
            m[_k("organs_totalseg_copie", uid)] = key
            return True
        for d in (_inside(folder), _outside(folder)):
            if _edit(d, change):
                return


# --- sortie brute de TotalSegmentator : les organes gardés plus haut sont ce que l'appli en fait, avec ses propres règles. Si ces
# règles changent (ALGO_VERSION), ils sont refaits d'après cette sortie, sans relancer le modèle (plusieurs minutes) ---
RAW = "totalseg_brut"


def _raw_key(ct, spacing):
    """Empreinte de ce que lit le modèle (voxels du CT et espacement), et de rien d'autre : ni dates de fichiers, ni ALGO_VERSION."""
    a = np.ascontiguousarray(ct, np.int16)
    h = hashlib.sha256(f"{a.shape}|{[round(float(v), 3) for v in spacing]}".encode())
    h.update(a.reshape(-1).view(np.uint8))
    return h.hexdigest()


def raw_labels(folder, ct, spacing, version, compute):
    """Sortie brute gardée pour ce CT et cette version majeure de TotalSegmentator, sinon `compute()`, gardé pour la prochaine fois.
    Un fichier par CT lu et par version : une autre reconstruction TEP (autre grille) n'écrase pas la première."""
    if not folder or not os.path.isdir(folder) or not enabled():
        return compute()
    key = _raw_key(ct, spacing)
    kind = f"{RAW}@{key[:12]}-v{version}"
    z = load(folder, kind, key)
    if z and "labels" in z:
        return z["labels"]
    raw = compute()
    save(folder, kind, key, labels=raw)
    return raw


def active_method(folder, fp, uid=None):
    """Méthode des derniers organes calculés pour cette empreinte ("regles" à défaut)."""
    for d in (_inside(folder), _outside(folder)):
        mf = _manifest(d)
        a = mf.get("organs_actif")
        if a in ("regles", "totalseg") and fp in (mf.get(_k(f"organs_{a}", uid)), mf.get(f"organs_{a}")):
            return a
    return "regles"


def _load_copied(folder, uid, sig=None):
    key = _copy_key(folder, uid, sig)
    for d in (_inside(folder), _outside(folder)):
        for kind in {_k("organs_totalseg", uid), "organs_totalseg"}:
            if key and _manifest(d).get(kind.replace("organs_totalseg", "organs_totalseg_copie", 1)) == key:
                try:
                    with np.load(d / f"{kind}.npz", allow_pickle=False) as z:
                        return {k: z[k] for k in z.files}
                except Exception:  # fichier abîmé : comme absent (voir `load`)
                    return None
    return None


def _organ_info(v):
    """Fiche d'un organe relue du disque, envoyée à la page : nombres, nom court et couleur #rrggbb seulement."""
    out = {k: x for k, x in v.items() if isinstance(x, (int, float))}
    if "nom" in v:
        out["nom"] = str(v["nom"])[:80]
    if "couleur" in v:
        out["couleur"] = v["couleur"] if re.fullmatch(r"#[0-9a-fA-F]{6}", str(v["couleur"])) else "#888888"
    return out


def _same_version(z):
    """Organes de la version majeure de TotalSegmentator présente ? Sans version notée : 2, seule version prise en charge jusque-là.
    Version inconnue d'un côté, ou appareil sans TotalSegmentator : gardés."""
    v = str(z["version"]) if "version" in z else "2"
    return not v or (ts_version() or v) == v


def load_organs(folder, fp, method=None, uid=None, sig=None):
    """Organes de `method` ; sans méthode, les derniers calculés. TotalSegmentator : aussi depuis un dossier copié.
    sig : `signature` déjà lue (évite un nouveau parcours du dossier)."""
    z = _load_uid(folder, f"organs_{method or active_method(folder, fp, uid)}", fp, uid)
    if not z and not method:
        z = load(folder, "organs", fp)  # cache écrit avant la séparation par méthode
    if not z and fp and method != "regles":
        z = _load_copied(folder, uid, sig)
    if not z or ("detail" in z and not _same_version(z)):
        return None
    res = (z["labels"], {int(k): _organ_info(v) for k, v in json.loads(str(z["info"])).items()})
    return (*res, z["detail"]) if "detail" in z else res


def save_nodes(folder, fp, nodes, method="regles", uid=None):
    save(folder, _k(f"nodes_{method}", uid), fp, nodes=np.array(json.dumps(nodes)))


def load_nodes(folder, fp, method="regles", uid=None):
    z = _load_uid(folder, f"nodes_{method}", fp, uid)
    return z and json.loads(str(z["nodes"]))


def save_mips(folder, fp, frames):
    return save(folder, "mips", fp, **{str(a): f for a, f in frames.items()})


def load_mips(folder, fp):
    z = load(folder, "mips", fp)
    return z and {int(a): f for a, f in z.items()}


def save_reduced(folder, fp, q, c, meta):
    """Séance réduite du pool (`series.reduce` : TEP uint8, CT uint8 ou None) et ses nombres (espacement, forme, k, SUV max).
    Changer `series.reduce`, `factor` ou les constantes de réduction demande d'incrémenter ALGO_VERSION."""
    return save(folder, "reduced", fp, suv=q, ct=np.zeros(0, np.uint8) if c is None else c, meta=np.array(json.dumps(meta)))


def load_reduced(folder, fp):
    """(q, c ou None, meta) ou None."""
    z = load(folder, "reduced", fp)
    return z and (z["suv"], z["ct"] if z["ct"].size else None, json.loads(str(z["meta"])))


def align_key(fp_session, fp_ref):
    """Empreinte d'un alignement : la séance ET la référence sur lesquelles il a été calculé ; None si l'une est inconnue."""
    return hashlib.sha256(f"{fp_session}|{fp_ref}".encode()).hexdigest() if fp_session and fp_ref else None


def save_align(folder, key, A, b, info):
    # une fiche par référence : à l'ouverture, la liste aligne d'abord sur la référence par défaut puis sur celle enregistrée
    # (connue quand sa date est lue) ; une fiche unique s'écrasait et les deux alignements étaient recalculés à chaque fois
    if key:
        save(folder, f"align@{key[:16]}", key, A=np.asarray(A, float), b=np.asarray(b, float), info=np.array(json.dumps(info, default=float)))


def load_align(folder, key):
    """(A, b, info) ou None."""
    z = (load(folder, f"align@{key[:16]}", key) or load(folder, "align", key)) if key else None  # "align" : fiche unique (≤ 1.1.3)
    return z and (z["A"], z["b"], json.loads(str(z["info"])))


def save_follow(folder, key, f, vox):
    """Recalage du suivi d'une séance sur une référence (`followup._follow`) : décalage global, rotation rigide et décalage
    raffiné par lésion, avec ce qui l'a produit, `vox` {id: voxel de référence, suivi de la date et du voxel d'origine si la
    lésion a été recalée depuis cette séance}. Aucune mesure, aucune identité."""
    if key:
        M, off = f["rigid"] if f["rigid"] is not None else ((), ())
        info = {**{k: f[k] for k in ("shift", "score", "method", "rigid_info", "cache")}, "vox": vox}
        save(folder, f"follow@{key[:16]}", key + SUIVI, M=np.asarray(M, float), off=np.asarray(off, float),
             info=np.array(json.dumps(info, default=lambda o: o.tolist())))  # nombres et tableaux numpy


def load_follow(folder, key):
    """{shift, score, method, rigid, rigid_info, cache, vox} ou None."""
    z = load(folder, f"follow@{key[:16]}", key + SUIVI) if key else None
    if z is None:
        return None
    info = json.loads(str(z["info"]))
    return {**info, "shift": tuple(info["shift"]), "cache": {k: tuple(v) for k, v in info["cache"].items()},
            "rigid": (z["M"], z["off"]) if z["M"].size else None}


# --- gestion (panneau « Données ») : les dossiers viennent du serveur (séances ouvertes), jamais de la page ---

GROUPS = {"volume": ("full",), "pool": ("reduced", "align", "follow"), "mip": ("mips",), "regles": ("organs_regles", "nodes_regles"),
          "totalseg": ("organs_totalseg", "nodes_totalseg", RAW)}


def _files_of(d, kind):
    """Fichiers de `kind` dans le dossier de cache d (organes et ganglions : un par série CT)."""
    return ["full_suv.npy", "full_ct.npy", "full.json"] if kind == "full" else [p.name for p in d.glob(f"{kind}*.npz")]


def inventory(folder):
    """{groupe: {etat, octets}} du cache d'un dossier. etat : "absent", "ok" (à jour), "perime" (dossier ou version changés)
    ou "present" (non vérifiable : série CT inconnue sans volume complet)."""
    dirs = [d for d in (_inside(folder), _outside(folder)) if d.is_dir()]
    marks = [_manifest(d) for d in dirs]
    uid, known, uids = None, False, []
    for d in dirs:
        try:
            meta = json.loads((d / "full.json").read_text(encoding="utf-8"))
            uid, known = meta["uid"], True
            uids = [c["uid"] for c in meta.get("choices", [])]  # organes d'une autre série CT que celle par défaut : à jour aussi
            break
        except (OSError, ValueError, KeyError):
            pass
    uids = [uid] + [u for u in uids if u != uid]
    sig = signature(folder)  # un seul parcours du dossier (~2,5 s sur la carte SD d'un téléphone)
    fp = fingerprint(folder, sig=sig)
    fpo = {fingerprint(folder, u, sig) for u in uids} - {None}
    out = {}
    for group, kinds in GROUPS.items():
        size = 0
        for d in dirs:
            for name in (n for k in kinds for n in _files_of(d, k)):
                try:
                    size += (d / name).stat().st_size
                except OSError:
                    pass
        main = kinds[0]
        want = fpo if group in ("regles", "totalseg") else {fp} - {None}
        etat = "absent"
        if size:
            etat = "ok" if any(v in want for m in marks for k, v in m.items() if k == main or k.startswith(main + "@")) else "perime"
            if etat == "perime" and group == "totalseg" and any(
                    v == _copy_key(folder, u, sig) for m in marks for k, v in m.items() if k.startswith("organs_totalseg_copie") for u in uids):
                etat = "ok"
            if etat == "perime" and group in ("regles", "totalseg") and not known:
                etat = "present"
            if group == "totalseg" and etat != "absent":
                etat = _ts_state(dirs, etat)
        out[group] = {"etat": etat, "octets": size}
    return out


def _ts_state(dirs, etat):
    """État du groupe TotalSegmentator : « périmé » si les organes sont d'une autre version majeure, « présent » s'il ne reste que
    la sortie brute de cette version, d'après laquelle ils se refont."""
    if etat == "ok":
        for p in (p for d in dirs for p in d.glob("organs_totalseg*.npz")):
            try:
                with np.load(p, allow_pickle=False) as z:
                    if _same_version(z):
                        return etat
            except Exception:  # fichier abîmé : recalculé à la lecture
                pass
        etat = "perime"
    v = ts_version()
    return "present" if v and etat == "perime" and any(p for d in dirs for p in d.glob(f"{RAW}@*-v{v}.npz")) else etat


def delete(folder, group, kinds=None):
    """Supprime un groupe de `GROUPS` (ou seulement ses résultats `kinds`) pour ce dossier ; renvoie le nombre de fichiers supprimés."""
    kinds = kinds or GROUPS[group]
    n = 0
    for d in (_inside(folder), _outside(folder)):
        if not d.is_dir():
            continue
        _edit(d, lambda m: [m.pop(k) for kind in kinds for k in [k for k in m if k == kind or k.startswith((kind + "@", kind + "_copie"))]])
        for kind in kinds:
            for name in _files_of(d, kind):
                try:
                    (d / name).unlink()
                    n += 1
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


def clean(folders, keep_ts=False):
    """Supprime tout le cache des `folders` (à côté du TEP et dans store.DIR) et celui de store.DIR ; renvoie le nombre de fichiers.
    keep_ts (recalcul, et non suppression demandée) : garde les sorties brutes de TotalSegmentator, ou à défaut (calcul fait
    avant qu'elles soient gardées) ses organes, qu'il faudrait sinon plusieurs minutes pour refaire."""
    n = 0
    for d in _dirs(folders):
        keep = next((k for k in (RAW, "organs_totalseg") if any(d.glob(f"{k}*.npz"))), None) if keep_ts else None
        gone = [p for p in d.iterdir() if p.is_file() and not (keep and (p.name == MANIFEST or p.name.startswith(keep)))]
        n += len(gone)
        if not keep:
            shutil.rmtree(d, ignore_errors=True)
            continue
        _edit(d, lambda m: [m.pop(k) for k in list(m) if not k.startswith(keep)])
        for p in gone:
            try:
                p.unlink()
            except OSError:
                pass
    return n
