"""Bilan des décisions (B3) : comptes bruts rejoués depuis le journal des cartes, route /bilan sous verrou, ligne de la page."""
import json
import shutil
import subprocess

import pytest

import relevance
import store
from page import PAGE
from test_privacy import Client
from test_revue_front import _segment
from test_validation import NEUVE, _maj, _suivie
from test_viewer import _server
from viewer import State

FOIE = {"mean": 2.0, "sd": 0.2}
D1, D2 = "01/04/2026", "01/07/2026"


def _entree(classe):
    """Entrées de `score` qui donnent cette classe (mesurable ; sous le sang ; excrétion possible)."""
    lesion = {"suv_max": 8.0, "sul_max": 8.0, "sul_peak": 6.0, "mtv_ml": 5.0, "organe": "dans Foie"}
    ctx = {"foie": FOIE, "sang": {"mean": 1.5, "sd": 0.2}}
    if classe == "faible":
        lesion.update(sul_max=1.0, sul_peak=0.8)
    if classe == "moyenne":
        ctx["excretion"] = True
    assert relevance.score(lesion, ctx)["classe"] == classe
    return {"lesion": lesion, "ctx": ctx}


def _d(date, vox, decision, classe, proposition=None, **plus):
    return {"date": date, "vox": vox, "decision": decision, "source": "lecteur", "classe": classe, "entree": _entree(classe),
            "regles": relevance.VERSION, **({"proposition": proposition} if proposition else {}), **plus}


def _journaux():
    a = {"spacing": [2.0, 2.0, 2.0], "seances_revues": [D1], "decisions": [
        _d(D1, [10, 10, 10], "suivre", "haute", "suivre"),
        _d(D1, [30, 10, 10], "revoir", "moyenne", "revoir"),
        _d(D1, [30, 10, 12], "ecarter", "moyenne", "revoir"),               # à 4 mm : remplace « à revoir »
        _d(D1, [50, 10, 10], "ecarter", "faible", "ecarter"),
        _d(D1, [50, 10, 10], "annuler", "faible", "ecarter"),               # annulée : plus comptée
        _d(D2, [30, 10, 12], "ecarter", "haute", "suivre"),                 # autre date : une autre décision
        _d(D2, [70, 10, 10], "suivre", "faible")]}                          # journal d'avant le champ « proposition »
    b = {"spacing": [2.0, 2.0, 2.0], "decisions": [_d(D1, [10, 10, 10], "revoir", "haute", "suivre"), {"date": D1, "decision": "suivre"}]}
    return [("aaaa", a), ("bbbb", b), ("cccc", {"decisions": []})]


def test_bilan_counts_the_last_decision_of_each_fixation():
    r = relevance.bilan(_journaux())
    assert (r["decisions"], r["patients"], r["seances"], r["seances_revues"], r["illisibles"]) == (5, 2, 3, 1, 1)
    assert r["classe_decision"] == {"haute": {"suivre": 1, "ecarter": 1, "revoir": 1}, "moyenne": {"suivre": 0, "ecarter": 1, "revoir": 0},
                                    "faible": {"suivre": 1, "ecarter": 0, "revoir": 0}}
    assert r["proposition_decision"] == {"suivre": {"suivre": 1, "ecarter": 1, "revoir": 1}, "ecarter": {"suivre": 0, "ecarter": 0, "revoir": 0},
                                         "revoir": {"suivre": 0, "ecarter": 1, "revoir": 0}, "inconnue": {"suivre": 1, "ecarter": 0, "revoir": 0}}
    assert r["retenues_faibles"] == [{"patient": "aaaa", "date": D2, "decision": "suivre", "classe": "faible", "motifs": ["intensité"]}]
    assert r["hautes_ecartees"] == [{"patient": "aaaa", "date": D2, "decision": "ecarter", "classe": "haute", "motifs": []}]
    assert r["changements"] == []
    assert "%" not in json.dumps(r, ensure_ascii=False) and not any(isinstance(v, float) for v in r.values())   # des comptes, jamais un taux


def test_bilan_lists_the_decisions_whose_class_changes_with_the_rules():
    vieux = {**_d(D1, [10, 10, 10], "suivre", "haute"), "regles": 0, "classe": "moyenne"}   # classée autrement par d'anciennes règles
    meme = {**_d(D1, [40, 10, 10], "ecarter", "faible"), "regles": 0}                        # autre version, même classe
    libre = {**_d(D1, [60, 10, 10], "ecarter", "haute"), "regles": 0, "classe": "Jean Exemple", "date": "Jean Exemple long"}
    r = relevance.bilan([("aaaa", {"decisions": [vieux, meme, libre]})])
    assert r["changements"] == [
        {"patient": "aaaa", "date": D1, "decision": "suivre", "classe": "haute", "motifs": [], "avant": "moyenne", "regles": 0},
        {"patient": "aaaa", "date": "?", "decision": "ecarter", "classe": "haute", "motifs": [], "avant": None, "regles": 0}]
    assert "Jean" not in json.dumps(r, ensure_ascii=False)
    assert relevance.bilan([("aaaa", {"decisions": [vieux]})], regles=0)["changements"] == []    # même version : rien à signaler


def test_bilan_route_reads_every_card_and_is_locked():
    state = State()
    vol, key, new = _suivie(state)
    n = next(n for n in new if tuple(n["peak"]) == NEUVE)
    assert _maj(state, "ignore", key, vox=n["peak"])["ok"]
    srv = _server(state)
    c, autre = Client(srv), Client(srv)
    try:
        st, r = c.get("/bilan")
        assert st == 200 and (r["decisions"], r["patients"], r["seances"]) == (2, 1, 2) and r["regles"] == relevance.VERSION
        assert sum(v["ecarter"] for v in r["classe_decision"].values()) == 1 and key not in json.dumps(r)   # 8 caractères du pseudonyme au plus
        assert "/bilan" in srv.RequestHandlerClass.routes and c.post("/secu/enable", {"phrase": "verrou de test", "chiffre": False})[0] == 200
        st, r = autre.get("/bilan")
        assert st == 423 and r["locked"] is True
        assert c.get("/bilan")[0] == 200
    finally:
        srv.shutdown()


def test_page_shows_the_bilan_as_counts_behind_help():
    s = _segment("// --- Bilan des décisions", "// --- Revue des nouvelles fixations")
    assert 'aide("bilan"' in s and 'getJson("/bilan")' in s and "%" not in s and "toFixed" not in s
    assert "loadBilan()" in _segment("function renderFollow()", "const cols = ")


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
def test_bilan_line_runs_without_a_browser():
    js = """
const boite = { html: "", before() {}, replaceChildren() { this.html = ""; }, set innerHTML(v) { this.html = v; } };
const el = () => boite, $ = () => boite, esc = String, pl = (n, w) => `${n} ${w}${n > 1 ? "s" : ""}`, aide = (c, h, t) => `[${c}|${t}] ${h}`;
const REL = { haute: "à examiner", moyenne: "ambiguë", faible: "fond ou physio" }, PROPOSE = { suivre: "suivre", ecarter: "écarter", revoir: "à revoir" };
let reponse = %s;
const getJson = async () => reponse;
""" % json.dumps(relevance.bilan(_journaux())) + _segment("// --- Bilan des décisions", "// --- Revue des nouvelles fixations") + """
(async () => {
  await loadBilan(); const plein = boite.html;
  reponse = { error: "verrou", locked: true }; await loadBilan();
  console.log(JSON.stringify({ plein, vide: boite.html }));
})();
"""
    out = json.loads(subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", check=True).stdout)
    assert out["vide"] == "" and "%" not in out["plein"] and "undefined" not in out["plein"]
    assert "5 décisions sur 2 patients et 3 séances (1 revue) : 1 suivie classée « fond ou physio », 1 « à examiner » écartée." in out["plein"]
    assert "[bilan|Détail du bilan]" in out["plein"] and "à examiner : 1 / 1 / 1 ; ambiguë : 0 / 1 / 0 ; fond ou physio : 1 / 0 / 0" in out["plein"]
    assert "inconnue : 1 / 0 / 0" in out["plein"] and "patient aaaa, 01/07/2026 (intensité)" in out["plein"] and "1 entrée du journal illisible, non comptée." in out["plein"]
