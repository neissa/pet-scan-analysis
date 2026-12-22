"""Pool de N séances TEP/CT d'un même patient : seule façon d'ouvrir des séances (affichée = A, comparée = B, PDF).

Chaque séance ajoutée est lue en arrière-plan (une à la fois : un seul volume complet en mémoire en plus de la séance
affichée), puis RÉDUITE et le volume complet est libéré. Version réduite, sur la grille native de la séance :
  - TEP : maximum par bloc de k × k × k voxels, quantifié en uint8 au pas de SUV_STEP (0,1 SUV, saturé à 25,5) ;
  - CT : un voxel sur k, quantifié en uint8 de -1000 à +1000 HU (pas ≈ 7,8 HU) : affichage et recalage.
k est le plus petit facteur tel que la séance tienne dans SESSION_BYTES = SERIES_BUDGET / SERIES_MAX : la somme des octets
de toutes les séances ne dépasse jamais SERIES_BUDGET (examen réel 420 × 384 × 384 : k = 2, ≈ 15 Mo par séance).
Ces valeurs ne servent qu'à l'affichage (vignettes par lésion, PDF) : toute mesure se fait sur le volume natif de la séance
affichée (viewer.State.vol).

Volumes complets : si la RAM le permet, le volume complet de chaque séance (TEP, CT, en-têtes utiles) reste aussi en mémoire
(`full`), pour afficher la séance ou la comparer (A/B) sans relire son dossier. Budget = FULL_SHARE × (RAM disponible + ce
que le pool garde déjà), RAM lue sans dépendance (Windows : GlobalMemoryStatusEx ; Linux, Android : /proc/meminfo) ; au-delà,
les volumes complets les plus anciennement lus sont lâchés d'abord (FIFO), jamais celui de la référence. RAM inconnue : seul
celui de la référence est gardé.

Alignement : chaque séance est recalée sur la référence (par défaut la plus ancienne) par `compare.estimate_shift`
(translation entière, squelette au CT) puis `refine_rigid` s'il gagne au moins 0,03, sur les CT réduits ; grilles
différentes : CT de la séance rééchantillonné à l'espacement de la référence (jamais le TEP). Le résultat est une
transformation affine (A, b) du voxel p de la référence (pleine résolution) vers le voxel q = A p + b de la séance
(pleine résolution), qui place chaque lésion de la séance affichée dans les autres (vignettes du PDF).

Deux fils : un lit les dossiers (dans l'ordre d'ajout), l'autre aligne les séances déjà lues pendant que la suivante se lit (il
attend si une séance plus ancienne, donc la future référence, reste à lire).
Cache disque (`calc_cache`, activé par défaut) : la version réduite, sa date d'examen, une empreinte SHA-256 de l'identité (jamais
l'identité) et chaque alignement (séance + référence) sont gardés ; une séance déjà vue se rajoute sans relire ses fichiers DICOM
(le volume complet est alors relu à l'affichage de la séance). Hors cache, nombres et volumes restent en mémoire."""
import hashlib
import os
import sys
import threading
import time

import numpy as np

import calc_cache
from compare import estimate_shift, refine_rigid, refine_shift, resample, same_grid
from patient import pet_files_of, read_patient_info, read_patient_sul, read_sul
from petscan import _headers, _headers_cache, ct_choices, ct_series, default_ct_uid, load_ct, load_suv
import store
from store import date_key

SERIES_MAX = 16                     # séances au plus dans la liste
SERIES_BUDGET = 256 * 2 ** 20       # octets de toutes les versions réduites (TEP + CT)
SESSION_BYTES = SERIES_BUDGET // SERIES_MAX
FULL_SHARE = 0.4                    # part de la RAM (disponible + déjà gardée) accordée aux volumes complets
SUV_STEP = 0.1                      # pas de quantification du TEP réduit (SUV)
CT_LO, CT_HI = -1000.0, 1000.0      # plage du CT réduit (HU)
CT_STEP = (CT_HI - CT_LO) / 255
RIGID_GAIN = 0.03                   # gain de corrélation exigé pour garder la rotation (comme le suivi)


def forget_headers(folder):
    """Oublie les en-têtes complets de ce dossier (inutiles une fois la séance réduite), pas ceux d'un dossier en cours d'ouverture."""
    for k in list(_headers_cache):
        if k[0] == str(folder):
            _headers_cache.pop(k, None)


class Cancelled(Exception):
    """Calcul long annulé par l'utilisateur (/cancel) : levé entre deux étapes, jamais au milieu d'une écriture."""


def load_error(e):
    """Message affiché quand la lecture d'un dossier échoue : ce qui ne va pas et que faire, sans trace technique ni chemin.
    Les SystemExit de petscan sont déjà rédigés pour l'utilisateur ; toute autre erreur = fichiers illisibles."""
    if isinstance(e, SystemExit):
        return str(e)
    return "Lecture du dossier impossible : des fichiers DICOM sont illisibles ou incomplets. Vérifiez le dossier (copie terminée ?), puis réessayez."


def avail_ram():
    """Octets de mémoire physique disponibles, sans dépendance (Windows, Linux, Android) ; None si inconnu (macOS…)."""
    try:
        if sys.platform == "win32":
            import ctypes

            class M(ctypes.Structure):
                _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                    (n, ctypes.c_ulonglong) for n in ("total", "avail", "tpage", "apage", "tvirt", "avirt", "aext")]
            m = M()
            m.len = ctypes.sizeof(M)
            return int(m.avail) if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)) else None
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, AttributeError):
        pass
    return None


def _full_bytes(f):
    return sum(f[k].nbytes for k in ("suv", "ct") if f.get(k) is not None) if f else 0


def factor(shape, has_ct, cap=None):
    """Plus petit facteur de réduction k tel que TEP (et CT) réduits tiennent dans `cap` octets."""
    cap = SESSION_BYTES if cap is None else cap
    k = 1
    while (1 + bool(has_ct)) * int(np.prod([n // k for n in shape], dtype=np.int64)) > cap and k < min(shape):
        k += 1
    return k


def reduce(suv, ctv, k):
    """(TEP uint8 : max par bloc k³, pas SUV_STEP ; CT uint8 : un voxel sur k, ou None). Bords incomplets écartés.
    Calcul par tranches de 8 blocs en z : aucune copie du volume entier."""
    nz, ny, nx = (n // k for n in suv.shape)
    q = np.empty((nz, ny, nx), np.uint8)
    for z0 in range(0, nz, 8):
        z1 = min(nz, z0 + 8)
        blk = suv[z0 * k:z1 * k, :ny * k, :nx * k].reshape(z1 - z0, k, ny, k, nx, k).max(axis=(1, 3, 5))
        q[z0:z1] = np.clip(np.rint(blk / SUV_STEP), 0, 255)
    c = None
    if ctv is not None:
        c = np.empty((nz, ny, nx), np.uint8)
        for z0 in range(0, nz, 8):
            z1 = min(nz, z0 + 8)
            c[z0:z1] = np.clip(np.rint((ctv[z0 * k:z1 * k:k, :ny * k:k, :nx * k:k].astype(np.float32) - CT_LO) / CT_STEP), 0, 255)
    return q, c


def _hu(c):
    """CT réduit -> HU (int16), pour le recalage."""
    return np.rint(c.astype(np.float32) * CT_STEP + CT_LO).astype(np.int16)


def align_pair(r, s, check=lambda: None):
    """Recalage de la séance s sur la référence r (versions réduites). Retourne (A, b, info) avec q = A p + b (voxels pleine
    résolution, p dans r, q dans s) et info = {status, method, score, rigid, shift_mm, warnings} (nombres et phrases)."""
    sp_r, sp_s = np.asarray(r["spacing"], float), np.asarray(s["spacing"], float)
    ratio = sp_r / sp_s  # même origine (centre du voxel 0) : sans recalage, p mm = q mm
    if r["ct"] is None or s["ct"] is None:
        return np.diag(ratio), np.zeros(3), {
            "status": "unaligned", "method": "aucune (pas de CT)", "score": None, "rigid": None, "shift_mm": [0.0] * 3,
            "warnings": ["Pas de CT dans " + ("cette séance" if s["ct"] is None else "la référence") +
                         " : séance non alignée, affichée sans décalage (grilles superposées) ; réglez-la à la main si besoin."]}
    warn = []
    er, es = sp_r * r["k"], sp_s * s["k"]  # espacements des CT réduits
    a, b = _hu(r["ct"]), _hu(s["ct"])
    if not same_grid(er, es):  # grilles réduites différentes (le facteur de réduction `k` est propre à chaque séance) : rééchantillonnage
        if not same_grid(sp_r, sp_s):  # avertissement seulement si les espacements d'origine, ceux qu'on affiche, diffèrent
            mm = lambda sp: " × ".join(f"{v:.2f}".replace(".", ",") for v in sp)
            warn.append(f"Grille différente de la référence ({mm(sp_s)} mm contre {mm(sp_r)}) : CT rééchantillonné (linéaire) pour "
                        "le recalage ; TEP jamais interpolé hors de l'image affichée")
        b = resample(b, es, er, order=1, fill=-1000)
    check()
    d, score = estimate_shift(a, b, step=2 if r["k"] == 1 else 1)  # précision ≈ 2 voxels pleine résolution
    if r["k"] == 1:  # pas de 2 : résidu de ±1 voxel repris au voxel près (corps entier, ±2 voxels)
        e, _ = refine_shift(a, b, (0, 0, 0), d, step=1, margin=2)
        d = tuple(int(x + y) for x, y in zip(d, e))
    check()
    (m, off), ri = refine_rigid(a, b, d, er, gain=RIGID_GAIN)
    if not ri["use"]:
        m, off = np.eye(3), np.asarray(d, float)
    # p (pleine résolution, r) -> p / k_r (réduit) -> u = m p + off (CT de s ramené à er) -> u er / es (réduit natif de s) -> × k_s
    A, bb = ratio[:, None] * m, sp_r * r["k"] / sp_s * off
    c = (np.asarray(r["shape"], float) - 1) / 2
    shift_mm = (A @ c + bb) * sp_s - c * sp_r  # déplacement du centre de la référence, en mm
    zs = np.arange(r["shape"][0], dtype=float)  # couverture : part de la hauteur de la référence présente dans s
    qz = A[0, 0] * zs + A[0, 1] * c[1] + A[0, 2] * c[2] + bb[0]
    cover = float(np.mean((qz >= 0) & (qz <= s["shape"][0] - 1)))
    if cover < 0.8:
        warn.append(f"Couverture différente : {round(cover * 100)} % de la hauteur de la référence présente dans cette séance")
    if score < 0.3:
        warn.append("Corrélation du squelette faible : alignement peu fiable, vérifiez à l'image (réglage fin)")
    return A, bb, {"status": "aligned", "method": "squelette (CT)" + (" + rotation" if ri["use"] else ""), "score": round(float(score), 3),
                   "rigid": {"applied": bool(ri["use"]), "before": round(ri["before"], 3), "after": round(ri["after"], 3),
                             "angles": [round(v, 1) for v in ri["angles"]] if ri["use"] else [0.0] * 3},
                   "shift_mm": [round(float(v), 1) for v in shift_mm], "warnings": warn}


class Series:
    """Séances de la liste, triées par date d'examen ; un fil de travail unique charge puis aligne (annulable par `cancel`,
    l'Event de State.cancel["series"]). on_ready(séance) : appelé quand une séance devient prête (hors verrou)."""

    def __init__(self, cancel, on_ready=None):
        self.cancel, self.on_ready = cancel, on_ready
        self.items, self.ref_id = [], None  # ref_id : référence choisie, None = la plus ancienne (par défaut)
        self._ltask = self._atask = None    # {"step", "progress"} de la lecture et de l'alignement en cours (deux fils)
        self.rev = 0                        # change à chaque résultat nouveau : URL des images d'évolution
        self._lock, self._thread, self._n, self._loads = threading.RLock(), None, 0, 0  # _loads : ordre de lecture (FIFO)
        self._warm, self._wthread = [], None  # dossiers dont le volume complet n'est pas encore sur disque : écrits au calme, un à la fois
        self._sizes = {}                    # {dossier: (rev, octets du cache disque)}, voir `_cache_bytes`
        self._athread = None                # fil d'alignement : aligne pendant que le fil de lecture lit la séance suivante

    # --- liste ---
    def sorted(self):
        return sorted(self.items, key=lambda s: (s["date"] is None, date_key(s["date"]) if s["date"] else (), s["order"]))

    def get(self, sid):
        return next((s for s in self.items if s["id"] == sid), None)

    def default_ref(self):
        """Référence par défaut : la plus ancienne des séances prêtes dont la grille (espacement, ±0,5 %) est partagée par le plus
        grand nombre de séances ; sans séance prête, la plus ancienne non en échec."""
        ok = [s for s in self.sorted() if s["status"] not in ("error", "cancelled")]
        rdy = [s for s in ok if s["status"] == "ready" and s.get("spacing") is not None]
        if not rdy:
            return ok[0] if ok else None
        n = {s["id"]: sum(same_grid(s["spacing"], t["spacing"]) for t in rdy) for s in rdy}
        best = max(n.values())  # rdy est trié par date : la 1re à égalité est la plus ancienne
        return next(s for s in rdy if n[s["id"]] == best)

    def ref(self):
        """Référence effective : celle choisie si elle est encore valable, sinon `default_ref`."""
        ok = [s for s in self.sorted() if s["status"] not in ("error", "cancelled")]
        return next((s for s in ok if s["id"] == self.ref_id), self.default_ref())

    def ready(self):
        return [s for s in self.sorted() if s["status"] == "ready"]

    def nbytes(self):
        return sum(a.nbytes for s in self.items for a in (s.get("suv"), s.get("ct")) if a is not None)

    def full_bytes(self):
        return sum(_full_bytes(s.get("full")) for s in self.items)

    def full_budget(self):
        """Octets permis aux volumes complets : FULL_SHARE × (RAM disponible + volumes complets déjà gardés) ; 0 si inconnue."""
        a = avail_ram()
        return 0 if a is None else int(FULL_SHARE * (a + self.full_bytes()))

    def _evict(self):
        """FIFO : volumes complets lâchés du plus anciennement lu au plus récent tant que le budget est dépassé, sauf la référence."""
        with self._lock:
            budget, ref = self.full_budget(), self.ref()
            for s in sorted((s for s in self.items if s.get("full")), key=lambda s: s["loaded"]):
                if self.full_bytes() <= budget:
                    break
                if s is not ref:
                    s["full"] = None

    @property
    def busy(self):
        return self._thread is not None or self._athread is not None

    @property
    def task(self):
        """{"step", "progress"} de ce qui se calcule : la lecture d'abord, sinon l'alignement ; None si rien."""
        return self._ltask or self._atask

    def add(self, folder, pre=None):
        """Ajoute un dossier (lu en arrière-plan) ou, avec pre = (suv, spacing, ctv, patient), un volume déjà en mémoire
        (tests, démo : pas de lecture). Retourne l'id ; ValueError (phrase pour la page) si la liste est pleine ou si le
        dossier y est déjà."""
        with self._lock:
            if len(self.items) >= SERIES_MAX:
                raise ValueError(f"{SERIES_MAX} séances au plus : retirez-en une avant d'en ajouter une autre.")
            if folder and any(s["folder"] == folder for s in self.items):
                raise ValueError("Ce dossier est déjà dans la liste des séances.")
            self._n += 1
            pat = pre[3] if pre else {}
            s = {"id": str(self._n), "order": self._n, "folder": folder or None, "date": pat.get("Date de l'examen"),
                 "pid": _pid(pat), "status": "pending", "progress": None, "message": "", "align": None,
                 "removed": False, "pre": pre, "full": None, "loaded": 0, "fp": None}
            self.items.append(s)
            self.rev += 1
        self._kick()
        return s["id"]

    def remove(self, sid):
        with self._lock:
            s = self.get(sid)
            if s is None:
                return False
            s["removed"] = True  # la lecture en cours de cette séance s'arrête à son prochain point d'avancement
            self.items.remove(s)
            if self.ref_id == sid:
                self.ref_id = None
            self.rev += 1
        self._kick()  # la référence a pu changer : réalignement des autres
        return True

    def reset(self):
        with self._lock:
            for s in self.items:
                s["removed"] = True
            self.items, self.ref_id = [], None
            self.rev += 1

    def reload(self):
        """Relit les séances de la liste (autre série TEP préférée), sans les retirer : mêmes identifiants et même référence."""
        with self._lock:
            for i, s in enumerate(self.items):
                if s["folder"]:
                    s["removed"] = True  # une lecture de l'ancienne version encore en cours s'arrête
                    self.items[i] = {**{k: s[k] for k in ("id", "order", "folder", "date", "pid")}, "status": "pending",
                                     "progress": None, "message": "", "align": None, "removed": False, "pre": None, "full": None,
                                     "loaded": 0, "fp": None}
            self.rev += 1
        self._kick()

    def set_ref(self, sid):
        """sid None : retour à la plus ancienne. False si la séance est inconnue ou en échec."""
        with self._lock:
            if sid is not None:
                s = self.get(sid)
                if s is None or s["status"] in ("error", "cancelled"):
                    return False
            self.ref_id = sid
            self.rev += 1
            # choix gardé par patient (store) pour les prochains lancements ; « Automatique » l'oublie
            picked = [(s["pid"], s["date"])] if sid is not None else [(p, None) for p in {x["pid"] for x in self.items}]
        for pid, date in picked:
            if sid is None or date:
                store.set_align_ref(pid, date)
        self._kick()
        return True

    def _restore_ref(self, s):
        """Séance dont la date et le patient viennent d'être connus : redevient la référence si elle avait été choisie."""
        if s["date"] and store.align_ref(s["pid"]) == s["date"]:
            with self._lock:
                if self.ref_id is None and not s["removed"]:
                    self.ref_id = s["id"]
                    self.rev += 1

    def retry(self, sid):
        """Relance la lecture (erreur, annulée) ou l'alignement (annulé, en erreur) d'une séance."""
        with self._lock:
            s = self.get(sid)
            if s is None:
                return False
            if s["status"] in ("error", "cancelled") and (s["folder"] or s.get("pre")):
                s.update(status="pending", message="", progress=None)
            elif s["status"] == "ready":
                s["align"] = None
            else:
                return False
            self.rev += 1
        self._kick()
        return True

    # --- fil de travail ---
    def _kick(self):
        """Démarre les deux fils de travail s'ils ne tournent pas : lecture (une séance à la fois) et alignement (les séances
        déjà lues sont alignées pendant que la suivante se lit)."""
        with self._lock:
            if self._thread is None and self._athread is None:
                self.cancel.clear()
            if self._thread is None:
                self._thread = threading.Thread(target=self._run_load, daemon=True)
                self._thread.start()
            if self._athread is None:
                self._athread = threading.Thread(target=self._run_align, daemon=True)
                self._athread.start()

    def _idle(self):
        """Appelé sous verrou quand un fil s'arrête : si les deux sont arrêtés, l'annulation demandée est oubliée."""
        if self._thread is None and self._athread is None:
            self.cancel.clear()

    def _next_load(self):
        with self._lock:
            for s in sorted(self.items, key=lambda s: s["order"]):
                if s["status"] == "pending":
                    s["status"] = "loading"
                    return s
            self._thread, self._ltask = None, None
            self._idle()
            return None

    def _next_align(self):
        with self._lock:
            ref = self.ref()
            if ref is not None and ref["status"] == "ready" and not self._ref_may_change(ref):
                for s in self.ready():
                    if s["align"] is None or s["align"]["ref"] != ref["id"]:
                        return s, ref
            self._athread, self._atask = None, None
            self._idle()
            return None, None

    def _ref_may_change(self, ref):
        """Vrai si une séance pas encore lue deviendra sans doute la référence par défaut (ajout de la plus récente à la plus
        ancienne) : aligner tout de suite serait à refaire à chaque lecture. Appelé sous verrou."""
        left = [s for s in self.items if s["status"] in ("pending", "loading")]
        if self.ref_id is not None or not left:
            return False
        for s in self.sorted():  # séance plus ancienne, date déjà connue
            if s is ref:
                break
            if s["status"] in ("pending", "loading"):
                return True
        # la référence n'est pas la 1re séance lue : l'ajout n'est pas trié par date, on attend de connaître toutes les dates
        return ref["loaded"] > min(s["loaded"] for s in self.ready()) and any(s["date"] is None for s in left)

    def _run_load(self):
        while True:
            s = self._next_load()
            if s is None:
                return
            try:
                self._load(s)
            except Cancelled as e:
                with self._lock:
                    if not (e.args and e.args[0] == "removed"):
                        self._cancel_all()
            except (Exception, SystemExit) as e:
                with self._lock:
                    s.update(status="error", message=load_error(e), progress=None, pre=None)
                    self.rev += 1
                self._kick()  # l'alignement attendait peut-être cette séance

    def _run_align(self):
        while True:
            s, ref = self._next_align()
            if s is None:
                return
            try:
                self._align(s, ref)
            except Cancelled as e:
                with self._lock:
                    if not (e.args and e.args[0] == "removed"):
                        self._cancel_all()
            except (Exception, SystemExit):
                with self._lock:
                    s["align"] = {"ref": ref["id"], "status": "error", "warnings": [
                        "Alignement impossible sur cette séance : affichée sans décalage ; réessayez ou réglez-la à la main."]}
                    self.rev += 1

    def _cancel_all(self):
        """Annulation demandée : la séance en cours et celles en attente sont marquées annulées (Réessayer les relance). Le
        drapeau reste levé tant que l'autre fil tourne : il s'arrête lui aussi à son prochain point de contrôle."""
        r = self.ref()
        for s in self.items:
            if s["status"] in ("pending", "loading"):
                s.update(status="cancelled", message="Chargement annulé.", progress=None, pre=None)
            elif s["status"] == "ready" and r is not None and (s["align"] is None or s["align"]["ref"] != r["id"]):
                s["align"] = {"ref": r["id"], "status": "cancelled", "warnings": []}
        if self._thread is None or self._athread is None:
            self.cancel.clear()
        self.rev += 1

    def _check(self, s):
        if s["removed"]:
            raise Cancelled("removed")
        if self.cancel.is_set():
            raise Cancelled("series")

    def _load(self, s):
        rank = lambda: f"{1 + [x['id'] for x in self.sorted()].index(s['id'])} sur {len(self.items)}"

        def prog(a, b, step):
            def f(x):
                self._check(s)
                s["progress"] = a + (b - a) * x
                self._ltask = {"step": f"{step} (séance {rank()})…", "progress": s["progress"]}
            return f
        pre, s["pre"] = s.get("pre"), None
        fp = hit = z = None
        if pre:
            suv, sp, ctv = pre[:3]
            full = {"suv": suv, "spacing": sp, "ct": ctv, "patient": pre[3], "sul": None, "origin": None, "cts": None, "uid": None}
            prog(0, 1, "Réduction")(0.5)
        else:
            folder = s["folder"]
            fp = calc_cache.fingerprint(folder)  # None : cache disque inactif
            hit = calc_cache.load_reduced(folder, fp)
            if hit is not None and hit[2].get("date") is None and hit[2].get("pid") is None:  # écrit sans date ni empreinte : relu
                hit = None
            # pas de séance réduite (autre empreinte, cache incomplet) mais le volume complet est là : réduit sans relire le DICOM
            z = calc_cache.load_full(folder, fp) if hit is None else None
            ps = z and read_patient_sul(folder, z["pet"])
            if ps:
                pat = ps[0]
                date, pid = pat.get("Date de l'examen"), _pid(pat)
            elif hit is None:
                z = None
                _headers(folder, prog(0, 0.25, "Lecture des en-têtes"))  # rapide : donne la date, qui place la séance dans la liste
                pat = read_patient_info(folder)
                date, pid = pat.get("Date de l'examen"), _pid(pat)
            else:  # ni en-têtes ni identité à relire : la date et l'empreinte viennent du cache
                date, pid = hit[2]["date"], hit[2]["pid"]
            with self._lock:
                s["date"], s["pid"] = date, pid
                self.rev += 1
            if z is not None:  # l'affichage relira ce volume du disque (0,1 s) avec ses séries CT : rien à garder ici
                suv, sp, ctv, full = z["suv"], z["spacing"], z["ct"], None
            elif hit is None:
                suv, sp, origin = load_suv(folder, prog(0.25, 0.7, "Lecture du TEP"))
                cts = ct_series(folder)
                uid = default_ct_uid(cts, origin) if cts else None
                ctv = load_ct(folder, suv.shape, sp, origin, uid, cts, prog(0.7, 0.95, "Lecture du CT"))
                # tout ce que viewer.State._load lirait : la séance s'affiche ou se compare ensuite sans relire le dossier
                full = {"suv": suv, "spacing": sp, "ct": ctv, "patient": pat, "sul": read_sul(folder), "origin": origin, "cts": cts, "uid": uid}
        self._restore_ref(s)
        self._check(s)
        if hit is not None:  # déjà lue et réduite lors d'une session précédente : pas de relecture DICOM (le volume complet
            q, c, meta = hit  # est relu à l'affichage de la séance, comme quand le pool l'a lâché)
            sp, shape, k, suv_max, full = meta["spacing"], tuple(meta["shape"]), meta["k"], meta["suv_max"], None
        else:
            shape, suv_max = tuple(suv.shape), float(suv.max())
            k = factor(suv.shape, ctv is not None)
            q, c = reduce(suv, ctv, k)
            calc_cache.save_reduced(s["folder"], fp, q, c, {"spacing": [float(v) for v in sp], "shape": list(shape), "k": k,
                                                            "suv_max": suv_max, "date": s["date"], "pid": s["pid"]})
            if fp and not pre and full is not None:  # volume complet aussi sur disque : l'afficher plus tard ne relira pas le DICOM
                threading.Thread(target=calc_cache.save_full, args=(s["folder"], fp, suv, ctv, sp, full["origin"], full["uid"],
                                                                    ct_choices(full["cts"], full["origin"]) if full["cts"] else [],
                                                                    pet_files_of(s["folder"])), daemon=True).start()
        with self._lock:
            if s["removed"]:
                return
            self._loads += 1
            s.update(status="ready", progress=None, message="", spacing=tuple(float(v) for v in sp), shape=shape, k=k,
                     suv=q, ct=c, suv_max=suv_max, align=None, full=full, loaded=self._loads, fp=fp)
            self.rev += 1
        if hit is not None and fp and not calc_cache.full_cached(s["folder"], fp):  # réduite connue, volume complet pas encore sur disque
            self._warm_full(s["folder"], fp, int(np.prod(shape, dtype=np.int64)) * (4 if c is None else 6))  # float32 + int16
        del pre, full  # ne reste que la version réduite et, si le budget le permet, `s["full"]`
        suv = ctv = z = None
        self._evict()
        forget_headers(s["folder"])
        self._kick()  # la séance est prête : le fil d'alignement la prend sans attendre la fin des lectures
        if self.on_ready:
            self.on_ready(s)

    def _warm_full(self, folder, fp, need):
        """Met le volume complet sur disque pour une séance déjà réduite en cache : lu et écrit en arrière-plan, une séance à la
        fois, seulement quand les lectures et alignements de la liste sont finis (jamais en concurrence avec eux). need : octets du volume."""
        with self._lock:
            if (folder, fp, need) in self._warm:
                return
            self._warm.append((folder, fp, need))
            if self._wthread is not None:
                return
            self._wthread = threading.Thread(target=self._run_warm, daemon=True)
        self._wthread.start()

    def _run_warm(self):
        while True:
            while self.busy:  # la liste lit ou aligne : on attend
                time.sleep(1.0)
            with self._lock:
                if not self._warm:
                    self._wthread = None
                    return
                folder, fp, need = self._warm.pop(0)
                # retirée de la liste, ou relue sous une autre reconstruction TEP (autre empreinte) : plus rien à écrire sous `fp`
                wanted = lambda: any(x["folder"] == folder and x["fp"] == fp for x in list(self.items))
            try:
                if not calc_cache.enabled() or not wanted() or calc_cache.full_cached(folder, fp) or not calc_cache.room_for_full(folder, need):
                    continue  # avant la lecture du DICOM, qui serait perdue (option décochée ou protection posée depuis la mise en file)
                suv, sp, origin = load_suv(folder)
                cts = ct_series(folder)
                uid = default_ct_uid(cts, origin) if cts else None
                ctv = load_ct(folder, suv.shape, sp, origin, uid, cts)
                if wanted():
                    calc_cache.save_full(folder, fp, suv, ctv, sp, origin, uid, ct_choices(cts, origin) if cts else [], pet_files_of(folder))
            except (Exception, SystemExit):  # SystemExit : série refusée par petscan ; dossier déplacé ou illisible : pas de cache, rien d'autre
                pass
            finally:
                suv = ctv = None
                forget_headers(folder)

    def _align(self, s, ref):
        others = [x for x in self.ready() if x is not ref]
        with self._lock:
            done = sum(1 for x in others if x["align"] is not None and x["align"]["ref"] == ref["id"])
        self._atask = {"step": "Référence…" if s is ref else f"Alignement {done + 1} sur {len(others)}…", "progress": None}
        key = calc_cache.align_key(s.get("fp"), ref.get("fp"))  # séance + référence : un autre choix de référence recalcule
        if s is ref:
            A, b, info = np.eye(3), np.zeros(3), {"status": "ref", "method": "référence", "score": None, "rigid": None,
                                                  "shift_mm": [0.0] * 3, "warnings": []}
        elif (hit := calc_cache.load_align(s["folder"], key)) is not None:
            A, b, info = hit  # alignement déjà calculé pour cette paire lors d'une session précédente
        else:
            A, b, info = align_pair(ref, s, lambda: self._check(s))
            calc_cache.save_align(s["folder"], key, A, b, info)
        with self._lock:
            if s["removed"] or self.ref() is not ref:
                return  # référence changée entre-temps : recalculé au prochain tour
            s.update(T=(ref["id"], A, b), align={**info, "ref": ref["id"]})
            self.rev += 1

    # --- affichage ---
    def transform(self, s):
        """(A, b) : voxel p de la référence -> voxel A p + b de s (pleine résolution). Séance pas encore alignée ou non
        alignable : grilles superposées (même origine)."""
        r = self.ref()
        if s is r:
            return np.eye(3), np.zeros(3)
        if s.get("T") and s["T"][0] == r["id"]:  # transformation calculée pour CETTE référence
            return s["T"][1], s["T"][2]
        return np.diag(np.asarray(r["spacing"], float) / np.asarray(s["spacing"], float)), np.zeros(3)

    def displayed(self, folder):
        """Séance de la liste ouverte dans la visionneuse (même dossier), sinon None."""
        norm = lambda f: os.path.normcase(os.path.abspath(f))  # « F:\x » et « F:/x » (ou casse, barre finale) : le même dossier
        return next((s for s in self.ready() if folder and s["folder"] and norm(s["folder"]) == norm(folder)), None)

    def to_ref(self, p, folder):
        """Point p (voxel de la séance affichée) -> (voxel de la référence, exact). Séance affichée hors de la liste :
        p est pris tel quel sur la grille de la référence (exact False)."""
        r, d = self.ref(), self.displayed(folder)
        p = np.asarray(p, float)
        exact = d is not None
        if d is not None and d is not r:
            A, b = self.transform(d)
            p = np.linalg.solve(A, p - b)
        return [int(min(max(round(v), 0), n - 1)) for v, n in zip(p, r["shape"])], exact

    def max_at(self, s, q, radius_mm=12):
        """(SUVmax d'affichage à ≤ radius_mm du voxel q de s, voxel réduit le plus proche de q) ; (None, None) hors du volume.
        Rayon inférieur à un demi-bloc (position exacte) : les blocs à ≤ 1 voxel plein de q (point cliqué juste à côté du pic),
        jamais une structure voisine plus chaude au-delà."""
        k, sp = s["k"], np.asarray(s["spacing"], float) * s["k"]
        c = [int(round((v - (k - 1) / 2) / k)) for v in q]
        # dernières coupes au-delà des blocs entiers (`reduce` les écarte) : bloc du bord
        c = [min(a, m - 1) if v <= full - 1 else a for a, m, v, full in zip(c, s["suv"].shape, q, s["shape"])]
        n = [int(np.ceil(radius_mm / v)) for v in sp]
        rng = [(a - m, a + m) if radius_mm >= v / 2 else (min(a, int((p - 1) // k)), max(a, int((p + 1) // k)))
               for a, m, v, p in zip(c, n, sp, q)]
        win = s["suv"][tuple(slice(max(0, lo), max(0, hi + 1)) for lo, hi in rng)]
        if not win.size:
            return None, None
        return float(win.max()) * SUV_STEP, [min(max(a, 0), m - 1) for a, m in zip(c, s["suv"].shape)]

    def _cache_bytes(self, folder, rev, running):
        """Octets du cache disque du dossier ; pendant le travail de la liste (page qui interroge toutes les 0,7 s), relus
        seulement quand `rev` change, ou après 3 s."""
        hit = self._sizes.get(folder)
        if not (running and hit and hit[0] == rev and time.monotonic() - hit[2] < 3):  # 3 s : « Vider le cache » ne change pas `rev`
            hit = self._sizes[folder] = (rev, calc_cache.folder_bytes(folder), time.monotonic())
        return hit[1]

    def status(self, names=False, folder=None):
        """État lisible par la page : jamais d'identité ni de chemin (nom du dernier segment du dossier si names)."""
        with self._lock:
            r = self.sorted()
            ref, oldest = self.ref(), self.default_ref()
            disp = self.displayed(folder)
            out = []
            for s in r:
                a = s["align"]
                if s["status"] == "ready" and (a is None or (ref and a["ref"] != ref["id"])):
                    a = {"status": "pending"}
                warn = list((a or {}).get("warnings", []))
                if s["pid"] and ref and ref["pid"] and s["pid"] != ref["pid"]:
                    warn.append("Patient différent de la référence d'après les en-têtes DICOM : vérifiez le dossier")
                out.append({"id": s["id"], "date": s["date"], "status": s["status"], "progress": s["progress"],
                            "message": s["message"], "ref": s is ref, "ref_default": s is oldest, "displayed": s is disp,
                            "can_show": bool(s["folder"]), "has_ct": s.get("ct") is not None if s["status"] == "ready" else None,
                            "full": bool(s.get("full")), "align": a and {k: v for k, v in a.items() if k not in ("warnings", "ref")},
                            "warnings": warn, **({"name": _name(s["folder"])} if names else {})})
            # mémoire : bytes / budget = versions réduites seules ; mem_* = réduites + volumes complets (indicateur de la page)
            fb, fbud = self.full_bytes(), self.full_budget()
            res = {"sessions": out, "ref": ref["id"] if ref else None, "ref_auto": self.ref_id is None, "running": self.busy,
                   "task": self.task, "bytes": self.nbytes(), "budget": SERIES_BUDGET, "max": SERIES_MAX, "rev": self.rev,
                   "full_bytes": fb, "full_budget": fbud, "mem_used": self.nbytes() + fb, "mem_budget": SERIES_BUDGET + fbud}
        for o, s in zip(out, r):  # hors verrou : disque lent (carte SD), que les fils de lecture et d'alignement n'attendent pas
            o["cache"] = self._cache_bytes(s["folder"], res["rev"], res["running"]) if s["folder"] else 0
        return res


def _pid(pat):
    """Empreinte SHA-256 de (identifiant, naissance), seulement pour avertir d'un patient différent : jamais l'identité en clair
    (elle est aussi gardée dans le cache de calculs, qui ne doit contenir aucune identité)."""
    return hashlib.sha256(f"{pat['Identifiant']}\0{pat.get('Naissance')}".encode()).hexdigest() if pat.get("Identifiant") else None


def _name(folder):
    """Dernier segment du dossier (jamais le chemin)."""
    return str(folder or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or None
