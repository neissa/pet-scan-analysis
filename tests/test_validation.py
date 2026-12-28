"""Validation des fixations : contexte commun de /lesions et de /follow, décisions du lecteur dans la carte, export."""
import json
import shutil
import subprocess
import threading
import time

import numpy as np
import pytest

import followup
import relevance
import store
from page import PAGE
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
    v = store.load_map(key)["dates"][D2]["values"]
    assert set(v) == {"L1", "L3"} and v["L3"]["peak"] == list(NEUVE) and v["L3"]["suv_max"] == vol[0][NEUVE]   # mesurée à son point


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


# --- B1 : décisions du lecteur ---

def _rejoue(d):
    s = relevance.score(**d["entree"])
    return s["classe"] == d["classe"] and d["regles"] == relevance.VERSION and d["algo"] == followup.calc_cache.ALGO_VERSION


def _suivie(state, **kw):
    """Séance D2 ouverte, suivi appliqué : (vol, clé, nouvelles fixations)."""
    _ouvrir(state, D1, **kw)
    key = _carte(state)
    vol = _ouvrir(state, D2, **kw)
    vol[0][NEUVE] = 7.0
    return vol, key, followup._follow(state, vol, key, 2.5, 0.0)["new"]


def test_decision_is_judged_by_the_server_and_replaced_nearby():
    state = State()
    vol, key, new = _suivie(state)
    n = next(n for n in new if tuple(n["peak"]) == NEUVE)
    assert _maj(state, "ignore", key, vox=n["peak"], verdict="revoir", classe="faible", motifs=["Jean Exemple"], entree={"x": 1})["ok"]
    x, = store.load_map(key)["ignores"]
    assert x == {"date": D2, "vox": n["peak"], "verdict": "revoir", "ref_vox": n["peak"], "classe": n["pertinence_classe"],
                 "motifs": [c["nom"] for c in n["pertinence_detail"] if c["effet"]]}
    garde = followup._follow(state, vol, key, 2.5, 0.0)
    assert [m.get("decision") for m in garde["new"] if m["peak"] == n["peak"]] == ["revoir"] and garde["new_total"] == len(new)   # toujours affichée
    assert _maj(state, "ignore", key, vox=[n["peak"][0] + 2, *n["peak"][1:]])["ok"]          # à 4 mm : la décision change, sans doublon
    assert [x["verdict"] for x in store.load_map(key)["ignores"]] == ["ecarter"]
    apres = followup._follow(state, vol, key, 2.5, 0.0)
    assert n["peak"] not in [m["peak"] for m in apres["new"]] and apres["new_total"] == len(new) - 1
    assert _maj(state, "unignore", key, vox=n["peak"])["ok"] and store.load_map(key)["ignores"] == []
    assert n["peak"] in [m["peak"] for m in followup._follow(state, vol, key, 2.5, 0.0)["new"]]
    js = store.load_map(key)["decisions"]                                                    # journal : rien n'y est effacé
    assert [d["decision"] for d in js] == ["suivre", "revoir", "ecarter", "annuler"] and all(map(_rejoue, js))


def test_old_ignore_without_verdict_still_hides_the_fixation():
    state = State()
    vol, key, new = _suivie(state)
    m = store.load_map(key)
    m["ignores"] = [{"date": D2, "vox": list(NEUVE)}]
    store.save_map(key, m)
    assert list(NEUVE) not in [n["peak"] for n in followup._follow(state, vol, key, 2.5, 0.0)["new"]]


def test_add_keeps_the_proposition_and_measures_without_a_new_follow():
    state = State()
    vol, key, new = _suivie(state)
    n = next(n for n in new if tuple(n["peak"]) == NEUVE)
    _maj(state, "ignore", key, vox=n["peak"])
    r = _maj(state, "add", key, vox=n["peak"], accepte=True, propose={"classe": "faible"})
    m = store.load_map(key)
    l = m["lesions"][-1]
    assert r["id"] == l["id"] == "L2" and m["ignores"] == []                                  # suivie : plus « écartée »
    assert l["propose"] == {"classe": n["pertinence_classe"], "motifs": [c["nom"] for c in n["pertinence_detail"] if c["effet"]]}
    assert l["status"] == "valide"
    assert followup._ref_post(state, "/ref/record", {"key": key}, vol) == {"ok": True}
    v = store.load_map(key)["dates"][D2]["values"]["L2"]
    assert followup._follow(state, vol, key, 2.5, 0.0)["rows"]["L2"] == v and v["peak"] == n["peak"]


def test_source_tells_an_accepted_proposition_from_a_choice_of_the_reader():
    state = State()
    vol, key, new = _suivie(state)
    n = next(n for n in new if tuple(n["peak"]) == NEUVE)
    autre = "revoir" if n["pertinence_proposition"] == "ecarter" else "ecarter"
    for verdict, accepte in ((autre, True), ("revoir", False)):                               # « accepté » ne vaut que pour la proposition du serveur
        _maj(state, "ignore", key, vox=n["peak"], verdict=verdict, accepte=accepte)
    if n["pertinence_proposition"] == "suivre":
        _maj(state, "add", key, vox=n["peak"], accepte=True)
    else:
        _maj(state, "ignore", key, vox=n["peak"], verdict=n["pertinence_proposition"], accepte=True)
    js = store.load_map(key)["decisions"][1:]
    assert [d["source"] for d in js] == ["lecteur", "lecteur", "proposition"]
    assert [d["proposition"] for d in js] == [n["pertinence_proposition"]] * 3                 # ce que l'appli proposait, quelle que soit la décision


def test_invalid_decisions_are_refused():
    state = State()
    vol, key, _ = _suivie(state)
    avant = store.load_map(key)
    with pytest.raises(ValueError):
        _maj(state, "ignore", key, id="L1", vox=list(NEUVE), verdict="Jean Exemple")
    assert "hors de l'image" in _maj(state, "ignore", key, vox=[500, 0, 0])["error"] and "hors" in _maj(state, "add", key, vox=[500, 0, 0])["error"]
    assert store.load_map(key) == avant


def test_exported_decisions_hold_no_free_text():
    """Tout texte exporté vient d'un vocabulaire fermé ou est une date ; une carte importée piégée n'en laisse sortir aucun."""
    state = State()
    vol, key, new = _suivie(state)
    for n in new:
        _maj(state, "ignore", key, vox=n["peak"])
    _maj(state, "name", key, id="L1", value="Jean Exemple")
    out = store.export_map(key)
    assert "Jean" not in str(out) and [d["decision"] for d in out["decisions"]] == ["suivre"] + ["ecarter"] * len(new)
    assert out["decisions"] == store.load_map(key)["decisions"] and out["ignores"] == store.load_map(key)["ignores"]   # tout est exportable
    piege = {k: "Jean Exemple" for k in ("verdict", "classe", "decision", "source", "date", "le", "exclu", "physio", "proposition", "nom")}
    assert store._pseudo({"decisions": [piege], "ignores": [{**piege, "motifs": ["Jean Exemple"]}]}) == {"decisions": [{}], "ignores": [{"motifs": []}]}
    propositions = {"decisions": [{"proposition": p} for p in ("suivre", "ecarter", "revoir")]}
    assert store._pseudo(propositions) == propositions


# --- B2 : mémoire entre séances ---

def _voir(state, key, date, d, folder, ct_ref, **kw):
    """Séance ouverte puis suivie, CT de référence déjà en mémoire : {pic: nouvelle fixation}."""
    vol = _ouvrir(state, date, d, folder, **kw)
    state._refct = ("refA", ct_ref)
    return {tuple(n["peak"]): n for n in followup._follow(state, vol, key, 2.5, 0.0)["new"]}


def _a(vus, d):
    """La fixation NEUVE d'une séance décalée de d (la mesure se place dans son plateau, à ≤ 4 mm)."""
    return next(n for p, n in vus.items() if max(abs(a - b - c) for a, b, c in zip(p, NEUVE, d)) <= 2)


def test_fixation_dismissed_on_another_date_is_shown_and_proposed_so():
    d2, d3 = (3, -4, 5), (-2, 3, 1)
    state = State()
    ct_ref = _ouvrir(state, D1)[2]
    key = _carte(state)
    n2 = _a(_voir(state, key, D2, d2, "s2", ct_ref), d2)
    assert not any(c["nom"] == "déjà écartée" for c in n2["pertinence_detail"])
    assert _maj(state, "ignore", key, vox=n2["peak"])["ok"]
    x, = store.load_map(key)["ignores"]
    assert max(abs(a - b) for a, b in zip(x["ref_vox"], NEUVE)) <= 3
    vus = _voir(state, key, D3, d3, "s3", ct_ref)
    n3 = _a(vus, d3)                                                                          # toujours affichée, à confirmer
    l3 = next(l for l in followup._lesions(state, state.vol, 2.5) if l["peak"] == n3["detection"])
    assert {"nom": "déjà écartée", "valeur": f"le {D2}", "effet": ""} in n3["pertinence_detail"] and "decision" not in n3
    assert n3["pertinence_proposition"] == "ecarter" and n3["pertinence_classe"] == l3["pertinence_classe"] != "faible"
    assert not any(c["nom"] == "déjà écartée" for c in l3["pertinence_detail"])               # le tableau garde sa propre liste
    assert _maj(state, "ignore", key, vox=n3["peak"], accepte=True)["ok"]
    m = store.load_map(key)
    d = m["decisions"][-1]
    assert d["source"] == "proposition" and _rejoue(d) and [x["date"] for x in m["ignores"]] == [D2, D3]
    assert d["proposition"] == "ecarter" != relevance.score(**d["entree"])["proposition"]     # proposition affichée : « déjà écartée » comprise
    assert _maj(state, "ignore", key, vox=n3["peak"])["ok"]                                   # « Écarter » au lieu d'« Accepter » : même proposition au journal
    d = store.load_map(key)["decisions"][-1]
    assert (d["source"], d["proposition"]) == ("lecteur", "ecarter")


def test_kept_for_review_elsewhere_is_not_a_dismissal():
    state = State()
    ct_ref = _ouvrir(state, D1)[2]
    key = _carte(state)
    _maj(state, "ignore", key, vox=list(NEUVE), verdict="revoir")
    assert _a(_voir(state, key, D2, (0, 0, 0), "s2", ct_ref), (0, 0, 0))["pertinence_proposition"] != "ecarter"
    _ouvrir(state, D1)
    _maj(state, "ignore", key, vox=list(NEUVE))                                                # à la référence : son propre voxel
    assert _a(_voir(state, key, D2, (0, 0, 0), "s2", ct_ref), (0, 0, 0))["pertinence_proposition"] == "ecarter"


def test_presence_on_the_other_dates_is_information_only():
    d = (3, -4, 5)
    state = State()
    ct_ref = _ouvrir(state, D1)[2]
    key = _carte(state)
    seul = _a(_voir(state, key, D2, d, "s2", ct_ref), d)
    assert not any(c["nom"] == "persistance" for c in seul["pertinence_detail"])               # pas de liste de séances : rien
    for folder, date, dd, neuve in (("refA", D1, (0, 0, 0), None), ("s2", D2, d, NEUVE), ("s3", D3, (0, 0, 0), NEUVE)):
        suv, ct, _ = _seance(dd, neuve=neuve)
        state.series.add(folder, pre=(suv, SP, ct, _pat(date)))
    _idle(state.series)
    n = _a(_voir(state, key, D2, d, "s2", ct_ref), d)
    assert n["pertinence_detail"] == seul["pertinence_detail"] + [{"nom": "persistance", "valeur": "présente à 2 dates sur 3", "effet": ""}]
    assert all(n[k] == seul[k] for k in ("pertinence", "pertinence_classe", "pertinence_proposition"))
    state.series.reset()


# --- page ---

def _segment(debut, fin):
    i = PAGE.index(debut)
    return PAGE[i:PAGE.index(fin, i)]


def test_imported_card_is_escaped_and_other_patient_forgotten():
    assert 'data-op="${esc(op)}"' in PAGE and 'data-op="${op}"' not in PAGE                    # identifiant de lésion venu d'un travail importé
    assert "${+p[0] + 1}" in PAGE and "${p[0] + 1}" not in PAGE
    s = _segment("let fkey = null", "\n// --- Courbes")
    assert s.count("fkey = ") == 2 and "refSeen = {}; fkey = k" in s                          # déclaration et setKey seulement


def test_follow_waits_for_the_organs_of_the_new_session():
    for debut, fin in (("async function applyAll()", "\nasync function addLesion"), ("await srsShowA(n.id)", "\nasync function rerunRef")):
        s = _segment(debut, fin)
        assert s.index("await waitOrgans()") < s.index("await applyFollow(false)")


def test_review_has_no_bulk_accept_nor_score():
    s = _segment("$(\"fnew\").replaceChildren(...", "// Menu « burger »")
    assert "Accepter la proposition" in s and "ni une probabilité ni un avis médical" in s and '"revue-fix"' in s
    assert "tout accepter" not in s.lower() and " %" not in s


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
def test_review_goes_to_the_next_undecided_fixation():
    """Le bloc de revue exécuté sans navigateur : décision, compteur, fixation suivante, double clic, autre séance ouverte entre-temps."""
    js = """
const appels = [], vus = [], dit = [], llmPage = () => false;
const noeud = () => ({ hidden: false, firstChild: {}, children: [], before() {}, after() {}, append() {}, replaceChildren() {}, contains: () => false });
const boite = noeud(), $ = () => boite, el = noeud, aide = () => "", document = { activeElement: null };
const n2 = String, pl = (n, w) => `${n} ${w}${n > 1 ? "s" : ""}`, loadData = () => {}, renderFollow = () => renderFixBar(), renderRefs = () => {}, valMap = () => ({}), valSave = () => {}, showMap = async () => renderFixBar();
const fsay = t => dit.push(t), announce = t => dit.push(t), navTo = (nom, i) => vus.push(fres.new[i].suv_max);
let fmap = {}, fres = { new: [9, 8, 7, 6].map(v => ({ suv_max: v, peak: [v, 0, 0] })), new_total: 47, rows: {} }, reponse = {}, horloge = 0;
const performance = { now: () => horloge += 1000 };
const refUpdate = async (op, f) => { appels.push([op, f.vox[0], f.verdict ?? null, !!f.accepte]); return reponse; };
""" + _segment("const PROPOSE = ", "// Menu « burger »") + """
(async () => {
  const [a, b, c, d] = fres.new, compte = () => fixBar.firstChild.textContent;
  renderFixBar(); const avant = compte();
  await decideFix(a, "revoir", true);                       // reste dans la liste, passe à b
  await Promise.all([decideFix(b, "ecarter", true), decideFix(c, "ecarter")]);   // le second clic est ignoré
  reponse = { id: "L2", measure: { suv_max: 6 } };
  await decideFix(d, "suivre");                             // dernière : revient à c
  const rangs = fres.new.map(n => [n.suv_max, n.decision ?? null]), apres = compte();
  reponse = { error: "refus" }; await decideFix(c, "ecarter");
  const refus = fres.new.length;
  reponse = {}; const avantAutre = vus.length, p = decideFix(c, "ecarter"); fres = { new: [], new_total: 0, rows: {} }; await p;
  console.log(JSON.stringify({ avant, apres, appels, vus, rangs, refus, bouge: vus.length - avantAutre, mesure: true }));
})();
"""
    out = json.loads(subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", check=True).stdout)
    assert out["avant"].startswith("4 restantes · 4 sur 47 nouvelles") and out["apres"].startswith("1 restante · 2 sur 45 nouvelles")
    assert out["appels"][:3] == [["ignore", 9, "revoir", True], ["ignore", 8, "ecarter", True], ["add", 6, None, False]]
    assert out["vus"] == [8, 7, 7] and out["rangs"] == [[9, "revoir"], [7, None]]
    assert out["refus"] == 2 and out["bouge"] == 0


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
def test_checkbox_goes_to_the_card_and_browser_key_holds_no_path():
    js = """
const mem = new Map([["val:C:/Exemple/Jean Exemple", '{"1,1,1":false}'], ["theme", "dark"]]), appels = [], messages = [], llmPage = () => false;
const localStorage = new Proxy({ removeItem: k => mem.delete(k) }, { ownKeys: t => [...mem.keys()], getOwnPropertyDescriptor: (t, k) => ({ value: mem.get(k), enumerable: true, configurable: true }) });
const lsGet = k => mem.get(k) ?? null, lsSet = (k, v) => mem.set(k, v), $ = () => ({ value: " C:/Exemple/Jean Exemple " });
const REF_MM = 10, mmBetween = (a, b) => Math.hypot(...a.map((p, k) => (p - b[k]) * 2)), examDate = () => "01/07/2026";
const lesId = l => l.peak.join(","), renderLesions = () => {}, renderFollow = () => {}, renderLesionsKeepFocus = () => {}, toast = t => messages.push(t);
let fmap = null, fkey = "k", fres = null, refus = false;
const refUpdate = async (op, { vox }) => { appels.push(op); if (refus) return { error: "refus" };   // comme le serveur : 10 mm
  const ignores = fmap.ignores.filter(x => mmBetween(x.vox, vox) > 10);
  return { ok: true, ignores: op === "ignore" ? [...ignores, { date: examDate(), vox, verdict: "ecarter" }] : ignores }; };
const P = (z, plus) => ({ peak: [z, 1, 1], ...plus });
let lesionList = [P(1), P(4), P(40, { valide: false }), P(60, { inref: 1 })];
""" + _segment("const valHash = ", "// Tableau refait") + """
(async () => {
  const etat = () => lesionList.map(l => isValid(l)), cle = [...mem.keys()], sans = etat();
  await toggleValid(lesionList[1]); const local = etat(), nAppels = appels.length;
  await toggleValid(lesionList[1]);
  fmap = { ignores: [] };
  const [a, b, c, d] = lesionList, suite = [];
  for (const l of [a, b, a, c, d]) { await toggleValid(l); suite.push(etat()); }              // a était décoché dans le navigateur
  const appelsCarte = [...appels];
  const miroir = JSON.parse(mem.get(valKey()));
  fmap.ignores = []; const ailleurs = etat();                                                   // décision annulée sur un autre appareil
  refus = true; await toggleValid(a); await toggleValid(b);                                     // organes indisponibles, date absente…
  const apresRefus = etat(), garde = mem.get(valKey()), p = toggleValid(a);
  lesionList = [P(1)]; await p;                                                                 // autre liste pendant l'attente : rien n'est rangé
  console.log(JSON.stringify({ cle, sans, local, nAppels, suite, appelsCarte, miroir, ailleurs, apresRefus, messages, intact: mem.get(valKey()) === garde }));
})();
"""
    out = json.loads(subprocess.run(["node", "-"], input=js, capture_output=True, text=True, encoding="utf-8", check=True).stdout)
    assert len(out["cle"]) == 2 and not any("Exemple" in k for k in out["cle"]) and "theme" in out["cle"]   # ancien choix repris, sans son chemin
    assert out["sans"] == [False, True, False, True] and out["local"] == [False, False, False, True] and out["nAppels"] == 0   # sans carte : navigateur
    assert out["suite"] == [[True, True, False, True], [True, False, False, True], [False, False, False, True],
                            [False, False, True, True], [False, False, True, False]]         # deux points à 6 mm : chacun garde son choix
    assert out["appelsCarte"] == ["unignore", "ignore", "ignore", "unignore"]                 # lésion suivie : navigateur seul
    assert out["miroir"]["1,1,1"] == 0 and out["miroir"]["4,1,1"] is False and out["miroir"]["40,1,1"] is True
    assert out["ailleurs"] == [True, False, True, False] and out["apresRefus"] == [False, True, True, False]   # carte refusée : navigateur
    garde = "refus Choix ✓ gardé dans ce navigateur seulement."
    assert out["messages"] == [garde, garde, "refus"] and out["intact"]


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
