"""Validation des fixations : contexte commun de /lesions et de /follow, décisions du lecteur dans la carte, export."""
import threading
import time

import numpy as np
import pytest

import followup
import relevance
import store
from test_series import _idle
from test_viewer import _session
from viewer import _THUMBS, State

SP = (2.0, 2.0, 2.0)
D1, D2, D3 = "01/04/2026", "01/07/2026", "01/10/2026"
L1, NEUVE, FOIE = [40, 45, 30], (55, 45, 60), (58, 45, 30)


def _pat(date):
    return {"Identifiant": "PH-0009", "Naissance": "01/01/1950", "Date de l'examen": date}


def _seance(d=(0, 0, 0), v=8.0, neuve=NEUVE, organes=True):
    """(suv, ct, organes) : L1, L2 au contact de la vessie, un foie homogène et une nouvelle fixation, décalés de d voxels."""
    suv, ct, lab = _session(d, v, neuve)
    z, y, x = np.mgrid[:80, :90, :90]
    foie = (z - FOIE[0] - d[0]) ** 2 + (y - FOIE[1] - d[1]) ** 2 + (x - FOIE[2] - d[2]) ** 2 <= 144
    if organes:
        lab[foie & (lab == 0)] = 4
    return suv, ct, lab


def _ouvrir(state, date, d=(0, 0, 0), folder="refA", **kw):
    suv, ct, lab = _seance(d, **kw)
    state.set(suv, SP, ct, _pat(date), folder)
    state.organs = (lab, {})
    return state.vol


def _maj(state, op, key, **kw):
    return followup._ref_post(state, "/ref/update", {"key": key, "op": op, **kw}, state.vol)


def _carte(state, *vox):
    return followup._ref_post(state, "/ref/define", {"lesions": [{"vox": list(v)} for v in vox or (L1,)]}, state.vol)["key"]


# --- B0 : un seul contexte ---

def test_same_class_and_criteria_in_lesions_and_follow():
    """Un même pic a la même classe, les mêmes critères et la même proposition dans le tableau et dans les nouvelles fixations."""
    state = State()
    vol = _ouvrir(state, D1)
    key = _carte(state)
    suv = vol[0]
    suv[FOIE], suv[NEUVE], suv[NEUVE[0] + 1, NEUVE[1], NEUVE[2]] = 9.0, 7.0, 7.0   # foyer dans le foie ; pics à égalité : la mesure se recentre
    les = {tuple(l["peak"]): l for l in followup._lesions(state, vol, 2.5)}
    new = followup._follow(state, vol, key, 2.5, 0.0)["new"]
    vus = [(n, les.get(tuple(n["peak"])) or les[tuple(n["detection"])]) for n in new]
    assert len(vus) == 2 and any(tuple(n["peak"]) == FOIE and n["organe"] == "dans Foie" for n in new)
    for n, l in vus:
        for k in ("organe", "exclu", "excretion", "pertinence", "pertinence_classe", "pertinence_proposition", "pertinence_detail"):
            assert n[k] == l[k], (n["peak"], k)


def test_hot_focus_without_urinary_tract_is_possible_excretion_everywhere():
    """Reins non segmentés (CT non injecté) : un foyer > 20 SUV est « excrétion possible » dans /lesions comme à la mesure."""
    state = State()
    vol = _ouvrir(state, D1)
    vol[0][NEUVE] = 30.0
    l = next(l for l in followup._lesions(state, vol, 2.5) if tuple(l["peak"]) == NEUVE)
    assert "excrétion possible" in followup.measure_at(vol[0], SP, NEUVE, 1.0, state.organs[0])["flags"]
    assert l["excretion"] is True and any(c["nom"] == "excrétion possible" for c in l["pertinence_detail"])


def test_failed_segmentation_is_said_and_follow_refused():
    state = State()
    vol = _ouvrir(state, D1)
    key = _carte(state)
    state.organs = None
    assert "en cours" in followup._follow(state, vol, key, None, 0.1)["error"]
    state.org_failed = vol
    err = followup._follow(state, vol, key, None, 0.1)["error"]
    assert "indisponibles" in err and "en cours" not in err


# --- B0 : bugs de la carte ---

def _pool(state, *seances):
    """Liste des séances : (dossier, date, décalage) ; rend {dossier: id}."""
    ids = {}
    for folder, date, d in seances:
        suv, ct, _ = _seance(d)
        ids[folder] = state.series.add(folder, pre=(suv, SP, ct, _pat(date)))
    _idle(state.series)
    return ids


def test_add_without_follow_is_stored_in_the_frame_of_the_card():
    """Référence de la liste ≠ séance de la carte : le voxel mémorisé reste celui de la séance de la carte."""
    d = (3, -4, 5)
    state = State()
    _ouvrir(state, D1)
    key = _carte(state)
    ids = _pool(state, ("refA", D1, (0, 0, 0)), ("sB", D2, d))
    assert state.series.set_ref(ids["sB"])
    _idle(state.series)
    _ouvrir(state, D2, d, "sB")
    assert _maj(state, "add", key, vox=[a + b for a, b in zip(NEUVE, d)])["ok"]
    vox = store.load_map(key)["lesions"][-1]["vox"]
    assert max(abs(a - b) for a, b in zip(vox, NEUVE)) <= 1, vox


def test_removed_lesion_leaves_nothing_to_the_next_one():
    """Retirer L2 puis ajouter un point : ni son identifiant, ni ses mesures, ni ses vignettes ne passent à la suivante."""
    _THUMBS.clear()
    state = State()
    _ouvrir(state, D1)
    key = _carte(state, L1, [20, 45, 62])
    vol = _ouvrir(state, D2)
    assert set(followup._follow(state, vol, key, None, 0.1)["rows"]) == {"L1", "L2"}
    assert _maj(state, "remove", key, id="L2") == {"ok": True}
    assert not any("L2" in c for (k, _), (_, c) in _THUMBS.items() if k == key)
    assert _maj(state, "add", key, vox=list(NEUVE))["ok"]
    assert [l["id"] for l in store.load_map(key)["lesions"]] == ["L1", "L3"]
    assert followup._ref_post(state, "/ref/record", {"key": key}, vol) == {"ok": True}
    assert set(store.load_map(key)["dates"][D2]["values"]) == {"L1"}


def test_thumb_grid_is_kept_until_something_changes(monkeypatch):
    _THUMBS.clear()
    state = State()
    vol = _ouvrir(state, D1)
    key = _carte(state)
    _THUMBS.clear()                                                      # sans capture : recadrages faits depuis la séance affichée
    n, coupe = [], followup.thumb_crop
    monkeypatch.setattr(followup, "thumb_crop", lambda *a, **k: n.append(1) or coupe(*a, **k))
    g = followup._thumb_grid(state, vol, key)
    assert len(n) == 1 and followup._thumb_grid(state, vol, key) is g and len(n) == 1
    assert _maj(state, "name", key, id="L1", value="Cible")["ok"]
    assert followup._thumb_grid(state, vol, key)["lesions"][0]["name"] == "Cible"
    assert _maj(state, "add", key, vox=list(NEUVE))["ok"]
    assert followup._thumb_grid(state, vol, key)["have"] == {D1: ["L1", "L2"]}


def test_simultaneous_updates_are_both_kept(monkeypatch):
    state = State()
    _ouvrir(state, D1)
    key = _carte(state)
    lire = store.load_map
    monkeypatch.setattr(store, "load_map", lambda k: (lire(k), time.sleep(0.2))[0])
    fils = [threading.Thread(target=_maj, args=(state, "ignore", key), kwargs={"vox": v}) for v in ([20, 20, 20], [60, 60, 60])]
    [f.start() for f in fils], [f.join() for f in fils]
    assert sorted(x["vox"] for x in lire(key)["ignores"]) == [[20, 20, 20], [60, 60, 60]]


# --- export ---

@pytest.mark.parametrize("champ", ["status", "organe", "unit", "flags", "contact", "cancer", "methode"])
def test_export_drops_free_text_of_an_imported_card(champ):
    assert store._pseudo({champ: "Jean Exemple"}) == {} and store._pseudo({champ: ["Jean Exemple"]}) == {champ: []}


def test_export_keeps_the_vocabulary_of_the_app():
    import totalseg
    from petscan import BELOW, EXCL_ZONES, WINDOW
    garde = {"organe": ["dans Foie", "près de Vessie", f"dans {totalseg.NAMES[6][0]}", None], "contact": ["Rein droit"],
             "flags": ["excrétion possible", BELOW, WINDOW, *EXCL_ZONES], "unit": ["SUL", "SUV"], "status": ["valide", "exclu"],
             "cancer": ["dsrct"], "methode": ["percist", "recist11"]}
    assert store._pseudo(garde) == garde
