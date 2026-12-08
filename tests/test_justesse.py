"""Justesse des mesures et des critères : fantômes à valeurs connues, orientation à l'écran, bornes PERCIST et RECIST."""
import io

import numpy as np
import pytest
from PIL import Image

import method_percist
import method_recist
from followup import _pdf_sections, to_mm
from organs import ORGANS
from petscan import analyze, measure_at, measure_region
from render import _add_b, render
from viewer import State
from test_methods import D, R, les, run, v
from test_recist import les as les_r
from test_recist import run as run_r
from test_recist import v as v_r

KIDNEY, KIDNEY_L, BLADDER = (next(k for k, (nom, _) in ORGANS.items() if nom == n) for n in ("Rein droit", "Rein gauche", "Vessie"))


def _ball(shape, spacing, centre, radius_mm):
    g = np.ogrid[tuple(slice(0, n) for n in shape)]
    return sum(((a - c) * s) ** 2 for a, c, s in zip(g, centre, spacing)) <= radius_mm ** 2


# --- quantification --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("spacing", [(2.0, 2.0, 2.0), (3.27, 1.37, 1.37)])
def test_homogeneous_sphere_gives_its_volume_values_and_tlg(spacing):
    shape, centre = (41, 61, 61), (20, 30, 30)
    suv = np.full(shape, 1.0, np.float32)
    suv[_ball(shape, spacing, centre, 20)] = 8.0
    [les0] = analyze(suv, np.prod(spacing) / 1000, thr=2.5, spacing=spacing, factor=0.75)
    ml = 4 / 3 * np.pi * 2.0 ** 3  # 33,5 ml
    assert les0["mtv_ml"] == pytest.approx(ml, rel=0.05)
    assert les0["suv_max"] == les0["suv_mean"] == 8.0 and les0["tlg"] == pytest.approx(8 * les0["mtv_ml"])
    assert les0["sul_max"] == 6.0 and les0["sul_peak"] == pytest.approx(6.0, rel=1e-3)  # boule de 1 cm³ entièrement dedans
    m = measure_at(suv, spacing, centre, factor=0.75, floor=2.0)
    assert m["suv_max"] == 8.0 and m["vol_ml"] == pytest.approx(ml, rel=0.05) and m["sul_peak"] == pytest.approx(6.0, rel=1e-3)


def test_sul_peak_of_a_single_hot_voxel_is_its_share_of_one_millilitre():
    spacing = (2.0, 2.0, 2.0)  # voxel de 8 mm³, entièrement dans la boule de 1000 mm³ : pic = 1 + 100 × 8/1000
    suv = np.full((15, 15, 15), 1.0, np.float32)
    suv[7, 7, 7] = 101.0
    [les0] = analyze(suv, 0.008, thr=2.5, spacing=spacing)
    assert les0["sul_peak"] == pytest.approx(1.8, abs=0.03)


def test_measured_diameter_uses_the_in_plane_spacing():
    img = np.zeros((40, 40), np.float32)
    img[10:20, 5:25] = 10.0  # 10 lignes de 3 mm × 20 colonnes de 1,5 mm = 30 × 30 mm : diagonale 42,4 mm
    r = measure_region(img, 3.0, 1.5, 15, 15, 50)
    assert r["length_mm"] == pytest.approx(30 * 2 ** 0.5, abs=0.1) and r["area_mm2"] == pytest.approx(900)


@pytest.mark.parametrize("gap_vox, touches", [(1, True), (2, False)])  # 3,27 mm : au contact ; 6,5 mm : non
def test_organ_contact_is_measured_in_mm_not_in_voxels(gap_vox, touches):
    spacing, shape = (3.27, 1.37, 1.37), (30, 40, 40)
    suv = np.full(shape, 1.0, np.float32)
    suv[10:13, 18:22, 18:22] = 8.0
    labels = np.zeros(shape, np.uint8)
    labels[12 + gap_vox:18, 14:26, 14:26] = KIDNEY  # sous la lésion, le long de z (coupes épaisses)
    m = measure_at(suv, spacing, (11, 20, 20), labels=labels, floor=2.0)
    assert m["contact"] == (["Rein droit"] if touches else [])


@pytest.mark.parametrize("reins_cote, vessie, signalee", [
    ((18, 18), (55, 55, 55), False),   # deux reins de 157 ml et la vessie, tous loin (> 60 mm) : l'intensité ne suffit plus
    ((18, 18), (20, 20, 24), True),    # vessie à 12 mm : urine possible
    ((18, 18), (20, 20, 33), True),    # à 36 mm : le bassinet dépasse du contour du rein, un SUV > 20 reste suspect
    ((18, 0), (55, 55, 55), True),     # un seul rein trouvé : segmentation incomplète, l'intensité reste un indice
    ((18, 8), (55, 55, 55), True),     # rein gauche réduit à un fragment (14 ml)
    ((18, 18), None, True),            # vessie non trouvée
    (None, None, True),                # aucun organe
])
def test_intensity_flags_excretion_unless_the_urinary_tract_was_found(reins_cote, vessie, signalee):
    spacing, shape = (3.0, 3.0, 3.0), (60, 60, 60)
    suv = np.ones(shape, np.float32)
    suv[19:22, 19:22, 19:22] = 30.0
    labels = None
    if reins_cote:
        labels = np.zeros(shape, np.uint8)
        for k, n, x in zip((KIDNEY, KIDNEY_L), reins_cote, (0, 40)):
            labels[42:42 + n, 42:42 + n, x:x + n] = k
        if vessie:
            labels[tuple(slice(v - 1, v + 1) for v in vessie)] = BLADDER
    m = measure_at(suv, spacing, (20, 20, 20), labels=labels, floor=2.0)
    assert ("excrétion possible" in m["flags"]) is signalee and m["suv_max"] == 30.0


# --- orientation à l'écran et géométrie --------------------------------------------------------------------------------

def _bright(png):
    """(ligne, colonne) du centre de la tache, en fractions de l'image (palette gray_r : fixation = sombre)."""
    a = np.asarray(Image.open(io.BytesIO(png)).convert("L"), float)
    rows, cols = np.nonzero(a < 60)
    assert rows.size
    return rows.mean() / a.shape[0], cols.mean() / a.shape[1]


@pytest.mark.parametrize("view, index", [("axial", 15), ("coronal", 4), ("sagittal", 4), ("mip", 0)])
def test_display_orientation_head_up_right_on_left_front_on_top(view, index):
    suv = np.zeros((20, 20, 20), np.float32)
    suv[14:17, 3:6, 3:6] = 10.0  # DICOM : z fort = tête, x faible = droite du patient, y faible = antérieur
    png = render(suv, view, index, 10, cmap="gray_r")
    row, col = _bright(png)
    assert row < 0.35 and col < 0.35  # axial : avant + droite ; coronal/MIP : tête + droite ; sagittal : tête + avant


def test_ct_window_maps_minus160_to_black_and_240_to_white():
    ct = np.full((4, 8, 8), -160, np.int16)
    ct[:, :, 4:] = 240
    png = render(np.zeros((4, 8, 8), np.float32), "axial", 2, 10, ctv=ct, mode="ct")
    a = np.asarray(Image.open(io.BytesIO(png)).convert("L"))
    assert a[a.shape[0] // 2, 1] == 0 and a[a.shape[0] // 2, -2] == 255


def test_voxel_to_dicom_millimetres():
    assert to_mm((2, 3, 4), (-100.0, 20.0, 5.0), (3.0, 2.0, 1.5)) == [11.0, 26.0, -94.0]  # (x, y, z)


@pytest.mark.parametrize("peak, bsuv", [((50, 5, 5), 4.0), ((5, 5, 5), 0.0)])  # hors du volume, ou zone vide (recalage)
def test_point_not_covered_by_session_b_is_not_read_as_zero(peak, bsuv):
    [les0] = _add_b([{"peak": list(peak), "suv_max": 8.0}], np.full((10, 10, 10), bsuv, np.float32), (4.0, 4.0, 4.0))
    assert les0["suv_b"] is None and les0["delta_pct"] is None


def test_pdf_section_b_says_nothing_rather_than_zero_for_an_uncovered_point():
    suv = np.zeros((40, 40, 40), np.float32)
    suv[18:22, 18:22, 18:22] = 9.0
    state = State()
    state.set(suv, (4.0, 4.0, 4.0), None)
    state.cmp = {"suv": np.zeros_like(suv), "ctv": None, "patient": {}}
    sections = _pdf_sections(state, state.vol, ["b"], "toutes", [[19, 19, 19]], (0, 0, 0))
    [row] = sections["sections"][0]["rows"]
    assert row["suv_max"] is None and row["delta"] is None and row["png"]


# --- bornes PERCIST ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("before, after, statut", [
    (10, 7, "RMP"), (10, 7.01, "MMS"),        # -30 % tout juste
    (10, 13, "PMP"), (10, 12.99, "MMS"),      # +30 % tout juste
    (2.4, 1.6, "RMP"), (1.6, 2.4, "PMP"),     # -0,8 / +0,8 tout juste (2,4 - 1,6 vaut 0,7999999… en flottants)
    (2.35, 1.6, "MMS"),                       # -32 % mais -0,75
])
def test_percist_thresholds_at_the_boundary(before, after, statut):
    r = run([les("L1")], {"L1": v(before)}, {"L1": v(after)}, liver={"mean": 1.0, "sd": 0.1})
    assert r["statut"] == statut, r["details"][0]["texte"]


def test_percist_never_compares_sul_with_weight_suv():
    r = run([les("L1")], {"L1": v(7.5)}, {"L1": v(10)}, unit="SUV")  # même fixation, taille absente au suivi
    assert r["statut"] == "NE" and any("non comparables" in w for w in r["avertissements"])
    r = run([les("L1"), les("L9", D)], {"L1": v(7.5)}, {"L1": v(10), "L9": v(8)}, unit="SUV")
    assert r["statut"] == "PMP"  # une nouvelle lésion ne dépend pas de l'unité


# --- bornes RECIST -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("before, after, statut", [
    (40, 28, "RP"), (40, 28.1, "MS"),    # -30 % tout juste
    (25, 30, "PE"), (25, 29.9, "MS"),    # +20 % et +5 mm tout juste
    (20, 24, "MS"),                      # +20 % mais +4 mm
])
def test_recist_thresholds_at_the_boundary(before, after, statut):
    assert run_r([les_r("L1")], {"L1": v_r(before)}, {"L1": v_r(after)})["statut"] == statut


@pytest.mark.parametrize("short, cible", [(15.0, True), (14.9, False), (10.0, False)])
def test_recist_node_is_a_target_from_15_mm_short_axis(short, cible):
    ref = {"date": R, "lesions": [les_r("G", None, ganglion=True)]}
    cib, *_ = method_recist.select(ref, {R: {"values": {"G": v_r(30, short)}}})
    assert bool(cib) is cible


@pytest.mark.parametrize("long, cible", [(10.0, True), (9.9, False)])
def test_recist_lesion_is_a_target_from_10_mm(long, cible):
    cib, *_ = method_recist.select({"date": R, "lesions": [les_r("L")]}, {R: {"values": {"L": v_r(long)}}})
    assert bool(cib) is cible


@pytest.mark.parametrize("organes", [
    ["dans Foie", "près de Foie", "dans Foie", "près de Foie"],
    ["dans Poumon droit", "dans Poumon gauche", "près de Poumon droit", "dans Poumon gauche"],  # organe pair : un seul
])
def test_recist_two_targets_per_organ_whatever_the_location_wording(organes):
    ids = ["A", "B", "C", "E"]
    ref = {"date": R, "lesions": [les_r(i, o) for i, o in zip(ids, organes)]}
    cib, nonc, *_ = method_recist.select(ref, {R: {"values": {i: v_r(30) for i in ids}}})
    assert len(cib) == 2 and len(nonc) == 2
