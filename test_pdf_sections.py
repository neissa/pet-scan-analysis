"""Export PDF par séance (POST /export.pdf, corps `seances` / `lesions`) : combinaisons, ids inconnus, séance inconnue,
entrée invalide, plafonds, absence d'identité. Fantômes synthétiques seulement."""
import http.client
import json

import numpy as np
import pytest

import export_pdf
from test_viewer import _post, _server
from viewer import State, demo, pdf_options

IDENT = ["Alice TEST", "ID-123456", "02/03/1961", "/dossier/secret", "Nom secret"]
VIEWS = [{"view": v, "i": 10, "z": 1, "x0": 0, "y0": 0} for v in ("axial", "coronal", "sagittal")]
STATE = {"views": VIEWS, "vmax": 10, "cmap": "jet", "mode": "fusion", "alpha": 0.6, "measures": []}
PAT = {"Nom": "Alice TEST", "Identifiant": "ID-123456", "Naissance": "02/03/1961", "Date de l'examen": "01/04/2026"}


def _raw(srv, obj, site=None):
    c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
    h = {"Host": f"127.0.0.1:{srv.server_port}", "Content-Type": "application/json", **({"Sec-Fetch-Site": site} if site else {})}
    c.request("POST", "/export.pdf", body=json.dumps(obj), headers=h)
    r = c.getresponse()
    return r.status, r.getheader("Content-Type"), r.read()


def _volume():
    """Quatre lésions sphériques de SUVmax 9, 6, 5, 4 (deux de `demo` et deux ajoutées)."""
    suv, sp, ct = demo()
    z, y, x = np.mgrid[:suv.shape[0], :suv.shape[1], :suv.shape[2]]
    for c, v in (((45, 60, 25), 6.0), ((10, 20, 60), 4.0)):
        suv[(z - c[0]) ** 2 + (y - c[1]) ** 2 + (x - c[2]) ** 2 <= 9] = v
    return suv, sp, ct


@pytest.fixture
def srv():
    state = State()
    suv, sp, ct = _volume()
    state.set(suv, sp, ct, PAT, "/dossier/secret")
    s = _server(state)
    s.state = state
    yield s
    s.shutdown()


def _texts(monkeypatch):
    """Relève les textes de toutes les pages (textes de figure, d'axes et cellules de tableau)."""
    figs = []
    real = export_pdf.pdf_figures
    monkeypatch.setattr(export_pdf, "pdf_figures", lambda *a, **k: figs.extend(real(*a, **k)) or figs)
    from matplotlib.text import Text
    return lambda: [t.get_text() for f in figs for t in f.findobj(Text)] + [
        c.get_text().get_text() for f in figs for ax in f.axes for tb in ax.tables for c in tb.get_celld().values()]


def test_pdf_options_validation():
    assert pdf_options({}) is None                                          # compatibilité : page des coupes seule
    assert pdf_options({"seances": ["a", "a", "b"]}) == (["a", "b"], "aucune", [])
    assert pdf_options({"lesions": {"mode": "toutes"}}) == (["a"], "toutes", [])
    for bad in ({"seances": "a"}, {"seances": ["c"]}, {"seances": ["d:2026-1-1"]}, {"seances": ["a"] * 31},
                {"lesions": {"mode": "x"}}, {"lesions": []}, {"lesions": {"mode": "cochees", "ids": [[1, 2]]}},
                {"lesions": {"mode": "cochees", "ids": [[1, 2, 3.5]]}}, {"lesions": {"mode": "cochees", "ids": [[1, 2, 3]] * 201}}):
        with pytest.raises(ValueError):
            pdf_options(bad)


@pytest.mark.parametrize("seances", [["a"], ["a", "b"], ["a", "b", "d:2026-04-01"]])
@pytest.mark.parametrize("mode", ["aucune", "cochees", "favoris", "toutes"])
def test_export_sections_combinations(srv, seances, mode, monkeypatch):
    texts = _texts(monkeypatch)
    _get_les = json.loads(http_get(srv, "/lesions?thr=2.5"))
    ids = [_get_les[0]["peak"], [_get_les[1]["peak"][0] + 1, *_get_les[1]["peak"][1:]], [1, 1, 1]]   # exact, à 1 voxel, inconnu
    st, ctype, body = _raw(srv, {"state": STATE, "sans_identite": True, "seances": seances, "lesions": {"mode": mode, "ids": ids}})
    assert st == 200 and ctype == "application/pdf" and body.startswith(b"%PDF"), body[:200]
    t = texts()
    assert not any(s in x for x in t for s in IDENT)
    assert any(x.startswith("Séance A") for x in t)
    if "b" in seances:
        assert any("Séance B non chargée" in x for x in t)
    if "d:2026-04-01" in seances:
        assert any("Date absente de la carte" in x for x in t)
    if mode in ("cochees", "favoris"):
        assert sum(x == "lésion non retrouvée à ce seuil" for x in t) == 1 and any(x == "1" for x in t) and any(x == "2" for x in t)
    if mode == "toutes":
        assert any(x == "3" for x in t)
    if mode == "aucune":
        assert not any("vignettes" in x for x in t)


def http_get(srv, path):
    c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
    c.request("GET", path, headers={"Host": f"127.0.0.1:{srv.server_port}"})
    return c.getresponse().read()


def test_export_followup_date_and_b_without_identity(srv, monkeypatch):
    """Carte de suivi : section d'une date enregistrée (valeurs, statut, vignette captée à la création de la référence) ;
    séance B chargée ; noms de lésion saisis jamais repris (numéros L…)."""
    state = srv.state
    state.organs = (np.zeros(state.vol[0].shape, np.uint8), {})
    key = _post(srv, "/ref/define", {"lesions": [{"vox": [30, 30, 30], "name": "Nom secret"}]})["key"]
    assert key
    suv = state.vol[0]
    state.cmp = {"suv": suv * 0.5, "ctv": state.vol[2], "patient": {"Date de l'examen": "01/07/2026"}, "folder": "/dossier/secret"}
    texts = _texts(monkeypatch)
    st, _, body = _raw(srv, {"state": STATE, "sans_identite": True, "seances": ["d:2026-04-01", "b"], "lesions": {"mode": "toutes"}})
    assert st == 200 and body.startswith(b"%PDF")
    t = texts()
    assert not any(s in x for x in t for s in IDENT)
    assert any("Date 01/04/2026 · carte de suivi (référence)" in x for x in t) and "L1" in t
    assert not any("Vignette non disponible pour cette date" in x for x in t)             # référence captée à /ref/define
    assert any("commune)" in x for x in t)                                                # titre de la planche de la date (ligne repliée)
    assert any(x.startswith("Séance B (comparaison) · 01/07/2026") for x in t) and "-50 %" in t
    assert "Vignettes par lésion, séances côte à côte" in t and "n° L1" in t and "B 01/07/2026" in t   # planche par lésion


def test_export_tracked_lesions_mode(srv, monkeypatch):
    """« Lésions suivies » : les lésions de la carte (n° L…), mesurées à la référence ; sans carte, aucune ligne."""
    assert pdf_options({"lesions": {"mode": "suivies"}}) == (["a"], "suivies", [])
    texts = _texts(monkeypatch)
    assert _raw(srv, {"state": STATE, "seances": ["a"], "lesions": {"mode": "suivies"}})[0] == 200
    assert any("Aucune lésion à exporter" in x for x in texts())                           # pas encore de carte
    srv.state.organs = (np.zeros(srv.state.vol[0].shape, np.uint8), {})
    _post(srv, "/ref/define", {"lesions": [{"vox": [30, 30, 30]}, {"vox": [45, 60, 25]}]})
    texts = _texts(monkeypatch)
    st, _, body = _raw(srv, {"state": STATE, "seances": ["a", "d:2026-04-01"], "lesions": {"mode": "suivies"}})
    assert st == 200 and body.startswith(b"%PDF")
    t = texts()
    assert "L1" in t and "L2" in t and "9,00" in t and "6,00" in t and not any("non localisée" in x for x in t)
    assert "Vignettes par lésion, séances côte à côte" in t and "n° L2" in t                # A et la date de la carte côte à côte


def test_export_caps_and_errors(srv, monkeypatch):
    texts = _texts(monkeypatch)
    many = [f"d:2026-01-{d:02d}" for d in range(1, 15)]                          # 14 séances > plafond de 12
    st, _, body = _raw(srv, {"state": STATE, "seances": many})
    assert st == 200 and any("12 premières séances sur 14" in x for x in texts())
    les = [{"suv_max": 9.0 - i / 100, "mtv_ml": 1.0, "peak": [30, 30, 30]} for i in range(70)]
    srv.state.les_last = (srv.state.vol[0], 2.5, les)                             # tableau affiché : 70 points
    texts = _texts(monkeypatch)
    assert _raw(srv, {"state": STATE, "lesions": {"mode": "toutes"}})[0] == 200
    assert any("60 premières lésions sur 70" in x for x in texts())
    for bad in ({"state": STATE, "seances": ["zz"]}, {"state": STATE, "lesions": {"mode": "toutes", "ids": "x"}},
                {"state": STATE, "sans_identite": "non"}, {"state": {}}):
        st, ctype, body = _raw(srv, bad)
        assert st == 400 and ctype.startswith("application/json") and json.loads(body)["error"]
    assert _raw(srv, {"state": STATE, "seances": ["a"]}, site="cross-site")[0] == 403
