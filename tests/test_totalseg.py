"""TotalSegmentator à la demande, avec un faux moteur : ni PyTorch ni réseau."""
import numpy as np
import pytest

import totalseg
from organs import BONES, ORGANS, PHYSIO


def test_table_covers_every_class():
    assert set(totalseg.NAMES) == set(range(1, 122))
    assert all(b == 0 or b in ORGANS for b in totalseg.BASE.values())
    assert all(totalseg.BASE[i] in BONES for i in totalseg.BONE_IDS)
    # la pertinence compare les noms : une structure physiologique porte exactement celui des règles
    assert all(totalseg.NAMES[i][0] == ORGANS[b][0] for i, b in totalseg.BASE.items() if b in PHYSIO)


def _volumes():
    ct = np.full((40, 40, 40), -1000, np.int16)
    ct[:, 5:35, 5:35] = 40
    ct[0:8, 12:24, 24:34] = 400            # os que le faux modèle ne donne pas (extrémité)
    return np.ones(ct.shape, np.float32), ct


def test_segment_splits_base_and_detail(monkeypatch):
    suv, ct = _volumes()
    seg = np.zeros(ct.shape, np.uint8)
    seg[10:30, 10:20, 8:14] = 12           # poumon droit, lobe supérieur
    seg[10:30, 10:20, 26:32] = 10          # poumon gauche
    seg[12:18, 24:28, 18:22] = 36          # vertèbre T8
    seg[20:26, 14:20, 16:22] = 7           # pancréas : pas d'équivalent dans les règles
    seg[0:40, 28:32, 20:24] = 52           # aorte sur toute la hauteur
    monkeypatch.setattr(totalseg, "_run", lambda c, sp: seg.copy())
    labels, info, detail = totalseg.segment(suv, ct, (4, 4, 4))
    assert labels[20, 15, 10] == 1 and labels[20, 15, 28] == 2 and labels[14, 25, 20] == 16 and labels[22, 16, 18] == 0
    assert detail[14, 25, 20] == 36 and info[36]["nom"] == "Vertèbre T8" and info[7]["nom"] == "Pancréas"
    assert labels[20, 30, 22] == 11 and labels[38, 30, 22] == 0 and detail[38, 30, 22] == 52   # base : thorax seulement
    assert detail[3, 17, 29] == 121 and labels[3, 17, 29] == 10
    assert info[7]["volume_ml"] == pytest.approx(6 * 6 * 6 * 0.064)


def test_unavailable_gives_a_reason_and_a_guide(monkeypatch, tmp_path):
    monkeypatch.setenv("PETSCAN_TOTALSEG", str(tmp_path / "absent.exe"))
    assert totalseg.python() is None
    with pytest.raises(RuntimeError, match="pas installé"):
        totalseg._run(np.zeros((4, 4, 4), np.int16), (4, 4, 4))
    steps = totalseg.guide()
    assert len(steps) == 6 and all(s["titre"] and s["commande"] for s in steps)
    assert "send_usage_stats" in steps[-1]["commande"]


def test_runner_failure_reports_last_line_and_keeps_stats_off(monkeypatch, tmp_path):
    import json
    import sys
    monkeypatch.setattr(totalseg, "python", lambda: sys.executable)
    monkeypatch.setattr(totalseg, "_home", lambda: tmp_path)
    monkeypatch.setattr(totalseg, "_RUNNER", "raise SystemExit('panne voulue')")
    with pytest.raises(RuntimeError, match="panne voulue"):
        totalseg._run(np.zeros((4, 4, 4), np.int16), (4, 4, 4))
    assert json.loads((tmp_path / "config.json").read_text())["send_usage_stats"] is False


def test_runner_round_trip_keeps_axes(monkeypatch, tmp_path):
    """Le CT passe en (x, y, z) avec un repère RAS et revient en (z, y, x)."""
    import sys
    monkeypatch.setattr(totalseg, "python", lambda: sys.executable)
    monkeypatch.setattr(totalseg, "_home", lambda: tmp_path)
    monkeypatch.setattr(totalseg, "_RUNNER", "import numpy as np\nz = np.load('ct.npz')\n"
                        "assert z['data'].shape == (5, 4, 3) and list(np.diag(z['affine'])) == [-3, -2, 4, 1]\n"
                        "np.save('seg.npy', z['data'].astype(np.uint8))\n")
    ct = np.arange(60, dtype=np.int16).reshape(3, 4, 5)
    np.testing.assert_array_equal(totalseg._run(ct, (4, 2, 3)), ct)


def _wait(state):
    import time
    for _ in range(200):
        if not state.job["running"]:
            return
        time.sleep(0.05)
    raise AssertionError("recalcul sans fin")


def test_recompute_replaces_organs_and_cache_and_keeps_them_on_failure(monkeypatch, tmp_path):
    import calc_cache
    import store
    import viewer
    monkeypatch.setattr(store, "DIR", tmp_path / "data")
    monkeypatch.setattr(calc_cache, "FORCED_OFF", False)
    study = tmp_path / "etude"
    study.mkdir()
    (study / "f").write_bytes(b"x")
    suv, sp, ct = viewer.demo()
    rules, ts = np.zeros(suv.shape, np.uint8), np.full(suv.shape, 4, np.uint8)
    monkeypatch.setattr(viewer, "detect_nodes", lambda *a, **k: [])
    monkeypatch.setattr(totalseg, "segment", lambda *a: (ts, {5: {"nom": "Foie"}}, ts + 1))
    state = viewer.State()
    state.set(suv, sp, ct, None, str(study))
    assert state.recompute_organs("totalseg")           # organes pas encore calculés : refus
    state.organs = (rules, {})
    fp = calc_cache.fingerprint(str(study), None)
    calc_cache.save_nodes(str(study), fp, [{"vieux": 1}], "totalseg")
    gen = state.gen
    assert state.recompute_organs("totalseg") is None
    _wait(state)
    assert len(state.organs) == 3 and state.gen > gen and not state.job["error"]
    assert calc_cache.load_nodes(str(study), fp, "totalseg") == []   # les anciens ganglions sont oubliés, puis recalculés
    back = calc_cache.load_organs(str(study), fp)
    assert len(back) == 3 and back[2][0, 0, 0] == 5      # relu tel quel à la réouverture

    def boom(*a):
        raise RuntimeError("panne")
    monkeypatch.setattr(totalseg, "segment", boom)
    state.recompute_organs("totalseg")
    _wait(state)
    assert state.job["error"] == "panne" and len(state.organs) == 3

    monkeypatch.setattr(viewer, "segment_organs", lambda *a, **k: (rules, {}))
    state.recompute_organs("regles")
    _wait(state)
    assert len(state.organs) == 2 and len(calc_cache.load_organs(str(study), fp)) == 2
    assert len(calc_cache.load_organs(str(study), fp, "totalseg")) == 3   # les deux méthodes restent en cache
    monkeypatch.setattr(totalseg, "segment", boom)                      # retour à TotalSegmentator : repris du cache, sans recalcul
    assert state.recompute_organs("totalseg") is None
    _wait(state)
    assert len(state.organs) == 3 and not state.job["error"] and len(calc_cache.load_organs(str(study), fp)) == 3


def test_chosen_method_applies_to_every_session(monkeypatch, tmp_path):
    import store
    import viewer
    suv, sp, ct = viewer.demo()
    rules, ts = np.zeros(suv.shape, np.uint8), np.full(suv.shape, 4, np.uint8)
    monkeypatch.setattr(viewer, "detect_nodes", lambda *a, **k: [])
    monkeypatch.setattr(viewer, "segment_organs", lambda *a, **k: (rules, {}))
    monkeypatch.setattr(totalseg, "segment", lambda *a: (ts, {}, ts + 1))
    monkeypatch.setattr(totalseg, "python", lambda: "py")
    store.set_config(org_method="totalseg")
    state = viewer.State()
    for _ in range(2):  # chaque séance ouverte passe à la représentation choisie
        state.set(suv, sp, ct)
        state._organs(state.vol, None)
        _wait(state)
        assert len(state.organs) == 3
    store.set_config(org_method="regles")
    state.follow_pref()
    _wait(state)
    assert len(state.organs) == 2


def test_runner_gets_the_body_only_and_result_goes_back_in_place(monkeypatch, tmp_path):
    import sys
    monkeypatch.setattr(totalseg, "python", lambda: sys.executable)
    monkeypatch.setattr(totalseg, "_home", lambda: tmp_path)
    monkeypatch.setattr(totalseg, "_RUNNER", "import numpy as np\nz = np.load('ct.npz')\n"
                        "np.save('seg.npy', (z['data'] > 0).astype(np.uint8))\n")
    ct = np.full((60, 60, 60), -1000, np.int16)
    ct[10:50, 20:40, 15:45] = 40
    box = totalseg._body_box(ct)
    assert ct[box].size < ct.size / 2
    out = totalseg._run(ct, (4, 4, 4))
    assert out.shape == ct.shape and out[30, 30, 30] == 1 and out[:5].max() == 0 and out[30, 5, 5] == 0


def test_no_ct_copy_stays_in_temp(monkeypatch, tmp_path):
    """Le lanceur écrit ses temporaires dans le dossier de NETScan ; les restes d'un arrêt brutal sont purgés."""
    import os
    import sys
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(totalseg, "python", lambda: sys.executable)
    monkeypatch.setattr(totalseg, "_home", lambda: tmp_path / "home")
    monkeypatch.setattr(totalseg, "_RUNNER", """
import os, tempfile
import numpy as np
assert os.path.samefile(tempfile.gettempdir(), os.getcwd())
np.save('seg.npy', np.zeros(np.load('ct.npz')['data'].shape, np.uint8))
""")
    old, new = tmp_path / "netscan-ts-vieux", tmp_path / "netscan-ts-recent"
    old.mkdir()
    new.mkdir()
    os.utime(old, (0, 0))
    totalseg._run(np.zeros((4, 4, 4), np.int16), (4, 4, 4))
    assert sorted(p.name for p in tmp_path.glob("netscan-ts-*")) == ["netscan-ts-recent"]


def _bassin():
    """Fantôme (4 mm) du côté droit : rein, L3 à S1, psoas, artère iliaque, vessie, identifiants TotalSegmentator."""
    det = np.zeros((60, 50, 60), np.uint8)
    det[42:53, 30:39, 12:20] = 2                    # rein droit
    for v, z in ((29, 36), (28, 30), (27, 24), (26, 18)):
        det[z:z + 4, 32:39, 28:34] = v              # L3, L4, L5, S1
    det[22:46, 28:36, 21:27] = 89                   # psoas droit
    det[12:23, 24:27, 22:25] = 66                   # artère iliaque droite
    det[3:11, 20:30, 25:36] = 21                    # vessie
    return det, np.full(det.shape, 40, np.int16)


def test_trace_guide_stays_in_front_of_psoas_and_follows_urine():
    det, ct = _bassin()
    sp = (4, 4, 4)
    path = totalseg.trace_guide(np.ones(det.shape, np.float32), ct, det, sp, True)
    assert not np.isin(det[tuple(path.T)], (89, 66, 28)).any()          # sans urine : ni muscle, ni artère, ni os
    assert all(y < 28 for z, y, x in path if 28 <= z <= 40)             # devant le psoas
    suv = np.ones(det.shape, np.float32)
    suv[26:40, 24:26, 18:20] = 20                                       # urine 2 cm en dehors de la ligne attendue
    path = totalseg.trace_guide(suv, ct, det, sp, True)
    assert sum(suv[tuple(v)] > 10 for v in path) >= 10
    assert totalseg.trace_guide(suv, ct, det, sp, False) is None        # pas de rein gauche
    det[np.isin(det, (89, 66))] = 0
    assert totalseg.trace_guide(suv, ct, det, sp, True) is None         # aucun repère : l'appelant garde les règles
