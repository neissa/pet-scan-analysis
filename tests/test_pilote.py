"""Pilotage par un LLM (pilote.py, serveur MCP) : protocole, outils, vie privée, traçabilité, verrou et page qui suit."""
import base64
import io
import json
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pydicom
import pytest
from PIL import Image

import dicom_synth
import followup
import patient
import pilote
import relevance
import store
import viewer
from page import PAGE
from test_revue_front import _segment
from test_series import _idle
from test_validation import D1, D2, D3, L1, _carte, _maj, _ouvrir, _pat, _pool, _seance, _suivie
from test_viewer import _server
from viewer import State

SECRETS = ("CANARI", "ZORGLUB", "PH-0009", "01/01/1950", "1950")


@pytest.fixture
def ouvre(monkeypatch):
    """Serveur sur un état donné, le pilote branché dessus ; rend sa fonction d'appel d'outil."""
    serveurs = []

    def go(state):
        srv = _server(state)
        serveurs.append(srv)
        monkeypatch.setattr(pilote, "PORT", srv.server_port)
        return appel
    yield go
    for s in serveurs:
        s.shutdown()
        s.server_close()


def brut(nom, /, **args):
    return pilote.repondre({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": nom, "arguments": args}})["result"]


def appel(nom, /, erreur=False, **args):
    """Résultat décodé d'un outil (phrase si erreur attendue) ; toute réponse est contrôlée : aucun secret, aucun chemin."""
    r = brut(nom, **args)
    t = r["content"][0]["text"]
    assert r.get("isError", False) is erreur, t
    assert not any(s in json.dumps(r, ensure_ascii=False) for s in SECRETS), t
    assert not re.search(r"[A-Za-z]:\\|\\\\|/tmp|pytest|[0-9a-f]{32}|\b\d+(\.\d+){5,}", t), t
    return t if erreur or not t.startswith("{") else json.loads(t)


# --- protocole ---

def test_stdio_protocol_and_closed_app():
    """Processus réel : une réponse par ligne en UTF-8, rien d'autre sur la sortie ; application éteinte = message, pas de plantage."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    M = [{"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}, {"method": "notifications/initialized"}, {"id": "a", "method": "ping"},
         {"id": 2, "method": "tools/list"}, {"id": 3, "method": "tools/call", "params": {"name": "etat"}}, {"id": 4, "method": "tools/call", "params": {"name": "supprimer"}},
         {"id": 5, "method": "inconnue"}]
    entree = "\n".join([json.dumps({"jsonrpc": "2.0", **m}) for m in M] + ["{pas du json", "[]", "[" * 200_000, '{"jsonrpc": "2.0", "id": 6, "method": "ping"}', ""]).encode()
    p = subprocess.run([sys.executable, str(Path(pilote.__file__)), "--port", str(port)], input=entree, capture_output=True, timeout=60)
    assert p.returncode == 0 and b"\r" not in p.stdout and not p.stderr
    R = [json.loads(x) for x in p.stdout.decode("utf-8").splitlines()]
    assert [r["id"] for r in R] == [1, "a", 2, 3, 4, 5, None, None, None, 6] and all(r["jsonrpc"] == "2.0" for r in R)
    assert R[0]["result"]["protocolVersion"] == "2025-06-18" and "tools" in R[0]["result"]["capabilities"] and R[1]["result"] == {}
    assert R[3]["result"]["isError"] and "lancez l'application" in R[3]["result"]["content"][0]["text"]
    assert [r["error"]["code"] for r in R[4:-1]] == [-32602, -32601, -32700, -32600, -32700]
    assert "2025-03-26" not in pilote.VERSIONS    # cette version demande les lots de messages, refusés ici


def test_tools_are_strict_annotated_and_none_deletes():
    T = {t["name"]: t for t in pilote.repondre({"id": 1, "method": "tools/list"})["result"]["tools"]}
    assert set(T) == {"etat", "fixations", "image", "evolution", "lesions_suivies", "avis", "ajouter_seance", "afficher_seance", "aller_a", "suivre", "rattacher", "decider",
                      "statuer", "appliquer_suivi", "enregistrer_travail", "compte_rendu"}
    assert all(n.isascii() and t["inputSchema"]["additionalProperties"] is False and len(t["description"]) < 400 for n, t in T.items())
    assert {n for n, t in T.items() if t["annotations"]["readOnlyHint"]} == {"etat", "fixations", "image", "evolution", "lesions_suivies", "avis", "compte_rendu"}
    assert {n for n, t in T.items() if t["annotations"]["destructiveHint"]} == {"rattacher", "decider", "statuer", "appliquer_suivi"}
    source = Path(pilote.__file__).read_text(encoding="utf-8")
    assert not re.search(r"/data/delete|/cache/|/settings|/secu|/ia/|/srs/(remove|reset|clean)|\"(remove|merge|note|name)\"\s*,", source)
    assert set(re.findall(r"^(?:import|from) (\w+)", source, re.M)) <= set(sys.stdlib_module_names)


@pytest.mark.parametrize("nom, args", [
    ("fixations", {}), ("fixations", {"date": "2026-04-01"}), ("fixations", {"date": D1, "seuil": "tout"}), ("fixations", {"date": D1, "seuil": True}), ("fixations", {"date": D1, "limite": 0}),
    ("aller_a", {"date": D1, "point": [1, 2]}), ("aller_a", {"date": D1, "point": [1, 2, 3.5]}), ("aller_a", {"date": D1, "point": [1, 2, -3]}), ("suivre", {"date": D1, "point": [1, 2, 3], "nom": "x"}),
    ("statuer", {"date": D1, "lesion": "../L1", "statut": "exclue"}), ("image", {"date": D1, "angle": 15}), ("image", {"date": D1, "zoom": float("nan")}), ("etat", {"x": 1})])
def test_bad_arguments_are_refused_before_any_call(monkeypatch, nom, args):
    monkeypatch.setattr(pilote, "_appel", lambda *a: pytest.fail("appel de l'application"))
    r = brut(nom, **args)
    assert r["isError"] and r["content"][0]["text"].startswith("Paramètre")


# --- lecture ---

def test_reading_tools(ouvre):
    state = State()
    _ouvrir(state, D1, folder="C:/CANARI/examen")
    state.vol[3].update(Nom="ZORGLUB")
    t = ouvre(state)
    e = t("etat")
    assert e["seance_affichee"] == D1 and e["organes"] == "prêts" and e["seuil_percist_suv"] > 0 and e["suivi"] is None
    state.les_last = garde = object()
    tout = t("fixations", date=D1, seuil=2.5, volume_min_ml=0)
    assert tout["total"] == len(tout["fixations"]) >= 2 and state.les_last is garde and state.ia_tab is None   # le tableau de la page reste le sien
    un = t("fixations", date=D1, seuil=2.5, volume_min_ml=0, limite=1, debut=1)
    assert un["fixations"] == tout["fixations"][1:2] and un["non_rendues_apres"] == tout["total"] - 2    # reste annoncé
    assert [f["score"] for f in tout["fixations"]] == sorted((f["score"] for f in tout["fixations"]), reverse=True)    # ordre du tableau de la page
    assert t("fixations", date=D1)["seuil_suv"] == pytest.approx(e["seuil_percist_suv"], abs=0.02)
    assert "n'est pas affichée" in t("fixations", erreur=True, date=D2, seuil=2.5)
    assert tout["organes"] == "prêts" and tout["unite_sul_peak"] == "SUV"    # taille et sexe absents : le « SUL » est un SUV, et c'est dit
    for k in ({}, {"vue": "coronale", "point": L1, "zoom": 4}, {"vue": "sagittale", "couche": "ct"}, {"vue": "mip", "couche": "tep"}):
        im = brut("image", date=D1, **k)["content"][1]
        assert im["type"] == "image" and im["mimeType"] == "image/png" and im["data"].startswith("iVBOR")
    assert "50 % de la largeur" in t("image", date=D1, point=L1, zoom=4)
    assert "hors de l'image" in t("image", erreur=True, date=D1, point=[999, 1, 1]) and "hors de l'image" in t("evolution", erreur=True, date=D1, point=[999, 1, 1])
    assert "Pas de MIP du CT" in t("image", erreur=True, date=D1, vue="mip", couche="ct")
    assert "couche tep" in t("image", date=D1, vue="mip")    # demandé en fusion : l'application n'a de MIP que du TEP
    assert t("aller_a", date=D1, point=[40.0, 45, 30])["point"] == L1 and type(state.pilote["point"][0]) is int    # 40.0 est un entier


def test_a_sharp_small_focus_is_returned_without_saying_why(monkeypatch):
    """Même règle de volume que la page (`relevance.vol_ok`), mais « foyer net » ne sort pas : il trahirait le type de cancer."""
    l = {"peak": [1, 2, 3], "suv_max": 3.0, "sul_peak": 2.0, "mtv_ml": 0.05, "organe": None, "excretion": False, "exclu": None,
         "pertinence": 50, "pertinence_net": True, "pertinence_classe": "haute", "pertinence_proposition": "suivre"}
    L = [{**l, "pertinence_net": False, "peak": [4, 5, 6]}, {**l, "mtv_ml": 2.0, "peak": [7, 8, 9]}, l]
    monkeypatch.setattr(followup, "_lesions", lambda *a: L)
    monkeypatch.setattr(followup, "_suivis_tableau", lambda *a: {})
    monkeypatch.setattr(followup.store, "patient_key", lambda p: None)
    for vmin, points in ((0.1, [[7, 8, 9], [1, 2, 3]]), (0.5, [[7, 8, 9]]), (0, [[4, 5, 6], [7, 8, 9], [1, 2, 3]])):
        r = followup._pilote_fixations(None, (None, (1, 1, 1), None, {}), 2.5, {"vmin": str(vmin)})
        assert [x["point"] for x in r["fixations"]] == points and r["sous_le_volume_min"] == 3 - len(points)
        assert not re.search("net|contraste", " ".join(k for x in r["fixations"] for k in x))


def test_fixations_wait_for_the_organs(ouvre):
    """Seuil en SUV aussi : sans les organes, classes et propositions seraient autres sans que rien ne le dise."""
    state = State()
    _ouvrir(state, D1)
    org, state.organs = state.organs, None
    t = ouvre(state)
    threading.Timer(1, lambda: setattr(state, "organs", org)).start()
    f = t("fixations", date=D1, seuil=2.5)
    assert f["organes"] == "prêts" and any(x.get("organe") for x in f["fixations"])


def test_image_is_centred_on_the_point(ouvre):
    """Le zoom montre bien le point demandé (repère de la page : tête en haut)."""
    state = State()
    suv = np.ones((40, 50, 60), np.float32)
    suv[30, 12, 45] = 50
    state.set(suv, (3.0, 2.0, 2.0), None, {"Date de l'examen": D1}, None)
    ouvre(state)
    for v in ("axiale", "coronale", "sagittale"):
        r = brut("image", date=D1, vue=v, couche="tep", point=[30, 12, 45], zoom=5)
        g = np.asarray(Image.open(io.BytesIO(base64.b64decode(r["content"][1]["data"]))).convert("L")).astype(float)
        y, x = np.unravel_index(g.argmin(), g.shape)   # gris inversé : le foyer est noir
        assert abs(x / g.shape[1] - .5) < .1 and abs(y / g.shape[0] - .5) < .1, v


# --- actions et traçabilité ---

def test_actions_are_the_pilots_never_the_readers(ouvre):
    state = State()
    _ouvrir(state, D1)
    t = ouvre(state)
    assert "suivre" in t("lesions_suivies", erreur=True)
    assert t("suivre", date=D1, point=L1)["lesion"] == "L1"
    key = store.patient_key(state.vol[3])
    assert "déjà suivi : L1" in t("suivre", erreur=True, date=D1, point=[41, 45, 31])
    assert t("suivre", date=D1, point=[20, 45, 62])["lesion"] == "L2"
    t("decider", date=D1, point=[70, 45, 60], decision="ecarter")
    t("decider", date=D1, point=[70, 45, 60], decision="a_revoir")
    t("decider", date=D1, point=[70, 45, 60], decision="annuler")
    t("decider", date=D1, point=[70, 45, 60], decision="ecarter")
    t("statuer", date=D1, lesion="L2", statut="exclue")
    assert "vérifiez la séance" in t("statuer", erreur=True, date=D1, lesion="L9", statut="exclue")
    m = store.load_map(key)
    assert {d["source"] for d in m["decisions"]} == {"pilote"} and len(m["decisions"]) == 6 and m["ignores"][0]["source"] == "pilote"
    assert m["lesions"][1]["status"] == "exclu" and m["lesions"][1]["statut_par"] == "pilote" and m["lesions"][0]["pilote"] == [D1]
    assert not any(l.get("revues") for l in m["lesions"]) and not m.get("seances_revues")
    b = relevance.bilan([("a", m)])
    assert b["decisions"] == 0 and b["illisibles"] == 0
    assert all(d["source"] == "pilote" for d in store.export_map(key)["decisions"])    # vocabulaire de l'export
    # le lecteur vérifie, puis le LLM déplace : la vérification tombe, sans en créer une ; le lecteur la refait
    _maj(state, "review", key, id="L1", value="ok")
    assert store.load_map(key)["lesions"][0]["revues"] == [D1] and not store.load_map(key)["lesions"][0]["pilote"]
    t("rattacher", date=D1, point=[41, 45, 30], lesion="L1")
    l = store.load_map(key)["lesions"][0]
    assert l["seen"][D1] == [41, 45, 30] and "revues" not in l and l["pilote"] == [D1]
    _maj(state, "status", key, id="L2", status="valide")
    assert "statut_par" not in store.load_map(key)["lesions"][1]


def test_pilot_never_overrides_the_reader(ouvre):
    state = State()
    vol, key, new = _suivie(state)
    t, p = ouvre(state), [int(c) for c in new[0]["peak"]]
    _maj(state, "ignore", key, vox=p, verdict="ecarter")
    avant = store.load_map(key)
    for nom, k in (("suivre", {}), ("decider", {"decision": "a_revoir"}), ("decider", {"decision": "annuler"})):
        assert "lecteur a déjà décidé" in t(nom, erreur=True, date=D2, point=p, **k)
    assert store.load_map(key) == avant
    _maj(state, "review", key, id="L1", value="absent")
    assert "absente" in t("rattacher", erreur=True, date=D2, point=L1, lesion="L1")
    # /ref/define demandé par le pilote : jamais de remplacement d'une carte, même s'il le demande
    r = followup._ref_post(state, "/ref/define", {"lesions": [{"vox": p}], "replace": True, "pilote": True}, state.vol)
    assert r == {"exists": True} and store.load_map(key)["lesions"][0]["id"] == "L1"


def test_pilot_cannot_erase_a_nearby_decision_of_the_reader(ouvre):
    """Sa propre décision est la plus proche, mais celle du lecteur est aussi à 10 mm au plus : tout est refusé."""
    state = State()
    _ouvrir(state, D1)
    key = _carte(state)
    t = ouvre(state)
    _maj(state, "ignore", key, vox=[60, 20, 60], verdict="ecarter")
    t("decider", date=D1, point=[66, 20, 60], decision="a_revoir")    # à 12 mm : permis
    avant = store.load_map(key)
    for nom, k in (("decider", {"decision": "annuler"}), ("decider", {"decision": "ecarter"}), ("suivre", {})):
        assert "lecteur a déjà décidé" in t(nom, erreur=True, date=D1, point=[64, 20, 60], **k)
    assert store.load_map(key) == avant and len(avant["ignores"]) == 2


def test_refusals_that_used_to_be_false_successes(ouvre):
    state = State()
    _ouvrir(state, D1)
    t = ouvre(state)
    assert "hors de l'image" in t("suivre", erreur=True, date=D1, point=[999, 1, 1])
    assert t("etat")["suivi"] is None    # pas de carte vide, qui fixerait la séance de référence
    t("suivre", date=D1, point=L1)
    n = state.pilote["n"]
    for p in ([5, 5, 5], [500, 1, 1]):
        assert "Aucune décision" in t("decider", erreur=True, date=D1, point=p, decision="annuler")
    assert "déjà suivi : L1" in t("decider", erreur=True, date=D1, point=L1, decision="ecarter")
    m = store.load_map(store.patient_key(state.vol[3]))
    assert state.pilote["n"] == n and not m.get("ignores")


def test_exclusion_by_the_reader_is_not_lifted(ouvre):
    state = State()
    _ouvrir(state, D1)
    key = _carte(state)
    t, l = ouvre(state), lambda: store.load_map(key)["lesions"][0]
    t("statuer", date=D1, lesion="L1", statut="retenue")
    assert "statut_par" not in l()                                     # rien n'a changé : rien à attribuer au LLM
    t("statuer", date=D1, lesion="L1", statut="exclue")
    t("statuer", date=D1, lesion="L1", statut="retenue")
    assert (l()["status"], l()["statut_par"]) == ("valide", "pilote")  # sa propre exclusion : il peut revenir dessus, et c'est dit
    _maj(state, "status", key, id="L1", status="exclu")
    for s in ("retenue", "exclue"):
        assert "lecteur a exclu" in t("statuer", erreur=True, date=D1, lesion="L1", statut=s)
    assert l()["status"] == "exclu" and "statut_par" not in l()
    assert "retenue par le LLM" in PAGE


def test_validated_session_is_to_review_again_once_the_pilot_changed_it(ouvre):
    state = State()
    vol, key, new = _suivie(state)
    state.ftask = None
    t = ouvre(state)
    revues = lambda: store.load_map(key).get("seances_revues")

    def valide():
        followup._follow(state, vol, key, 2.5, 0.0)
        state.ftask = None
        assert followup._ref_post(state, "/ref/record", {"key": key, "reviewed": True}, vol) == {"ok": True} and revues() == [D2]
    valide()
    t("appliquer_suivi", date=D2, seuil=2.5)
    assert revues() == [D2]                                            # mêmes mesures : la validation tient
    t("rattacher", date=D2, point=[20, 20, 20], lesion="L1")
    assert not revues() and relevance.bilan([("a", store.load_map(key))])["seances_revues"] == 0
    valide()
    t("suivre", date=D2, point=[int(c) for c in new[0]["peak"]])
    assert not revues()
    valide()
    m = store.load_map(key)
    m["dates"][D2]["values"]["L1"]["suv_max"] += 1
    store.save_map(key, m)
    t("appliquer_suivi", date=D2, seuil=2.5)
    assert not revues()


def test_merge_keeps_the_mark_of_the_pilot(ouvre):
    state = State()
    vol, key, new = _suivie(state)
    p = [int(c) for c in new[0]["peak"]]
    lid = ouvre(state)("suivre", date=D2, point=p)["lesion"]
    _maj(state, "merge", key, id=lid, into="L1")
    l, = store.load_map(key)["lesions"]
    assert l["seen"][D2] == p and l["pilote"] == [D2]


def test_long_follow_is_not_recorded_behind_the_client(ouvre, monkeypatch):
    """Au-delà de ATTENTE, l'outil rend la main sans rien enregistrer ; rappelé, il enregistre."""
    state = State()
    vol, key, new = _suivie(state)
    state.ftask = None
    t, vrai, ouvert = ouvre(state), followup._follow, threading.Event()
    monkeypatch.setattr(followup, "_follow", lambda *a, **k: (ouvert.wait(30), vrai(*a, **k))[1])
    monkeypatch.setattr(pilote, "ATTENTE", 1)
    avant, t0 = store.load_map(key), time.monotonic()
    assert t("appliquer_suivi", date=D2, seuil=2.5) == {"etat": "suivi en cours", "enregistre": False, "suite": "rappelez appliquer_suivi dans une minute"}
    assert time.monotonic() - t0 < 10 and store.load_map(key) == avant
    ouvert.set()
    monkeypatch.setattr(pilote, "ATTENTE", 30)
    r = t("appliquer_suivi", date=D2, seuil=2.5)
    assert r["enregistre"] and r["lesions"]["L1"]["unite_sul_peak"] == "SUV" and D2 in store.load_map(key)["dates"]


def test_evolution_tells_an_unaligned_session(ouvre):
    """« Alignée » vaut pour chaque date, et seulement si la séance affichée l'est aussi."""
    state = State()
    ids = _pool(state, ("sA", D1, (0, 0, 0)), ("sB", D2, (3, -4, 5)))
    suv, ct, _ = _seance((6, 0, 0))
    ids["sC"] = state.series.add("sC", pre=(suv, (2.0, 2.0, 2.0), None, _pat(D3)))    # sans CT : jamais alignée
    _idle(state.series)
    t = ouvre(state)
    dit = lambda date, folder, d: (_ouvrir(state, date, d, folder), {x["date"]: x["position_alignee"] for x in t("evolution", date=date, point=L1)["dates"]})[1]
    assert {s["date"]: s["alignee"] for s in t("etat")["seances"]} == {D1: True, D2: True, D3: False}
    assert dit(D1, "sA", (0, 0, 0)) == {D1: True, D2: True, D3: False}
    assert dit(D3, "sC", (6, 0, 0)) == {D1: False, D2: False, D3: True}


def test_units_follow_each_date(ouvre):
    state = State()
    _ouvrir(state, D1)
    key = _carte(state)
    m = store.load_map(key)
    m["dates"][D1]["unit"] = "SUL"
    m["dates"][D2] = {**m["dates"][D1], "unit": "SUV"}
    store.save_map(key, m)
    v = ouvre(state)("lesions_suivies", lesion="L1")["detail"]["mesures"]
    assert [v[d]["unite_sul_peak"] for d in (D1, D2)] == ["SUL", "SUV"]


def test_fixation_dismissed_by_the_pilot_stays_to_be_decided(ouvre):
    """« Écarter » du LLM ne retire rien de la liste du lecteur et ne compte pas comme une fixation déjà écartée par lui."""
    state = State()
    vol, key, new = _suivie(state)
    p = [int(c) for c in new[0]["peak"]]
    ouvre(state)("decider", date=D2, point=p, decision="ecarter")
    n = next(n for n in followup._follow(state, vol, key, 2.5, 0.0)["new"] if n["peak"] == p)
    assert n["pilote"] == "ecarter" and "decision" not in n
    assert "n.pilote" in _segment('$("fnew").replaceChildren', "// --- Bilan des décisions")


def test_action_refused_when_the_session_changed(ouvre):
    state = State()
    _ouvrir(state, D1)
    vue = state.shown
    t = ouvre(state)
    t("suivre", date=D1, point=L1)
    _ouvrir(state, D2)
    key = store.patient_key(state.vol[3])
    assert "n'est pas affichée" in t("suivre", erreur=True, date=D1, point=[60, 45, 30])
    rep = pilote._appel("POST", "/ref/update", {"key": key, "op": "add", "vox": [60, 45, 30], "vue": vue})
    assert rep[0] == 409 and "a changé" in json.loads(rep[2])["error"]
    assert len(store.load_map(key)["lesions"]) == 1


# --- vie privée ---

def test_nothing_free_leaves_even_in_opinions_and_errors(ouvre, monkeypatch):
    state = State()
    vol, key, new = _suivie(state, folder="C:/CANARI/examen")
    state.ftask = None    # `_follow` appelé sans la route, qui l'efface
    t = ouvre(state)
    _maj(state, "name", key, id="L1", value="CANARI foie")
    _maj(state, "note", key, id="L1", value="note ZORGLUB")
    t("appliquer_suivi", date=D2)
    m = store.load_map(key)
    for i, d in enumerate(m["dates"].values()):
        d["acq"] = {"Machine": f"CANARI {i}", "Reconstruction": f"ZORGLUB {i}", "Poids": "70 kg"}
        for v in d["values"].values():
            if v and v.get("ct"):
                v["ct"] = {"why": "ZORGLUB"}
    m["lesions"][0]["organe"] = "CANARI"
    m["dates"]["CANARI"] = m["dates"][D2]    # carte importée d'ailleurs : les clés aussi sont des textes libres
    m["lesions"].append({**m["lesions"][0], "id": "ZORGLUB"})
    store.save_map(key, m)
    L = t("lesions_suivies")
    assert L["lesions"][0]["lesion"] == "L1" and L["dates_enregistrees"] == [D1, D2] and L["lesions"][0]["suv_max"][D2] > 0
    assert t("lesions_suivies", lesion="L1")["detail"]["mesures"][D2]["suv_max"] == L["lesions"][0]["suv_max"][D2]
    assert "Aucune lésion L99" in t("lesions_suivies", erreur=True, lesion="L99")
    for methode in ("percist", "recist"):
        a = t("avis", methode=methode)
        assert a["libelle"] and (methode == "recist" or "n° 1 → n° 2" in str(a["avertissements"]))    # machine : un rang, la différence reste dite
    assert store.load_map(key) == m    # la méthode demandée n'est pas enregistrée
    t("etat"), t("fixations", date=D2, seuil=2.5), t("appliquer_suivi", date=D2, seuil=2.5)
    t("ajouter_seance", erreur=True, dossier="C:/CANARI/absent")
    t("enregistrer_travail", erreur=True, dossier="C:/CANARI/absent", nom="essai")
    for e in ("Refusé : C:\\CANARI\\x", "Refusé : /data/CANARI", "\\\\serveur\\CANARI"):
        monkeypatch.setattr(pilote, "_appel", lambda *a, e=e: (500, "", json.dumps({"error": e}).encode()))
        t("etat", erreur=True)
    monkeypatch.setattr(pilote, "_appel", lambda *a: 1 / 0)
    assert "inattendue" in t("etat", erreur=True)


def test_free_text_in_the_study_date_never_leaves(ouvre, tmp_path):
    _examen(tmp_path / "un", "ZORGLUB JEAN", (12, 16, 10))
    state = State()
    t = ouvre(state)
    assert t("ajouter_seance", dossier=str(tmp_path / "un")) == {"etat": "prête", "date": "date illisible"}
    e = t("etat")
    assert e["seances"][0]["date"] == "date illisible" and e["seance_affichee"] in (None, "date illisible")


@pytest.mark.parametrize("dossier", ["\\\\exemple.invalid\\x", "//exemple.invalid/x", " \\/exemple.invalid/x", "\\\\?\\UNC\\exemple.invalid\\x", "\\??\\UNC\\exemple.invalid\\x"])
def test_network_path_never_reaches_the_application(monkeypatch, dossier):
    monkeypatch.setattr(pilote, "_appel", lambda *a: pytest.fail("appel de l'application"))
    for nom, k in (("ajouter_seance", {}), ("enregistrer_travail", {"nom": "x"})):
        assert "Chemin réseau refusé" in brut(nom, dossier=dossier, **k)["content"][0]["text"]


def test_locked_data_stay_locked(ouvre):
    state = State()
    _ouvrir(state, D1)
    _carte(state)
    t = ouvre(state)
    store.enable("verrou de test", chiffre=False)
    try:
        for nom, k in (("fixations", {"date": D1, "seuil": 2.5}), ("lesions_suivies", {}), ("avis", {}), ("suivre", {"date": D1, "point": [60, 45, 30]}),
                       ("decider", {"date": D1, "point": [60, 45, 30], "decision": "ecarter"}), ("appliquer_suivi", {"date": D1})):
            assert "déverrouillez" in t(nom, erreur=True, **k), nom
        assert "déverrouillez" in t("etat")["suivi"]
    finally:
        store._S.update(token=None)


# --- de bout en bout, sur de vrais fichiers DICOM (synthétiques) ---

def _examen(dossier, date, foyer):
    dossier.mkdir(parents=True)
    raw = np.full((24, 32, 32), 1000, np.uint16)
    raw[tuple(slice(c - 1, c + 2) for c in foyer)] = 20000
    dicom_synth.write_pet(dossier, raw, [4.0 * k for k in range(24)], slopes=[2.0] * 24)
    for f in dossier.iterdir():
        ds = pydicom.dcmread(f)
        ds.PatientName, ds.PatientID, ds.PatientBirthDate, ds.StudyDate = "ZORGLUB^CANARI", "PH-0009", "19500101", date
        ds.save_as(f)


def test_whole_work_is_saved_and_opens_again(ouvre, tmp_path, monkeypatch):
    A, B = tmp_path / "CANARI" / "un", tmp_path / "CANARI" / "deux"
    _examen(A, "20260401", (12, 16, 10))
    _examen(B, "20260701", (12, 16, 10))
    monkeypatch.setattr(viewer, "BROWSE", True)    # PC avec boîte native : le dossier donné par le pilote suffit
    monkeypatch.setattr(viewer, "browse", lambda *a: pytest.fail("boîte native ouverte"))
    state = State()
    t = ouvre(state)
    assert t("etat") == {"seance_affichee": None, "chargement_en_cours": False, "seances": []}
    assert t("ajouter_seance", dossier=str(A))["date"] == D1
    assert "déjà" in t("ajouter_seance", erreur=True, dossier=str(A))
    assert t("ajouter_seance", dossier=str(B))["date"] == D2
    _idle(state.series)
    t("afficher_seance", date=D1)
    p = t("fixations", date=D1, seuil=2.5)["fixations"][0]["point"]
    t("suivre", date=D1, point=p)
    assert "Aucune séance" in t("afficher_seance", erreur=True, date="02/02/2020")
    t("afficher_seance", date=D2)
    r = t("appliquer_suivi", date=D2, seuil=2.5)
    assert r["lesions"]["L1"]["suv_max"] > 2.5 and r["nouvelles_fixations_total"] == 0
    assert len(t("evolution", date=D2, point=p)["dates"]) == 2
    assert t("avis")["details"][0]["date"] == D2
    ou = tmp_path / "CANARI"
    assert t("enregistrer_travail", dossier=str(ou), nom="travail")["suivi_inclus"]
    octets = (ou / "travail.netscan").read_bytes()
    assert "existe déjà" in t("enregistrer_travail", erreur=True, dossier=str(ou), nom="travail") and (ou / "travail.netscan").read_bytes() == octets
    # même avec replace, rien n'est écrasé sans la boîte native ; et rien n'est rangé si la page montre une autre séance
    corps = {"page": {}, "folder": str(ou), "name": "travail", "replace": True}
    assert json.loads(pilote._appel("POST", "/work/save", corps)[2]) == {"exists": True} and (ou / "travail.netscan").read_bytes() == octets
    assert pilote._appel("POST", "/work/save", {**corps, "name": "autre", "vue": state.shown - 1})[0] == 409 and not (ou / "autre.netscan").exists()
    assert pilote._appel("POST", "/export.pdf", {"state": {}, "vue": state.shown - 1})[0] == 409
    # réouverture : mêmes séances, même suivi, et tous les réglages que la page relit (workApply)
    code, _, w = pilote._appel("POST", "/work/load", {"folder": str(ou), "file": "travail.netscan"})
    w = json.loads(w)
    assert code == 200 and w["suivi"] and len(json.loads(octets)["folders"]) == 2
    champs = re.search(r"const W_FIELDS = (\[.*?\]);", PAGE)[1]
    assert set(w["page"]["champs"]) == set(json.loads(champs))
    lus = set(re.findall(r"\bp\.(\w+)", _segment("async function workApply(p)", "// Sans boîte de fichier native")))
    assert lus <= set(w["page"]) and len(w["page"]["coupes"]) == len(w["page"]["zoom"]) == 3
    assert set(w["page"]["filtre"]) == set(re.findall(r"(\w+):", re.search(r"const LESF0 = \{(.*?)\}", PAGE)[1]))


# --- la page suit ---

def test_page_is_told_what_the_pilot_did(ouvre):
    state = State()
    _ouvrir(state, D1)
    t = ouvre(state)
    lire = lambda: json.loads(pilote._appel("GET", "/pilote")[2])
    a = lire()
    assert set(a) == {"n", "carte", "suivi", "aller", "action", "point", "vue_point", "vue", "date", "chargement"} and a["n"] == 0
    assert json.loads(pilote._appel("GET", "/info")[2])["vue"] == a["vue"] == state.shown
    t("aller_a", date=D1, point=L1)
    b = lire()
    assert b["aller"] == b["n"] > 0 and b["carte"] == 0 and b["point"] == L1 and b["vue_point"] == b["vue"]
    t("suivre", date=D1, point=L1)
    c = lire()
    assert c["carte"] == c["n"] > b["n"] and c["action"] == "suivre" and c["aller"] == b["n"]
    _ouvrir(state, D2)
    assert lire()["vue"] != a["vue"] and lire()["vue_point"] != lire()["vue"]
    for corps in ({"action": "CANARI"}, {"action": "aller"}, {"action": "suivi", "point": L1}, {"action": "aller", "vue": state.shown, "point": [999, 0, 0]}, {"action": "aller", "vue": state.shown, "point": "x"}, []):
        assert pilote._appel("POST", "/pilote", corps)[0] == 400, corps
    assert pilote._appel("POST", "/pilote", {"action": "aller", "vue": a["vue"], "point": L1})[0] == 409


def _node(js):
    return json.loads(subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", check=True, timeout=60).stdout)


def test_page_side_of_the_pilot():
    assert set(re.findall(r"(\w+): \"", _segment("const LLM_DIT = {", "let llmBusy"))) == set(viewer.PILOTE_ACTIONS)
    assert 'path.startsWith("/ref/") || path === "/work/save" ? { vue: pageVue' in PAGE and "{ vue: pageVue, state, patient" in PAGE


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
def test_page_follows_the_pilot_without_losing_the_reader():
    """llmPoll exécuté sans navigateur : dernier chargement en échec, mesures effacées dites, carte relue en entier, revue en cours."""
    out = _node("""
const dit = [], fait = [], ms = [{ text: "Règle 12 mm" }], document = { hidden: false, querySelector: () => null }, $ = () => ({ dataset: {} });
let watching = 0, workBusy = false, fixBusy = false, valBusy = false, followRun = null, rev2 = null, shape = [1, 1, 1], refSeen = { x: 1 }, orgOk = 1, pageVue = 1, llmN = 5;
let r = { n: 5, carte: 0, suivi: 0, aller: 0, action: null, point: null, vue_point: null, vue: 2, chargement: false };
const getJson = async () => r, toast = t => dit.push(t), srsPoll = () => {}, loadData = () => {}, autoFollow = () => fait.push("suivi"), loadRefs = async () => fait.push("carte");
const watch = async () => fait.push("watch"), start = async () => { fait.push("start"); pageVue = r.vue; ms.length = 0; }, gotoLesion = l => fait.push(l.peak);
""" + _segment("const LLM_DIT = {", "setInterval(llmPoll") + """
(async () => {
  await llmPoll();                                                             // séance changée, dernier chargement du serveur en erreur
  r = { ...r, n: 6, action: "afficher" }; await llmPoll();
  const change = fait.splice(0), textes = dit.splice(0);
  r = { ...r, n: 7, carte: 7, action: "rattacher" }; await llmPoll();
  const carte = fait.splice(0);
  r = { ...r, n: 8, aller: 8, point: [1, 2, 3], vue_point: 2 };
  rev2 = {}; await llmPoll(); const revue = fait.splice(0);
  rev2 = null; await llmPoll();
  console.log(JSON.stringify({ change, textes, carte, vide: Object.keys(refSeen).length, revue, apres: fait, dernier: dit[dit.length - 1] }));
})();
""")
    assert out["change"] == ["start"] and len(out["textes"]) == 2 and all("Règle 12 mm" in t for t in out["textes"])
    assert out["carte"] == ["carte", "suivi"] and out["vide"] == 0
    assert out["revue"] == [] and out["apres"] == [[1, 2, 3]] and "Règle" not in out["dernier"]


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
def test_checkbox_ignores_the_pilot_and_shows_its_opinion():
    out = _node("""
const REF_MM = 10, mmBetween = (a, b) => Math.hypot(...a.map((p, k) => p - b[k])), examDate = () => "01/07/2026", lsGet = () => null, valKey = () => "v", lesId = l => l.peak.join(",");
const lesionList = [[0, 0, 0], [50, 0, 0], [90, 0, 0]].map(peak => ({ peak }));
const x = (z, plus) => ({ date: "01/07/2026", vox: [z, 0, 0], verdict: "ecarter", ...plus });
const fmap = { ignores: [x(0), x(50, { source: "pilote" })] };
""" + _segment("function valMap()", "const valSave") + """
console.log(JSON.stringify(lesionList.map(l => [isValid(l), llmAvis(l)])));
""")
    assert out == [[False, ""], [True, "LLM : à écarter"], [True, ""]]
    assert "${llmAvis(l)}" in _segment("const relCell", "// --- Second avis")


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
def test_own_session_change_is_not_followed_twice():
    out = _node("""
let watching = 0, shape = 1, vu = [];
const LOAD_BUSY = "", srsSay = () => {}, srsPost = async () => { vu.push(watching); return { started: true }; }, srsCloseOnA = async (a, p) => p, watch = async () => { vu.push(watching); return "ready"; };
""" + _segment("async function srsShowA(id)", "async function watchCompare") + """
srsShowA("1").then(s => console.log(JSON.stringify([s, vu, watching])));
""")
    assert out == ["ready", [1, 1], 0]


def test_large_followup_fits_in_a_client_answer(monkeypatch):
    """115 lésions à 9 dates : réponse courte (un client MCP refuse au-delà d'environ 25 000 jetons), paginée sans perte."""
    v = {"suv_max": 3.14159, "sul_peak": 2.1, "vol_ml": 1.2, "peak": [100, 200, 200], "flags": ["excrétion possible"]}
    ids = [f"L{i}" for i in range(1, 116)]
    m = {"ref_date": D1, "lesions": [{"id": i, "status": "valide", "since": D1, "seen": {D1: [1, 2, 3]}} for i in ids],
         "dates": {f"0{d}/01/2026": {"unit": "SUL", "values": {i: v for i in ids}} for d in range(1, 10)}}
    monkeypatch.setattr(pilote, "_cle", lambda: "k")
    monkeypatch.setattr(pilote, "lire", lambda *a, **k: m)
    pages, debut = [], 0
    while True:
        r = pilote.lesions_suivies(debut=debut)
        assert len(json.dumps(r)) < 30_000 and r["total"] == 115
        pages += [l["lesion"] for l in r["lesions"]]
        if not r["non_rendues_apres"]:
            break
        debut += r["rendues"]
    assert pages == ids


# --- mode guidé de la page (#llm) : le LLM clique dans la page elle-même ---
def test_page_llm_cannot_act_as_the_reader():
    """Ce que la page envoie en mode #llm (`pilote: true`) : tout geste réservé au lecteur est refusé, carte inchangée."""
    state = State()
    _ouvrir(state, D1)
    key = _carte(state)
    avant = store.load_map(key)
    for op, k in (("review", {"value": "ok"}), ("review", {"value": "absent"}), ("remove", {}), ("merge", {"into": "L1"}), ("name", {"value": "x"}), ("note", {"value": "x"}),
                  ("ganglion", {"value": True}), ("pe_non_cible", {"date": D1, "value": True}), ("method", {"cancer": "autre", "methode": "percist"})):
        r = followup._ref_post(state, "/ref/update", {"key": key, "op": op, "id": "L1", "pilote": True, **k}, state.vol)
        assert "Réservé au lecteur" in r["error"], op
    assert store.load_map(key) == avant


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
def test_page_llm_marks_its_actions_and_keeps_the_reader_checkbox():
    out = _node("""
const envois = [], dit = [], range = [], location = { hash: "#llm" }, pageVue = 7, RETRY = "";
const postJson = async (path, obj) => (envois.push([path, obj]), { json: async () => ({ ok: true, ignores: [{ source: "pilote" }] }) });
let valBusy = false, fmap = { ignores: [] }, fkey = "k", rendus = 0;
const llmAvis = () => fmap.ignores.length ? "LLM : à écarter" : "", valMap = () => (range.push("lu"), {}), valSave = () => range.push("écrit"), toast = t => dit.push(t), renderLesions = () => rendus++;
const refUpdate = (op, f) => post("/ref/update", { key: fkey, op, ...f });
""" + _segment("const llmPage = ", "// stockage du navigateur") + _segment("async function toggleValid", "  const m0 = valMap(), v = ") + """}
(async () => {
  const l = { peak: [1, 2, 3] };
  await toggleValid(l); await toggleValid(l);
  await toggleValid({ ...l, inref: 1, refname: "L1" });
  await post("/srs/show", { id: "1" });
  location.hash = ""; await post("/ref/record", { key: "k" });
  console.log(JSON.stringify({ envois, dit: dit.length, range, rendus }));
})();
""")
    ops = [o for _, o in out["envois"]]
    assert [(o["op"], o["pilote"], o["vue"]) for o in ops[:2]] == [("ignore", True, 7), ("unignore", True, 7)]
    assert ops[2] == {"id": "1"} and ops[3] == {"vue": 7, "key": "k"} and len(ops) == 4
    assert out["dit"] == 1 and out["range"] == [] and out["rendus"] == 3    # le choix ✓ du lecteur, gardé par le navigateur, n'est ni lu ni écrit


def test_page_llm_hides_identity_and_guides():
    assert "llmPage() ? [] : Object.keys(p)" in _segment("async function loadPatient", "renderSteps();")
    reserve = _segment("const LLM_RESERVE = ", "document.addEventListener")
    for sel in ("#gotodata", "#datasec", "#wload", "data-act=rm", "#iatbl", "#ianew", ".iaun"):
        assert sel in reserve
    assert 'id="llmetat"' in PAGE and PAGE.index("<main>") < PAGE.index('id="llm"') < PAGE.index('id="views"')


# --- comptes rendus du radiologue ---
def test_reports_are_masked():
    info = {"Nom": "Zoé Anne-Lise LE GOFFIC", "Identifiant": "PH-0009", "Naissance": "05/02/1950"}
    m = lambda t: patient.sans_identite(t, info)
    for t in ("Mme LE GOFFIC Zoé", "zoe le goffic", "GOFFIC", "Dossier ph-0009", "née le 05/02/1950", "DDN : 5.2.50", "1950-02-05", "19500205", "le 5 février 1950",
              "Docteur Jean-Paul Dupont", "Dr É. MARTIN", "Tél. 01 23 45 67 89", "x.y@hopital.fr", "2 50 02 75 123 456 78"):
        r = m(t)
        assert "[" in r and not re.search(r"goffic|zo[eé]|0009|1950|5\.2\.50|dupont|martin|23 45|@|123 456", r, re.I), (t, r)
    garde = "Nodule de 12 x 8 mm, SUVmax 5,2 le 24/11/2026 (contre 7,1 le 04/09/2026).\nFoie : RAS. Le ganglion mesure 15 mm. PR RECIST, taille 1,70 m Poids stable, 1950 UI."
    assert m(garde) == garde and m("") == ""
    assert patient.sans_identite("LI va bien, le foie aussi, lien", {"Nom": "Bo LI"}) == "[nom] va bien, le foie aussi, lien"


def test_report_tool_masks_reads_only_and_obeys_the_lock(ouvre):
    state = State()
    ids = _pool(state, ("sA", D1, (0, 0, 0)), ("sB", D2, (3, -4, 5)))
    pat = {**_pat(D1), "Nom": "Jean ZORGLUB"}
    vol = _ouvrir(state, D1, folder="sA")
    vol[3].update(pat)
    key = store.patient_key(pat, create=True)
    store.save_cr(key, D1, "M. ZORGLUB, né le 01/01/1950, PH-0009.\nFoie : RAS.")
    store.save_cr(key, D2, "Zorglub : progression. " + "x " * pilote.CR_LONG)
    store.save_cr_file(key, D2, {"nom": "CANARI.pdf", "data": "AAAA"})
    avant = {p: p.read_bytes() for p in store.DIR.rglob("*") if p.is_file()}
    t = ouvre(state)
    r = t("compte_rendu", date=D1)
    assert r["compte_rendu"].endswith("Foie : RAS.") and "[nom]" in r["compte_rendu"] and r["fichier_joint"] is False
    r = t("compte_rendu", date=D2)    # séance non affichée, fichier joint annoncé sans son nom
    assert r["compte_rendu"].startswith("[nom] : progression.") and r["fichier_joint"] is True and r["caracteres_non_rendus"] > 0
    assert "Aucune séance" in t("compte_rendu", erreur=True, date=D3)
    assert {p: p.read_bytes() for p in store.DIR.rglob("*") if p.is_file()} == avant and len(ids) == 2
    store.enable("phrase secrète de test", chiffre=False)
    assert t("compte_rendu", erreur=True, date=D1) == pilote.VERROU


def test_page_llm_reads_reports_without_the_editor():
    bloc = _segment("async function srsCr", 'let r = await srsPost("/srs/cr"')
    assert 'getJson("/pilote/cr?id="' in bloc and "return ux2dConfirm(" in bloc and "/pilote/cr" in viewer.DATA_ROUTES
