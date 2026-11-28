import numpy as np

from compare import estimate_shift, shift_volume


def phantom():
    """CT synthétique : corps cylindrique (40 HU) avec un « squelette » asymétrique (colonne + deux côtes) à 500 HU."""
    z, y, x = np.mgrid[:80, :90, :90]
    ct = np.full(z.shape, -1000, np.int16)
    ct[(y - 45) ** 2 + (x - 45) ** 2 <= 32 ** 2] = 40
    ct[((y - 62) ** 2 + (x - 45) ** 2 <= 6 ** 2)] = 500                        # colonne
    ct[((z - 30) / 5) ** 2 + ((y - 40) / 4) ** 2 + ((x - 22) / 10) ** 2 <= 1] = 500   # côte gauche, plus haute
    ct[((z - 55) / 5) ** 2 + ((y - 40) / 4) ** 2 + ((x - 70) / 10) ** 2 <= 1] = 500   # côte droite
    return ct


def test_shift_volume_copies_and_fills():
    v = np.arange(24, dtype=np.int16).reshape(2, 3, 4) + 1
    out = shift_volume(v, (1, 0, -1), (2, 3, 4), fill=-9)          # out[z, y, x] = v[z+1, y, x-1]
    assert out[0, 1, 1] == v[1, 1, 0] and out[0, 1, 0] == -9 and (out[1] == -9).all()
    assert (shift_volume(v, (5, 0, 0), (2, 3, 4), fill=7) == 7).all()  # décalage hors du volume : tout rempli


def test_estimate_shift_recovers_known_translation():
    a = phantom()
    d0 = (4, -6, 8)
    b = shift_volume(a, d0, a.shape, fill=-1000)       # b[x] = a[x + d0]  =>  b[x - d0] = a[x]  =>  d = -d0
    d, score = estimate_shift(a, b)
    assert all(abs(got - (-want)) <= 2 for got, want in zip(d, d0)), d
    assert score > 0.5
    d_same, score_same = estimate_shift(a, a)
    assert d_same == (0, 0, 0) and score_same > 0.9


def test_aligned_volume_matches_reference():
    a = phantom()
    b = shift_volume(a, (2, 4, -4), a.shape, fill=-1000)
    d, _ = estimate_shift(a, b)
    aligned = shift_volume(b, d, a.shape, fill=-1000)
    inside = (a > 0)
    assert (aligned[inside] == a[inside]).mean() > 0.9   # le squelette redevient superposable


def test_refine_shift_recovers_residual_offset_global_and_local():
    from compare import refine_shift
    a = phantom()
    true_e = (2, -4, 6)                      # B décalée de true_e par rapport à A
    b = shift_volume(a, (-true_e[0], -true_e[1], -true_e[2]), a.shape, fill=-1000)   # b[x] = a[x - e]  =>  b[x + e] = a[x]
    e, score = refine_shift(a, b, step=2, margin=6)
    assert all(abs(g - w) <= 2 for g, w in zip(e, true_e)) and score > 0.5, (e, score)
    e2, score2 = refine_shift(a, b, center=(40, 45, 45), half=(30, 30, 30), step=1, margin=10)   # zone locale, pas de 1 voxel
    assert e2 == true_e and score2 > 0.5, (e2, score2)
    # on part des décalages actuels : si B est déjà décalée de e, le résidu est nul
    e3, _ = refine_shift(a, b, db=true_e, step=1, margin=6, center=(40, 45, 45), half=(30, 30, 30))
    assert e3 == (0, 0, 0)


def _rotated(a, angles, t, fill=-1000):
    """b tel que b[R (p - c) + c + t] = a[p] (rotation physique, voxels isotropes, c = centre du volume) : vérité terrain
    écrite ici sans passer par `rigid_matrix`."""
    import pytest
    from scipy import ndimage
    from compare import _rot
    r, c = _rot(angles), (np.array(a.shape) - 1) / 2
    return ndimage.affine_transform(a.astype(np.float32), r.T, offset=c - r.T @ (c + np.asarray(t)), order=1, cval=fill), r, c


def _trimmed():
    a = phantom()
    for s in (slice(0, 6), slice(-6, None)):   # colonne arrêtée avant les bords en z : pas de faux repère au bord du champ
        v = a[s]
        v[v == 500] = 40
    return a


import pytest  # noqa: E402


@pytest.mark.parametrize("angles", [(5, 0, 0), (0, 5, 0)])   # autour de l'axe z (axial) puis de l'axe antéro-postérieur
def test_refine_rigid_recovers_rotation_and_subvoxel_shift(angles):
    from compare import estimate_shift, refine_rigid
    a, sp, t = _trimmed(), (4.0, 4.0, 4.0), np.array([0.6, -1.3, 2.4])   # voxels de 4 mm : décalage sous-voxel
    b, r, c = _rotated(a, angles, t)
    d, _ = estimate_shift(a, b)
    (m, off), info = refine_rigid(a, b, d, sp)
    assert all(abs(g - w) <= 1 for g, w in zip(info["angles"], angles)), info
    p = np.array([[40, 45, 45], [20, 30, 60], [60, 60, 30]], float)
    err_mm = np.abs((p @ m.T + off) - ((p - c) @ r.T + c + t)).max() * 4
    assert err_mm <= 1 and info["use"] and info["after"] >= info["before"] + 0.03, (err_mm, info)


def test_refine_rigid_without_rotation_keeps_integer_shift_and_bounds():
    from compare import estimate_shift, refine_rigid
    a, sp = _trimmed(), (4.0, 4.0, 4.0)
    b = shift_volume(a, (2, -2, 4), a.shape, fill=-1000)            # translation entière exacte
    d, _ = estimate_shift(a, b)
    (m, off), info = refine_rigid(a, b, d, sp)
    assert not info["use"] and info["after"] >= info["before"] - 1e-3 and max(abs(v) for v in info["angles"]) < 0.5, info
    b15, *_ = _rotated(a, (15, 0, 0), (0, 0, 0))                      # au-delà des bornes (10°) : bornée, non retenue
    _, info = refine_rigid(a, b15, estimate_shift(a, b15)[0], sp)
    assert max(abs(v) for v in info["angles"]) <= 10 + 1e-6 and not info["use"], info
