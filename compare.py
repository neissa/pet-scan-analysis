"""Recalage de deux séances d'un même patient (positions sur la table différentes).
Translation entière estimée par corrélation croisée (FFT) du squelette vu au CT, puis en option (`refine_rigid`) petite rotation
rigide et translation sous-voxel ; pas de déformation.
Grilles d'espacements différents : `resample` ramène un volume sur l'espacement de l'autre avant le recalage."""
import warnings
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from scipy import ndimage, optimize
from scipy.signal import fftconvolve

from organs import _body

# SciPy < 1.10 avertit à chaque affine_transform à matrice diagonale (1-D), usage voulu ici et dans viewer.py ; filtre global (thread-safe, contrairement à catch_warnings)
warnings.filterwarnings("ignore", message="The behavior of affine_transform with a 1-D array", category=UserWarning)


def _bone(ct, step):
    """Squelette (os dans le corps, sans la table) sur une grille réduite, légèrement flouté pour une corrélation plus robuste."""
    c = ct[::step, ::step, ::step]
    return ndimage.gaussian_filter((_body(c) & (c > 250)).astype(np.float32), 1.0)


def estimate_shift(ct_a, ct_b, step=2):
    """Décalage entier d = (dz, dy, dx) en voxels tel que b[z+dz, y+dy, x+dx] ≈ a[z, y, x], et un score de 0 à 1
    (corrélation normalisée du squelette ; un bon recalage dépasse nettement 0,3). Précision : `step` voxels."""
    with ThreadPoolExecutor(2) as ex:  # scipy libère le GIL : les deux squelettes se calculent en même temps
        fa, fb = ex.map(lambda c: _bone(c, step), (ct_a, ct_b))
    corr = fftconvolve(fa, fb[::-1, ::-1, ::-1], mode="full")
    k = np.unravel_index(int(np.argmax(corr)), corr.shape)
    d = tuple((n - 1 - i) * step for n, i in zip(fb.shape, k))
    score = float(corr[k] / np.sqrt((fa ** 2).sum() * (fb ** 2).sum() or 1.0))
    return d, score


def shift_volume(vol, d, shape, fill=0):
    """Volume de forme `shape` tel que out[z, y, x] = vol[z+dz, y+dy, x+dx] ; `fill` hors du volume d'origine."""
    out = np.full(shape, fill, vol.dtype)
    dst, src = [], []
    for n_out, n_src, k in zip(shape, vol.shape, d):
        a, b = max(0, -k), min(n_out, n_src - k)  # indices de sortie dont la source existe
        if b <= a:
            return out
        dst.append(slice(a, b))
        src.append(slice(a + k, b + k))
    out[tuple(dst)] = vol[tuple(src)]
    return out


def same_grid(sp_a, sp_b, tol=0.005):
    """Espacements égaux à tol près (relatif) : pas de rééchantillonnage (1,37 contre 1,35 mm dérive déjà de 4 voxels sur 300)."""
    return all(abs(a - b) <= tol * a for a, b in zip(sp_a, sp_b))


def resample(vol, spacing, new_spacing, order=1, fill=0):
    """Volume sur une grille de même origine (centre du voxel 0, position DICOM inchangée) et d'espacement new_spacing (mm),
    couvrant la même étendue : out[i] = vol(i * new_spacing / spacing). order 1 = linéaire (TEP, CT), 0 = plus proche voisin
    (étiquettes) ; fill hors du volume. Indice de grille d'origine v -> nouvelle grille v * spacing / new_spacing."""
    r = [t / s for s, t in zip(spacing, new_spacing)]
    shape = tuple(int(np.floor((n - 1) / k + 1e-6)) + 1 for n, k in zip(vol.shape, r))
    return ndimage.affine_transform(vol, r, output_shape=shape, order=order, mode="constant", cval=fill)


def _crop(vol, lo, hi, fill):
    """vol[lo:hi] par axe, les indices hors du volume étant remplis avec `fill` (pas d'indices négatifs interprétés)."""
    out = np.full(tuple(h - l for l, h in zip(lo, hi)), fill, vol.dtype)
    src = tuple(slice(max(0, l), min(n, h)) for l, h, n in zip(lo, hi, vol.shape))
    dst = tuple(slice(s.start - l, s.stop - l) for s, l in zip(src, lo))
    if all(s.stop > s.start for s in src):
        out[dst] = vol[src]
    return out


def refine_shift(ct_a, ct_b, da=(0, 0, 0), db=(0, 0, 0), center=None, half=None, step=2, margin=10):
    """Alignement fin automatique de B sur A, en partant des décalages manuels actuels da (A) et db (B), en voxels
    (convention de `shift_volume`). Retourne e = (ez, ey, ex) à ajouter à db, et le score (0 à 1).
    center, half : zone locale (centre et demi-taille en voxels, par axe) ; None = volume entier.
    step : pas de la grille de calcul ; margin : amplitude de recherche en pas (±margin*step voxels autour de db),
    un entier ou un par axe.
    Corrélation normalisée du squelette (les os d'une séance sur l'autre) ; B est cherchée autour de la zone de A.
    Pas d'os dans la zone de A ou de B : ((0, 0, 0), 0.0), rien ne bouge."""
    margin = tuple(int(m) for m in np.broadcast_to(margin, 3))
    pad = tuple(m * step for m in margin)
    if center is None:  # volume entier
        shape = ct_a.shape
        lo, hi = (0, 0, 0), shape
    else:               # zone locale : on ne calcule le squelette que dans cette zone (et la marge de recherche autour pour B)
        lo = tuple(max(0, c - h) for c, h in zip(center, half))
        hi = tuple(min(n, c + h + 1) for c, h, n in zip(center, half, ct_a.shape))
    # volumes affichés = ct[q + d] ; _crop lit directement la zone voulue, sans copier le volume entier
    ha = _bone(_crop(ct_a, [l + d for l, d in zip(lo, da)], [h + d for h, d in zip(hi, da)], -1000), step)
    hb = _bone(_crop(ct_b, [l - p + d for l, p, d in zip(lo, pad, db)], [h + p + d for h, p, d in zip(hi, pad, db)], -1000), step)
    corr = fftconvolve(hb, ha[::-1, ::-1, ::-1], mode="valid")
    energy = np.maximum(fftconvolve(hb * hb, np.ones_like(ha), mode="valid"), 0)  # énergie de B sous chaque position (jamais < 0 : arrondi FFT)
    ncc = corr / np.sqrt(energy * float((ha * ha).sum()) + 1e-6)
    ncc[energy < 0.05 * energy.max()] = 0  # positions où B est presque vide : pas de verdict
    k = np.unravel_index(int(np.argmax(ncc)), ncc.shape)
    if ncc[k] < 1e-3:  # aucun os commun (0, ou bruit d'arrondi de la FFT) : la position du maximum n'a pas de sens
        return (0, 0, 0), 0.0
    return tuple(int(i - m) * step for i, m in zip(k, margin)), float(ncc[k])


def _soft_bone(ct, step, spline=True):
    """Comme `_bone`, mais rampe 150 -> 350 HU au lieu d'un seuil : garde le volume partiel des bords, donc l'information
    sous-voxel (un masque binaire ne bouge que par voxels entiers). Spline cubique préfiltrée, pour `map_coordinates`
    (seulement si spline : le volume qui sert de référence n'en a pas besoin)."""
    c = ct[::step, ::step, ::step]
    f = ndimage.gaussian_filter(_body(c) * np.clip((c.astype(np.float32) - 150) / 200, 0, 1), 1.0)
    return f, (ndimage.spline_filter(f, order=3) if spline else None)


def _rot(angles):
    """Rotation (repère mm, axes z, y, x) composée de rotations de angles = (az, ay, ax) degrés autour des axes z (plan axial),
    y (plan coronal) et x (plan sagittal)."""
    cz, cy, cx = np.cos(np.radians(angles))
    sz, sy, sx = np.sin(np.radians(angles))
    rz = np.array([[1, 0, 0], [0, cz, -sz], [0, sz, cz]])
    ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    rx = np.array([[cx, -sx, 0], [sx, cx, 0], [0, 0, 1]])
    return rz @ ry @ rx


def rigid_matrix(angles, t_mm, spacing, center):
    """(M, off) en voxels tels que le point p de A (indices z, y, x) correspond au point M p + off de B : rotation `angles`
    (degrés, `_rot`) autour de `center` (voxels de A) suivie de la translation t_mm (mm). Sans rotation : M = I,
    off = t_mm / spacing (convention de `shift_volume` : b[p + d] ≈ a[p])."""
    s = np.asarray(spacing, float)
    m = _rot(angles) * (s[None, :] / s[:, None])  # S⁻¹ R S : la rotation est physique (mm), pas en indices
    c = np.asarray(center, float)
    return m, c + np.asarray(t_mm, float) / s - m @ c


def refine_rigid(ct_a, ct_b, shift, spacing, max_deg=10.0, max_mm=15.0, levels_mm=(8.0, 4.0), max_points=60000, gain=0.03):
    """Raffinement du recalage entier `shift` (voxels, `estimate_shift`) par une petite rotation rigide (|angle| <= max_deg
    autour de chaque axe) et une translation sous-voxel (à ±max_mm du décalage entier), en maximisant la corrélation du
    squelette (Powell borné, grille grossière puis fine : pas de levels_mm, au plus max_points voxels d'os de A échantillonnés).
    Les deux CT ont le même espacement `spacing`. Retourne ((M, off), info) : M, off comme `rigid_matrix` ; info = {before,
    after (corrélations sur la grille fine, décalage entier puis transformation trouvée), angles (degrés), shift_mm (translation
    au centre de l'os de A), use (gain >= `gain` et solution à l'intérieur des bornes)}."""
    s = np.asarray(spacing, float)
    t0 = np.asarray(shift, float) * s
    levels = []
    ks = [max(1, int(round(mm / s.min()))) for mm in levels_mm]
    with ThreadPoolExecutor(2 * len(ks)) as ex:  # les squelettes de A et de B, à chaque niveau, sont indépendants
        fut = [(ex.submit(_soft_bone, ct_a, k, False), ex.submit(_soft_bone, ct_b, k)) for k in ks]
        soft = [(a.result(), b.result()) for a, b in fut]
    for k, ((fa, _), (fb, cb)) in zip(ks, soft):
        pts = np.argwhere(fa > 0.05)
        n = max(1, -(-len(pts) // max_points))  # sous-échantillonnage régulier des voxels d'os : coût borné
        pts = pts[::n]
        w = fa[tuple(pts.T)]
        norm = np.sqrt(float((fa ** 2).sum()) * float((fb ** 2).sum())) / n or 1.0  # / n : la somme ne porte que sur un point sur n
        levels.append((k, cb, pts * k, w, norm))
    _, _, pts_full, w, _ = levels[-1]
    center = (pts_full * w[:, None]).sum(0) / w.sum() if w.size else (np.array(ct_a.shape) - 1) / 2

    def score(x, lev):
        k, fb, pts, w, norm = lev
        m, off = rigid_matrix(x[:3], x[3:], s, center)
        vals = ndimage.map_coordinates(fb, ((pts @ m.T + off) / k).T, order=3, mode="constant", cval=0.0, prefilter=False)
        return float(w @ vals) / norm

    x = np.concatenate([np.zeros(3), t0])
    before = score(x, levels[-1])
    info = {"before": before, "after": before, "angles": [0.0] * 3, "shift_mm": [float(v) for v in t0], "use": False}
    if not w.size:  # pas d'os : décalage entier inchangé
        return rigid_matrix(x[:3], x[3:], s, center), info
    bounds = [(-max_deg, max_deg)] * 3 + [(v - max_mm, v + max_mm) for v in t0]
    for lev in levels:
        x = optimize.minimize(lambda p: -score(p, lev), x, method="Powell", bounds=bounds,
                              options={"xtol": 0.05, "ftol": 1e-4}).x
    after = score(x, levels[-1])
    inside = all(lo + 0.02 * (hi - lo) < v < hi - 0.02 * (hi - lo) for v, (lo, hi) in zip(x, bounds))  # pas collée à une borne
    info.update(after=after, angles=[float(v) for v in x[:3]], shift_mm=[float(v) for v in x[3:]],
                use=bool(after - before >= gain and inside))
    return rigid_matrix(x[:3], x[3:], s, center), info
