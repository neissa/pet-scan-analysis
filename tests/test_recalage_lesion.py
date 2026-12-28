"""Recalage propre à chaque lésion et à chaque séance, gardé dans le cache du suivi : membre qui a bougé par rapport au tronc."""
import numpy as np
import pytest

import calc_cache
import followup
import store
import tracking
from test_series import _idle
from viewer import State

SP = (3.0, 3.0, 3.0)
LES = np.array([30, 40, 70])  # dans le canal du fémur, jambe à sa position de référence
B, C = np.array([4, 3, -7]), np.array([-2, 0, 3])  # déplacement de la jambe (voxels) : 26 mm sur la séance de découverte


def _seance(jambe):
    """(suv, ct) : tronc fixe (colonne, deux côtes) et jambe déplacée de `jambe` (fémur creux, élargi en bas), lésion dans le canal."""
    z, y, x = np.mgrid[:120, :80, :110]
    ct = np.full(z.shape, -1000, np.int16)
    ct[(z >= 58) & (((y - 40) / 30) ** 2 + ((x - 55) / 45) ** 2 <= 1)] = 40
    ct[(z >= 62) & ((y - 58) ** 2 + (x - 55) ** 2 <= 49)] = 500
    for c in ((78, 35, 25), (100, 35, 85)):
        ct[((z - c[0]) / 4) ** 2 + ((y - c[1]) / 4) ** 2 + ((x - c[2]) / 11) ** 2 <= 1] = 500
    zj, r = z - jambe[0], np.hypot(y - 40 - jambe[1], x - 70 - jambe[2])
    ct[(z < 62) & (r <= 20)] = 40
    ct[(zj >= 4) & (zj <= 54) & (r <= np.where(zj < 18, 8, 5))] = 700
    ct[(zj >= 4) & (zj <= 54) & (r <= 2)] = 40
    suv = np.ones(z.shape, np.float32)
    suv += 5 * np.exp(-((np.stack([z, y, x], -1) - LES - jambe) ** 2).sum(-1) / 4).astype(np.float32)
    return suv, ct


def _pat(date):
    return {"Identifiant": "PH-0009", "Naissance": "01/01/1950", "Date de l'examen": date}


def _ecart(p, jambe):
    return float(np.linalg.norm((np.array(p) - LES - jambe) * SP))


@pytest.fixture
def suivi(tmp_path, monkeypatch):
    """Lésion du fémur découverte sur la séance B (pas la référence A) : (état, clé, ouvrir la séance C)."""
    monkeypatch.setattr(store, "DIR", tmp_path / "data")
    store.set_config(calc_cache=True)
    dossiers = {n: tmp_path / n for n in "ABC"}
    for d in dossiers.values():
        d.mkdir()
        (d / "f").write_bytes(b"x")
    (sa, a), (sb, b), (sc, c) = _seance(np.zeros(3, int)), _seance(B), _seance(C)
    state = State()

    def ouvrir(n, suv, ct, date):
        state.set(suv.copy(), SP, ct, _pat(date), str(dossiers[n]))
        state.organs, state._refct = (np.zeros(ct.shape, np.uint8), {}), (str(dossiers["A"]), a)
        return state.vol
    vol = ouvrir("A", sa, a, "01/01/2026")
    key = followup._ref_post(state, "/ref/define", {"lesions": [{"vox": [80, 58, 55]}]}, vol)["key"]
    state.series.add(str(dossiers["A"]), (sa, SP, a, _pat("01/01/2026")))
    state.series.add(str(dossiers["B"]), (sb, SP, b, _pat("01/02/2026")))
    _idle(state.series)
    vol = ouvrir("B", sb, b, "01/02/2026")
    followup._follow(state, vol, key, None, 0.1)
    assert followup._ref_post(state, "/ref/update", {"op": "add", "key": key, "vox": [int(v) for v in LES + B]}, vol)["ok"]
    yield state, key, lambda: ouvrir("C", sc, c, "01/03/2026")
    state.series.reset()


def test_limb_lesion_found_on_reference_and_on_another_session(suivi):
    state, key, ouvrir = suivi
    assert _ecart(store.load_map(key)["lesions"][1]["vox"], 0) <= 5
    r = followup._follow(state, ouvrir(), key, None, 0.1)["rows"]
    assert _ecart(r["L2"]["peak"], C) <= 5 and r["L1"]["shift"] == [0, 0, 0]  # celle du tronc ne bouge pas
    # le recalage lui-même, avant que la mesure ne se recentre sur la fixation
    assert _ecart(np.add(store.load_map(key)["lesions"][1]["vox"], r["L2"]["shift"]), C) <= 5


def test_reference_voxel_of_an_old_map_does_not_matter(suivi):
    """Carte d'avant : voxel de référence déduit du seul recalage global (26 mm à côté) ; le recalage part de l'origine."""
    state, key, ouvrir = suivi
    m = store.load_map(key)
    m["lesions"][1]["vox"] = [int(v) for v in LES + B]
    store.save_map(key, m)
    assert _ecart(followup._follow(state, ouvrir(), key, None, 0.1)["rows"]["L2"]["peak"], C) <= 5


def test_shift_per_lesion_is_cached_with_its_origin(suivi, monkeypatch):
    state, key, ouvrir = suivi
    vol = ouvrir()
    a = followup._follow(state, vol, key, None, 0.1)
    k = calc_cache.align_key(state.fp(vol[4]), calc_cache.fingerprint(store.load_map(key)["folder"]))
    m, z = store.load_map(key), calc_cache.load_follow(vol[4], k)
    assert set(z["cache"]) == {"L1", "L2"} and z["vox"]["L2"] == [*m["lesions"][1]["vox"], "01/02/2026", *(int(v) for v in LES + B)]
    faits, vrai = [], tracking.local_shift
    for mod in (tracking, followup):
        monkeypatch.setattr(mod, "local_shift", lambda *x: faits.append(1) or vrai(*x))
    assert followup._follow(state, ouvrir(), key, None, 0.1)["rows"] == a["rows"] and not faits
    m["lesions"][1]["seen"]["01/02/2026"][0] += 1  # point d'origine changé : cette lésion seule est recalée
    store.save_map(key, m)
    followup._follow(state, ouvrir(), key, None, 0.1)
    assert len(faits) == 1
    state.series.reset()  # séance d'origine absente de la liste : le recalage fait depuis elle reste valable
    followup._follow(state, ouvrir(), key, None, 0.1)
    assert len(faits) == 1


def test_thumbnail_is_centred_on_the_registered_point_not_on_the_hottest_voxel(suivi):
    """Fixation plus chaude à 9 mm dans le canal : la mesure s'y recentre, la vignette reste au même endroit anatomique."""
    state, key, ouvrir = suivi
    vol = ouvrir()
    vol[0][tuple(LES + C + [3, 0, 0])] = 30
    r = followup._follow(state, vol, key, None, 0.1)["rows"]["L2"]
    pos = followup._thumb_grid(state, vol, key)["crops"][("01/03/2026", "L2")]["pos"]
    assert _ecart(r["peak"], C + [3, 0, 0]) == 0 and _ecart(pos, C) <= 5
    assert followup._ref_post(state, "/ref/record", {"key": key}, vol)["ok"]
    assert store.load_map(key)["dates"]["01/03/2026"]["values"]["L2"]["pos"] == pos
