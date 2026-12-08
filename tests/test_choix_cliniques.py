"""Points où le comportement actuel s'écarte d'un critère publié ou prête à discussion. Aucun n'est corrigé : ce sont des
choix cliniques à trancher. Chaque test décrit le comportement attendu si le choix est fait ; il échoue aujourd'hui
(`xfail` strict : le jour où le code change, le test « passe de façon inattendue » et doit être relu puis dé-marqué)."""
import numpy as np
import pytest
from pydicom.dataset import Dataset

import method_recist
import series
from followup import _pdf_sections
from petscan import ct_diameter, lbm_james, liver_reference, pet_series
from render import _add_b
from test_methods import R, les, run, v
from test_recist import _ct
from test_recist import les as les_r
from test_recist import run as run_r
from test_recist import v as v_r
from tracking import track
from viewer import State


def choix(raison):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=raison)


@choix("une lésion hors champ au suivi est ignorée : la réponse est jugée sur les seules restantes")
def test_hottest_lesion_out_of_field_makes_the_response_not_evaluable():
    r = run([les("L1"), les("L2")], {"L1": v(10), "L2": v(4)}, {"L1": None, "L2": v(4)})
    assert r["statut"] == "NE"


@choix("réponse complète jugée sur le SULpeak seul, même si le SULmax reste au double du foie")
def test_residual_focus_above_liver_is_not_a_complete_response():
    assert run([les("L1")], {"L1": v(10)}, {"L1": v(1.4, mx=3.0)})["statut"] != "RMC"


@choix("RC avec un résidu de 3 mm hors ganglion (RECIST 1.1 : disparition de la cible)")
def test_non_nodal_residue_is_not_a_complete_response():
    assert run_r([les_r("L1")], {"L1": v_r(40)}, {"L1": v_r(3)})["statut"] == "RP"


@choix("RC possible alors qu'une non-cible persiste")
def test_persisting_non_target_prevents_complete_response():
    lesions = [les_r("L1"), les_r("P", "Rate")]
    r = run_r(lesions, {"L1": v_r(40), "P": v_r(8)}, {"L1": v_r(0), "P": v_r(8)})
    assert r["statut"] == "RP"


@choix("diamètre lu sur la seule coupe du pic TEP, pas sur la coupe du plus grand diamètre")
def test_diameter_is_the_longest_over_the_lesion_not_the_one_of_the_peak_slice():
    ct, sp = _ct(15)
    assert abs(ct_diameter(ct, sp, (13, 50, 50), vol_ml=14.1)["long_mm"] - 30) <= 2


@choix("lésion éteinte (sans volume TEP) : le garde-fou « fuite » saute et le diamètre rendu peut être celui de l'organe")
def test_vanished_lesion_does_not_get_the_diameter_of_the_organ_around_it():
    ct, sp = _ct(0)
    ct[:, 25:76, 25:76] = 55  # organe de 5 cm, densité uniforme
    assert "why" in ct_diameter(ct, sp, (10, 50, 50), vol_ml=None)


@choix("les lésions sans organe identifié partagent le plafond de 2 cibles (implants péritonéaux)")
def test_lesions_without_organ_do_not_share_one_cap():
    ref = {"date": R, "lesions": [les_r(i, None) for i in "ABC"]}
    cib, *_ = method_recist.select(ref, {R: {"values": {i: v_r(30) for i in "ABC"}}})
    assert len(cib) == 3


@choix("formule de James : la masse maigre diminue quand le poids augmente chez le patient obèse")
def test_lean_body_mass_never_decreases_with_weight():
    assert lbm_james(130, 1.60, "F") >= lbm_james(90, 1.60, "F")


@choix("la sphère hépatique cherche l'écart-type minimal : elle se loge dans un kyste ou une nécrose")
def test_liver_reference_avoids_a_cyst():
    z, y, x = np.mgrid[:50, :50, :50]
    labels = np.where((z - 25) ** 2 + (y - 25) ** 2 + (x - 25) ** 2 <= 22 ** 2, 4, 0).astype(np.uint8)
    suv = np.random.default_rng(0).normal(2.0, 0.2, labels.shape).astype(np.float32)
    suv[(z - 25) ** 2 + (y - 25) ** 2 + (x - 33) ** 2 <= 10 ** 2] = 0.3
    assert liver_reference(suv, labels, (3.0, 3.0, 3.0))["mean"] > 1.5


@choix("sur la séance d'origine, la valeur rapportée au point marqué est celle du voisin le plus chaud (≤ 12 mm)")
def test_origin_session_value_is_the_one_of_the_marked_point():
    suv = np.ones((40, 40, 40), np.float32)
    suv[10, 10, 10], suv[10, 10, 13] = 5.0, 9.0
    m = {"ref_date": R, "lesions": [{"id": "L1", "vox": [10, 10, 10]}]}
    assert track(m, suv, (1.5, 1.5, 1.5), date=R)[0]["L1"]["suv_max"] == 5.0


@choix("les volumes réduits du pool (uint8, pas 0,1) saturent à 25,5 SUV")
def test_reduced_volume_keeps_a_high_suv():
    q, _ = series.reduce(np.full((4, 4, 4), 40.0, np.float32), None, 2)
    assert float(q.max()) * series.SUV_STEP == pytest.approx(40.0, abs=0.5)


@choix("une série non corrigée de l'atténuation peut être choisie si elle a autant de coupes que la corrigée")
def test_attenuation_corrected_series_is_preferred():
    def head(corrected):
        h = Dataset()
        h.CorrectedImage = corrected
        return h
    found = {"nac": [("a", head(["DECY"]))], "ac": [("b", head(["ATTN", "DECY"]))]}
    assert pet_series(found)[0][0] == "b"


@choix("Δ % de sens opposé : (A − B) / B à l'écran, (B − A) / A dans le PDF")
def test_screen_and_pdf_give_the_change_with_the_same_sign():
    suv = np.zeros((40, 40, 40), np.float32)
    suv[18:22, 18:22, 18:22] = 8.0
    state = State()
    state.set(suv, (4.0, 4.0, 4.0), None)
    state.cmp = {"suv": suv / 2, "ctv": None, "patient": {}}
    pdf = _pdf_sections(state, state.vol, ["b"], "toutes", [[19, 19, 19]], (0, 0, 0))["sections"][0]["rows"][0]["delta"]
    screen = _add_b([{"peak": [19, 19, 19], "suv_max": 8.0}], suv / 2, (4.0, 4.0, 4.0))[0]["delta_pct"]
    assert np.sign(pdf) == np.sign(screen)
