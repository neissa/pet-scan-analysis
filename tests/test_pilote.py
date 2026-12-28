"""Pilotage par un LLM (pilote.py, serveur MCP) : protocole, outils, vie privée, traçabilité, verrou et page qui suit."""
import base64
import io
import json
import re
import socket
import subprocess
import sys
from pathlib import Path

import numpy as np
import pydicom
import pytest
from PIL import Image

import dicom_synth
import followup
import pilote
import relevance
import store
import viewer
from page import PAGE
from test_revue_front import _segment
from test_series import _idle
from test_validation import D1, D2, L1, NEUVE, _carte, _maj, _ouvrir, _suivie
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
    entree = "\n".join([json.dumps({"jsonrpc": "2.0", **m}) for m in M] + ["{pas du json", "[]", ""]).encode()
    p = subprocess.run([sys.executable, str(Path(pilote.__file__)), "--port", str(port)], input=entree, capture_output=True, timeout=60)
    assert p.returncode == 0 and b"\r" not in p.stdout and not p.stderr
    R = [json.loads(x) for x in p.stdout.decode("utf-8").splitlines()]
    assert [r["id"] for r in R] == [1, "a", 2, 3, 4, 5, None, None] and all(r["jsonrpc"] == "2.0" for r in R)
    assert R[0]["result"]["protocolVersion"] == "2025-06-18" and "tools" in R[0]["result"]["capabilities"] and R[1]["result"] == {}
    assert R[3]["result"]["isError"] and "lancez l'application" in R[3]["result"]["content"][0]["text"]
    assert [r["error"]["code"] for r in R[4:]] == [-32602, -32601, -32700, -32600]


def test_tools_are_strict_annotated_and_none_deletes():
    T = {t["name"]: t for t in pilote.repondre({"id": 1, "method": "tools/list"})["result"]["tools"]}
    assert set(T) == {"etat", "fixations", "image", "evolution", "lesions_suivies", "avis", "ajouter_seance", "afficher_seance", "aller_a", "suivre", "rattacher", "decider",
                      "statuer", "appliquer_suivi", "enregistrer_travail"}
    assert all(n.isascii() and t["inputSchema"]["additionalProperties"] is False and len(t["description"]) < 400 for n, t in T.items())
    assert {n for n, t in T.items() if t["annotations"]["readOnlyHint"]} == {"etat", "fixations", "image", "evolution", "lesions_suivies", "avis"}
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
    assert t("fixations", date=D1)["seuil_suv"] == pytest.approx(e["seuil_percist_suv"], abs=0.02)
    assert "n'est pas affichée" in t("fixations", erreur=True, date=D2, seuil=2.5)
    for k in ({}, {"vue": "coronale", "point": L1, "zoom": 4}, {"vue": "sagittale", "couche": "ct"}, {"vue": "mip", "couche": "tep"}):
        im = brut("image", date=D1, **k)["content"][1]
        assert im["type"] == "image" and im["mimeType"] == "image/png" and im["data"].startswith("iVBOR")
    assert "50 % de la largeur" in t("image", date=D1, point=L1, zoom=4)
    assert "hors de l'image" in t("image", erreur=True, date=D1, point=[999, 1, 1])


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
    assert L["lesions"][0]["lesion"] == "L1" and L["dates_enregistrees"] == [D1, D2] and L["lesions"][0]["mesures"][D2]["suv_max"] > 0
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


def test_page_side_of_the_pilot():
    assert set(re.findall(r"(\w+): \"", _segment("const LLM_DIT = {", "let llmBusy"))) == set(viewer.PILOTE_ACTIONS)
    s = _segment("const llmAttend", "setInterval(llmPoll")
    assert all(x in s for x in ("document.hidden", "watching", "dialog[open]", "workBusy", "await watch()", "gotoLesion(")) and s.count("llmAttend()") >= 2
    assert 'path.startsWith("/ref/") ? { vue: pageVue' in PAGE
