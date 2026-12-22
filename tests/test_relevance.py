import json

import numpy as np

import relevance
from relevance import score

# lésion tissulaire isolée et intense (champs de petscan.analyze + organe)
TISSU = {"suv_max": 8.0, "suv_mean": 4.0, "sul_max": 6.0, "sul_peak": 4.5, "mtv_ml": 4.0, "physio": None, "organe": None}
CTX = {"foie": {"mean": 1.5, "sd": 0.2}, "sang": {"mean": 1.0, "sd": 0.1}, "hu": 40.0}   # seuil PERCIST 2,65


def _noms(r, effet):
    return {c["nom"] for c in r["criteres"] if c["effet"] == effet}


def test_measurable_without_confusion_is_to_review():
    r = score(TISSU, CTX)
    assert r["classe"] == "haute" and not _noms(r, "à vérifier") and not _noms(r, "fond")
    assert score({**TISSU, "organe": "près de Rate"}, CTX)["classe"] == "haute"        # organe non physiologique : neutre


def test_percist_threshold_and_blood_fallback():
    below = {**TISSU, "sul_peak": 2.5}                                                 # sous 1,5 x foie + 2 σ = 2,65
    assert score(below, CTX)["classe"] == "moyenne"
    assert score(below, {"sang": CTX["sang"]})["classe"] == "haute"                    # repli : 2 x sang + 2 σ = 2,2
    assert score(TISSU, {})["classe"] == "moyenne"                                     # aucune référence : jamais « à examiner »


def test_background_and_physiological_classes():
    assert score({**TISSU, "sul_max": 0.9}, CTX)["classe"] == "faible"                 # pas au-dessus du sang
    assert score({**TISSU, "organe": "dans Vessie"}, CTX)["classe"] == "faible"
    for les in ({**TISSU, "physio": "Vessie"}, {**TISSU, "organe": "près de Rein droit"}):   # contact : vérifier, pas écarter
        assert score(les, CTX)["classe"] == "moyenne"


def test_confusions_ask_for_a_check():
    for les, ctx in ((TISSU, {**CTX, "excretion": True}), (TISSU, {**CTX, "hu": -100.0}), (TISSU, {**CTX, "hu": -900.0}),
                     ({**TISSU, "suv_max": 20.0, "suv_mean": 5.0}, CTX), ({**TISSU, "flags": ["volume limité à la fenêtre"]}, CTX)):
        r = score(les, ctx)
        assert r["classe"] == "moyenne" and _noms(r, "à vérifier"), r


def test_small_lesion_is_noted_never_penalized():
    r = score({**TISSU, "mtv_ml": 0.2}, CTX)
    assert r["classe"] == "haute" and any(c["nom"] == "petite lésion" and not c["effet"] for c in r["criteres"])


def test_zone_edge_or_head_but_not_bone():
    from petscan import EXCL_BONE, EXCL_EDGE, EXCL_HEAD
    for z in (EXCL_EDGE, EXCL_HEAD):
        assert score({**TISSU, "exclu": z}, CTX)["classe"] == "moyenne"
    assert score({**TISSU, "exclu": EXCL_BONE}, CTX)["classe"] == "haute"


def test_annotate_sort_order():
    les = [relevance.annotate(dict(l), CTX) for l in ({**TISSU, "sul_max": 0.5}, TISSU, {**TISSU, "physio": "Vessie"})]
    assert [l["pertinence"] for l in les] == [0, 2, 1]


def test_proposition_table():
    from petscan import EXCL_BONE, EXCL_SPLEEN, EXCL_ZONES
    cas = (("suivre", TISSU, CTX), ("suivre", TISSU, {"sang": CTX["sang"]}),
           ("ecarter", {**TISSU, "sul_max": 0.9}, CTX), ("ecarter", {**TISSU, "organe": "dans Vessie"}, CTX),
           ("revoir", TISSU, {**CTX, "hu": -100.0}), ("revoir", {**TISSU, "physio": "Vessie"}, CTX),
           ("revoir", {**TISSU, "sul_peak": 2.5}, CTX),
           ("revoir", TISSU, {}), ("revoir", {**TISSU, "organe": "dans Vessie"}, None),       # ni foie ni sang : jamais « écarter »
           ("revoir", {**TISSU, "sul_peak": None, "sul_max": 0.9}, CTX),                      # SULpeak absent
           ("revoir", {**TISSU, "exclu": EXCL_BONE}, CTX), ("revoir", {**TISSU, "flags": [EXCL_SPLEEN]}, CTX),
           *(("revoir", {**TISSU, "sul_max": 0.9, "exclu": z}, CTX) for z in EXCL_ZONES))     # zone exclue : ni suivre ni écarter
    for attendu, les, ctx in cas:
        assert score(les, ctx)["proposition"] == attendu, (les, ctx)
        assert relevance.annotate(dict(les), ctx)["pertinence_proposition"] == attendu
    assert relevance.PROPOSITIONS == {"suivre": "suivre", "ecarter": "écarter", "revoir": "à revoir"}
    assert relevance.VERSION == 1


def test_excluded_zone_read_from_flags():
    """Lésion suivie : `tracking.track` range la zone exclue dans `flags`, sans champ `exclu`."""
    from petscan import EXCL_BONE, EXCL_EDGE, EXCL_HEAD
    for z in (EXCL_EDGE, EXCL_HEAD):
        assert score({**TISSU, "flags": [z]}, CTX) == score({**TISSU, "exclu": z}, CTX)
    assert score({**TISSU, "flags": [EXCL_BONE]}, CTX)["classe"] == "haute"


def test_stored_input_replays_the_same_score_and_known_reasons():
    from petscan import EXCL_EDGE
    pire = {**TISSU, "suv_max": 40.0, "organe": "dans Vessie", "exclu": EXCL_EDGE, "flags": ["volume limité à la fenêtre"], "name": "Jean Exemple"}
    for les, ctx in ((TISSU, CTX), (pire, {**CTX, "hu": -900.0, "excretion": True, "ganglion": True}), ({**TISSU, "sul_max": 0.5}, CTX), (TISSU, None)):
        e = json.loads(json.dumps(relevance.entree(les, ctx)))
        assert score(**e) == score(les, ctx) and "name" not in e["lesion"]
        assert set(relevance.motifs(score(les, ctx)["criteres"])) <= set(relevance.MOTIFS)
    assert set(relevance.motifs(score({**pire, "sul_max": 0.5}, {**CTX, "hu": -900.0, "excretion": True})["criteres"])) == set(relevance.MOTIFS)


def test_mean_without_max_does_not_crash():
    les = {k: v for k, v in TISSU.items() if k != "suv_max"}
    assert score(les, CTX)["classe"] == "haute"
    assert score({**les, "suv_max": None}, CTX)["classe"] == "haute"


def test_lesions_route_adds_relevance():
    from test_petscan import _phantom
    from test_viewer import _get, _server
    from viewer import State
    suv, sp, lab = _phantom()
    ct = np.where(lab > 0, 40, -1000).astype(np.float32)
    ct[50, 90, 20] = 40                       # lésion isolée : tissu au pic
    state = State()
    state.set(suv, sp, ct)
    state.organs = (lab, {})
    srv = _server(state)
    try:
        les = json.loads(_get(srv, "/lesions?thr=2.5")[1])
        assert all({"pertinence", "pertinence_classe", "pertinence_detail"} <= set(l) for l in les)
        assert [l["suv_max"] for l in les] == sorted((l["suv_max"] for l in les), reverse=True)   # ordre serveur inchangé
        vessie, iso = next(l for l in les if l["physio"] == "Vessie"), next(l for l in les if l["suv_max"] == 6.0)   # dans le foie, mesurable
        assert vessie["pertinence"] < iso["pertinence"] and iso["pertinence_classe"] == "haute"
        assert any(c["nom"] == "intensité" for c in iso["pertinence_detail"])             # foie trouvé
    finally:
        srv.shutdown()
