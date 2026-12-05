"""Vignettes et rapport de suivi : vignettes tirées de la liste de séances, nouvelle lésion relue aux anciennes dates
(mesure et vignette), planche lésion × dates par blocs et tendances du tableau. Fantômes synthétiques seulement."""
import http.client
import json

from matplotlib.colors import to_hex
from matplotlib.text import Text

import export_pdf
import followup
import store
import viewer
from test_export_pdf import _map
from test_series import _idle, _pat
from test_viewer import _get, _post, _server, _session
from viewer import State, demo, make_handler, render

PNG = b"\x89PNG"
SP = (2.0, 2.0, 2.0)
NEW = (60, 30, 45)  # fixation présente dès la référence, validée seulement à la 2e date


def _followup_cells(srv, key, monkeypatch):
    figs, real = [], export_pdf.followup_figures
    monkeypatch.setattr(export_pdf, "followup_figures", lambda *a, **k: figs.extend(real(*a, **k)) or figs)
    c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
    c.request("POST", "/followup.pdf", body=json.dumps({"key": key}), headers={"Host": f"127.0.0.1:{srv.server_port}"})
    assert c.getresponse().read().startswith(b"%PDF")
    return [c.get_text().get_text() for f in figs for ax in f.axes for tb in ax.tables for c in tb.get_celld().values()]


def test_series_thumbs_and_new_lesion_read_back_on_older_dates(monkeypatch):
    viewer._THUMBS.clear()
    state = State()
    srv = _server(state)
    try:
        suv, ct, lab = _session((0, 0, 0), 8.0, NEW)
        state.set(suv, SP, ct, _pat("01/04/2026"), "refA")
        state.organs = (lab, {})
        key = _post(srv, "/ref/define", {"lesions": [{"vox": [40, 45, 30]}]})["key"]
        se = state.series
        se.add("refA", (suv, SP, ct, _pat("01/04/2026")))           # séance de référence de la carte dans la liste
        suv2, ct2, lab2 = _session((3, -4, 5), 6.0, NEW)
        se.add("autre", (suv2, SP, ct2, _pat("01/07/2026")))
        state.set(suv2, SP, ct2, _pat("01/07/2026"), "autre")
        state.organs, state._refct = (lab2, {}), ("refA", ct)
        f = json.loads(_get(srv, f"/follow?key={key}&thr=3")[1])
        assert _post(srv, "/ref/record", {"key": key}) == {"ok": True}
        assert _post(srv, "/ref/update", {"key": key, "op": "add", "vox": f["new"][0]["peak"]})["ok"]   # L2, depuis le 01/07
        _idle(se)
        viewer._THUMBS.clear()                     # rien de capté (relance) : la liste de séances remplit les colonnes
        g = json.loads(_get(srv, f"/thumbs?key={key}")[1])
        assert g["have"] == {"01/04/2026": ["L1", "L2"], "01/07/2026": ["L1", "L2"]}, g
        for d in g["dates"]:
            for view in ("axial", "coronal"):
                assert _get(srv, f"/thumb?key={key}&lesion=L2&date={d}&view={view}")[1].startswith(PNG)
        m, dates = followup._avis_dates(state, state.vol, key)
        assert all("L2" not in dates[d]["values"] for d in dates)                # ajoutée après les deux enregistrements
        r = followup._retro(state, m, key, dates, state.vol)
        for d in dates:                                                           # relue au même point aux deux dates
            v = r[d]["values"]["L2"]
            assert v["retro"] == "relue (liste, version réduite)" and abs(v["suv_max"] - 6.0) <= 0.1, (d, v)
        assert "L2" not in store.load_map(key)["dates"]["01/04/2026"]["values"]  # rien d'enregistré
        assert sum("‡" in x for x in _followup_cells(srv, key, monkeypatch)) == 2
        json.loads(_get(srv, f"/follow?key={key}&thr=3")[1])                     # suivi réappliqué : L2 mesurée en entier
        v = followup._retro(state, m, key, *followup._avis_dates(state, state.vol, key)[1:], state.vol)["01/07/2026"]["values"]["L2"]
        assert v["retro"] == "relue (séance affichée)" and v["suv_max"] == 6.0 and v["sul_peak"] is not None
        sheet = followup._thumb_sheet(state, state.vol, key)
        assert [r[0] for r in sheet["rows"]] == ["L1", "L2"] and all(p and p.startswith(PNG) for r in sheet["rows"] for p in r[1])
        assert all(r[2].startswith("tr. ") and "/" in r[2] for r in sheet["rows"]), sheet["rows"]  # tranche et date d'origine
    finally:
        srv.shutdown()
        state.series.reset()


def test_point_evolution_aligned_across_series_and_thumb_positions(monkeypatch):
    """Évolution d'un point (/srs/evo) : même point anatomique dans chaque séance de la liste (alignée sur la référence),
    fenêtre commune, PNG, position et séance affichable (clic = y aller) ; /thumbs : position de chaque vignette et séance
    de la liste à chaque date."""
    import base64
    viewer._THUMBS.clear()
    state = State()
    srv = _server(state)
    try:
        suv, ct, lab = _session((0, 0, 0), 8.0)
        suv2, ct2, _ = _session((3, -4, 5), 6.0)                       # b[x + d] = a[x]
        state.set(suv, SP, ct, _pat("01/04/2026"), "refA")
        state.organs = (lab, {})
        se = state.series
        se.add("refA", (suv, SP, ct, _pat("01/04/2026")))
        se.add("autre", (suv2, SP, ct2, _pat("01/07/2026")))
        _idle(se)
        r = json.loads(_get(srv, "/srs/evo?c=40,45,30&cmap=hot")[1])
        a, b = r["items"]
        assert r["exact"] and (a["date"], b["date"]) == ("01/04/2026", "01/07/2026")
        assert a["displayed"] and a["ref"] and a["pos"] == [40, 45, 30] and b["can_show"] and not b["displayed"]
        assert all(abs(p - q) <= 1 for p, q in zip(b["pos"], (43, 41, 35))), b["pos"]
        assert abs(a["suv_max"] - 8) <= 0.1 and abs(b["suv_max"] - 6) <= 0.1 and abs(r["vmax"] - 8) <= 0.1
        assert all(base64.b64decode(i["png"]).startswith(PNG) for i in r["items"])
        assert _get(srv, "/srs/evo?c=40,45,30&cmap=evil")[0] == 400
        assert _get(srv, "/srs/evo?c=40,45,30&view=oblique")[0] == 400
        assert json.loads(_get(srv, "/srs/evo?c=40,45,30&view=sagittal")[1])["items"][0]["png"]
        key = _post(srv, "/ref/define", {"lesions": [{"vox": [40, 45, 30]}]})["key"]
        g = json.loads(_get(srv, f"/thumbs?key={key}")[1])
        assert g["srs"] == {"01/04/2026": "1", "01/07/2026": "2"} and g["pos"]["01/04/2026"]["L1"] == [40, 45, 30], g
        # séance de la liste pas encore enregistrée dans la carte : sa colonne de vignettes est là quand même (comparatif)
        assert g["dates"] == ["01/04/2026", "01/07/2026"] and g["have"]["01/07/2026"] == ["L1"], g
        assert all(abs(p - q) <= 1 for p, q in zip(g["pos"]["01/07/2026"]["L1"], (43, 41, 35))), g["pos"]
        assert _get(srv, f"/thumb?key={key}&lesion=L1&date=01/07/2026")[1].startswith(PNG)
        assert json.loads(_get(srv, "/info")[1])["stale"] is False
        monkeypatch.setattr(viewer, "_STARTED", 0)                    # code Python changé depuis le lancement
        assert json.loads(_get(srv, "/info")[1])["stale"] is True
    finally:
        srv.shutdown()
        state.series.reset()


def test_followup_thumbs_side_by_side_in_blocks_and_trend_icons():
    import methods
    suv, _, _ = demo()
    m = _map(4)
    m["dates"]["01/04/2026"]["values"]["L2"] = {**m["dates"]["01/04/2026"]["values"]["L2"], "suv_max": 8.0, "sul_max": 6.4, "sul_peak": 5.6}
    png = render(suv, "axial", 30, 10)
    dates = [f"J{d}" for d in range(1, 12)]                                     # 11 dates : paysage, deux blocs de colonnes
    th = {"dates": dates, "vmax": 8.0, "rows": [("rate", [png] * 11), ("L2", [None] * 10 + [png])]}
    figs = export_pdf.followup_figures(m, methods.avis(m, m["dates"]), None, th)
    imgs = [ax for f in figs for ax in f.axes if ax.images]
    assert len(imgs) == 12 and any(f.get_size_inches()[0] > f.get_size_inches()[1] for f in figs) and all(ax.get_position().x1 <= 1 for f in figs for ax in f.axes)   # rien hors de la page
    texts = [t.get_text() for f in figs for t in f.findobj(Text)]
    assert all(texts.count(d) == 1 for d in dates) and texts.count("rate") >= 2              # une ligne par lésion et par bloc
    cells = {c.get_text().get_text().split(" ")[0]: to_hex(c.get_text().get_color())
             for f in figs for ax in f.axes for tb in ax.tables for c in tb.get_celld().values()}
    assert cells["↑"] == "#c0201a" and cells["↓"] == "#0a5fc2" and cells["→"] == "#555555"   # L2 en hausse, L1 en baisse
    assert export_pdf._trend({"suv_max": 3.0}, {"suv_max": 3.0}) == ("→", "#555555")          # repli SUVmax (valeur relue)
    assert export_pdf._trend({"suv_max": 3.0}, None) is None


def test_pdf_cmap_follows_page_choice():
    import viewer
    assert viewer._cmap({"cmap": "jet"}) == "jet"
    assert viewer._cmap({"cmap": "n'importe quoi"}) == "hot"  # palette inconnue : repli, pas d'erreur
    assert viewer._cmap({}) == "hot" and viewer._cmap(None) == "hot"
