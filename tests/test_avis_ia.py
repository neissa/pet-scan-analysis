"""Second avis par IA (B4) : éteint par défaut, charge utile par liste blanche, aperçu == envoi, clé jamais rendue, sortie
validée, délai, annulation. `avis_ia.urlopen` est remplacé partout : aucun appel réseau."""
import inspect
import http.client
import io
import json
import re
import shutil
import subprocess
import sys
import threading
import urllib.error
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

import avis_ia
import followup
import relevance
import render
import store
import thumbs
from page import PAGE
from test_privacy import Client
from test_revue_front import _segment
from test_validation import D1, D2, FOIE, L1, NEUVE, _carte, _maj, _ouvrir, _suivie
from test_viewer import _server, _wait
from viewer import State

CLE = "cle-de-test-0123456789abcdef"  # valeur de test, jamais une vraie clé
CHAMPS = {"i", "sul_peak", "sul_max", "suv_mean", "volume_ml", "hu", "rapport_foie", "rapport_sang", "excretion", "ganglion", "organe",
          "contact", "drapeaux", "zone_exclue", "classe", "proposition", "criteres"}


class _Rep:
    def __init__(self, obj):
        self.b = obj if isinstance(obj, bytes) else json.dumps(obj).encode()

    def read(self, *a):
        return self.b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _reponse(avis, fin="end_turn"):
    """Réponse de l'API Messages : un bloc de réflexion vide, puis le JSON de la sortie structurée dans le dernier bloc texte."""
    return {"type": "message", "role": "assistant", "model": "modele-renvoye-par-l-api", "stop_reason": fin,
            "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": json.dumps({"avis": avis})}]}


def _faux(monkeypatch, reponse):
    """Remplace l'appel réseau ; reponse(corps) -> objet réponse, ou lève. Rend la liste des demandes vues."""
    vus = []

    def urlopen(req, timeout=None):
        vus.append((req, timeout))
        r = reponse(json.loads(req.data))
        return _Rep(r)
    monkeypatch.setattr(avis_ia, "urlopen", urlopen)
    return vus


def _pret(monkeypatch, cle=True, foie=False):
    """Séance suivie avec ses nouvelles fixations (foie : un second foyer, dans le foie), serveur, second avis activé (clé par
    variable d'environnement)."""
    state = State()
    _ouvrir(state, D1)
    key = _carte(state)
    vol = _ouvrir(state, D2)
    vol[0][NEUVE] = 7.0
    if foie:
        vol[0][58, 45, 30] = 9.0
    new = followup._follow(state, vol, key, 2.5, 0.0)["new"]
    if cle:
        monkeypatch.setenv("PETSCAN_IA_KEY", CLE)
    else:
        monkeypatch.delenv("PETSCAN_IA_KEY", raising=False)
    srv = _server(state)
    c = Client(srv)
    assert c.get("/settings?ia=1")[1]["ia"] is True
    return state, vol, key, new, srv, c


# --- éteint par défaut ---

def test_import_viewer_does_not_load_the_module():
    code = "import sys, viewer; assert 'avis_ia' not in sys.modules, 'avis_ia importé par viewer'"
    r = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[1], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-400:]


def test_off_by_default_no_call_and_json_error(monkeypatch):
    monkeypatch.setenv("PETSCAN_IA_KEY", CLE)
    vus = _faux(monkeypatch, lambda corps: _reponse([]))
    state = State()
    _suivie(state)
    srv = _server(state)
    c = Client(srv)
    try:
        assert store.config()["ia"] is False and c.get("/settings")[1] == {"calc_cache": True, "ia": False, "cle_presente": True}
        assert not (store.DIR / "config.json").exists()          # lire le réglage n'écrit rien
        st, r = c.get("/ia/apercu")
        assert st == 409 and "désactivé" in r["error"] and state.ia is None
        st, r = c.post("/ia/avis", {"jeton": "x"})
        assert st == 409 and "désactivé" in r["error"]
        assert vus == [] and store.ia_log() == []
        # consentement : l'activation exige une origine prouvée (comme /data/delete) ; lire et désactiver restent souples
        assert c.req("GET", "/settings?ia=1", site="")[0] == 403 and c.req("GET", "/settings?ia=1", site="cross-site")[0] == 403
        assert store.config()["ia"] is False
        assert c.req("GET", "/settings?ia=0", site="")[1]["ia"] is False and c.req("GET", "/settings", site="")[0] == 200
    finally:
        srv.shutdown()


# --- ce qui part ---

def test_payload_is_a_whitelist_built_field_by_field():
    piege = {"name": "Dupont lobe droit", "note": "vu avec Dr Martin", "date": "12/03/2024", "folder": "C:/patients/DUPONT", "peak": [411, 522, 633],
             "Machine": "Scanner-XYZ", "id": "L7", "organe": "Dupont Jean", "contact": ["Foie", "Dr Martin"], "flags": ["excrétion possible", "texte libre"],
             "exclu": "12/03/2024", "sul_peak": 4.23456, "sul_max": 5.98765, "suv_mean": 3.21, "vol_ml": 2.345, "Poids": "70 kg"}
    ctx = {"foie": {"mean": 2.0, "sd": 0.2, "nom": "Dupont"}, "sang": {"mean": 1.5, "sd": 0.1}, "hu": 37.4, "excretion": True, "ganglion": "oui", "dossier": "C:/x"}
    f = avis_ia.fixation(piege, ctx, "haute", "suivre", [{"nom": "intensité", "valeur": "SULpeak 4,23 Dupont", "effet": ""},
                                                          {"nom": "déjà écartée", "valeur": "le 12/03/2024", "effet": ""}])
    assert set(f) == CHAMPS - {"i"} and not set(f) & {"name", "note", "date", "folder", "peak", "Machine", "id"}
    assert (f["sul_peak"], f["sul_max"], f["suv_mean"], f["volume_ml"], f["hu"], f["rapport_foie"], f["rapport_sang"]) == (4.2, 6.0, 3.2, 2.3, 40, 3.0, 4.0)
    assert (f["excretion"], f["ganglion"], f["organe"], f["contact"], f["drapeaux"], f["zone_exclue"]) == (True, False, None, ["Foie"], ["excrétion possible"], None)
    assert (f["classe"], f["proposition"], f["criteres"]) == ("à examiner", "suivre", [{"nom": "intensité", "effet": ""}])
    txt = json.dumps(f, ensure_ascii=False)
    for interdit in ("Dupont", "Martin", "12/03", "C:/", "411", "522", "633", "L7", "XYZ", "70 kg", "texte libre", "valeur"):
        assert interdit not in txt
    assert not re.search(r"\d{2}/\d{2}/\d{4}", txt)
    vide = avis_ia.fixation({"sul_peak": float("nan"), "sul_max": True, "contact": "Foie"}, {}, None, "x", [])
    assert vide["sul_peak"] is None and vide["sul_max"] is None and vide["contact"] == [] and vide["classe"] is None and vide["proposition"] is None


def test_criteria_names_are_a_closed_list():
    assert set(re.findall(r'add\("([^"]+)"', inspect.getsource(relevance.score))) == set(avis_ia.CRITERES) | {"foyer abdominal net"}   # jamais envoyé : il trahirait le type de cancer


def test_sent_body_is_the_preview_and_the_opinion_changes_nothing(monkeypatch):
    def reponse(corps):  # un avis opposé à la proposition de l'appli quand elle tranche, plus un indice inconnu
        fx = json.loads(corps["messages"][0]["content"][0]["text"])["fixations"]
        return _reponse([{"i": x["i"], "proposition": {"suivre": "ecarter", "ecarter": "suivre"}.get(x["proposition"], "suivre"), "confiance": "moyenne",
                          "raisons": [{"critere": "intensité", "sens": "pour"}]} for x in fx] + [{"i": 99, "proposition": "suivre", "confiance": "forte", "raisons": []}])
    vus = _faux(monkeypatch, reponse)
    state, vol, key, new, srv, c = _pret(monkeypatch)
    try:
        st, a = c.get("/ia/apercu")
        assert st == 200 and vus == [] and store.ia_log() == []               # l'aperçu n'envoie rien
        assert (a["hote"], a["modele"], a["plafond"]) == ("api.anthropic.com", avis_ia.MODELE, avis_ia.MAX_FIX) and a["cle_presente"] is True
        assert a["fixations"] == len(a["charge"]["fixations"]) == len(new) <= avis_ia.MAX_FIX and a["listees"] == len(new)
        assert all(set(x) == CHAMPS for x in a["charge"]["fixations"]) and sorted(x["i"] for x in a["charge"]["fixations"]) == list(range(1, len(new) + 1))
        avant = json.dumps(a, ensure_ascii=False)
        for interdit in ("PH-0009", "refA", D2, key, CLE, "01/01/1950"):       # identité, dossier, date, pseudonyme, clé
            assert interdit not in avant
        assert not re.search(r"\d{2}/\d{2}/\d{4}", avant) and '"peak"' not in avant

        st, r = c.post("/ia/avis", {"jeton": a["jeton"]})
        assert st == 200 and len(vus) == 1
        req, delai = vus[0]
        assert (req.full_url, req.get_method(), delai) == ("https://api.anthropic.com/v1/messages", "POST", 30)
        en_tetes = {k.lower(): v for k, v in req.header_items()}
        assert en_tetes == {"content-type": "application/json", "x-api-key": CLE, "anthropic-version": "2026-10-21"}
        corps = json.loads(req.data)
        contenu = corps["messages"][0]["content"]
        assert corps["model"] == a["modele"] and corps["system"] == a["consigne"] and len(corps["messages"]) == 1
        assert corps["output_config"]["format"] == {"type": "json_schema", "schema": avis_ia.SCHEMA} and "tool_choice" not in corps and "thinking" not in corps
        assert json.loads(contenu[0]["text"]) == a["charge"]                  # les chiffres envoyés sont ceux de l'aperçu
        images = [b["source"] for b in contenu if b["type"] == "image"]
        assert [s["data"] for s in images] == [g[k] for g in a["vignettes"] for k in ("tep", "ct")] and len(images) == a["images"]
        assert all(s == {"type": "base64", "media_type": "image/png", "data": s["data"]} for s in images) and len(req.data) == a["octets"]
        assert CLE not in req.data.decode() and D2 not in req.data.decode()

        # réponse : par fixation connue seulement, vocabulaire fermé ; le nom de modèle renvoyé par l'API n'atteint pas la page
        assert r["modele"] == avis_ia.MODELE and r["note"] == "" and "modele-renvoye" not in json.dumps(r)
        assert sorted(tuple(x["peak"]) for x in r["avis"]) == sorted(tuple(n["peak"]) for n in new)
        interne = {tuple(n["peak"]): n["pertinence_proposition"] for n in new}
        for x in r["avis"]:
            assert set(x) == {"peak", "proposition", "confiance", "raisons", "desaccord"} and x["raisons"] == [{"critere": "intensité", "sens": "pour"}]
            assert x["desaccord"] is (interne[tuple(x["peak"])] in ("suivre", "ecarter"))
        ia = next(x for x in r["avis"] if tuple(x["peak"]) == NEUVE)

        # un aperçu ne sert qu'à un envoi ; journal : ce qui est parti, sans image ni clé
        st, r2 = c.post("/ia/avis", {"jeton": a["jeton"]})
        assert st == 409 and "périmé" in r2["error"] and len(vus) == 1
        j, = c.get("/ia/journal")[1]
        assert j == {"le": j["le"], "hote": "api.anthropic.com", "modele": avis_ia.MODELE, "fixations": a["fixations"], "images": a["images"],
                     "octets": a["octets"], "charge": a["charge"]} and re.fullmatch(r"\d{2}/\d{2}/\d{4}", j["le"])
        assert CLE not in (store.DIR / "ia_journal.json").read_text(encoding="utf-8") and "iVBOR" not in json.dumps(j)

        # ni classe, ni ordre, ni total : le suivi réappliqué rend les mêmes fixations, avec l'avis en plus
        f2 = followup._follow(state, vol, key, 2.5, 0.0)
        sans = lambda L: [{k: v for k, v in n.items() if k != "ia"} for n in L]
        assert sans(f2["new"]) == sans(new) and f2["new_total"] == len(new)
        assert next(n for n in f2["new"] if tuple(n["peak"]) == NEUVE)["ia"] == {k: ia[k] for k in ia if k != "peak"}

        # décision du lecteur : l'avis connu est rangé dans le journal des décisions, compté par le bilan, gardé par l'export
        assert _maj(state, "ignore", key, vox=list(NEUVE), verdict="ecarter")["ok"]
        d = store.load_map(key)["decisions"][-1]
        assert (d["decision"], d["ia"]) == ("ecarter", ia["proposition"]) and d["proposition"] == interne[NEUVE]
        b = c.get("/bilan")[1]
        assert b["ia_decision"][ia["proposition"]]["ecarter"] == 1 and sum(sum(v.values()) for v in b["ia_decision"].values()) == 1
        assert store.export_map(key)["decisions"][-1]["ia"] == ia["proposition"]
    finally:
        srv.shutdown()


def test_preview_is_capped_and_says_so(monkeypatch):
    state, vol, key, new, srv, c = _pret(monkeypatch, foie=True)
    try:
        monkeypatch.setattr(avis_ia, "MAX_FIX", 1)
        a = c.get("/ia/apercu")[1]
        assert (a["fixations"], a["listees"], a["plafond"]) == (1, len(new), 1) and len(new) > 1 and len(a["vignettes"]) == 1
        assert state.ia["pics"] == {1: new[0]["peak"]}                        # la plus pertinente d'abord
    finally:
        srv.shutdown()


# --- la clé ---

def test_key_is_never_returned_logged_exported_or_quoted(monkeypatch):
    def refus(corps):
        raise urllib.error.HTTPError(avis_ia.URL, 401, f"invalid x-api-key {CLE}", {}, io.BytesIO(json.dumps({"error": {"message": CLE}}).encode()))
    vus = _faux(monkeypatch, refus)
    state, vol, key, new, srv, c = _pret(monkeypatch, cle=False)
    try:
        a = c.get("/ia/apercu")[1]
        assert a["cle_presente"] is False
        st, r = c.post("/ia/avis", {"jeton": a["jeton"]})
        assert st == 409 and "Clé de l'API absente" in r["error"] and vus == []
        with pytest.raises(ValueError):
            store.set_ia_key(CLE + "\n")                        # saut de ligne final : refusé lui aussi
        assert c.post("/ia/cle", {"cle": CLE + "\n"})[0] == 400
        assert c.post("/ia/cle", {"cle": "avec espace\r\nInjecte: 1"})[0] == 400 and c.post("/ia/cle", {})[0] == 400
        assert c.post("/ia/cle", {"cle": CLE}) == (200, {"cle_presente": True})
        vues = [c.get("/settings")[1], c.get("/data")[1], c.get("/ia/journal")[1], store.config(), store.export_map(key)]
        assert vues[0] == {"calc_cache": True, "ia": True, "cle_presente": True}
        assert "ia.json" in [f["nom"] for f in vues[1]["fichiers"]]            # listée dans l'inventaire
        a = c.get("/ia/apercu")[1]
        st, r = c.post("/ia/avis", {"jeton": a["jeton"]})                      # l'API refuse en citant la clé : phrase de l'appli seulement
        assert st == 502 and "401" in r["error"] and len(vus) == 1 and vus[0][0].get_header("X-api-key") == CLE
        for vue in (*vues, a, r, c.get("/ia/journal")[1]):
            assert CLE not in json.dumps(vue, ensure_ascii=False)
        assert CLE not in "".join(p.read_text(encoding="utf-8") for p in store.DIR.rglob("*") if p.is_file() and p.name != "ia.json")
        assert len(c.get("/ia/journal")[1]) == 1                                # l'envoi tenté est au journal
        assert c.get("/data/delete?what=ia_cle&confirm=1")[1] == {"deleted": 1} and c.get("/settings")[1]["cle_presente"] is False
        assert c.get("/data/delete?what=ia_journal&confirm=1")[1] == {"deleted": 1} and c.get("/ia/journal")[1] == []
    finally:
        srv.shutdown()


def test_locked_data_refuses_every_route(monkeypatch):
    vus = _faux(monkeypatch, lambda corps: _reponse([]))
    state, vol, key, new, srv, c = _pret(monkeypatch)
    autre = Client(srv)
    try:
        assert c.post("/secu/enable", {"phrase": "verrou de test", "chiffre": False})[0] == 200
        for st, r in (autre.get("/ia/apercu"), autre.get("/ia/apercu?source=tableau&pics=1.2.3"), autre.get("/ia/journal"), autre.post("/ia/avis", {"jeton": "x"}), autre.post("/ia/cle", {"cle": CLE})):
            assert st == 423 and r["locked"] is True
        assert vus == [] and c.get("/ia/apercu")[0] == 200
    finally:
        srv.shutdown()


# --- ce qui revient ---

def test_invalid_output_becomes_indetermine():
    vide = {"proposition": "indetermine", "confiance": "faible", "raisons": []}
    bon = {"i": 1, "proposition": "ecarter", "confiance": "forte", "raisons": [{"critere": "localisation", "sens": "contre"}]}
    assert avis_ia.valider({"avis": [bon]}, [1, 2]) == {1: {k: bon[k] for k in ("proposition", "confiance", "raisons")}, 2: vide}
    for mauvais in ({**bon, "proposition": "malin à 90 %"}, {**bon, "confiance": "certaine"}, {**bon, "raisons": "texte libre du modèle"},
                    {**bon, "raisons": [{"critere": "mon intuition", "sens": "pour"}]}, {**bon, "raisons": [{"critere": "intensité", "sens": "peut-être"}]},
                    {**bon, "raisons": [{"critere": "intensité", "sens": "pour"}] * 50}, {k: bon[k] for k in ("i", "proposition")}):
        assert avis_ia.valider({"avis": [mauvais]}, [1]) == {1: vide}
    assert avis_ia.valider({"avis": [bon, bon]}, [1]) == {1: vide}              # deux avis pour un indice : aucun n'est retenu
    assert avis_ia.valider({"avis": [{**bon, "i": True}, {**bon, "i": 7}, "texte", None]}, [1]) == {1: vide}
    for sortie in (None, "du texte", [], {"avis": "non"}, {"autre": 1}, {"avis": 5}, {"avis": True}, {"avis": {"i": 1}}):
        assert avis_ia.valider(sortie, [1, 2]) == {1: vide, 2: vide}
    extra = avis_ia.valider({"avis": [{**bon, "commentaire": "texte libre", "raisons": [{"critere": "volume", "sens": "pour", "texte": "libre"}]}]}, [1])
    assert extra == {1: {"proposition": "ecarter", "confiance": "forte", "raisons": [{"critere": "volume", "sens": "pour"}]}}  # rien d'autre ne passe


@pytest.mark.parametrize("rep, note", [(lambda c: _reponse([], "refusal"), "refusé"), (lambda c: _reponse([], "max_tokens"), "tronquée"),
                                       (lambda c: _reponse([], "schema_enforcement_failed"), "hors format"),
                                       (lambda c: {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Voici mon avis : suivre."}]}, "illisible")])
def test_unusable_answer_gives_indetermine_and_no_model_text(monkeypatch, rep, note):
    _faux(monkeypatch, rep)
    state, vol, key, new, srv, c = _pret(monkeypatch)
    try:
        r = c.post("/ia/avis", {"jeton": c.get("/ia/apercu")[1]["jeton"]})[1]
        assert note in r["note"] and "Voici" not in json.dumps(r, ensure_ascii=False) and len(r["avis"]) == len(new)
        assert all((x["proposition"], x["confiance"], x["raisons"], x["desaccord"]) == ("indetermine", "faible", [], False) for x in r["avis"])
    finally:
        srv.shutdown()


@pytest.mark.parametrize("panne, code, mot", [(TimeoutError("timed out"), 504, "30 s"), (urllib.error.URLError(TimeoutError()), 504, "30 s"),
                                              (urllib.error.URLError("getaddrinfo failed C:/secret"), 502, "injoignable"), (ValueError("x"), 502, "illisible"),
                                              (http.client.IncompleteRead(b"C:/secret"), 502, "injoignable"), (http.client.BadStatusLine("C:/secret"), 502, "injoignable")])
def test_timeout_or_network_failure_is_a_json_error_without_retry(monkeypatch, panne, code, mot):
    def tombe(corps):
        raise panne
    vus = _faux(monkeypatch, tombe)
    state, vol, key, new, srv, c = _pret(monkeypatch)
    try:
        st, r = c.post("/ia/avis", {"jeton": c.get("/ia/apercu")[1]["jeton"]})
        assert st == code and mot in r["error"] and "secret" not in r["error"] and len(vus) == 1   # un seul essai
        assert "ia" not in state.follow and all("ia" not in n for n in state.follow["new"])
    finally:
        srv.shutdown()


def test_redirect_is_refused():
    assert avis_ia._SansRedirection().redirect_request(None, None, 302, "Found", {}, "https://ailleurs.example/") is None


def test_cancel_ignores_the_answer(monkeypatch):
    suite = threading.Event()

    def lent(corps):
        suite.wait(10)
        return _reponse([{"i": 1, "proposition": "suivre", "confiance": "forte", "raisons": []}])
    _faux(monkeypatch, lent)
    state, vol, key, new, srv, c = _pret(monkeypatch)
    out = {}
    try:
        jeton = c.get("/ia/apercu")[1]["jeton"]
        t = threading.Thread(target=lambda: out.update(r=Client(srv).post("/ia/avis", {"jeton": jeton})))
        t.start()
        assert _wait(lambda: state.ia_run) and c.get("/cancel?what=ia")[1] == {"cancelling": True}
        t.join(5)
        assert out["r"] == (200, {"cancelled": True}) and "ia" not in state.follow and state.ia_run is False
        assert c.get("/cancel?what=ia")[1] == {"cancelling": False}
    finally:
        suite.set()
        srv.shutdown()


def test_send_log_is_bounded():
    for k in range(205):
        store.ia_log({"n": k})
    j = store.ia_log()
    assert len(j) == 200 and (j[0], j[-1]) == ({"n": 5}, {"n": 204})


# --- vignettes ---

def test_thumbnail_for_the_model_has_no_text_no_cross_no_metadata(monkeypatch):
    rng = np.random.default_rng(0)
    suv, ct = (rng.random((40, 60, 60)) * 8).astype(np.float32), (rng.random((40, 60, 60)) * 400 - 160).astype(np.float32)
    image = lambda b: np.asarray(Image.open(io.BytesIO(b)).convert("RGB")).astype(int)
    crop = thumbs.thumb_crop(suv, None, (2.0, 2.0, 2.0), [20, 30, 30], 7.5, "01/07/2026")
    normale, nue = image(render.thumb_png(crop, "axial", 10.0)), image(render.thumb_png(crop, "axial", 10.0, seul="pet"))
    h, w = nue.shape[:2]
    hors = np.ones((h, w), bool)                                              # hors des bandes de texte (haut, bas) et de la croix
    hors[:45] = hors[-45:] = False
    hors[h // 2] = hors[:, w // 2] = False
    assert (normale[hors] == nue[hors]).all() and (normale[~hors] != nue[~hors]).any()

    def interdit(*a, **kw):
        raise AssertionError("croix ou texte dessiné sur une vignette envoyée")
    monkeypatch.setattr(render, "_cross", interdit)
    monkeypatch.setattr(render, "_corner_text", interdit)
    avec_ct = thumbs.thumb_crop(suv, ct, (2.0, 2.0, 2.0), [20, 30, 30], 7.5, "01/07/2026")
    png = render.thumb_png(avec_ct, "axial", 10.0, seul="ct")
    gris = image(png)
    assert (gris[..., 0] == gris[..., 1]).all() and (gris[..., 1] == gris[..., 2]).all() and gris.std() > 0   # CT seul : aucune couleur du TEP
    blocs, i = [], 8
    while i < len(png):
        n = int.from_bytes(png[i:i + 4], "big")
        blocs.append(png[i + 4:i + 8])
        i += 12 + n
    assert set(blocs) == {b"IHDR", b"IDAT", b"IEND"}                          # ni tEXt, ni date, ni profil


# --- page ---

def test_page_says_what_leaves_and_keeps_the_opinion_apart():
    assert "ux2dConfirm(IA_CONSENT" in PAGE and f"à {avis_ia.HOTE} (API Claude" in PAGE and f"pour {avis_ia.MAX_FIX} fixations au plus" in PAGE
    s = _segment("// --- Second avis par IA (avis_ia.py ; éteint par défaut", "let fixBusy")
    assert 'getJson("/ia/apercu" + src.q)' in s and s.index('getJson("/ia/apercu" + src.q)') < s.index("ux2dConfirm(") < s.index('post("/ia/avis", { jeton: a.jeton })')
    assert 'busy("ia", ' in s and ', null, "ia")' in s and "`IA : ${IA_PROP[a.proposition]}`" in s and '" désaccord"' in s
    assert "localStorage" not in s and "lsSet" not in s and "refUpdate" not in s and "decideFix" not in s   # ni gardé par le navigateur, ni une décision
    assert "...(n.ia ? iaBadge(n.ia) : [])" in PAGE and "`Proposé : ${PROPOSE[prop]}`" in PAGE
    assert 'post("/ia/cle", { cle: c.trim() })' in PAGE and "cle=" not in PAGE                    # la clé ne passe jamais par une URL


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
def test_preview_then_confirmed_send_runs_without_a_browser():
    """Le bouton montre l'aperçu sans rien envoyer ; l'envoi ne part qu'après la confirmation, avec le seul jeton de l'aperçu."""
    apercu = {"hote": avis_ia.HOTE, "modele": avis_ia.MODELE, "fixations": 1, "listees": 3, "plafond": avis_ia.MAX_FIX, "images": 2, "octets": 2048,
              "consigne": "consigne <fixe>", "charge": {"fixations": [{"i": 1, "sul_peak": 4.2, "organe": None, "contact": ["Foie"]}]},
              "vignettes": [{"i": 1, "tep": "AAAA", "ct": "BBBB"}], "jeton": "j1", "cle_presente": True}
    js = """
const go = {}, non = {};
const mk = (tag, txt, cls) => ({ tag, textContent: txt, className: cls, html: "", set innerHTML(v) { this.html = v; }, append() {}, after() {},
  replaceChildren() { this.html = ""; }, querySelectorAll: () => [go, non] });
const el = mk, fixBar = mk(), esc = s => String(s).replace(/</g, "&lt;"), pl = (n, w) => `${n} ${w}${n > 1 ? "s" : ""}`, ko = n => n + " o";
const aide = (c, h, t) => `[${t}] ${h}`, OFFLINE = "hors ligne", dit = [], vus = [], demandes = [];
let fres = { new: [{ peak: [1, 2, 3] }] };
const fsay = (t, err) => dit.push([t, !!err]), busy = (...a) => vus.push(["busy", ...a]), renderFollow = () => vus.push(["rendu"]);
const getJson = async u => { vus.push([u]); return %s; };
const post = async (u, o) => { vus.push([u, o]); return { avis: [{ peak: [1, 2, 3], proposition: "ecarter", confiance: "forte",
  raisons: [{ critere: "intensité", sens: "contre" }], desaccord: true }], note: "" }; };
const ux2dConfirm = async m => { demandes.push(m); return true; };
""" % json.dumps(apercu) + _segment("// --- Second avis par IA (avis_ia.py ; éteint par défaut", "let fixBusy") + """
(async () => {
  await iaBtn.onclick();
  const apercu = iaBox.html, avant = vus.slice();
  await go.onclick();
  console.log(JSON.stringify({ apercu, avant, vus, demandes, dit, ia: fres.new[0].ia, pastille: iaBadge(fres.new[0].ia).map(e => e.textContent || e) }));
})();
"""
    r = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    o = json.loads(r.stdout)
    assert o["avant"] == [["/ia/apercu"]]                                      # avant la confirmation : l'aperçu seulement
    assert avis_ia.HOTE in o["apercu"] and "sul_peak : 4.2" in o["apercu"] and 'contact : ["Foie"]' in o["apercu"] and "organe : —" in o["apercu"]
    assert o["apercu"].count("data:image/png;base64,") == 2 and "consigne &lt;fixe>" in o["apercu"] and "1 fixation sur 3" in o["apercu"]
    assert avis_ia.HOTE in o["demandes"][0] and ["/ia/avis", {"jeton": "j1"}] in o["vus"]
    assert [v for v in o["vus"] if v[0] == "busy"] == [["busy", "ia", "Second avis IA : attente de la réponse (30 s au plus)…", None, "ia"], ["busy", "ia", ""]]
    assert o["ia"]["proposition"] == "ecarter" and o["pastille"] == [" ", "IA : écarter", " désaccord"]
    assert "désaccord" in o["dit"][-1][0] and "pas une décision" in o["dit"][-1][0] and o["dit"][-1][1] is False


# --- tableau des fixations : là où l'on décide de suivre un point ---

def _tableau(monkeypatch, actif=True):
    """Séance ouverte sans carte ni suivi, tableau des fixations affiché (3 points : foie, L1, NEUVE) : (state, vol, serveur, client, lignes)."""
    state = State()
    vol = _ouvrir(state, D1)
    vol[0][FOIE], vol[0][NEUVE] = 9.0, 7.0
    monkeypatch.setenv("PETSCAN_IA_KEY", CLE)
    srv = _server(state)
    c = Client(srv)
    assert c.get(f"/settings?ia={int(actif)}")[1]["ia"] is actif
    st, les = c.get("/lesions?thr=2.5")
    assert st == 200 and sorted(tuple(l["peak"]) for l in les) == sorted([FOIE, tuple(L1), NEUVE]) and all("ia" not in l for l in les)
    return state, vol, srv, c, les


_pics = lambda *pics: "/ia/apercu?source=tableau&pics=" + ",".join(".".join(map(str, p)) for p in pics)
_oppose = lambda corps: _reponse([{"i": x["i"], "proposition": {"suivre": "ecarter", "ecarter": "suivre"}.get(x["proposition"], "suivre"), "confiance": "forte",
                                   "raisons": [{"critere": "localisation", "sens": "contre"}]} for x in json.loads(corps["messages"][0]["content"][0]["text"])["fixations"]])


def test_table_preview_takes_identifiers_only(monkeypatch):
    """La page ne désigne que des pics : la charge utile est celle des lignes du tableau du serveur, rien d'autre n'est lu."""
    vus = _faux(monkeypatch, _oppose)
    state, vol, srv, c, les = _tableau(monkeypatch, actif=False)
    try:
        st, r = c.get(_pics(NEUVE))
        assert st == 409 and "désactivé" in r["error"] and state.ia is None and vus == []        # option éteinte : rien
        assert c.get("/settings?ia=1")[1]["ia"] is True
        # pic inconnu, mal formé, en double ; caractéristiques glissées dans l'adresse : ignorés
        st, a = c.get(_pics(NEUVE, (1, 2, 3), FOIE, NEUVE) + ",abc,5.5,-1.2.3&sul_peak=99.9&proposition=ecarter&classe=faible&organe=Dupont&name=Dupont")
        assert st == 200 and (a["fixations"], a["listees"], a["plafond"]) == (2, 2, avis_ia.MAX_FIX) and vus == []
        assert sorted(state.ia["pics"].values()) == sorted([list(NEUVE), list(FOIE)])
        ctx = followup._ctx(state, vol)[0]
        par = {tuple(l["peak"]): l for l in state.les_last[2]}
        for x in a["charge"]["fixations"]:
            l = par[tuple(state.ia["pics"][x["i"]])]
            e = relevance.entree(l, ctx(l))
            sc = relevance.score(**e)
            assert x == {"i": x["i"], **avis_ia.fixation(e["lesion"], e["ctx"], sc["classe"], sc["proposition"], sc["criteres"])} and set(x) == CHAMPS
            assert (x["classe"], x["proposition"]) == (relevance.CLASSES[l["pertinence_classe"]], l["pertinence_proposition"])   # ce que la ligne affiche
        txt = json.dumps(a, ensure_ascii=False)
        assert "Dupont" not in txt and "99.9" not in txt and '"peak"' not in txt and "PH-0009" not in txt and not re.search(r"\d{2}/\d{2}/\d{4}", txt)
        st, r = c.get(_pics((1, 2, 3)) + "&sul_peak=5")
        assert st == 409 and "Aucun point" in r["error"]

        monkeypatch.setattr(avis_ia, "MAX_FIX", 1)                                            # plafond : les premiers demandés, dans l'ordre de la page
        a = c.get(_pics(FOIE, NEUVE, L1))[1]
        assert (a["fixations"], a["listees"], a["plafond"]) == (1, 3, 1) and state.ia["pics"] == {1: list(FOIE)}
        monkeypatch.setattr(avis_ia, "MAX_FIX", 8)

        key = _carte(state)                                                                   # L1 devient une lésion suivie : plus jamais envoyée
        a = c.get(_pics(L1, NEUVE))[1]
        assert a["fixations"] == 1 and state.ia["pics"] == {1: list(NEUVE)}
        st, r = c.get(_pics(L1))
        assert st == 409 and "Aucun point" in r["error"] and vus == [] and store.ia_log() == []
        assert key and "ia" not in store.load_map(key)["decisions"][-1]
    finally:
        srv.shutdown()


def test_table_opinion_stays_on_its_row_and_is_noted_with_the_decision(monkeypatch):
    vus = _faux(monkeypatch, _oppose)
    state, vol, srv, c, les = _tableau(monkeypatch)
    try:
        a = c.get(_pics(NEUVE, FOIE))[1]
        st, r = c.post("/ia/avis", {"jeton": a["jeton"]})
        assert st == 200 and len(vus) == 1 and json.loads(json.loads(vus[0][0].data)["messages"][0]["content"][0]["text"]) == a["charge"]
        assert sorted(tuple(x["peak"]) for x in r["avis"]) == sorted([NEUVE, FOIE]) and len(store.ia_log()) == 1
        assert c.post("/ia/avis", {"jeton": a["jeton"]})[0] == 409 and len(vus) == 1          # un aperçu, un envoi

        # /lesions : mêmes lignes, même ordre, mêmes classes et totaux ; l'avis en plus, sur ses lignes seulement
        apres = c.get("/lesions?thr=2.5")[1]
        assert [{k: v for k, v in l.items() if k != "ia"} for l in apres] == les
        ia = {tuple(l["peak"]): l["ia"] for l in apres if "ia" in l}
        assert set(ia) == {NEUVE, FOIE} and all("ia" not in l for l in state.les_last[2])     # le tableau du PDF ne le porte pas
        assert ia[NEUVE] == {"proposition": "ecarter", "confiance": "forte", "raisons": [{"critere": "localisation", "sens": "contre"}], "desaccord": True}
        assert (ia[FOIE]["proposition"], ia[FOIE]["desaccord"]) == ("suivre", False)          # appli « à revoir » : pas un désaccord

        # « Suivre » sur une ligne (sans carte : /ref/define ; puis op add) et ✓ décoché (op ignore) : proposition affichée et avis au journal
        key = followup._ref_post(state, "/ref/define", {"lesions": [{"vox": list(L1)}, {"vox": list(NEUVE)}]}, state.vol)["key"]
        d1, d2 = store.load_map(key)["decisions"]
        assert "ia" not in d1 and (d2["decision"], d2["proposition"], d2["ia"], d2["vox"]) == ("suivre", "suivre", "ecarter", list(NEUVE))
        assert _maj(state, "ignore", key, vox=list(FOIE))["ok"]
        d = store.load_map(key)["decisions"][-1]
        assert (d["decision"], d["proposition"], d["ia"], d["source"]) == ("ecarter", "revoir", "suivre", "lecteur")
        assert _maj(state, "unignore", key, vox=list(FOIE))["ok"] and _maj(state, "add", key, vox=list(FOIE))["ok"]
        d = store.load_map(key)["decisions"][-1]
        assert (d["decision"], d["ia"]) == ("suivre", "suivre")
        b = c.get("/bilan")[1]["ia_decision"]
        assert (b["ecarter"]["suivre"], b["suivre"]["suivre"]) == (1, 1) and sum(sum(v.values()) for v in b.values()) == 2

        assert c.get(_pics(NEUVE))[0] == c.get(_pics(FOIE))[0] == 409 and len(vus) == 1         # suivies maintenant : plus jamais envoyées
        # autre seuil : autre tableau, les avis ne le suivent pas
        assert all("ia" not in l for l in c.get("/lesions?thr=3")[1]) and all("ia" not in l for l in c.get("/lesions?thr=2.5")[1])
    finally:
        srv.shutdown()


def test_lesions_route_returns_its_own_list(monkeypatch):
    """/lesions rend la liste de SA requête (jamais `les_last` relu, qu'une requête simultanée a pu remplacer) ; les colonnes de la
    séance B partent à la page sans être écrites dans `les_last`."""
    state, vol, srv, c, les = _tableau(monkeypatch)
    try:
        miennes = [dict(l) for l in les[:1]]
        state.les_last = (vol[0], 3.0, les)                                # une autre requête (seuil 3) est passée entre-temps
        assert followup._ia_lignes(state, state.organs, vol[0], 2.5, miennes) == miennes
        state.cmp = {"suv": vol[0]}
        avec_b = c.get("/lesions?thr=2.5")[1]
        assert all(l["suv_b"] == l["suv_max"] and l["delta_pct"] == 0 for l in avec_b)
        assert all("suv_b" not in l and "delta_pct" not in l for l in state.les_last[2])
    finally:
        srv.shutdown()


def test_table_preview_is_stale_after_another_threshold(monkeypatch):
    vus = _faux(monkeypatch, _oppose)
    state, vol, srv, c, les = _tableau(monkeypatch)
    try:
        a = c.get(_pics(NEUVE))[1]
        assert c.get("/lesions?thr=3")[0] == 200
        st, r = c.post("/ia/avis", {"jeton": a["jeton"]})
        assert st == 409 and "périmé" in r["error"] and vus == [] and store.ia_log() == [] and state.ia_tab["avis"] == {}
    finally:
        srv.shutdown()


def test_page_table_shows_proposal_and_asks_by_identifier():
    assert f"const IA_MAX = {avis_ia.MAX_FIX};" in PAGE and '<button type="button" id="iatbl" hidden>' in PAGE
    assert '(l.inref ? "" : `<span class="prop">Proposé : ${PROPOSE[l.pertinence_proposition]}</span>' in PAGE and "iaBadge(l.ia)" in PAGE and '$("iatbl").hidden = !iaOn || !nia;' in PAGE
    s = _segment("const IA_MAX = ", '$("iatbl").onclick')
    assert '"?source=tableau&pics=" + L.map(l => l.peak.join(".")).join(",")' in s and "iaDemande({" in s
    for interdit in ("refUpdate", "addRef", "toggleValid", "lsSet", "localStorage", "post(", "sul_", "pertinence"):   # ni décision, ni caractéristique envoyée
        assert interdit not in s, interdit


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
def test_table_request_is_the_shown_untracked_rows_capped():
    js = """
const $ = () => ({}), toast = () => {}, renderLesions = () => {}, lesionList = [], vus = [];
const iaDemande = src => { vus.push([src.q, src.sur(), src.ordre]); };
let lesRows = Array.from({ length: 12 }, (_, i) => ({ n: i + 1, peak: [i, 2, 3], inref: i === 1 ? 1 : 0, sul_peak: 9, pertinence_classe: "haute" }));
""" + _segment("const IA_MAX = ", '$("iatbl").onclick') + """
iaTable(); iaTable(lesRows[4]); lesRows = [lesRows[1]]; iaTable();
console.log(JSON.stringify(vus));
"""
    r = subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    tous, un = json.loads(r.stdout)                                            # rien pour un tableau où tout est déjà suivi
    assert tous == ["?source=tableau&pics=0.2.3,2.2.3,3.2.3,4.2.3,5.2.3,6.2.3,7.2.3,8.2.3", " sur 11 affichées non suivies", "dans l'ordre du tableau"]
    assert un[:2] == ["?source=tableau&pics=4.2.3", " : le point n° 5 seul"]
