import json
import re
import shutil
import subprocess

import numpy as np
import pytest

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
                     ({**TISSU, "organe": "dans Côlon"}, CTX), ({**TISSU, "flags": ["volume limité à la fenêtre"]}, CTX)):
        r = score(les, ctx)
        assert r["classe"] == "moyenne" and _noms(r, "à vérifier"), r


def test_intense_focus_and_bowel_neighbour_are_not_penalized():
    for les, ctx in (({**TISSU, "suv_max": 20.0, "suv_mean": 5.0}, CTX), ({**TISSU, "organe": "près de Côlon"}, CTX)):
        assert (score(les, ctx)["classe"], score(les, ctx)["score"]) == ("haute", 100)


def test_sarcoma_expert_only_raises_clear_abdominal_foci():
    faible = {**TISSU, "sul_peak": 1.8, "organe": "près de Côlon"}                     # sous le seuil PERCIST 2,65
    s = lambda k, les=faible, **c: score(les, {**CTX, **c, "contraste": k})
    assert (score(faible, CTX)["classe"], score(faible, CTX)["score"] < 50) == ("moyenne", True)   # autres cancers : inchangé
    assert (s(2.5)["classe"], s(2.5)["score"], s(2.5)["proposition"]) == ("haute", 50, "suivre")
    assert s(2.4) == score(faible, CTX) == s(None)
    for les, c in (({**faible, "organe": "dans Côlon"}, {}), ({**faible, "organe": "près de Poumon droit"}, {}), ({**faible, "organe": None}, {}), (faible, {"excretion": True}), (faible, {"os": True}), (faible, {"foie": None, "sang": None})):
        assert s(9.0, les, **c) == score(les, {**CTX, **c})                            # autre explication, autre région ou aucune référence
    assert s(9.0, {**faible, "sul_peak": 4.5})["score"] == 100                         # ne rabaisse jamais


def _petits():
    """Trois fixations : foyer net de 0,03 ml, voisin de même volume sans contraste, lésion de 0,5 ml."""
    les = [relevance.annotate({**TISSU, "sul_peak": 1.8, "organe": "près de Aorte", "mtv_ml": v, "peak": [z, 20, 20], "suv_max": 5.0}, {**CTX, "contraste": c})
           for z, v, c in ((5, 0.03, 3.0), (20, 0.03, 1.2), (35, 0.5, 1.2))]
    return les, {0: [1, 1, 1], 0.1: [1, 0, 1], 0.2: [0, 0, 1], 1: [0, 0, 0]}          # volume minimum relevé : vaut pour tous


def test_small_clear_foci_pass_the_default_volume_filter():
    from tracking import track
    les, attendu = _petits()
    assert [l["pertinence_net"] for l in les] == [True, False, False]
    suv = np.ones((40, 40, 40), np.float32)
    for l in les:
        suv[tuple(l["peak"])] = l["suv_max"]
    for vmin, vus in attendu.items():
        assert [relevance.vol_ok(l, vmin) for l in les] == [bool(v) for v in vus]
        _, new, total = track({"lesions": []}, suv, (2.0, 2.0, 2.0), thr=3, vmin=vmin, det=les)   # nouvelles fixations du suivi
        assert total == sum(vus) and sorted(n["peak"][0] for n in new) == [l["peak"][0] for l, v in zip(les, vus) if v]


@pytest.mark.skipif(shutil.which("node") is None, reason="node absent")
def test_page_and_avatar_apply_the_same_volume_rule():
    from pathlib import Path
    web = Path(relevance.__file__).with_name("web")
    page = re.search(r"const volOk = .*;", (web / "commun.js").read_text(encoding="utf-8"))[0]
    avatar = re.search(r"r\.filter\(l => (\(l\.mtv_ml .*?\)\)) && \(", (web / "avatar.html").read_text(encoding="utf-8"))[1]
    les, attendu = _petits()
    js = f"{page} const av = (l, vmin) => {avatar}; const [les, vs] = {json.dumps([les, list(attendu)])};" \
         "console.log(JSON.stringify([volOk, av].map(f => vs.map(v => les.map(l => +f(l, v))))))"
    out = subprocess.run([shutil.which("node"), "-e", js], capture_output=True, text=True, encoding="utf-8", check=True).stdout
    assert json.loads(out) == [list(attendu.values())] * 2


def test_sarcoma_expert_follows_the_patient_card(tmp_path, monkeypatch):
    import store
    from followup import _sarcome
    monkeypatch.setattr(store, "DIR", tmp_path)
    p = {"Identifiant": "TEST", "Naissance": ""}
    assert not _sarcome(p) and not _sarcome(None) and not list(tmp_path.iterdir())     # aucune carte : rien n'est écrit
    key = store.patient_key(p, create=True)
    for cancer, attendu in (("dsrct", True), ("general", False)):
        store.save_map(key, {"analyse": {"cancer": cancer}, "lesions": []})
        assert _sarcome(p) is attendu
    monkeypatch.setattr(store, "load_map", lambda k: (_ for _ in ()).throw(store.Locked()))
    assert not _sarcome(p)


def test_local_contrast_measured_around_the_peak():
    from followup import _contraste
    sp, suv = np.array((3.0, 2.0, 2.0)), np.full((40, 60, 60), 2.0, np.float32)
    suv[20, 30, 30] = suv[19, 30, 30] = 12.0                                           # le foyer lui-même (< 15 mm) ne compte pas
    assert _contraste(suv, sp, [20, 30, 30]) == 6.0
    suv[:, :, 34:] = 0.0                                                               # air : exclu du voisinage
    assert _contraste(suv, sp, [20, 30, 30]) == 6.0 and _contraste(suv, sp, [0, 0, 0]) == 1.0
    assert _contraste(np.zeros((9, 9, 9)), sp, [4, 4, 4]) is None


def test_small_lesion_is_noted_never_penalized():
    r = score({**TISSU, "mtv_ml": 0.2}, CTX)
    assert r["classe"] == "haute" and any(c["nom"] == "petite lésion" and not c["effet"] for c in r["criteres"])


def test_every_excluded_zone_goes_down_the_list():
    from petscan import EXCL_ZONES
    for z in EXCL_ZONES:                                                               # pegfilgrastim compris
        r = score({**TISSU, "exclu": z}, CTX)
        assert (r["classe"], r["score"], r["proposition"]) == ("moyenne", 25, "revoir")


def test_annotate_sort_order():
    les = [relevance.annotate(dict(l), CTX) for l in ({**TISSU, "sul_max": 0.5}, TISSU, {**TISSU, "physio": "Vessie"})]
    assert [l["pertinence"] for l in les] == [10, 100, 50]                             # 3 x le foie : intensité au plafond


def test_score_grows_with_the_liver_ratio_and_stays_consistent_with_the_class():
    n = lambda q, **kw: score({**TISSU, "sul_max": 9.0, "sul_peak": q * 1.5, **kw}, CTX)
    s = [n(q)["score"] for q in (0.5, 0.95, 1.3, 1.76, 1.77, 2.2, 3.0, 9.0)]
    assert s == sorted(s) and s[:2] == [0, 0] and s[-2:] == [100, 100]
    assert n(1.76)["classe"] == "moyenne" and n(1.77)["classe"] == "haute" and n(1.77)["score"] == 50   # seuil PERCIST : 2,65
    assert n(9.0, organe="dans Vessie")["score"] == 10                                 # la plus intense, mais expliquée


def test_strongest_explanation_counts_once():
    s = lambda **c: score(TISSU, {**CTX, **c})["score"]
    assert (s(), s(hu=-100.0), s(excretion=True), s(orl=True), s(perinee=True)) == (100, 50, 25, 25, 25)
    assert s(excretion=True, orl=True, hu=-100.0) == 25                                # une seule voix, la plus forte
    assert s(ganglion=True) == 100                                                     # information, jamais une pénalité


def test_bone_is_compared_with_the_patient_marrow():
    k = lambda m, **kw: score(TISSU, {**CTX, "os": True, "moelle": m, **kw})           # SULmax 6,0
    assert (k(2.0)["score"], k(2.0)["classe"], k(2.0)["proposition"]) == (50, "moyenne", "revoir")
    assert (k(1.0)["score"], k(1.0)["classe"]) == (100, "haute")                       # 6 x la moelle : métastase possible
    assert k(None)["score"] == 100 and k(2.0, os=False)["score"] == 100


def test_score_without_reference_still_orders():
    a, b = (score({**TISSU, "sul_peak": p}, {}) for p in (3.0, 4.5))
    assert 0 < a["score"] < b["score"] and {a["proposition"], b["proposition"]} == {"revoir"}
    assert score({**TISSU, "sul_peak": None, "sul_max": None, "suv_max": None}, CTX)["score"] == 0


def test_sites_from_segmented_landmarks():
    """Sphère ORL (médiane ou symétrique), périnée, os et moelle repérés d'après rachis, poumons et vessie ; sinon jamais déclarés."""
    from followup import _site
    lab, suv = np.zeros((100, 60, 60), np.uint8), np.full((100, 60, 60), 1.0, np.float32)
    lab[10:95, 38:44, 27:33] = 16                                                      # rachis, ligne médiane x = 29-30
    lab[50:70, 15:35, 5:20], lab[50:70, 15:35, 40:55], lab[14:20, 20:30, 25:35] = 1, 2, 8
    lab[10:14, 20:24, 50:54] = 19
    suv[lab == 16] = 2.0
    suv[85, 20, 20] = suv[85, 20, 40] = 6.0                                            # amygdales symétriques
    site = lambda p, sp=(3.0, 3.0, 3.0), l=lab: _site(suv, sp, l, 0.5)({"peak": list(p), "suv_max": 6.0})
    vrais = lambda d: {k for k in ("orl", "perinee", "os") if d[k]}
    assert vrais(site((85, 20, 20))) == {"orl"} and vrais(site((85, 20, 30))) == {"orl"}
    assert vrais(site((85, 20, 12))) == set()                                          # cou, d'un seul côté : aucune excuse
    assert vrais(site((60, 25, 36))) == set()                                          # sous le sommet des poumons
    assert vrais(site((8, 25, 30))) == {"perinee"} and vrais(site((8, 40, 50))) == set()
    assert vrais(site((40, 40, 30))) == {"os"} and site((40, 40, 30))["moelle"] == 1.0
    assert vrais(site((12, 22, 52))) == {"os"}                                         # os du bassin, sous la vessie
    assert vrais(site((8, 25, 30), sp=(30.0, 3.0, 3.0))) == set()                      # 18 cm sous la vessie : cuisse, pas périnée
    cerveau = lab.copy()
    cerveau[80:90, 15:26, 35:46] = 9                                                   # en face, le cerveau : pas une amygdale
    assert vrais(site((85, 20, 20), l=cerveau)) == set()
    json.dumps(site((8, 25, 30)))                                                      # rangé tel quel avec une décision
    assert vrais(site((85, 20, 30), l=np.zeros_like(lab))) == set()                    # aucun repère : aucun site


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
    assert relevance.VERSION == 4


def test_excluded_zone_read_from_flags():
    """Lésion suivie : `tracking.track` range la zone exclue dans `flags`, sans champ `exclu`."""
    from petscan import EXCL_ZONES
    for z in EXCL_ZONES:
        assert score({**TISSU, "flags": [z]}, CTX) == score({**TISSU, "exclu": z}, CTX)


def test_stored_input_replays_the_same_score_and_known_reasons():
    from petscan import EXCL_EDGE
    pire = {**TISSU, "suv_max": 40.0, "organe": "dans Vessie", "exclu": EXCL_EDGE, "flags": ["volume limité à la fenêtre"], "name": "Jean Exemple"}
    for les, ctx in ((TISSU, CTX), (pire, {**CTX, "hu": -900.0, "excretion": True, "ganglion": True, "orl": True, "perinee": True, "os": True, "moelle": 2.0}), ({**TISSU, "sul_max": 0.5}, CTX), ({**TISSU, "organe": "dans Côlon"}, CTX), (TISSU, None)):
        e = json.loads(json.dumps(relevance.entree(les, ctx)))
        assert score(**e) == score(les, ctx) and "name" not in e["lesion"]
        assert set(relevance.motifs(score(les, ctx)["criteres"])) <= set(relevance.MOTIFS)
    assert set(relevance.motifs(score({**pire, "sul_max": 0.5}, {**CTX, "hu": -900.0, "excretion": True, "orl": True, "perinee": True, "os": True, "moelle": 2.0})["criteres"])) == set(relevance.MOTIFS) - {"tube digestif", "pic focal très intense"}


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
