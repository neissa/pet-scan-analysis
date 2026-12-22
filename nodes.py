"""Ganglions CANDIDATS au CT de la TEP-CT, par règles simples (densité, taille, forme, graisse autour, fixation TEP), SANS
apprentissage ni base annotée : détection APPROXIMATIVE, ni sensibilité ni spécificité validées ; chaque candidat est à
vérifier sur les images. Un ganglion collé à un vaisseau, à une anse ou à un muscle (même densité) n'est pas vu ; une anse
digestive collabée, un vaisseau coupé court ou une glande peuvent passer pour un ganglion.
Axes (z, y, x) comme organs.py : z vers la tête, x faibles = droite du patient, y faibles = avant."""
import numpy as np
from scipy import ndimage

from organs import BONES, _body, _upsample
from petscan import _describe, _sphere

HU_TISSU = (-10, 110)      # tissu mou non injecté (un ganglion : ~20-60 HU)
HU_BORD = -30              # bord tissu / graisse (mi-chemin entre ~-100 et ~40 HU) : rend le liseré de volume partiel
OUVERTURE_MM = 2.5         # ouverture : détache les ponts fins (< 5 mm) vers les structures voisines
PETIT_MIN, GRAND_MAX = 6.0, 40.0   # mm, plan axial (petit axe, plus grand diamètre)
LONG3D_MAX = 45.0          # mm, plus grande étendue 3D : au-delà, structure tubulaire (vaisseau, œsophage, uretère, muscle)
RAPPORT_MAX = 3.0          # grand / petit axe 3D : un ganglion est ovoïde
SOLIDITE_MIN = 0.6         # volume / ellipsoïde d'inertie : une forme ramifiée ou en croissant est rejetée
VOL_MAX_ML = 30.0
GRAISSE = (-250, -30)      # HU
GRAISSE_MIN = 0.5          # part de graisse (ou de poumon) dans la couronne de 3 mm : un ganglion est dans la graisse
GAZ_MAX = 0.05             # part de gaz hors poumon dans la couronne : anse digestive
ORGANE_MAX = 0.3           # part d'organe segmenté dans la couronne : morceau d'organe non étiqueté
SOLIDES = (3, 4, 5, 6, 7, 8, 9, 11, 13, 14)  # cœur, foie, rate, reins, vessie, cerveau, aorte, uretères
CHAINES = ("médiastinale", "hilaire", "axillaire", "para-aortique / rétropéritonéale", "iliaque", "inguinale",
           "mésentérique / péritonéale", "autre")


def detect_nodes(ct, suv, spacing, organs_labels, liver=None, stats=None, body=None, crop=True):
    """ct, suv : volumes (z,y,x) de même grille ; spacing (z,y,x) mm ; organs_labels : `organs.segment_organs` ; liver :
    SUV moyen de la référence foie (None : critère « fixant » sur le fond seul). stats (dict facultatif) : rempli des
    comptes de rejets par motif. Retourne les candidats triés par confiance décroissante : {centre (voxels), centre_mm,
    petit_axe_mm, grand_axe_mm (plan axial, `petscan._describe` comme RECIST), axes (extrémités, coupe), coupe, volume_ml,
    hu_median, suv_max, fond, fixant, chaine, confiance (0-1, heuristique)}.
    body : masque du corps au pas 2 (`organs._body(ct[::2, ::2, ::2])`) s'il est déjà calculé. crop : tout est calculé dans la boîte
    du corps (environ la moitié du volume : ouverture et étiquetage 2 fois plus rapides, résultat identique) ; les positions
    rendues restent celles du volume entier."""
    sp = np.asarray(spacing, float)
    vox_ml = float(sp.prod()) / 1000
    lab = organs_labels
    stats = {} if stats is None else stats
    rej = lambda k: stats.__setitem__(k, stats.get(k, 0) + 1)
    body = _upsample(_body(ct[::2, ::2, ::2]) if body is None else body, ct.shape, 2)  # corps au pas 2 (comme les organes) : rapide, assez précis ici
    o0 = (0, 0, 0)  # origine de la boîte dans le volume entier
    if crop and body.any():
        ext = [np.flatnonzero(body.any(axis=a)) for a in ((1, 2), (0, 2), (0, 1))]
        box = tuple(slice(max(0, e[0] - 2), e[-1] + 3) for e in ext)  # marge de 2 voxels : rien de ce qui compte ne touche le bord de la boîte
        o0 = tuple(int(s.start) for s in box)  # int : « coupe » part en JSON, qui refuse np.int64
        ct, suv, lab, body = ct[box], suv[box], lab[box], body[box]
    soft = body & (ct >= HU_TISSU[0]) & (ct <= HU_TISSU[1]) & (lab == 0)
    # fond : SUV médian des tissus mous hors organes (muscles surtout) ; pas la couronne, où la graisse fixe très peu
    bg = float(np.median(suv[soft])) if soft.any() else 0.0
    opened = ndimage.binary_opening(soft, structure=_sphere(OUVERTURE_MM, sp))
    L, n = ndimage.label(opened)
    if not n:
        return []
    counts = np.bincount(L.ravel(), minlength=n + 1)
    vmin = np.pi / 6 * PETIT_MIN ** 2 * PETIT_MIN / 1000 * 0.5  # la moitié d'une boule de 6 mm
    lm = _landmarks(lab, body, sp)
    ring_it = [max(1, int(round(3 / s))) for s in sp]
    out = []
    for i, sl in enumerate(ndimage.find_objects(L), 1):
        v = counts[i] * vox_ml
        if not vmin <= v <= VOL_MAX_ML:
            rej("taille")
            continue
        if any(s.start == 0 or s.stop == d for s, d in zip(sl, L.shape)):
            rej("bord du volume")
            continue
        w = tuple(slice(max(0, s.start - k - 1), s.stop + k + 1) for s, k in zip(sl, ring_it))
        m, c, lb, b = L[w] == i, ct[w], lab[w], body[w]
        # rend le liseré de volume partiel (bord tissu / graisse à -30 HU), dans le plan axial, sans déborder sur un organe
        m |= ndimage.binary_dilation(m, structure=np.array([[[0] * 3] * 3, [[0, 1, 0], [1, 1, 1], [0, 1, 0]], [[0] * 3] * 3]),
                                     mask=(c >= HU_BORD) & (c <= HU_TISSU[1]) & (lb == 0))
        pts = np.argwhere(m) * sp
        ev = np.sort(np.linalg.eigvalsh(np.cov(pts.T))) if len(pts) > 3 else np.zeros(3)
        ax3 = 2 * np.sqrt(5 * np.clip(ev, 1e-6, None))  # axes complets d'un ellipsoïde plein de même inertie
        long3, short3 = ax3[-1], ax3[0]
        solid = m.sum() * vox_ml * 1000 / (np.pi / 6 * ax3.prod())
        if long3 > LONG3D_MAX or (sl[0].stop - sl[0].start) * sp[0] > LONG3D_MAX:
            rej("trop long (tubulaire)")
            continue
        if long3 / short3 > RAPPORT_MAX:
            rej("allongé")
            continue
        if solid < SOLIDITE_MIN:
            rej("forme irrégulière")
            continue
        it = max(ring_it)
        ring = ndimage.binary_dilation(m, iterations=it) & ~m & b
        # couronne anisotrope ramenée à ~3 mm
        ring &= ndimage.distance_transform_edt(~m, sampling=sp) <= 3.0 + 1e-6
        if not ring.any():
            rej("couronne vide")
            continue
        lung = np.isin(lb[ring], (1, 2))
        fat = float(np.mean(((c[ring] >= GRAISSE[0]) & (c[ring] <= GRAISSE[1])) | lung))
        gas = float(np.mean((c[ring] < -500) & ~lung))
        org = float(np.mean(np.isin(lb[ring], SOLIDES)))
        if gas > GAZ_MAX:
            rej("anse digestive (gaz au contact)")
            continue
        if org > ORGANE_MAX:
            rej("au contact d'un organe")
            continue
        if fat < GRAISSE_MIN:
            rej("pas de graisse autour")
            continue
        k = int(np.argmax(m.sum(axis=(1, 2))))
        d = _describe(m[k], c[k], sp[1], sp[2])
        short, long_ = d["width_mm"], d["length_mm"]
        if short < PETIT_MIN:
            rej("petit axe < 6 mm")
            continue
        if long_ > GRAND_MAX:
            rej("grand axe > 40 mm")
            continue
        s = suv[w]
        smax = float(s[ndimage.binary_dilation(m)].max())  # +1 voxel : résolution du TEP
        # foie d'abord : sur les données réelles, 1,5 × le fond musculaire (~1 SUV) rendait « fixant » presque tout ganglion
        fix = bool(smax >= liver if liver is not None else smax >= 1.5 * bg)
        rz, ry, rx = (float(a) + o.start for a, o in zip(ndimage.center_of_mass(m), w))  # dans la boîte
        chain = _chain(int(round(rz)), int(round(ry)), int(round(rx)), lab, body, sp, lm)
        cz, cy, cx = rz + o0[0], ry + o0[1], rx + o0[2]  # dans le volume entier
        conf = 0.3 + 0.35 * min(fat / 0.8, 1) + 0.15 * (1 - (long3 / short3 - 1) / (RAPPORT_MAX - 1)) + 0.1 * min(solid, 1) \
            + 0.1 * fix - 0.15 * (chain == CHAINES[6])  # mésentère : une anse collabée y ressemble à un ganglion
        off = np.array([w[1].start + o0[1], w[2].start + o0[2]])
        out.append({"centre": [round(cz, 1), round(cy, 1), round(cx, 1)], "centre_mm": [round(float(a * b), 1) for a, b in zip((cz, cy, cx), sp)],
                    "petit_axe_mm": round(short, 1), "grand_axe_mm": round(long_, 1), "coupe": k + w[0].start + o0[0],
                    "axes": [[(np.array(p) + off).tolist() for p in d["axes"]], [(np.array(p) + off).tolist() for p in d["perp"]]],
                    "volume_ml": round(float(m.sum() * vox_ml), 2), "hu_median": round(float(np.median(c[m])), 0),
                    "suv_max": round(smax, 2), "fond": round(bg, 2), "fixant": fix, "chaine": chain,
                    "confiance": round(float(np.clip(conf, 0, 1)), 2)})
    return sorted(out, key=lambda r: -r["confiance"])


def _landmarks(lab, body, sp):
    """Repères pour la chaîne : milieu du corps (x), hauteur des poumons (z), centre de la vessie (z)."""
    xs = np.flatnonzero(body.any(axis=(0, 1)))
    lm = {"xmid": (xs[0] + xs[-1]) / 2 if xs.size else lab.shape[2] / 2, "zl": None, "zb": None}
    area = np.isin(lab, (1, 2)).sum(axis=(1, 2))
    if area.any():
        z = np.flatnonzero(area > 0.2 * area.max())
        lm["zl"] = (z[0], z[-1])
    zb = np.flatnonzero((lab == 8).any(axis=(1, 2)))
    if zb.size:
        lm["zb"] = zb.mean()
    return lm


def _chain(z, y, x, lab, body, sp, lm):
    """Chaîne ganglionnaire par règles anatomiques grossières (organes segmentés, os, hauteur z) ; « autre » faute de repère."""
    dx = (x - lm["xmid"]) * sp[2]  # mm, > 0 : gauche du patient
    s = lab[z]
    if lm["zl"] and lm["zl"][0] <= z <= lm["zl"][1]:  # thorax
        r, l = (np.flatnonzero((s == k).any(axis=0)) for k in (1, 2))
        lungs = np.flatnonzero(np.isin(s, (1, 2)).any(axis=0))
        if lungs.size and (x < lungs[0] or x > lungs[-1]):
            return "axillaire"
        if r.size and l.size and r[-1] < x < l[0]:  # entre les deux poumons
            hy, hx = int(round(10 / sp[1])), int(round(10 / sp[2]))  # poumon à ≤ ~10 mm du centre
            near = np.isin(s[max(0, y - hy):y + hy + 1, max(0, x - hx):x + hx + 1], (1, 2)).any()
            return "hilaire" if near and abs(dx) > 25 else "médiastinale"
        return "autre"
    if lm["zl"] and z > lm["zl"][1]:
        return "autre"  # cou, creux sus-claviculaire
    zb = lm["zb"]
    yb = np.flatnonzero(body[z].any(axis=1))
    ymid = (yb[0] + yb[-1]) / 2 if yb.size else y
    if zb is not None and z <= zb + 90 / sp[0]:  # pelvis : jusqu'à ~9 cm au-dessus du centre de la vessie
        if z <= zb + 15 / sp[0] and abs(dx) > 50 and y < ymid:
            return "inguinale"
        return "iliaque" if abs(dx) > 25 else "autre"
    # rétropéritoine : à moins de 50 mm devant le rachis (os médian de la moitié arrière), à moins de 60 mm de la ligne médiane
    X = np.arange(s.shape[1])[None, :]
    Y = np.arange(s.shape[0])[:, None]
    spine = np.isin(s, BONES) & (np.abs(X - lm["xmid"]) * sp[2] < 20) & (Y > ymid)
    if spine.any():
        ysp = np.flatnonzero(spine.any(axis=1))[0]
        if 0 < (ysp - y) * sp[1] < 50 and abs(dx) < 60:
            return "para-aortique / rétropéritonéale"
    if lm["zl"] is None or z < lm["zl"][0]:
        return "mésentérique / péritonéale"
    return "autre"


def node_at(nodes, pos, spacing, tol_mm=10.0):
    """Ganglion candidat dont le centre est à ≤ tol_mm de pos (z,y,x voxels), le plus proche ; None sinon."""
    if not nodes:
        return None
    sp = np.asarray(spacing, float)
    d = [float(np.linalg.norm((np.asarray(n["centre"]) - np.asarray(pos, float)) * sp)) for n in nodes]
    i = int(np.argmin(d))
    return nodes[i] if d[i] <= tol_mm else None
