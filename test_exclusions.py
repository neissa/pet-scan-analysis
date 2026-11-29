"""Zones exclues de l'analyse des lésions (bord du champ, tête, pegfilgrastim) : signalées, jamais supprimées. Fantômes."""
import json

import numpy as np

from method_percist import _why
from petscan import EXCL_EDGE, EXCL_HEAD, EXCL_PEG, excluder
from test_viewer import _get, _server
from viewer import State, track


def test_excluder_edge_head_and_pegfilgrastim():
    shape, sp = (100, 60, 60), (2.0, 2.0, 2.0)
    w = excluder(shape, sp)                                   # défaut : 5 mm du bord
    assert w((2, 30, 30)) == EXCL_EDGE and w((3, 30, 30)) is None and w((50, 30, 58)) == EXCL_EDGE
    assert excluder(shape, sp, edge_mm=0)((0, 30, 30)) is None   # 0 = désactivé
    assert excluder(shape, sp, edge_mm=20)((9, 30, 30)) == EXCL_EDGE
    lab = np.zeros(shape, np.uint8)
    lab[80:95, 20:40, 20:40] = 9                              # cerveau : tête à partir de son bas (z = 80)
    w = excluder(shape, sp, lab, head=True)
    assert w((80, 30, 30)) == EXCL_HEAD and w((79, 30, 30)) is None
    assert excluder(shape, sp, head=True, head_mm=40)((80, 30, 30)) == EXCL_HEAD   # sans organes : 40 mm du haut
    assert excluder(shape, sp, head=True, head_mm=40)((79, 30, 30)) is None
    lab[:] = 0
    lab[60:70, 20:40, 20:40] = 1                              # poumon jusqu'à z = 69 : tête au moins 100 mm plus haut
    assert excluder(shape, sp, lab, head=True, head_mm=100)((60 + 15, 30, 30)) is None
    lab[:] = 0
    lab[30:40, 10:20, 10:20] = 5                              # rate
    lab[50:60, 20:40, 20:40] = 10                             # vertèbre : coque d'os...
    lab[50:60, 24:36, 24:36] = 0                              # ...et cavité médullaire
    w = excluder(shape, sp, lab, peg=True)
    assert w((35, 15, 15)) == EXCL_PEG and w((55, 30, 30)) == EXCL_PEG and w((55, 21, 21)) == EXCL_PEG
    assert w((55, 30, 50)) is None and excluder(shape, sp, lab)((35, 15, 15)) is None   # option décochée
    assert excluder(shape, sp, None, peg=True)((35, 15, 15)) is None                   # sans organes : rien


def test_percist_excludes_flagged_zone():
    v = {"suv_max": 5.0, "flags": [EXCL_HEAD], "contact": []}
    assert _why(v) == EXCL_HEAD and _why({**v, "flags": []}) == ""


def test_lesions_route_flags_excluded_without_removing():
    z, y, x = np.mgrid[:40, :40, :40]
    suv = np.ones((40, 40, 40), np.float32)
    suv[(z - 20) ** 2 + (y - 20) ** 2 + (x - 20) ** 2 <= 4] = 6.0   # au centre
    suv[0:2, 19:22, 19:22] = 5.0                                    # au bord inférieur du champ
    state = State()
    state.set(suv, (2.0, 2.0, 2.0), None, {}, "fantome")
    srv = _server(state)
    try:
        les = json.loads(_get(srv, "/lesions?thr=2.5")[1])
        assert len(les) == 2 and les[0]["exclu"] is None and les[1]["exclu"] == EXCL_EDGE and les[1]["valide"] is False
        les = json.loads(_get(srv, "/lesions?thr=2.5&edge=0")[1])
        assert [l["exclu"] for l in les] == [None, None] and "valide" not in les[1]
        suv[38:40, 19:22, 19:22] = 5.0                              # en haut du volume (tête vers les z croissants)
        state.set(suv, (2.0, 2.0, 2.0), None, {}, "fantome")
        les = json.loads(_get(srv, "/lesions?thr=2.5&edge=0&head=1&head_mm=10")[1])   # sans organes : 10 mm du haut
        assert sorted(str(l["exclu"]) for l in les) == ["None", "None", EXCL_HEAD]
    finally:
        srv.shutdown()


def test_track_flags_followed_and_new_fixations_in_excluded_zone():
    suv = np.ones((40, 40, 40), np.float32)
    suv[1, 20, 20], suv[38, 10, 30], suv[20, 20, 20] = 8.0, 7.0, 6.0   # suivie au bord, nouvelle au bord, nouvelle au centre
    m = {"lesions": [{"id": "L1", "vox": [1, 20, 20]}]}
    sp = (2.0, 2.0, 2.0)
    rows, new, total = track(m, suv, sp, thr=3, vmin=0, why=excluder(suv.shape, sp))
    assert EXCL_EDGE in rows["L1"]["flags"] and total == 2                       # suivie : mesurée et signalée
    assert [n["exclu"] for n in new] == [None, EXCL_EDGE] and new[0]["peak"] == [20, 20, 20]   # nouvelle exclue : en dernier
    rows, new, _ = track(m, suv, sp, thr=3, vmin=0)
    assert rows["L1"]["flags"] == [] and all(n["exclu"] is None for n in new)
