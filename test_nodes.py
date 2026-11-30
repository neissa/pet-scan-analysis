"""Ganglions candidats (nodes.py) sur un fantôme synthétique : graisse, rachis, poumons, foie, vessie, un vaisseau long,
un muscle, une anse avec gaz et des ganglions de petit axe 4, 8, 12 et 20 mm."""
import numpy as np
import pytest

from nodes import detect_nodes, node_at

SP = (2.0, 1.5, 1.5)
SHAPE = (140, 120, 140)
C = np.array(SHAPE) / 2 * SP  # centre (mm)


def _phantom():
    z, y, x = np.ogrid[:SHAPE[0], :SHAPE[1], :SHAPE[2]]
    z, y, x = z * SP[0], y * SP[1] - C[1], x * SP[2] - C[2]  # y, x en mm depuis le centre ; x > 0 : gauche
    ct = np.full(SHAPE, -1000, np.int16)
    lab = np.zeros(SHAPE, np.uint8)
    suv = np.full(SHAPE, 1.0, np.float32)
    zz = lambda a, b: (z >= a) & (z <= b)
    body = ((y / 80) ** 2 + (x / 100) ** 2 <= 1) & zz(4, 276)
    ct[body] = -100                                                            # graisse
    ell = lambda c, r: ((z - c[0]) / r[0]) ** 2 + ((y - c[1]) / r[1]) ** 2 + ((x - c[2]) / r[2]) ** 2 <= 1
    put = lambda m, hu, l=0, s=None: (ct.__setitem__(m, hu), lab.__setitem__(m, l), s is not None and suv.__setitem__(m, s))
    put(((y - 55) ** 2 + x ** 2 <= 144) & zz(4, 276), 400, 10)                 # rachis (bord antérieur à y = 43 mm)
    for side, l in ((-1, 1), (1, 2)):
        put((((y + 0) / 50) ** 2 + ((x - side * 45) / 30) ** 2 <= 1) & zz(180, 270), -800, l)   # poumons
    put(zz(110, 130) & (x > -60) & (x < -20) & (y > -40) & (y < 20), 50, 4, 2.0)              # foie (étiqueté)
    put(ell((17, 0, 0), (8, 15, 15)), 10, 8, 30.0)                              # vessie
    put(((y - 28) ** 2 + (x - 20) ** 2 <= 36) & zz(8, 272), 40)                 # vaisseau long (tissu mou non étiqueté)
    put(zz(70, 110) & (x > -80) & (x < -40) & (y > -50) & (y < -10), 50)        # muscle : 64 ml
    put(ell((130, -30, 50), (7, 7, 7)), 40)                                     # anse : tissu mou ...
    put(ell((130, -30, 58), (5, 5, 5)), -900)                                   # ... et gaz au contact
    nodes = {"iliaque": ((60, 0, 40), (6, 6, 6), 5.0), "para-aortique / rétropéritonéale": ((150, 28, -15), (4, 4, 4), 1.0),
             "médiastinale": ((224, -10, 0), (11, 13, 10), 1.0), "axillaire": ((210, 0, 85), (6, 6, 6), 1.0),
             "petit": ((90, 0, 60), (2, 2, 2), 1.0)}
    for c, r, s in nodes.values():
        put(ell(c, r), 40, 0, s)
    return ct, suv, lab, nodes


@pytest.fixture(scope="module")
def found():
    ct, suv, lab, nodes = _phantom()
    stats = {}
    return detect_nodes(ct, suv, SP, lab, liver=2.0, stats=stats), nodes, stats


def test_nodes_detected_rejected_axes_chain_and_uptake(found):
    res, nodes, stats = found
    by = {}
    for n in res:
        by.setdefault(n["chaine"], []).append(n)
    assert sorted(by) == ["axillaire", "iliaque", "médiastinale", "para-aortique / rétropéritonéale"], (res, stats)
    for ch, (c, r, s) in nodes.items():
        if ch == "petit":
            continue
        (n,) = by[ch]
        assert np.allclose(n["centre_mm"], np.array(c) + (0, C[1], C[2]), atol=2), (ch, n)
        assert abs(n["petit_axe_mm"] - 2 * min(r[1:])) <= 2 and abs(n["grand_axe_mm"] - 2 * max(r[1:])) <= 2.5, (ch, n)
        assert n["fixant"] is (s > 2) and 0 <= n["confiance"] <= 1
    # rejets : petit nodule, vaisseau long, muscle trop gros, anse avec gaz (le foie, étiqueté, n'est même pas candidat)
    assert stats.get("trop long (tubulaire)") and stats.get("anse digestive (gaz au contact)") and stats.get("taille"), stats
    assert by["iliaque"][0]["confiance"] > by["axillaire"][0]["confiance"]  # fixant


def test_crop_to_body_box_gives_identical_nodes():
    """Corps plus petit que le volume (air autour) : le recadrage rend exactement les mêmes ganglions, aux mêmes positions."""
    ct, suv, lab, _ = _phantom()
    pad = [(0, 0), (25, 15), (20, 30)]
    ct, suv, lab = (np.pad(a, pad, constant_values=v) for a, v in ((ct, -1000), (suv, 1.0), (lab, 0)))
    full = detect_nodes(ct, suv, SP, lab, liver=2.0, crop=False)
    assert len(full) >= 4
    assert detect_nodes(ct, suv, SP, lab, liver=2.0) == full
    from organs import _body
    assert detect_nodes(ct, suv, SP, lab, liver=2.0, body=_body(ct[::2, ::2, ::2])) == full  # corps déjà calculé


def test_node_at():
    nodes = [{"centre": [10, 10, 10]}, {"centre": [10, 10, 20]}]
    assert node_at(nodes, (10, 10, 19), SP) is nodes[1]
    assert node_at(nodes, (10, 10, 40), SP) is None and node_at([], (0, 0, 0), SP) is None


def test_manual_ganglion_choice_wins_and_recist_warns():
    from method_recist import compare, mark_node
    l = {"id": "L1", "name": "L1", "status": "valide", "since": "01/04/2026"}
    mark_node(l, None)
    assert "ganglion" not in l
    mark_node(l, {"centre": [0, 0, 0]})
    assert l["ganglion"] is True and l["ganglion_auto"] is True
    v = {"suv_max": 8.0, "sul_max": 8.0, "sul_peak": 6.0, "vol_ml": 2.0, "dist_mm": 0.0, "flags": [], "contact": [],
         "ct": {"long_mm": 30.0, "short_mm": 18.0}}
    r = compare({"date": "01/04/2026", "lesions": [l], "unit": "SUL", "spacing": [2.0, 1.5, 1.5]}, {"01/04/2026": {"values": {"L1": v}}}, {})
    assert any("posé automatiquement" in w and "L1" in w for w in r["avertissements"]) and r["tableau"]["lignes"][0][1] == "18,0"
    m = {"id": "L2", "ganglion": False, "ganglion_manuel": True}   # l'utilisateur a retiré le drapeau : la détection n'y touche plus
    mark_node(m, {"centre": [0, 0, 0]})
    assert m == {"id": "L2", "ganglion": False, "ganglion_manuel": True}


def test_relevance_node_criterion():
    import relevance
    base = {"suv_max": 6.0, "suv_mean": 4.0, "mtv_ml": 2.0}
    crit = lambda ctx: {c["nom"]: c["points"] for c in relevance.score(base, ctx)["criteres"]}
    assert crit({"ganglion": True})["ganglion candidat au CT (≤ 10 mm)"] == relevance.GANGLION_PTS
    assert crit({"ganglion": False})["ganglion candidat au CT (≤ 10 mm)"] == 0
    assert "ganglion candidat au CT (≤ 10 mm)" not in crit({})   # non calculés : critère absent


def test_nodes_route_auto_flag_on_reference_and_lesions():
    import json
    from test_viewer import _get, _post, _server
    from viewer import State
    ct, suv, lab, nodes = _phantom()
    state = State()
    srv = _server(state)
    try:
        assert json.loads(_get(srv, "/nodes")[1])["error"]                       # aucun volume chargé
        state.set(suv, SP, ct, {"Identifiant": "PH-0003", "Naissance": "01/01/1950", "Date de l'examen": "01/04/2026"}, "x")
        assert json.loads(_get(srv, "/nodes")[1]) == {"status": "computing", "nodes": []}
        state.organs = (lab, {})
        r = json.loads(_get(srv, "/nodes")[1])
        assert r["status"] == "ready" and len(r["nodes"]) == 4
        c = next(n for n in r["nodes"] if n["chaine"] == "iliaque")["centre"]
        vox = [int(round(v)) for v in c]
        les = json.loads(_get(srv, "/lesions?thr=3")[1])
        crit = {x["nom"]: x["valeur"] for x in les[0]["pertinence_detail"]}
        assert crit["ganglion candidat au CT (≤ 10 mm)"] == "oui"
        key = _post(srv, "/ref/define", {"lesions": [{"vox": vox}]})["key"]
        m = json.loads(_get(srv, f"/ref?key={key}")[1])
        assert m["lesions"][0]["ganglion"] is True and m["lesions"][0]["ganglion_auto"] is True
        assert _post(srv, "/ref/update", {"key": key, "op": "ganglion", "id": "L1", "value": False})["ok"]
        assert _post(srv, "/ref/update", {"key": key, "op": "add", "vox": vox})["ok"]   # même point : L2 auto, L1 reste manuel
        l1, l2 = json.loads(_get(srv, f"/ref?key={key}")[1])["lesions"]
        assert l1["ganglion"] is False and l1["ganglion_manuel"] and "ganglion_auto" not in l1 and l2["ganglion_auto"] is True
    finally:
        srv.shutdown()
