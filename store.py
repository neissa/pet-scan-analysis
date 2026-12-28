"""Seul stockage sur disque de l'appli : un dossier dédié (réglages, cartes de lésions de référence).
Seule exception : le travail que l'utilisateur enregistre lui-même, dans le fichier qu'il choisit.
Patients pseudonymisés : un patient = empreinte SHA-256 (sel aléatoire local) de l'identifiant + date de naissance ;
jamais de nom, d'identifiant ni de date de naissance en clair. Tout se supprime depuis le panneau « Données ».

Chiffrement optionnel (désactivé par défaut) : clé dérivée de la phrase secrète par scrypt (stdlib), fichiers chiffrés et
authentifiés par Fernet (bibliothèque `cryptography`, dépendance optionnelle). La phrase et la clé ne vivent qu'en mémoire
du processus ; phrase oubliée = données perdues. `securite.json` (en clair : sel, paramètres scrypt, vérificateur, délai)
signale le verrou ; sans lui, rien ne change."""
import base64
import functools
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

# PETSCAN_CONFIG (appli Android) : le dossier de données est à côté de ce fichier.
_CFG = os.environ.get("PETSCAN_CONFIG")
DIR = Path(_CFG).parent / "netscan" if _CFG else Path.home() / ".netscan"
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
    """Contenu (octets, déchiffré) ; None si le fichier n'existe pas, OSError s'il existe mais est illisible (le prendre
    pour absent le ferait écraser). Un fichier resté en clair (migration interrompue) reste lisible."""
    f = _fernet() if f is False else f
    try:
        with _LOCK:  # Windows refuse de remplacer un fichier en cours de lecture (`_put`)
            b = path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        return f.decrypt(b) if f and b.startswith(b"gAAAAA") else b  # « gAAAAA » : en-tête d'un jeton Fernet
    except InvalidToken:
        raise OSError("fichier de données chiffré illisible") from None


def _read(path, default, strict=False):
    """JSON du fichier, ou `default` ; strict (avant une écriture) : OSError si le fichier existe mais est illisible."""
    try:
        b = _load(path)
    except OSError:
        if strict:
            raise
        return default
    try:
        return default if b is None else json.loads(b)
    except ValueError:
        return default


def _put(path, data, f):
    """Écriture atomique : fichier temporaire puis remplacement (jamais de fichier à moitié écrit). Chiffré AVANT
    l'écriture du temporaire : aucun octet en clair sur le disque quand le chiffrement est actif."""
    with _LOCK:  # un seul fil écrit le temporaire
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(f.encrypt(data) if f else data)
        os.replace(tmp, path)


def _write(path, obj, raw=False):
    with _LOCK:  # le chiffreur ne change pas entre sa lecture et l'écriture (enable / disable)
        _put(path, (obj if raw else json.dumps(obj, ensure_ascii=False)).encode("utf-8"), _fernet())


def config(strict=False):
    """Réglages ; l'ancienne liste de dossiers ouverts récemment est oubliée (elle disparaît du fichier à la prochaine écriture)."""
    cfg = {"calc_cache": True, "ia": False, **_read(DIR / "config.json", {}, strict)}  # ia : second avis par IA (avis_ia.py), éteint par défaut
    cfg.pop("recent", None), cfg.pop("recent_on", None)
    return cfg


def set_config(**kw):
    with _LOCK:  # lecture et écriture d'un bloc : pas de réglage perdu entre deux requêtes
        _write(DIR / "config.json", {**config(strict=True), **kw})


# --- Second avis par IA (avis_ia.py) : clé de l'API et journal des envois, fichiers du dossier de données comme les autres
# (chiffrés si le chiffrement est actif, listés par `inventory`, supprimés par `delete`) ---
IA = {"ia_cle": "ia.json", "ia_journal": "ia_journal.json"}  # choix de suppression (`_files`, `delete`) -> fichier
_IA_CLE = re.compile(r"[\x21-\x7e]{8,300}\Z")  # elle part dans un en-tête HTTP : ni espace ni saut de ligne


def ia_key():
    """Clé de l'API : variable d'environnement PETSCAN_IA_KEY d'abord, sinon fichier du dossier de données ; « » si absente
    ou mal formée. Jamais renvoyée à la page, ni exportée, ni journalisée, ni écrite dans les réglages."""
    c = os.environ.get("PETSCAN_IA_KEY", "").strip()
    if not c:
        f = _read(DIR / IA["ia_cle"], {})
        c = f.get("cle") if isinstance(f, dict) else ""
    return c if isinstance(c, str) and _IA_CLE.match(c) else ""


def set_ia_key(cle):
    if not (isinstance(cle, str) and _IA_CLE.match(cle)):
        raise ValueError("Clé refusée : 8 à 300 caractères, sans espace ni saut de ligne. Collez-la de nouveau, puis réessayez.")
    _write(DIR / IA["ia_cle"], {"cle": cle})


def ia_log(entree=None, garde=200):
    """Journal des envois du second avis (les `garde` derniers) ; `entree` y est d'abord ajoutée."""
    with _LOCK:
        j = _read(DIR / IA["ia_journal"], [], strict=entree is not None)
        j = j if isinstance(j, list) else []
        if entree is not None:
            j = (j + [entree])[-garde:]
            _write(DIR / IA["ia_journal"], j)
        return j


def _salt(create):
    """Sel local ; absent : créé si create, sinon None. Illisible ou vide : jamais régénéré, None en lecture, OSError si create."""
    p = DIR / "salt"
    with _LOCK:
        try:
            b = _load(p)
        except OSError:
            if create:
                raise
            return None
        if b:
            return b.decode("ascii").strip()
        if not create:
            return None
        if b is not None:  # vide : un nouveau sel rendrait toutes les cartes introuvables
            raise OSError("sel local illisible")
        s = secrets.token_hex(32)
        _write(p, s, raw=True)
        return s


def patient_key(patient, create=False):
    """Pseudonyme stable du patient (identifiant + naissance des en-têtes) ; None sans identifiant, ou sans sel local
    si create=False (rien n'est écrit tant qu'aucune référence n'est définie)."""
    pid = str(patient.get("Identifiant") or "").strip()
    s = _salt(create) if pid else None
    return hashlib.sha256(f"{s}\0{pid}\0{patient.get('Naissance', '')}".encode()).hexdigest() if s else None


def _pfile(key, dossier="patients"):
    if not isinstance(key, str) or not _KEY.match(key):  # la clé vient de la page : jamais de chemin arbitraire
        raise ValueError("patient inconnu")
    return DIR / dossier / f"{key}.json"


def load_map(key):
    m = _read(_pfile(key), None, strict=True)  # illisible n'est pas « absente » : /ref/define l'écraserait
    for l in (m or {}).get("lesions", []):  # ancien statut « à valider » (retiré) : une lésion de la carte est validée
        if l.get("status") == "a_valider":
            l["status"] = "valide"
    return m


def save_map(key, m):
    _write(_pfile(key), m)


def load_cr(key):
    """{date: compte rendu du radiologue} du patient. Fichier à part de la carte : texte libre qui peut nommer le patient, donc
    jamais dans /ref, l'export pseudonymisé ni le fichier de travail, et lu par un LLM seulement masqué (`/pilote/cr`) ; existe aussi sans lésion suivie."""
    return _read(_pfile(key, "cr"), {}, strict=True)


def save_cr(key, date, texte):
    """Enregistre le compte rendu d'une séance ; vide : supprimé, et le fichier avec le dernier."""
    with _LOCK:
        cr = load_cr(key)
        cr.pop(date, None)
        if texte:
            cr[date] = texte
        _write(_pfile(key, "cr"), cr) if cr else _pfile(key, "cr").unlink(missing_ok=True)


def _cr_file(key, date):
    if not _DATE.fullmatch(date):  # texte libre d'un en-tête DICOM : jamais dans un chemin
        raise ValueError("date inconnue")
    p = _pfile(key, "cr")
    return p.with_name(f"{key}.{date.replace('/', '-')}.json")


def load_cr_file(key, date):
    """Fichier joint au compte rendu de cette séance : {nom, data (base64)}, ou None."""
    return _read(_cr_file(key, date), None, strict=True)


def save_cr_file(key, date, f):
    """Joint le fichier {nom, data} (un par séance, remplace le précédent) ; None : le retire."""
    _write(_cr_file(key, date), f) if f else _cr_file(key, date).unlink(missing_ok=True)


# Export pseudonymisé : un texte n'est gardé que sous un champ connu et s'il a la forme attendue (date, numéro de lésion,
# nombre avec unité), ou s'il est l'un des libellés de l'appli pour ce champ (`_vocab`) : la carte peut venir d'un fichier importé.
_DATE, _NUM = re.compile(r"^\d{2}/\d{2}/\d{4}$"), re.compile(r"^-?\d+(?:[.,]\d+)? (?:kg|MBq|min)$")
_TXT = {"ref_date": _DATE, "since": _DATE, "revues": _DATE, "absent": _DATE, "pilote": _DATE, "seances_revues": _DATE, "date": _DATE, "le": _DATE, "id": re.compile(r"^L\d+$"), "Activité injectée": _NUM, "Poids": _NUM, "Incorporation": _NUM}
_CLES = {"dates": _DATE, "seen": _DATE, "pic": _DATE, "values": _TXT["id"]}  # tables dont les clés sont des données
_DROP = object()


@functools.lru_cache(None)
def _vocab():
    """{champ: libellés possibles}. Imports à l'usage : ces modules importent `store`."""
    import methods
    import petscan
    import relevance
    import totalseg
    organes = {n for n, _ in (*petscan.ORGANS.values(), *totalseg.NAMES.values())}
    return {"status": {"valide", "exclu"}, "unit": {"SUL", "SUV"}, "contact": organes,
            "organe": organes | {f"{p} {n}" for p in ("dans", "près de") for n in organes},
            "flags": {"excrétion possible", petscan.BELOW, petscan.WINDOW, *petscan.EXCL_ZONES},
            "cancer": set(methods.CANCERS), "methode": set(methods.REGISTRY), "physio": organes, "exclu": set(petscan.EXCL_ZONES),
            "verdict": {"ecarter", "revoir"}, "decision": {"suivre", "ecarter", "revoir", "annuler"}, "source": {"proposition", "lecteur", "pilote"}, "statut_par": {"pilote"},
            "proposition": {"suivre", "ecarter", "revoir"}, "ia": set(relevance.AVIS_IA),
            "classe": set(relevance.CLASSES), "motifs": set(relevance.MOTIFS)}


def _pseudo(v, k=None):
    if isinstance(v, dict):
        return {kk: x for kk, x in ((kk, _pseudo(x, kk)) for kk, x in v.items() if k not in _CLES or _CLES[k].match(kk)) if x is not _DROP}
    if isinstance(v, list):
        return [x for x in (_pseudo(x, k) for x in v) if x is not _DROP]
    if isinstance(v, str):
        return v if (k in _TXT and _TXT[k].match(v)) or v in _vocab().get(k, ()) else _DROP
    return v if v is None or isinstance(v, (bool, int, float)) else _DROP


def export_map(key, dossier=False):
    """Carte de suivi pseudonymisée (nombres, dates, positions) : ni nom, identifiant, naissance, texte libre (nom ou note
    des lésions), machine ni chemin ; dossier=True ajoute le seul dernier segment du dossier de référence."""
    m = load_map(key)
    if not m:
        return None
    out = {"format": "netscan-suivi-pseudonymise", **_pseudo({k: v for k, v in m.items() if k != "folder"})}
    if dossier:
        out["dossier"] = re.split(r"[\\/]", str(m.get("folder") or "").rstrip("\\/"))[-1]
    return out


def save_work(path, w):
    """Travail enregistré là où l'utilisateur l'a choisi (boîte native), donc hors du dossier de données et en clair."""
    _put(Path(path), json.dumps(w, ensure_ascii=False, indent=1).encode("utf-8"), None)


def load_work(path):
    return json.loads(Path(path).read_bytes())


def _ref_id(pid):
    """Clé du patient pour la référence d'alignement choisie : empreinte de la séance (series._pid) resalée localement."""
    return hashlib.sha256(f"{_salt(True)}\0{pid}".encode()).hexdigest()


def align_ref(pid):
    """Date de la séance choisie comme référence d'alignement pour ce patient, ou None (aussi hors session ou verrouillé)."""
    try:
        if not pid or not session_ok(_S["token"], touch=False):
            return None
        refs = config().get("align_ref")
        return refs.get(_ref_id(pid)) if refs else None
    except (Locked, OSError):
        return None


def set_align_ref(pid, date):
    """Mémorise (date) ou oublie (None) la référence choisie ; rien sans identifiant patient, ni hors session ou verrouillé."""
    try:
        if not pid or not session_ok(_S["token"], touch=False):
            return
        with _LOCK:
            refs = dict(config(strict=True).get("align_ref") or {})
            if date is None and not refs:
                return  # rien à oublier : pas d'écriture
            k = _ref_id(pid)
            refs.pop(k, None) if date is None else refs.update({k: date})
            set_config(align_ref=refs)
    except (Locked, OSError):  # simple préférence : non gardée, le changement de référence en cours continue
        pass


def date_key(d):
    """« JJ/MM/AAAA » -> tri chronologique."""
    p = str(d).split("/")
    return tuple(reversed(p)) if len(p) == 3 else (str(d),)


def maps():
    """[(clé, carte)] de tous les patients mémorisés."""
    return [(p.stem, m) for p in sorted((DIR / "patients").glob("*.json")) if _KEY.match(p.stem) and (m := _read(p, None))]


def _files(what="all", key=None):
    if what == "patient" or what in IA:
        return [p for p in ((_pfile(key), *sorted((DIR / "cr").glob(f"{key}.*"))) if what == "patient" else (DIR / IA[what],)) if p.is_file()]
    return sorted(p for p in DIR.rglob("*") if p.is_file()) if DIR.is_dir() else []


def preview(what, key=None):
    """Fichiers concernés par une suppression : [{nom, octets}] (chemins relatifs au dossier de données, sans identité)."""
    return [{"nom": p.relative_to(DIR).as_posix(), "octets": p.stat().st_size} for p in _files(what, key)]


def inventory():
    ms = maps()
    files = preview("all")
    return {"patients": len(ms), "lesions": sum(len(m.get("lesions", [])) for _, m in ms),
            "dates": sum(len(m.get("dates", {})) for _, m in ms), "fichiers": files,
            "octets": sum(f["octets"] for f in files)}


def delete(what, key=None):
    """Supprime un patient, la clé ou le journal du second avis IA (`IA`), ou tout ; renvoie le nombre de fichiers supprimés.
    Un fichier verrouillé n'arrête pas les autres : OSError à la fin, avec le nombre de fichiers restants."""
    if what not in ("patient", "all", *IA):
        raise ValueError("suppression inconnue")
    files, restants = _files(what, key), 0
    for p in files:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            restants += 1
    if what == "all":
        for d in sorted((p for p in DIR.rglob("*") if p.is_dir()), reverse=True) + [DIR]:
            try:
                d.rmdir()
            except OSError:
                pass
        lock()  # securite.json supprimé avec le reste : plus de verrou ni de clé
    if restants:
        raise OSError(f"{restants} fichier(s) non supprimé(s)")
    return len(files)


# --- Chiffrement optionnel du dossier de données ---

def crypto_ok():
    return Fernet is not None


def _derive(phrase, s):
    """(clé Fernet, vérificateur hex) dérivés de la phrase par scrypt : 32 octets de clé, 32 de vérificateur."""
    if not isinstance(phrase, str) or not phrase:
        raise ValueError("Phrase secrète vide : saisissez-la, puis réessayez.")
    k = hashlib.scrypt(phrase.encode("utf-8"), salt=bytes.fromhex(s["salt"]), n=s["n"], r=s["r"], p=s["p"],
                       maxmem=256 * s["r"] * s["n"], dklen=64)
    return base64.urlsafe_b64encode(k[:32]), k[32:].hex()


def status(token=None):
    """État affiché dans le panneau (sans prolonger la session) : bibliothèque disponible, verrou, chiffrement, déverrouillé."""
    s = _secu()
    return {"crypto": crypto_ok(), "verrou": bool(s), "chiffre": bool(s and s.get("chiffre")),
            "ouvert": session_ok(token, touch=False), "idle_min": s["idle_min"] if s else 15}


def _data_files():
    # le cache de calculs (calc_cache.py) n'est jamais chiffré : il est désactivé tant qu'une protection est active
    return [p for p in _files("all") if p.name != SECU and not p.name.endswith(".tmp") and p.relative_to(DIR).parts[0] != "cache"]


def _contents(f):
    """[(fichier, octets)] avant une migration ; ValueError si l'un est illisible : la migration le rendrait irrécupérable."""
    try:
        return [(p, _load(p, f)) for p in _data_files()]
    except OSError:
        raise ValueError("Un fichier de données est illisible : protection inchangée, rien n'a été modifié. Réessayez.") from None


def enable(phrase, chiffre=True, idle_min=15):
    """Pose le verrou (phrase secrète de 8 caractères au moins, session expirée après idle_min minutes d'inactivité) et,
    si chiffre, chiffre en place tout le dossier de données. Renvoie le jeton de la session ouverte."""
    if chiffre and not crypto_ok():
        raise ValueError("Chiffrement indisponible sur cet appareil (bibliothèque cryptography absente) : décochez « Chiffrer aussi les fichiers » pour un verrou seul.")
    if not isinstance(phrase, str) or len(phrase) < 8:
        raise ValueError("Phrase secrète trop courte : choisissez-en une de 8 caractères au moins.")
    idle = int(idle_min)
    if not 1 <= idle <= 240:
        raise ValueError("Délai d'inactivité hors limites : choisissez entre 1 et 240 minutes.")
    with _LOCK:
        if _secu():
            raise ValueError("Protection déjà active : retirez-la d'abord pour en changer.")
        s = {"version": 1, "salt": secrets.token_hex(16), **SCRYPT, "chiffre": bool(chiffre), "idle_min": idle}
        key, s["verif"] = _derive(phrase, s)
        contents = _contents(None)  # lus en clair avant la bascule
        _put(DIR / SECU, json.dumps(s).encode(), None)  # dès ici, un fichier encore clair reste lisible (migration interrompue)
        _S["fernet"] = Fernet(key) if chiffre else None
        if chiffre:
            for p, b in contents:
                if b is not None:
                    _put(p, b, _S["fernet"])
        return _open_session()


def unlock(phrase):
    """Jeton de session si la phrase est juste (clé gardée en mémoire) ; ValueError sinon, sans rien modifier sur le disque.
    Chaque échec impose un délai croissant (1, 2, 4… s, 5 min au plus) pendant lequel tout essai est refusé (Retry)."""
    with _LOCK:  # essais sérialisés : le délai ne se contourne pas par des requêtes parallèles
        s = _secu()
        if not s:
            raise ValueError("Aucune protection active : rien à retirer.")
        wait = _S["until"] - _now()
        if wait > 0:
            raise Retry(math.ceil(wait))
        key, verif = _derive(phrase, s)
        if not hmac.compare_digest(verif, s["verif"]):
            _S["fails"] += 1
            _S["until"] = _now() + min(2 ** (_S["fails"] - 1), 300)
            raise ValueError("Phrase secrète incorrecte : vérifiez la saisie (majuscules, accents), puis réessayez.")
        if s.get("chiffre"):
            if not crypto_ok():
                raise ValueError("Données chiffrées, mais chiffrement indisponible sur cet appareil (bibliothèque cryptography absente) : installez-la (pip install -e .[chiffrement]), puis relancez NETScan.")
            _S["fernet"] = Fernet(key)
        _S["fails"] = 0
        return _open_session()


def _open_session():
    _S.update(token=secrets.token_urlsafe(32), seen=_now())
    return _S["token"]


def session_ok(token, touch=True):
    """Vrai sans verrou, ou si `token` est le jeton de la session en cours et non expiré (touch : prolonge la session)."""
    s = _secu()
    if not s:
        return True
    if _expired(s):
        lock()
    if not (_S["token"] and isinstance(token, str) and hmac.compare_digest(token, _S["token"])):
        return False
    if touch:
        _S["seen"] = _now()
    return True


def disable():
    """Retire le verrou (session ouverte seulement, contrôlée par le serveur) et déchiffre en place tout le dossier."""
    with _LOCK:
        f = _fernet()
        contents = _contents(f)
        for p, b in contents:
            if b is not None:
                _put(p, b, None)
        (DIR / SECU).unlink(missing_ok=True)
        lock()


def lock():
    """Oublie la clé et le jeton : données illisibles (chiffrées) ou refusées (verrou) jusqu'au prochain déverrouillage."""
    _S.update(fernet=None, token=None)
