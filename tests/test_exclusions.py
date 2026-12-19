"""Zones exclues de l'analyse des lésions (bord du champ, tête, pegfilgrastim) : signalées, jamais supprimées. Fantômes."""
import json

import numpy as np

from method_percist import _why
from petscan import EXCL_EDGE, EXCL_HEAD, EXCL_BONE, EXCL_SPLEEN, excluder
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
    assert excluder(shape, sp, lab, head=True)((60 + 15, 30, 30)) is None   # auto sans cerveau : garde-fou poumons
    assert excluder(shape, sp, lab, head=True, head_mm=shape[0] * sp[0] - 70)((75, 30, 30)) == EXCL_HEAD   # réglage manuel : respecté, sans garde-fou
    lab[:] = 0
    lab[30:40, 10:20, 10:20] = 5                              # rate
    lab[50:60, 20:40, 20:40] = 10                             # vertèbre : coque d'os...
    lab[50:60, 24:36, 24:36] = 0                              # ...et cavité médullaire
    w = excluder(shape, sp, lab, bone=True, spleen=True)
    assert w((35, 15, 15)) == EXCL_SPLEEN and w((55, 30, 30)) == EXCL_BONE and w((55, 21, 21)) == EXCL_BONE
    assert excluder(shape, sp, lab, bone=True)((35, 15, 15)) is None and excluder(shape, sp, lab, spleen=True)((55, 21, 21)) is None
    assert w((55, 30, 50)) is None and excluder(shape, sp, lab)((35, 15, 15)) is None   # option décochée
    assert excluder(shape, sp, None, bone=True, spleen=True)((35, 15, 15)) is None                   # sans organes : rien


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


def test_track_new_fixations_measured_ahead_keep_the_serial_rule(monkeypatch):
    """Nouvelles fixations mesurées d'avance sur plusieurs fils : même liste qu'en série. Une candidate proche d'une nouvelle
    déjà retenue reste écartée, et la suivante, hors du lot mesuré d'avance, est mesurée quand même."""
    import tracking
    suv = np.ones((40, 40, 40), np.float32)
    suv[20, 20, 20], suv[20, 20, 24], suv[5, 5, 5] = 9.0, 8.0, 7.0   # A ; B à 8 mm de A (doublon) ; C loin
    monkeypatch.setattr(tracking, "NEW_SCAN", 2)                     # lot d'avance : A et B ; C se mesure en série
    _, new, total = track({"lesions": []}, suv, (2.0, 2.0, 2.0), thr=3, vmin=0)
    assert sorted(n["peak"] for n in new) == [[5, 5, 5], [20, 20, 20]] and total == 2


def test_head_auto_finds_neck_without_brain():
    shape, sp = (100, 40, 40), (4.0, 4.0, 4.0)
    lab = np.zeros(shape, np.uint8)
    lab[20:50, 10:30, 10:30] = 1                               # poumons jusqu'à z = 49
    body = np.ones((50, 20, 20), bool)
    body[:, :, 12:] = False                                    # corps 12 de large partout...
    body[35, :, 8:] = False                                    # ...sauf le cou, étroit (z = 70)
    w = excluder(shape, sp, lab, head=True, body=body)
    assert w((75, 20, 5)) == EXCL_HEAD and w((60, 20, 5)) is None


def test_track_origin_point_exact_and_others_recentered():
    """Lésion découverte à la date de la séance : mesurée et placée à son point d'origine tel quel (jamais déplacée sur un pic voisin plus
    chaud) ; à une autre date, la position de la carte + le décalage la recentre, la mesure prenant le pic local."""
    suv = np.ones((40, 40, 40), np.float32)
    suv[10, 10, 10], suv[10, 10, 13] = 5.0, 9.0                    # point d'origine modeste, voisin plus chaud à 4,5 mm (dans les 12 mm)
    sp = (1.5, 1.5, 1.5)
    m = {"ref_date": "01/04/2026", "lesions": [{"id": "L1", "vox": [10, 10, 10], "seen": {"01/07/2026": [10, 10, 10]}}]}
    rows, _, _ = track(m, suv, sp, date="01/07/2026")
    assert rows["L1"]["peak"] == [10, 10, 10] and rows["L1"]["shift"] == [0, 0, 0] and rows["L1"]["dist_mm"] == 0.0
    rows, _, _ = track(m, suv, sp, date="01/09/2026")              # autre séance : recentrée sur le pic local
    assert rows["L1"]["peak"] == [10, 10, 13]
    m = {"ref_date": "01/04/2026", "lesions": [{"id": "L1", "vox": [10, 10, 10]}]}          # 1re séance : voxel mémorisé exact
    assert track(m, suv, sp, date="01/04/2026")[0]["L1"]["peak"] == [10, 10, 10]
