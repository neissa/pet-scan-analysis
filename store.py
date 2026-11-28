"""Seul stockage sur disque de l'appli : un dossier dédié (réglages, dossiers récents, cartes de lésions de référence).
Patients pseudonymisés : un patient = empreinte SHA-256 (sel aléatoire local) de l'identifiant + date de naissance ;
jamais de nom, d'identifiant ni de date de naissance en clair. Tout se supprime depuis le panneau « Données ».

Chiffrement optionnel (désactivé par défaut) : clé dérivée de la phrase secrète par scrypt (stdlib), fichiers chiffrés et
authentifiés par Fernet (bibliothèque `cryptography`, dépendance optionnelle). La phrase et la clé ne vivent qu'en mémoire
du processus ; phrase oubliée = données perdues. `securite.json` (en clair : sel, paramètres scrypt, vérificateur, délai)
signale le verrou ; sans lui, rien ne change."""
import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import threading
import time
from pathlib import Path

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:  # dépendance optionnelle : pip install -e .[chiffrement]
    Fernet, InvalidToken = None, ValueError

# PETSCAN_CONFIG (appli Android) : ancien fichier de réglages ; le dossier de données est à côté.
_CFG = os.environ.get("PETSCAN_CONFIG")
DIR = Path(_CFG).parent / "netscan" if _CFG else Path.home() / ".netscan"
LEGACY = [Path(_CFG)] if _CFG else [Path.home() / ".pet-scan-analysis.json"]  # migrés puis supprimés
_KEY = re.compile(r"^[0-9a-f]{64}$")
SECU = "securite.json"
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}  # ~32 Mo, ~0,1 s par essai
_LOCK = threading.RLock()  # migration et déverrouillage : un seul à la fois (les essais de phrase sont donc sérialisés)
_S = {"fernet": None, "token": None, "seen": 0.0, "fails": 0, "until": 0.0}  # session : mémoire du processus seulement
_now = time.monotonic


class Locked(Exception):
    """Données chiffrées ou verrouillées : déverrouiller d'abord (phrase secrète)."""


class Retry(Exception):
    """Trop d'essais de phrase secrète : attendre `self.args[0]` secondes."""


def _secu():
    try:
        return json.loads((DIR / SECU).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _expired(s):
    return _S["token"] is not None and _now() - _S["seen"] > s["idle_min"] * 60


def _fernet():
    """None si les fichiers sont en clair ; le chiffreur s'ils sont chiffrés et déverrouillés ; Locked sinon."""
    s = _secu()
    if not (s and s.get("chiffre")):
        return None
    if _expired(s):  # inactivité : la clé est oubliée au premier accès après expiration
        lock()
    if _S["fernet"] is None:
        raise Locked("données verrouillées")
    return _S["fernet"]


def _load(path, f=False):
    """Contenu (octets, déchiffré) ou None. Un fichier resté en clair (migration interrompue) reste lisible."""
    f = _fernet() if f is False else f
    try:
        b = path.read_bytes()
    except OSError:
        return None
    try:
        return f.decrypt(b) if f and b.startswith(b"gAAAAA") else b  # « gAAAAA » : en-tête d'un jeton Fernet
    except InvalidToken:
        return None


def _read(path, default):
    b = _load(path)
    try:
        return default if b is None else json.loads(b)
    except ValueError:
        return default


def _put(path, data, f):
    """Écriture atomique : fichier temporaire puis remplacement (jamais de fichier à moitié écrit). Chiffré AVANT
    l'écriture du temporaire : aucun octet en clair sur le disque quand le chiffrement est actif."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(f.encrypt(data) if f else data)
    os.replace(tmp, path)


def _write(path, obj, raw=False):
    _put(path, (obj if raw else json.dumps(obj, ensure_ascii=False)).encode("utf-8"), _fernet())


def config():
    """Réglages {recent: [...], recent_on: bool} ; migre l'ancien fichier de dossiers récents (puis le supprime)."""
    cfg = {"recent": [], "recent_on": False, **_read(DIR / "config.json", {})}
    for old in LEGACY:
        if old.is_file():
            rec = _read(old, {}).get("recent", [])
            cfg["recent"] = list(dict.fromkeys(cfg["recent"] + [r for r in rec if isinstance(r, str)]))[:8]
            _write(DIR / "config.json", cfg)
            old.unlink()
    return cfg


def set_config(**kw):
    _write(DIR / "config.json", {**config(), **kw})


def recent():
    """Dossiers récents ; vide tant que l'option n'est pas activée (désactivée par défaut) ou si les données sont verrouillées."""
    try:
        c = config()
    except Locked:
        return []
    return c["recent"] if c["recent_on"] else []


def remember(folder):
    try:
        c = config()
        if c["recent_on"]:
            set_config(recent=([folder] + [f for f in c["recent"] if f != folder])[:8])
    except Locked:  # verrouillé : on n'écrit rien, l'ouverture de la séance continue
        pass


def _salt(create):
    p = DIR / "salt"
    b = _load(p)
    if b:
        return b.decode("ascii").strip()
    if not create:
        return None
    s = secrets.token_hex(32)
    _write(p, s, raw=True)
    return s


def patient_key(patient, create=False):
    """Pseudonyme stable du patient (identifiant + naissance des en-têtes) ; None sans identifiant, ou sans sel local
    si create=False (rien n'est écrit tant qu'aucune référence n'est définie)."""
    pid = str(patient.get("Identifiant") or "").strip()
    s = _salt(create) if pid else None
    return hashlib.sha256(f"{s}\0{pid}\0{patient.get('Naissance', '')}".encode()).hexdigest() if s else None


def _pfile(key):
    if not isinstance(key, str) or not _KEY.match(key):  # la clé vient de la page : jamais de chemin arbitraire
        raise ValueError("patient inconnu")
    return DIR / "patients" / f"{key}.json"


def load_map(key):
    return _read(_pfile(key), None)


def save_map(key, m):
    _write(_pfile(key), m)


def date_key(d):
    """« JJ/MM/AAAA » -> tri chronologique."""
    p = str(d).split("/")
    return tuple(reversed(p)) if len(p) == 3 else (str(d),)


def maps():
    """[(clé, carte)] de tous les patients mémorisés."""
    return [(p.stem, m) for p in sorted((DIR / "patients").glob("*.json")) if _KEY.match(p.stem) and (m := _read(p, None))]


def _files(what="all", key=None):
    if what == "patient":
        p = _pfile(key)
        return [p] if p.is_file() else []
    if what == "recent":
        return [DIR / "config.json"] if (DIR / "config.json").is_file() else []
    return sorted(p for p in DIR.rglob("*") if p.is_file()) if DIR.is_dir() else []


def preview(what, key=None):
    """Fichiers concernés par une suppression : [{nom, octets}] (chemins relatifs au dossier de données, sans identité)."""
    return [{"nom": p.relative_to(DIR).as_posix(), "octets": p.stat().st_size} for p in _files(what, key)]


def inventory():
    ms = maps()
    c = config()
    files = preview("all")
    return {"patients": len(ms), "lesions": sum(len(m.get("lesions", [])) for _, m in ms),
            "dates": sum(len(m.get("dates", {})) for _, m in ms), "fichiers": files,
            "octets": sum(f["octets"] for f in files), "recents": len(c["recent"]), "recent_on": c["recent_on"]}


def delete(what, key=None):
    """Supprime un patient, les dossiers récents ou tout ; renvoie le nombre de fichiers supprimés ou vidés."""
    if what == "recent":
        n = len(_files("recent"))
        if n:
            set_config(recent=[])
        return n
    if what not in ("patient", "all"):
        raise ValueError("suppression inconnue")
    files = _files(what, key)
    for p in files:
        p.unlink()
    if what == "all":
        for d in sorted((p for p in DIR.rglob("*") if p.is_dir()), reverse=True) + [DIR]:
            try:
                d.rmdir()
            except OSError:
                pass
        lock()  # securite.json supprimé avec le reste : plus de verrou ni de clé
    return len(files)


# --- Chiffrement optionnel du dossier de données ---

def crypto_ok():
    return Fernet is not None


def _derive(phrase, s):
    """(clé Fernet, vérificateur hex) dérivés de la phrase par scrypt : 32 octets de clé, 32 de vérificateur."""
    if not isinstance(phrase, str) or not phrase:
        raise ValueError("phrase secrète vide")
    k = hashlib.scrypt(phrase.encode("utf-8"), salt=bytes.fromhex(s["salt"]), n=s["n"], r=s["r"], p=s["p"],
                       maxmem=256 * s["r"] * s["n"], dklen=64)
    return base64.urlsafe_b64encode(k[:32]), k[32:].hex()


def status():
    """État affiché dans le panneau : bibliothèque disponible, chiffrement actif, déverrouillé."""
    s = _secu()
    return {"crypto": crypto_ok(), "chiffre": bool(s and s.get("chiffre")), "ouvert": not (s and s.get("chiffre")) or _S["fernet"] is not None}


def _data_files():
    return [p for p in _files("all") if p.name != SECU and not p.name.endswith(".tmp")]


def enable(phrase):
    """Chiffre en place tout le dossier de données avec une nouvelle phrase secrète (au moins 8 caractères)."""
    if not crypto_ok():
        raise ValueError("chiffrement indisponible : installez la bibliothèque cryptography (pip install -e .[chiffrement])")
    if not isinstance(phrase, str) or len(phrase) < 8:
        raise ValueError("phrase secrète trop courte (8 caractères au moins)")
    with _LOCK:
        if _secu():
            raise ValueError("chiffrement déjà actif")
        s = {"version": 1, "salt": secrets.token_hex(16), **SCRYPT, "chiffre": True}
        key, s["verif"] = _derive(phrase, s)
        contents = [(p, _load(p, None)) for p in _data_files()]  # lus en clair avant la bascule
        _put(DIR / SECU, json.dumps(s).encode(), None)  # dès ici, un fichier encore clair reste lisible (migration interrompue)
        _S["fernet"] = Fernet(key)
        for p, b in contents:
            if b is not None:
                _put(p, b, _S["fernet"])


def unlock(phrase):
    """Garde la clé en mémoire si la phrase est juste ; ValueError sinon (rien n'est modifié sur le disque)."""
    with _LOCK:
        s = _secu()
        if not s:
            raise ValueError("aucun chiffrement actif")
        key, verif = _derive(phrase, s)
        if not hmac.compare_digest(verif, s["verif"]):
            raise ValueError("phrase secrète incorrecte")
        if s.get("chiffre"):
            if not crypto_ok():
                raise ValueError("chiffrement indisponible : installez la bibliothèque cryptography")
            _S["fernet"] = Fernet(key)


def disable():
    """Déchiffre en place tout le dossier (déverrouillé seulement) puis retire le chiffrement."""
    with _LOCK:
        f = _fernet()
        contents = [(p, _load(p, f)) for p in _data_files()]
        for p, b in contents:
            if b is not None:
                _put(p, b, None)
        (DIR / SECU).unlink(missing_ok=True)
        lock()


def lock():
    """Oublie la clé (et la session) : les fichiers chiffrés redeviennent illisibles jusqu'au prochain déverrouillage."""
    _S.update(fernet=None, token=None)
