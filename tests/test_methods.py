import json

import pytest

import methods
import store
from methods import Method
from method_percist import compare

LIV = {"mean": 1.5, "sd": 0.2}
ACQ = {"Activité injectée": "250 MBq", "Poids": "70 kg", "Incorporation": "60 min", "Machine": "Fab Modèle"}
R, D = "01/04/2026", "01/07/2026"


def v(peak, vol=2.0, flags=(), contact=(), mx=None):
    return {"suv_max": mx or peak * 1.3, "sul_max": mx or peak * 1.3, "sul_peak": peak, "vol_ml": vol, "dist_mm": 0.0,
            "flags": list(flags), "contact": list(contact)}


def les(i, since=R, status="valide"):
    return {"id": i, "name": i, "status": status, "since": since}


def run(lesions, ref_vals, cur_vals, liver=LIV, acq=ACQ, unit="SUL", ref_unit="SUL"):
    dates = {R: {"values": ref_vals, "acq": ACQ, "liver": LIV, "unit": ref_unit},
             D: {"values": cur_vals, "acq": acq, "liver": liver, "unit": unit}}
    return compare({"date": R, "lesions": lesions, "unit": "SUL"}, dates, {})


@pytest.mark.parametrize("before, after, statut", [(10, 6, "RMP"), (10, 9, "MMS"), (10, 14, "PMP"), (10, 1.2, "RMC"),
                                                   (3.0, 2.0, "RMP"), (2.6, 1.9, "MMS")])  # -27 % : pas RMP
def test_percist_statuts(before, after, statut):
    r = run([les("L1")], {"L1": v(before)}, {"L1": v(after)})
    assert r["statut"] == statut and r["details"][0]["statut"] == statut, r


def test_seuils_absolus_et_relatifs():
    assert run([les("L1")], {"L1": v(2.0)}, {"L1": v(1.3)}, liver={"mean": 1.0, "sd": 0.1})["statut"] == "MMS"  # -35 % mais -0,7
    assert run([les("L1")], {"L1": v(2.0)}, {"L1": v(2.7)})["statut"] == "MMS"                                  # +35 % mais +0,7


def test_cible_la_plus_active_a_chaque_date():
    r = run([les("L1"), les("L2")], {"L1": v(10), "L2": v(4)}, {"L1": v(3), "L2": v(9)})
    d = r["details"][0]
    assert d["reference"] == ["L1", 10] and d["cible"] == ["L2", 9] and r["statut"] == "MMS"


def test_exclusion_excretion_et_contact_physiologique():
    lesions = [les("L1"), les("L2"), les("L3"), les("L4")]
    ref = {"L1": v(10), "L2": v(20, flags=["excrétion possible"]), "L3": v(12, contact=["Vessie"]), "L4": v(3, contact=["Foie"])}
    cur = {"L1": v(6), "L2": v(60, flags=["excrétion possible"]), "L3": v(30, contact=["Vessie"]), "L4": v(3, contact=["Foie"])}
    d = run(lesions, ref, cur)["details"][0]
    assert d["statut"] == "RMP" and d["reference"][0] == "L1"
    assert d["exclues"] == ["L2 (excrétion possible)", "L3 (au contact : Vessie)"]  # le foie n'est pas un organe physiologique exclu


def test_nouvelle_lesion_retenue_seulement():
    ref, cur = {"L1": v(10)}, {"L1": v(6), "L9": v(8)}
    assert run([les("L1")], ref, cur)["statut"] == "RMP"                                 # proposée, non retenue : ignorée
    assert run([les("L1"), les("L9", D, "exclu")], ref, cur)["statut"] == "RMP"          # retenue puis exclue
    r = run([les("L1"), les("L9", D)], ref, cur)
    assert r["statut"] == "PMP" and r["details"][0]["nouvelles"] == ["L9"]
    r = run([les("L1"), les("L9", D)], ref, {**cur, "L9": v(8, flags=["excrétion possible"])})
    assert r["statut"] == "RMP" and "L9 (nouvelle, excrétion possible)" in r["details"][0]["exclues"]


def test_avis_nuance_reserve_et_pertinence():
    """Contrat de l'avis : libellé jamais affirmatif, réserve explicite, pertinence des lésions qui motivent l'avis."""
    m = {"ref_date": R, "lesions": [les("L1"), les("L2"), les("L9", D)], "unit": "SUL"}
    dates = {R: {"values": {"L1": v(10), "L2": v(3)}, "acq": ACQ, "liver": LIV, "unit": "SUL"},
             D: {"values": {"L1": v(6), "L2": v(3), "L9": v(8, vol=0.2)}, "acq": ACQ, "liver": LIV, "unit": "SUL"}}
    a = methods.avis(m, dates)
    assert a["statut"] == "PMP" and a["libelle"] == "Progression métabolique possible"
    assert a["reserve"] == "Analyse automatique non validée cliniquement : à confirmer par l'oncologue / le médecin nucléaire."
    p = a["pertinence"]
    assert [x["nom"] for x in p["lesions"]] == ["L1", "L9"]  # cible + nouvelle ; L2 ne motive pas l'avis
    assert sum(p["comptes"].values()) == 2 and all(x["classe"] in p["comptes"] for x in p["lesions"])
    assert all(not x.endswith(("complète", "partielle", "stable", "Progression métabolique")) for x in
               __import__("method_percist").LIBELLES.values())
    m["lesions"] = [les("L1")]
    assert methods.avis(m, {R: dates[R]})["pertinence"] is None  # pas de date de suivi : rien ne motive l'avis


def test_couverture_lesions_prises_en_compte():
    les3 = [les("L1"), les("L2"), les("L3", D, "exclu")]
    assert methods.couverture(les3, {}) == {"prises": 2, "total": 3, "pct": 67, "niveau": "moyenne"}  # PERCIST : validées
    assert methods.couverture(les3, {"cibles": ["L1"]})["niveau"] == "faible"  # RECIST : cibles seulement (1/3)
    assert methods.couverture([], {}) is None


def test_croissance_nette_et_fenetre():
    assert run([les("L1")], {"L1": v(10, vol=2)}, {"L1": v(10, vol=5)})["statut"] == "PMP"
    r = run([les("L1")], {"L1": v(10, vol=2)}, {"L1": v(10, vol=5, flags=["volume limité à la fenêtre"])})
    assert r["statut"] == "MMS" and any("limité à la fenêtre" in w for w in r["avertissements"])


@pytest.mark.parametrize("before, after, statut", [
    (v(10, vol=2.0), v(5, vol=5.0), "RMP"),    # PERCIST : l'extension ne compte que sans baisse du SUL
    (v(10, vol=2.0), v(9.9, vol=5.0), "MMS"),
    (v(5, vol=0.5, mx=8), v(4, vol=2.0, mx=9), "PMP"),   # moins de 1 ml à la référence : SULmax, pas SULpeak
    (v(4, vol=0.5, mx=9), v(5, vol=2.0, mx=8), "MMS"),
])
def test_croissance_de_volume_sans_baisse_du_sul(before, after, statut):
    r = run([les("L1")], {"L1": before}, {"L1": after})
    d = r["details"][0]
    assert d["statut"] == statut and d["croissance"] == (["L1"] if statut == "PMP" else [])
    assert any("SUL en baisse" in w for w in r["avertissements"]) == (statut != "PMP")  # la croissance reste signalée


def test_sulmax_de_repli_et_avertissements():
    r = run([les("L1")], {"L1": v(5, vol=0.3, mx=8)}, {"L1": v(4, vol=0.3, mx=4)}, liver=None,
            acq={**ACQ, "Activité injectée": "400 MBq", "Incorporation": "90 min", "Machine": "Autre"}, unit="SUV", ref_unit="SUV")
    d, w = r["details"][0], " | ".join(r["avertissements"])
    assert d["metrique"] == "SULmax" and d["reference"][1] == 8 and r["statut"] == "RMP"
    for s in ("SULpeak non fiable", "SUL de repli", "référence foie absente", "activité injectée", "incorporation", "machine"):
        assert s in w, s
    assert ": poids" not in w
    r = run([les("L1")], {"L1": v(10)}, {"L1": v(6)}, liver={"mean": 2.5, "sd": 0.2}, acq={})
    assert any("foie variable" in x for x in r["avertissements"]) and any("non enregistrées" in x for x in r["avertissements"])


def test_non_evaluable():
    assert compare({"date": R, "lesions": [les("L1")]}, {R: {"values": {"L1": v(10)}}}, {})["statut"] == "NE"
    assert run([les("L1", status="exclu")], {"L1": v(10)}, {"L1": v(20)})["statut"] == "NE"


def run3(lesions, *vals):
    ds = [R, D, "01/10/2026", "01/01/2027"][:len(vals)]
    dates = {d: {"values": x, "acq": ACQ, "liver": LIV, "unit": "SUL"} for d, x in zip(ds, vals)}
    return methods.avis({"ref_date": R, "lesions": lesions, "unit": "SUL"}, dates)


def test_nadir_percist_baisse_puis_remontee_sans_changer_le_statut():
    r = run3([les("L1")], {"L1": v(10)}, {"L1": v(5)}, {"L1": v(7)})
    d1, d2 = r["details"]
    assert d1["nadir"] == [R, 10] and d1["remontee_nadir"] is False
    assert d2["nadir"] == [D, 5] and round(d2["variation_nadir_pct"]) == 40 and d2["remontee_nadir"] is True
    assert d2["statut"] == "RMP" and r["statut"] == "RMP"                  # officiel : -30 % vs référence, inchangé
    assert "remontée depuis le nadir" in d2["texte"] and any("remontée depuis le nadir" in w for w in r["avertissements"])
    lig = {x[0]: x[1:] for x in r["tableau"]["lignes"]}
    assert r["tableau"]["colonnes"] == ["Cible", R, D, "01/10/2026"] and "⚠ remontée" in lig["% vs nadir"][2]
    r = run3([les("L1")], {"L1": v(10)}, {"L1": v(5)}, {"L1": v(5.5)})    # +10 % : pas de remontée
    assert r["details"][1]["remontee_nadir"] is False and not any("nadir" in w for w in r["avertissements"])


def test_nadir_exclusion_et_sans_lesion():
    ref = {"L1": v(10), "L2": v(30, flags=["excrétion possible"])}
    r = run3([les("L1"), les("L2")], ref, {"L1": v(5), "L2": v(2, flags=["excrétion possible"])}, {"L1": v(7), "L2": v(60)})
    assert r["details"][1]["nadir"] == [D, 5] and r["details"][1]["reference"][0] == "L1"
    r = run3([], {}, {}, {})
    assert [x["statut"] for x in r["details"]] == ["NE", "NE"] and "nadir" not in r["details"][0]
    assert r["details"][0]["heterogeneite"]["comptes"] == {"baisse": 0, "stable": 0, "hausse": 0, "non_evaluable": 0}


def test_heterogeneite_mixte_baisse_non_evaluable():
    lesions = [les("L1"), les("L2"), les("L3"), les("L4"), les("L5")]
    ref = {"L1": v(10), "L2": v(4), "L3": v(6), "L4": v(5, contact=["Vessie"]), "L5": v(8)}
    h = run3(lesions, ref, {"L1": v(5), "L2": v(9), "L3": v(6.5), "L4": v(1)})["details"][0]["heterogeneite"]
    assert (h["baisse"], h["stable"], h["hausse"], h["non_evaluable"]) == (["L1"], ["L3"], ["L2"], ["L5"]) and h["mixte"] is True
    assert h["comptes"] == {"baisse": 1, "stable": 1, "hausse": 1, "non_evaluable": 1}
    h = run3(lesions[:3], ref, {"L1": v(5), "L2": v(2), "L3": v(3)})["details"][0]["heterogeneite"]
    assert h["comptes"]["baisse"] == 3 and h["mixte"] is False
    h = run3([les("L1")], {"L1": v(2.0)}, {"L1": v(1.3)})["details"][0]["heterogeneite"]   # -35 % mais -0,7 : stable
    assert h["stable"] == ["L1"]


def test_heterogeneite_aussi_pour_recist():
    m = {"ref_date": R, "lesions": [les("L1"), les("L2")], "analyse": {"cancer": "general", "methode": "recist11"}}
    r = methods.avis(m, {R: {"values": {"L1": v(10), "L2": v(4)}}, D: {"values": {"L1": v(5), "L2": v(9)}}})
    assert r["details"][0]["heterogeneite"]["mixte"] is True


def test_registre_extensible_recist_declare(monkeypatch):
    cat = methods.catalog()
    assert {c["nom"] for c in cat["cancers"]} >= {"Sarcome desmoplastique à petites cellules rondes", "Autre / général"}
    assert all(c["defaut"] == "percist" for c in cat["cancers"])
    rec = next(m for m in cat["methodes"] if m["id"] == "recist11")
    assert rec["disponible"] is True and rec["donnees"] == ["TEP", "CT"]
    assert methods.choose("dsrct", "recist11") == {"cancer": "dsrct", "methode": "recist11"}
    with pytest.raises(ValueError):
        methods.choose("inconnu", "percist")
    fake = Method("factice", "Factice", ("TEP",), ("general",), lambda ref, dates, ctx: {"statut": "OK", "details": [], "avertissements": []})
    monkeypatch.setitem(methods.REGISTRY, "factice", fake)
    assert "factice" in [m["id"] for m in methods.catalog()["methodes"]]
    assert methods.choose("general", "factice") == {"cancer": "general", "methode": "factice"}
    with pytest.raises(ValueError):
        methods.choose("dsrct", "factice")              # hors de ses types de cancer
    m = {"ref_date": R, "lesions": [], "analyse": {"cancer": "general", "methode": "factice"}}
    assert methods.avis(m, {R: {"values": {}}})["statut"] == "OK"


def test_choix_memorise_avec_le_patient_puis_supprime():
    from test_viewer import _get, _post, _server
    from viewer import State, demo
    state = State()
    state.set(*demo())
    key = store.patient_key({"Identifiant": "PH-0002", "Naissance": "01/01/1950"}, create=True)
    store.save_map(key, {"version": 1, "ref_date": R, "unit": "SUL", "lesions": [les("L1")],
                         "dates": {R: {"values": {"L1": v(10)}, "acq": ACQ, "liver": LIV, "unit": "SUL"},
                                   D: {"values": {"L1": v(5)}, "acq": ACQ, "liver": LIV, "unit": "SUL"}}})
    srv = _server(state)
    try:
        assert [m["id"] for m in json.loads(_get(srv, "/methods")[1])["methodes"]][:2] == ["percist", "recist11"]
        a = json.loads(_get(srv, f"/avis?key={key}")[1])
        assert a["statut"] == "RMP" and a["choix"] == {"cancer": "general", "methode": "percist"} and "pas un avis médical" in a["mention"]
        body = {"key": key, "op": "method", "cancer": "dsrct", "methode": "percist"}
        assert _post(srv, "/ref/update", body, site="cross-site") == 403
        assert _post(srv, "/ref/update", {**body, "methode": "inconnue"})["error"]
        assert _post(srv, "/ref/update", body) == {"ok": True}
        assert json.loads(_get(srv, f"/ref?key={key}")[1])["analyse"] == {"cancer": "dsrct", "methode": "percist"}
        assert json.loads(_get(srv, f"/avis?key={key}")[1])["choix"]["cancer"] == "dsrct"
        assert "error" in json.loads(_get(srv, "/avis?key=" + "0" * 64)[1])
        st, body_ = _get(srv, "/avis?key=../x")
        assert st == 400 and "error" in json.loads(body_)                        # JSON, jamais la page d'erreur HTML
        assert json.loads(_get(srv, f"/data/delete?what=patient&key={key}&confirm=1")[1]) == {"deleted": 1}
        assert store.load_map(key) is None and "error" in json.loads(_get(srv, f"/avis?key={key}")[1])
    finally:
        srv.shutdown()


SP = [3.0, 1.37, 1.37]  # z, y, x en mm


def avis_voxel(sp_cur, provisoire=False, sp_ref=SP):
    """Avis PERCIST à deux dates : référence (espacement sp_ref) et date de suivi (espacement sp_cur, None = absent)."""
    m = {"ref_date": R, "lesions": [les("L1")], "unit": "SUL", "spacing": sp_ref}
    cur = {"values": {"L1": v(6)}, "acq": ACQ, "liver": LIV, "unit": "SUL", "spacing": sp_cur}
    dates = {R: {"values": {"L1": v(10)}, "acq": ACQ, "liver": LIV, "unit": "SUL", "spacing": sp_ref}, D: cur}
    if provisoire:
        cur["provisoire"] = True
    return methods.avis(m, dates)


def test_voxel_identique_ou_a_5_pct_pas_davertissement():
    base = avis_voxel(SP)
    assert not [w for w in base["avertissements"] if "voxel" in w or "grille" in w]
    r = avis_voxel([3.0, 1.42, 1.42])  # +3,6 % : sous le seuil
    assert not [w for w in r["avertissements"] if "grille" in w]


def test_voxel_different_avertissement_sans_changer_le_statut():
    r = avis_voxel([3.0, 1.56, 1.56])  # 1,37 → 1,56 mm : +14 %
    grille = [w for w in r["avertissements"] if "grille" in w]
    assert grille == [f"{D} : grille différente (3,00 × 1,37 × 1,37 → 3,00 × 1,56 × 1,56 mm) : "
                      "SUVmax et volume dépendent de la taille du voxel"]
    assert r["statut"] == avis_voxel(SP)["statut"] and r["details"][0]["statut"] == avis_voxel(SP)["details"][0]["statut"]


def test_voxel_absent_avertissement_discret():
    r = avis_voxel(None)
    assert f"{D} : taille de voxel non enregistrée" in r["avertissements"]
    assert not [w for w in r["avertissements"] if "grille" in w]
    assert r["statut"] == avis_voxel(SP)["statut"]
    r = avis_voxel(None, provisoire=True)  # séance affichée non enregistrée : rien à signaler sur son espacement
    assert not [w for w in r["avertissements"] if "voxel" in w]


def test_avis_sequence_pairs_global_and_last():
    D2 = "01/10/2026"
    m = {"ref_date": R, "lesions": [les("L1")], "unit": "SUL", "analyse": {"cancer": "general", "methode": "percist"}}
    dates = {R: {"values": {"L1": v(10)}, "acq": ACQ, "liver": LIV, "unit": "SUL"},
             D: {"values": {"L1": v(5)}, "acq": ACQ, "liver": LIV, "unit": "SUL"},      # -50 % vs référence : RMP
             D2: {"values": {"L1": v(8)}, "acq": ACQ, "liver": LIV, "unit": "SUL"}}     # +60 % vs la séance précédente : PMP ; -20 % vs réf.
    a = methods.avis(m, dates)
    assert a["statut"] == "MMS"                                                         # global : dernière date vs référence
    assert [(s["de"], s["a"], s["statut"]) for s in a["sequence"]] == [(R, D, "RMP"), (D, D2, "PMP")]
    assert a["derniere"] == a["sequence"][-1] and a["derniere"]["a"] == D2              # avis de la dernière séance, pour information
    assert methods.avis(m, {R: dates[R]})["sequence"] == []


def test_sequence_lesion_added_later_is_new_only_after_its_date():
    D2 = "01/10/2026"
    L = [les("L1"), les("L2", D)]                                                       # L2 ajoutée à la 2e séance
    m = {"ref_date": R, "lesions": L, "unit": "SUL", "analyse": {"cancer": "general", "methode": "percist"}}
    base = {"acq": ACQ, "liver": LIV, "unit": "SUL"}
    dates = {R: {"values": {"L1": v(10)}, **base}, D: {"values": {"L1": v(9), "L2": v(8)}, **base},
             D2: {"values": {"L1": v(9), "L2": v(8)}, **base}}
    s = methods.avis(m, dates)["sequence"]
    assert s[0]["nouvelles"] == ["L2"] and s[0]["statut"] == "PMP"                      # nouvelle à la 2e séance
    assert s[1]["nouvelles"] == [] and s[1]["statut"] == "MMS"                          # déjà connue à la 2e : comparée à elle-même
