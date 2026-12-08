"""Vignettes par lésion : recadrages TEP/CT autour de chaque lésion suivie (rendu PNG dans viewer.thumb_png).

Extrait de viewer.py. Captés quand le suivi est appliqué à la séance affichée, quand la carte est créée ou complétée depuis elle,
et tirés des séances de la liste ou du cache disque de volumes complets. En mémoire seulement, jamais sur disque."""
import os
import threading
from collections import OrderedDict

import numpy as np

import calc_cache
from render import thumb_png
from series import CT_LO, CT_STEP, SUV_STEP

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


def thumb_crop(suv, ctv, spacing, peak, suv_max, date=None):
    """Coupes axiale, coronale et sagittale (1 voxel d'épaisseur) d'un cube de ±THUMB_MM centré sur le pic, complété hors du volume
    (TEP 0, CT −1000) : le pic reste au centre. Quelques dizaines de ko. suv_max (SUVmax de la lésion à cette date) et
    date sont écrits sur la vignette (`thumb_png`)."""
    n = [max(1, round(THUMB_MM / s)) for s in spacing]

    def cut(v, axis, fill):
        if v is None:
            return None
        sl = tuple(slice(p, p + 1) if a == axis else slice(max(0, p - k), p + k + 1) for a, (p, k) in enumerate(zip(peak, n)))
        pad = [(0, 0) if a == axis else (max(0, k - p), max(0, p + k + 1 - v.shape[a])) for a, (p, k) in enumerate(zip(peak, n))]
        return np.pad(v[sl], pad, constant_values=fill)

    return {"axial": (cut(suv, 0, 0), cut(ctv, 0, -1000)), "coronal": (cut(suv, 1, 0), cut(ctv, 1, -1000)),
            "sagittal": (cut(suv, 2, 0), cut(ctv, 2, -1000)),
            "spacing": tuple(spacing), "suv_max": None if suv_max is None else float(suv_max), "pos": [int(v) for v in peak], "date": date}  # pos : centre, voxel de la séance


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
        return thumb_crop(suv, z["ct"], sp, peak, float(win.max()), s.get("date"))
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
    return {**thumb_crop(suv, ct, sp, [a - l for a, l in zip(c, lo)], vmax, s.get("date")), "pos": [int(a * s["k"] + s["k"] // 2) for a in c]}


def series_thumb(s, c, vmax):
    """Vignette axiale (`thumb_png`) d'une séance de la liste autour du voxel réduit c."""
    return thumb_png(series_crop(s, c, vmax), "axial", max(vmax, 1.0))
