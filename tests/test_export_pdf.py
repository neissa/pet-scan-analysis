import pytest

from export_pdf import build_pdf
from viewer import demo, render

SUV, SPACING, CT = demo()


def _render(view, i, vmax, cmap, mode, alpha, box):
    return render(SUV, view, i, vmax, cmap, SPACING, CT, mode, alpha, box)


def _state(**kw):
    s = {"views": [{"view": v, "i": 30, "z": 1, "x0": 0, "y0": 0} for v in ("axial", "coronal", "sagittal")],
         "vmax": 10, "cmap": "jet", "mode": "fusion", "alpha": 0.6, "measures": []}
    s.update(kw)
    return s


def test_pdf_with_patient_and_measures():
    meas = [{"v": "axial", "i": 30, "text": "Règle axial 31 : 12.0 mm",
             "items": [{"t": "line", "a": [.2, .3], "b": [.5, .6], "color": "#0f0", "bars": True, "text": "12.0 mm"},
                       {"t": "dots", "pts": [[.3, .3], [.31, .3]], "color": "rgba(255,255,0,.8)"}]}]
    pdf = build_pdf(_render, SUV.shape, _state(measures=meas), {"Nom": "Test PATIENT", "Poids": "70 kg"})
    assert pdf.startswith(b"%PDF") and b"/Count 1" in pdf and len(pdf) > 10_000


def test_pdf_zoomed_without_patient_or_measures():
    views = [{"view": v, "i": 10, "z": 4, "x0": 0.3, "y0": 0.2} for v in ("axial", "coronal", "sagittal")]
    assert build_pdf(_render, SUV.shape, _state(views=views), None).startswith(b"%PDF")


@pytest.mark.parametrize("bad", [
    {"views": [{"view": "axial", "i": 0, "z": 1, "x0": 0, "y0": 0}]},  # il manque 2 vues
    {"views": [{"view": v, "i": 0, "z": 99, "x0": 0, "y0": 0} for v in ("axial", "coronal", "sagittal")]},  # zoom hors limites
])
def test_invalid_state_is_rejected(bad):
    with pytest.raises(ValueError):
        build_pdf(_render, SUV.shape, _state(**bad), None)


# --- rapport de suivi ---
SECRETS = ("DUPONT", "Jeanne", "PX-4242", "1961", "C:/patients/DUPONT", "deadbeef" * 8)


def _map(n_dates, ct=True):
    """Carte synthétique : 2 lésions, n_dates dates ; champs identifiants injectés là où ils ne doivent jamais être lus."""
    dates = [f"01/{m:02d}/2026" for m in range(1, n_dates + 1)]
    val = lambda s: {"suv_max": s, "sul_max": s * 0.8, "sul_peak": s * 0.7, "vol_ml": 3.0, "dist_mm": 1.0, "flags": [], "contact": [],
                     **({"ct": {"long_mm": 20.0, "short_mm": 12.0}} if ct else {})}
    return {"version": 1, "ref_date": dates[0], "folder": SECRETS[4], "origin": [0, 0, 0], "spacing": [2.0, 2.0, 2.0], "unit": "SUL",
            "key": SECRETS[5], "patient": {"Nom": "DUPONT Jeanne", "Identifiant": "PX-4242", "Naissance": "02/03/1961"},
            "lesions": [{"id": "L1", "name": "rate", "status": "valide", "vox": [1, 2, 3], "since": dates[0]},
                        {"id": "L2", "name": "L2", "status": "valide", "vox": [4, 5, 6], "since": dates[0]}],
            "dates": {d: {"values": {"L1": val(8.0 - 2 * k), "L2": val(4.0)}, "acq": {"Poids": "70 kg"}, "unit": "SUL",
                          "liver": {"mean": 1.5, "sd": 0.2}} for k, d in enumerate(dates)}}


@pytest.mark.parametrize("n,ct", [(1, True), (4, True), (8, False)])
def test_followup_pdf_dates_and_no_identity(n, ct):
    import methods
    from export_pdf import build_followup_pdf, followup_figures
    from matplotlib.text import Text
    m = _map(n, ct)
    a = methods.avis(m, m["dates"])
    th = {"dates": list(m["dates"])[:6], "vmax": 8.0, "rows": [["rate", [render(SUV, "axial", 30, 10)] + [None] * 5]]}
    pdf = build_followup_pdf(m, a, None, th)
    assert pdf.startswith(b"%PDF") and len(pdf) > 5_000
    texts = " ".join(t.get_text() for f in followup_figures(m, a, None, th) for t in f.findobj(Text))
    assert "Rapport de suivi" in texts and "Recherche uniquement" in texts and m["ref_date"] in texts
    # octets : chaînes longues seulement (4 chiffres peuvent apparaître par hasard dans un flux compressé)
    assert not any(s in texts or (len(s) > 5 and s.encode() in pdf) for s in SECRETS), [s for s in SECRETS if s in texts]


def test_followup_pdf_node_short_axis():
    """Lésion marquée ganglion : petit axe au CT et variation vs la première date mesurée dans le tableau ; rien pour une autre lésion
    ni pour une mesure CT non fiable."""
    import methods
    from export_pdf import _short, followup_figures
    from matplotlib.table import Table
    m = _map(3)
    m["lesions"][0]["ganglion"] = True
    d = list(m["dates"])
    for k in range(3):
        m["dates"][d[k]]["values"]["L1"]["ct"] = {"long_mm": 20.0, "short_mm": 12.0 + 3 * k}  # 12, 15, 18 mm
    m["dates"][d[1]]["values"]["L1"]["ct"] = {"why": "région fuyante"}
    assert _short(None) is None and _short({}) is None and _short({"ct": None}) is None and _short({"ct": {"why": "x"}}) is None
    figs = followup_figures(m, methods.avis(m, m["dates"]), None, None)
    cells = [c.get_text().get_text() for f in figs for t in f.findobj(Table) for c in t.get_celld().values()]
    pa = [line for c in cells for line in c.split("\n") if line.startswith("pa ")]
    assert pa == ["pa 12,0", "pa 18,0 · réf +50 %"], pa  # L2 (mêmes diamètres, non ganglion) et la mesure non fiable : aucune ligne
