"""Visionneuse web TEP : python viewer.py [dossier_dicom]  (ou --demo)."""
import sys


def _ask_folder():
    """Sous-processus de `browse` : boîte native (dossier, ou fichier de travail avec --save / --load) ; le chemin choisi part
    sur la sortie standard."""
    import tkinter as tk
    from tkinter import filedialog
    r = tk.Tk(); r.withdraw(); r.attributes("-topmost", True)
    kw = {"filetypes": [("Travail NETScan", "*.netscan")], "defaultextension": ".netscan"}
    if "--save" in sys.argv:
        print(filedialog.asksaveasfilename(title="Enregistrer le travail", **kw))
    elif "--load" in sys.argv:
        print(filedialog.askopenfilename(title="Ouvrir un travail", **kw))
    else:
        print(filedialog.askdirectory(title="Dossier DICOM"))


# Avant les imports lourds (numpy, scipy, matplotlib, pydicom : ≈ 2 s, bien plus pour l'appli packagée sous Windows) : sans
# cela, chaque ouverture du sélecteur attendait le chargement complet de la visionneuse dans le sous-processus.
if __name__ == "__main__" and "--browse" in sys.argv:
    _ask_folder()
    sys.exit()
if __name__ == "__main__" and "--pilote" in sys.argv:  # serveur MCP dans l'application packagée, sans pilote.py à côté
    import pilote
    sys.argv.remove("--pilote")
    sys.exit(pilote.main())

import argparse
import base64
import hashlib
import multiprocessing
import importlib.util
import io
import json
import itertools
import math
import os
import re
import subprocess
import threading
import time
import webbrowser
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image
from scipy import ndimage

import calc_cache
import petscan
import methods
import rebuild
import store
from compare import estimate_shift, refine_rigid, refine_shift, resample, same_grid, shift_volume
from export_pdf import PDF_LESIONS_MAX, PDF_SESSIONS_MAX, _f2, build_followup_pdf, build_pdf
from method_recist import mark_node
from nodes import detect_nodes, node_at
from organs import ORGANS, _body, segment_organs
from patient import pet_files_of, read_patient_info, read_patient_sul, read_sul, sans_identite
from petscan import (warm_pool, _scaled, analyze, blood_pool_reference, ct_choices, ct_diameter, ct_series, default_ct_uid, liver_reference, load_ct, load_suv,
                     _seg_dist, HEAD_MM, excluder, lesion_shape, measure_at, measure_region, measure_tolerance, n_workers, sul_info, ureter_paths)
import followup
from followup import NO_REF, _cmap, _view, _vmax, to_mm
import relevance
from render import (ANGLES, AXIS, CMAPS, MIP_MIN, ROWCOL, THUMB_ZOOM, UP, _FRONT, _add_b, _angle, _cross, _diff_rgb, _jpeg, _lut, _organ_at_peak, _png,
                    _slice, _slice_off, _up, bar, measure, mip_frames, render, render_rgb, render_study, thumb_png)
from thumbs import (series_thumb, THUMB_MM, _THUMBS, _THUMBS_LOCK, _full_crop, _same_folder, _thumb_put, series_crop, thumb_crop)
from tracking import NEW_MAX, NEW_SCAN, _hu_at, _vals, _with_ct, local_shift, origin_of, rigid_shift, track
from series import CT_LO, CT_STEP, SERIES_MAX, SUV_STEP, Cancelled, Series, _pid, load_error, reduce as series_reduce  # pool de N séances (Cancelled, load_error : partagés)
import totalseg  # organes à la demande par TotalSegmentator (environnement externe)

# sélecteur de dossier natif disponible ? (Linux sans écran, par ex. Docker : non, le chemin se saisit dans la page)
BROWSE = importlib.util.find_spec("tkinter") is not None and (sys.platform in ("win32", "darwin") or bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")))
# noms publics acceptés en plus de l'adresse locale (tunnel Cloudflare du conteneur Docker), séparés par des virgules ; vide : local seulement
HOSTS = tuple(h.strip().lower() for h in os.environ.get("PETSCAN_HOSTS", "").split(",") if h.strip())
# routes du dossier de données : jeton de session exigé quand le verrou est actif (store.session_ok), en plus des POST /ref/*
DATA_ROUTES = ("/data", "/data/preview", "/data/delete", "/data/calc", "/cache/status", "/data/export", "/settings", "/refs", "/ref", "/follow", "/avis", "/thumbs", "/thumb", "/dragon.stl", "/petseries", "/bilan", "/srs/cr",
               "/pilote/fixations", "/pilote/cr", "/ia/apercu", "/ia/journal", "/ia/avis", "/ia/cle")  # second avis par IA (avis_ia.py) : les deux derniers sont des POST


CR_MAX = 20 * 2 ** 20  # fichier joint à un compte rendu (octets) ; types acceptés, jamais une page web ni un programme
CR_TYPES = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


def _pet_pref():
    """Réglage `pet_recon` : reconstruction TEP préférée ; "" sans préférence ou dossier de données verrouillé."""
    try:
        return str(store.config().get("pet_recon") or "")
    except store.Locked:
        return ""


petscan.pet_pref = _pet_pref


def _org_pref():
    """Réglage `org_method` : représentation des organes choisie ("regles" ou "totalseg"), pour toutes les séances ; "" sans choix."""
    try:
        m = store.config().get("org_method")
    except store.Locked:
        return ""
    return m if m in ("regles", "totalseg") else ""
# routes GET qui changent l'état : refusées si la requête vient d'un autre site (Sec-Fetch-Site)
MUTATING_GET = ("/open", "/browse", "/subdirs", "/ctseries", "/petseries","/compare", "/autoalign", "/data/delete", "/data/calc", "/settings", "/follow", "/cancel", "/ia/apercu")
_STARTED = time.time()
# build interne : lancé depuis le source (python viewer.py), ni application packagée ni Android ; seul build à offrir « Relancer le serveur »
DEV = not getattr(sys, "frozen", False) and not (hasattr(sys, "getandroidapilevel") or "ANDROID_DATA" in os.environ)


_SERVER = None  # ThreadingHTTPServer en cours (posé par main), pour libérer le port avant la relance


def _restart():
    """Relance ce processus avec les mêmes arguments (recharge tout le code Python). Le port est libéré d'abord ; sous Windows,
    `os.execv` n'efface pas l'ancien processus (il garderait le port) : nouveau processus puis sortie de celui-ci."""
    args = [sys.executable, *sys.orig_argv[1:]]
    if _SERVER is not None:
        _SERVER.server_close()
    if os.name == "nt":
        subprocess.Popen(args)
        os._exit(0)
    os.execv(args[0], args)


def stale():
    """Vrai si un module Python de NETScan a changé depuis le lancement du serveur : la page, relue à chaque requête, peut
    alors appeler des routes que ce serveur n'a pas (404 « Adresse inconnue ») ; elle demande de relancer NETScan."""
    try:
        return any(p.stat().st_mtime > _STARTED for p in Path(__file__).parent.glob("*.py"))
    except OSError:
        return False


def demo():
    """Volume synthétique avec deux « lésions », pour essayer sans DICOM."""
    z, y, x = np.mgrid[:60, :80, :80]
    suv = 1 + 0.5 * np.random.default_rng(0).random((60, 80, 80))
    for (cz, cy, cx), r, v in [((30, 30, 30), 5, 9), ((20, 50, 55), 3, 5)]:
        suv[(z - cz) ** 2 + (y - cy) ** 2 + (x - cx) ** 2 <= r * r] = v
    ctv = np.where(((z - 30) / 28) ** 2 + ((y - 40) / 32) ** 2 + ((x - 40) / 32) ** 2 < 1, 40, -1000)
    return suv, (3.0, 3.0, 3.0), ctv.astype(np.int16)


def _page(name):
    """Fichier du front (dossier web/) : à côté de la page PETSCAN_INDEX (Android) ou dans web/, à côté du module."""
    return Path(os.environ.get("PETSCAN_INDEX") or Path(__file__).parent / "web" / "index.html").with_name(name)


# front (web/) : avatar.html est l'avatar 3D (ouvert dans une boîte de la page), three.js 0.160.1 est embarqué (MIT,
# three.LICENSE : aucun accès réseau) ; les scripts de la page sont des scripts classiques, chargés dans l'ordre d'index.html
FRONT = ("index.html", "app.css", "etroit.css", "commun.js", "images.js", "interface.js", "suivi.js", "donnees.js", "lecture.js", "seances.js",
         "demarrage.js", "avatar.html", "dragon.js", "three.module.min.js")
FRONT_TYPES = {"html": "text/html; charset=utf-8", "css": "text/css; charset=utf-8", "js": "text/javascript; charset=utf-8"}
FRONT_ROUTES = {"/": "index.html", "/avatar": "avatar.html", **{f"/{n}": n for n in FRONT if not n.endswith(".html")}}
AVATAR_MAX = 256  # côté maximal (voxels) des volumes de l'avatar 3D : textures 3D WebGL2 légères (≤ 16 Mo chacune)


def avatar_data(state, vol):
    """Avatar 3D : longueur de l'en-tête (4 octets, petit-boutiste), en-tête JSON, puis en uint8 sur une même grille réduite
    (z, y, x) : TEP (`series.reduce`), et avec un CT : CT, masque du corps (0–255, bord adouci), organes si déjà calculés.
    Voxels hors du corps (table, air) effacés ; un seul instantané `vol`."""
    suv, spacing, ctv = vol[:3]
    k = -(-max(suv.shape) // AVATAR_MAX)
    pet, ct = series_reduce(suv, ctv, k)
    n = pet.shape
    org = state.organs
    org = org if org is not None and state.vol is vol and org[0].shape == suv.shape else None
    parts = [pet]
    vol_org, names, bones = totalseg.shown(org) if org else (None, ORGANS, totalseg.BONES)
    if ct is not None:
        body = state._body_of(vol)  # masque au pas 2 : voxel réduit i -> voxel plein i*k -> i*k // 2
        body = body[np.ix_(*[np.minimum(np.arange(m) * k // 2, b - 1) for m, b in zip(n, body.shape)])]
        pet[~body] = 0
        ct[~body] = 0
        soft = ndimage.uniform_filter(body.astype(np.float32), 3)  # bord adouci : peau sans marches d'escalier
        parts += [ct, np.rint(soft * 255).astype(np.uint8)]
        if org:
            parts.append(vol_org[::k, ::k, ::k][:n[0], :n[1], :n[2]].astype(np.uint8))
    head = json.dumps({"shape": list(n), "full": list(suv.shape), "spacing": [float(s) * k for s in spacing], "k": k, "suv_step": SUV_STEP,
                       "ct_lo": CT_LO, "ct_step": CT_STEP, "ct": ct is not None,
                       "organs": state.org_status(vol, org),
                       "organes": {i: {"nom": nm, "couleur": c} for i, (nm, c) in names.items()}, "os": list(bones)}).encode()
    return len(head).to_bytes(4, "little") + head + b"".join(p.tobytes() for p in parts)


def avatar_shapes(state, vol, q):
    """Formes des lésions de l'avatar 3D. p = « z,y,x,r;… » (voxels pleine résolution, r : rayon du max local en mm), au plus
    200 ; en-tête JSON comme `avatar_data` (par point : SUVmax, couleur de ce SUVmax dans la palette et la fenêtre de la page,
    coin et forme du cube de `lesion_shape`, seuil retenu `pct`, None si non délimitable ; `dans` : part en % du volume dessiné
    dans les structures segmentées) puis les cubes uint8.
    ValueError si p est invalide."""
    suv, spacing = vol[:2]
    pts = [[int(c) for c in p.split(",")] for p in q.get("p", "").split(";") if p]
    if len(pts) > 200 or any(len(p) != 4 or not 0 <= p[3] <= 30 for p in pts):
        raise ValueError("points invalides")
    org = state.organs
    labels = org[0] if org is not None and state.vol is vol and org[0].shape == suv.shape else None
    shown_lab, names, _ = totalseg.shown(org) if labels is not None else (None, {}, ())
    lut, vmax = _lut(_cmap(q, "jet")), _vmax(q) or 10.0
    heads, cubes = [], []
    for *pos, r in pts:
        top, lo, cube, pct = lesion_shape(suv, spacing, pos, labels, r)
        if top is not None and top <= 0 and labels is not None:  # point posé dans un organe physiologique : mesuré quand même
            top, lo, cube, pct = lesion_shape(suv, spacing, pos, None, r)
        color = None if top is None else "#%02x%02x%02x" % tuple(lut[int(min(max(top / vmax, 0), 1) * 255)])
        dans = []  # part du volume dessiné dans chaque structure affichée (≥ 5 %, les deux premières) : [nom, %]
        if cube is not None and labels is not None:
            n = np.bincount(shown_lab[tuple(slice(a, a + m) for a, m in zip(lo, cube.shape))][cube >= 128])
            dans = [[names[i][0], int(round(100 * n[i] / n.sum()))] for i in np.argsort(-n) if i and i in names and n[i] >= 0.05 * n.sum()][:2]
        heads.append({"suv_max": top, "couleur": color, "lo": lo, "shape": None if cube is None else list(cube.shape), "pct": pct, "dans": dans})
        if cube is not None:
            cubes.append(cube.tobytes())
    head = json.dumps(heads).encode()
    return len(head).to_bytes(4, "little") + head + b"".join(cubes)


CACHE_MB = int(os.environ.get("PETSCAN_CACHE_MB") or (128 if "ANDROID_DATA" in os.environ else 1024))  # cache d'images rendues, en Mo (option --cache-mb)
# --- suivi multi-dates : carte de lésions de référence mesurée à chaque séance ---
# Messages d'erreur renvoyés à la page (_json({"error": …})) : une phrase, ce qui ne va pas puis que faire
NO_VOLUME = "Aucune séance ouverte : ouvrez d'abord un dossier DICOM."
ORG_FAILED = "Segmentation des organes impossible sur cette séance : le reste de l'analyse reste disponible."
BAD_REQUEST = "Requête invalide : rechargez la page, puis réessayez."
VUE_PERIMEE = "La séance affichée a changé entre-temps : rien n'a été fait. Vérifiez la séance et le point, puis recommencez."
UNEXPECTED = "Erreur inattendue du serveur local : réessayez ; si elle persiste, relancez NETScan."
NO_PERCIST = "Seuil PERCIST indisponible sans référence foie : choisissez le seuil manuel."
# actions annoncées par le pilote et ce que la page doit relire : la carte du patient, son suivi, ou un point où aller
PILOTE_ACTIONS = {"afficher": None, "ajouter": None, "enregistrer": None, "aller": "aller", "suivi": "suivi",
                  **dict.fromkeys(("suivre", "rattacher", "ecarter", "revoir", "annuler", "exclu", "valide"), "carte")}
NOT_FOLDER = "Dossier introuvable : vérifiez le chemin ou choisissez le dossier avec le sélecteur."
HTTP_ERRORS = {403: "Requête refusée : ouvrez NETScan depuis son adresse locale (http://127.0.0.1), puis réessayez.",
               404: "Adresse inconnue du serveur local : rechargez la page ; si l'erreur revient, quittez puis relancez NETScan "
                    "(serveur plus ancien que la page).",
               413: "Envoi trop volumineux : effacez quelques mesures, puis réessayez."}



# --- vignettes par lésion : coupes TEP/CT recadrées autour de chaque lésion suivie, une par date ---
# Captées quand le suivi est appliqué à la séance affichée (pics déjà recalés par /follow, aucun recalage refait), quand la
# référence est créée ou complétée depuis la séance affichée, et tirées des séances de la liste (version réduite) pour les
# dates de la carte qui y figurent. En mémoire seulement, jamais sur disque.


def _carte_ok(m):
    """Champs d'une carte de suivi lus par /refs."""
    return isinstance(m, dict) and isinstance(m.get("ref_date"), str) and isinstance(m.get("lesions"), list) and isinstance(m.get("dates"), dict)


def _suivi_ok(m):
    """Suivi lu dans un fichier de travail (venu d'ailleurs) : forme sans laquelle /avis ou /follow échoueraient."""
    return (_carte_ok(m) and all(isinstance(l, dict) and re.match(r"^L\d+$", str(l.get("id"))) and isinstance(l.get("vox"), list) and len(l["vox"]) == 3
                                  and all(type(c) in (int, float) for c in l["vox"]) for l in m["lesions"])
            and all(isinstance(d, dict) and isinstance(d.get("values"), dict) for d in m["dates"].values()))


_SEANCE = re.compile(r"^(a|b|d:\d{4}-\d{2}-\d{2}|s:\d{1,6})$")  # s:<id> : séance du pool (series.py)
LESION_MODES = ("aucune", "cochees", "toutes", "suivies")  # suivies : lésions de la carte de référence (résolues ici)


def pdf_options(req):
    """Sections de l'export PDF demandées par la page : (séances sans doublon, mode, ids [[z, y, x]…]), ou None si ni
    `seances` ni `lesions` (page des coupes seule). ValueError sur toute entrée invalide (types, au plus 30 séances, 200 ids)."""
    if "seances" not in req and "lesions" not in req:
        return None
    se, le = req.get("seances", ["a"]), req.get("lesions", {"mode": "aucune"})
    if not isinstance(se, list) or len(se) > 30 or not all(isinstance(s, str) and _SEANCE.match(s) for s in se):
        raise ValueError("seances")
    if not isinstance(le, dict) or le.get("mode") not in LESION_MODES:
        raise ValueError("lesions")
    ids = le.get("ids", [])
    if not isinstance(ids, list) or len(ids) > 200 or not all(
            isinstance(p, list) and len(p) == 3 and all(type(c) is int and 0 <= c < 100_000 for c in p) for p in ids):
        raise ValueError("ids")
    return list(dict.fromkeys(se)), le["mode"], ids


def browse(*mode):
    """Sélecteur de dossier (ou de fichier : "--save", "--load") natif (tkinter, dans un sous-processus car il veut le thread principal) ; None si annulé.
    Le sous-processus relance ce programme avec --browse (application packagée : sys.executable est l'exécutable lui-même)."""
    cmd = [sys.executable] + ([] if getattr(sys, "frozen", False) else [__file__]) + ["--browse", *mode]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=300).stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _visible(f, root):
    """Faux si f est sous un dossier caché (« .netscan_cache ») de root : ce n'est pas une séance."""
    return not any(part.startswith(".") for part in f.relative_to(root).parts[:-1])


def _study(d, essais=20):
    """(StudyInstanceUID, StudyDate, empreinte du patient, Modality, modalités) d'après le premier fichier DICOM lisible de chaque
    dossier de série sous d (« tep/ », « ct/ » ; hors dossiers cachés, `essais` fichiers lus au plus), sinon None. Modality : « PT »
    si une série TEP est vue, modalités : toutes celles vues (une séance rangée en tep/ + ct/ est « TEP + CT »).
    L'empreinte (SHA-256 de identifiant + naissance) ne sert qu'à regrouper : l'identité ne quitte pas cette fonction."""
    import pydicom
    tentes, base, vus, lus = 0, None, set(), set()
    for f in d.rglob("*"):
        if f.parent in lus or not f.is_file() or not _visible(f, d):  # une série = un dossier : un seul fichier lu par dossier
            continue
        tentes += 1
        if tentes > essais:
            break
        try:
            h = pydicom.dcmread(f, stop_before_pixels=True,
                                specific_tags=["StudyInstanceUID", "StudyDate", "PatientID", "PatientBirthDate", "Modality"])
        except Exception:
            continue
        if "StudyDate" not in h and "StudyInstanceUID" not in h:
            continue
        lus.add(f.parent)
        vus.add(str(h.get("Modality", "")))
        if base is None:
            who = hashlib.sha256(f"{h.get('PatientID', '')}|{h.get('PatientBirthDate', '')}".encode()).hexdigest()[:12]
            base = (str(h.get("StudyInstanceUID", "")), str(h.get("StudyDate", "")), who)
    if base is None:
        return None
    mods = tuple(sorted(m for m in vus if m))
    return (*base, "PT" if "PT" in mods else (mods[0] if mods else ""), mods)


def _groups(dirs, studies):
    """Regroupe les sous-dossiers par examen (même patient, même date ; à défaut le dossier seul) : un TEP et son CT rangés côte à
    côte forment un seul examen. [{date, modalites, path, n, separe}] ; `path` : le dossier du TEP (celui qui s'ajoute au pool),
    `separe` : l'examen tient en plusieurs sous-dossiers, dont le CT n'est lu que s'il est sous celui du TEP."""
    g = {}
    for d, s in zip(dirs, studies):
        g.setdefault((s[2], s[1]) if s and s[1] else ("", d["path"]), []).append((d, s))
    out = []
    for (_, date), items in g.items():
        pt = next((d for d, s in items if s and s[3] == "PT"), items[0][0])
        out.append({"date": date if len(date) == 8 else "", "modalites": sorted({m for _, s in items if s for m in s[4]}),
                    "path": pt["path"], "n": sum(d["n"] for d, _ in items), "separe": len(items) > 1})
    return sorted(out, key=lambda x: x["date"])


def subdirs(folder, cap=5000):
    """Sous-dossiers de `folder` qui contiennent des fichiers : {folder, own, single, dirs: [{name, path, n}]}. `single` : tous les
    sous-dossiers sont du même examen (même étude DICOM : par exemple « tep » et « ct » d'une seule séance), donc le dossier est
    une séance et pas un lot de séances. n = fichiers au-dessous (plafonné à `cap`)."""
    p = Path(folder) if folder else None
    if not p or not p.is_dir():
        return {"error": NOT_FOLDER}
    dirs, own, studies, travaux = [], False, [], []
    try:
        for e in sorted(p.iterdir(), key=lambda e: e.name.lower()):
            if e.is_file():
                if e.suffix == ".netscan":  # travail enregistré : proposé à l'ouverture, pas un fichier de séance
                    travaux.append(e.name)
                else:
                    own = True
            elif e.is_dir() and not e.name.startswith("."):  # « .netscan_cache » n'est pas une séance
                n = sum(1 for _ in itertools.islice((f for f in e.rglob("*") if f.is_file() and _visible(f, e)), cap))
                if n:
                    dirs.append({"name": e.name, "path": str(e), "n": n})
                    studies.append(_study(e))
    except OSError:
        return {"error": "Dossier illisible : vérifiez les droits d'accès."}
    # même examen = même patient et même date (le TEP et le CT d'une séance n'ont pas toujours le même UID d'étude)
    single = bool(dirs) and None not in studies and len({(s[2], s[1]) if s[2] and s[1] else s[:2] for s in studies}) == 1
    return {"folder": str(p), "own": own, "single": single, "dirs": dirs, "groupes": _groups(dirs, studies), "travaux": travaux}


def session_root(folder):
    """Dossier d'une séance : si `folder` (par ex. « tep ») a des voisins du même examen (« ct »), c'est leur dossier parent, qui porte
    aussi le cache disque ; sinon `folder` lui-même."""
    p = Path(folder).resolve()
    if p.parent == p:
        return str(folder)
    r = subdirs(str(p.parent), cap=50)
    if r.get("single") and len(r["dirs"]) > 1 and any(Path(d["path"]).resolve() == p for d in r["dirs"]):
        return r["folder"]
    return str(folder)


class State:
    """Volume courant, remplaçable à chaud : `vol` est un tuple (suv, spacing, ctv, patient, folder) échangé d'un bloc,
    donc lisible sans verrou. Le chargement d'un dossier se fait en arrière-plan ; en cas d'erreur l'ancien volume reste."""

    def __init__(self):
        self.vol = None
        self.work_map = None  # suivi du travail ouvert, en attente du patient affiché (/work/suivi)
        self.organs = None  # (labels, infos[, detail TotalSegmentator]) du volume courant, calculés en arrière-plan
        self.org_failed = None  # tuple `vol` dont la segmentation a échoué : « indisponible » au lieu de « en calcul » sans fin
        self.job = None     # dernier recalcul demandé : {folder, uid, method, running, error}
        self.cjob = None    # recréation des caches (rebuild.py) : {running, done, total, step, errors}
        self.mips = None    # {angle: image} du MIP tourné, remplie en arrière-plan
        self.cts = None     # séries CT du dossier : {series, origin, choices, uid}
        self.cmp = None     # séance B recalée sur la grille de A : {suv, ctv, patient, folder, shift, score}
        self.cmp_status, self.cmp_message = "idle", ""
        self._ctcache = {}  # {uid: CT rééchantillonné} : un changement de série déjà chargée est instantané
        self._orgcache = {} # {uid: (labels, infos)} : idem pour les organes
        self._body, self._bodylock = None, threading.Lock()  # (volume, masque du corps) : voir `_body_of`
        self.cache_fp = None  # (volume, empreinte du cache disque de ses calculs) : posé par `_organs`, lu par `nodes_of`
        self._sig, self._sig_lock = None, threading.Lock()  # (dossier, `calc_cache.signature`) de la séance chargée : voir `fp`
        self._nodecache, self._nodelock = {}, threading.Lock()  # {id(labels): (labels, ganglions candidats)}
        self.status, self.message = "idle", ""
        self.progress = self.cmp_progress = None  # avancement 0..1 du chargement en cours (None = inconnu)
        self._lock = threading.Lock()
        self._refct = (None, None)  # (dossier, CT) de la séance de référence du suivi, relu une fois
        # --- progression et annulation des calculs longs : drapeau coopératif vérifié entre deux étapes (lecture d'un lot de
        # fichiers, lésion suivante) ; jamais pendant l'écriture du résultat, donc l'état reste celui d'avant l'annulation ---
        self.cancel = {w: threading.Event() for w in ("load", "compare", "follow", "series", "cache", "ia")}
        self.ia, self.ia_run = None, False  # second avis par IA (avis_ia.py) : aperçu montré en attente d'envoi ; envoi en cours
        self.ia_tab = None  # avis reçus sur le tableau des fixations : {vol, thr, org, avis: {pic: avis}} (`followup._ia_lignes`)
        self.ftask = None  # suivi en cours : {"step", "progress"} (lu par /fstatus), None sinon
        self.series = Series(self.cancel["series"], self._series_ready)  # pool de N séances : A et B y sont choisies
        # dernière action d'un LLM (pilote.py), lue par la page ouverte (`/pilote`) : rangs n (toute action), carte, suivi et aller
        # (dernière de chaque sorte, voir PILOTE_ACTIONS), croissants même après une relance
        self.pilote = {"n": 0, "carte": 0, "suivi": 0, "aller": 0, "action": None, "point": None, "vue_point": None}
        self.gen = 0  # change à chaque volume affiché : clé du cache d'images (un id() d'array peut resservir après libération)
        self.shown = time.time_ns() // 10**6  # (départ à l'heure : une page restée ouverte ne confond pas deux lancements) change à chaque `set` (même séance réaffichée comprise), pas au changement de série CT : fils lancés avant périmés

    def _series_ready(self, s):
        """Première séance du pool prête alors que rien n'est affiché : elle devient la séance affichée (volume complet du
        pool s'il est gardé, sinon relu)."""
        if self.vol is None and s["folder"] and self.status != "loading" and not getattr(self, "work_wait", False):  # travail en cours d'ouverture : la page affiche sa séance A, pas la 1re lue
            self.open(s["folder"], s.get("full"), root=True)

    def check(self, what):
        """Lève Cancelled si l'annulation de `what` a été demandée."""
        if self.cancel[what].is_set():
            raise Cancelled(what)

    def set(self, suv, spacing, ctv, patient=None, folder="", sul=None, origin=None):
        self.sul = sul or sul_info(None, None, None)  # facteur SUV -> SUL ; repli SUV poids sans taille ni sexe
        self.origin = origin  # (z0, y0, x0) en mm, coordonnées DICOM du voxel 0 ; None : démo
        self.follow = None    # dernier suivi appliqué à cette séance : {key, shift, score, method, cache, rows}
        self._ref = (None, None)  # (clé, référence foie PERCIST) calculée à la demande
        self.les_last = None      # (suv, seuil, lésions) du dernier /lesions : le tableau affiché, pour le PDF
        self.organs = self.org_failed = self.mips = self.cts = None
        self._ctcache, self._orgcache, self._nodecache = {}, {}, {}
        self._les_cache = {}  # {(volume, seuil, organes, facteur): (suv, organes, lésions)} : détections récentes
        _FRONT.clear()  # MIP de face des séances précédentes
        with self._lock:  # d'un bloc : une séance B en fin de chargement est posée avant (et effacée ici) ou refusée
            self.shown += 1
            self.cmp = None
            self.cmp_status, self.cmp_message = "idle", ""
            self.vol = (suv, spacing, ctv, patient or {}, folder)
        self.gen += 1  # après vol, et la requête lit gen avant vol : jamais l'ancienne image rangée sous la nouvelle clé
        self.status, self.message = "ready", ""
        threading.Thread(target=self._mips, args=(self.vol,), daemon=True).start()

    def liver_ref(self, suv, labels, spacing):
        """Référence foie PERCIST (`liver_reference`), recalculée seulement si le volume, les organes ou le facteur changent."""
        key = (id(labels), id(suv), self.sul["factor"])
        if self._ref[0] != key:
            self._ref = (key, liver_reference(suv, labels, spacing, self.sul["factor"]))
        return self._ref[1]

    def ref_ct(self, folder, progress=None):
        """CT de la séance de référence sur sa grille TEP, relu depuis son dossier puis gardé ; None si absent.
        progress(f) : avancement 0..1 (peut lever Cancelled : rien n'est alors gardé)."""
        if self._refct[0] != folder:
            try:
                ct = calc_cache.full_ct(folder, calc_cache.fingerprint(folder))  # déjà lu une fois : pas de relecture du DICOM (86 s sur tablette)
                if ct is None:
                    suv, sp, origin = load_suv(folder, _scaled(progress, 0, 0.5))
                    ct = load_ct(folder, suv.shape, sp, origin, progress=_scaled(progress, 0.5, 1))
                self._refct = (folder, ct)
            except Cancelled:
                raise
            except (Exception, SystemExit):  # dossier déplacé ou sans TEP : suivi sans CT de référence
                self._refct = (folder, None)
        return self._refct[1]

    def sig(self, folder):
        """`calc_cache.signature` du dossier chargé, en un seul parcours du dossier par chargement (chargement, MIP, organes,
        organes copiés : ~2,5 s chacun sur une carte SD de téléphone) ; `_load` le relit à chaque ouverture."""
        with self._sig_lock:  # MIP et organes démarrent ensemble : le second attend le parcours du premier
            if not self._sig or self._sig[0] != folder:
                self._sig = (folder, calc_cache.signature(folder))
            return self._sig[1]

    def fp(self, folder, uid=None):
        sig = self.sig(folder)
        return calc_cache.fingerprint(folder, uid, sig) if sig else None

    def _organs(self, vol, uid):
        cache = self._orgcache  # celui de ce dossier : si on change de dossier pendant le calcul, on n'y touche plus
        sig = self.sig(vol[4])
        fp = self.fp(vol[4], uid)  # None : cache disque inactif
        self.cache_fp = (vol, fp)
        try:
            pref, res = _org_pref(), None
            if not pref and totalseg.python() is None:  # appareil sans TotalSegmentator (Android) : un calcul fait ailleurs est repris
                res = calc_cache.load_organs(vol[4], fp, "totalseg", uid, sig)
            if res is None:
                res = calc_cache.load_organs(vol[4], fp, pref or None, uid, sig)
            if res is not None and res[0].shape != vol[0].shape:  # cache copié d'une autre grille
                res = None
            if res is None and pref == "totalseg":  # pas encore calculé sur cette séance : les règles en attendant
                res = calc_cache.load_organs(vol[4], fp, "regles", uid, sig)
            if res is None:
                res = segment_organs(vol[0], vol[2], vol[1], body=self._body_of(vol))
                calc_cache.save_organs(vol[4], fp, res, uid, sig)
        except Exception:  # une segmentation ratée ne doit pas gêner la visionneuse
            if self.vol is vol:
                self.org_failed = vol
            return
        cache[uid] = res
        if self.vol is vol:  # le volume n'a pas changé pendant le calcul
            self.organs = res
            self.follow_pref()
        try:
            self.nodes_of(vol, res[0])  # ganglions candidats, gardés avec ces organes (la page n'attend pas)
        except Exception:
            pass

    def org_status(self, vol, org):
        """État des organes `org` de la séance vol pour la page : "ready", "unavailable" (pas de CT ou échec) ou "computing"."""
        if vol[2] is None or (not org and self.org_failed is vol):
            return "unavailable"
        return "ready" if org else "computing"

    def follow_pref(self):
        """Met les organes affichés sur la représentation choisie, en arrière-plan."""
        pref, org = _org_pref(), self.organs
        if pref and org is not None and pref != calc_cache.method_of(org) and (pref == "regles" or totalseg.python()):
            self.recompute_organs(pref)  # refusé si un calcul tourne déjà : repris à sa fin

    def recompute_organs(self, method):
        """Remplace les organes affichés en les recalculant par `method` ("regles" ou "totalseg"), en arrière-plan ;
        les précédents restent jusqu'au résultat. Rend un message si ce n'est pas possible."""
        vol = self.vol
        if vol is None or vol[2] is None:
            return "Pas de CT sur cette séance : les organes ne peuvent pas être calculés."
        if self.organs is None and self.org_failed is not vol:
            return "Les organes sont encore en calcul : réessayez dans un instant."
        if self.job and self.job["running"]:
            return "Un recalcul des organes est déjà en cours."
        uid = self.cts["uid"] if self.cts else None
        self.job = {"folder": vol[4], "uid": uid, "method": method, "running": True, "error": ""}
        self.org_failed = None  # nouvel essai après un échec : de nouveau « en calcul »
        threading.Thread(target=self._recompute, args=(self.job, vol, self._orgcache), daemon=True).start()
        return None

    def _recompute(self, job, vol, cache):
        try:
            fp = calc_cache.fingerprint(vol[4], job["uid"])
            # passer à l'autre méthode : si elle a déjà été calculée sur cette séance, on la reprend ; le bouton de la méthode affichée recalcule
            res = calc_cache.load_organs(vol[4], fp, job["method"], job["uid"]) if self.organs is None or job["method"] != calc_cache.method_of(self.organs) else None
            if res is not None:
                pass
            elif job["method"] == "totalseg":
                res = totalseg.segment(vol[0], vol[2], vol[1], totalseg.kept(vol[4]))
                job["device"] = totalseg.last.device
            else:
                res = segment_organs(vol[0], vol[2], vol[1], body=self._body_of(vol))
            calc_cache.drop(vol[4], f"nodes_{calc_cache.method_of(res)}", job["uid"])  # les ganglions dépendent des organes
            calc_cache.save_organs(vol[4], fp, res, job["uid"])
            cache[job["uid"]] = res
            cur = self.vol
            if cache is self._orgcache and cur[0] is vol[0] and (self.cts["uid"] if self.cts else None) == job["uid"]:
                self.cache_fp = (cur, fp)
                self.gen += 1  # images en cache : la surcouche change
                self.organs = res
                self.nodes_of(cur, res[0])
        except RuntimeError as e:  # motif lisible de TotalSegmentator
            job["error"] = str(e)
        except Exception:
            job["error"] = "Recalcul des organes impossible sur cette séance."
        finally:
            if job["error"] and self.organs is None and self.vol is vol:
                self.org_failed = vol
            job["running"] = False
            # séance changée pendant le calcul : elle suit à son tour ; pas de nouvel essai après un échec sur la même
            if not job["error"] or (self.vol[4], self.cts["uid"] if self.cts else None) != (job["folder"], job["uid"]):
                self.follow_pref()

    def _body_of(self, vol):
        """Masque du corps au pas 2 de la séance vol (CT requis), calculé une fois pour les organes et pour les ganglions."""
        with self._bodylock:
            if self._body is None or self._body[0] is not vol:
                self._body = (vol, _body(vol[2][::2, ::2, ::2]))
            return self._body[1]

    def nodes_of(self, vol, labels, compute=True):
        """Ganglions candidats (`nodes.detect_nodes`, approximatif) de la séance vol avec les organes `labels`, calculés une
        fois ; None sans CT, ou s'ils ne sont pas encore calculés et compute=False."""
        if vol[2] is None:
            return None
        hit = self._nodecache.get(id(labels))
        if hit is None or hit[0] is not labels:
            if not compute:
                return None
            with self._nodelock:  # un seul calcul à la fois (le fil des organes et une requête /nodes)
                hit = self._nodecache.get(id(labels))
                if hit is None or hit[0] is not labels:
                    fp = self.cache_fp[1] if self.cache_fp and self.cache_fp[0] is vol else None
                    method = next((calc_cache.method_of(r) for r in self._orgcache.values() if r[0] is labels), "regles")
                    uid = self.cts["uid"] if self.cts else None
                    nodes = calc_cache.load_nodes(vol[4], fp, method, uid)
                    if nodes is None:
                        ref = liver_reference(vol[0], labels, vol[1])
                        nodes = detect_nodes(vol[2], vol[0], vol[1], labels, ref["mean"] if ref else None, body=self._body_of(vol))
                        calc_cache.save_nodes(vol[4], fp, nodes, method, uid)
                    hit = (labels, nodes)
                    self._nodecache[id(labels)] = hit
        return hit[1]

    def _mips(self, vol):
        """MIP de face tourné autour de l'axe vertical, tous les 10°, en pleine résolution (quelques secondes pour les 35 angles).
        Un seul cœur ou Android : grille xy réduite ×2 (4 fois moins de mémoire et de calcul)."""
        n = self.shown

        def shown():  # même affichage : un changement de série CT remplace `vol` sans rien changer au MIP
            return self.shown == n and self.vol is not None and self.vol[0] is vol[0]
        try:
            k = 1 if n_workers() > 1 else 2
            sub = vol[0][:, ::k, ::k]
            frames = {}
            if shown():
                self.mips = frames  # remplie au fil du calcul : les premiers angles sont déjà utilisables
            fp = self.fp(vol[4])  # le MIP ne dépend pas du CT
            hit = calc_cache.load_mips(vol[4], fp)
            if hit is not None:
                frames.update(hit)
                return

            for a, img in mip_frames(sub, [a for a in ANGLES if a]):  # l'angle 0 est servi en pleine résolution, sans cache
                if not shown():  # séance remplacée entre-temps : on n'ajoute plus rien
                    return
                frames[a] = img
            if shown():
                calc_cache.save_mips(vol[4], fp, frames)
        except Exception:
            pass

    def known_folders(self):
        """Dossiers des séances connues (affichée et liste) : seuls ceux-là sont vus ou vidés par le cache de calculs."""
        return [f for f in dict.fromkeys([self.vol and self.vol[4]] + [s["folder"] for s in self.series.items]) if f]

    def rebuild_calc(self):
        """Vide le cache disque des calculs puis relance organes, ganglions et MIP de la séance affichée. Ce que
        TotalSegmentator a calculé reste (`calc_cache.clean`)."""
        n = calc_cache.clean(self.known_folders(), keep_ts=True)
        self.reload_calc()
        return n

    def reload_calc(self):
        """Relit (ou recalcule) organes, ganglions et MIP de la séance affichée."""
        vol = self.vol
        if vol is not None:
            uid = self.cts["uid"] if self.cts else None
            self.organs = self.org_failed = self.mips = None
            self._orgcache, self._nodecache = {}, {}
            threading.Thread(target=self._mips, args=(vol,), daemon=True).start()
            if vol[2] is not None:
                threading.Thread(target=self._organs, args=(vol, uid), daemon=True).start()

    def ts_cached(self):
        """La séance affichée a-t-elle des organes TotalSegmentator déjà calculés sur disque ?"""
        vol, uid = self.vol, self.cts["uid"] if self.cts else None
        fp = vol and calc_cache.fingerprint(vol[4], uid)
        return bool(fp) and calc_cache.load_organs(vol[4], fp, "totalseg", uid) is not None

    def mip_frame(self, i):
        """Image du MIP à l'angle i (arrondi à 10°) ; None pour 0° (pleine résolution) ou si pas encore calculée."""
        a = _angle(i)
        return None if a == 0 else (self.mips or {}).get(a)

    def open_ct(self, uid):
        """Recharge seulement le CT depuis une autre série ; None si la série est inconnue, False si un chargement est en cours."""
        cts = self.cts
        if cts and cts["series"] is None:  # volume remonté du cache disque : les séries CT (en-têtes) ne sont lues que maintenant
            cts["series"] = ct_series(self.vol[4])
        if not cts or uid not in cts["series"]:
            return None
        ctv = self._ctcache.get(uid)
        if ctv is not None:  # série déjà en mémoire : bascule instantanée
            self._swap_ct(uid, ctv)
            with self._lock:
                if self.status != "loading":  # efface une erreur ou une annulation précédente : la page lit « ready »
                    self.status, self.message = "ready", ""
            return True
        with self._lock:
            if self.status == "loading":
                return False
            self.status, self.message = "loading", "Chargement du CT…"
        threading.Thread(target=self._reload_ct, args=(uid,), daemon=True).start()
        return True

    def _swap_ct(self, uid, ctv):
        """Remplace le CT affiché ; les organes viennent du cache s'ils ont déjà été calculés pour cette série."""
        vol = self.vol
        self.vol = (vol[0], vol[1], ctv, vol[3], vol[4])
        self.cts = {**self.cts, "uid": uid}
        self.organs = self._orgcache.get(uid)
        if self.organs is None:
            threading.Thread(target=self._organs, args=(self.vol, uid), daemon=True).start()
        else:
            self.follow_pref()

    def _reload_ct(self, uid):
        vol, cts, cache = self.vol, self.cts, self._ctcache
        self.cancel["load"].clear()
        try:
            ctv = load_ct(vol[4], vol[0].shape, vol[1], cts["origin"], uid, cts["series"], progress=self._set_progress)
        except Cancelled:
            self.status, self.message = "cancelled", "Chargement du CT annulé : la couche CT affichée reste la même."
        except SystemExit as e:
            self.status, self.message = "error", load_error(e)
        except Exception as e:
            self.status, self.message = "error", load_error(e)
        else:
            cache[uid] = ctv
            self._swap_ct(uid, ctv)
            self.status, self.message = "ready", ""
        self.progress = None

    def open_compare(self, folder, pre=None):
        """Charge une 2e séance du même patient et la recale sur la grille de la séance courante (en arrière-plan).
        pre : volume complet gardé par le pool (`series`, clés suv, spacing, ct, patient) : pas de relecture du dossier.
        False s'il n'y a pas de volume ou si un chargement de séance B est déjà en cours."""
        with self._lock:
            if self.vol is None or self.cmp_status == "loading":
                return False
            self.cmp_status, self.cmp_message = "loading", "Chargement de la séance B…"
            self.cmp_progress = None
            self.cancel["compare"].clear()
            args = (folder, self.vol, pre, self.shown)
        threading.Thread(target=self._load_compare, args=args, daemon=True).start()
        return True

    def _load_compare(self, folder, vol, pre=None, n=None):
        n = self.shown if n is None else n  # affichage de A pour lequel B est chargée

        def note(**kw):  # avancement et messages : rien si A a été réaffichée (`set` a tout remis à zéro)
            with self._lock:
                if self.shown == n:
                    self.__dict__.update(kw)
        try:
            def prog(f):
                self.check("compare")
                note(cmp_progress=f)
            if pre:
                suv, spacing, ctb, patient = pre["suv"], pre["spacing"], pre["ct"], pre["patient"]
            else:
                suv, spacing, origin = load_suv(folder, _scaled(prog, 0, 0.35))
                series = ct_series(folder, _scaled(prog, 0.35, 0.45))
                ctb = load_ct(folder, suv.shape, spacing, origin, default_ct_uid(series, origin) if series else None, series,
                              _scaled(prog, 0.45, 0.8))
                patient = read_patient_info(folder)
            warning, native_suv = None, suv
            if not same_grid(vol[1], spacing):  # B ramenée à l'espacement de A (même origine) pour l'affichage et le recalage
                mm = lambda sp: " × ".join(f"{v:.2f}".replace(".", ",") for v in sp)
                warning = (f"B rééchantillonnée de {mm(spacing)} à {mm(vol[1])} mm (linéaire) : TEP de B interpolé pour l'affichage "
                           "(différence, mélange) seulement ; les SUV de B du tableau des lésions restent lues sur sa grille native ; mesure manuelle sur B approchée")
                note(cmp_message="Rééchantillonnage de la séance B…")
                suv = resample(suv, spacing, vol[1], order=1, fill=0.0)
                ctb = resample(ctb, spacing, vol[1], order=1, fill=-1000) if ctb is not None else None
            if vol[2] is None or ctb is None:
                shift, score = (0, 0, 0), None  # pas de CT pour recaler : on garde l'alignement des grilles, sans recalage
            else:
                note(cmp_message="Recalage des deux séances…")
                prog(0.85)
                shift, score = estimate_shift(vol[2], ctb)
            shift = tuple(int(s) for s in shift)
            native = (native_suv, spacing, shift) if warning else None  # SUV de B lues sur sa grille native (`_add_b`)
            aligned = (shift_volume(suv, shift, vol[0].shape, 0.0),
                       shift_volume(ctb, shift, vol[0].shape, -1000) if ctb is not None else None)
            self.check("compare")  # dernière chance avant de remplacer la séance B
        except Cancelled:
            note(cmp_status="cancelled", cmp_message="Comparaison annulée : la séance B n'a pas été chargée.")
        except (Exception, SystemExit) as e:
            note(cmp_status="error", cmp_message=load_error(e))
        else:
            with self._lock:
                if self.shown == n:  # séance A pas réaffichée pendant le calcul (sa série CT a pu changer) ; sinon `set` a déjà tout remis à zéro
                    self.cmp = {"suv": aligned[0], "ctv": aligned[1], "patient": patient, "folder": folder, "shift": shift, "score": score,
                                "warning": warning, "native": native}
                    self.gen += 1  # après cmp : une ancienne séance B n'est jamais servie depuis le cache d'images pour la nouvelle
                    self.cmp_status, self.cmp_message = "ready", ""
        note(cmp_progress=None)

    def open(self, folder, pre=None, root=False):
        """Lance le chargement ; False si un chargement est déjà en cours. pre : volume complet gardé par le pool
        (`series`, mêmes données que la lecture du dossier) : affiché sans relecture. root : dossier d'une séance du pool, déjà
        dossier de séance (session_root relirait les en-têtes de tout le dossier parent avant même d'annoncer le chargement)."""
        if not root:
            folder = session_root(folder)  # le sous-dossier du TEP seul : on prend le parent qui contient aussi le CT (sinon pas de foie PERCIST)
        with self._lock:
            if self.status == "loading":
                return False
            self.work_wait = False
            self.status, self.message = "loading", f"Chargement de {folder}…"
            self.progress = None  # sinon la barre repartirait de la valeur finale du chargement précédent (100 %)
            self.cancel["load"].clear()
        threading.Thread(target=self._load, args=(folder, pre), daemon=True).start()
        return True

    def _set_progress(self, f):
        self.check("load")  # appelé entre deux lots de fichiers lus : point d'annulation
        self.progress = f

    def _load(self, folder, pre=None):
        self._sig = None  # dossier peut-être modifié depuis la dernière ouverture : parcouru à nouveau (une fois)
        try:
            if pre:
                suv, spacing, origin, series, uid, ctv = (pre[k] for k in ("suv", "spacing", "origin", "cts", "uid", "ct"))
                patient, sul = pre["patient"], pre["sul"]
                choices = ct_choices(series, origin) if series else []
            else:
                fp = self.fp(folder)
                z = calc_cache.load_full(folder, fp)
                if z is not None:  # volume complet déjà lu une fois : remonté du disque, sans relire le DICOM (séries CT lues à la demande)
                    suv, spacing, origin, ctv, uid = z["suv"], z["spacing"], z["origin"], z["ct"], z["uid"]
                    series, choices = None, z["choices"]
                    self._set_progress(0.8)
                    ps = read_patient_sul(folder, z["pet"])  # un seul fichier PET : tout le dossier (CT compris) prend ~5 s à froid
                    patient, sul = ps if ps else (read_patient_info(folder), read_sul(folder))
                    if not ps:  # volume écrit sans le fichier PET de référence : on le note pour la prochaine fois
                        threading.Thread(target=lambda: calc_cache.set_pet(folder, fp, pet_files_of(folder)), daemon=True).start()
                else:
                    suv, spacing, origin = load_suv(folder, _scaled(self._set_progress, 0, 0.45))
                    series = ct_series(folder, _scaled(self._set_progress, 0.45, 0.6))
                    uid = default_ct_uid(series, origin) if series else None
                    ctv = load_ct(folder, suv.shape, spacing, origin, uid, series, _scaled(self._set_progress, 0.6, 1))
                    patient, sul = read_patient_info(folder), read_sul(folder)
                    choices = ct_choices(series, origin) if series else []
                    threading.Thread(target=calc_cache.save_full, args=(folder, fp, suv, ctv, spacing, origin, uid, choices, pet_files_of(folder)),
                                     daemon=True).start()
            self.check("load")  # dernière chance avant de remplacer la séance affichée
        except Cancelled:
            self.status = "cancelled"
            self.message = "Chargement annulé : la séance affichée reste inchangée." if self.vol else "Chargement annulé."
        except SystemExit as e:  # `load_suv` signale « aucune série PET » par SystemExit : ne pas tuer le serveur
            self.status, self.message = "error", load_error(e)
        except Exception as e:
            self.status, self.message = "error", load_error(e)
        else:
            self.set(suv, spacing, ctv, patient, folder, sul, origin and (float(origin[0][0]), origin[1], origin[2]))  # pool sans dossier : None
            if series or choices:
                self.cts = {"series": series, "origin": origin, "choices": choices, "uid": uid}
                self._ctcache[uid] = ctv
            if ctv is not None:
                threading.Thread(target=self._organs, args=(self.vol, uid), daemon=True).start()
        self.progress = None


def make_handler(state):
    cache, cache_lock = OrderedDict(), threading.Lock()  # images déjà rendues (coupes revues, coupes voisines préchargées)
    used, seen = [0], [state.gen]  # octets du cache (borne : CACHE_MB) ; génération de ses images

    def cached(key, make):
        with cache_lock:
            if seen[0] != state.gen:  # séance, organes ou séance B remplacés : les images d'avant ne serviront plus
                cache.clear()
                used[0], seen[0] = 0, state.gen
            if key in cache:
                cache.move_to_end(key)
                return cache[key]
        img = make()
        with cache_lock:
            if key in cache:  # même image rendue en parallèle par deux requêtes : on ne compte qu'une fois
                used[0] -= len(cache.pop(key))
            cache[key] = img
            used[0] += len(img)
            while used[0] > CACHE_MB * 2**20 and len(cache) > 1:
                used[0] -= len(cache.popitem(last=False)[1])
        return img

    ROUTES = {}  # {chemin: (fonction (self, q, vol), exige un volume ouvert)} : toutes les routes GET (table lue par do_GET)

    def route(path, vol=False):
        def deco(fn):
            ROUTES[path] = (fn, vol)
            return fn
        return deco

    class H(BaseHTTPRequestHandler):
        def _send(self, body, ct, code=200, extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ct)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.send_header("Cache-Control", "no-store")  # données patient : pas de cache navigateur
            try:
                self.end_headers()
                self.wfile.write(body)
            except ConnectionError:  # le navigateur a annulé la requête (page rechargée, vignette hors écran) : rien à signaler
                self.close_connection = True

        def _mip_source(self, q, spacing):
            """(image du MIP tourné, espacement à utiliser) ; (None, spacing) hors MIP ou à 0° ; (False, …) si pas encore calculée."""
            if q["view"] != "mip":
                return None, spacing
            frame = state.mip_frame(int(q["i"]))
            if frame is not None:
                k = round(state.vol[0].shape[2] / frame.shape[1])  # 2 si calculé sur une grille réduite (voir `_mips`)
                return frame, (spacing[0], spacing[1] * k, spacing[2] * k)
            return (None if _angle(int(q["i"])) == 0 else False), spacing

        @staticmethod
        def _off(q, key, lim=400):
            """Décalage manuel (dz, dy, dx) en voxels, passé sous la forme « z,y,x » ; ValueError si invalide (réponse 400)."""
            v = tuple(int(c) for c in q.get(key, "0,0,0").split(","))
            if len(v) != 3 or any(abs(c) > lim for c in v):
                raise ValueError("décalage invalide")
            return v

        def _json(self, obj, code=200):
            self._send(json.dumps(obj).encode(), "application/json", code)

        def send_error(self, code, message=None, explain=None):
            """Toute erreur HTTP en JSON (la page ne sait pas lire la page d'erreur HTML) : ce qui ne va pas, que faire."""
            self.close_connection = True
            self._json({"error": HTTP_ERRORS.get(code, BAD_REQUEST)}, code)

        def _allowed(self, mutating, strict=False):
            # Hôte local uniquement (anti DNS-rebinding) ; les actions qui changent l'état refusent les requêtes inter-sites.
            host = self.headers.get("Host", "")
            # Cf-Ray : requête relayée par Cloudflare, jamais locale même si le tunnel réécrit Host
            if host.rsplit(":", 1)[0] not in ("127.0.0.1", "localhost") or self.headers.get("Cf-Ray"):
                # Nom public (PETSCAN_HOSTS) : seulement si Cloudflare Access a authentifié la requête, donc refus tant qu'Access n'est pas en place.
                # shortcut: présence de l'en-tête, signature du jeton non vérifiée (il faudrait cryptography) ; à vérifier si le serveur devient joignable hors du tunnel
                if host.lower() not in HOSTS or not self.headers.get("Cf-Access-Jwt-Assertion"):
                    return False
            if not mutating:
                return True
            site = self.headers.get("Sec-Fetch-Site")
            if site:
                return site in ("same-origin", "none")
            # Navigateur sans Sec-Fetch-Site (anciens Safari et WebView) : Origin, sinon Referer, doit être cette adresse. Ni l'un ni
            # l'autre : client sans navigateur, ou GET d'un site qui masque son adresse ; refusé si strict (suppression, consentement à l'envoi vers l'IA).
            src = self.headers.get("Origin") or self.headers.get("Referer")
            return src.split("/")[2:3] == [host] if src else not strict

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if not self._allowed(u.path in MUTATING_GET, strict=u.path == "/data/delete" or (u.path == "/settings" and q.get("ia") == "1")):
                return self.send_error(403)
            self._gen, self._vue = state.gen, state.shown  # avant vol (voir State.set)
            vol = state.vol  # lu une seule fois : cohérent même si un chargement termine entre-temps
            if u.path == "/secu":  # état du verrou et du chiffrement (jamais de donnée)
                return self._json(store.status(self._token()))
            if u.path in DATA_ROUTES and not store.session_ok(self._token()):
                return self._locked(u.path)
            try:
                fn, needs_vol = ROUTES.get(u.path, (None, False))
                if fn is None:
                    return self.send_error(404)
                if needs_vol and vol is None:
                    return self._json({"error": NO_VOLUME}, 503)
                return fn(self, q, vol)
            except store.Locked:
                return self._locked(u.path)
            except (KeyError, ValueError):
                return self.send_error(400)
            except Exception:  # pas de trace (ni chemin) dans la console ni dans la page : une phrase lisible
                return self._json({"error": UNEXPECTED}, 500)

        # --- données enregistrées (dossier unique de store.py) : inventaire sans identité, aperçu, suppression ---
        @route("/data")
        def _get_data(self, q, vol):
            cf = calc_cache.files(state.known_folders())
            return self._json({**store.inventory(), "calc": {"on": calc_cache.enabled(), "fichiers": len(cf), "octets": sum(f["octets"] for f in cf)}})

        @route("/data/preview")
        def _get_data_preview(self, q, vol):
            if q["what"] == "calc":  # cache de calculs : dossiers des séances connues + store.DIR/cache
                return self._json(calc_cache.files(state.known_folders()))
            return self._json(store.preview(q["what"], q.get("key")))

        @route("/data/delete")
        def _get_data_delete(self, q, vol):
            if q.get("confirm") != "1":
                return self._json({"error": "Suppression non confirmée : relancez « Supprimer… » et confirmez."}, 400)
            if q["what"] in ("calc", "all"):
                n = calc_cache.clean(state.known_folders())  # « tout » : aussi le cache à côté des TEP des séances connues
                if q["what"] == "calc":
                    return self._json({"deleted": n})
            try:
                with followup._CARTE:  # jamais au milieu d'une mise à jour de carte (/ref/*), qui la réécrirait après coup
                    return self._json({"deleted": store.delete(q["what"], q.get("key"))})
            except OSError as e:
                if e.errno:  # erreur du système : son texte contient un chemin
                    raise
                return self._json({"error": f"Suppression incomplète : {e}. Fermez les programmes qui les utilisent, puis réessayez."}, 500)

        @route("/data/calc")  # vider puis recalculer (organes, ganglions, MIP) la séance affichée
        def _get_data_calc(self, q, vol):
            return self._json({"deleted": state.rebuild_calc()})

        def _work_post(self, path):
            """/work/save {page[, folder, name, vue]} : séances (dossiers, référence, A, B) et réglages de la page, dans le fichier choisi par la boîte
            native, les dossiers étant notés relativement à lui. /work/load {} : refait la liste des séances ; la page affiche
            ensuite A et B. La page n'envoie ni ne reçoit aucun chemin."""
            if not store.session_ok(self._token()):
                return self._locked()
            se = state.series
            norm = lambda f: os.path.normcase(os.path.abspath(f))
            saving = path == "/work/save"
            try:
                n = int(self.headers.get("Content-Length", 0))
                if not 0 < n <= 2_000_000:
                    raise ValueError("Travail trop volumineux : retirez des mesures, puis réessayez.")
                req = json.loads(self.rfile.read(n))
                with state._lock:
                    vue, vol, cmp = state.shown, state.vol, state.cmp
                if saving and req.get("vue") not in (None, vue):  # réglages et mesures pris sur une autre séance
                    return self._json({"error": VUE_PERIMEE}, 409)
                if saving and (vol is None or not vol[4]):
                    return self._json({"error": "Rien à enregistrer : affichez d'abord une séance lue depuis un dossier."}, 400)
                if not saving and state.status == "loading":
                    return self._json({"error": "Un chargement est déjà en cours : attendez la fin ou annulez-le."}, 409)
                if req.get("folder"):  # sans boîte de fichier native (mobile), ou demandé par le pilote : dossier donné
                    d = str(req["folder"])
                    if not os.path.isdir(d):
                        raise ValueError(NOT_FOLDER)
                    if saving:  # {folder, name[, replace]} : jamais d'écrasement sans accord
                        name = str(req.get("name") or "").strip()
                        if not name or name.startswith(".") or re.search(r'[\\/:*?"<>|]', name):
                            raise ValueError('Nom de travail non valide : évitez \\ / : * ? " < > | et le point initial.')
                        file = os.path.join(d, name + ".netscan")
                        if os.path.exists(file) and (BROWSE or not req.get("replace")):  # sur PC, seule la boîte native remplace un fichier
                            return self._json({"exists": True})
                    elif "file" not in req:  # {folder} : travaux du dossier, la page choisit
                        return self._json({"travaux": sorted(n for n in os.listdir(d) if n.endswith(".netscan") and os.path.isfile(os.path.join(d, n)))})
                    else:
                        file = os.path.join(d, os.path.basename(str(req["file"])))
                        if not file.endswith(".netscan") or not os.path.isfile(file):
                            raise ValueError("Fichier de travail introuvable.")
                else:
                    if not BROWSE:
                        raise ValueError("Pas de sélecteur de fichier sur cet appareil.")
                    file = browse("--save" if saving else "--load")
                    if not file:
                        return self._json({"cancelled": True})
                base = os.path.dirname(os.path.abspath(file))
                if saving:
                    folders = [s["folder"] for s in se.items if s["folder"]]
                    index = {norm(f): i for i, f in enumerate(folders)}

                    def at(f):  # position du dossier dans la liste, ajouté s'il n'y est pas
                        if norm(f) not in index:
                            index[norm(f)] = len(folders)
                            folders.append(f)
                        return index[norm(f)]
                    ref = se.get(se.ref_id) if se.ref_id else None
                    work = {"format": "netscan-travail", "recon": _pet_pref(), "a": at(vol[4]),
                            "b": at(cmp["folder"]) if cmp and cmp["folder"] else None,
                            "ref": at(ref["folder"]) if ref and ref["folder"] else None, "page": dict(req["page"])}
                    key = store.patient_key(vol[3])
                    m = store.load_map(key) if key else None
                    if m:  # suivi du patient : le pseudonyme (sel local) change d'un appareil à l'autre, le fichier le transporte
                        f = m.get("folder")
                        work["suivi"] = {**m, "folder": at(f) if f and os.path.isdir(f) else None}
                    if len(folders) > SERIES_MAX:  # il ne pourrait plus être rouvert
                        raise ValueError(f"Travail de plus de {SERIES_MAX} séances (la liste, la séance affichée, la séance B et la référence du suivi) : retirez-en de la liste, puis réessayez.")
                    try:
                        work["folders"] = [Path(os.path.relpath(f, base)).as_posix() for f in folders]
                    except ValueError:  # autre lecteur Windows : pas de chemin relatif possible
                        raise ValueError("Enregistrez le fichier sur le même disque que les séances : sinon aucun chemin relatif n'est possible.")
                    store.save_work(file, work)
                    out = {"name": Path(file).stem}
                    if not key and str(vol[3].get("Identifiant") or "").strip() and (store.DIR / "salt").exists():  # sel illisible
                        # champ à part de « error » : le fichier est bien écrit, la page l'affiche en avertissement
                        out["avertissement"] = f"Travail « {out['name']} » enregistré, mais sans le suivi des lésions : les données de suivi de cet appareil sont illisibles."
                    return self._json(out)
                w = store.load_work(file)
                if w["format"] != "netscan-travail":
                    raise ValueError("Ce fichier n'est pas un travail NETScan.")
                # fichier venu d'ailleurs : chemins relatifs seulement (un chemin réseau absolu ferait sortir Windows sur le réseau)
                if any(f.startswith(("/", "\\")) or ":" in f for f in w["folders"]):
                    raise ValueError("Fichier de travail refusé : il contient un chemin absolu.")
                folders = [os.path.normpath(os.path.join(base, f)) for f in w["folders"]]
                missing = sum(not os.path.isdir(f) for f in folders)
                if missing:  # avant de toucher à la liste en cours
                    return self._json({"error": f"{missing} dossier(s) DICOM introuvable(s) : gardez le fichier à la même place par rapport aux séances. Rien n'a été changé."}, 409)
                m = w.get("suivi")
                if m is not None:
                    if not _suivi_ok(m):
                        raise ValueError("Fichier de travail refusé : suivi des lésions non valide.")
                    m = {**m, "folder": None if m["folder"] is None else folders[m["folder"]]}
                pos = lambda i: type(i) is int and 0 <= i < len(folders)
                if (not pos(w["a"]) or not all(w[k] is None or pos(w[k]) for k in ("b", "ref")) or not isinstance(w["page"], dict)
                        or len(folders) > SERIES_MAX or len(set(folders)) < len(folders)):  # tout est contrôlé avant de vider la liste
                    raise ValueError(f"Fichier de travail refusé : liste des séances non valide ({SERIES_MAX} au plus, sans doublon). Rien n'a été changé.")
                if w["recon"] != _pet_pref():
                    store.set_config(pet_recon=w["recon"])  # mêmes SUV qu'à l'enregistrement
                se.reset()
                state.work_wait = True  # jusqu'au prochain `open` (la séance A du travail, ou un choix à la main)
                ids = [se.add(f) for f in folders]
                if w["ref"] is not None:
                    se.set_ref(ids[w["ref"]])
                state.work_map = m  # rangé par /work/suivi une fois A affichée (il faut l'identité du patient pour la clé locale)
                return self._json({"name": Path(file).stem, "a": ids[w["a"]], "b": None if w["b"] is None else ids[w["b"]], "page": w["page"],
                                   "suivi": m is not None})
            except store.Locked:
                return self._locked()
            except (json.JSONDecodeError, UnicodeDecodeError):
                return self._json({"error": "Fichier de travail illisible."}, 400)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except (KeyError, TypeError, IndexError, AttributeError):
                return self._json({"error": "Fichier de travail ou demande non valide."}, 400)
            except OSError:
                return self._json({"error": "Écriture ou lecture du fichier de travail impossible."}, 500)

        def _work_suivi(self, path):
            """/work/suivi {replace} : range le suivi du travail ouvert sous le pseudonyme local du patient affiché ; un suivi
            local différent n'est remplacé que sur demande ({conflict} sinon)."""
            if not store.session_ok(self._token()):
                return self._locked()
            try:
                n = int(self.headers.get("Content-Length", 0))
                req = json.loads(self.rfile.read(n)) if 0 < n <= 1000 else {}
                m, vol = state.work_map, state.vol
                if not m or not vol:
                    return self._json({"error": "Aucun suivi à reprendre."}, 400)
                key = store.patient_key(vol[3], create=True)
                if not key:
                    return self._json({"error": "Suivi du travail non repris : la séance n'a pas d'identifiant patient."}, 400)
                with followup._CARTE:  # lecture, comparaison et écriture d'un bloc, comme /ref/*
                    cur = store.load_map(key)
                    if cur and cur != m and not req.get("replace"):
                        return self._json({"conflict": True})
                    store.save_map(key, m)
                state.work_map = None
                return self._json({"ok": True})
            except store.Locked:
                return self._locked()
            except (ValueError, AttributeError, OSError):
                return self._json({"error": "Suivi du travail non enregistré."}, 500)

        @route("/data/export")  # carte de suivi pseudonymisée (store.export_map), à enregistrer par le navigateur
        def _get_data_export(self, q, vol):
            m = store.export_map(q["key"], q.get("dossier") == "1")
            if not m:
                return self._json({"error": NO_REF}, 404)
            return self._send(json.dumps(m, ensure_ascii=False, indent=1).encode(), "application/json",
                              extra={"Content-Disposition": 'attachment; filename="suivi-pseudonymise.json"'})

        @route("/settings")
        def _get_settings(self, q, vol):
            kw = {k: q[k] == "1" for k in ("calc_cache", "ia") if k in q}
            if kw:  # simple lecture (la page la fait à son chargement) : rien n'est écrit
                store.set_config(**kw)
            c = store.config()  # la clé du second avis IA n'est jamais renvoyée : seulement sa présence
            return self._json({"calc_cache": c["calc_cache"], "ia": c["ia"] is True, "cle_presente": bool(store.ia_key())})

        # --- Second avis par IA (avis_ia.py, importé à l'usage) : éteint par défaut ; rien ne part sans un clic confirmé ---
        @route("/ia/apercu", vol=True)  # ce qui partirait, exactement (chiffres, vignettes, consigne) : aucun envoi
        def _get_ia_apercu(self, q, vol):
            import avis_ia
            try:  # source=tableau : points du tableau des fixations, désignés par leurs pics seuls (aucune caractéristique n'est lue de la page)
                return self._json(avis_ia.apercu(state, vol, q.get("pics", "") if q.get("source") == "tableau" else None))
            except avis_ia.Erreur as e:
                return self._json({"error": str(e)}, e.code)

        @route("/ia/journal")  # envois faits : jour, hôte, modèle, tailles et chiffres envoyés (ni images ni clé)
        def _get_ia_journal(self, q, vol):
            return self._json(store.ia_log())

        def _ia_post(self, path):
            n = int(self.headers.get("Content-Length", 0))
            req = json.loads(self.rfile.read(n)) if 0 < n <= 10_000 else {}
            if path == "/ia/cle":  # clé en corps POST, jamais dans une URL ; écrite par store, jamais relue par la page
                try:
                    store.set_ia_key(req.get("cle"))
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
                return self._json({"cle_presente": True})
            import avis_ia
            state.cancel["ia"].clear()
            state.ia_run = True
            try:  # la page n'envoie que le jeton de l'aperçu confirmé : tout le reste vient de l'état du serveur
                return self._json(avis_ia.avis(state, state.vol, req.get("jeton"), state.cancel["ia"].is_set))
            except avis_ia.Erreur as e:
                return self._json({"error": str(e)}, e.code)
            finally:
                state.ia_run = False

        @route("/refs")  # références mémorisées et celle du patient courant (pseudonymes, jamais l'identité)
        def _get_refs(self, q, vol):
            cur = store.patient_key(vol[3]) if vol else None
            refs = [{"key": k, "ref_date": m["ref_date"], "n": len(m["lesions"]), "dates": sorted(m["dates"], key=store.date_key)}
                    for k, m in store.maps() if _carte_ok(m)]  # une carte abîmée ne prive pas les autres patients de leur suivi
            return self._json({"current": cur if any(r["key"] == cur for r in refs) else None, "refs": refs})

        @route("/bilan")  # propositions de l'appli contre décisions du lecteur, sur toutes les cartes : comptes bruts (relevance.bilan)
        def _get_bilan(self, q, vol):
            return self._json(relevance.bilan([(k[:8], m) for k, m in store.maps() if _carte_ok(m)]))

        @route("/methods")  # registre des méthodes d'analyse (methods.py) : la page n'en connaît aucune
        def _get_methods(self, q, vol):
            return self._json(methods.catalog())

        @route("/avis")  # avis de statut de la méthode choisie, sur les lésions suivies
        def _get_avis(self, q, vol):
            try:
                return self._json(followup._avis(state, vol, q["key"], q.get("methode"), q.get("anonyme") == "1"))
            except (KeyError, ValueError):
                raise
            except Exception as e:
                return self._json({"error": "Avis impossible à calculer pour cette référence : réappliquez le suivi, puis réessayez."})

        # --- vignettes par lésion (grille JSON, puis une image par lésion et par date) ---
        @route("/thumbs")
        def _get_thumbs(self, q, vol):
            # pos : centre de chaque vignette (voxel de la séance de cette date) ; srs : séance de la liste à cette date
            # (affichable) : un clic sur la vignette y amène les trois coupes
            g = followup._thumb_grid(state, vol, q["key"])
            if not g:
                return self._json({"error": NO_REF})
            pos = {}
            for (d, i), c in g["crops"].items():
                pos.setdefault(d, {})[i] = c["pos"]
            srs = {}
            for s in state.series.ready():
                if s["folder"] and s["date"]:
                    srs.setdefault(s["date"], s["id"])
            return self._json({**{k: v for k, v in g.items() if k != "crops"}, "pos": pos, "srs": srs})

        @route("/thumb")
        def _get_thumb(self, q, vol):
            g = followup._thumb_grid(state, vol, q["key"])
            crop = g and g["crops"].get((q["date"], q["lesion"]))
            if not crop or q.get("view", "axial") not in ("axial", "coronal", "sagittal") or q.get("cmap", "hot") not in CMAPS:
                return self._json({"error": "Vignette indisponible : appliquez le suivi à cette séance pour la créer."}, 404)
            try:  # fenêtre SUV de l'image affichée (curseur de la page) ; à défaut, la fenêtre commune des vignettes
                vm = min(max(float(q["vmax"]), 0.5), 100.0) if "vmax" in q else g["vmaxes"].get(q["lesion"], g["vmax"])
            except ValueError:
                vm = g["vmax"]
            return self._send(thumb_png(crop, q.get("view", "axial"), vm, q.get("cmap", "hot")), "image/png")

        @route("/pointthumb", vol=True)  # vignette (±THUMB_MM) de la séance affichée centrée sur le voxel c = z,y,x : infobulle « = L2 ? »
        def _get_pointthumb(self, q, vol):
            suv, sp, ctv = vol[0], vol[1], vol[2]
            view, cmap = q.get("view", "axial"), q.get("cmap", "hot")
            if view not in ("axial", "coronal", "sagittal") or cmap not in CMAPS:
                return self._json({"error": "vue ou palette inconnue"}, 400)
            c = tuple(min(max(v, 0), n - 1) for v, n in zip(self._off(q, "c", 100_000), suv.shape))
            try:
                vm = min(max(float(q.get("vmax") or 10), 0.5), 100.0)
            except ValueError:
                vm = 10.0
            return self._send(thumb_png(thumb_crop(suv, ctv, sp, c, suv[c]), view, vm, cmap), "image/png")

        @route("/ref")
        def _get_ref(self, q, vol):
            m = store.load_map(q["key"])
            if not m:
                return self._json({"error": NO_REF})
            # le chemin du dossier de référence n'est montré que par son dernier segment
            return self._json({**{k: v for k, v in m.items() if k != "folder"}, "folder_name": Path(m.get("folder") or "").name,
                               "dates_sorted": sorted(m["dates"], key=store.date_key)})

        # fichiers du front : liste fermée (aucun chemin venu de la requête), relus à chaque requête (pas de redémarrage)
        for path, name in FRONT_ROUTES.items():
            route(path)(lambda self, q, vol, name=name: self._send(_page(name).read_bytes(), FRONT_TYPES[name.rsplit(".", 1)[1]]))

        @route("/dragon.stl")  # modèle facultatif déposé par l'utilisateur dans le dossier de données (jamais livré)
        def _get_dragon_stl(self, q, vol):
            model = store.DIR / "dragon.stl"
            if not model.is_file():
                return self._json({"error": "pas de modèle"}, 404)
            return self._send(model.read_bytes(), "application/octet-stream")

        @route("/avatar/data", vol=True)
        def _get_avatar_data(self, q, vol):
            return self._send(avatar_data(state, vol), "application/octet-stream")

        @route("/avatar/shapes", vol=True)
        def _get_avatar_shapes(self, q, vol):
            return self._send(avatar_shapes(state, vol, q), "application/octet-stream")

        @route("/status")
        def _get_status(self, q, vol):
            return self._json({"status": state.status, "message": state.message, "loaded": vol is not None, "progress": state.progress})

        @route("/cancel")  # annulation coopérative : chargement de A (ou du CT), de la séance B, ou suivi
        def _get_cancel(self, q, vol):
            what = q["what"]
            if what not in state.cancel:
                raise ValueError("annulation inconnue")
            running = {"load": state.status == "loading", "compare": state.cmp_status == "loading", "follow": state.ftask is not None,
                       "series": state.series.busy, "cache": bool(state.cjob and state.cjob["running"]), "ia": state.ia_run}[what]
            if running:
                state.cancel[what].set()
            return self._json({"cancelling": running})

        @route("/cache/status")  # fenêtre « Caches » : état par séance de la liste (dates seulement) et recréation en cours
        def _get_cache_status(self, q, vol):
            if q.get("job"):  # suivi pendant une recréation : sans reparcourir les dossiers
                return self._json({"job": state.cjob and dict(state.cjob, errors=list(state.cjob["errors"]))})
            return self._json(rebuild.status(state))

        def _post_cache(self, path):
            """POST /cache/rebuild ou /cache/delete {groups: [...], ids: [...] ou absent : toutes les séances de la liste}."""
            if not store.session_ok(self._token()):
                return self._locked()
            try:
                n = int(self.headers.get("Content-Length", 0))
                req = json.loads(self.rfile.read(n)) if 0 < n <= 10_000 else {}
                groups = [str(g) for g in req["groups"]]
                ids = None if req.get("ids") is None else [str(i) for i in req["ids"]]
                if not set(groups) <= set(calc_cache.GROUPS):
                    raise ValueError("groupe")
            except (KeyError, ValueError, TypeError, AttributeError):
                return self._json({"error": BAD_REQUEST}, 400)
            if path == "/cache/rebuild":
                err = rebuild.start(state, ids, groups)
                return self._json({"error": err}, 409) if err else self._json({"ok": True})
            if state.cjob and state.cjob["running"]:
                return self._json({"error": "Une recréation des caches est en cours : attendez sa fin ou annulez-la."}, 409)
            return self._json({"deleted": sum(calc_cache.delete(s["folder"], g) for s in rebuild.sessions(state, ids) for g in groups)})

        @route("/fstatus")  # étape et avancement du suivi en cours (progress None : durée inconnue)
        def _get_fstatus(self, q, vol):
            t = state.ftask
            return self._json({"running": t is not None, **(t or {"step": "", "progress": None})})

        # --- pool de N séances (series.py) : état (dont mémoire) ; ajout, retrait, A, B… en POST /srs/* ---
        @route("/srs/status")
        def _get_srs_status(self, q, vol):
            return self._json(state.series.status(q.get("names") == "1", vol[4] if vol else None))

        @route("/open")
        def _get_open(self, q, vol):
            folder = q["folder"]
            if not Path(folder).is_dir():
                return self._json({"error": NOT_FOLDER}, 400)
            return self._json({"started": state.open(folder)})

        @route("/subdirs")
        def _get_subdirs(self, q, vol):
            r = subdirs(q.get("folder", ""))
            return self._json(r, 400 if "error" in r else 200)

        @route("/browse")
        def _get_browse(self, q, vol):
            return self._json({"folder": browse() if BROWSE else None})

        @route("/petseries", vol=True)  # reconstructions TEP du dossier affiché ; ?recon=… en fait la préférence et rouvre
        def _get_petseries(self, q, vol):
            folder = vol[4]
            series = petscan._scan(folder, "PT") if folder and Path(folder).is_dir() else {}
            choices = [{"recon": petscan.recon_of(hs), "desc": str(hs[0][1].get("SeriesDescription", "") or petscan.recon_of(hs))}
                       for hs in petscan.pet_candidates(series)] if series else []
            if "recon" not in q:
                return self._json({"choices": choices, "current": vol[3].get("Reconstruction", "")})
            if not q["recon"] or q["recon"] not in [c["recon"] for c in choices]:
                return self._json({"error": "Reconstruction TEP introuvable dans ce dossier."}, 400)
            if state.status == "loading":
                return self._json({"started": False})
            store.set_config(pet_recon=q["recon"])
            state.series.reload()  # les séances de la liste ont été lues avec l'ancienne préférence : relues, pas retirées
            return self._json({"started": state.open(folder, root=True)})  # dossier affiché : déjà celui de la séance

        @route("/ctseries")
        def _get_ctseries(self, q, vol):
            started = state.open_ct(q["uid"])
            return self._json({"error": "Série CT introuvable dans ce dossier : choisissez une autre couche CT."}, 400) if started is None else self._json({"started": started})

        @route("/compare")  # charge une 2e séance du même patient et la recale sur la séance courante
        def _get_compare(self, q, vol):
            folder = q["folder"]
            if not Path(folder).is_dir():
                return self._json({"error": NOT_FOLDER}, 400)
            return self._json({"started": state.open_compare(folder)})

        @route("/cstatus")
        def _get_cstatus(self, q, vol):
            c, pa = state.cmp, (vol[3] if vol else {})
            return self._json({"status": state.cmp_status, "message": state.cmp_message, "ready": c is not None, "progress": state.cmp_progress,
                               "date_a": pa.get("Date de l'examen"), "date_b": c["patient"].get("Date de l'examen") if c else None,
                               "weight_a": pa.get("Poids"), "weight_b": c["patient"].get("Poids") if c else None,
                               "shift_mm": [round(s * v, 1) for s, v in zip(c["shift"], vol[1])] if c and vol else None,
                               "score": c["score"] if c else None, "warning": c.get("warning") if c else None})

        @route("/mips")  # avancement du calcul du MIP rotatif (l'angle 0 est toujours disponible)
        def _get_mips(self, q, vol):
            return self._json({"ready": 0 if state.mips is None else len(state.mips) + 1, "total": len(ANGLES)})

        @route("/bar")
        def _get_bar(self, q, vol):
            if q.get("cmap") not in CMAPS:
                return self.send_error(404)
            return self._send(bar(q["cmap"]), "image/png")

        @route("/info")
        def _get_info(self, q, vol):
            common = {"vue": self._vue, "pilote": state.pilote["n"], "browse": BROWSE, "dossier": os.environ.get("PETSCAN_FOLDER", ""),  # dossier proposé quand il n'y a pas de sélecteur natif (Docker : /data)
                       "stale": stale(), "dev": DEV, "calc_cache": calc_cache.enabled(),
                      "calc_cache_forced_off": calc_cache.FORCED_OFF}
            if vol is None:
                return self._json({"loaded": False, **common})
            suv, spacing, ctv, patient, folder = vol
            return self._json({"loaded": True, "shape": suv.shape, "spacing": spacing, "suv_max": float(suv.max()),
                               "ct": ctv is not None, "folder": folder, "ct_series": (state.cts or {}).get("choices", []),
                               "ct_uid": (state.cts or {}).get("uid"), **common})

        @route("/autoalign", vol=True)
        def _get_autoalign(self, q, vol):
            suv, spacing, ctv, patient, folder = vol
            # Aligne B sur A à partir des décalages manuels actuels : renvoie le nouveau décalage de B (convention du serveur)
            # et le résidu e. scope=local : zone de ±70 mm autour des coupes affichées (c = z,y,x), au voxel près ;
            # scope=global : volume entier, au pas de 3 voxels.
            cb = state.cmp
            if cb is None or ctv is None or cb["ctv"] is None:
                return self._json({"error": "Alignement automatique impossible : il faut le CT des deux séances. Alignez à la main avec les curseurs."})
            da, db = self._off(q, "oa"), self._off(q, "ob")
            if q.get("scope") == "local":
                c = tuple(min(max(v, 0), n - 1) for v, n in zip(self._off(q, "c", 100_000), suv.shape))  # indices de coupes, ramenés dans le volume
                e, score = refine_shift(ctv, cb["ctv"], da, db, c, tuple(max(8, round(70 / s)) for s in spacing), step=1, margin=14)
            else:
                e, score = refine_shift(ctv, cb["ctv"], da, db, step=3, margin=10)
            return self._json({"ob": [d + x for d, x in zip(db, e)], "e": list(e), "score": score})

        @route("/patient", vol=True)
        def _get_patient(self, q, vol):
            suv, spacing, ctv, patient, folder = vol
            return self._json(patient)

        @route("/srs/evo", vol=True)  # évolution d'un point de la séance affichée (c = z,y,x) dans les séances de la liste
        def _get_srs_evo(self, q, vol):
            view = q.get("view", "axial")
            if q.get("cmap", "hot") not in CMAPS or view not in ("axial", "coronal", "sagittal"):
                return self.send_error(400)
            return self._json(followup._evo(state, vol, self._off(q, "c", 100_000), q.get("cmap", "hot"), float(q.get("vmax") or 0), view))

        @route("/follow", vol=True)
        def _get_follow(self, q, vol):
            suv, spacing, ctv, patient, folder = vol
            with state._lock:  # un seul suivi à la fois (double clic, deux onglets)
                if state.ftask is not None:
                    return self._json({"error": "Un suivi est déjà en cours : attendez la fin ou annulez-le."}, 409)
                state.ftask = {"step": "Préparation du suivi…", "progress": None}
                state.cancel["follow"].clear()
            try:
                return self._json(followup._follow(state, vol, q["key"], float(q["thr"]) if q.get("thr") else None, float(q.get("vmin", 0.1)), q))
            except Cancelled:
                return self._json({"error": "Suivi annulé : les résultats précédents restent affichés.", "cancelled": True})
            except (KeyError, ValueError):
                raise
            except Exception as e:  # pas de trace (ni chemin) dans la console : un message pour la page
                return self._json({"error": "Suivi impossible sur cette séance : vérifiez que la référence est la bonne pour ce patient, puis réessayez."})
            finally:
                state.ftask = None

        @staticmethod
        def _seuil(q, vol, org):
            """Seuil de détection en SUV ; « percist » : celui de la référence hépatique (SUL) ramené en SUV, None sans elle."""
            if q["thr"] != "percist":
                return float(q["thr"])
            ref = org is not None and state.liver_ref(vol[0], org[0], vol[1])
            return ref["seuil_suv"] if ref else None

        # --- pilotage par un LLM (pilote.py) : séance affichée et dernière action, que la page ouverte suit ; jamais d'identité ---
        @route("/pilote")
        def _get_pilote(self, q, vol):
            return self._json({**state.pilote, "vue": self._vue, "date": vol[3].get("Date de l'examen") if vol else None,
                               "chargement": state.status == "loading"})

        @route("/pilote/fixations", vol=True)
        def _get_pilote_fixations(self, q, vol):
            thr = self._seuil(q, vol, state.organs)
            if thr is None:
                return self._json({"error": NO_PERCIST})
            if not (math.isfinite(thr) and thr > 0):
                raise ValueError("seuil")
            return self._json({"seuil_suv": thr, "unit": state.sul["unit"], **followup._pilote_fixations(state, vol, thr, q)})

        @route("/pilote/cr")
        def _get_pilote_cr(self, q, vol):
            """Compte rendu de la séance `id`, lu par un LLM (pilote.py, ou la page en mode #llm) : identité masquée ; du fichier joint, sa présence seulement."""
            s = state.series.get(q.get("id", ""))
            if s is None or not store._DATE.fullmatch(s["date"] or ""):
                return self._json({"error": "Séance introuvable ou sans date d'examen."})
            pat = self._patient_de(s)
            key = store.patient_key(pat)  # sans identité connue : pas de clé, donc aucun texte rendu sans masquage
            texte = store.load_cr(key).get(s["date"], "") if key else ""
            return self._json({"date": s["date"], "texte": sans_identite(texte, pat), "fichier_joint": bool(key and store.load_cr_file(key, s["date"]))})

        def _pilote_post(self, path):
            """POST /pilote {action[, vue, point]} : annonce à la page ouverte une action faite par le LLM (vocabulaire fermé)."""
            try:
                n = int(self.headers.get("Content-Length", 0))
                req = json.loads(self.rfile.read(n)) if 0 < n <= 1000 else {}
                a, p = req["action"], req.get("point")
                if a not in PILOTE_ACTIONS or (a == "aller") != (p is not None):
                    raise ValueError("action")
                with state._lock:  # séance et point d'un bloc
                    if p is not None and (state.vol is None or req.get("vue") != state.shown):
                        return self._json({"error": VUE_PERIMEE}, 409)
                    if p is not None and not (isinstance(p, list) and len(p) == 3 and all(type(c) is int and 0 <= c < s for c, s in zip(p, state.vol[0].shape))):
                        raise ValueError("point")
                    rang = max(time.time_ns() // 10**6, state.pilote["n"] + 1)
                    state.pilote = {**state.pilote, "n": rang, "action": a, **({PILOTE_ACTIONS[a]: rang} if PILOTE_ACTIONS[a] else {}),
                                    **({"point": p, "vue_point": state.shown} if p else {})}
                return self._json({"ok": True})
            except (KeyError, ValueError, TypeError, AttributeError):
                return self._json({"error": BAD_REQUEST}, 400)

        @route("/lesions", vol=True)
        def _get_lesions(self, q, vol):
            suv, spacing, ctv, patient, folder = vol
            org = state.organs  # organes pas encore calculés : pas de champs « organe » ni « physio », l'interface relance /lesions
            thr = self._seuil(q, vol, org)
            if thr is None:
                return self._json({"error": NO_PERCIST})
            q["carte"] = store.session_ok(self._token(), touch=False)  # route ouverte : données verrouillées, la carte du patient n'est pas lue
            les = followup._lesions(state, vol, thr, q)
            state.les_last = (suv, thr, les)  # tableau affiché, repris tel quel par le PDF (« toutes les lésions »)
            rel =tuple(b - a for a, b in zip(self._off(q, "oa"), self._off(q, "ob")))  # B relativement à A
            cmp = state.cmp
            if cmp:  # colonnes de la séance B sur des copies : `les_last` (PDF) garde le tableau seul
                les = _add_b([dict(l) for l in les], cmp["suv"], spacing, rel=rel, native=cmp.get("native"))
            return self._json(followup._ia_lignes(state, org, suv, thr, les))  # second avis IA déjà reçu sur ce tableau : champ « ia » en plus, rien d'autre

        @route("/exclzone", vol=True)  # découpes à dessiner sur les vues : bord (mm) et indice z du bas de la tête
        def _get_exclzone(self, q, vol):
            org = state.organs
            hz = followup._why(state, vol, org[0] if org is not None else None, q).head_z
            return self._json({"edge": float(q.get("edge", 5)), "head_z": hz})

        @route("/percist", vol=True)  # unité (SUL ou repli SUV) et référence hépatique ; les lésions restent dans /lesions
        def _get_percist(self, q, vol):
            suv, spacing, ctv, patient, folder = vol
            org, si = state.organs, state.sul
            ref, msg = None, ("Référence foie indisponible : pas de CT dans cette séance ; utilisez le seuil manuel." if ctv is None
                              else "Référence foie indisponible : segmentation des organes impossible sur cette séance ; utilisez le seuil manuel." if state.org_status(vol, org) == "unavailable"
                              else "Référence foie : segmentation des organes en cours…" if org is None else "")
            if org is not None:
                try:
                    ref = state.liver_ref(suv, org[0], spacing)
                except Exception as e:
                    return self._json({"error": "Référence foie impossible à calculer : utilisez le seuil manuel."})
                msg = ref["msg"] if ref else "Référence foie indisponible : foie introuvable ou trop petit ; utilisez le seuil manuel."
            pool = blood_pool_reference(suv, org[0], spacing, si["factor"]) if org is not None else None
            return self._json({**si, "ref": ref, "ref_msg": msg, "pool": pool, "computing": state.org_status(vol, org) == "computing"})

        @route("/img", vol=True)
        def _get_img(self, q, vol):
            suv, spacing, ctv, patient, folder = vol
            cmap, mode = q.get("cmap", "jet"), q.get("mode", "pet")
            z = float(q.get("z", 1))
            if cmap not in CMAPS or mode not in ("pet", "fusion", "ct") or not 1 <= z <= 32:
                return self.send_error(400)
            vmax, alpha, x0, y0, split = nums = [float(v) for v in (q["vmax"], q.get("alpha", 0.6), q.get("x0", 0), q.get("y0", 0), q.get("split", 0.5))]
            if not all(map(math.isfinite, nums)):  # un NaN passerait les bornes ci-dessous et rendrait la clé du cache introuvable
                return self.send_error(400)
            vmax, alpha, split = min(max(vmax, 0.5), 100.0), min(max(alpha, 0), 1), round(min(max(split, 0), 1), 3)
            w = 1 / z
            box = tuple(min(max(v, 0), 1 - w) for v in (x0, y0)) + (w,)
            org, cmpd, cmpmode = state.organs, state.cmp, q.get("cmp", "a")
            if cmpmode not in ("a", "b", "swipe", "diff"):
                return self.send_error(400)
            if cmpd is None:
                cmpmode = "a"
            if cmpmode != "a" and q["view"] == "mip":
                frame, sp = None, spacing  # le MIP tourné n'existe que pour la séance A : en comparaison, MIP de face
            else:
                frame, sp = self._mip_source(q, spacing)
            if frame is False:
                return self._json({"error": "MIP en cours de calcul : réessayez dans quelques secondes."}, 503)
            b = (cmpd["suv"], cmpd["ctv"]) if cmpd else None
            labels, names = totalseg.shown(org)[:2] if q.get("organs") == "1" and org else (None, ORGANS)
            i = (_angle(int(q["i"])) if cmpmode == "a" else 0) if q["view"] == "mip" else int(q["i"])
            oa, ob = self._off(q, "oa"), self._off(q, "ob")  # décalages manuels de A et de B
            fmt = "jpg" if q.get("fmt") == "jpg" else "png"  # jpg : défilement ; png : image au repos (sans perte)
            key = (q["view"], i, vmax, cmap, mode, alpha, box, self._gen, id(suv), id(ctv),
                   id(labels), cmpmode, split if cmpmode == "swipe" else 0, id(b[0]) if b else 0, oa, ob, fmt)
            return self._send(cached(key, lambda: render_study(
                (suv, ctv), b, cmpmode, split, q["view"], int(q["i"]), vmax, cmap, sp, mode,
                alpha, box, labels, frame, oa, ob, fmt, names)),
                "image/jpeg" if fmt == "jpg" else "image/png")

        @route("/organs", vol=True)
        def _get_organs(self, q, vol):
            suv, spacing, ctv, patient, folder = vol
            org = state.organs
            status = state.org_status(vol, org)
            nodes = "computing" if status == "ready" and state.nodes_of(vol, org[0], compute=False) is None else status
            method, pref, job = "totalseg" if org and len(org) > 2 else "regles", _org_pref(), state.job
            # le calcul d'une autre séance est annoncé si celle-ci l'attend (même représentation à appliquer ensuite)
            if job and job["folder"] != folder and not (job["running"] and method != pref == job["method"]):
                job = None
            return self._json({"status": status, "message": ORG_FAILED if status == "unavailable" and ctv is not None else "", "nodes": nodes,
                               "method": method, "pref": pref, "totalseg": totalseg.python() is not None,
                               "job": job and {k: job.get(k, "") for k in ("method", "running", "error", "device")},
                               "organes": [dict(id=k, **v) for k, v in (org[1] if org else {}).items()]})

        @route("/organs/guide")
        def _get_organs_guide(self, q, vol):
            return self._json({"available": totalseg.python() is not None, "steps": totalseg.guide()})

        @route("/nodes", vol=True)  # ganglions candidats : détection approximative (règles CT + TEP), à vérifier sur les images
        def _get_nodes(self, q, vol):
            suv, spacing, ctv, patient, folder = vol
            org = state.organs
            if ctv is None or org is None:
                status = state.org_status(vol, None)
                return self._json({"status": status, "nodes": [], **({"error": ORG_FAILED} if status == "unavailable" and ctv is not None else {})})
            try:
                return self._json({"status": "ready", "nodes": state.nodes_of(vol, org[0])})
            except Exception as e:
                return self._json({"error": "Détection des ganglions impossible sur cette séance : le reste de l'analyse reste disponible."})

        @route("/organ_at", vol=True)
        def _get_organ_at(self, q, vol):
            org = state.organs
            if not org:
                return self._json({})
            seg, names, _ = totalseg.shown(org)
            lab = _slice_off(seg, q["view"], int(q["i"]), self._off(q, "oa"))  # les organes suivent la séance A
            oid = int(lab[min(lab.shape[0] - 1, max(0, int(float(q["fy"]) * lab.shape[0]))),
                          min(lab.shape[1] - 1, max(0, int(float(q["fx"]) * lab.shape[1])))])
            return self._json({"nom": names[oid][0]} if oid in names else {})

        @route("/measure", vol=True)
        def _get_measure(self, q, vol):
            suv, spacing, ctv, patient, folder = vol
            cmpd = state.cmp if q.get("cmp") == "b" else None  # mesure sur la séance B (déjà recalée) ou sur A
            suv_m, ctv_m = (cmpd["suv"], cmpd["ctv"]) if cmpd else (suv, ctv)
            frame, sp = (None, spacing) if (cmpd and q["view"] == "mip") else self._mip_source(q, spacing)
            if frame is False:
                return self._json({"error": "MIP en cours de calcul : réessayez dans quelques secondes."})
            return self._json(measure(suv_m, sp, q["view"], int(q["i"]), float(q["fx"]), float(q["fy"]),
                                      float(q.get("pct", 50)), ctv_m, q.get("source", "pet"), float(q.get("tol", 50)), frame,
                                      self._off(q, "ob" if cmpd else "oa")))

        def _patient_de(self, s):
            vol = state.vol  # même patient que la séance affichée : identité déjà en mémoire, sinon relue dans les en-têtes
            return vol[3] if vol and s["pid"] and _pid(vol[3]) == s["pid"] else read_patient_info(s["folder"]) if s["folder"] else {}

        def _srs_cr(self, path):
            """/srs/cr {id} : compte rendu du radiologue de cette séance ({texte, fichier : nom du fichier joint ou null}) ;
            {id, texte} l'enregistre (vide : le supprime) ; {id, fichier: {nom, data (base64)}} joint un fichier, null le retire ;
            {id, ouvrir: true} rend le fichier joint."""
            try:
                n = int(self.headers.get("Content-Length", 0))
                if n > CR_MAX * 4 // 3 + 400_000:
                    return self._json({"error": "Compte rendu ou fichier joint trop volumineux (20 Mo au plus) : réduisez-le, puis réessayez."}, 413)
                req = json.loads(self.rfile.read(n))
                s, texte = state.series.get(str(req["id"])), req.get("texte")
                if texte is not None:
                    texte = texte.strip()
                joint = req.get("fichier")
                if joint is not None:
                    nom = re.sub(r"[\x00-\x1f]", "", re.split(r"[\\/]", joint["nom"])[-1])[-150:]
                    if Path(nom).suffix.lower() not in CR_TYPES:
                        return self._json({"error": "Type de fichier refusé : joignez un PDF, une image JPEG ou PNG, ou un document Word (.docx)."}, 400)
                    if not base64.b64decode(joint["data"], validate=True):
                        return self._json({"error": "Fichier joint vide : choisissez-en un autre."}, 400)
                    joint = {"nom": nom, "data": joint["data"]}
            except (KeyError, ValueError, TypeError, AttributeError):
                return self._json({"error": BAD_REQUEST}, 400)
            if s is None or not store._DATE.fullmatch(s["date"] or ""):
                return self._json({"error": "Séance introuvable ou sans date d'examen : attendez la fin de sa lecture, puis réessayez."}, 404)
            pat = self._patient_de(s)
            if not str(pat.get("Identifiant") or "").strip():
                return self._json({"error": "Identifiant du patient absent des fichiers DICOM : compte rendu impossible à enregistrer pour cette séance."}, 400)
            key = store.patient_key(pat, create=bool(texte or joint))
            if key and "fichier" in req:
                store.save_cr_file(key, s["date"], joint)
            if key and texte is not None:
                store.save_cr(key, s["date"], texte)
            f = store.load_cr_file(key, s["date"]) if key else None
            if req.get("ouvrir"):
                if not f:
                    return self._json({"error": "Aucun fichier joint à cette séance."}, 404)
                return self._send(base64.b64decode(f["data"]), CR_TYPES[Path(f["nom"]).suffix.lower()], extra={"Content-Disposition": "attachment"})
            return self._json({"ok": True, "texte": store.load_cr(key).get(s["date"], "") if key else "", "fichier": f and f["nom"]})

        # --- pool de N séances (series.py) ---
        def _srs_post(self, path):
            """POST /srs/add {folder}, /srs/remove {id}, /srs/reset, /srs/ref {id ou null : automatique}, /srs/retry {id},
            /srs/show {id} (la séance devient A, la séance affichée), /srs/compare {id} (la séance devient B, recalée sur A).
            A et B viennent du volume complet gardé par le pool s'il l'est encore, sinon de leur dossier."""
            se, gone = state.series, "Séance introuvable dans la liste : rouvrez la liste des séances (icône dossier), puis réessayez."
            try:
                n = int(self.headers.get("Content-Length", 0))
                req = json.loads(self.rfile.read(n)) if 0 < n <= 10_000 else {}
                if not isinstance(req, dict):
                    raise ValueError("corps")
                sid = None if req.get("id") is None else str(req["id"])
                if path == "/srs/add":
                    folder = str(req["folder"]).strip()
                    if not folder or not Path(folder).is_dir():
                        return self._json({"error": NOT_FOLDER}, 400)
                    try:
                        # root : examen coché dans la liste de /subdirs, déjà un dossier de séance ; session_root y relirait les en-têtes de
                        # tout le dossier parent, une fois par séance ajoutée (minutes sur une carte SD de téléphone)
                        return self._json({"id": se.add(folder if req.get("root") is True else session_root(folder))})
                    except ValueError as e:  # liste pleine, dossier déjà présent : phrase pour la page
                        return self._json({"error": str(e)}, 409)
                if path == "/srs/reset":
                    se.reset()
                    return self._json({"ok": True})
                if path in ("/srs/show", "/srs/compare"):
                    s = se.get(sid)
                    full = s and s.get("full")  # lu une fois : le pool peut le lâcher entre-temps
                    if s is None or s["status"] != "ready" or not (s["folder"] or full) or (path == "/srs/show" and not s["folder"]):
                        return self._json({"error": gone if s is None else "Séance pas encore prête ou sans dossier connu : attendez la fin de sa lecture ou ajoutez son dossier."}, 404)
                    if path == "/srs/show":
                        return self._json({"started": state.open(s["folder"], full, root=True)})
                    if state.vol is None:
                        return self._json({"error": NO_VOLUME}, 400)
                    return self._json({"started": state.open_compare(s["folder"], full)})
                if path == "/srs/clean":  # cache disque de CETTE séance (le dossier vient de la liste, jamais de la page)
                    s = se.get(sid)
                    if s is None or not s["folder"]:
                        return self._json({"error": gone}, 404)
                    return self._json({"ok": True, "deleted": calc_cache.clean_folder(s["folder"])})
                if path in ("/srs/ref", "/srs/remove", "/srs/retry"):
                    ok = {"/srs/ref": se.set_ref, "/srs/remove": se.remove, "/srs/retry": se.retry}[path](sid)
                else:
                    return self._json({"error": HTTP_ERRORS[404]}, 404)
                return self._json({"ok": True}) if ok else self._json({"error": gone}, 404)
            except (KeyError, ValueError, TypeError):
                return self._json({"error": BAD_REQUEST}, 400)
            except Exception:  # pas de trace (ni chemin) dans la console : un message pour la page
                return self._json({"error": "Opération impossible sur la liste des séances : réessayez ; si l'erreur persiste, relancez NETScan."}, 500)

        def do_POST(self):
            if not self._allowed(True):
                return self.send_error(403)
            path = urlparse(self.path).path
            fn = POSTS.get(path)
            if fn is None:
                return self.send_error(404)
            if path in DATA_ROUTES and not store.session_ok(self._token()):
                return self._locked()
            try:
                return fn(self, path)
            except store.Locked:
                return self._locked()
            except Exception:  # comme do_GET : ni trace ni chemin dans la console, une phrase pour la page
                return self._json({"error": UNEXPECTED}, 500)

        def _post_restart(self, path):  # build interne seulement : le serveur se relance, la page se recharge quand il répond de nouveau
            if not DEV:
                return self.send_error(404)
            self._json({"ok": True})
            threading.Timer(0.5, _restart).start()

        def _post_organs(self, path):  # choix de la représentation des organes (enregistré) ; la méthode est le seul paramètre
            if not store.session_ok(self._token()):
                return self._locked()
            method = parse_qs(urlparse(self.path).query).get("method", [""])[0]
            if method not in ("regles", "totalseg"):
                return self._json({"error": BAD_REQUEST}, 400)
            if method == "totalseg" and totalseg.python() is None and not state.ts_cached():
                return self._json({"error": "TotalSegmentator n'est pas installé.", "guide": True}, 409)
            if not state.org_failed or state.org_failed is not state.vol:  # nouvel essai après un échec : pas un choix pour toutes les séances
                store.set_config(org_method=method)
            org, err = state.organs, None
            if org is None or method != calc_cache.method_of(org):
                err = state.recompute_organs(method)
            elif state.job and not state.job["running"]:
                state.job = None  # déjà affichée : l'erreur d'un essai précédent ne vaut plus
            return self._json({"error": err}, 409) if err else self._json({"ok": True})

        def _post_followup(self, path):  # ne demande pas de volume chargé : la carte et l'avis suffisent ; protégé par le verrou comme /avis
            if not store.session_ok(self._token()):
                return self._locked()
            try:
                n = int(self.headers.get("Content-Length", 0))
                if not 0 < n <= 10_000:
                    return self._json({"error": BAD_REQUEST}, 400)
                pdf, err = followup._followup_pdf(state, json.loads(self.rfile.read(n)), state.vol)
            except (KeyError, ValueError, TypeError, AttributeError):
                return self._json({"error": BAD_REQUEST}, 400)
            except Exception as e:  # pas de trace (ni chemin) dans la console : un message pour la page
                return self._json({"error": "Rapport impossible à construire : réappliquez le suivi, puis réessayez."}, 500)
            if err:
                return self._json({"error": err}, 404)
            return self._send(pdf, "application/pdf", extra={"Content-Disposition": 'attachment; filename="suivi.pdf"'})

        def _post_vol(self, path):  # /export.pdf et /ref/* : demandent un volume chargé (et le verrou, sauf la page des coupes seule)
            if path.startswith("/ref/") and not store.session_ok(self._token()):
                return self._locked()
            with state._lock:
                vue, vol = state.shown, state.vol
            if vol is None:
                return self._json({"error": NO_VOLUME}, 503)
            suv, spacing, ctv, patient, folder = vol
            try:
                n = int(self.headers.get("Content-Length", 0))
                if not 0 < n <= 2_000_000:
                    return self._json({"error": "Requête trop volumineuse : retirez des mesures, puis réessayez."}, 413)
                req = json.loads(self.rfile.read(n))
                if req.get("vue") not in (None, vue):  # point, lésion ou mesures d'une autre séance que celle affichée maintenant
                    return self._json({"error": VUE_PERIMEE}, 409)
                if path != "/export.pdf":
                    return self._json(followup._ref_post(state, path, req, vol))
            except store.Locked:
                return self._locked()
            except (KeyError, ValueError, TypeError, AttributeError, IndexError):
                return self._json({"error": BAD_REQUEST}, 400)
            except Exception:  # pas de trace (ni chemin) dans la console ; la page lit un message plutôt qu'une connexion coupée
                return self._json({"error": "Opération impossible sur cette séance : réessayez ; si l'erreur persiste, rechargez la séance."}, 500)
            try:
                st = req["state"]
                if st["cmap"] not in CMAPS or st["mode"] not in ("pet", "fusion", "ct"):
                    raise ValueError("réglage inconnu")
                org = state.organs
                labels, names = totalseg.shown(org)[:2] if st.get("organs") and org else (None, ORGANS)  # comme à l'écran
                cmpd = state.cmp  # comparaison de séances : le PDF reproduit l'affichage (A, B, curseur ou différence)
                cm = st.get("cmp") if cmpd and st.get("cmp") in ("a", "b", "swipe", "diff") else "a"
                split, b = float(st.get("split", 0.5)), ((cmpd["suv"], cmpd["ctv"]) if cmpd else None)
                oa, ob = (tuple(int(c) for c in st.get(k, (0, 0, 0))) for k in ("oa", "ob"))  # décalages manuels affichés
                opts = pdf_options(req)  # sections par séance demandées (None : page des coupes seule, comme avant)
                if opts and not store.session_ok(self._token()):  # elles lisent la carte de suivi du patient
                    return self._locked()
                anon = req.get("sans_identite", st.get("sans_identite", True))
                if not isinstance(anon, bool):
                    raise ValueError("sans_identite")
                pdf = build_pdf(lambda view, i, vmax, cmap, mode, alpha, box:
                                render_study((suv, ctv), b, cm, split, view, i, vmax, cmap, spacing, mode, alpha, box, labels,
                                             None, oa, ob, names=names),
                                suv.shape, {**st, "sans_identite": anon}, req.get("patient") or {},
                                opts and followup._pdf_sections(state, vol, *opts, tuple(y - x for x, y in zip(oa, ob)), st["cmap"]))
            except (KeyError, ValueError, TypeError, AttributeError, IndexError):
                return self._json({"error": BAD_REQUEST}, 400)
            except store.Locked:
                return self._locked()
            except Exception:  # pas de trace (ni chemin) dans la console : un message pour la page
                return self._json({"error": "Export PDF impossible à construire : réessayez ; si l'erreur persiste, rechargez la séance."}, 500)
            self._send(pdf, "application/pdf", extra={"Content-Disposition": 'attachment; filename="tep-ct.pdf"'})

        # --- Verrou et chiffrement du dossier de données (store.py) : phrase secrète en corps POST, jamais dans l'URL ni
        # journalisée ; jeton de session dans un cookie HttpOnly SameSite=Strict (en mémoire du navigateur, jamais dans l'URL) ---
        def _cookie(self):
            return f"netscan_{self.server.server_port}"  # un cookie par port : deux instances locales ne se marchent pas dessus

        def _token(self):
            c = SimpleCookie()
            try:
                c.load(self.headers.get("Cookie", ""))
            except CookieError:
                return None
            return c[self._cookie()].value if self._cookie() in c else None

        def _locked(self, path=None):
            if path == "/refs":  # lu à chaque séance : liste vide plutôt qu'une erreur
                return self._json({"current": None, "refs": [], "locked": True})
            return self._json({"error": "Données verrouillées : saisissez la phrase secrète dans Réglages › Données enregistrées, puis réessayez.", "locked": True}, 423)

        def _secu_post(self, path):
            token, tok = self._token(), None
            try:
                n = int(self.headers.get("Content-Length", 0))
                req = json.loads(self.rfile.read(n)) if 0 < n <= 10_000 else {}
                if path == "/secu/enable":
                    if store.status()["verrou"]:
                        raise ValueError("Protection déjà active : retirez-la d'abord pour en changer.")
                    tok = store.enable(req["phrase"], bool(req.get("chiffre", True)), req.get("idle_min", 15))
                elif path == "/secu/unlock":
                    tok = store.unlock(req["phrase"])
                elif path == "/secu/lock":
                    store.lock()
                    tok = ""
                elif path == "/secu/disable":
                    if not store.session_ok(token):
                        return self._locked()
                    store.disable()
                    tok = ""
                else:
                    return self._json({"error": BAD_REQUEST}, 404)
            except store.Retry as e:
                return self._json({"error": f"Trop d'essais : patientez {e.args[0]} s, puis réessayez.", "retry": e.args[0]}, 429)
            except store.Locked:
                return self._locked()
            except (KeyError, ValueError, TypeError) as e:
                return self._json({"error": str(e) if isinstance(e, ValueError) else BAD_REQUEST}, 400)
            extra = {"Set-Cookie": f"{self._cookie()}={tok}; Path=/; HttpOnly; SameSite=Strict" + ("" if tok else "; Max-Age=0")}
            self._send(json.dumps(store.status(tok or token)).encode(), "application/json", extra=extra if tok is not None else None)

        def log_message(self, fmt, *args):  # pas de journal des requêtes (les URL contiennent des chemins de dossiers)
            pass

    POSTS = {"/organs/compute": H._post_organs, "/cache/rebuild": H._post_cache, "/cache/delete": H._post_cache, "/restart": H._post_restart, "/followup.pdf": H._post_followup, "/export.pdf": H._post_vol,
             "/pilote": H._pilote_post, "/work/save": H._work_post, "/work/load": H._work_post, "/work/suivi": H._work_suivi, "/ia/avis": H._ia_post, "/ia/cle": H._ia_post,
             **dict.fromkeys(("/ref/define", "/ref/update", "/ref/record"), H._post_vol),
             **dict.fromkeys(("/secu/enable", "/secu/unlock", "/secu/lock", "/secu/disable"), H._secu_post),
             **dict.fromkeys(("/srs/add", "/srs/remove", "/srs/reset", "/srs/ref", "/srs/retry", "/srs/show", "/srs/compare", "/srs/clean"), H._srs_post), "/srs/cr": H._srs_cr}
    H.posts = POSTS
    H.routes = ROUTES  # lisible par les tests (table de routes sans serveur)
    return H


def set_cache_mb(mb):
    global CACHE_MB
    CACHE_MB = max(16, mb)


def main():
    ap =argparse.ArgumentParser(description=__doc__)
    ap.add_argument("folder", nargs="?", help="dossier de la série PET DICOM (sinon, à choisir dans la page)")
    ap.add_argument("--demo", action="store_true", help="volume synthétique")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--no-calc-cache", action="store_true", help="ne garde pas sur disque les calculs (organes, ganglions, MIP), quel que soit le réglage de la page")
    ap.add_argument("--cache-mb", type=int, default=CACHE_MB, help="taille du cache d'images rendues, en Mo (défaut 1024, 128 sur Android)")
    ap.add_argument("--bind", default="127.0.0.1", help="adresse d'écoute ; à ne changer que dans un conteneur (0.0.0.0) dont le port n'est publié que sur 127.0.0.1")
    a = ap.parse_args()
    set_cache_mb(a.cache_mb)
    calc_cache.FORCED_OFF = calc_cache.FORCED_OFF or a.no_calc_cache
    state = State()
    if a.demo:  # patient fictif, deux séances dans la liste : carte de référence, suivi, comparaison A/B et évolution
        suv, sp, ct = demo()
        ct = ct.copy()
        ct[:, 60:66, 37:43] = 700  # « rachis » : un peu d'os pour le recalage sur le squelette
        pat = lambda d: {"Identifiant": "DEMO-0000", "Naissance": "01/01/1970", "Date de l'examen": d}
        state.set(suv, sp, ct, pat("01/01/2026"), "demo-1")
        state._refct = ("demo-1", ct)  # CT de la référence sans dossier à relire (suivi de la 2e séance)
        suv2 = np.roll(np.where(suv > 6, suv * 0.6, suv), (2, -3, 4), axis=(0, 1, 2))  # 2e séance décalée, lésion en baisse
        state.series.add("demo-1", (suv, sp, ct, pat("01/01/2026")))
        state.series.add("demo-2", (suv2, sp, np.roll(ct, (2, -3, 4), axis=(0, 1, 2)), pat("01/04/2026")))
        threading.Thread(target=state._organs, args=(state.vol, None), daemon=True).start()  # le suivi attend les organes
    threading.Thread(target=warm_pool, daemon=True).start()  # processus de lecture prêts avant le 1er dossier (avant l'ouverture d'un dossier donné en argument)
    if a.folder and not a.demo:
        state.open(a.folder)
    # 127.0.0.1 : données patient, jamais exposées au réseau
    print(f"http://127.0.0.1:{a.port}", flush=True)
    if getattr(sys, "frozen", False):  # application packagée (double-clic) : on ouvre la page
        webbrowser.open(f"http://127.0.0.1:{a.port}")
    global _SERVER
    _SERVER = ThreadingHTTPServer((a.bind, a.port), make_handler(state))
    _SERVER.serve_forever()


if __name__ == "__main__":
    multiprocessing.freeze_support()  # application packagée : les processus de lecture DICOM relancent l'exécutable
    main()
