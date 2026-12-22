"""Rendu des coupes, MIP et vignettes : fonctions pures sur des tableaux numpy, sans état ni serveur."""
import io
import weakref
from concurrent.futures import ThreadPoolExecutor

import matplotlib
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

from organs import BONES, ORGANS
from petscan import measure_region, measure_tolerance

AXIS = {"axial": 0, "coronal": 1, "sagittal": 2}


CMAPS = {"hot", "jet", "gray_r", "bwr"}  # bwr : échelle divergente de la différence entre séances


def bar(cmap):
    """Dégradé 0 -> vmax, pour la légende."""
    buf = io.BytesIO()
    plt.imsave(buf, np.linspace(0, 1, 256)[None, :], cmap=cmap, format="png")
    return buf.getvalue()


UP = 2  # sur-échantillonnage (le navigateur réduit ensuite : plus net qu'un agrandissement)
ROWCOL = {"axial": (1, 2), "coronal": (0, 2), "sagittal": (0, 1), "mip": (0, 2)}  # axes (ligne, colonne)


_FRONT = {}  # {id(volume): (référence faible, MIP de face)} : oublié avec son volume


def _front(vol):
    """MIP de face du volume (z, x), projeté une seule fois : un volume affiché n'est jamais modifié en place."""
    k = id(vol)
    hit = _FRONT.get(k)
    if hit is None or hit[0]() is not vol:
        hit = _FRONT[k] = (weakref.ref(vol, lambda _: _FRONT.pop(k, None)), vol.max(axis=1))
    return hit[1]


def _slice(vol, view, i):
    if view == "mip":
        return _front(vol)[::-1]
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
        return _shift2d(_front(vol), off[0], off[2], fill)[::-1]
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


def _organs_overlay(rgb, lab, names=ORGANS):
    """Teinte translucide + contour de chaque organe (rgb : float32 en 0..255 ; lab : étiquettes de la même taille)."""
    for oid, box in enumerate(ndimage.find_objects(lab), 1):  # chaque organe dans sa boîte englobante, pas dans l'image entière
        if box and oid in names:
            col = np.array(matplotlib.colors.to_rgb(names[oid][1]), np.float32) * 255
            m, part = lab[box] == oid, rgb[box]  # part : vue de rgb
            part[m] = 0.72 * part[m] + 0.28 * col
            part[m & ~ndimage.binary_erosion(m, iterations=2)] = col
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
        # fenêtre vide ou nulle partout : le point n'est pas couvert par B (hors champ), ce n'est pas une fixation éteinte
        sb = float(win.max()) if win.size and win.max() > 0 else None
        lesion["suv_b"] = sb
        lesion["delta_pct"] = (lesion["suv_max"] - sb) / sb * 100 if sb is not None and sb >= 0.5 else None
    return lesions


def _organ_at_peak(labels, spacing, peak, radius_mm=15, names=ORGANS, bones=BONES):
    """Organe du pic (« dans X ») ou organe le plus proche à ≤ radius_mm (« près de X », squelette exclu), sinon None.
    Calcul local : seule la fenêtre autour du pic est lue, pas tout le volume."""
    oid = int(labels[tuple(peak)])
    if oid in names:
        return f"dans {names[oid][0]}"
    r = [int(np.ceil(radius_mm / s)) for s in spacing]
    lo = [max(0, c - n) for c, n in zip(peak, r)]
    hi = [min(m, c + n + 1) for c, n, m in zip(peak, r, labels.shape)]
    win = labels[lo[0]:hi[0], lo[1]:hi[1], lo[2]:hi[2]]
    centre = np.array(peak) - lo
    best = None
    for k in np.unique(win):
        if int(k) not in names or int(k) in bones:  # le squelette est trop répandu pour dire « près de »
            continue
        pts = np.argwhere(win == k)
        d = float(np.sqrt((((pts - centre) * spacing) ** 2).sum(axis=1).min()))  # distance en mm au voxel le plus proche
        if d <= radius_mm and (best is None or d < best[0]):
            best = (d, int(k))
    return f"près de {names[best[1]][0]}" if best else None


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
    # tri sur un uint16 (SUV × 100) : tri radix de numpy, ~8 fois plus rapide que sur float32 ; l'ordre de deux valeurs
    # à moins de 0,01 SUV peut s'inverser (écart de pixel ≤ 0,01 SUV)
    o = np.argsort(np.clip(np.rint(v * 100), 0, 65535).astype(np.uint16), kind="stable")
    # int32 / float32 : en pleine résolution (~10 M de voxels × 8 fils), les types 64 bits doublent la mémoire
    z, v = z[o].astype(np.int32), v[o]
    y, x = y[o].astype(np.float32) - (ny - 1) / 2, x[o].astype(np.float32) - (nx - 1) / 2

    def frame(a):
        r = np.deg2rad(a)
        cos, sin, mid = np.float32(np.cos(r)), np.float32(np.sin(r)), np.float32((nx - 1) / 2)
        img = np.zeros((nz, nx), np.float32)
        for s in range(0, v.size, 1 << 20):  # par paquets, dans l'ordre : temporaires de quelques Mo par fil, pas de centaines
            c = slice(s, s + (1 << 20))
            xr = np.rint(cos * x[c] + sin * y[c] + mid).astype(np.int32)
            ok = (xr >= 0) & (xr < nx)
            img[z[c][ok], xr[ok]] = v[c][ok]
        return a, img[::-1]

    with ThreadPoolExecutor(8) as ex:  # numpy libère le GIL sur l'essentiel : les angles se calculent en parallèle
        yield from ex.map(frame, angles)


def _angle(i):
    return round(i / 10) * 10 % 360


def render_rgb(suv, view, i, vmax, cmap="jet", spacing=(1, 1, 1), ctv=None, mode="pet", alpha=0.6, box=(0, 0, 1), labels=None,
           mip=None, off=(0, 0, 0), names=ORGANS):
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
        img = _organs_overlay(img, np.rint(_up(_slice_off(labels, view, i, off), view, spacing, box, order=0)).astype(np.uint8), names)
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
                 oa=(0, 0, 0), ob=(0, 0, 0), fmt="png", names=ORGANS):
    """Rendu avec comparaison. a, b : (suv, ctv) des deux séances (b déjà recalée sur la grille de a, ou None).
    cmp : "a", "b", "swipe" (A à gauche du curseur `split` de 0 à 1, B à droite) ou "diff" (SUV A − B).
    oa, ob : décalages manuels (dz, dy, dx) en voxels de chaque séance, indépendants.
    Les organes et le MIP tourné ne concernent que la séance A."""
    enc = _jpeg if fmt == "jpg" else _png
    if b is None or cmp == "a" or mip is not None:
        return enc(render_rgb(a[0], view, i, vmax, cmap, spacing, a[1], mode, alpha, box, labels, mip, oa, names))
    if cmp == "b":
        return enc(render_rgb(b[0], view, i, vmax, cmap, spacing, b[1], mode, alpha, box, None, None, ob))
    if cmp == "diff":
        return enc(_diff_rgb(a, b, view, i, vmax, spacing, box, alpha, oa, ob))
    ra = render_rgb(a[0], view, i, vmax, cmap, spacing, a[1], mode, alpha, box, labels, None, oa, names)
    out = render_rgb(b[0], view, i, vmax, cmap, spacing, b[1], mode, alpha, box, None, None, ob)
    x = int(round(split * out.shape[1]))
    out[:, :x] = ra[:, :x]
    if 0 < x < out.shape[1]:
        out[:, max(0, x - 1):x + 1] = 255  # trait de séparation
    return enc(out)


THUMB_ZOOM = 3  # agrandissement des vignettes (rendu net à l'affichage)


def thumb_png(crop, view, vmax, cmap="hot", seul=None):
    """PNG d'une vignette (`render_rgb` : fusion TEP sur CT, TEP seul sans CT), croix de repère autour du centre.
    seul ("pet" ou "ct") : cette couche seule, sans croix ni aucun texte incrusté (date, n° de coupe, SUVmax) : vignette
    envoyée au second avis par IA (`avis_ia`)."""
    suv, ct = crop[view]
    # agrandie x3 (spline cubique pour le TEP, linéaire pour le CT) : sinon le recadrage à la taille native, étiré par le navigateur, est flou
    z = tuple(1 if n == 1 else THUMB_ZOOM for n in suv.shape)
    sp = tuple(s / f for s, f in zip(crop["spacing"], z))
    suv = np.clip(ndimage.zoom(suv, z, order=3), 0, None)
    ct = None if ct is None else ndimage.zoom(ct, z, order=1)
    rgb = render_rgb(suv, view, 0, vmax, cmap, sp, ct, seul or ("fusion" if ct is not None else "pet"), 0.7)
    # même format quelle que soit la grille de la séance (résolution, version réduite, coupe) : image, croix et textes identiques
    rgb = np.array(Image.fromarray(np.ascontiguousarray(rgb, dtype=np.uint8)).resize((THUMB_PX, THUMB_PX), Image.LANCZOS))  # array : copie modifiable
    if seul:
        return _png(rgb)
    h, w = rgb.shape[:2]
    rgb = _cross(rgb, h // 2, w // 2, max(3, h // 12), max(4, h // 8))
    # toujours : n° de la coupe montrée (à partir de 1, comme l'écran) en bas à droite, SUVmax de la lésion à cette date
    # en bas à gauche, date en haut à droite ; jamais d'identité
    v = crop.get("suv_max")
    return _png(_corner_text(rgb, {"br": str(crop["pos"][AXIS[view]] + 1) if "pos" in crop else "?",
                                   "bl": "SUVmax " + (f"{v:.2f}".replace(".", ",") if v is not None else "?"),
                                   "tr": crop.get("date") or "date ?"}))


THUMB_PX = 320  # côté de toute vignette écrite (carrée)


def _corner_text(rgb, texts):
    """Textes {coin: texte} (coins "br", "bl", "tr") en blanc cerné de noir. Police par défaut de Pillow à sa taille
    (jamais load_default(size) : versions de l'APK), agrandie (lissée) avec l'image pour rester lisible une fois
    la vignette réduite à l'écran (128 px)."""
    im = Image.fromarray(np.ascontiguousarray(rgb, dtype=np.uint8))
    s = max(1, round(min(im.size) / 110))
    for corner, text in texts.items():
        x0, y0, x1, y1 = ImageDraw.Draw(im).textbbox((0, 0), text)
        size = (x1 - x0 + 2, y1 - y0 + 2)
        fill, edge = Image.new("L", size), Image.new("L", size)
        for dx, dy in ((0, 1), (2, 1), (1, 0), (1, 2)):  # contour noir : le texte décalé d'un pixel dans les 4 sens
            ImageDraw.Draw(edge).text((dx - x0, dy - y0), text, fill=255)
        ImageDraw.Draw(fill).text((1 - x0, 1 - y0), text, fill=255)
        fill, edge = (m.resize((size[0] * s, size[1] * s), Image.BICUBIC) for m in (fill, edge))
        xy = (im.width - fill.width - 2 if corner[1] == "r" else 2, im.height - fill.height - 2 if corner[0] == "b" else 2)
        im.paste((0, 0, 0), xy, edge)
        im.paste((255, 255, 255), xy, fill)
    return np.asarray(im)



def _cross(rgb, cy, cx, g, n):
    """Croix de repère cyan à branches de n pixels, centre vide de demi-côté g, en (cy, cx) ; bornée à l'image."""
    h, w = rgb.shape[:2]
    cl = lambda a, m: min(max(a, 0), m)
    if 0 <= cy < h:
        rgb[cy, cl(cx - g - n, w):cl(cx - g, w)] = rgb[cy, cl(cx + g, w):cl(cx + g + n, w)] = (0, 255, 255)
    if 0 <= cx < w:
        rgb[cl(cy - g - n, h):cl(cy - g, h), cx] = rgb[cl(cy + g, h):cl(cy + g + n, h), cx] = (0, 255, 255)
    return rgb
