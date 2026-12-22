"""Restes de la revue : lecture des lésions dans la liste des séances, écritures de carte sous verrou, page."""
import threading
import time

import pytest

import followup
import store
from page import PAGE
from test_revue_front import _segment
from test_series import _idle
from test_validation import D1, D2, L1, NEUVE, SP, _carte, _maj, _ouvrir, _pat, _seance, _suivie
from test_viewer import _get, _post, _server
from viewer import State

L2 = [20, 45, 62]     # 5,5 SUV, à 4 mm de la vessie (50 SUV)


def test_pool_read_is_exact_only_at_a_measured_peak():
    """Un point choisi par le lecteur (clic, « replacer ici ») se lit à son pic MESURÉ, organes physiologiques exclus : jamais la
    vessie voisine. Seul un voxel ramené par le recalage est cherché à ≤ 12 mm."""
    state = State()
    _ouvrir(state, D1)
    a_cote = [L1[0], L1[1], L1[2] + 2]                                  # clic à 4 mm du pic de L1 (8 SUV), dans la lésion (6,4)
    pres = [L2[0], L2[1] + 1, L2[2]]                                    # clic à 1 voxel du pic de L2, à 4 mm de la vessie
    key = _carte(state, a_cote, pres)
    m = store.load_map(key)
    assert m["lesions"][0]["vox"] == L1 and m["lesions"][0]["seen"] == {D1: a_cote}
    assert m["lesions"][1]["vox"] == L2 and m["lesions"][1]["seen"] == {D1: pres} and m["lesions"][1]["pic"] == {D1: L2}
    m["lesions"].append({**m["lesions"][0], "id": "L3", "since": D2, "seen": {D2: L1}, "pic": {D2: L1}, "vox": [L1[0], L1[1] + 2, L1[2]]})   # ajoutée d'une autre séance
    store.save_map(key, m)
    suv, ct, _ = _seance()
    state.series.add("refA", pre=(suv, SP, ct, _pat(D1)))
    _idle(state.series)
    try:
        lu = lambda: {i: r[0] for i, r in followup._srs_reads(state, store.load_map(key))[D1][1].items()}
        assert lu() == pytest.approx({"L1": 8.0, "L2": 5.5, "L3": 8.0}, abs=0.06)   # L2 : pic mesuré, jamais la vessie voisine
        assert followup._srs_reads(state, store.load_map(key))[D1][1]["L2"][2].tolist() == pres   # la vignette reste centrée sur le clic
        assert _maj(state, "place", key, id="L2", vox=[L2[0], L2[1], L2[2] + 1])["ok"]          # « replacer ici », à 2 mm
        m = store.load_map(key)
        assert m["lesions"][1]["vox"] == [L2[0], L2[1], L2[2] + 1] and m["lesions"][1]["pic"] == {D1: L2}
        assert lu()["L2"] == pytest.approx(5.5, abs=0.06)               # replacée : son pic mesuré, pas la vessie à ≤ 12 mm
        assert _maj(state, "merge", key, id="L3", into="L1")["ok"]      # fusion : le point repris de L3 garde son pic mesuré
        m = store.load_map(key)
        assert m["lesions"][0]["seen"] == {D1: a_cote, D2: L1} and m["lesions"][0]["pic"] == {D1: L1, D2: L1}
        for l in m["lesions"]:                                          # carte d'avant le champ `pic` : voxel mémorisé de la référence
            del l["pic"]
        store.save_map(key, m)
        assert lu() == pytest.approx({"L1": 8.0, "L2": 5.5}, abs=0.06)
    finally:
        state.series.reset()


def test_card_writes_of_the_viewer_wait_for_the_card_lock():
    """/data/delete et /work/suivi n'écrivent pas une carte au milieu d'une mise à jour /ref/* (même verrou)."""
    state = State()
    _ouvrir(state, D1)
    key = _carte(state)
    avant = store.load_map(key)
    state.work_map = {**avant, "unit": "SUV"}
    srv = _server(state)
    try:
        for appel, apres in ((lambda: _post(srv, "/work/suivi", {"replace": True}), state.work_map),
                             (lambda: _get(srv, f"/data/delete?what=patient&key={key}&confirm=1"), None)):
            with followup._CARTE:
                fil = threading.Thread(target=appel)
                fil.start()
                time.sleep(0.4)
                assert store.load_map(key) == avant, apres
            fil.join(10)
            assert store.load_map(key) == apres
            avant = apres
    finally:
        srv.shutdown()


def test_decision_on_a_new_fixation_is_judged_as_listed():
    """Seuil du tableau changé après le suivi : la décision garde l'entrée de la fixation que la liste affiche."""
    state = State()
    vol, key, new = _suivie(state)
    n = next(n for n in new if tuple(n["peak"]) == NEUVE)
    vue = next(l for l in state.follow["det"] if l["peak"] == n["detection"])
    state.les_last = (vol[0], 6.5, followup._lesions(state, vol, 6.5))
    autre = next(l for l in state.les_last[2] if l["peak"] == n["detection"])
    assert autre["mtv_ml"] < vue["mtv_ml"]
    assert _maj(state, "ignore", key, vox=n["peak"])["ok"]
    assert store.load_map(key)["decisions"][-1]["entree"]["lesion"]["mtv_ml"] == vue["mtv_ml"]


def test_page_shows_the_save_warning_and_retries_by_rules():
    s = _segment('$("wsave").onclick', "\n};")
    assert "r.avertissement" in s and s.index("r.error") < s.index("r.avertissement")
    r = _segment("function orgFailed(r)", "\n}\n")
    assert 'computeOrgans("regles")' in r and '"totalseg"' not in r    # jamais TotalSegmentator seul pendant des minutes
