"""Revue des méthodes d'évolution, du stockage et du tableau de suivi du PDF : dates antérieures à la référence, cible non
mesurable, couverture réelle, fichiers illisibles, suppression partielle, écritures simultanées."""
import base64
import threading
from pathlib import Path

import pytest

import methods
import store
from test_methods import ACQ, D, LIV, R, les, run, v

AVANT = "01/01/2026"  # séance antérieure à la référence R
PAT = {"Identifiant": "PH-0003", "Naissance": "01/01/1950"}


def avis(lesions, **vals):
    dates = {d: {"values": vals[k], "acq": ACQ, "liver": LIV, "unit": "SUL"} for d, k in ((AVANT, "avant"), (R, "ref"), (D, "suivi")) if k in vals}
    return methods.avis({"ref_date": R, "lesions": lesions, "unit": "SUL"}, dates)


# --- PERCIST ---

def test_date_anterieure_a_la_reference_nest_pas_un_suivi():
    r = avis([les("L1")], avant={"L1": v(10)}, ref={"L1": v(5)})
    assert r["statut"] == "NE" and r["details"] == [] and any("Aucune date de suivi" in w for w in r["avertissements"])
    r = avis([les("L1")], avant={"L1": v(10)}, ref={"L1": v(5)}, suivi={"L1": v(3)})
    assert [x["date"] for x in r["details"]] == [D] and r["statut"] == "RMP" and r["details"][0]["heterogeneite"]["baisse"] == ["L1"]
    assert r["tableau"]["colonnes"] == ["Cible", R, D]


def test_lesion_ajoutee_avant_la_reference_nest_pas_nouvelle():
    L = [les("L1"), les("L2", AVANT)]
    r = avis(L, avant={"L1": v(5), "L2": v(4)}, ref={"L1": v(5)}, suivi={"L1": v(5), "L2": v(4)})
    assert r["statut"] == "MMS" and r["details"][0]["nouvelles"] == []
    assert any("L2" in w and "avant la référence" in w for w in r["avertissements"])
    # mesurée aussi à la référence : comparée comme les autres, sa progression n'est pas perdue
    r = avis(L, ref={"L1": v(5), "L2": v(4)}, suivi={"L1": v(5), "L2": v(9)})
    assert r["statut"] == "PMP" and r["details"][0]["cible"] == ["L2", 9] and r["details"][0]["heterogeneite"]["hausse"] == ["L2"]


@pytest.mark.parametrize("before, after, statut", [(1.2, 1.2, "NE"), (1.2, 1.9, "NE"), (1.2, 4.0, "PMP"), (3.0, 1.2, "RMC")])
def test_cible_deja_sous_le_foie_a_la_reference(before, after, statut):
    foie = {"mean": 2.0, "sd": 0.2}
    dates = {d: {"values": {"L1": v(x)}, "acq": ACQ, "liver": foie, "unit": "SUL"} for d, x in ((R, before), (D, after))}
    r = methods.avis({"ref_date": R, "lesions": [les("L1")], "unit": "SUL"}, dates)
    assert r["statut"] == statut and ("non mesurable" in r["details"][0]["texte"]) == (statut == "NE")


def test_sequence_reponse_complete_qui_se_maintient():
    foie = {"mean": 2.0, "sd": 0.2}
    seq = lambda *xs: methods.avis({"ref_date": R, "lesions": [les("L1")], "unit": "SUL"}, {
        d: {"values": {"L1": v(x)}, "acq": ACQ, "liver": foie, "unit": "SUL"} for d, x in zip((R, D, "01/10/2026"), xs)})
    r = seq(10, 1.2, 1.2)
    assert r["statut"] == "RMC" and [s["statut"] for s in r["sequence"]] == ["RMC", "RMC"]
    r = seq(1.2, 1.2)  # paire référence -> suivi : même verdict que l'avis officiel
    assert r["statut"] == r["derniere"]["statut"] == "NE"


def test_sequence_ignore_les_dates_anterieures_a_la_reference():
    L = [les("L1"), les("L2", AVANT)]
    vals = dict(avant={"L1": v(10), "L2": v(4)}, ref={"L1": v(5), "L2": v(4)})
    r = avis(L, **vals)
    assert r["sequence"] == [] and r["derniere"] is None
    assert [(s["de"], s["a"]) for s in avis(L, **vals, suivi=vals["ref"])["sequence"]] == [(R, D)]


def test_couverture_percist_compte_les_lesions_comparees():
    ex = dict(flags=["excrétion possible"])
    L = [les(f"L{i}") for i in range(1, 5)]
    vals = {"L1": v(10), "L2": v(9, **ex), "L3": v(9, **ex), "L4": v(9, **ex)}
    c = avis(L, ref=vals, suivi=vals)["couverture"]
    assert (c["prises"], c["total"], c["niveau"]) == (1, 4, "faible")
    c = avis(L[1:], ref=vals, suivi=vals)["couverture"]
    assert (c["prises"], c["total"], c["niveau"]) == (0, 3, "faible")
    assert run(L, vals, vals)["details"][0]["prises"] == 1


# --- PDF ---

def test_pdf_delta_contre_la_date_de_reference():
    from matplotlib.table import Table
    from export_pdf import followup_figures
    m = {"ref_date": R, "lesions": [les("L1"), les("L2", D)], "unit": "SUL", "dates": {
        AVANT: {"values": {"L1": v(10)}}, R: {"values": {"L1": v(5)}}, D: {"values": {"L1": v(10), "L2": v(4)}}, "01/10/2026": {"values": {"L2": v(8)}}}}
    figs = followup_figures(m, {"details": [], "avertissements": []})
    t = next(t for f in figs for t in f.findobj(Table))
    ref = lambda i, j: t[i, j].get_text().get_text().split("réf ")[1].split(" ·")[0]
    assert [ref(1, j) for j in range(3)] == ["+100 %", "—", "+100 %"]  # L1 : vs R, pas vs la première date
    assert t[1, 2].get_text().get_text().startswith("↑")               # flèche : même base que le Δ
    assert ref(2, 3) == "+100 %"                                       # L2, absente de la référence : vs sa première mesure


# --- store ---

def _illisible(monkeypatch, *noms):
    """Lecture refusée (antivirus, synchronisation) des fichiers nommés."""
    real = Path.read_bytes

    def read(p):
        if p.name in noms:
            raise PermissionError(p.name)
        return real(p)
    monkeypatch.setattr(Path, "read_bytes", read)


def test_sel_illisible_jamais_regenere(monkeypatch):
    k = store.patient_key(PAT, create=True)
    sel = (store.DIR / "salt").read_bytes()
    with monkeypatch.context() as mp:
        _illisible(mp, "salt")
        with pytest.raises(OSError):
            store.patient_key(PAT, create=True)
        assert store.patient_key(PAT) is None          # lecture seule : l'appli reste utilisable, sans suivi
        store.set_align_ref("pid", R)                  # préférence non gardée, sans casser la liste des séances
        assert store.align_ref("pid") is None
    assert (store.DIR / "salt").read_bytes() == sel and store.patient_key(PAT) == k
    (store.DIR / "salt").write_bytes(b"")
    assert store.patient_key(PAT) is None
    with pytest.raises(OSError):
        store.patient_key(PAT, create=True)


def test_reglages_et_carte_illisibles_jamais_ecrases(monkeypatch):
    store.set_config(pet_recon="OSEM")
    k = store.patient_key(PAT, create=True)
    store.save_map(k, {"lesions": []})
    with monkeypatch.context() as mp:
        _illisible(mp, "config.json", f"{k}.json")
        assert store.config() == {"calc_cache": True, "ia": False}  # lecture seule : réglages par défaut
        with pytest.raises(OSError):
            store.set_config(calc_cache=False)
        with pytest.raises(OSError):                   # « absente » laisserait /ref/define l'écraser
            store.load_map(k)
        assert store.maps() == []
    assert store.config()["pet_recon"] == "OSEM" and store.load_map(k) == {"lesions": []}


def test_tout_supprimer_continue_apres_un_fichier_verrouille(monkeypatch):
    k = store.patient_key(PAT, create=True)
    store.save_map(k, {"lesions": []})
    gros = store.DIR / "cache" / "x" / "full_suv.npy"
    gros.parent.mkdir(parents=True)
    gros.write_bytes(b"0")
    real = Path.unlink

    def unlink(p, *a, **kw):
        if p.name == gros.name:
            raise PermissionError(p.name)
        return real(p, *a, **kw)
    with monkeypatch.context() as mp:
        mp.setattr(Path, "unlink", unlink)
        with pytest.raises(OSError, match="1 fichier"):  # l'échec est dit, jamais pris pour un effacement complet
            store.delete("all")
    assert [p for p in store.DIR.rglob("*") if p.is_file()] == [gros]
    assert store.delete("all") == 1 and not store.DIR.exists()


def test_reglages_simultanes_sans_perte():
    errs = []

    def go(i):
        try:
            for _ in range(10):
                store.set_config(**{f"k{i}": i})
        except Exception as e:
            errs.append(e)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert not errs and all(store.config()[f"k{i}"] == i for i in range(8))


class FauxFernet:
    """Chiffreur factice (cryptography est facultative) : même en-tête de jeton, jeton abîmé refusé."""
    def __init__(self, key):
        pass

    def encrypt(self, b):
        return b"gAAAAA" + base64.b64encode(b)

    def decrypt(self, b):
        try:
            return base64.b64decode(b[6:], validate=True)
        except ValueError:
            raise store.InvalidToken from None


def test_retrait_de_la_protection_refuse_si_un_fichier_est_illisible(monkeypatch):
    monkeypatch.setattr(store, "Fernet", FauxFernet)
    k = store.patient_key(PAT, create=True)
    store.save_map(k, {"lesions": []})
    store.enable("phrase secrète de test")
    p = store._pfile(k)
    bon = p.read_bytes()
    p.write_bytes(b"gAAAAA!!abime")
    avant = {q: q.read_bytes() for q in store.DIR.rglob("*") if q.is_file()}
    with pytest.raises(ValueError, match="illisible"):
        store.disable()
    assert {q: q.read_bytes() for q in store.DIR.rglob("*") if q.is_file()} == avant  # rien déchiffré, sel scrypt gardé
    p.write_bytes(bon)
    store.disable()
    assert not (store.DIR / store.SECU).exists() and store.load_map(k) == {"lesions": []} and store.patient_key(PAT) == k


def test_activation_refusee_si_un_fichier_est_illisible(monkeypatch):
    monkeypatch.setattr(store, "Fernet", FauxFernet)
    store.patient_key(PAT, create=True)
    with monkeypatch.context() as mp:
        _illisible(mp, "salt")
        with pytest.raises(ValueError, match="illisible"):
            store.enable("phrase secrète de test")
    assert not (store.DIR / store.SECU).exists()
