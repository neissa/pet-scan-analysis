"""Liste de N séances TEP/CT d'un même patient, pour la vue « Évolution temporelle ».

Chaque séance ajoutée est lue en arrière-plan (une à la fois : un seul volume complet en mémoire en plus de la séance
affichée), puis RÉDUITE et le volume complet est libéré. Version réduite, sur la grille native de la séance :
  - TEP : maximum par bloc de k × k × k voxels, quantifié en uint8 au pas de SUV_STEP (0,1 SUV, saturé à 25,5) ;
  - CT : un voxel sur k, quantifié en uint8 de -1000 à +1000 HU (pas ≈ 7,8 HU) : affichage et recalage.
k est le plus petit facteur tel que la séance tienne dans SESSION_BYTES = SERIES_BUDGET / SERIES_MAX : la somme des octets
de toutes les séances ne dépasse jamais SERIES_BUDGET (examen réel 420 × 384 × 384 : k = 2, ≈ 15 Mo par séance).
Ces valeurs ne servent qu'à l'affichage (vue d'évolution, vignettes du PDF) : toute mesure se fait sur le volume natif de
la séance affichée (viewer.State.vol), relue depuis son dossier par « Afficher ».

Alignement : chaque séance est recalée sur la référence (par défaut la plus ancienne) par `compare.estimate_shift`
(translation entière, squelette au CT) puis `refine_rigid` s'il gagne au moins 0,03, sur les CT réduits ; grilles
différentes : CT de la séance rééchantillonné à l'espacement de la référence (jamais le TEP). Le résultat est une
transformation affine (A, b) du voxel p de la référence (pleine résolution) vers le voxel q = A (p + m) + b de la séance
(pleine résolution, m = réglage fin manuel) : elle ne s'applique qu'à l'affichage, en rééchantillonnant la seule coupe
montrée. Rien n'est écrit sur disque : nombres et versions réduites restent en mémoire."""
import threading

import numpy as np
from scipy import ndimage

from compare import estimate_shift, refine_rigid, refine_shift, resample, same_grid
from patient import read_patient_info
from petscan import _headers, _headers_cache, ct_series, default_ct_uid, load_ct, load_suv
from store import date_key

SERIES_MAX = 16                     # séances au plus dans la liste
SERIES_BUDGET = 256 * 2 ** 20       # octets de toutes les versions réduites (TEP + CT)
SESSION_BYTES = SERIES_BUDGET // SERIES_MAX
SUV_STEP = 0.1                      # pas de quantification du TEP réduit (SUV)
CT_LO, CT_HI = -1000.0, 1000.0      # plage du CT réduit (HU)
CT_STEP = (CT_HI - CT_LO) / 255
RIGID_GAIN = 0.03                   # gain de corrélation exigé pour garder la rotation (comme le suivi)


class Cancelled(Exception):
    """Calcul long annulé par l'utilisateur (/cancel) : levé entre deux étapes, jamais au milieu d'une écriture."""


def load_error(e):
    """Message affiché quand la lecture d'un dossier échoue : ce qui ne va pas et que faire, sans trace technique ni chemin.
    Les SystemExit de petscan sont déjà rédigés pour l'utilisateur ; toute autre erreur = fichiers illisibles."""
    if isinstance(e, SystemExit):
        return str(e)
    return "Lecture du dossier impossible : des fichiers DICOM sont illisibles ou incomplets. Vérifiez le dossier (copie terminée ?), puis réessayez."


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
    if not same_grid(er, es):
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
        self.task = None                    # {"step", "progress"} du calcul en cours
        self.rev = 0                        # change à chaque résultat nouveau : URL des images d'évolution
        self._lock, self._thread, self._n = threading.RLock(), None, 0

    # --- liste ---
    def sorted(self):
        return sorted(self.items, key=lambda s: (s["date"] is None, date_key(s["date"]) if s["date"] else (), s["order"]))

    def get(self, sid):
        return next((s for s in self.items if s["id"] == sid), None)

    def ref(self):
        """Référence effective : celle choisie si elle est encore valable, sinon la plus ancienne (dates connues d'abord)."""
        ok = [s for s in self.sorted() if s["status"] not in ("error", "cancelled")]
        return next((s for s in ok if s["id"] == self.ref_id), ok[0] if ok else None)

    def ready(self):
        return [s for s in self.sorted() if s["status"] == "ready"]

    def nbytes(self):
        return sum(a.nbytes for s in self.items for a in (s.get("suv"), s.get("ct")) if a is not None)

    @property
    def busy(self):
        return self._thread is not None

    def add(self, folder, pre=None):
        """Ajoute un dossier (lu en arrière-plan) ou, avec pre = (suv, spacing, ctv, patient), un volume déjà en mémoire
        (séance affichée : pas de relecture). Retourne l'id ; ValueError (phrase pour la page) si la liste est pleine ou si
        le dossier y est déjà."""
        with self._lock:
            if len(self.items) >= SERIES_MAX:
                raise ValueError(f"{SERIES_MAX} séances au plus : retirez-en une avant d'en ajouter une autre.")
            if folder and any(s["folder"] == folder for s in self.items):
                raise ValueError("Ce dossier est déjà dans la liste des séances.")
            self._n += 1
            pat = pre[3] if pre else {}
            s = {"id": str(self._n), "order": self._n, "folder": folder or None, "date": pat.get("Date de l'examen"),
                 "pid": _pid(pat), "status": "pending", "progress": None, "message": "", "align": None, "manual": [0, 0, 0],
                 "removed": False, "pre": pre}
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

    def set_ref(self, sid):
        """sid None : retour à la plus ancienne. False si la séance est inconnue ou en échec."""
        with self._lock:
            if sid is not None:
                s = self.get(sid)
                if s is None or s["status"] in ("error", "cancelled"):
                    return False
            self.ref_id = sid
            self.rev += 1
        self._kick()
        return True

    def set_offset(self, sid, m):
        with self._lock:
            s = self.get(sid)
            if s is None:
                return False
            s["manual"] = [int(v) for v in m]
            self.rev += 1
            return True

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
        with self._lock:
            if self._thread is None:
                self.cancel.clear()
                self._thread = threading.Thread(target=self._run, daemon=True)
                self._thread.start()

    def _next(self):
        with self._lock:
            for s in sorted(self.items, key=lambda s: s["order"]):
                if s["status"] == "pending":
                    s["status"] = "loading"
                    return "load", s, None
            ref = self.ref()
            if ref is not None and ref["status"] == "ready":
                for s in self.ready():
                    if s["align"] is None or s["align"]["ref"] != ref["id"]:
                        return "align", s, ref
            self._thread, self.task = None, None
            return None, None, None

    def _run(self):
        while True:
            job, s, ref = self._next()
            if job is None:
                return
            try:
                self._load(s) if job == "load" else self._align(s, ref)
            except Cancelled as e:
                with self._lock:
                    if not (e.args and e.args[0] == "removed"):
                        self._cancel_all(s, ref)
            except (Exception, SystemExit) as e:
                with self._lock:
                    if job == "load":
                        s.update(status="error", message=load_error(e), progress=None, pre=None)
                    else:
                        s["align"] = {"ref": ref["id"], "status": "error", "warnings": [
                            "Alignement impossible sur cette séance : affichée sans décalage ; réessayez ou réglez-la à la main."]}
                    self.rev += 1

    def _cancel_all(self, cur, ref):
        """Annulation demandée : la séance en cours et celles en attente sont marquées annulées (Réessayer les relance)."""
        r = self.ref()
        for s in self.items:
            if s["status"] in ("pending", "loading"):
                s.update(status="cancelled", message="Chargement annulé.", progress=None, pre=None)
            elif s["status"] == "ready" and r is not None and (s["align"] is None or s["align"]["ref"] != r["id"]):
                s["align"] = {"ref": r["id"], "status": "cancelled", "warnings": []}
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
                self.task = {"step": f"{step} (séance {rank()})…", "progress": s["progress"]}
            return f
        pre, s["pre"] = s.get("pre"), None
        if pre:
            suv, sp, ctv = pre[:3]
            prog(0, 1, "Réduction")(0.5)
        else:
            folder = s["folder"]
            _headers(folder, prog(0, 0.25, "Lecture des en-têtes"))  # rapide : donne la date, qui place la séance dans la liste
            pat = read_patient_info(folder)
            with self._lock:
                s["date"], s["pid"] = pat.get("Date de l'examen"), _pid(pat)
                self.rev += 1
            suv, sp, origin = load_suv(folder, prog(0.25, 0.7, "Lecture du TEP"))
            cts = ct_series(folder)
            ctv = load_ct(folder, suv.shape, sp, origin, default_ct_uid(cts, origin) if cts else None, cts,
                          prog(0.7, 0.95, "Lecture du CT"))
        self._check(s)
        k = factor(suv.shape, ctv is not None)
        q, c = reduce(suv, ctv, k)
        with self._lock:
            if s["removed"]:
                return
            s.update(status="ready", progress=None, message="", spacing=tuple(float(v) for v in sp), shape=tuple(suv.shape), k=k,
                     suv=q, ct=c, suv_max=float(suv.max()), align=None)
            self.rev += 1
        del suv, ctv, pre  # volume complet libéré : seule la version réduite reste
        _headers_cache.clear()  # en-têtes TEP complets du dossier lu : inutiles une fois la séance réduite
        if self.on_ready:
            self.on_ready(s)

    def _align(self, s, ref):
        others = [x for x in self.ready() if x is not ref]
        with self._lock:
            done = sum(1 for x in others if x["align"] is not None and x["align"]["ref"] == ref["id"])
        self.task = {"step": "Référence…" if s is ref else f"Alignement {done + 1} sur {len(others)}…", "progress": None}
        if s is ref:
            A, b, info = np.eye(3), np.zeros(3), {"status": "ref", "method": "référence", "score": None, "rigid": None,
                                                  "shift_mm": [0.0] * 3, "warnings": []}
        else:
            A, b, info = align_pair(ref, s, lambda: self._check(s))
        with self._lock:
            if s["removed"] or self.ref() is not ref:
                return  # référence changée entre-temps : recalculé au prochain tour
            s.update(T=(ref["id"], A, b), align={**info, "ref": ref["id"]})
            self.rev += 1

    # --- affichage ---
    def transform(self, s):
        """(A, b) : voxel p de la référence -> voxel A p + b de s (pleine résolution), réglage fin manuel compris. Séance pas
        encore alignée ou non alignable : grilles superposées (même origine)."""
        r = self.ref()
        if s is r:
            A, b = np.eye(3), np.zeros(3)
        elif s.get("T") and s["T"][0] == r["id"]:  # transformation calculée pour CETTE référence
            A, b = s["T"][1], s["T"][2]
        else:
            A, b = np.diag(np.asarray(r["spacing"], float) / np.asarray(s["spacing"], float)), np.zeros(3)
        return A, b + A @ np.asarray(s["manual"], float)

    def displayed(self, folder):
        """Séance de la liste ouverte dans la visionneuse (même dossier), sinon None."""
        return next((s for s in self.ready() if folder and s["folder"] == folder), None)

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

    def plane(self, s, view, p):
        """Coupe (axiale, coronale ou sagittale, tête en haut) de la séance s sur la grille de la référence, passant par le
        voxel p de la référence. Retourne (TEP en SUV, CT en HU ou None, (espacement ligne, colonne) mm, (fraction ligne,
        colonne) du point p dans la coupe). Seule cette coupe est rééchantillonnée (linéaire) ; hors de s : SUV 0, -1000 HU."""
        r = self.ref()
        nz, ny, nx = r["shape"]
        sp = r["spacing"]
        R = lambda n: np.arange(n, dtype=np.float32)
        if view == "axial":
            g = np.meshgrid(R(ny), R(nx), indexing="ij")
            pts, rs, fr = (np.full_like(g[0], p[0]), g[0], g[1]), (sp[1], sp[2]), ((p[1] + .5) / ny, (p[2] + .5) / nx)
        elif view == "coronal":
            g = np.meshgrid(R(nz)[::-1], R(nx), indexing="ij")
            pts, rs, fr = (g[0], np.full_like(g[0], p[1]), g[1]), (sp[0], sp[2]), ((nz - p[0] - .5) / nz, (p[2] + .5) / nx)
        else:
            g = np.meshgrid(R(nz)[::-1], R(ny), indexing="ij")
            pts, rs, fr = (g[0], g[1], np.full_like(g[0], p[2])), (sp[0], sp[1]), ((nz - p[0] - .5) / nz, (p[1] + .5) / ny)
        A, b = self.transform(s)
        q = np.tensordot(A.astype(np.float32), np.stack(pts), 1) + b.astype(np.float32)[:, None, None]
        k = s["k"]
        suv = ndimage.map_coordinates(s["suv"], (q - (k - 1) / 2) / k, output=np.float32, order=1, cval=0) * SUV_STEP
        ct = None if s["ct"] is None else ndimage.map_coordinates(s["ct"], q / k, output=np.float32, order=1, cval=0) * CT_STEP + CT_LO
        return suv, ct, rs, fr

    def max_at(self, s, q, radius_mm=12):
        """(SUVmax d'affichage à ≤ radius_mm du voxel q de s, voxel réduit le plus proche de q) ; (None, None) hors du volume."""
        k, sp = s["k"], np.asarray(s["spacing"], float) * s["k"]
        c = [int(round((v - (k - 1) / 2) / k)) for v in q]
        n = [max(1, int(np.ceil(radius_mm / v))) for v in sp]
        win = s["suv"][tuple(slice(max(0, a - m), max(0, a + m + 1)) for a, m in zip(c, n))]
        if not win.size:
            return None, None
        return float(win.max()) * SUV_STEP, [min(max(a, 0), m - 1) for a, m in zip(c, s["suv"].shape)]

    def status(self, names=False, folder=None):
        """État lisible par la page : jamais d'identité ni de chemin (nom du dernier segment du dossier si names)."""
        with self._lock:
            r = self.sorted()
            ref, oldest = self.ref(), next((s for s in r if s["status"] not in ("error", "cancelled")), None)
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
                            "manual": s["manual"], "align": a and {k: v for k, v in a.items() if k not in ("warnings", "ref")},
                            "warnings": warn, **({"name": _name(s["folder"])} if names else {})})
            return {"sessions": out, "ref": ref["id"] if ref else None, "ref_auto": self.ref_id is None, "running": self.busy,
                    "task": self.task, "bytes": self.nbytes(), "budget": SERIES_BUDGET, "max": SERIES_MAX, "rev": self.rev}


def _pid(pat):
    """Identité réduite à (identifiant, naissance), gardée en mémoire seulement pour avertir d'un patient différent."""
    return (pat.get("Identifiant"), pat.get("Naissance")) if pat.get("Identifiant") else None


def _name(folder):
    """Dernier segment du dossier (jamais le chemin)."""
    return str(folder or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or None
