"""Visionneuse web TEP : python viewer.py [dossier_dicom]  (ou --demo)."""
import sys


def _ask_folder():
    """Sous-processus de `browse` : boîte native de choix de dossier ; le chemin choisi part sur la sortie standard."""
    import tkinter as tk
    from tkinter import filedialog
    r = tk.Tk(); r.withdraw(); r.attributes("-topmost", True)
    print(filedialog.askdirectory(title="Dossier DICOM"))


# Avant les imports lourds (numpy, scipy, matplotlib, pydicom : ≈ 2 s, bien plus pour l'appli packagée sous Windows) : sans
# cela, chaque ouverture du sélecteur attendait le chargement complet de la visionneuse dans le sous-processus.
if __name__ == "__main__" and "--browse" in sys.argv:
    _ask_folder()
    sys.exit()

import argparse
import base64
import multiprocessing
import importlib.util
import io
import json
import itertools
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
import methods
import store
from compare import estimate_shift, refine_rigid, refine_shift, resample, same_grid, shift_volume
from export_pdf import PDF_LESIONS_MAX, PDF_SESSIONS_MAX, _f2, build_followup_pdf, build_pdf
from method_recist import mark_node
from nodes import detect_nodes, node_at
from organs import ORGANS, _body, segment_organs
from patient import pet_files_of, read_patient_info, read_patient_sul, read_sul
from petscan import (warm_pool, _scaled, analyze, blood_pool_reference, ct_choices, ct_diameter, ct_series, default_ct_uid, liver_reference, load_ct, load_suv,
                     _seg_dist, HEAD_MM, excluder, measure_at, measure_region, measure_tolerance, sul_info, ureter_paths)
import relevance
from series import CT_LO, CT_STEP, SUV_STEP, Cancelled, Series, load_error  # pool de N séances (Cancelled, load_error : partagés)
from store import recent, remember  # dossiers récents : désactivés par défaut, dans le dossier de données unique

AXIS = {"axial": 0, "coronal": 1, "sagittal": 2}
BROWSE = importlib.util.find_spec("tkinter") is not None  # sélecteur de dossier natif disponible ?
# routes du dossier de données : jeton de session exigé quand le verrou est actif (store.session_ok), en plus des POST /ref/*
DATA_ROUTES = ("/data", "/data/preview", "/data/delete", "/data/calc", "/data/export", "/settings", "/refs", "/ref", "/follow", "/avis")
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
        return any(p.stat().st_mtime > _STARTED for p in Path(__file__).parent.glob("*.py") if not p.name.startswith("test_"))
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


CMAPS = {"hot", "jet", "gray_r", "bwr"}  # bwr : échelle divergente de la différence entre séances


def bar(cmap):
    """Dégradé 0 -> vmax, pour la légende."""
    buf = io.BytesIO()
    plt.imsave(buf, np.linspace(0, 1, 256)[None, :], cmap=cmap, format="png")
    return buf.getvalue()


CACHE_MB = int(os.environ.get("PETSCAN_CACHE_MB") or 1024)  # cache d'images rendues, en Mo (option --cache-mb)
UP = 2  # sur-échantillonnage (le navigateur réduit ensuite : plus net qu'un agrandissement)
ROWCOL = {"axial": (1, 2), "coronal": (0, 2), "sagittal": (0, 1), "mip": (0, 2)}  # axes (ligne, colonne)


def _slice(vol, view, i):
    if view == "mip":
        return vol.max(axis=1)[::-1]
    img = np.take(vol, i, axis=AXIS[view], mode="clip")
    return img if view == "axial" else img[::-1]  # tête en haut


def _shift2d(img, dr, dc, fill):
    """out[r, c] = img[r+dr, c+dc] ; `fill` hors de l'image."""
    if dr == 0 and dc == 0:
        return img
    out = np.full_like(img, fill)
    r0, r1 = max(0, -dr), min(img.shape[0], img.shape[0] - dr)
    c0, c1 = max(0, -dc), min(img.shape[1], img.shape[1] - dc)
    if r1 > r0 and c1 > c0:
        out[r0:r1, c0:c1] = img[r0 + dr:r1 + dr, c0 + dc:c1 + dc]
    return out


def _slice_off(vol, view, i, off, fill=0):
    """Comme `_slice` pour un volume décalé de off = (dz, dy, dx) voxels : out[z, y, x] = vol[z+dz, y+dy, x+dx]
    (même convention que `compare.shift_volume`, mais sans copier le volume : on ne décale que la coupe affichée)."""
    if not any(off):
        return _slice(vol, view, i)
    if view == "mip":
        return _shift2d(vol.max(axis=1), off[0], off[2], fill)[::-1]
    ax = AXIS[view]
    k = i + off[ax]
    if 0 <= k < vol.shape[ax]:
        rest = [off[a] for a in range(3) if a != ax]
        img = _shift2d(np.take(vol, k, axis=ax), rest[0], rest[1], fill)
    else:  # coupe hors du volume décalé
        img = np.full(tuple(n for a, n in enumerate(vol.shape) if a != ax), fill, vol.dtype)
    return img if view == "axial" else img[::-1]


def _up(img, view, spacing, box=(0, 0, 1), order=3):
    """Rééchantillonnage cubique à l'espacement réel des voxels (spacing en mm, z,y,x).
    box = (x0, y0, w) : on ne garde que ce carré (fractions de l'image entière) et il remplit
    toute l'image de sortie, donc un zoom augmente vraiment la résolution."""
    r, c = ROWCOL[view]
    m = min(spacing)
    nr, nc = img.shape
    out = (round(UP * nr * spacing[r] / m), round(UP * nc * spacing[c] / m))
    x0, y0, w = box
    sr, sc = w * nr / out[0], w * nc / out[1]  # pas en pixels source par pixel de sortie
    return ndimage.affine_transform(img.astype(np.float32), [sr, sc], output_shape=out, order=order, mode="nearest",
                                    offset=[y0 * nr - 0.5 + sr / 2, x0 * nc - 0.5 + sc / 2])


def measure(suv, spacing, view, i, fx, fy, pct, ctv=None, source="pet", tol=50, mip=None, off=(0, 0, 0)):
    """Mesure auto autour du point (fx, fy), fractions de l'image entière ; résultats en fractions.
    source "pet" : région >= pct % du max local ; source "ct" : région à ± tol HU du HU local.
    mip : image d'un MIP tourné (spacing alors celui de cette image) ; le MIP est toujours mesuré sur le TEP."""
    if view == "mip":
        source = "pet"
    if source == "ct" and ctv is None:
        return {"error": "pas de CT dans cette séance : mesurez sur le TEP"}
    img = mip if (view == "mip" and mip is not None) else _slice_off(ctv if source == "ct" else suv, view, i, off,
                                                                      -1000 if source == "ct" else 0)
    nr, nc = img.shape
    rr, cc = ROWCOL[view]
    r, c = min(nr - 1, max(0, int(fy * nr))), min(nc - 1, max(0, int(fx * nc)))
    res = (measure_tolerance(img, spacing[rr], spacing[cc], r, c, tol) if source == "ct"
           else measure_region(img, spacing[rr], spacing[cc], r, c, pct))
    if res is None:
        return {"error": "aucune fixation autour du point : cliquez au centre de la structure"}
    frac = lambda pts: [[(c + 0.5) / nc, (r + 0.5) / nr] for r, c in pts]  # (ligne, col) -> [x, y]
    res["axes"], res["perp"], res["boundary"] = frac(res["axes"]), frac(res["perp"]), frac(res["boundary"])
    return res


_POOL = ThreadPoolExecutor(max_workers=8)
_LUTS = {}


def _lut(cmap):
    """Table de 256 couleurs (uint8) d'une palette, calculée une seule fois."""
    if cmap not in _LUTS:
        _LUTS[cmap] = (plt.get_cmap(cmap)(np.linspace(0, 1, 256))[:, :3] * 255).round().astype(np.uint8)
    return _LUTS[cmap]


def _png(rgb):
    """PNG d'une image uint8 (h, w, 3). Compression niveau 1 : 3 à 4 fois plus rapide, fichier ~2 fois plus gros (échange local)."""
    buf = io.BytesIO()
    Image.fromarray(rgb).save(buf, "PNG", compress_level=1)
    return buf.getvalue()


def _jpeg(rgb):
    """JPEG q90 en 4:4:4 (le 4:2:0 par défaut brouille les contours de la palette) : 5 à 8 fois plus petit que le PNG,
    réservé au défilement ; l'image au repos est toujours en PNG (sans perte)."""
    buf = io.BytesIO()
    Image.fromarray(rgb).save(buf, "JPEG", quality=90, subsampling=0)
    return buf.getvalue()


def _organs_overlay(rgb, lab):
    """Teinte translucide + contour de chaque organe (rgb : float32 en 0..255 ; lab : étiquettes de la même taille)."""
    for oid in np.unique(lab):
        if oid in ORGANS:
            col = np.array(matplotlib.colors.to_rgb(ORGANS[oid][1]), np.float32) * 255
            m = lab == oid
            rgb[m] = 0.72 * rgb[m] + 0.28 * col
            rgb[m & ~ndimage.binary_erosion(m, iterations=2)] = col
    return rgb


def _add_b(lesions, bsuv, spacing, radius_mm=12, rel=(0, 0, 0), native=None):
    """Évolution des lésions : pour chacune (séance A), SUVmax de la séance B autour du même point et variation en %.
    Le recalage est approximatif (translation seule) : on cherche le max dans un rayon de `radius_mm`.
    rel = décalage manuel de B moins celui de A (voxels) : le point de B correspondant au pic p de A est p + rel.
    native = (TEP de B sur sa grille native, son espacement, décalage du recalage) quand B a été rééchantillonnée :
    le max est lu sur la grille native (indice natif = (p + rel + décalage) × espacement A / espacement B), jamais interpolé."""
    k, base = [1.0] * 3, (0, 0, 0)
    if native is not None:
        bsuv, sp_b, base = native
        k, spacing = [a / b for a, b in zip(spacing, sp_b)], sp_b
    r = [max(1, round(radius_mm / s)) for s in spacing]
    for lesion in lesions:
        z, y, x = (int(round((p + d + o) * f)) for p, d, o, f in zip(lesion["peak"], rel, base, k))
        lo = [max(0, c - n) for c, n in zip((z, y, x), r)]
        hi = [max(0, c + n + 1) for c, n in zip((z, y, x), r)]  # max(0, …) : une fenêtre entièrement hors volume reste vide
        win = bsuv[lo[0]:hi[0], lo[1]:hi[1], lo[2]:hi[2]]
        sb = float(win.max()) if win.size else 0.0
        lesion["suv_b"] = sb
        lesion["delta_pct"] = (lesion["suv_max"] - sb) / sb * 100 if sb >= 0.5 else None
    return lesions


def _organ_at_peak(labels, spacing, peak, radius_mm=15):
    """Organe du pic (« dans X ») ou organe le plus proche à ≤ radius_mm (« près de X », squelette exclu), sinon None.
    Calcul local : seule la fenêtre autour du pic est lue, pas tout le volume."""
    oid = int(labels[tuple(peak)])
    if oid in ORGANS:
        return f"dans {ORGANS[oid][0]}"
    r = [int(np.ceil(radius_mm / s)) for s in spacing]
    lo = [max(0, c - n) for c, n in zip(peak, r)]
    hi = [min(m, c + n + 1) for c, n, m in zip(peak, r, labels.shape)]
    win = labels[lo[0]:hi[0], lo[1]:hi[1], lo[2]:hi[2]]
    centre = np.array(peak) - lo
    best = None
    for k in np.unique(win):
        if int(k) not in ORGANS or k == 10:  # le squelette est trop répandu pour dire « près de »
            continue
        pts = np.argwhere(win == k)
        d = float(np.sqrt((((pts - centre) * spacing) ** 2).sum(axis=1).min()))  # distance en mm au voxel le plus proche
        if d <= radius_mm and (best is None or d < best[0]):
            best = (d, int(k))
    return f"près de {ORGANS[best[1]][0]}" if best else None


ANGLES = range(0, 360, 10)  # angles du MIP rotatif
MIP_MIN = 0.3  # SUV : en dessous, le voxel n'entre pas dans le MIP rotatif (il reste noir)


def mip_frames(sub, angles):
    """(angle, image) du MIP de `sub` (z, y, x) tourné autour de l'axe vertical, comme `ndimage.rotate(...).max(axis=1)[::-1]`
    mais ~16 fois plus vite : seuls les voxels >= MIP_MIN (environ 15 %) sont projetés, triés par valeur croissante, puis écrits
    dans l'image (la dernière écriture d'un pixel est le max). Plus proche voisin, non interpolé : un pixel isolé très chaud
    peut différer d'un demi-pixel de la rotation interpolée.
    shortcut: seuil MIP_MIN et plus proche voisin, à remplacer par la rotation complète si un MIP fidèle au pixel est exigé."""
    nz, ny, nx = sub.shape
    z, y, x = np.nonzero(sub >= MIP_MIN)
    v = sub[z, y, x]
    o = np.argsort(v, kind="stable")
    z, v = z[o], v[o]
    y, x = y[o] - (ny - 1) / 2, x[o] - (nx - 1) / 2
    for a in angles:
        r = np.deg2rad(a)
        xr = np.rint(np.cos(r) * x + np.sin(r) * y + (nx - 1) / 2).astype(np.intp)
        ok = (xr >= 0) & (xr < nx)
        img = np.zeros((nz, nx), np.float32)
        img[z[ok], xr[ok]] = v[ok]
        yield a, img[::-1]


def _angle(i):
    return round(i / 10) * 10 % 360


def render_rgb(suv, view, i, vmax, cmap="jet", spacing=(1, 1, 1), ctv=None, mode="pet", alpha=0.6, box=(0, 0, 1), labels=None,
           mip=None, off=(0, 0, 0)):
    """PNG d'une coupe (axial/coronal/sagittal) ou de la MIP coronale (toujours TEP seul). i est borné.
    mode : "pet", "ct" ou "fusion" (TEP en couleur sur CT ; opacité nulle à SUV 0, pleine dès 25 % de vmax).
    Fenêtre CT fixe -160..240 HU (tissus mous). labels : volume d'organes à superposer (sauf sur la MIP)."""
    # mip : image d'un MIP tourné déjà calculée (spacing = celui de cette image) ; sinon MIP de face au pleine résolution
    show_ct = ctv is not None and mode in ("fusion", "ct") and view != "mip"
    show_organs = labels is not None and view != "mip"
    # les interpolations TEP et CT sont indépendantes : en parallèle (scipy libère le verrou Python)
    # off : décalage manuel (dz, dy, dx) en voxels de CE volume (TEP, CT et organes bougent ensemble)
    pet_f = _POOL.submit(_up, mip if (view == "mip" and mip is not None) else _slice_off(suv, view, i, off), view, spacing, box)
    ct_f = _POOL.submit(_up, _slice_off(ctv, view, i, off, -1000), view, spacing, box) if show_ct else None
    pet = pet_f.result()
    idx = (np.clip(pet / vmax, 0, 1) * 255).astype(np.uint8)  # indice dans la palette
    if not (show_ct or show_organs):
        return _lut(cmap)[idx]
    if show_ct:
        img = np.clip((ct_f.result() + 160) * (255 / 400), 0, 255)[..., None] * np.ones(3, np.float32)
        if mode == "fusion":
            a = (alpha * np.clip(pet / (0.25 * vmax), 0, 1))[..., None]
            img = img * (1 - a) + _lut(cmap)[idx] * a
    else:
        img = _lut(cmap)[idx].astype(np.float32)
    if show_organs:
        img = _organs_overlay(img, np.rint(_up(_slice_off(labels, view, i, off), view, spacing, box, order=0)).astype(np.uint8))
    return np.clip(img, 0, 255).astype(np.uint8)


def render(*args, **kw):
    """PNG d'une coupe ; mêmes paramètres que `render_rgb`."""
    return _png(render_rgb(*args, **kw))


def _diff_rgb(a, b, view, i, vmax, spacing, box, alpha, oa=(0, 0, 0), ob=(0, 0, 0)):
    """Différence de SUV (A − B) : bleu = baisse, rouge = hausse, sur le CT de A ; échelle ±vmax/2, opaque dès 10 % de l'échelle.
    oa, ob : décalages manuels de chaque séance."""
    diff = _up(_slice_off(a[0], view, i, oa).astype(np.float32) - _slice_off(b[0], view, i, ob), view, spacing, box)
    dmax = vmax / 2
    col = _lut("bwr")[((np.clip(diff / dmax, -1, 1) * 0.5 + 0.5) * 255).astype(np.uint8)].astype(np.float32)
    if a[1] is not None and view != "mip":
        base = np.clip((_up(_slice_off(a[1], view, i, oa, -1000), view, spacing, box) + 160) * (255 / 400), 0, 255)[..., None] * np.ones(3, np.float32)
    else:
        base = np.zeros(col.shape, np.float32)
    w = (alpha * np.clip(np.abs(diff) / (0.1 * dmax), 0, 1))[..., None]
    return np.clip(base * (1 - w) + col * w, 0, 255).astype(np.uint8)


def render_study(a, b, cmp, split, view, i, vmax, cmap, spacing, mode, alpha, box, labels=None, mip=None,
                 oa=(0, 0, 0), ob=(0, 0, 0), fmt="png"):
    """Rendu avec comparaison. a, b : (suv, ctv) des deux séances (b déjà recalée sur la grille de a, ou None).
    cmp : "a", "b", "swipe" (A à gauche du curseur `split` de 0 à 1, B à droite) ou "diff" (SUV A − B).
    oa, ob : décalages manuels (dz, dy, dx) en voxels de chaque séance, indépendants.
    Les organes et le MIP tourné ne concernent que la séance A."""
    enc = _jpeg if fmt == "jpg" else _png
    if b is None or cmp == "a" or mip is not None:
        return enc(render_rgb(a[0], view, i, vmax, cmap, spacing, a[1], mode, alpha, box, labels, mip, oa))
    if cmp == "b":
        return enc(render_rgb(b[0], view, i, vmax, cmap, spacing, b[1], mode, alpha, box, None, None, ob))
    if cmp == "diff":
        return enc(_diff_rgb(a, b, view, i, vmax, spacing, box, alpha, oa, ob))
    ra = render_rgb(a[0], view, i, vmax, cmap, spacing, a[1], mode, alpha, box, labels, None, oa)
    out = render_rgb(b[0], view, i, vmax, cmap, spacing, b[1], mode, alpha, box, None, None, ob)
    x = int(round(split * out.shape[1]))
    out[:, :x] = ra[:, :x]
    if 0 < x < out.shape[1]:
        out[:, max(0, x - 1):x + 1] = 255  # trait de séparation
    return enc(out)


# --- suivi multi-dates : carte de lésions de référence mesurée à chaque séance ---
def to_mm(vox, origin, spacing):
    """Indice (z,y,x) -> coordonnées DICOM (x, y, z) en mm ; origin = (z0, y0, x0) en mm, None (démo) = 0."""
    o = origin or (0.0, 0.0, 0.0)
    return [o[2] + vox[2] * spacing[2], o[1] + vox[1] * spacing[1], o[0] + vox[0] * spacing[0]]


def _vals(r):
    """Ce qui est enregistré d'une mesure : des nombres et des drapeaux, jamais d'image. "ct" : diamètres au CT (RECIST),
    None sans CT ; absent des dates enregistrées avant leur mesure (« diamètre non enregistré »)."""
    return None if r is None else {k: r[k] for k in ("suv_max", "sul_max", "sul_peak", "vol_ml", "dist_mm", "flags", "contact", "ct")
                                   if k in r}


def _with_ct(r, ctv, spacing):
    """Ajoute à la mesure TEP r le diamètre au CT à son pic (`ct_diameter`)."""
    if r is not None:
        r["ct"] = ct_diameter(ctv, spacing, r["peak"], r.get("vol_ml"))
    return r


def _hu_at(ctv, peak):
    """Densité CT médiane (3 × 3 × 3 voxels) au pic, pour l'indice de pertinence ; None sans CT."""
    return None if ctv is None else float(np.median(ctv[tuple(slice(max(0, p - 1), p + 2) for p in peak)]))


NEW_SCAN, NEW_MAX = 100, 30  # nouvelles fixations : mesurées (par SUVmax décroissant), puis affichées (par pertinence)


# Messages d'erreur renvoyés à la page (_json({"error": …})) : une phrase, ce qui ne va pas puis que faire
NO_VOLUME = "Aucune séance ouverte : ouvrez d'abord un dossier DICOM."
NO_REF = "Référence introuvable : elle a peut-être été supprimée. Choisissez-en une autre dans la liste de l'onglet Suivi."
BAD_REQUEST = "Requête invalide : rechargez la page, puis réessayez."
NOT_FOLDER = "Dossier introuvable : vérifiez le chemin ou choisissez le dossier avec le sélecteur."
HTTP_ERRORS = {403: "Requête refusée : ouvrez NETScan depuis son adresse locale (http://127.0.0.1), puis réessayez.",
               404: "Adresse inconnue du serveur local : rechargez la page ; si l'erreur revient, quittez puis relancez NETScan "
                    "(serveur plus ancien que la page).",
               413: "Envoi trop volumineux : effacez quelques mesures, puis réessayez."}


def local_shift(ct_ref, ctv, shift, vox, spacing):
    """Décalage global raffiné autour du point vox (repère de référence) : squelette du CT dans ±80 mm (au-delà, trop loin pour
    guider la lésion), recherche à ±15 mm. Pas d'os assez proche (score < 0,5) ou pas de CT : décalage global inchangé."""
    d = tuple(int(s) for s in shift)
    if ct_ref is None or ctv is None:
        return d
    c = tuple(min(max(int(v), 0), n - 1) for v, n in zip(vox, ct_ref.shape))
    e, sc = refine_shift(ct_ref, ctv, (0, 0, 0), d, c, tuple(max(8, round(80 / s)) for s in spacing), step=1,
                         margin=max(1, round(15 / min(spacing))))
    return tuple(a + b for a, b in zip(d, e)) if sc >= 0.5 else d


def rigid_shift(rigid, shift, vox):
    """Décalage entier au point vox (repère de référence) : celui de la transformation rigide (M, off) de `refine_rigid`
    appliquée à ce point (p -> M p + off) si elle est retenue, sinon le décalage global `shift`."""
    if rigid is None:
        return tuple(int(s) for s in shift)
    v = np.asarray(vox, float)
    return tuple(int(round(d)) for d in rigid[0] @ v + rigid[1] - v)


def track(m, suv, spacing, factor=1.0, labels=None, shift=(0, 0, 0), ct_ref=None, ctv=None, thr=None, vmin=0.1, cache=None,
          ref_spacing=None, liver=None, rigid=None, tick=None, why=None, date=None):
    """Mesure chaque lésion de la carte `m` à sa position mémorisée (indice de référence + décalage global `shift`, raffiné
    par lésion sur le squelette du CT à ±15 mm si les deux CT sont là), sans re-détection par seuil (`measure_at`).
    thr : propose aussi les nouvelles fixations (points >= thr d'au moins vmin ml, loin de toute lésion suivie).
    cache : {id: décalage raffiné}, réutilisé d'un appel à l'autre. ref_spacing : espacement de la grille de la référence s'il
    diffère (positions converties en mm sur l'espacement de cette séance, ct_ref déjà `resample`-é ; SUV mesurées sur la
    grille native, jamais interpolées). liver : SUL moyen de la référence foie (indice de pertinence des nouvelles).
    rigid : (M, off) de `refine_rigid` si retenue, appliquée aux positions mémorisées (`rigid_shift`) : TEP jamais rééchantillonné.
    Retourne ({id: mesure ou None hors champ}, [nouvelles, par pertinence décroissante], nombre de nouvelles détectées) ;
    seules les NEW_SCAN plus intenses (SUVmax) sont mesurées et triées.
    tick(étape, fraction) : appelé entre deux lésions (progression ; peut lever Cancelled pour arrêter).
    date : date de cette séance : une lésion DÉCOUVERTE à cette date (champ `seen`, voxel exact de l'ajout ; ou voxel mémorisé pour les lésions
    de la 1re séance) est mesurée et placée à son point d'origine tel quel, sans décalage ; les autres sont recentrées depuis leur origine.
    why : `petscan.excluder` ; lésion suivie en zone exclue : raison ajoutée à ses drapeaux ; nouvelle fixation : champ
    « exclu », placée après les autres (signalée, jamais supprimée)."""
    tick = tick or (lambda step, f: None)
    why = why or (lambda p: None)
    ure = ureter_paths(labels, spacing) if labels is not None else []
    cache = {} if cache is None else cache
    rows = {}
    k = [a / b for a, b in zip(ref_spacing or spacing, spacing)]
    n = len(m["lesions"])
    for j, les in enumerate(m["lesions"]):
        tick(f"Mesure des lésions ({j + 1} sur {n})…", j / max(n, 1))
        origin = (les.get("seen") or {}).get(date) or (les["vox"] if date and date == m.get("ref_date") else None)
        if origin is not None:  # séance d'origine : le point découvert, exactement
            r = _with_ct(measure_at(suv, spacing, [int(v) for v in origin], factor, labels, ure), ctv, spacing)
            if r:
                r["peak"], r["shift"], r["dist_mm"] = [int(v) for v in origin], [0, 0, 0], 0.0
                r["flags"] += [w for w in [why(r["peak"])] if w]
            rows[les["id"]] = r
            continue
        vox = [v * s for v, s in zip(les["vox"], k)]
        if les["id"] not in cache:
            cache[les["id"]] = local_shift(ct_ref, ctv, rigid_shift(rigid, shift, vox), vox, spacing)
        r = _with_ct(measure_at(suv, spacing, [v + d for v, d in zip(vox, cache[les["id"]])], factor, labels, ure), ctv, spacing)
        if r:
            r["shift"] = [int(v) for v in cache[les["id"]]]
            r["flags"] += [w for w in [why(r["peak"])] if w]
        rows[les["id"]] = r
    new, total = [], 0
    if thr is not None:
        tick("Recherche des nouvelles fixations…", None)
        sp = np.array(spacing)
        # une lésion suivie couvre au moins 20 mm autour de son pic (davantage si elle est grosse)
        found = [(np.array(r["peak"]), max(20.0, 10 * (3 * r["vol_ml"] / (4 * np.pi)) ** (1 / 3) + 10)) for r in rows.values() if r]
        for les in analyze(suv, float(np.prod(spacing)) / 1000, thr, spacing, factor, labels):
            p = np.array(les["peak"])
            if les["mtv_ml"] < vmin or any(np.linalg.norm((p - f) * sp) < rad for f, rad in found):
                continue
            total += 1
            if len(new) >= NEW_SCAN:  # shortcut: au-delà, comptées sans être mesurées ni dédoublonnées entre elles
                continue
            r = measure_at(suv, spacing, p, factor, labels, ure)
            new.append(relevance.annotate({**_vals(r), "peak": r["peak"], "exclu": why(r["peak"])}, {"foie": liver, "hu": _hu_at(ctv, r["peak"])}))
            found.append((np.array(r["peak"]), 20.0))
    return rows, sorted(new, key=lambda n: (bool(n["exclu"]), -n["pertinence"])), total


# --- vignettes par lésion : coupes TEP/CT recadrées autour de chaque lésion suivie, une par date ---
# Captées quand le suivi est appliqué à la séance affichée (pics déjà recalés par /follow, aucun recalage refait), quand la
# référence est créée ou complétée depuis la séance affichée, et tirées des séances de la liste (version réduite) pour les
# dates de la carte qui y figurent. En mémoire seulement, jamais sur disque.
THUMB_MM = 40  # demi-côté du recadrage, en mm
_THUMBS, _THUMBS_LOCK = OrderedDict(), threading.RLock()  # {(clé, date): (repère de capture, {lésion: recadrage})}


def _thumb_put(key, date, crops, mark=None, reset=False):
    """Range des recadrages captés pour (key, date). mark : repère de la capture (lignes du suivi, "ref"), qui remplace ce qui
    était capté ; None : ajoutés à la capture existante. reset : oublie d'abord toutes les vignettes de key (carte recréée)."""
    with _THUMBS_LOCK:
        if reset:
            for k in [k for k in _THUMBS if k[0] == key]:
                del _THUMBS[k]
        cur = _THUMBS.get((key, date))
        _THUMBS[(key, date)] = (cur[0], {**cur[1], **crops}) if cur and mark is None else (mark, crops)
        _THUMBS.move_to_end((key, date))
        while len(_THUMBS) > 60:  # shortcut: ~60 séances × lésions de quelques dizaines de ko ; au-delà, les plus anciennes sont oubliées
            _THUMBS.popitem(last=False)


def thumb_crop(suv, ctv, spacing, peak, suv_max):
    """Coupes axiale et coronale (1 voxel d'épaisseur) d'un cube de ±THUMB_MM centré sur le pic, complété hors du volume
    (TEP 0, CT −1000) : le pic reste au centre. Quelques dizaines de ko."""
    n = [max(1, round(THUMB_MM / s)) for s in spacing]

    def cut(v, axis, fill):
        if v is None:
            return None
        sl = tuple(slice(p, p + 1) if a == axis else slice(max(0, p - k), p + k + 1) for a, (p, k) in enumerate(zip(peak, n)))
        pad = [(0, 0) if a == axis else (max(0, k - p), max(0, p + k + 1 - v.shape[a])) for a, (p, k) in enumerate(zip(peak, n))]
        return np.pad(v[sl], pad, constant_values=fill)

    return {"axial": (cut(suv, 0, 0), cut(ctv, 0, -1000)), "coronal": (cut(suv, 1, 0), cut(ctv, 1, -1000)),
            "spacing": tuple(spacing), "suv_max": float(suv_max), "pos": [int(v) for v in peak]}  # pos : centre, voxel de la séance


def _vmax(req):
    """Fenêtre SUV de l'image affichée (curseur de la page), None si absente ou invalide : alors la fenêtre commune des vignettes."""
    try:
        return min(max(float(req["vmax"]), 0.5), 100.0)
    except (KeyError, TypeError, ValueError):
        return None


def _view(req):
    return "coronal" if isinstance(req, dict) and req.get("view") == "coronal" else "axial"


def _cmap(req, default="hot"):
    """Palette demandée par la page (la même que les images affichées), si elle est connue ; sinon `default`."""
    c = req.get("cmap") if isinstance(req, dict) else None
    return c if c in CMAPS else default


THUMB_ZOOM = 3  # agrandissement des vignettes (rendu net à l'affichage)


def thumb_png(crop, view, vmax, cmap="hot"):
    """PNG d'une vignette (`render_rgb` : fusion TEP sur CT, TEP seul sans CT), croix de repère autour du centre."""
    suv, ct = crop[view]
    # agrandie x3 (spline cubique pour le TEP, linéaire pour le CT) : sinon le recadrage à la taille native, étiré par le navigateur, est flou
    z = tuple(1 if n == 1 else THUMB_ZOOM for n in suv.shape)
    sp = tuple(s / f for s, f in zip(crop["spacing"], z))
    suv = np.clip(ndimage.zoom(suv, z, order=3), 0, None)
    ct = None if ct is None else ndimage.zoom(ct, z, order=1)
    rgb = render_rgb(suv, view, 0, vmax, cmap, sp, ct, "fusion" if ct is not None else "pet", 0.7)
    h, w = rgb.shape[:2]
    return _png(_cross(rgb, h // 2, w // 2, max(3, h // 12), max(4, h // 8)))


def _same_folder(a, b):
    """Deux chemins de dossier désignent le même (casse et séparateurs normalisés) ; False si l'un manque."""
    return bool(a and b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _full_crop(s, q, search_mm=6):
    """Recadrage (`thumb_crop`) au pic de SUV à ≤ search_mm du voxel q (pleine résolution) de la séance `s`, lu dans le volume complet du cache
    disque : même résolution et mêmes valeurs que l'image affichée de cette séance. search_mm = 0 : position exacte, centrée telle quelle
    (jamais décalée sur un pic voisin plus chaud : vessie, uretère). Alignement approché : 6 mm seulement. None sans cache (réduite alors utilisée)."""
    z = calc_cache.open_full(s["folder"], s.get("fp")) if s.get("folder") else None
    if z is None:
        return None
    try:
        suv, sp = z["suv"], z["spacing"]
        c = [min(max(int(round(v)), 0), n - 1) for v, n in zip(q, suv.shape)]
        n = [int(np.ceil(search_mm / v)) if search_mm else 0 for v in sp]
        lo = [max(0, a - m) for a, m in zip(c, n)]
        win = np.asarray(suv[tuple(slice(l, a + m + 1) for l, a, m in zip(lo, c, n))])
        if not win.size:
            return None
        peak = [l + int(i) for l, i in zip(lo, np.unravel_index(int(np.argmax(win)), win.shape))]
        return thumb_crop(suv, z["ct"], sp, peak, float(win.max()))
    except (OSError, ValueError):
        return None
    finally:
        del z


def series_crop(s, c, vmax):
    """Recadrage (`thumb_crop`) d'une séance de la liste autour du voxel réduit c : seul le cube recadré est décodé en SUV / HU."""
    sp = tuple(v * s["k"] for v in s["spacing"])
    n = [max(1, round(THUMB_MM / v)) for v in sp]
    lo = [max(0, a - m) for a, m in zip(c, n)]
    cut = tuple(slice(l, a + m + 1) for l, a, m in zip(lo, c, n))
    suv = s["suv"][cut].astype(np.float32) * SUV_STEP
    ct = None if s["ct"] is None else s["ct"][cut].astype(np.float32) * CT_STEP + CT_LO
    # pos : centre du bloc réduit c en voxels pleine résolution de la séance (à k/2 voxels près)
    return {**thumb_crop(suv, ct, sp, [a - l for a, l in zip(c, lo)], vmax), "pos": [int(a * s["k"] + s["k"] // 2) for a in c]}


def series_thumb(s, c, vmax):
    """Vignette axiale (`thumb_png`) d'une séance de la liste autour du voxel réduit c."""
    return thumb_png(series_crop(s, c, vmax), "axial", max(vmax, 1.0))


def _cross(rgb, cy, cx, g, n):
    """Croix de repère cyan à branches de n pixels, centre vide de demi-côté g, en (cy, cx) ; bornée à l'image."""
    h, w = rgb.shape[:2]
    cl = lambda a, m: min(max(a, 0), m)
    if 0 <= cy < h:
        rgb[cy, cl(cx - g - n, w):cl(cx - g, w)] = rgb[cy, cl(cx + g, w):cl(cx + g + n, w)] = (0, 255, 255)
    if 0 <= cx < w:
        rgb[cl(cy - g - n, h):cl(cy - g, h), cx] = rgb[cl(cy + g, h):cl(cy + g + n, h), cx] = (0, 255, 255)
    return rgb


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


def browse():
    """Sélecteur de dossier natif (tkinter, dans un sous-processus car il veut le thread principal) ; None si annulé.
    Le sous-processus relance ce programme avec --browse (application packagée : sys.executable est l'exécutable lui-même)."""
    cmd = [sys.executable] + ([] if getattr(sys, "frozen", False) else [__file__]) + ["--browse"]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=300).stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _study(d):
    """(StudyInstanceUID, StudyDate) du premier fichier DICOM lisible sous le dossier d, sinon None."""
    import pydicom
    for f in d.rglob("*"):
        if f.is_file():
            try:
                h = pydicom.dcmread(f, stop_before_pixels=True, specific_tags=["StudyInstanceUID", "StudyDate"])
            except Exception:
                return None
            return (str(h.get("StudyInstanceUID", "")), str(h.get("StudyDate", ""))) if "StudyDate" in h or "StudyInstanceUID" in h else None
    return None


def subdirs(folder, cap=5000):
    """Sous-dossiers de `folder` qui contiennent des fichiers : {folder, own, single, dirs: [{name, path, n}]}. `single` : tous les
    sous-dossiers sont du même examen (même étude DICOM : par exemple « tep » et « ct » d'une seule séance), donc le dossier est
    une séance et pas un lot de séances. n = fichiers au-dessous (plafonné à `cap`)."""
    p = Path(folder) if folder else None
    if not p or not p.is_dir():
        return {"error": NOT_FOLDER}
    dirs, own, studies = [], False, []
    try:
        for e in sorted(p.iterdir(), key=lambda e: e.name.lower()):
            if e.is_file():
                own = True
            elif e.is_dir():
                n = sum(1 for _ in itertools.islice((f for f in e.rglob("*") if f.is_file()), cap))
                if n:
                    dirs.append({"name": e.name, "path": str(e), "n": n})
                    studies.append(_study(e))
    except OSError:
        return {"error": "Dossier illisible : vérifiez les droits d'accès."}
    single = bool(dirs) and None not in studies and len(set(studies)) == 1
    return {"folder": str(p), "own": own, "single": single, "dirs": dirs}


class State:
    """Volume courant, remplaçable à chaud : `vol` est un tuple (suv, spacing, ctv, patient, folder) échangé d'un bloc,
    donc lisible sans verrou. Le chargement d'un dossier se fait en arrière-plan ; en cas d'erreur l'ancien volume reste."""

    def __init__(self):
        self.vol = None
        self.organs = None  # (labels, infos) des organes du volume courant, calculés en arrière-plan
        self.mips = None    # {angle: image} du MIP tourné, remplie en arrière-plan
        self.cts = None     # séries CT du dossier : {series, origin, choices, uid}
        self.cmp = None     # séance B recalée sur la grille de A : {suv, ctv, patient, folder, shift, score}
        self.cmp_status, self.cmp_message = "idle", ""
        self._ctcache = {}  # {uid: CT rééchantillonné} : un changement de série déjà chargée est instantané
        self._orgcache = {} # {uid: (labels, infos)} : idem pour les organes
        self._body, self._bodylock = None, threading.Lock()  # (volume, masque du corps) : voir `_body_of`
        self.cache_fp = None  # (volume, empreinte du cache disque de ses calculs) : posé par `_organs`, lu par `nodes_of`
        self._nodecache, self._nodelock = {}, threading.Lock()  # {id(labels): (labels, ganglions candidats)}
        self.status, self.message = "idle", ""
        self.progress = self.cmp_progress = None  # avancement 0..1 du chargement en cours (None = inconnu)
        self._lock = threading.Lock()
        self._refct = (None, None)  # (dossier, CT) de la séance de référence du suivi, relu une fois
        # --- progression et annulation des calculs longs : drapeau coopératif vérifié entre deux étapes (lecture d'un lot de
        # fichiers, lésion suivante) ; jamais pendant l'écriture du résultat, donc l'état reste celui d'avant l'annulation ---
        self.cancel = {w: threading.Event() for w in ("load", "compare", "follow", "series")}
        self.ftask = None  # suivi en cours : {"step", "progress"} (lu par /fstatus), None sinon
        self.series = Series(self.cancel["series"], self._series_ready)  # pool de N séances : A et B y sont choisies
        self.gen = 0  # change à chaque volume affiché : clé du cache d'images (un id() d'array peut resservir après libération)

    def _series_ready(self, s):
        """Première séance du pool prête alors que rien n'est affiché : elle devient la séance affichée (volume complet du
        pool s'il est gardé, sinon relu)."""
        if self.vol is None and s["folder"] and self.status != "loading":
            self.open(s["folder"], s.get("full"))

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
        self.organs = self.mips = self.cts = self.cmp = None
        self.cmp_status, self.cmp_message = "idle", ""
        self._ctcache, self._orgcache, self._nodecache = {}, {}, {}
        self._les_cache = {}  # {(volume, seuil, organes, facteur): (suv, organes, lésions)} : détections récentes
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
                suv, sp, origin = load_suv(folder, _scaled(progress, 0, 0.5))
                self._refct = (folder, load_ct(folder, suv.shape, sp, origin, progress=_scaled(progress, 0.5, 1)))
            except Cancelled:
                raise
            except (Exception, SystemExit):  # dossier déplacé ou sans TEP : suivi sans CT de référence
                self._refct = (folder, None)
        return self._refct[1]

    def _organs(self, vol, uid):
        cache = self._orgcache  # celui de ce dossier : si on change de dossier pendant le calcul, on n'y touche plus
        fp = calc_cache.fingerprint(vol[4], uid)  # None : cache disque inactif
        self.cache_fp = (vol, fp)
        try:
            res = calc_cache.load_organs(vol[4], fp)
            if res is None:
                res = segment_organs(vol[0], vol[2], vol[1], body=self._body_of(vol))
                calc_cache.save_organs(vol[4], fp, res)
        except Exception:  # une segmentation ratée ne doit pas gêner la visionneuse
            return
        cache[uid] = res
        if self.vol is vol:  # le volume n'a pas changé pendant le calcul
            self.organs = res
        try:
            self.nodes_of(vol, res[0])  # ganglions candidats, gardés avec ces organes (la page n'attend pas)
        except Exception:
            pass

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
                    nodes = calc_cache.load_nodes(vol[4], fp)
                    if nodes is None:
                        ref = liver_reference(vol[0], labels, vol[1])
                        nodes = detect_nodes(vol[2], vol[0], vol[1], labels, ref["mean"] if ref else None, body=self._body_of(vol))
                        calc_cache.save_nodes(vol[4], fp, nodes)
                    hit = (labels, nodes)
                    self._nodecache[id(labels)] = hit
        return hit[1]

    def _mips(self, vol):
        """MIP de face tourné autour de l'axe vertical, tous les 10° (grille xy réduite ×2 : environ 1 s par image)."""
        try:
            sub = vol[0][:, ::2, ::2]
            frames = {}
            if self.vol is vol:
                self.mips = frames  # remplie au fil du calcul : les premiers angles sont déjà utilisables
            fp = calc_cache.fingerprint(vol[4])  # le MIP ne dépend pas du CT
            hit = calc_cache.load_mips(vol[4], fp)
            if hit is not None:
                frames.update(hit)
                return

            for a, img in mip_frames(sub, [a for a in ANGLES if a]):  # l'angle 0 est servi en pleine résolution, sans cache
                if self.vol is not vol:  # séance remplacée entre-temps : on n'ajoute plus rien
                    return
                frames[a] = img
            if self.vol is vol:
                calc_cache.save_mips(vol[4], fp, frames)
        except Exception:
            pass

    def known_folders(self):
        """Dossiers des séances connues (affichée et liste) : seuls ceux-là sont vus ou vidés par le cache de calculs."""
        return [f for f in dict.fromkeys([self.vol and self.vol[4]] + [s["folder"] for s in self.series.items]) if f]

    def rebuild_calc(self):
        """Vide le cache disque des calculs puis relance organes, ganglions et MIP de la séance affichée."""
        vol = self.vol
        n = calc_cache.clean(self.known_folders())
        if vol is not None:
            uid = self.cts["uid"] if self.cts else None
            self.organs = self.mips = None
            self._orgcache, self._nodecache = {}, {}
            threading.Thread(target=self._mips, args=(vol,), daemon=True).start()
            if vol[2] is not None:
                threading.Thread(target=self._organs, args=(vol, uid), daemon=True).start()
        return n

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
        threading.Thread(target=self._load_compare, args=(folder, self.vol, pre), daemon=True).start()
        return True

    def _load_compare(self, folder, vol, pre=None):
        try:
            def prog(f):
                self.check("compare")
                self.cmp_progress = f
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
                self.cmp_message = "Rééchantillonnage de la séance B…"
                suv = resample(suv, spacing, vol[1], order=1, fill=0.0)
                ctb = resample(ctb, spacing, vol[1], order=1, fill=-1000) if ctb is not None else None
            if vol[2] is None or ctb is None:
                shift, score = (0, 0, 0), None  # pas de CT pour recaler : on garde l'alignement des grilles, sans recalage
            else:
                self.cmp_message = "Recalage des deux séances…"
                prog(0.85)
                shift, score = estimate_shift(vol[2], ctb)
            shift = tuple(int(s) for s in shift)
            native = (native_suv, spacing, shift) if warning else None  # SUV de B lues sur sa grille native (`_add_b`)
            aligned = (shift_volume(suv, shift, vol[0].shape, 0.0),
                       shift_volume(ctb, shift, vol[0].shape, -1000) if ctb is not None else None)
            self.check("compare")  # dernière chance avant de remplacer la séance B
        except Cancelled:
            self.cmp_status, self.cmp_message = "cancelled", "Comparaison annulée : la séance B n'a pas été chargée."
        except SystemExit as e:
            self.cmp_status, self.cmp_message = "error", load_error(e)
        except Exception as e:
            self.cmp_status, self.cmp_message = "error", load_error(e)
        else:
            if self.vol is vol:  # la séance A n'a pas changé pendant le calcul
                self.cmp = {"suv": aligned[0], "ctv": aligned[1], "patient": patient, "folder": folder, "shift": shift, "score": score,
                            "warning": warning, "native": native}
                self.cmp_status, self.cmp_message = "ready", ""
        self.cmp_progress = None

    def open(self, folder, pre=None):
        """Lance le chargement ; False si un chargement est déjà en cours. pre : volume complet gardé par le pool
        (`series`, mêmes données que la lecture du dossier) : affiché sans relecture."""
        with self._lock:
            if self.status == "loading":
                return False
            self.status, self.message = "loading", f"Chargement de {folder}…"
            self.progress = None  # sinon la barre repartirait de la valeur finale du chargement précédent (100 %)
            self.cancel["load"].clear()
        threading.Thread(target=self._load, args=(folder, pre), daemon=True).start()
        return True

    def _set_progress(self, f):
        self.check("load")  # appelé entre deux lots de fichiers lus : point d'annulation
        self.progress = f

    def _load(self, folder, pre=None):
        try:
            if pre:
                suv, spacing, origin, series, uid, ctv = (pre[k] for k in ("suv", "spacing", "origin", "cts", "uid", "ct"))
                patient, sul = pre["patient"], pre["sul"]
                choices = ct_choices(series, origin) if series else []
            else:
                fp = calc_cache.fingerprint(folder)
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
            remember(folder)
            if ctv is not None:
                threading.Thread(target=self._organs, args=(self.vol, uid), daemon=True).start()
        self.progress = None


def make_handler(state):
    cache, cache_lock = OrderedDict(), threading.Lock()  # images déjà rendues (coupes revues, coupes voisines préchargées)
    used = [0]  # octets du cache ; borne : CACHE_MB

    def cached(key, make):
        with cache_lock:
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

    class H(BaseHTTPRequestHandler):
        def _send(self, body, ct, code=200, extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ct)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.send_header("Cache-Control", "no-store")  # données patient : pas de cache navigateur
            self.end_headers()
            self.wfile.write(body)

        def _mip_source(self, q, spacing):
            """(image du MIP tourné, espacement à utiliser) ; (None, spacing) hors MIP ou à 0° ; (False, …) si pas encore calculée."""
            if q["view"] != "mip":
                return None, spacing
            frame = state.mip_frame(int(q["i"]))
            if frame is not None:
                return frame, (spacing[0], spacing[1] * 2, spacing[2] * 2)  # calculé sur une grille xy réduite ×2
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

        def _allowed(self, mutating):
            # Hôte local uniquement (anti DNS-rebinding) ; les actions qui changent l'état refusent les requêtes inter-sites.
            if self.headers.get("Host", "").rsplit(":", 1)[0] not in ("127.0.0.1", "localhost"):
                return False
            return not mutating or self.headers.get("Sec-Fetch-Site", "same-origin") in ("same-origin", "none")

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if not self._allowed(u.path in ("/open", "/browse", "/subdirs", "/ctseries", "/compare", "/autoalign", "/data/delete", "/data/calc", "/settings", "/follow",
                                            "/cancel")):
                return self.send_error(403)
            gen = state.gen  # avant vol (voir State.set)
            vol = state.vol  # lu une seule fois : cohérent même si un chargement termine entre-temps
            if u.path == "/secu":  # état du verrou et du chiffrement (jamais de donnée)
                return self._json(store.status(self._token()))
            if u.path in DATA_ROUTES and not store.session_ok(self._token()):
                return self._locked(u.path)
            try:
                # --- données enregistrées (dossier unique de store.py) : inventaire sans identité, aperçu, suppression ---
                if u.path == "/data":
                    cf = calc_cache.files(state.known_folders())
                    return self._json({**store.inventory(), "calc": {"on": calc_cache.enabled(), "fichiers": len(cf), "octets": sum(f["octets"] for f in cf)}})
                if u.path == "/data/preview":
                    if q["what"] == "calc":  # cache de calculs : dossiers des séances connues + store.DIR/cache
                        return self._json(calc_cache.files(state.known_folders()))
                    return self._json(store.preview(q["what"], q.get("key")))
                if u.path == "/data/delete":
                    if q.get("confirm") != "1":
                        return self._json({"error": "Suppression non confirmée : relancez « Supprimer… » et confirmez."}, 400)
                    if q["what"] in ("calc", "all"):
                        n = calc_cache.clean(state.known_folders())  # « tout » : aussi le cache à côté des TEP des séances connues
                        if q["what"] == "calc":
                            return self._json({"deleted": n})
                    return self._json({"deleted": store.delete(q["what"], q.get("key"))})
                if u.path == "/data/calc":  # vider puis recalculer (organes, ganglions, MIP) la séance affichée
                    return self._json({"deleted": state.rebuild_calc()})
                if u.path == "/data/export":  # carte de suivi pseudonymisée (store.export_map), à enregistrer par le navigateur
                    m = store.export_map(q["key"], q.get("dossier") == "1")
                    if not m:
                        return self._json({"error": NO_REF}, 404)
                    return self._send(json.dumps(m, ensure_ascii=False, indent=1).encode(), "application/json",
                                      extra={"Content-Disposition": 'attachment; filename="suivi-pseudonymise.json"'})
                if u.path == "/settings":
                    store.set_config(**{k: q[k] == "1" for k in ("recent_on", "calc_cache") if k in q})
                    return self._json({k: store.config()[k] for k in ("recent_on", "calc_cache")})
                if u.path == "/refs":  # références mémorisées et celle du patient courant (pseudonymes, jamais l'identité)
                    cur = store.patient_key(vol[3]) if vol else None
                    refs = [{"key": k, "ref_date": m["ref_date"], "n": len(m["lesions"]), "dates": sorted(m["dates"], key=store.date_key)}
                            for k, m in store.maps()]
                    return self._json({"current": cur if any(r["key"] == cur for r in refs) else None, "refs": refs})
                if u.path == "/methods":  # registre des méthodes d'analyse (methods.py) : la page n'en connaît aucune
                    return self._json(methods.catalog())
                if u.path == "/avis":  # avis de statut de la méthode choisie, sur les lésions suivies
                    try:
                        return self._json(self._avis(vol, q["key"]))
                    except (KeyError, ValueError):
                        raise
                    except Exception as e:
                        return self._json({"error": "Avis impossible à calculer pour cette référence : réappliquez le suivi, puis réessayez."})
                # --- vignettes par lésion (grille JSON, puis une image par lésion et par date) ---
                if u.path == "/thumbs":
                    # pos : centre de chaque vignette (voxel de la séance de cette date) ; srs : séance de la liste à cette date
                    # (affichable) : un clic sur la vignette y amène les trois coupes
                    g = self._thumb_grid(vol, q["key"])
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
                if u.path == "/thumb":
                    g = self._thumb_grid(vol, q["key"])
                    crop = g and g["crops"].get((q["date"], q["lesion"]))
                    if not crop or q.get("view", "axial") not in ("axial", "coronal") or q.get("cmap", "hot") not in CMAPS:
                        return self._json({"error": "Vignette indisponible : appliquez le suivi à cette séance pour la créer."}, 404)
                    try:  # fenêtre SUV de l'image affichée (curseur de la page) ; à défaut, la fenêtre commune des vignettes
                        vm = min(max(float(q["vmax"]), 0.5), 100.0) if "vmax" in q else g["vmaxes"].get(q["lesion"], g["vmax"])
                    except ValueError:
                        vm = g["vmax"]
                    return self._send(thumb_png(crop, q.get("view", "axial"), vm, q.get("cmap", "hot")), "image/png")
                if u.path == "/ref":
                    m = store.load_map(q["key"])
                    if not m:
                        return self._json({"error": NO_REF})
                    # le chemin du dossier de référence n'est montré que par son dernier segment
                    return self._json({**{k: v for k, v in m.items() if k != "folder"}, "folder_name": Path(m.get("folder") or "").name,
                                       "dates_sorted": sorted(m["dates"], key=store.date_key)})
                if u.path == "/":
                    # relu à chaque requête : pas de redémarrage pour modifier la page
                    return self._send(Path(os.environ.get("PETSCAN_INDEX") or Path(__file__).with_name("index.html")).read_bytes(), "text/html; charset=utf-8")
                if u.path == "/status":
                    return self._json({"status": state.status, "message": state.message, "loaded": vol is not None, "progress": state.progress})
                if u.path == "/cancel":  # annulation coopérative : chargement de A (ou du CT), de la séance B, ou suivi
                    what = q["what"]
                    if what not in state.cancel:
                        raise ValueError("annulation inconnue")
                    running = {"load": state.status == "loading", "compare": state.cmp_status == "loading", "follow": state.ftask is not None,
                               "series": state.series.busy}[what]
                    if running:
                        state.cancel[what].set()
                    return self._json({"cancelling": running})
                if u.path == "/fstatus":  # étape et avancement du suivi en cours (progress None : durée inconnue)
                    t = state.ftask
                    return self._json({"running": t is not None, **(t or {"step": "", "progress": None})})
                # --- pool de N séances (series.py) : état (dont mémoire) ; ajout, retrait, A, B… en POST /srs/* ---
                if u.path == "/srs/status":
                    return self._json(state.series.status(q.get("names") == "1", vol[4] if vol else None))
                if u.path == "/open":
                    folder = q["folder"]
                    if not Path(folder).is_dir():
                        return self._json({"error": NOT_FOLDER}, 400)
                    return self._json({"started": state.open(folder)})
                if u.path == "/subdirs":
                    r = subdirs(q.get("folder", ""))
                    return self._json(r, 400 if "error" in r else 200)
                if u.path == "/browse":
                    return self._json({"folder": browse() if BROWSE else None})
                if u.path == "/ctseries":
                    started = state.open_ct(q["uid"])
                    return self._json({"error": "Série CT introuvable dans ce dossier : choisissez une autre couche CT."}, 400) if started is None else self._json({"started": started})
                if u.path == "/compare":  # charge une 2e séance du même patient et la recale sur la séance courante
                    folder = q["folder"]
                    if not Path(folder).is_dir():
                        return self._json({"error": NOT_FOLDER}, 400)
                    return self._json({"started": state.open_compare(folder)})
                if u.path == "/cstatus":
                    c, pa = state.cmp, (vol[3] if vol else {})
                    return self._json({"status": state.cmp_status, "message": state.cmp_message, "ready": c is not None, "progress": state.cmp_progress,
                                       "date_a": pa.get("Date de l'examen"), "date_b": c["patient"].get("Date de l'examen") if c else None,
                                       "weight_a": pa.get("Poids"), "weight_b": c["patient"].get("Poids") if c else None,
                                       "shift_mm": [round(s * v, 1) for s, v in zip(c["shift"], vol[1])] if c and vol else None,
                                       "score": c["score"] if c else None, "warning": c.get("warning") if c else None})
                if u.path == "/mips":  # avancement du calcul du MIP rotatif (l'angle 0 est toujours disponible)
                    return self._json({"ready": 0 if state.mips is None else len(state.mips) + 1, "total": len(ANGLES)})
                if u.path == "/bar" and q.get("cmap") in CMAPS:
                    return self._send(bar(q["cmap"]), "image/png")
                if u.path == "/info" and vol is None:
                    return self._json({"loaded": False, "browse": BROWSE, "recent": recent(), "stale": stale(), "dev": DEV,
                                       "calc_cache": calc_cache.enabled(), "calc_cache_forced_off": calc_cache.FORCED_OFF})
                if vol is None:
                    return self._json({"error": NO_VOLUME}, 503)
                suv, spacing, ctv, patient, folder = vol
                if u.path == "/info":
                    return self._json({"loaded": True, "shape": suv.shape, "spacing": spacing, "suv_max": float(suv.max()),
                                       "ct": ctv is not None, "folder": folder, "browse": BROWSE, "recent": recent(),
                                       "ct_series": (state.cts or {}).get("choices", []), "ct_uid": (state.cts or {}).get("uid"),
                                       "stale": stale(), "dev": DEV, "calc_cache": calc_cache.enabled(),
                                       "calc_cache_forced_off": calc_cache.FORCED_OFF})
                if u.path == "/autoalign":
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
                if u.path == "/patient":
                    return self._json(patient)
                if u.path == "/srs/evo":  # évolution d'un point de la séance affichée (c = z,y,x) dans les séances de la liste
                    if q.get("cmap", "hot") not in CMAPS:
                        return self.send_error(400)
                    return self._json(self._evo(vol, self._off(q, "c", 100_000), q.get("cmap", "hot")))
                if u.path == "/follow":
                    with state._lock:  # un seul suivi à la fois (double clic, deux onglets)
                        if state.ftask is not None:
                            return self._json({"error": "Un suivi est déjà en cours : attendez la fin ou annulez-le."}, 409)
                        state.ftask = {"step": "Préparation du suivi…", "progress": None}
                        state.cancel["follow"].clear()
                    try:
                        return self._json(self._follow(vol, q["key"], float(q["thr"]) if q.get("thr") else None, float(q.get("vmin", 0.1)), q))
                    except Cancelled:
                        return self._json({"error": "Suivi annulé : les résultats précédents restent affichés.", "cancelled": True})
                    except (KeyError, ValueError):
                        raise
                    except Exception as e:  # pas de trace (ni chemin) dans la console : un message pour la page
                        return self._json({"error": "Suivi impossible sur cette séance : vérifiez que la référence est la bonne pour ce patient, puis réessayez."})
                    finally:
                        state.ftask = None
                if u.path == "/lesions":
                    org = state.organs  # organes pas encore calculés : pas de champs « organe » ni « physio », l'interface relance /lesions
                    if q["thr"] == "percist":  # seuil de la référence hépatique (SUL) ramené en SUV
                        ref = org is not None and state.liver_ref(suv, org[0], spacing)
                        if not ref:
                            return self._json({"error": "Seuil PERCIST indisponible sans référence foie : choisissez le seuil manuel."})
                        q["thr"] = ref["seuil_suv"]
                    les = self._lesions(vol, float(q["thr"]), q)
                    state.les_last = (suv, float(q["thr"]), les)  # tableau affiché, repris tel quel par le PDF (« toutes les lésions »)
                    rel =tuple(b - a for a, b in zip(self._off(q, "oa"), self._off(q, "ob")))  # B relativement à A
                    return self._json(_add_b(les, state.cmp["suv"], spacing, rel=rel, native=state.cmp.get("native")) if state.cmp else les)
                if u.path == "/exclzone":  # découpes à dessiner sur les vues : bord (mm) et indice z du bas de la tête
                    org = state.organs
                    hz = self._why(vol, org[0] if org is not None else None, q).head_z
                    return self._json({"edge": float(q.get("edge", 5)), "head_z": hz})
                if u.path == "/percist":  # unité (SUL ou repli SUV) et référence hépatique ; les lésions restent dans /lesions
                    org, si = state.organs, state.sul
                    ref, msg = None, ("Référence foie indisponible : pas de CT dans cette séance ; utilisez le seuil manuel." if ctv is None
                                      else "Référence foie : segmentation des organes en cours…" if org is None else "")
                    if org is not None:
                        try:
                            ref = state.liver_ref(suv, org[0], spacing)
                        except Exception as e:
                            return self._json({"error": "Référence foie impossible à calculer : utilisez le seuil manuel."})
                        msg = ref["msg"] if ref else "Référence foie indisponible : foie introuvable ou trop petit ; utilisez le seuil manuel."
                    pool = blood_pool_reference(suv, org[0], spacing, si["factor"]) if org is not None else None
                    return self._json({**si, "ref": ref, "ref_msg": msg, "pool": pool, "computing": ctv is not None and org is None})
                if u.path == "/img":
                    cmap, mode = q.get("cmap", "jet"), q.get("mode", "pet")
                    z = float(q.get("z", 1))
                    if cmap not in CMAPS or mode not in ("pet", "fusion", "ct") or not 1 <= z <= 32:
                        return self.send_error(400)
                    w = 1 / z
                    box = tuple(min(max(float(q.get(k, 0)), 0), 1 - w) for k in ("x0", "y0")) + (w,)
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
                    split = round(min(max(float(q.get("split", 0.5)), 0), 1), 3)
                    b = (cmpd["suv"], cmpd["ctv"]) if cmpd else None
                    labels = org[0] if q.get("organs") == "1" and org else None
                    i = (_angle(int(q["i"])) if cmpmode == "a" else 0) if q["view"] == "mip" else int(q["i"])
                    oa, ob = self._off(q, "oa"), self._off(q, "ob")  # décalages manuels de A et de B
                    fmt = "jpg" if q.get("fmt") == "jpg" else "png"  # jpg : défilement ; png : image au repos (sans perte)
                    key = (q["view"], i, float(q["vmax"]), cmap, mode, float(q.get("alpha", 0.6)), box, gen, id(suv), id(ctv),
                           id(labels), cmpmode, split if cmpmode == "swipe" else 0, id(b[0]) if b else 0, oa, ob, fmt)
                    return self._send(cached(key, lambda: render_study(
                        (suv, ctv), b, cmpmode, split, q["view"], int(q["i"]), float(q["vmax"]), cmap, sp, mode,
                        float(q.get("alpha", 0.6)), box, labels, frame, oa, ob, fmt)),
                        "image/jpeg" if fmt == "jpg" else "image/png")
                if u.path == "/organs":
                    org = state.organs
                    nodes = "unavailable" if ctv is None else "ready" if org and state.nodes_of(vol, org[0], compute=False) is not None else "computing"
                    return self._json({"status": "unavailable" if ctv is None else "ready" if org else "computing", "nodes": nodes,
                                       "organes": [dict(id=k, **v) for k, v in (org[1] if org else {}).items()]})
                if u.path == "/nodes":  # ganglions candidats : détection approximative (règles CT + TEP), à vérifier sur les images
                    org = state.organs
                    if ctv is None or org is None:
                        return self._json({"status": "unavailable" if ctv is None else "computing", "nodes": []})
                    try:
                        return self._json({"status": "ready", "nodes": state.nodes_of(vol, org[0])})
                    except Exception as e:
                        return self._json({"error": "Détection des ganglions impossible sur cette séance : le reste de l'analyse reste disponible."})
                if u.path == "/organ_at":
                    org = state.organs
                    if not org:
                        return self._json({})
                    lab = _slice_off(org[0], q["view"], int(q["i"]), self._off(q, "oa"))  # les organes suivent la séance A
                    oid = int(lab[min(lab.shape[0] - 1, max(0, int(float(q["fy"]) * lab.shape[0]))),
                                  min(lab.shape[1] - 1, max(0, int(float(q["fx"]) * lab.shape[1])))])
                    return self._json({"nom": ORGANS[oid][0]} if oid in ORGANS else {})
                if u.path == "/measure":
                    cmpd = state.cmp if q.get("cmp") == "b" else None  # mesure sur la séance B (déjà recalée) ou sur A
                    suv_m, ctv_m = (cmpd["suv"], cmpd["ctv"]) if cmpd else (suv, ctv)
                    frame, sp = (None, spacing) if (cmpd and q["view"] == "mip") else self._mip_source(q, spacing)
                    if frame is False:
                        return self._json({"error": "MIP en cours de calcul : réessayez dans quelques secondes."})
                    return self._json(measure(suv_m, sp, q["view"], int(q["i"]), float(q["fx"]), float(q["fy"]),
                                              float(q.get("pct", 50)), ctv_m, q.get("source", "pet"), float(q.get("tol", 50)), frame,
                                              self._off(q, "ob" if cmpd else "oa")))
                return self.send_error(404)
            except store.Locked:
                return self._locked(u.path)
            except (KeyError, ValueError):
                return self.send_error(400)
            except Exception:  # pas de trace (ni chemin) dans la console ni dans la page : une phrase lisible
                return self._json({"error": "Erreur inattendue du serveur local : réessayez ; si elle persiste, relancez NETScan."}, 500)

        # --- pool de N séances (series.py) ---
        def _srs_post(self, path):
            """POST /srs/add {folder}, /srs/remove {id}, /srs/reset, /srs/ref {id ou null : la plus ancienne}, /srs/retry {id},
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
                        return self._json({"id": se.add(folder)})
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
                        return self._json({"started": state.open(s["folder"], full)})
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

        def _session(self, vol):
            """(organes ou None, date de l'examen, message d'erreur) de la séance courante, pour mesurer aux positions mémorisées."""
            org = state.organs
            if vol[2] is not None and org is None:  # sans organes, l'urine de la vessie et des reins ne serait pas écartée
                return None, None, "Segmentation des organes en cours : réessayez dans quelques secondes."
            date = vol[3].get("Date de l'examen")
            if not date:
                return None, None, "Date de l'examen absente des fichiers DICOM : le suivi en a besoin. Ouvrez une séance qui la contient."
            return (org[0] if org else None), date, None

        def _why(self, vol, labels, q):
            """`petscan.excluder` réglé par la page : edge (mm, défaut 5, 0 = désactivé), head=1 (tête, head_mm si pas de
            cerveau segmenté), bone=1 (moelle osseuse) et spleen=1 (rate), pegfilgrastim."""
            return excluder(vol[0].shape, vol[1], labels, float(q.get("edge", 5)), q.get("head") == "1", q.get("bone") == "1", q.get("spleen") == "1",
                            float(q.get("head_mm", 0)), state._body_of(vol) if q.get("head") == "1" and not float(q.get("head_mm", 0)) and vol[2] is not None else None)

        def _follow(self, vol, key, thr, vmin, q=None):
            """Applique la carte de référence `key` à la séance courante (recalage puis mesure de chaque lésion mémorisée)."""
            m = store.load_map(key)
            if not m:
                return {"error": NO_REF}
            suv, spacing, ctv, patient, folder = vol
            labels, date, err = self._session(vol)
            if err:
                return {"error": err}
            def tick(step, frac=None):  # étape affichée par /fstatus ; point d'annulation coopératif (/cancel?what=follow)
                state.check("follow")
                state.ftask = {"step": step, "progress": frac}

            f = state.follow
            sp_ref = tuple(m.get("spacing") or spacing)
            regrid = not same_grid(sp_ref, spacing)
            if not (f and f["key"] == key and f["vol"] is suv):  # recalage global une seule fois par séance et par référence
                ct_ref = rig = rinfo = None
                if date == m["ref_date"]:
                    shift, score, method = (0, 0, 0), None, "séance de référence"
                else:
                    tick("Lecture du CT de la référence…")
                    ct_ref = (state.ref_ct(m["folder"], lambda p: tick("Lecture du CT de la référence…", p))
                              if ctv is not None and m.get("folder") else None)
                    if ct_ref is not None and regrid:  # CT de référence ramené à l'espacement de cette séance (même origine)
                        ct_ref = resample(ct_ref, sp_ref, spacing, order=1, fill=-1000)
                    if ct_ref is not None:
                        tick("Recalage sur le squelette (CT)…")
                        shift, score = estimate_shift(ct_ref, ctv)
                        tick("Recalage fin (rotation)…")
                        method = "squelette (CT)"
                        rig, rinfo = refine_rigid(ct_ref, ctv, shift, spacing)  # retenue seulement si nettement meilleure
                        rig = rig if rinfo["use"] else None
                    else:  # dossier de référence absent ou sans CT : coordonnées DICOM seules
                        o_ref, o_cur = m.get("origin") or (0, 0, 0), state.origin or (0, 0, 0)
                        shift, score = tuple(round((a - b) / s) for a, b, s in zip(o_ref, o_cur, spacing)), None
                        method = "coordonnées DICOM (CT de référence indisponible)"
                f = {"key": key, "vol": suv, "shift": tuple(int(s) for s in shift), "score": score, "method": method,
                     "ct_ref": ct_ref, "cache": {}, "rigid": rig, "rigid_info": rinfo}
            rows, new, total = track(m, suv, spacing, state.sul["factor"], labels, f["shift"], f["ct_ref"], ctv, thr, vmin, f["cache"],
                                     sp_ref if regrid else None, self._liver_mean(vol, labels), f["rigid"], tick,
                                     why=self._why(vol, labels, q or {}), date=date)
            state.check("follow")  # annulé à la toute fin : le suivi précédent reste en place
            f["rows"], f["date"] = rows, date
            state.follow = f  # seulement une fois complet : une annulation laisse le suivi précédent intact
            # chaque « Appliquer le suivi » refait la capture de chaque lésion à cette date, tout de suite (sans attendre que la page les demande :
            # elle peut avoir changé de séance entre-temps)
            _thumb_put(key, date, {i: thumb_crop(suv, ctv, spacing, r["peak"], r["suv_max"]) for i, r in rows.items() if r}, rows)
            mm, ri = (lambda sp: " × ".join(f"{v:.2f}".replace(".", ",") for v in sp)), f["rigid_info"]
            warn = (f"Grille différente de la référence ({mm(sp_ref)} → {mm(spacing)} mm) : CT de référence rééchantillonné "
                    "(linéaire) pour le recalage et positions converties en mm ; SUV mesurées sur la grille native de cette séance "
                    "(non interpolées), mais SUVmax et volume dépendent de la taille du voxel (volume partiel)") if regrid else None
            return {"warning": warn, "date": date, "ref_date": m["ref_date"], "shift_mm": [round(s * v, 1) for s, v in zip(f["shift"], spacing)],
                    "score": f["score"], "method": f["method"], "unit": state.sul["unit"], "new": new[:NEW_MAX], "new_total": total,
                    "rows": {k: r and {**_vals(r), "peak": r["peak"], "shift": r["shift"]} for k, r in rows.items()},
                    "rigid": ri and {"before": round(ri["before"], 3), "after": round(ri["after"], 3), "applied": f["rigid"] is not None,
                                     "angles": [round(a, 1) for a in ri["angles"]], "shift_mm": [round(v, 1) for v in ri["shift_mm"]]}}

        def _lesions(self, vol, thr, q=None):
            """Points de fixation de la séance A au seuil `thr` (SUV) : organe, indice de pertinence ; sans la séance B.
            q : zones exclues (`_why`) : lésion signalée (champ « exclu ») et non retenue par défaut (valide False)."""
            suv, spacing, ctv = vol[:3]
            org = state.organs  # organes pas encore calculés : pas de champs « organe » ni « physio »
            # `analyze` (1 à 5 s) ne dépend que du volume, du seuil, des organes et du facteur SUL : les réglages de zones exclues ou le
            # volume minimum, qui relancent /lesions à chaque frappe, la réutilisent (copie : les champs ajoutés ensuite ne s'y accumulent pas)
            ck = (id(suv), round(float(thr), 4), id(org[0]) if org is not None else None, state.sul["factor"])
            hit = state._les_cache.get(ck)
            if hit is None:
                hit = analyze(suv, float(np.prod(spacing)) / 1000, thr, spacing, state.sul["factor"], org[0] if org is not None else None)
                state._les_cache = {**dict(list(state._les_cache.items())[-5:]), ck: (suv, org, hit)}  # garde suv et org : leurs id restent valides
                hit = state._les_cache[ck]
            les = [dict(l) for l in hit[2]]
            if org is not None:
                for lesion in les:
                    lesion["organe"] = _organ_at_peak(org[0], spacing, lesion["peak"])
            # indice de pertinence : foie, CT au pic, trajet urétéral (< 20 mm, comme `measure_at`), lésion suivie à ≤ 15 mm
            foie, sp = self._liver_mean(vol, org[0] if org is not None else None), np.array(spacing)
            ure, sui = ureter_paths(org[0], spacing) if org is not None else [], self._suivi(vol, sp)
            nd = state.nodes_of(vol, org[0], compute=False) if org is not None else None  # sans attendre leur calcul
            why = self._why(vol, org[0] if org is not None else None, q or {})
            for lesion in les:
                lesion["exclu"] = why(lesion["peak"])
                if lesion["exclu"]:
                    lesion["valide"] = False
                pmm = np.array(lesion["peak"]) * sp
                lesion["excretion"] = any(_seg_dist(pmm, a, b) < 20 for a, b in ure)
                relevance.annotate(lesion, {"foie": foie, "hu": _hu_at(ctv, lesion["peak"]), "excretion": lesion["excretion"],
                                            "suivi": next((c for p, c in sui if np.linalg.norm(p - pmm) <= 15), None),
                                            **({} if nd is None else {"ganglion": node_at(nd, lesion["peak"], spacing) is not None})})
            return les

        def _liver_mean(self, vol, labels):
            """SUL moyen de la référence foie (indice de pertinence) ; None sans organes ou sans foie exploitable."""
            try:
                ref = labels is not None and state.liver_ref(vol[0], labels, vol[1])
            except Exception:
                ref = None
            return ref["mean"] if ref else None

        def _suivi(self, vol, spacing):
            """Lésions de la carte suivie appliquée à cette séance : [(pic, ctx suivi de l'indice de pertinence)]."""
            f = state.follow
            try:
                m = f and f["vol"] is vol[0] and "rows" in f and store.load_map(f["key"])
            except store.Locked:  # données verrouillées entre-temps : pertinence sans contexte de suivi
                m = None
            if not m:
                return []
            out = []
            for l in m["lesions"]:
                r = f["rows"].get(l["id"])
                if r:
                    n = sum(1 for d, e in m["dates"].items() if d != f["date"] and (e.get("values") or {}).get(l["id"])) + 1
                    out.append((np.array(r["peak"]) * spacing, {"status": l.get("status"), "dates": n,
                                                                "ref": l.get("since", m["ref_date"]) == m["ref_date"]}))
            return out

        def _cond(self, vol, labels):
            """Conditions de la séance enregistrées avec ses mesures (comparabilité des dates) : en-têtes d'acquisition sans
            identité, unité (SUL ou repli SUV) et référence foie (moyenne, écart-type)."""
            try:
                ref = labels is not None and state.liver_ref(vol[0], labels, vol[1])
            except Exception:
                ref = None
            return {"acq": {k: vol[3][k] for k in ("Activité injectée", "Poids", "Incorporation", "Machine") if k in vol[3]},
                    "unit": state.sul["unit"], "liver": {"mean": ref["mean"], "sd": ref["sd"]} if ref else None}

        def _pool_ok(self, m, folder):
            """Séance affichée ET référence de la carte prêtes dans la liste de séances (alignement connu)."""
            se, r = state.series, state.series.ref()
            return r is not None and r["status"] == "ready" and se.displayed(m.get("folder")) is not None and se.displayed(folder) is not None

        def _avis_dates(self, vol, key):
            """(carte `key` ou None, {date: mesures} chronologique) : dates enregistrées, plus cette séance si le suivi y est
            appliqué sans être enregistré (marquée provisoire)."""
            m = store.load_map(key)
            if not m:
                return None, {}
            dates = dict(m["dates"])
            f = getattr(state, "follow", None)  # absent tant qu'aucune séance n'est chargée
            if vol and f and f["key"] == key and f["vol"] is vol[0] and "rows" in f and f["date"] not in dates:
                labels = state.organs[0] if state.organs else None
                dates[f["date"]] = {"values": {k: _vals(r) for k, r in f["rows"].items()}, **self._cond(vol, labels), "provisoire": True,
                                    "spacing": list(vol[1])}  # contrôle de grille de methods.avis appliqué aussi à cette séance
            return m, {d: dates[d] for d in sorted(dates, key=store.date_key)}

        def _avis(self, vol, key):
            """Avis de la méthode choisie pour la carte `key` (voir `_avis_dates`)."""
            m, dates = self._avis_dates(vol, key)
            return methods.avis(m, dates) if m else {"error": NO_REF}

        # --- rapport PDF du suivi (POST /followup.pdf) : construit sans identité à partir de la carte et de l'avis ---
        def _followup_pdf(self, req, vol):
            """(octets du PDF, None) ou (None, message d'erreur)."""
            key = str(req["key"])
            m, dates = self._avis_dates(vol, key)
            if not m:
                return None, NO_REF
            return build_followup_pdf(m, methods.avis(m, dates), self._retro(m, key, dates, vol), self._thumb_sheet(vol, key, _cmap(req), _vmax(req), _view(req))), None

        def _srs_reads(self, m):
            """{date: (séance de la liste, {id: (SUVmax d'affichage à ≤ 12 mm, voxel réduit) ou (None, None)})} : lésions
            retenues de la carte relues dans chaque séance prête de la liste, enregistrée dans la carte ou non (vignettes
            côte à côte de toutes les séances ; `_retro` n'en lit que les dates de la carte). Seulement si la séance de
            référence de la carte (même dossier) est dans la liste : ses positions y sont alors exactes ; sinon {}."""
            se = state.series
            r = se.ref()
            if r is None or r["status"] != "ready" or se.displayed(m.get("folder")) is None:
                return {}
            les = [l for l in m["lesions"] if l.get("status") == "valide" and l.get("vox")]
            out = {}
            for s in se.ready():
                if s["date"] and s["date"] not in out:
                    A, b = se.transform(s)
                    # position exacte quand on la connaît : voxel de l'ajout (seen), ou voxel mémorisé de la carte si c'est la séance de référence
                    # (mesuré sur elle) ; sinon ramené par l'alignement de la liste de séances (approché, à ± quelques mm)
                    is_ref = s["date"] == m["ref_date"] or _same_folder(s["folder"], m.get("folder"))
                    ex = {l["id"]: s["date"] in l.get("seen", {}) or is_ref for l in les}  # position exacte : pas de recherche d'un pic voisin
                    by_date = {x["date"]: x for x in se.ready() if x["date"]}

                    def from_origin(l):  # point d'origine (séance où la lésion est découverte) -> séance visée, par les alignements de la liste
                        o = next((d for d in l.get("seen", {}) if d in by_date), None)
                        if o is None:
                            return A @ np.asarray(se.to_ref(l["vox"], m["folder"])[0], float) + b
                        Ao, bo = se.transform(by_date[o])
                        return A @ np.linalg.solve(Ao, np.asarray(l["seen"][o], float) - bo) + b
                    qs = {l["id"]: np.asarray(l["seen"][s["date"]], float) if s["date"] in l.get("seen", {})
                          else np.asarray(l["vox"], float) if is_ref else from_origin(l) for l in les}
                    out[s["date"]] = (s, {i: (*se.max_at(s, q, 0.1 if ex[i] else 12), q, ex[i]) for i, q in qs.items()})  # (SUVmax, voxel réduit, voxel plein, exact)
            return out

        def _retro(self, m, key, dates, vol):
            """Copie de `dates` (PDF seulement : l'avis reste calculé sur les valeurs enregistrées) où chaque lésion retenue sans
            valeur à une date (ajoutée à la carte après elle, typiquement une nouvelle fixation validée) est relue au même
            point : mesurée en entier si cette date est la séance affichée avec le suivi appliqué, sinon SUVmax d'affichage
            de la séance de la liste à cette date (`_srs_reads`). Valeur relue marquée "retro" (source, courte)."""
            f = getattr(state, "follow", None)
            fr = f["rows"] if vol and f and f["key"] == key and f["vol"] is vol[0] and "rows" in f else {}
            srs = self._srs_reads(m)
            out = {}
            for d, e in dates.items():
                vals = dict(e.get("values") or {})
                for l in m["lesions"]:
                    if l.get("status") != "valide" or l["id"] in vals:  # None enregistré = hors champ : mesuré, pas relu
                        continue
                    v = (srs.get(d, (None, {}))[1].get(l["id"]) or (None,))[0]
                    if fr and f["date"] == d and fr.get(l["id"]):
                        vals[l["id"]] = {**_vals(fr[l["id"]]), "retro": "relue (séance affichée)"}
                    elif v is not None:
                        vals[l["id"]] = {"suv_max": v, "retro": "relue (liste, version réduite)"}
                out[d] = {**e, "values": vals}
            return out

        def _evo(self, vol, p, cmap="hot"):
            """Vignette axiale du point p (voxel de la séance affichée) dans chaque séance prête de la liste, au même point
            anatomique (séance affichée -> référence -> séance, `Series.transform`), fenêtre SUV commune : {items [{id, date,
            ref, displayed, can_show, pos (voxel de la séance), suv_max, png (base64) ou None hors champ}], vmax, exact}."""
            se = state.series
            r = se.ref()
            if r is None or r["status"] != "ready":
                return {"error": "Aucune séance prête dans la liste : ajoutez les dossiers du patient (icône dossier), puis réessayez."}
            pr, exact = se.to_ref(p, vol[4])
            disp, got = se.displayed(vol[4]), []
            for s in se.ready():
                A, b = se.transform(s)
                q = A @ np.asarray(pr, float) + b
                inside = all(-0.5 <= v <= n - 0.5 for v, n in zip(q, s["shape"]))
                v, c = se.max_at(s, q) if inside else (None, None)
                got.append((s, v, c and series_crop(s, c, v)))
            vmax = max([v for _, v, _ in got if v is not None] + [1.0])
            return {"exact": exact, "vmax": vmax, "items": [
                {"id": s["id"], "date": s["date"], "ref": s is r, "displayed": s is disp, "can_show": bool(s["folder"]),
                 "pos": crop and crop["pos"], "suv_max": v,
                 "png": crop and base64.b64encode(thumb_png(crop, "axial", vmax, cmap)).decode()} for s, v, crop in got]}

        # --- vignettes par lésion : grille (lésions retenues × dates) et planche du PDF ---
        def _thumb_grid(self, vol, key):
            """Capte les vignettes de la séance affichée si le suivi de `key` y est appliqué, puis renvoie la grille connue :
            {dates (de la carte + séances captées), lesions [{id, name}], have {date: [ids]}, vmax (fenêtre SUV commune),
            crops {(date, id): recadrage}} ; None si la carte n'existe pas (ses vignettes sont alors oubliées). Les cases
            encore vides des dates de la carte sont remplies depuis la liste de séances quand c'est possible (`_srs_reads`)."""
            m = store.load_map(key)
            with _THUMBS_LOCK:
                if not m:
                    for k in [k for k in _THUMBS if k[0] == key]:
                        del _THUMBS[k]
                    return None
                f = getattr(state, "follow", None)
                if vol and f and f["key"] == key and f["vol"] is vol[0] and "rows" in f:
                    cur = _THUMBS.get((key, f["date"]))
                    if not cur or cur[0] is not f["rows"]:  # nouveau suivi appliqué : nouvelles positions
                        _thumb_put(key, f["date"], {i: thumb_crop(vol[0], vol[2], vol[1], r["peak"], r["suv_max"])
                                                    for i, r in f["rows"].items() if r}, f["rows"])
                got = {d: dict(c) for (k, d), (_, c) in _THUMBS.items() if k == key}
            d0 = vol[3].get("Date de l'examen") if vol else None
            if d0 and not (f and f["key"] == key and f["vol"] is vol[0] and "rows" in f):  # sans suivi : lésions ajoutées depuis cette séance
                for l in m["lesions"]:
                    p = l.get("seen", {}).get(d0) or (l.get("vox") if d0 == m["ref_date"] else None)  # séance de référence : voxel de la carte
                    if p and l.get("status") == "valide" and l["id"] not in got.get(d0, {}):
                        got.setdefault(d0, {})[l["id"]] = thumb_crop(vol[0], vol[2], vol[1], p, float(vol[0][tuple(p)]))
            for d, (s, reads) in self._srs_reads(m).items():  # shortcut: recalculé à chaque appel (cubes de quelques ko), pas de cache
                c = got.setdefault(d, {})
                for i, (v, p, q, exact) in reads.items():
                    if i not in c and p is not None:
                        c[i] = _full_crop(s, q, 0 if exact else 6) or series_crop(s, p, v)
            les = [l for l in m["lesions"] if l.get("status") == "valide"]
            crops = {(d, l["id"]): c[l["id"]] for d, c in got.items() for l in les if l["id"] in c}
            # une SEULE fenêtre SUV pour toutes les vignettes (lésions et dates comparables d'un coup d'œil) : le plus grand SUVmax des recadrages
            gmax = max([c["suv_max"] for c in crops.values()] + [1.0])
            vm = {l["id"]: gmax for l in les}  # "vmaxes" gardé par lésion pour les appelants, identique pour toutes
            return {"dates": sorted(set(m["dates"]) | set(got), key=store.date_key), "lesions": [{"id": l["id"], "name": l["name"]} for l in les],
                    "have": {d: [l["id"] for l in les if l["id"] in c] for d, c in got.items()}, "crops": crops, "vmaxes": vm,
                    "vmax": max([c["suv_max"] for c in crops.values()] + [1.0])}

        def _thumb_sheet(self, vol, key, cmap="hot", vmax=None, view="axial"):
            """Planche du PDF (`export_pdf._thumbs`) : une ligne par lésion, une colonne par date (par blocs de THUMB_MAX dates),
            au plus PDF_LESIONS_MAX lésions."""
            g = self._thumb_grid(vol, key)
            if not g or not g["crops"]:
                return {"note": "Aucune vignette pour cette carte : ouvrez une de ses séances avec le suivi appliqué, ou ajoutez sa "
                                "séance de référence et ses autres séances à la liste des séances."}
            vm = vmax or g["vmax"]  # mêmes vignettes qu'à l'écran : fenêtre SUV du curseur, palette et coupe choisies dans la page
            png = lambda d, l: (d, l["id"]) in g["crops"] and thumb_png(g["crops"][(d, l["id"])], view, vm, cmap)
            les = g["lesions"][:PDF_LESIONS_MAX]
            return {"dates": g["dates"], "vmax": vm, "view": view, "rows": [(l["name"], [png(d, l) or None for d in g["dates"]]) for l in les],
                    "total": len(g["lesions"])}

        # --- sections par séance de l'export PDF (POST /export.pdf, corps `seances` et `lesions`). Sans identité quoi qu'il
        # arrive : rangs, numéros de lésion (L1…), organes segmentés, dates d'examen et nombres, jamais un nom de lésion
        # saisi, un dossier ni un en-tête patient ---
        def _pdf_lesions(self, vol):
            """(seuil, lésions) : le tableau affiché (dernier /lesions de cette séance), sinon recalculé au seuil 2,5."""
            last = getattr(state, "les_last", None)
            return last[1:] if last and last[0] is vol[0] else (2.5, self._lesions(vol, 2.5))

        def _pdf_suivies(self, vol, m, key):
            """Lésions retenues de la carte `m` sur la séance affichée, au format des lignes de /lesions : [(n° L…, lésion ou
            None)]. Position et mesures du suivi appliqué à cette séance, sinon celles de la référence si c'en est la date ;
            None : lésion non localisée sur cette séance (suivi non appliqué, hors champ)."""
            if not m:
                return []
            f = getattr(state, "follow", None)
            rows = f["rows"] if f and f["key"] == key and f["vol"] is vol[0] and "rows" in f else None
            ref = m["dates"][m["ref_date"]]["values"] if vol[3].get("Date de l'examen") == m["ref_date"] else {}
            out = []
            for l in m["lesions"]:
                if l.get("status") != "valide":
                    continue
                r = rows.get(l["id"]) if rows is not None else ref.get(l["id"]) and {**ref[l["id"]], "peak": l["vox"]}
                out.append((l["id"], r and {**r, "mtv_ml": r.get("vol_ml"), "organe": l.get("organe")}))
            return out

        def _pdf_sections(self, vol, seances, mode, ids, rel, cmap="hot"):
            """{sections, total} pour `export_pdf._section` : une section par séance demandée ("a", "b", "d:AAAA-MM-JJ"),
            au plus PDF_SESSIONS_MAX calculées. Lésions choisies par leur pic [z, y, x] (champ `peak` de /lesions)."""
            suv, spacing, ctv, patient = vol[:4]
            thr, les = self._pdf_lesions(vol)
            m, dates, st, lock, key = None, {}, {}, None, None
            try:
                key = store.patient_key(patient)
                m, dates = self._avis_dates(vol, key) if key else (None, {})
                if m:
                    st = {x["date"]: f"{x['libelle']} ({x['statut']})" for x in methods.avis(m, dates).get("details", []) if "date" in x}
                    dates = self._retro(m, key, dates, vol)  # après l'avis : valeurs relues affichées, jamais comptées
            except store.Locked:
                lock = "Carte de suivi non lue : données verrouillées (onglet Données)."
            statut = lambda d: f" · statut : {st[d]}" if d in st else ""
            if mode == "toutes":
                sel = list(enumerate(les, 1))
            elif mode == "suivies":  # lésions retenues de la carte, à leur position dans la séance affichée (n° L…)
                sel = self._pdf_suivies(vol, m, key)
            else:  # pic exact, sinon à 1 voxel près (seuil changé) ; introuvable : ligne « non retrouvée », pas une erreur
                sel = []
                for p in ids if mode != "aucune" else []:
                    near = [k for k, l in enumerate(les, 1) if l["peak"] == p] or \
                           [k for k, l in enumerate(les, 1) if max(abs(a - b) for a, b in zip(l["peak"], p)) <= 1]
                    sel.append((near[0], les[near[0] - 1]) if near else (None, None))
            cut = sel[:PDF_LESIONS_MAX]
            png = lambda s, c, p, v: thumb_png(thumb_crop(s, c, spacing, p, v), "axial", max(v, 1.0), cmap)
            flags = lambda l: list(l.get("flags") or []) + ([f"physio ({l['physio']})"] if l.get("physio") else []) + \
                (["excrétion possible"] if l.get("excretion") else [])
            row = lambda k, l: {"n": k, "loc": l.get("organe"), "suv_max": l["suv_max"], "sul_peak": l.get("sul_peak"), "vol_ml": l["mtv_ml"],
                                "pertinence": l.get("pertinence"), "classe": l.get("pertinence_classe"), "flags": flags(l)}
            gone = lambda k: {"n": k or "—", "absente": True,  # k : n° L… d'une lésion suivie non localisée sur la séance affichée
                              **({"why": "lésion suivie non localisée (suivi non appliqué à la séance affichée)"} if k else {})}
            out = []
            for sid in seances[:PDF_SESSIONS_MAX]:
                if sid == "a":
                    d = patient.get("Date de l'examen") or "—"
                    out.append({"titre": f"Séance A (affichée) · {d}", "col": d, "total": len(sel), "thumbs": "coupe axiale au pic, fenêtre SUV 0 → SUVmax",
                                "resume": f"SUVmax {_f2(float(suv.max()))} · {len(les)} point(s) de fixation ≥ {_f2(thr)} SUV{statut(d)}",
                                "rows": None if mode == "aucune" else [gone(k) if l is None else {**row(k, l), "png": png(suv, ctv, l["peak"], l["suv_max"])}
                                                                       for k, l in cut]})
                elif sid == "b":
                    cb = state.cmp
                    if not cb:
                        out.append({"titre": "Séance B", "resume": "Séance B non chargée : section vide.", "rows": None})
                        continue
                    d = (cb.get("patient") or {}).get("Date de l'examen") or "—"
                    rows = None
                    if mode != "aucune":  # lésions de A relues dans B (max à ≤ 12 mm du même point, `_add_b`)
                        rows = []
                        for k, l in cut:
                            if l is None:
                                rows.append(gone(k))
                                continue
                            sb = _add_b([{"peak": l["peak"], "suv_max": l["suv_max"]}], cb["suv"], spacing, rel=rel, native=cb.get("native"))[0]["suv_b"]
                            rows.append({"n": k, "loc": l.get("organe"), "suv_max": sb, "delta": (sb - l["suv_max"]) / l["suv_max"] * 100 if l["suv_max"] >= 0.5 else None,
                                         "png": png(cb["suv"], cb["ctv"], [p + r for p, r in zip(l["peak"], rel)], sb)})
                    out.append({"titre": f"Séance B (comparaison) · {d}", "col": f"B {d}", "rows": rows, "total": len(sel), "thumbs": "coupe axiale de B au point de A",
                                "resume": f"SUVmax {_f2(float(cb['suv'].max()))}{statut(d)} ; lésions de A relues dans B : SUVmax à ≤ 12 mm du "
                                          "même point (recalage par translation), SULpeak et volume non mesurés"})
                elif sid.startswith("s:"):  # séance de la liste (series.py) : lésions de A relues au même point aligné
                    se = state.series
                    s, ref = se.get(sid[2:]), se.ref()
                    if s is None or s["status"] != "ready" or ref is None or ref["status"] != "ready":
                        out.append({"titre": "Séance de la liste", "resume": "Séance absente de la liste ou pas encore chargée : section vide.", "rows": None})
                        continue
                    d, a = s["date"] or "—", s["align"] if s["align"] and s["align"].get("ref") == ref["id"] else {}
                    al = ("référence de la liste" if s is ref else f"alignée sur la référence (corrélation du squelette {_f2(a['score'])})"
                          if a.get("status") == "aligned" else "non alignée sur la référence (affichée sans décalage)")
                    rows = None
                    if mode != "aucune":
                        rows, (A, bb) = [], se.transform(s)
                        for k, l in cut:
                            if l is None:
                                rows.append(gone(k))
                                continue
                            v, c = se.max_at(s, A @ np.asarray(se.to_ref(l["peak"], vol[4])[0], float) + bb)
                            rows.append({"n": k, "loc": l.get("organe"), "suv_max": v, "png": c and series_thumb(s, c, v),
                                         "delta": (v - l["suv_max"]) / l["suv_max"] * 100 if v is not None and l["suv_max"] >= 0.5 else None})
                    out.append({"titre": f"Séance du {d} (liste des séances)" + (" · référence" if s is ref else ""), "col": f"{d} (liste)",
                                "rows": rows, "total": len(sel),
                                "thumbs": "coupe axiale de la séance au point aligné (version réduite)",
                                "resume": f"SUVmax {_f2(s['suv_max'])} · {al}{statut(d)} ; lésions de A relues au même point aligné : SUVmax "
                                          "d'affichage à ≤ 12 mm (version réduite, ± 0,1 SUV), SULpeak et volume non mesurés"
                                          + ("" if se.displayed(vol[4]) else " ; ⚠ séance affichée absente de la liste : positions approchées")})
                else:
                    d = "/".join(reversed(sid[2:].split("-")))  # AAAA-MM-JJ -> JJ/MM/AAAA (clés de la carte)
                    if lock or d not in dates:
                        out.append({"titre": f"Date {d}", "resume": lock or "Date absente de la carte de suivi de ce patient : section vide.", "rows": None})
                        continue
                    vals, g = dates[d].get("values") or {}, self._thumb_grid(vol, key) or {"crops": {}, "vmax": 1.0}
                    les_m = [l for l in m["lesions"] if vals.get(l["id"])]
                    rows = None if mode == "aucune" else [
                        {"n": l["id"], "loc": l.get("organe"), "suv_max": vals[l["id"]].get("suv_max"), "sul_peak": vals[l["id"]].get("sul_peak"),
                         "vol_ml": vals[l["id"]].get("vol_ml"),
                         "flags": (vals[l["id"]].get("flags") or []) + ([vals[l["id"]]["retro"]] if vals[l["id"]].get("retro") else []),
                         "png": thumb_png(g["crops"][(d, l["id"])], "axial", g.get("vmaxes", {}).get(l["id"], g["vmax"]), cmap) if (d, l["id"]) in g["crops"] else None} for l in les_m]
                    out.append({"titre": f"Date {d} · carte de suivi" + (" (référence)" if d == m["ref_date"] else "") + (" *" if dates[d].get("provisoire") else ""),
                                "col": d,
                                "resume": f"{len(les_m)} lésion(s) suivie(s) mesurée(s) · SUVmax {_f2(max([vals[l['id']]['suv_max'] for l in les_m], default=None))}"
                                          f"{statut(d)} ; toutes les lésions de la carte (n° L…), valeurs enregistrées",
                                "rows": rows, "total": len(les_m), "thumbs": "coupe axiale, fenêtre SUV commune" if any(r["png"] for r in rows or []) else None,
                                "thumbs_note": "Vignette non disponible pour cette date (séance non ouverte avec le suivi appliqué depuis le lancement)."})
            return {"sections": out, "total": len(seances)}

        def _ref_post(self, path, req, vol):
            """Carte de référence : définition (/ref/define), modification (/ref/update), ajout d'une date (/ref/record)."""
            suv, spacing, ctv, patient, folder = vol
            if path == "/ref/update" and req.get("op") == "method":  # type de cancer + méthode, mémorisés avec le patient
                m = store.load_map(req["key"])
                if not m:
                    return {"error": NO_REF}
                m["analyse"] = methods.choose(req["cancer"], req["methode"])
                store.save_map(req["key"], m)
                return {"ok": True}
            labels, date, err = self._session(vol)
            if err:
                return {"error": err}
            ure = ureter_paths(labels, spacing) if labels is not None else []
            meas = lambda vox: _with_ct(measure_at(suv, spacing, vox, state.sul["factor"], labels, ure), ctv, spacing)
            organ = lambda p: _organ_at_peak(labels, spacing, p) if labels is not None else None
            text = lambda v: str(v or "")[:200]
            # drapeau ganglion automatique : ganglion candidat déjà calculé à ≤ 10 mm (le choix manuel prime, `mark_node`)
            nd = state.nodes_of(vol, labels, compute=False) if labels is not None else None
            node = lambda les, p: mark_node(les, node_at(nd, p, spacing))
            if path == "/ref/define":
                key = store.patient_key(patient, create=True)
                if not key:
                    return {"error": "Identifiant du patient absent des fichiers DICOM : impossible de créer une référence pour cette séance."}
                if store.load_map(key) and not req.get("replace"):
                    return {"exists": True}
                lesions, values, crops = [], {}, {}
                for v in req["lesions"]:
                    r = meas(v["vox"])
                    if r is None:
                        continue
                    lid = f"L{len(lesions) + 1}"
                    lesions.append({"id": lid, "name": text(v.get("name")) or lid, "note": "", "status": "a_valider" if req.get("pending") else "valide", "vox": r["peak"],
                                    "mm": to_mm(r["peak"], state.origin, spacing), "organe": organ(r["peak"]), "since": date,
                                    "seen": {date: [int(c) for c in r["peak"]]}})  # seen : voxel exact de la séance où la lésion est découverte
                    node(lesions[-1], r["peak"])
                    values[lid] = _vals(r)
                    crops[lid] = thumb_crop(suv, ctv, spacing, r["peak"], r["suv_max"])
                store.save_map(key, {"version": 1, "ref_date": date, "folder": folder, "origin": list(state.origin or (0, 0, 0)),
                                     "spacing": list(spacing), "unit": state.sul["unit"], "lesions": lesions,
                                     "dates": {date: {"values": values, **self._cond(vol, labels)}}})
                _thumb_put(key, date, crops, "ref", reset=True)  # carte (re)créée : vignettes de l'ancienne oubliées
                state.follow = None
                return {"key": key, "n": len(lesions)}
            key = req["key"]
            m = store.load_map(key)
            if not m:
                return {"error": NO_REF}
            f = state.follow
            followed = f and f["key"] == key and f["vol"] is suv and "rows" in f
            if path == "/ref/record":
                if not followed:
                    return {"error": "Suivi pas encore appliqué à cette séance : cliquez d'abord sur « Appliquer le suivi »."}
                m["dates"][date] = {"shift": list(f["shift"]), "score": f["score"], "spacing": list(spacing), "values": {k: _vals(r) for k, r in f["rows"].items()},
                                 **self._cond(vol, labels)}
                for l in m["lesions"]:
                    if f["rows"].get(l["id"]):
                        node(l, f["rows"][l["id"]]["peak"])
            elif req["op"] == "add":  # point courant de la séance affichée (clic, ou nouvelle fixation validée)
                cur = [int(v) for v in req["vox"]]
                lid = f"L{1 + max([int(l['id'][1:]) for l in m['lesions']] or [0])}"
                # pending : lésion à valider avant « Appliquer le suivi » (comptée par aucun avis tant qu'elle n'est pas « valide »)
                les = {"id": lid, "name": text(req.get("name")) or lid, "note": "", "status": "a_valider" if req.get("pending") else "valide",
                       "organe": organ(cur), "since": date, "seen": {date: cur}}  # seen : voxel exact dans la séance d'où la lésion est ajoutée (vignette fidèle)
                node(les, cur)
                if date == m["ref_date"]:
                    r = meas(cur)
                    if r is None:
                        return {"error": "Point hors de l'image : cliquez dans le volume, puis réessayez."}
                    les["vox"] = r["peak"]
                    m["dates"][date]["values"][lid] = _vals(r)
                    _thumb_put(key, date, {lid: thumb_crop(suv, ctv, spacing, r["peak"], r["suv_max"])})
                elif followed:  # ramené dans le repère de la référence par le recalage global/rigide (sans raffinement local : il décalait de ~17 mm)
                    p = [c - s for c, s in zip(cur, f["shift"])]
                    d = rigid_shift(f.get("rigid"), f["shift"], p)
                    les["vox"] = [int(round((c - s) * b / a)) for c, s, a, b in zip(cur, d, m.get("spacing") or spacing, spacing)]
                elif self._pool_ok(m, folder):  # sans suivi appliqué : position ramenée à la référence par l'alignement de la liste de séances
                    les["vox"] = state.series.to_ref(cur, folder)[0]
                else:
                    return {"error": "Suivi pas encore appliqué à cette séance : ajoutez-la à la liste des séances (la référence du patient doit y être), ou appliquez le suivi."}
                les["mm"] = to_mm(les["vox"], m.get("origin"), m.get("spacing") or spacing)
                m["lesions"].append(les)
                seen = meas(cur)  # mesure au point, rendue à la page : la liste affiche tout de suite l'info de la séance d'où l'ajout est fait
                store.save_map(key, m)
                return {"ok": True, **({"measure": {**_vals(seen), "peak": seen["peak"]}} if seen else {})}
            elif req["op"] == "pe_non_cible":  # RECIST : progression sans équivoque des non-cibles, jugée par le lecteur
                m["dates"][req["date"]]["pe_non_cible"] = bool(req["value"])
            else:
                les = {l["id"]: l for l in m["lesions"]}[req["id"]]
                if req["op"] == "remove":
                    m["lesions"].remove(les)
                    for d in m["dates"].values():
                        d["values"].pop(les["id"], None)
                elif req["op"] == "status" and req["status"] in ("valide", "exclu"):
                    les["status"] = req["status"]
                elif req["op"] == "ganglion":  # RECIST : ganglion mesuré au petit axe (aucun organe « ganglion » segmenté)
                    les["ganglion"], les["ganglion_manuel"] = bool(req["value"]), True  # choix manuel : prime sur la détection
                    les.pop("ganglion_auto", None)
                elif req["op"] in ("name", "note"):
                    les[req["op"]] = text(req["value"])
                else:
                    raise ValueError("opération inconnue")
            store.save_map(key, m)
            return {"ok": True}

        def do_POST(self):
            if not self._allowed(True):
                return self.send_error(403)
            path = urlparse(self.path).path
            if path == "/restart":  # build interne seulement : le serveur se relance, la page se recharge quand il répond de nouveau
                if not DEV:
                    return self.send_error(404)
                self._json({"ok": True})
                threading.Timer(0.5, _restart).start()
                return
            if path.startswith("/secu/"):  # chiffrement / verrou : sans volume chargé
                return self._secu_post(path)
            if path.startswith("/srs/"):  # liste de N séances : sans volume chargé (la première ajoutée devient la séance affichée)
                return self._srs_post(path)
            if path.startswith("/ref/") and not store.session_ok(self._token()):
                return self._locked()
            if path == "/followup.pdf":  # ne demande pas de volume chargé : la carte et l'avis suffisent ; protégé par le verrou comme /avis
                if not store.session_ok(self._token()):
                    return self._locked()
                try:
                    n = int(self.headers.get("Content-Length", 0))
                    if not 0 < n <= 10_000:
                        return self._json({"error": BAD_REQUEST}, 400)
                    pdf, err = self._followup_pdf(json.loads(self.rfile.read(n)), state.vol)
                except (KeyError, ValueError, TypeError, AttributeError):
                    return self._json({"error": BAD_REQUEST}, 400)
                except Exception as e:  # pas de trace (ni chemin) dans la console : un message pour la page
                    return self._json({"error": "Rapport impossible à construire : réappliquez le suivi, puis réessayez."}, 500)
                if err:
                    return self._json({"error": err}, 404)
                return self._send(pdf, "application/pdf", extra={"Content-Disposition": 'attachment; filename="suivi.pdf"'})
            if path not in ("/export.pdf", "/ref/define", "/ref/update", "/ref/record"):
                return self.send_error(404)
            vol = state.vol
            if vol is None:
                return self._json({"error": NO_VOLUME}, 503)
            suv, spacing, ctv, patient, folder = vol
            try:
                n = int(self.headers.get("Content-Length", 0))
                if not 0 < n <= 2_000_000:
                    return self._json({"error": "Requête trop volumineuse : retirez des mesures, puis réessayez."}, 413)
                req = json.loads(self.rfile.read(n))
                if path != "/export.pdf":
                    return self._json(self._ref_post(path, req, vol))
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
                labels = org[0] if st.get("organs") and org else None  # surcouche d'organes comme à l'écran
                cmpd = state.cmp  # comparaison de séances : le PDF reproduit l'affichage (A, B, curseur ou différence)
                cm = st.get("cmp") if cmpd and st.get("cmp") in ("a", "b", "swipe", "diff") else "a"
                split, b = float(st.get("split", 0.5)), ((cmpd["suv"], cmpd["ctv"]) if cmpd else None)
                oa, ob = (tuple(int(c) for c in st.get(k, (0, 0, 0))) for k in ("oa", "ob"))  # décalages manuels affichés
                opts = pdf_options(req)  # sections par séance demandées (None : page des coupes seule, comme avant)
                anon = req.get("sans_identite", st.get("sans_identite", True))
                if not isinstance(anon, bool):
                    raise ValueError("sans_identite")
                pdf = build_pdf(lambda view, i, vmax, cmap, mode, alpha, box:
                                render_study((suv, ctv), b, cm, split, view, i, vmax, cmap, spacing, mode, alpha, box, labels,
                                             None, oa, ob),
                                suv.shape, {**st, "sans_identite": anon}, req.get("patient") or {},
                                opts and self._pdf_sections(vol, *opts, tuple(y - x for x, y in zip(oa, ob)), st["cmap"]))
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
            return self._json({"error": "Données verrouillées : saisissez la phrase secrète dans l'onglet Données, puis réessayez.", "locked": True}, 423)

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
    ap.add_argument("--cache-mb", type=int, default=CACHE_MB, help="taille du cache d'images rendues, en Mo (défaut 1024)")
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
    _SERVER = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(state))
    _SERVER.serve_forever()


if __name__ == "__main__":
    multiprocessing.freeze_support()  # application packagée : les processus de lecture DICOM relancent l'exécutable
    main()
