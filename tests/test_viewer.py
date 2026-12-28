import pytest
from page import PAGE

import http.client
import io
import json
import threading
import time
from http.server import ThreadingHTTPServer

import followup
from viewer import State, demo, make_handler, measure, render

PNG = b"\x89PNG"


def test_render_anisotropic_spacing():
    suv, *_ = demo()
    iso, aniso = (render(suv, "coronal", 10, 10, spacing=s) for s in ((1, 1, 1), (3, 1, 1)))
    w, h = _size_png(iso)
    assert _size_png(aniso) == (w, 3 * h)  # coupes 3 fois plus épaisses : image 3 fois plus haute


def _size_png(png):
    from PIL import Image
    return Image.open(io.BytesIO(png)).size


@pytest.mark.parametrize("view", ["axial", "coronal", "sagittal", "mip"])
def test_render_fusion_modes(view):
    suv, _, ctv = demo()
    out = [render(suv, view, 30, 10, ctv=ctv, mode=m) for m in ("pet", "ct", "fusion")]
    assert all(o.startswith(PNG) for o in out)
    assert len(set(out)) == (1 if view == "mip" else 3)  # le MIP reste TEP ; les coupes suivent le mode


def test_render_zoom_box_keeps_size_and_png():
    suv, *_ = demo()
    full = render(suv, "axial", 30, 10)
    zoomed = render(suv, "axial", 30, 10, box=(0.4, 0.3, 0.25))
    assert zoomed.startswith(PNG) and zoomed != full
    assert zoomed[16:24] == full[16:24]  # même largeur/hauteur de sortie (en-tête IHDR)


def test_measure_demo_lesion():
    suv, spacing, _ = demo()  # sphère de rayon 5 voxels (3 mm) en (30, 30, 30)
    r = measure(suv, spacing, "axial", 30, 30.5 / 80, 30.5 / 80, 50)
    assert 28 <= r["length_mm"] <= 36 and 28 <= r["width_mm"] <= 36 and r["suv_max"] == 9


def test_measure_ct_and_missing_ct():
    suv, spacing, ctv = demo()  # CT synthétique : ellipsoïde de 40 HU dans l'air (-1000)
    r = measure(suv, spacing, "axial", 30, 0.5, 0.5, 50, ctv, "ct", 50)
    assert r["hu_ref"] == 40 and r["length_mm"] > 100 and "error" not in r
    assert measure(suv, spacing, "axial", 30, 0.5, 0.5, 50, None, "ct")["error"]


def test_render_index_clipped():
    suv, *_ = demo()
    assert render(suv, "axial", 10_000, 10) == render(suv, "axial", len(suv) - 1, 10)


def _server(state):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _get(srv, path, host=None, site="same-origin"):  # comme le navigateur ; site=None : client sans Sec-Fetch-Site
    c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
    c.request("GET", path, headers={"Host": host or f"127.0.0.1:{srv.server_port}", **({"Sec-Fetch-Site": site} if site else {})})
    r = c.getresponse()
    return r.status, r.read()


def test_img_jpg_while_scrolling_png_at_rest_and_bounded_cache(monkeypatch):
    import viewer
    monkeypatch.setattr(viewer, "CACHE_MB", 0)  # borne minimale : le cache garde 1 image, les réponses restent justes
    state = State()
    state.set(*demo())
    srv = _server(state)
    try:
        jpg = _get(srv, "/img?view=axial&i=30&vmax=10&mode=fusion&fmt=jpg")[1]
        png = _get(srv, "/img?view=axial&i=30&vmax=10&mode=fusion")[1]
        assert jpg.startswith(b"\xff\xd8") and png.startswith(PNG)
        assert _get(srv, "/img?view=axial&i=30&vmax=10&mode=fusion&fmt=jpg")[1] == jpg  # relue après éviction
    finally:
        srv.shutdown()


def test_pointthumb_png_for_three_views_clamped_and_checked():
    """Infobulle « = L2 ? » : vignette de la séance affichée en un voxel, dans chaque plan ; voxel hors volume ramené au bord."""
    state = State()
    state.set(*demo())
    srv = _server(state)
    try:
        for v in ("axial", "coronal", "sagittal"):
            s, body = _get(srv, f"/pointthumb?c=30,40,40&view={v}&vmax=8")
            assert s == 200 and body.startswith(PNG)
        assert _get(srv, "/pointthumb?c=9999,-5,40&view=axial")[0] == 200
        assert _get(srv, "/pointthumb?c=30,40,40&view=oblique")[0] == 400
    finally:
        srv.shutdown()


def test_routes_before_and_after_loading_and_host_check():
    state = State()
    srv = _server(state)
    try:
        assert json.loads(_get(srv, "/info")[1])["loaded"] is False
        assert _get(srv, "/img?view=axial&i=0&vmax=10")[0] == 503
        assert _get(srv, "/lesions?thr=2.5")[0] == 503
        state.set(*demo())
        assert json.loads(_get(srv, "/info")[1])["loaded"] is True
        assert _get(srv, "/img?view=axial&i=3&vmax=10")[0] == 200
        assert _get(srv, "/info", host="evil.example")[0] == 403  # anti DNS-rebinding
        assert _get(srv, "/open?folder=/chemin/inexistant")[0] == 400
    finally:
        srv.shutdown()


def test_public_host_only_if_listed_and_behind_access(monkeypatch):
    """Tunnel : le nom public n'est accepté que s'il est dans PETSCAN_HOSTS et que Cloudflare Access a posé son jeton."""
    import viewer
    srv = _server(State())

    def get(host, **h):
        c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
        c.request("GET", "/info", headers={"Host": host, "Sec-Fetch-Site": "same-origin", **h})
        r = c.getresponse()
        r.read()
        return r.status

    try:
        jwt = {"Cf-Access-Jwt-Assertion": "x.y.z"}
        assert get("scan.example.org", **jwt) == 403  # pas de nom public par défaut
        monkeypatch.setattr(viewer, "HOSTS", ("scan.example.org",))
        assert get("scan.example.org") == 403  # Access pas en place : refusé
        assert get("scan.example.org", **jwt) == 200
        assert get("evil.example", **jwt) == 403
        assert get(f"127.0.0.1:{srv.server_port}") == 200  # l'accès local reste sans condition
        assert get(f"127.0.0.1:{srv.server_port}", **{"Cf-Ray": "1"}) == 403  # tunnel qui réécrit Host : pas local pour autant
    finally:
        srv.shutdown()


def test_invalid_folder_keeps_current_volume(tmp_path):
    state = State()
    state.set(*demo())
    before = state.vol
    state.progress = 1.0  # reste du chargement précédent
    assert state.open(str(tmp_path))  # dossier sans DICOM
    assert state.progress is None  # la barre ne doit pas repartir à 100 %
    for _ in range(100):
        if state.status != "loading":
            break
        time.sleep(0.05)
    assert state.status == "error" and "PET" in state.message and state.progress is None
    assert state.vol is before  # l'ancien volume reste affiché


def test_render_with_organs_overlay_and_routes():
    import numpy as np
    suv, spacing, ctv = demo()
    lab = np.zeros(suv.shape, np.uint8)
    lab[20:40, 20:40, 20:40] = 3
    plain, tinted = render(suv, "axial", 30, 10, ctv=ctv), render(suv, "axial", 30, 10, ctv=ctv, labels=lab)
    assert tinted.startswith(PNG) and tinted != plain
    assert render(suv, "mip", 0, 10, ctv=ctv, labels=lab) == render(suv, "mip", 0, 10, ctv=ctv)  # pas de surcouche sur la MIP
    state = State()
    state.set(suv, spacing, ctv)
    srv = _server(state)
    try:
        assert json.loads(_get(srv, "/organs")[1])["status"] == "computing"
        state.organs = (lab, {3: {"nom": "Cœur (approx.)", "couleur": "#ff4a4a", "volume_ml": 1.0, "suv_max": 1.0, "suv_mean": 1.0, "hu_mean": 1.0}})
        assert json.loads(_get(srv, "/organs")[1])["organes"][0]["nom"] == "Cœur (approx.)"
        assert json.loads(_get(srv, "/organs")[1])["nodes"] == "computing"  # ganglions pas encore calculés : toast de la page
        state.nodes_of(state.vol, lab)
        assert json.loads(_get(srv, "/organs")[1])["nodes"] == "ready"
        assert json.loads(_get(srv, "/organ_at?view=axial&i=30&fx=0.4&fy=0.4")[1]) == {"nom": "Cœur (approx.)"}
        assert json.loads(_get(srv, "/organ_at?view=axial&i=30&fx=0.02&fy=0.02")[1]) == {}
        assert _get(srv, "/img?view=axial&i=30&vmax=10&organs=1")[0] == 200
    finally:
        srv.shutdown()


def test_mip_projection_matches_volume_rotation():
    import numpy as np
    from scipy import ndimage
    from viewer import mip_frames
    suv, *_ = demo()
    sub = suv[:, ::2, ::2]
    for a, img in mip_frames(sub, [40, 90, 200]):
        ref = ndimage.rotate(sub, a, axes=(1, 2), reshape=False, order=1).max(axis=1)[::-1]
        assert img.shape == ref.shape
        assert np.corrcoef(img.ravel(), ref.ravel())[0, 1] > 0.97  # plus proche voisin contre interpolation linéaire
        assert abs(float(img.max()) - float(ref.max())) <= 0.35 * float(ref.max())  # même pic à ±1 pixel près


def test_mip_frames_keep_peak_value():
    import numpy as np
    from viewer import mip_frames
    sub = np.zeros((10, 12, 12), np.float32)
    sub[5, 6, 6] = 7.34
    sub[5, 6, 7] = 7.341  # presque égal : l'ordre peut s'inverser, l'écart reste ≤ 0,01
    frames = list(mip_frames(sub, [0, 90, 180]))
    assert [a for a, _ in frames] == [0, 90, 180]  # ordre conservé
    for _, img in frames:
        assert abs(float(img.max()) - 7.341) <= 0.01


def test_rotating_mip_frames_routes_and_measure():
    from petscan import n_workers
    suv, spacing, ctv = demo()
    state = State()
    state.set(suv, spacing, ctv)
    for _ in range(200):  # calcul en arrière-plan
        if state.mips is not None and len(state.mips) == 35:
            break
        time.sleep(0.05)
    assert len(state.mips) == 35 and state.mip_frame(0) is None and state.mip_frame(94).shape == (60, 80 if n_workers() > 1 else 40)  # pleine résolution
    srv = _server(state)
    try:
        assert json.loads(_get(srv, "/mips")[1]) == {"ready": 36, "total": 36}
        assert _get(srv, "/img?view=mip&i=90&vmax=10")[0] == 200 and _get(srv, "/img?view=mip&i=0&vmax=10")[0] == 200
        r = json.loads(_get(srv, "/measure?view=mip&i=90&fx=0.5&fy=0.5&pct=50")[1])
        assert "error" not in r and r["length_mm"] > 0
        assert _get(srv, "/ctseries?uid=inconnue")[0] == 400
    finally:
        srv.shutdown()


def test_compare_modes_lesions_status_and_measure():
    suv, spacing, ctv = demo()
    state = State()
    state.set(suv, spacing, ctv)
    srv = _server(state)
    try:
        assert json.loads(_get(srv, "/cstatus")[1])["ready"] is False
    finally:
        srv.shutdown()
    state.cmp = {"suv": suv * 0.5, "ctv": ctv, "patient": {"Date de l'examen": "04/09/2026"}, "folder": "b",
                 "shift": (1, 0, 0), "score": 0.7}  # séance B : moitié moins de captation, déjà recalée
    srv = _server(state)
    try:
        imgs = {m: _get(srv, f"/img?view=axial&i=30&vmax=10&mode=fusion&cmp={m}&split=0.5")[1] for m in ("a", "b", "swipe", "diff")}
        assert all(v.startswith(PNG) for v in imgs.values()) and len(set(imgs.values())) == 4  # 4 rendus différents
        assert _get(srv, "/img?view=mip&i=90&vmax=10&cmp=diff")[0] == 200   # MIP de face en comparaison
        assert _get(srv, "/img?view=axial&i=30&vmax=10&cmp=nimporte")[0] == 400
        les = json.loads(_get(srv, "/lesions?thr=4")[1])
        assert les[0]["suv_b"] == 4.5 and abs(les[0]["delta_pct"] - 100) < 1e-6     # 9 contre 4,5 : +100 %
        cs = json.loads(_get(srv, "/cstatus")[1])
        assert cs["ready"] and cs["date_b"] == "04/09/2026" and cs["shift_mm"] == [3.0, 0.0, 0.0] and cs["score"] == 0.7
        r = json.loads(_get(srv, "/measure?view=axial&i=30&fx=0.5&fy=0.5&pct=50&cmp=b")[1])
        assert r["suv_max"] <= 4.6                                                  # mesurée sur B, pas sur A
        assert _get(srv, "/compare?folder=/dossier/inexistant")[0] == 400
    finally:
        srv.shutdown()


def test_manual_offsets_slice_semantics_lesions_and_routes():
    import numpy as np
    from compare import shift_volume
    from viewer import _add_b, _slice_off
    rng = np.random.default_rng(1)
    vol = rng.random((12, 20, 24)).astype(np.float32)
    off = (2, -3, 4)
    for view, i in (("axial", 5), ("coronal", 9), ("sagittal", 11)):  # même convention que shift_volume, sans copier le volume
        ref = shift_volume(vol, off, vol.shape, 0.0)
        from viewer import _slice
        assert np.array_equal(_slice_off(vol, view, i, off), _slice(ref, view, i)), view
    off_mip = (2, 0, 4)  # le MIP se projette selon y : le décalage en y ne change que les bords, il est ignoré
    assert np.array_equal(_slice_off(vol, "mip", 0, off_mip), np.max(shift_volume(vol, off_mip, vol.shape, 0.0), axis=1)[::-1])
    assert (_slice_off(vol, "axial", 11, (5, 0, 0)) == 0).all()  # coupe décalée hors du volume : remplie
    # lésions : le point de B correspondant au pic de A est p + rel
    b = np.ones((30, 30, 30), np.float32)  # fond : fixation faible partout dans le champ
    b[20, 15, 15] = 8
    les = [{"peak": [10, 15, 15], "suv_max": 4.0}]
    assert _add_b([dict(l) for l in les], b, (2, 2, 2), radius_mm=2)[0]["suv_b"] == 1          # sans décalage : rien que le fond en B
    assert _add_b([dict(l) for l in les], b, (2, 2, 2), radius_mm=2, rel=(10, 0, 0))[0]["suv_b"] == 8
    assert _add_b([dict(l) for l in les], b, (2, 2, 2), radius_mm=2, rel=(-40, 0, 0))[0]["suv_b"] is None  # fenêtre hors volume
    suv, spacing, ctv = demo()
    state = State()
    state.set(suv, spacing, ctv)
    srv = _server(state)
    try:
        a = _get(srv, "/img?view=axial&i=30&vmax=10&mode=pet")[1]
        assert _get(srv, "/img?view=axial&i=30&vmax=10&mode=pet&oa=0,5,0")[1] != a          # A décalée : image différente
        assert _get(srv, "/img?view=axial&i=30&vmax=10&mode=pet&ob=0,5,0")[1] == a          # B seule ne change pas A
        assert _get(srv, "/img?view=axial&i=30&vmax=10&oa=1,2")[0] == 400                    # décalage mal formé
        assert _get(srv, "/img?view=axial&i=30&vmax=10&oa=999,0,0")[0] == 400                # hors bornes
        r = json.loads(_get(srv, "/measure?view=axial&i=30&fx=0.5&fy=0.5&pct=50&oa=0,0,0")[1])
        assert "error" not in r
    finally:
        srv.shutdown()


def test_lesion_organ_location_dans_pres_de_loin_et_absence():
    import numpy as np
    from viewer import _organ_at_peak
    spacing = (3.0, 2.0, 2.0)  # z anisotrope : la distance doit être calculée en mm
    suv = np.zeros((40, 40, 40), np.float32)
    lab = np.zeros(suv.shape, np.uint8)
    peaks = {"dans": (10, 10, 10), "pres": (20, 10, 10), "loin": (30, 30, 30), "bord": (5, 30, 30)}
    for p in peaks.values():
        suv[p] = 5.0
    lab[9:12, 9:12, 9:12] = 4      # Foie : contient le pic « dans »
    lab[20, 10, 16] = 6            # Rein droit : 6 voxels en x = 12 mm du pic « près de » (hors de la marge retirée de 10 mm)
    lab[20, 10, 11] = 10           # squelette à 2 mm : ignoré (trop répandu)
    lab[31, 30, 30] = 10           # squelette à 3 mm du pic « loin » : ignoré
    lab[30, 30, 38] = 9            # Cerveau à 8 voxels en x = 16 mm : trop loin
    lab[10, 30, 30] = 5            # Rate à 5 voxels en z = 15 mm : limite incluse
    assert _organ_at_peak(lab, spacing, peaks["dans"]) == "dans Foie"
    assert _organ_at_peak(lab, spacing, peaks["pres"]) == "près de Rein droit"
    assert _organ_at_peak(lab, spacing, peaks["loin"]) is None
    assert _organ_at_peak(lab, spacing, peaks["bord"]) == "près de Rate"
    state = State()
    state.set(suv, spacing, None)
    srv = _server(state)
    try:
        les = json.loads(_get(srv, "/lesions?thr=2.5")[1])
        assert len(les) == 4 and all("organe" not in l for l in les)      # organes pas encore calculés : champ absent
        state.organs = (lab, {})
        state.cmp = {"suv": suv * 0.5, "ctv": None, "patient": {}, "folder": "b", "shift": (0, 0, 0), "score": None}
        les = {tuple(l["peak"]): l for l in json.loads(_get(srv, "/lesions?thr=2.5")[1])}
        assert les[peaks["dans"]]["organe"] == "dans Foie"
        assert les[peaks["pres"]]["organe"] == "près de Rein droit"
        assert les[peaks["loin"]]["organe"] is None
        assert les[peaks["bord"]]["organe"] == "près de Rate"
        assert les[peaks["pres"]]["suv_max"] == 5.0 and les[peaks["pres"]]["suv_b"] == 2.5  # champs existants intacts
    finally:
        srv.shutdown()


def test_percist_route_sul_fallback_and_lesion_fields():
    from petscan import sul_info
    from test_petscan import _phantom
    suv, sp, lab = _phantom()
    state = State()
    state.set(*demo())
    srv = _server(state)
    try:
        p = json.loads(_get(srv, "/percist")[1])   # démo : pas de taille ni de sexe -> repli SUV poids, signalé
        assert p["sul"] is False and p["factor"] == 1.0 and p["ref"] is None and p["computing"] is True
        state.set(suv, sp, None, sul=sul_info(80, 1.80, "M"))
        p = json.loads(_get(srv, "/percist")[1])
        assert p["sul"] is True and p["ref"] is None and "pas de CT" in p["ref_msg"]
        les = json.loads(_get(srv, "/lesions?thr=2.5")[1])
        assert all("sul_peak" in l and "physio" not in l for l in les)    # organes pas encore calculés
        assert "error" in json.loads(_get(srv, "/lesions?thr=percist")[1])  # pas de référence foie : seuil PERCIST refusé
        state.organs = (lab, {})
        ref = json.loads(_get(srv, "/percist")[1])["ref"]
        assert ref["seuil_suv"] == pytest.approx(ref["seuil"] / state.sul["factor"])   # SUL -> SUV
        lp = json.loads(_get(srv, "/lesions?thr=percist")[1])
        assert lp == json.loads(_get(srv, f"/lesions?thr={ref['seuil_suv']!r}")[1]) and min(l["suv_max"] for l in lp) >= ref["seuil_suv"]
        p = json.loads(_get(srv, "/percist")[1])
        assert p["ref"]["mean"] == pytest.approx(2.0 * p["factor"]) and p["ref_msg"] == ""
        assert p["pool"] is None                                          # pas d'aorte segmentée
        state.organs = ((lab + 7 * (lab == 4)).astype(lab.dtype), {})   # le foie (4) tenu pour l'aorte (11)
        assert json.loads(_get(srv, "/percist")[1])["pool"]["mean"] == pytest.approx(2.0 * p["factor"], rel=0.05)
        les = json.loads(_get(srv, "/lesions?thr=2.5")[1])
        assert isinstance(les, list) and next(l for l in les if l["suv_max"] == 5.0)["physio"] == "Vessie"
        assert les[0]["sul_max"] == pytest.approx(les[0]["suv_max"] * p["factor"])
    finally:
        srv.shutdown()


def test_autoalign_route_global_local_and_errors():
    import numpy as np
    from compare import shift_volume
    from test_compare import phantom
    ct = phantom()
    suv = np.ones(ct.shape, np.float32)
    true_e = (2, -4, 6)  # B décalée de true_e : b[x + e] = a[x]
    b_ct = shift_volume(ct, tuple(-v for v in true_e), ct.shape, -1000)
    state = State()
    state.set(suv, (4.0, 4.0, 4.0), ct)
    srv = _server(state)
    try:
        assert "error" in json.loads(_get(srv, "/autoalign?scope=global")[1])        # pas de séance B
        state.cmp = {"suv": suv, "ctv": b_ct, "patient": {}, "folder": "b", "shift": (0, 0, 0), "score": None}
        g = json.loads(_get(srv, "/autoalign?scope=global")[1])
        assert all(abs(x - w) <= 3 for x, w in zip(g["e"], true_e)) and g["score"] > 0.5, g   # pas de 3 voxels
        loc = json.loads(_get(srv, "/autoalign?scope=local&c=40,45,45")[1])
        assert loc["e"] == list(true_e) and loc["ob"] == list(true_e), loc                  # au voxel près
        # en repartant d'un décalage déjà correct : résidu nul
        again = json.loads(_get(srv, "/autoalign?scope=local&c=40,45,45&ob=2,-4,6")[1])
        assert again["e"] == [0, 0, 0] and again["ob"] == [2, -4, 6]
        assert _get(srv, "/autoalign?scope=local&c=1,2")[0] == 400                          # centre mal formé
        assert _get(srv, "/autoalign?scope=local&c=500,45,45")[0] == 200                    # coupe > 400 : un centre n'est pas un décalage
    finally:
        srv.shutdown()


def test_android_env_index_and_config(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys
    page = tmp_path / "index.html"
    page.write_bytes(b"<p>page android</p>")
    monkeypatch.setenv("PETSCAN_INDEX", str(page))
    srv = _server(State())
    try:
        assert _get(srv, "/") == (200, b"<p>page android</p>")  # PETSCAN_INDEX prioritaire
    finally:
        srv.shutdown()
    cfg = tmp_path / "cfg.json"  # PETSCAN_CONFIG : lu à l'import, d'où un processus à part ; le dossier de données est à côté
    out = subprocess.run([sys.executable, "-c", "import store; print(store.DIR)"], env={**os.environ, "PETSCAN_CONFIG": str(cfg)}, capture_output=True, text=True)
    assert out.stdout.strip() == str(tmp_path / "netscan"), out.stderr


def _post(srv, path, obj, site="same-origin"):
    c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
    h = {"Host": f"127.0.0.1:{srv.server_port}", "Content-Type": "application/json", **({"Sec-Fetch-Site": site} if site else {})}
    c.request("POST", path, body=json.dumps(obj), headers=h)
    r = c.getresponse()
    return json.loads(r.read()) if r.status != 403 else 403


def _session(d, lesion_suv, extra=None):
    """Séance synthétique décalée de d voxels (b[x + d] = a[x]) : CT, organes (vessie pleine d'urine), lésions."""
    import numpy as np
    from compare import shift_volume
    from test_compare import phantom
    ct = phantom()
    z, y, x = np.mgrid[:80, :90, :90]
    ball = lambda c, r: (z - c[0]) ** 2 + (y - c[1]) ** 2 + (x - c[2]) ** 2 <= r * r
    suv = np.ones(ct.shape, np.float32)
    lab = np.zeros(ct.shape, np.uint8)
    lab[ball((20, 45, 55), 5)] = 8                     # vessie, urine SUV 50
    suv[lab == 8] = 50
    suv[ball((40, 45, 30), 3)] = 0.8 * lesion_suv     # L1 : pic au centre
    suv[40, 45, 30] = lesion_suv
    suv[ball((20, 45, 62), 2)] = 5.0                   # L2 collée à la vessie
    suv[20, 45, 62] = 5.5
    if extra:
        suv[ball(extra, 2)] = 6.0                      # nouvelle fixation
    back = tuple(-v for v in d)
    return (shift_volume(suv, back, ct.shape, 1.0), shift_volume(ct, back, ct.shape, -1000), shift_volume(lab, back, ct.shape, 0))


def test_reference_map_follow_three_dates_excretion_new_fixation_and_deletion():
    import store
    sp = (2.0, 2.0, 2.0)
    pat = lambda date: {"Nom": "Fantôme TEST", "Identifiant": "PH-0001", "Naissance": "01/01/1950", "Date de l'examen": date}
    state = State()
    srv = _server(state)
    try:
        suv, ct, lab = _session((0, 0, 0), 8.0)
        state.set(suv, sp, ct, pat("01/04/2026"), "refA")
        assert "error" in _post(srv, "/ref/define", {"lesions": [{"vox": [40, 45, 30]}]})   # organes pas encore calculés
        state.organs = (lab, {})
        assert json.loads(_get(srv, "/refs")[1]) == {"current": None, "refs": []}
        key = _post(srv, "/ref/define", {"lesions": [{"vox": [40, 45, 30], "name": "rate"}, {"vox": [20, 45, 62]}]})["key"]
        assert _post(srv, "/ref/define", {"lesions": []}) == {"exists": True}      # pas d'écrasement sans confirmation
        assert json.loads(_get(srv, "/refs")[1])["current"] == key
        ct_ref = ct
        for d, date, v, extra in (((3, -4, 5), "01/07/2026", 6.0, (60, 30, 45)), ((-2, 3, -4), "01/09/2026", 4.0, None)):
            suv, ct, lab = _session(d, v, extra)
            state.set(suv, sp, ct, pat(date), "autre")
            state.organs, state._refct = (lab, {}), ("refA", ct_ref)   # CT de référence déjà relu
            f = json.loads(_get(srv, f"/follow?key={key}&thr=3")[1])
            l1, l2 = f["rows"]["L1"], f["rows"]["L2"]
            assert l1["peak"] == [40 + d[0], 45 + d[1], 30 + d[2]] and l1["suv_max"] == v, f        # recalage, lésion retrouvée
            assert l1["flags"] == [] and "excrétion possible" in l2["flags"] and l2["suv_max"] == 5.5  # urine écartée, lésion gardée
            assert f["score"] > 0.5 and f["method"].startswith("squelette") and f["warning"] is None  # même grille
            news = [n["peak"] for n in f["new"]]   # boule uniforme de rayon 2 : pic n'importe où dedans
            assert f["new_total"] == len(news) and all("pertinence" in n for n in f["new"])
            assert len(news) == bool(extra) and all(max(abs(a - b - c) for a, b, c in zip(n, extra, d)) <= 2 for n in news), news
            assert _post(srv, "/ref/record", {"key": key}) == {"ok": True}
        assert _post(srv, "/ref/update", {"key": key, "op": "add", "vox": [40, 45, 30]})["ok"]   # ajout au point courant
        assert _post(srv, "/ref/update", {"key": key, "op": "name", "id": "L2", "value": " "})["ok"]   # nom effacé : retour à l'identifiant
        assert json.loads(_get(srv, f"/ref?key={key}")[1])["lesions"][1]["name"] == "L2"
        assert _post(srv, "/ref/update", {"key": key, "op": "name", "id": "L2", "value": "vessie ?"})["ok"]
        m = json.loads(_get(srv, f"/ref?key={key}")[1])
        assert m["dates_sorted"] == ["01/04/2026", "01/07/2026", "01/09/2026"] and "folder" not in m and m["folder_name"] == "refA"
        assert [m["dates"][d]["values"]["L1"]["suv_max"] for d in m["dates_sorted"]] == [8.0, 6.0, 4.0]
        assert [l["name"] for l in m["lesions"]] == ["rate", "vessie ?", "L3"] and max(abs(a - b) for a, b in zip(m["lesions"][2]["vox"], [42, 42, 34])) <= 1  # recalage global seul : ±1 voxel
        assert all(m["dates"][d]["unit"] == "SUV" and "acq" in m["dates"][d] for d in m["dates_sorted"])  # conditions par date
        a = json.loads(_get(srv, f"/avis?key={key}")[1])  # PERCIST sur les mesures réelles : L1 8 → 6 → 4, L2 (urine) exclue,
        d = a["details"]                                   # L3 retenue le 01/09 = nouvelle lésion
        assert [x["statut"] for x in d] == ["MMS", "PMP"] and d[1]["nouvelles"] == ["L3"], a
        assert [(s["de"], s["a"]) for s in a["sequence"]] == [("01/04/2026", "01/07/2026"), ("01/07/2026", "01/09/2026")] and a["derniere"]["a"] == "01/09/2026"
        r = _post(srv, "/ref/update", {"key": key, "op": "add", "vox": [40, 45, 30], "pending": True})   # plus de statut « à valider » : ignoré
        m = json.loads(_get(srv, f"/ref?key={key}")[1])
        assert r["ok"] and m["lesions"][-1]["status"] == "valide"
        assert m["lesions"][-1]["seen"] == {"01/09/2026": [40, 45, 30]}   # voxel exact de la séance d'ajout : vignette fidèle
        assert m["lesions"][-1]["pic"] == {"01/09/2026": r["measure"]["peak"]}   # et pic mesuré autour : valeur lue par la liste des séances
        assert _post(srv, "/ref/update", {"key": key, "op": "remove", "id": m["lesions"][-1]["id"]})["ok"]
        assert d[0]["exclues"] == ["vessie ? (excrétion possible)"] and d[1]["cible"] == ["rate", 4.0]
        assert all("ct" in m["dates"][x]["values"]["L1"] for x in m["dates_sorted"])          # diamètre CT enregistré par date
        assert _post(srv, "/ref/update", {"key": key, "op": "ganglion", "id": "L1", "value": True})["ok"]
        assert _post(srv, "/ref/update", {"key": key, "op": "pe_non_cible", "date": "01/07/2026", "value": True})["ok"]
        assert _post(srv, "/ref/update", {"key": key, "op": "method", "cancer": "general", "methode": "recist11"})["ok"]
        a = json.loads(_get(srv, f"/avis?key={key}")[1])
        assert a["methode"] == "RECIST 1.1" and a["tableau"]["colonnes"][0] == "Cible" and a["details"][0]["statut"] == "PE", a
        assert json.loads(_get(srv, f"/ref?key={key}")[1])["lesions"][0]["ganglion"] is True
        raw = (store.DIR / "patients" / f"{key}.json").read_text(encoding="utf-8")
        assert "PH-0001" not in raw and "Fantôme" not in raw and "1950" not in raw
        assert _get(srv, f"/data/delete?what=patient&key={key}")[0] == 400                      # confirmation exigée
        assert _post(srv, "/ref/record", {"key": key}, site="cross-site") == 403
        c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
        c.request("GET", f"/data/delete?what=all&confirm=1", headers={"Host": f"127.0.0.1:{srv.server_port}", "Sec-Fetch-Site": "cross-site"})
        assert c.getresponse().status == 403                                                      # route qui change l'état
        assert json.loads(_get(srv, "/data")[1])["patients"] == 1
        assert json.loads(_get(srv, f"/data/delete?what=patient&key={key}&confirm=1")[1]) == {"deleted": 1}
        assert json.loads(_get(srv, "/data")[1])["patients"] == 0
    finally:
        srv.shutdown()


def _mm_session(sp, d_mm, nz_mm, c_mm):
    """Séance synthétique définie en mm, échantillonnée à l'espacement sp : objet décalé de d_mm (b[p + d] = a[p]).
    CT : corps cylindrique et squelette asymétrique ; TEP : gaussienne (σ 6 mm, pic 8) centrée en c_mm + d_mm."""
    import numpy as np
    z, y, x = (np.arange(int(n // s)).reshape([-1 if i == a else 1 for i in range(3)]) * s - d
               for a, (n, s, d) in enumerate(zip((nz_mm, 180, 180), sp, d_mm)))
    shape = np.broadcast(z, y, x).shape
    ell = lambda c, r: np.broadcast_to(sum(((v - ci) / ri) ** 2 for v, ci, ri in zip((z, y, x), c, r)) <= 1, shape)
    ct = np.full(shape, -1000, np.int16)
    ct[np.broadcast_to((y - 90) ** 2 + (x - 90) ** 2 <= 64 ** 2, shape)] = 40
    ct[np.broadcast_to(((y - 124) ** 2 + (x - 90) ** 2 <= 12 ** 2) & (z >= 0) & (z < 160), shape)] = 500   # colonne
    ct[ell((60, 80, 44), (10, 8, 20))] = 500                                                                # côtes
    ct[ell((110, 80, 140), (10, 8, 20))] = 500
    suv = (1 + 7 * np.exp(-sum((v - c) ** 2 for v, c in zip((z, y, x), c_mm)) / 72)).astype(np.float32)
    return suv, ct


def test_follow_across_grid_spacings_resamples_reference_ct():
    """Référence à 2 mm, séance suivante à 2,5 mm, décalée et de couverture plus longue : lésion retrouvée, SUVmax < 5 %."""
    import numpy as np
    from compare import resample, same_grid
    sp_a, sp_b, c, d = (2.0, 2.0, 2.0), (2.5, 2.5, 2.5), (80.0, 70.0, 100.0), (10.0, -10.0, 5.0)
    pat = lambda date: {"Identifiant": "PH-0002", "Naissance": "01/01/1960", "Date de l'examen": date}
    state = State()
    srv = _server(state)
    try:
        suv, ct = _mm_session(sp_a, (0, 0, 0), 160, c)
        state.set(suv, sp_a, ct, pat("01/04/2026"), "refA")
        state.organs = (np.zeros(ct.shape, np.uint8), {})
        key = _post(srv, "/ref/define", {"lesions": [{"vox": [round(v / s) for v, s in zip(c, sp_a)]}]})["key"]
        ref = json.loads(_get(srv, f"/ref?key={key}")[1])["dates"]["01/04/2026"]["values"]["L1"]["suv_max"]
        ct_a = ct
        suv, ct = _mm_session(sp_b, d, 200, c)
        state.set(suv, sp_b, ct, pat("01/07/2026"), "autre")
        state.organs, state._refct = (np.zeros(ct.shape, np.uint8), {}), ("refA", ct_a)
        f = json.loads(_get(srv, f"/follow?key={key}")[1])
        r = f["rows"]["L1"]
        want = [(a + b) / s for a, b, s in zip(c, d, sp_b)]
        assert max(abs(p - w) for p, w in zip(r["peak"], want)) <= 1, (r["peak"], want, f)
        assert abs(r["suv_max"] - ref) / ref < 0.05 and f["score"] > 0.5 and f["method"].startswith("squelette"), f
        assert "2,00 × 2,00 × 2,00 → 2,50 × 2,50 × 2,50" in f["warning"]
        a = json.loads(_get(srv, f"/avis?key={key}")[1])   # séance affichée non enregistrée : contrôle de grille appliqué
        assert a["details"][-1]["provisoire"] and any(w.startswith("01/07/2026 : grille différente") for w in a["avertissements"]), a
        assert f["rigid"]["applied"] is False and f["rigid"]["after"] >= f["rigid"]["before"] - 0.01, f["rigid"]  # translation pure : inchangé
        assert _post(srv, "/ref/record", {"key": key}) == {"ok": True}
        assert _post(srv, "/ref/update", {"key": key, "op": "pe_non_cible", "date": "01/07/2026", "value": True})["ok"]
        assert _post(srv, "/ref/record", {"key": key}) == {"ok": True}   # remesurer garde le jugement du lecteur
        assert json.loads(_get(srv, f"/ref?key={key}")[1])["dates"]["01/07/2026"]["pe_non_cible"] is True
        moved = [r["peak"][0], r["peak"][1] + 1, r["peak"][2]]                           # « c'est L1 » / « replacer ici »
        assert _post(srv, "/ref/update", {"key": key, "op": "place", "id": "L1", "vox": moved})["measure"]["peak"] == moved
        m = json.loads(_get(srv, f"/ref?key={key}")[1])
        assert m["lesions"][0]["seen"]["01/07/2026"] == moved and next(iter(m["lesions"][0]["seen"])) == m["ref_date"]
        assert _post(srv, "/ref/record", {"key": key}) == {"ok": True}
        assert json.loads(_get(srv, f"/ref?key={key}")[1])["dates"]["01/07/2026"]["values"]["L1"]["dist_mm"] == 0
        assert _post(srv, "/ref/update", {"key": key, "op": "add", "vox": r["peak"]})["ok"]   # ramené sur la grille de la référence
        les = json.loads(_get(srv, f"/ref?key={key}")[1])["lesions"]
        assert max(abs(a - b) for a, b in zip(les[1]["vox"], les[0]["vox"])) <= 1, les
    finally:
        srv.shutdown()
    v = np.arange(60, dtype=np.float32).reshape(3, 4, 5)
    assert same_grid((1.37,) * 3, (1.371,) * 3) and not same_grid((1.37,) * 3, (1.35,) * 3)
    assert np.array_equal(resample(v, (2, 2, 2), (2, 2, 2)), v)                        # même grille : identique
    w = resample(v, (2, 2, 2), (1, 1, 1))                                               # origine gardée, linéaire
    assert w.shape == (5, 7, 9) and w[0, 0, 0] == v[0, 0, 0] and w[2, 2, 2] == v[1, 1, 1]
    assert w[1, 0, 0] == (v[0, 0, 0] + v[1, 0, 0]) / 2


def test_followup_pdf_route_guard_and_errors():
    import store
    from test_export_pdf import _map
    store.save_map("a" * 64, _map(3))
    state = State()
    srv = _server(state)   # aucun volume chargé : la carte suffit
    try:
        c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
        c.request("POST", "/followup.pdf", body=json.dumps({"key": "a" * 64}),
                  headers={"Host": f"127.0.0.1:{srv.server_port}", "Content-Type": "application/json"})
        r = c.getresponse()
        assert r.status == 200 and r.getheader("Content-Type") == "application/pdf" and r.read().startswith(b"%PDF")
        assert _post(srv, "/followup.pdf", {"key": "a" * 64}, site="cross-site") == 403
        assert "error" in _post(srv, "/followup.pdf", {"key": "b" * 64})
        assert "error" in _post(srv, "/followup.pdf", {})
    finally:
        srv.shutdown()


def test_thumb_crop_centered_at_edge_and_png():
    import numpy as np
    from viewer import thumb_crop, thumb_png
    suv, sp, ct = demo()
    c = thumb_crop(suv, ct, sp, [0, 79, 40], 9.0)          # pic au bord : cube complété, le pic reste au centre
    n = round(40 / 3)
    assert c["axial"][0].shape == (1, 2 * n + 1, 2 * n + 1) and c["coronal"][1].shape == (2 * n + 1, 1, 2 * n + 1)
    assert c["axial"][0][0, n, n] == suv[0, 79, 40] and c["axial"][0][0, -1, n] == 0 and c["coronal"][1][0, 0, n] == -1000
    assert thumb_png(c, "axial", 9.0).startswith(PNG) and thumb_png({**c, "coronal": (c["coronal"][0], None)}, "coronal", 9.0).startswith(PNG)


def test_thumbnails_per_lesion_and_date_routes_and_pdf():
    import viewer
    sp = (2.0, 2.0, 2.0)
    pat = lambda date: {"Identifiant": "PH-0002", "Naissance": "01/01/1950", "Date de l'examen": date}
    viewer._THUMBS.clear()
    state = State()
    srv = _server(state)
    try:
        suv, ct, lab = _session((0, 0, 0), 8.0)
        state.set(suv, sp, ct, pat("01/04/2026"), "refA")
        state.organs = (lab, {})
        key = _post(srv, "/ref/define", {"lesions": [{"vox": [40, 45, 30]}]})["key"]
        g = json.loads(_get(srv, f"/thumbs?key={key}")[1])
        # référence captée à sa création, depuis le volume affiché (suivi pas encore appliqué)
        assert g["dates"] == ["01/04/2026"] and g["have"] == {"01/04/2026": ["L1"]} and [(l["id"], l["name"]) for l in g["lesions"]] == [("L1", "L1")] and g["lesions"][0]["origine"][0] == "01/04/2026"
        assert _get(srv, f"/thumb?key={key}&lesion=L1&date=01/04/2026")[1].startswith(PNG)
        assert _post(srv, "/ref/update", {"key": key, "op": "add", "vox": [20, 45, 62]})["ok"]       # ajout à la référence : capté aussi
        assert json.loads(_get(srv, f"/thumbs?key={key}")[1])["have"] == {"01/04/2026": ["L1", "L2"]}
        assert _post(srv, "/ref/update", {"key": key, "op": "remove", "id": "L2"})["ok"]
        ct_ref = ct
        for d, date, v in (((0, 0, 0), "01/04/2026", 8.0), ((3, -4, 5), "01/07/2026", 6.0)):
            suv, ct, lab = _session(d, v)
            state.set(suv, sp, ct, pat(date), "refA")
            state.organs, state._refct = (lab, {}), ("refA", ct_ref)
            assert "rows" in json.loads(_get(srv, f"/follow?key={key}")[1])
            g = json.loads(_get(srv, f"/thumbs?key={key}")[1])
            assert g["have"][date] == ["L1"] and g["vmax"] == 8.0
        assert g["dates"] == ["01/04/2026", "01/07/2026"] and set(g["have"]) == set(g["dates"])  # la 1re date reste en mémoire
        crops = viewer.followup._thumb_grid(state, state.vol, key)["crops"]  # chaque vignette : sa date et le SUVmax de la lésion à cette date
        assert {d: (c["date"], round(c["suv_max"])) for (d, _), c in crops.items()} == {"01/04/2026": ("01/04/2026", 8), "01/07/2026": ("01/07/2026", 6)}
        for date in g["dates"]:
            for view in ("axial", "coronal"):
                s, body = _get(srv, f"/thumb?key={key}&lesion=L1&date={date}&view={view}")
                assert s == 200 and body.startswith(PNG)
        assert _get(srv, f"/thumb?key={key}&lesion=L9&date=01/04/2026")[0] == 404
        assert _get(srv, f"/thumb?key={key}&lesion=L1&date=01/04/2026&view=sagittal")[1].startswith(PNG)
        assert _get(srv, f"/thumb?key={key}&lesion=L1&date=01/04/2026&view=oblique")[0] == 404
        assert json.loads(_get(srv, "/thumbs?key=nimporte")[1])["error"]
        c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
        c.request("POST", "/followup.pdf", body=json.dumps({"key": key}), headers={"Host": f"127.0.0.1:{srv.server_port}"})
        assert c.getresponse().read().startswith(b"%PDF")
        H = make_handler(state)
        sheet = followup._thumb_sheet(state, None, key)                                          # planche du PDF
        assert [r[0] for r in sheet["rows"]] == ["L1"] and all(p.startswith(PNG) for p in sheet["rows"][0][1])
    finally:
        srv.shutdown()
@pytest.mark.parametrize("sp_b", [(2.0, 2.0, 2.0), (2.5, 2.5, 2.5)])
def test_load_compare_resamples_b_on_a_grid(monkeypatch, sp_b):
    """Séance B d'espacement différent : rééchantillonnée sur la grille de A, signalée, SUV de B lus sur sa grille native ;
    même espacement : chemin inchangé (pas d'avertissement)."""
    import numpy as np
    import viewer
    sp_a, c, d = (2.0, 2.0, 2.0), (80.0, 70.0, 100.0), (10.0, -10.0, 5.0)
    suv_a, ct_a = _mm_session(sp_a, (0, 0, 0), 160, c)
    suv_b, ct_b = _mm_session(sp_b, d, 200, c)
    suv_b[tuple(round((a + b) / s) for a, b, s in zip(c, d, sp_b))] = 9.5   # pic natif unique, lissé par l'interpolation
    monkeypatch.setattr(viewer, "load_suv", lambda folder, prog=None: (suv_b, sp_b, (0, 0, 0)))
    monkeypatch.setattr(viewer, "ct_series", lambda folder, prog=None: None)
    monkeypatch.setattr(viewer, "load_ct", lambda *a, **k: ct_b)
    monkeypatch.setattr(viewer, "read_patient_info", lambda folder: {})
    state = State()
    state.set(suv_a, sp_a, ct_a)
    state._load_compare("b", state.vol)
    cmp = state.cmp
    assert state.cmp_status == "ready" and cmp["suv"].shape == suv_a.shape and cmp["score"] > 0.5, state.cmp_message
    want = tuple(round(v / s) for v, s in zip(d, sp_a))                    # b[p + d] = a[p], en voxels de A
    assert max(abs(a - b) for a, b in zip(cmp["shift"], want)) <= 2, cmp["shift"]
    srv = _server(state)
    try:
        cs = json.loads(_get(srv, "/cstatus")[1])
        les = json.loads(_get(srv, "/lesions?thr=4")[1])
    finally:
        srv.shutdown()
    if sp_b == sp_a:
        assert cmp["warning"] is None and cmp["native"] is None and cs["warning"] is None
    else:
        assert "B rééchantillonnée de 2,50 × 2,50 × 2,50 à 2,00 × 2,00 × 2,00 mm" in cs["warning"]
        assert cmp["suv"].max() < 9.4                                      # le TEP interpolé lisse le pic...
    assert les[0]["suv_b"] == pytest.approx(9.5)                           # ...mais le tableau lit la grille native


def test_rigid_shift_moves_points_not_volume():
    from compare import rigid_matrix
    from viewer import rigid_shift
    assert rigid_shift(None, (1, -2, 3), (10, 10, 10)) == (1, -2, 3)          # pas de rotation retenue : décalage global
    rig = rigid_matrix((90, 0, 0), (0, 0, 0), (1, 1, 1), (0, 0, 0))            # 90° autour de z : (y, x) = (10, 0) -> (0, 10)
    assert rigid_shift(rig, (0, 0, 0), (5, 10, 0)) == (0, -10, 10)
    rig = rigid_matrix((0, 0, 0), (2.0, 0, 0), (2, 1, 1), (0, 0, 0))           # translation en mm -> voxels
    assert rigid_shift(rig, (0, 0, 0), (3, 3, 3)) == (1, 0, 0)


def test_index_android_save_bridge():
    """Garde-fou : dans l'appli Android, les exports passent par le pont NetScanAndroid.saveFile (pas de <a download>)."""
    from pathlib import Path
    page = PAGE
    assert "window.NetScanAndroid" in page and "NetScanAndroid.saveFile(" in page
    assert "readAsDataURL" in page
    assert page.count("await saveBlob(") == 3  # downloadPdf (/export.pdf, /followup.pdf), /data/export, fichier joint (/srs/cr)
    assert page.count("await downloadPdf(") == 2


def test_ref_define_errors_are_json(monkeypatch):
    """« Définir comme référence » : patient sans identifiant et erreur imprévue (écriture) -> message JSON lisible par la page."""
    import store
    suv, sp, ct = demo()
    state = State()
    srv = _server(state)
    try:
        state.set(suv, sp, None, {"Date de l'examen": "01/01/2026"}, "d")
        assert "Identifiant" in _post(srv, "/ref/define", {"lesions": [{"vox": [30, 30, 30]}]})["error"]
        state.set(suv, sp, None, {"Identifiant": "PH-0002", "Naissance": "01/01/1950", "Date de l'examen": "01/01/2026"}, "d")
        monkeypatch.setattr(store, "save_map", lambda *a: (_ for _ in ()).throw(OSError("disque plein")))
        r = _post(srv, "/ref/define", {"lesions": [{"vox": [30, 30, 30]}]})
        assert r["error"] and "disque" not in r["error"]   # pas de détail interne
        assert _post(srv, "/ref/define", {"lesions": [{"vox": [30, 30, 30]}]}, site="cross-site") == 403
    finally:
        srv.shutdown()


def test_index_no_native_dialogs():
    """Garde-fou : la WebView Android (sans WebChromeClient) répond Annuler à confirm() et null à prompt() sans rien
    afficher ; la page passe par ux2dConfirm / ux2dPrompt (<dialog> modal)."""
    import re
    from pathlib import Path
    page = PAGE
    code = re.sub(r"<!--.*?-->|/\*.*?\*/", "", page, flags=re.S)
    code = re.sub(r"(?<![:\"'])//[^\n]*", "", code)  # commentaires de ligne (pas les URL http://)
    assert not re.findall(r"(?<![\w$])(?:confirm|prompt|alert)\s*\(", code)
    assert "function ux2dConfirm(" in page and "function ux2dPrompt(" in page and "showModal()" in page


def _wait(cond, n=200):
    for _ in range(n):
        if cond():
            return True
        time.sleep(0.02)
    return False


def _slow_load_suv(folder, progress=None):
    """Lecture factice et lente : appelle progress entre chaque « lot », comme petscan._read_all."""
    for k in range(200):
        if progress:
            progress(k / 200)
        time.sleep(0.01)
    raise AssertionError("aurait dû être annulé")


def test_cancel_load_and_compare_keep_current_volumes(tmp_path, monkeypatch):
    import viewer
    monkeypatch.setattr(viewer, "load_suv", _slow_load_suv)
    state = State()
    state.set(*demo())
    before = state.vol
    srv = _server(state)
    try:
        assert json.loads(_get(srv, "/cancel?what=load")[1]) == {"cancelling": False}     # rien en cours : rien à annuler
        assert json.loads(_get(srv, f"/open?folder={tmp_path}")[1])["started"]
        assert _wait(lambda: state.progress is not None)                                   # progression exposée par /status
        assert _get(srv, "/cancel?what=load", site="cross-site")[0] == 403                  # route qui change l'état
        assert json.loads(_get(srv, "/cancel?what=load")[1]) == {"cancelling": True}
        assert _wait(lambda: state.status != "loading")
        s = json.loads(_get(srv, "/status")[1])
        assert s["status"] == "cancelled" and "annulé" in s["message"] and state.vol is before and s["progress"] is None
        assert json.loads(_get(srv, f"/compare?folder={tmp_path}")[1])["started"]
        assert _wait(lambda: state.cmp_progress is not None)
        assert json.loads(_get(srv, "/cancel?what=compare")[1]) == {"cancelling": True}
        assert _wait(lambda: state.cmp_status != "loading")
        cs = json.loads(_get(srv, "/cstatus")[1])
        assert cs["status"] == "cancelled" and cs["ready"] is False and state.cmp is None
        st, body = _get(srv, "/cancel?what=nimporte")
        assert st == 400 and "error" in json.loads(body)                                    # JSON, pas la page d'erreur HTML
    finally:
        srv.shutdown()


def test_follow_progress_single_run_and_cooperative_cancel(monkeypatch):
    import viewer
    from viewer import Cancelled, track
    state = State()
    state.set(*demo(), patient={"Identifiant": "PH-0002", "Naissance": "01/01/1950", "Date de l'examen": "01/01/2026"})
    state.organs = (None, {})
    monkeypatch.setattr(viewer.store, "load_map", lambda key: {"ref_date": "01/01/2026", "lesions": [], "dates": {}, "folder": None})
    srv = _server(state)
    try:
        state.ftask = {"step": "Mesure des lésions (1 sur 3)…", "progress": 0.0}        # un suivi tourne déjà
        assert json.loads(_get(srv, "/fstatus")[1]) == {"running": True, "step": "Mesure des lésions (1 sur 3)…", "progress": 0.0}
        st, body = _get(srv, "/follow?key=k")
        assert st == 409 and "déjà en cours" in json.loads(body)["error"]                    # pas de double calcul
        assert json.loads(_get(srv, "/cancel?what=follow")[1]) == {"cancelling": True}
        state.ftask = None
        seen = []

        def slow_track(*a, **kw):  # annulation demandée pendant la mesure : levée à l'étape suivante
            kw_tick = a[-1]
            kw_tick("Mesure des lésions (1 sur 2)…", 0.0)
            seen.append(json.loads(_get(srv, "/fstatus")[1]))
            state.cancel["follow"].set()
            kw_tick("Mesure des lésions (2 sur 2)…", 0.5)
            raise AssertionError("aurait dû être annulé")
        monkeypatch.setattr(followup, "track", slow_track)
        r = json.loads(_get(srv, "/follow?key=k")[1])
        assert r["cancelled"] and "annulé" in r["error"] and state.follow is None and state.ftask is None
        assert seen == [{"running": True, "step": "Mesure des lésions (1 sur 2)…", "progress": 0.0}]
    finally:
        srv.shutdown()
    # track appelle tick avant chaque lésion : un tick qui lève arrête la boucle
    m = {"lesions": [{"id": "L1", "vox": [30, 30, 30]}, {"id": "L2", "vox": [20, 50, 55]}]}
    calls = []

    def tick(step, f):
        calls.append(step)
        if len(calls) == 2:
            raise Cancelled("follow")
    suv, sp, _ = demo()
    with pytest.raises(Cancelled):
        track(m, suv, sp, tick=tick)
    assert calls == ["Mesure des lésions (1 sur 2)…", "Mesure des lésions (2 sur 2)…"]


def test_error_messages_are_json_sentences_without_paths_or_traces(tmp_path, monkeypatch):
    """Toute erreur lue par la page est du JSON : une phrase (ce qui ne va pas : que faire), sans chemin ni nom d'exception."""
    import viewer
    state = State()
    srv = _server(state)
    secret = tmp_path / "Dupont Jean"
    try:
        from urllib.parse import quote
        for path, code in (("/open?folder=" + quote(str(secret)), 400), ("/lesions?thr=2", 503)):
            st, body = _get(srv, path)
            msg = json.loads(body)["error"]
            assert st == code and " : " in msg and msg.endswith(".") and "Dupont" not in msg, (path, msg)
        st, body = _get(srv, "/info", host="evil.example")
        assert st == 403 and "127.0.0.1" in json.loads(body)["error"]                   # refus anti DNS-rebinding, en JSON aussi
        state.set(*demo())
        st, body = _get(srv, "/nimporte")
        assert st == 404 and "rechargez" in json.loads(body)["error"]
        monkeypatch.setattr(followup, "analyze", lambda *a, **k: 1 / 0)                  # erreur imprévue dans une route
        st, body = _get(srv, "/lesions?thr=2")
        assert st == 500 and "ZeroDivision" not in body.decode() and "relancez" in json.loads(body)["error"]
    finally:
        srv.shutdown()
    msg = viewer.load_error(OSError(f"[Errno 13] Permission denied: '{secret}'"))
    assert "Dupont" not in msg and "Errno" not in msg and "réessayez" in msg
    assert "série TEP" in viewer.load_error(SystemExit("Aucune série TEP (PET) dans ce dossier : choisissez…"))


def test_restart_only_on_internal_build(monkeypatch):
    import viewer
    called = []
    monkeypatch.setattr(viewer, "_restart", lambda: called.append(1))
    srv = _server(State())

    def post():
        c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
        c.request("POST", "/restart", body="{}", headers={"Host": f"127.0.0.1:{srv.server_port}", "Sec-Fetch-Site": "same-origin"})
        return c.getresponse().status

    try:
        monkeypatch.setattr(viewer, "DEV", False)  # appli packagée ou Android : route absente
        assert post() == 404 and not called
        monkeypatch.setattr(viewer, "DEV", True)
        assert post() == 200
        assert _wait(lambda: called)
        assert called == [1]
        assert _get(srv, "/info")[0] == 200  # le serveur de test répond toujours (la relance est simulée)
    finally:
        srv.shutdown()


def test_subdirs_lists_session_folders(tmp_path):
    import viewer
    (tmp_path / "a").mkdir(); (tmp_path / "a" / "f1").write_bytes(b"x")
    (tmp_path / "b" / "sous").mkdir(parents=True); (tmp_path / "b" / "sous" / "f2").write_bytes(b"x")
    (tmp_path / "vide").mkdir()
    r = viewer.subdirs(str(tmp_path))
    assert [d["name"] for d in r["dirs"]] == ["a", "b"] and r["own"] is False and r["dirs"][1]["n"] == 1  # vide ignoré, fichiers comptés au-dessous
    (tmp_path / "loose").write_bytes(b"x")
    assert viewer.subdirs(str(tmp_path))["own"] is True
    assert "error" in viewer.subdirs(str(tmp_path / "absent")) and "error" in viewer.subdirs("")


def test_subdirs_single_session_vs_batch(tmp_path):
    from pydicom.dataset import Dataset
    from dicom_synth import _save

    def dcm(path, study, date):
        path.parent.mkdir(parents=True, exist_ok=True)
        d = Dataset()
        d.StudyInstanceUID, d.StudyDate = study, date
        _save(str(path), d, "1.2.840.10008.5.1.4.1.1.2")

    import viewer
    one = tmp_path / "une"            # tep + ct du même examen : une séance
    dcm(one / "tep" / "1", "1.1", "20260101"); dcm(one / "ct" / "1", "1.1", "20260101")
    assert viewer.subdirs(str(one))["single"] is True
    lot = tmp_path / "lot"            # un sous-dossier par examen : un lot de séances
    dcm(lot / "a" / "1", "1.1", "20260101"); dcm(lot / "b" / "1", "1.2", "20260401")
    assert viewer.subdirs(str(lot))["single"] is False


def test_filtered_header_keeps_every_field_used(tmp_path):
    import pydicom
    from pydicom.dataset import Dataset
    from dicom_synth import _save
    from patient import patient_info
    from petscan import _HEADER_TAGS, _header

    path = str(tmp_path / "pet")
    d = Dataset()
    rp = Dataset()
    rp.Radiopharmaceutical, rp.RadionuclideTotalDose, rp.RadiopharmaceuticalStartTime = "FDG", "200000000", "080000"
    values = {"Modality": "PT", "SeriesInstanceUID": "1.2", "SOPInstanceUID": "1.2.3", "ImagePositionPatient": [0, 0, 0], "ConvolutionKernel": "STANDARD",
              "SeriesDescription": "s", "AcquisitionTime": "090000", "PatientName": "TEST^Fictif", "PatientID": "X",
              "PatientBirthDate": "20000101", "PatientSex": "F", "PatientAge": "026Y", "PatientWeight": "60", "PatientSize": "1.7",
              "StudyDate": "20260101", "StudyTime": "083000", "StudyDescription": "e", "RadiopharmaceuticalInformationSequence": [rp],
              "InstitutionName": "i", "ReferringPhysicianName": "DOC^Fictif", "Manufacturer": "f", "ManufacturerModelName": "m",
              "ReconstructionMethod": "r"}
    assert set(values) == set(_HEADER_TAGS)
    for k, v in values.items():
        setattr(d, k, v)
    _save(path, d, "1.2.840.10008.5.1.4.1.1.128")
    full, slim = pydicom.dcmread(path), _header(path)
    assert patient_info([slim]) == patient_info([full]) and len(patient_info([slim])) == 19  # tous les libellés présents
    assert all(slim.get(k) == full.get(k) for k in _HEADER_TAGS)


def test_session_root_is_parent_holding_pet_and_ct(tmp_path):
    import viewer
    from pydicom.dataset import Dataset
    from dicom_synth import _save

    def dcm(path, study, date="20260101"):
        path.parent.mkdir(parents=True, exist_ok=True)
        d = Dataset()
        d.StudyInstanceUID, d.StudyDate = study, date
        _save(str(path), d, "1.2.840.10008.5.1.4.1.1.2")

    dcm(tmp_path / "ex" / "tep" / "1", "1.1"); dcm(tmp_path / "ex" / "ct" / "1", "1.1")
    dcm(tmp_path / "ex" / ".netscan_cache" / "1", "9.9")  # le cache disque n'est pas une séance et ne casse pas le regroupement
    assert viewer.session_root(str(tmp_path / "ex" / "tep")) == str(tmp_path / "ex")  # cache au niveau qui contient tep et ct
    dcm(tmp_path / "lot" / "a" / "1", "1.1"); dcm(tmp_path / "lot" / "b" / "1", "1.2", "20260201")
    assert viewer.session_root(str(tmp_path / "lot" / "a")) == str(tmp_path / "lot" / "a")  # examens différents : inchangé


def test_subdirs_groups_pet_and_ct_by_patient_and_date():
    import viewer
    studies = [("1.1", "20260101", "aaa", "CT", ("CT",)), ("1.2", "20260101", "aaa", "PT", ("PT",)),
               ("1.3", "20260401", "aaa", "PT", ("PT",)), ("1.4", "20260101", "bbb", "PT", ("PT",))]
    dirs = [{"name": n, "path": f"/x/{n}", "n": 2} for n in ("ct1", "pt1", "pt2", "autre")]
    g = viewer._groups(dirs, studies)
    assert [(x["date"], x["path"], x["separe"]) for x in g] == [
        ("20260101", "/x/pt1", True), ("20260101", "/x/autre", False), ("20260401", "/x/pt2", False)]
    assert g[0]["modalites"] == ["CT", "PT"] and g[0]["n"] == 4 and "aaa" not in str(g)  # l'identité ne sort pas


def test_subdirs_ignores_hidden_cache_and_unreadable_files(tmp_path):
    """Séance avec « .netscan_cache » (écrit en premier) et un fichier non DICOM : date et modalité lues sur le DICOM, cache non compté."""
    import viewer
    from pydicom.dataset import Dataset
    from dicom_synth import _save

    seance = tmp_path / "2025_06_19"
    (seance / ".netscan_cache").mkdir(parents=True)
    (seance / ".netscan_cache" / "x.npy").write_bytes(b"\x93NUMPY")  # le cache ne doit ni donner la date ni compter
    (seance / "tep").mkdir()
    (seance / "tep" / "0_bruit.bin").write_bytes(b"pas du DICOM")     # illisible : on passe au fichier suivant
    path = seance / "tep" / "1"
    d = Dataset()
    d.StudyInstanceUID, d.StudyDate, d.Modality = "1.1", "20250619", "PT"
    _save(str(path), d, "1.2.840.10008.5.1.4.1.1.2")

    r = viewer.subdirs(str(tmp_path))
    g = r["groupes"][0]
    assert g["date"] == "20250619" and g["modalites"] == ["PT"] and g["path"] == str(seance)
    assert r["dirs"][0]["n"] == 2  # tep/0_bruit.bin et tep/1 ; pas le fichier du cache
    # « ct/ » lu avant « tep/ » (ordre alphabétique) : un fichier par dossier de série, la séance est « TEP + CT »
    (seance / "ct").mkdir()
    d.Modality = "CT"; _save(str(seance / "ct" / "1"), d, "1.2.840.10008.5.1.4.1.1.2")
    assert viewer.subdirs(str(tmp_path))["groupes"][0]["modalites"] == ["CT", "PT"]


def test_get_routes_table_covers_data_and_mutating_routes():
    """Table de routes GET : toute route de données et toute route qui change l'état y figure (sinon 404 silencieux)."""
    import viewer
    h = make_handler(State())
    assert set(viewer.DATA_ROUTES) <= set(h.routes) | set(h.posts) and set(viewer.MUTATING_GET) <= set(h.routes)  # /ia/avis, /ia/cle : POST
    assert h.routes["/img"][1] and not h.routes["/status"][1]  # /img exige un volume, /status non


def test_thumb_png_writes_slice_suvmax_and_date_in_corners():
    """Toute vignette : n° de coupe en bas à droite, SUVmax en bas à gauche, date en haut à droite (« date ? » si inconnue) ;
    un petit recadrage (séance réduite) est agrandi avant d'écrire."""
    import io
    import numpy as np
    from PIL import Image
    from render import THUMB_PX, thumb_png
    from thumbs import thumb_crop
    img = lambda c: np.asarray(Image.open(io.BytesIO(thumb_png(c, "axial", 5.0))).convert("RGB"), int)
    suv = np.zeros((60, 60, 60), np.float32)
    crop = thumb_crop(suv, None, (2.0, 2.0, 2.0), (30, 30, 30), 1.0, "01/04/2026")
    a = img(crop)
    h, w = a.shape[:2]
    for other, (y0, x0) in (({**crop, "pos": [31, 30, 30]}, (h // 2, w // 2)), ({**crop, "suv_max": 2.5}, (h // 2, 0)),  # texte le plus long : peut dépasser un peu la moitié
                            ({**crop, "date": "02/05/2026"}, (0, w // 2)), ({**crop, "date": None}, (0, w // 2))):
        ys, xs = np.nonzero((img(other) != a).any(axis=2))
        assert len(ys) and ys.min() >= y0 and xs.min() >= x0 - w * 0.1 and ys.max() < y0 + h // 2 and xs.max() < x0 + w * 0.6, other
    small = thumb_crop(np.zeros((8, 8, 8), np.float32), None, (20.0, 20.0, 20.0), (4, 4, 4), 1.0)
    assert img(small).shape[:2] == (THUMB_PX, THUMB_PX)


def test_avatar_page_script_and_data(monkeypatch):
    """Avatar 3D : page, three.js embarqué, données binaires (en-tête JSON + volumes uint8), avec et sans CT ; 503 sans volume."""
    import numpy as np
    import viewer

    def data(srv):
        st, body = _get(srv, "/avatar/data")
        n = int.from_bytes(body[:4], "little")
        return st, json.loads(body[4:4 + n]), body[4 + n:]

    state = State()
    srv = _server(state)
    try:
        assert _get(srv, "/avatar/data")[0] == 503
        st, page = _get(srv, "/avatar")
        assert st == 200 and b"/three.module.min.js" in page
        c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
        c.request("GET", "/three.module.min.js", headers={"Host": f"127.0.0.1:{srv.server_port}"})
        r = c.getresponse()
        assert r.status == 200 and r.getheader("Content-Type").startswith("text/javascript") and b"WebGLRenderer" in r.read()
        suv, sp, ct = demo()  # 60 × 80 × 80, CT : ellipsoïde dans l'air
        state.set(suv, sp, ct)
        st, h, vols = data(srv)
        n = 60 * 80 * 80
        assert h["full"] == [60, 80, 80]
        assert st == 200 and h["shape"] == [60, 80, 80] and h["k"] == 1 and h["ct"] and h["organs"] == "computing"
        assert len(vols) == 3 * n  # TEP, CT, corps
        pet, ctr, body = (np.frombuffer(vols[i * n:(i + 1) * n], np.uint8).reshape(60, 80, 80) for i in range(3))
        assert pet[30, 30, 30] == 90 and pet[0, 0, 0] == 0 and body[30, 40, 40] == 255 and body[0, 0, 0] == 0  # hors corps effacé
        state.organs = (np.full(suv.shape, 4, np.uint8), {})
        st, h, vols = data(srv)
        assert h["organs"] == "ready" and len(vols) == 4 * n and h["organes"]["4"]["nom"] == "Foie"
        monkeypatch.setattr(viewer, "AVATAR_MAX", 32)  # facteur 3 : aucune dimension au-delà de 32
        st, h, vols = data(srv)
        assert h["k"] == 3 and h["shape"] == [20, 26, 26] and h["spacing"] == [9.0, 9.0, 9.0] and len(vols) == 4 * 20 * 26 * 26
        state.set(suv, sp, None)  # TEP seul
        st, h, vols = data(srv)
        assert not h["ct"] and h["organs"] == "unavailable" and len(vols) == 20 * 26 * 26
    finally:
        srv.shutdown()


def test_avatar_hidden_mode_user_model(tmp_path, monkeypatch):
    """Modèle facultatif du mode caché : absent = 404 (dragon intégré), présent = servi tel quel depuis le dossier de données."""
    import store
    monkeypatch.setattr(store, "DIR", tmp_path)
    srv = _server(State())
    try:
        assert _get(srv, "/dragon.stl")[0] == 404
        (tmp_path / "dragon.stl").write_bytes(b"x" * 84)
        assert _get(srv, "/dragon.stl") == (200, b"x" * 84)
    finally:
        srv.shutdown()


def test_thumbnails_same_format_whatever_the_session_grid():
    import io
    import numpy as np
    from PIL import Image
    from render import THUMB_PX, thumb_png
    from thumbs import thumb_crop
    suv = np.ones((60, 80, 80), np.float32)
    for sp in [(2.07, 1.5625, 1.5625), (3.27, 2.73, 2.73), (4.14, 3.125, 3.125), (6.21, 4.69, 4.69)]:
        for view in ("axial", "coronal"):
            png = thumb_png(thumb_crop(suv, None, sp, (30, 40, 40), 8.0), view, 8.0)
            assert Image.open(io.BytesIO(png)).size == (THUMB_PX, THUMB_PX), (sp, view)


def test_review_absent_and_merge_of_followed_lesions():
    import methods, store
    from followup import _revue
    l = {}
    _revue(l, "01/07/2026", "ok"); _revue(l, "01/07/2026", "absent")
    assert l == {"absent": ["01/07/2026"]}
    _revue(l, "01/07/2026", None)
    assert l == {}
    v = {"suv_max": 1.0, "sul_max": 1.0, "sul_peak": 0.9, "vol_ml": None, "flags": ["sous le seuil de volume"], "contact": ["Foie"],
         "ct": {"long_mm": 20.0, "short_mm": 15.0}}
    dates = {"01/07/2026": {"values": {"L1": v}}}
    out = methods.marquer_absentes([{"id": "L1", "absent": ["01/07/2026"]}], dates)["01/07/2026"]["values"]["L1"]
    from method_recist import _size
    assert out["absente"] and out["contact"] == [] and _size(out, False) == (0.0, "") and "absente" not in v
    assert store._pseudo({"lesions": [{"id": "L1", "revues": ["01/07/2026"], "absent": ["texte libre"]}]}) == \
        {"lesions": [{"id": "L1", "revues": ["01/07/2026"], "absent": []}]}


def test_review_and_merge_routes(tmp_path, monkeypatch):
    import store
    from test_followup_thumbs import _pat, _session
    monkeypatch.setattr(store, "DIR", tmp_path)
    state = State()
    srv = _server(state)
    try:
        suv, ct, lab = _session((0, 0, 0), 8.0)
        state.set(suv, (3.0, 3.0, 3.0), ct, _pat("01/04/2026"), "refA")
        state.organs = (lab, {})
        key = _post(srv, "/ref/define", {"lesions": [{"vox": [40, 45, 30]}]})["key"]
        assert _post(srv, "/ref/update", {"key": key, "op": "add", "vox": [40, 45, 32]})["ok"]
        assert _post(srv, "/ref/update", {"key": key, "op": "review", "id": "L1", "value": "absent"})["ok"]
        assert _post(srv, "/ref/update", {"key": key, "op": "merge", "id": "L1", "into": "L2"})["ok"]
        m = json.loads(_get(srv, f"/ref?key={key}")[1])
        assert [x["id"] for x in m["lesions"]] == ["L2"] and m["lesions"][0]["absent"] == ["01/04/2026"]
        assert list(m["dates"]["01/04/2026"]["values"]) == ["L2"]
        assert _post(srv, "/ref/update", {"key": key, "op": "ignore", "vox": [20, 20, 20]})["ok"]
        assert [(x["date"], x["vox"], x["verdict"]) for x in json.loads(_get(srv, f"/ref?key={key}")[1])["ignores"]] == [("01/04/2026", [20, 20, 20], "ecarter")]
        _get(srv, f"/follow?key={key}&thr=2.5")
        assert _post(srv, "/ref/record", {"key": key, "reviewed": True}) == {"ok": True}
        assert json.loads(_get(srv, f"/ref?key={key}")[1])["seances_revues"] == ["01/04/2026"]
    finally:
        srv.shutdown()


def test_work_save_then_load(tmp_path, monkeypatch):
    import shutil
    import viewer
    state = State()
    suv, spacing, ctv = demo()
    session = tmp_path / "patient" / "seance"
    session.mkdir(parents=True)
    state.set(suv, spacing, ctv, {}, str(session))
    file = tmp_path / "patient" / "essai.netscan"
    chosen = [str(file)]
    monkeypatch.setattr(viewer, "BROWSE", True)
    monkeypatch.setattr(viewer, "browse", lambda *mode: chosen[0])
    srv = _server(state)

    def post(path, obj):
        c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
        c.request("POST", path, json.dumps(obj))
        r = c.getresponse()
        return r.status, json.loads(r.read())
    try:
        assert post("/work/save", {"page": {"x": 1}}) == (200, {"name": "essai"})
        assert json.loads(file.read_text(encoding="utf-8"))["folders"] == ["seance"]
        shutil.move(str(tmp_path / "patient"), str(tmp_path / "ailleurs"))  # le dossier entier déplacé reste ouvrable
        chosen[0] = str(tmp_path / "ailleurs" / "essai.netscan")
        code, r = post("/work/load", {})
        assert code == 200 and r["page"] == {"x": 1} and r["b"] is None
        assert state.series.get(r["a"])["folder"] == str(tmp_path / "ailleurs" / "seance")
        assert str(tmp_path) not in json.dumps(r)
        work = json.loads((tmp_path / "ailleurs" / "essai.netscan").read_text(encoding="utf-8"))
        for folders, status in ((["absent"], 409), (["//serveur/partage"], 400), (["C:/x"], 400)):
            (tmp_path / "ailleurs" / "essai.netscan").write_text(json.dumps({**work, "folders": folders}), encoding="utf-8")
            assert post("/work/load", {})[0] == status and state.series.get(r["a"]) is not None
        chosen[0] = None
        assert post("/work/load", {}) == (200, {"cancelled": True})
    finally:
        srv.shutdown()


def test_work_carries_followup_to_another_device(tmp_path, monkeypatch):
    """Le suivi voyage dans le fichier ; rouvert sans boîte native (mobile) sur un appareil au sel différent, il se range sous la clé locale."""
    import viewer
    from viewer import store
    pat = {"Identifiant": "ID-1", "Naissance": "01/01/1970"}
    session = tmp_path / "patient" / "seance"
    session.mkdir(parents=True)
    state = State()
    state.set(*demo(), pat, str(session))
    carte = {"version": 1, "ref_date": "01/04/2026", "folder": str(session), "lesions": [{"id": "L1", "vox": [1, 2, 3]}], "dates": {}}
    monkeypatch.setattr(store, "DIR", tmp_path / "pc")
    k_pc = store.patient_key(pat, create=True)
    store.save_map(k_pc, carte)
    monkeypatch.setattr(viewer, "BROWSE", True)
    monkeypatch.setattr(viewer, "browse", lambda *mode: str(tmp_path / "patient" / "essai.netscan"))
    srv = _server(state)

    def post(path, obj):
        c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
        c.request("POST", path, json.dumps(obj))
        r = c.getresponse()
        return r.status, json.loads(r.read())
    try:
        assert post("/work/save", {"page": {}})[0] == 200
        assert json.loads((tmp_path / "patient" / "essai.netscan").read_text(encoding="utf-8"))["suivi"]["folder"] == 0  # jamais un chemin
        assert viewer.subdirs(str(tmp_path / "patient"))["travaux"] == ["essai.netscan"] and not viewer.subdirs(str(tmp_path / "patient"))["own"]
        monkeypatch.setattr(store, "DIR", tmp_path / "mobile")  # autre appareil : autre sel, aucune carte
        monkeypatch.setattr(viewer, "BROWSE", False)
        assert post("/work/load", {"folder": str(tmp_path / "patient"), "file": "../autre.netscan"})[0] == 400
        code, r = post("/work/load", {"folder": str(tmp_path / "patient"), "file": "essai.netscan"})
        assert code == 200 and r["suivi"] is True
        assert post("/work/suivi", {}) == (200, {"ok": True})
        k = store.patient_key(pat)
        assert k and k != k_pc and store.load_map(k) == carte
        store.save_map(k, {**carte, "lesions": []})  # travail poursuivi sur l'appareil : pas d'écrasement sans accord
        assert post("/work/load", {"folder": str(tmp_path / "patient"), "file": "essai.netscan"})[0] == 200
        assert post("/work/suivi", {}) == (200, {"conflict": True}) and store.load_map(k)["lesions"] == []
        assert post("/work/suivi", {"replace": True}) == (200, {"ok": True}) and store.load_map(k) == carte
        # mêmes boutons que sur PC, sans boîte native : la page donne le dossier (et le nom à l'enregistrement)
        d = str(tmp_path / "patient")
        state.set(*demo(), pat, str(session))
        assert post("/work/load", {"folder": d}) == (200, {"travaux": ["essai.netscan"]})
        assert post("/work/save", {"page": {"x": 2}, "folder": d, "name": "../x"})[0] == 400
        assert post("/work/save", {"page": {"x": 2}, "folder": d, "name": "essai"}) == (200, {"exists": True})
        assert post("/work/save", {"page": {"x": 2}, "folder": d, "name": "essai", "replace": True}) == (200, {"name": "essai"})
        assert post("/work/save", {"page": {"x": 3}, "folder": d, "name": "second"}) == (200, {"name": "second"})
        assert post("/work/load", {"folder": d})[1]["travaux"] == ["essai.netscan", "second.netscan"]
        assert post("/work/load", {"folder": d, "file": "essai.netscan"})[1]["page"] == {"x": 2}
    finally:
        srv.shutdown()


def test_avatar_shapes_half_local_max():
    """Avatar 3D : forme réelle d'une lésion (ici en L) à 50 % de son max, voisine disjointe effacée, couleur du SUVmax, entrées bornées."""
    import numpy as np
    from render import _lut

    suv = np.zeros((40, 40, 40), np.float32)
    suv[10:14, 10:20, 10:13] = 6.0
    suv[10:14, 10:13, 13:20] = 5.0   # second bras du L, au-dessus de 50 %
    suv[10:14, 14:16, 13:15] = 2.0   # sous 50 %
    suv[10:14, 22:24, 10:13] = 5.0   # voisine disjointe
    suv[11, 11, 11] = 8.0
    state = State()
    state.set(suv, (2.0, 2.0, 2.0), None)
    srv = _server(state)
    try:
        st, body = _get(srv, "/avatar/shapes?p=11,13,11,12;11,11,11,0;99,0,0,0&cmap=hot&vmax=16")
        n = int.from_bytes(body[:4], "little")
        heads, data = json.loads(body[4:4 + n]), body[4 + n:]
        a, b, out = heads
        assert st == 200 and a["suv_max"] == 8.0 and a == b and out["suv_max"] is None and out["shape"] is None
        assert a["couleur"] == "#%02x%02x%02x" % tuple(_lut("hot")[127])
        size = int(np.prod(a["shape"]))
        assert len(data) == 2 * size
        cube = np.frombuffer(data[:size], np.uint8).reshape(a["shape"])
        got = np.zeros(suv.shape, bool)
        got[tuple(slice(l, l + m) for l, m in zip(a["lo"], a["shape"]))] = cube >= 128
        want = suv >= 4
        want[:, 22:24] = False
        assert (got == want).all() and a["pct"] == 50
        suv[suv == 0] = 4.2  # bruit de fond au-dessus de 50 % du max : la région fuit, le seuil monte à 60 % (4,8)
        state.set(suv, (2.0, 2.0, 2.0), None)
        body = _get(srv, "/avatar/shapes?p=11,11,11,0")[1]
        n = int.from_bytes(body[:4], "little")
        (c,) = json.loads(body[4:4 + n])
        got[:] = False
        got[tuple(slice(l, l + m) for l, m in zip(c["lo"], c["shape"]))] = np.frombuffer(body[4 + n:], np.uint8).reshape(c["shape"]) >= 128
        assert c["pct"] == 60 and (got == want).all() and c["dans"] == []  # surface au seuil retenu, toujours à 128 dans le cube
        lab = np.zeros(suv.shape, np.uint8)
        lab[:, :, :13] = 4  # foie : un bras du L (4 × 10 × 3 voxels sur 204) y est, l'autre non
        state.organs = (lab, {})
        body = _get(srv, "/avatar/shapes?p=11,11,11,0")[1]
        n = int.from_bytes(body[:4], "little")
        assert json.loads(body[4:4 + n])[0]["dans"] == [["Foie", 59]]  # lésion à cheval : part dans l'organe
        for bad in ("1,2,3", "1,2,3,99", "x", ";".join(["1,1,1,0"] * 201)):
            assert _get(srv, "/avatar/shapes?p=" + bad)[0] == 400, bad
    finally:
        srv.shutdown()


def test_mutating_routes_without_fetch_metadata_check_origin_or_referer():
    """Navigateur sans Sec-Fetch-Site : Origin, sinon Referer, doit être l'adresse locale ; sans aucun des deux, pas de suppression."""
    srv = _server(State())
    here = f"http://127.0.0.1:{srv.server_port}"

    def status(method, path, **h):
        c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
        c.request(method, path, body="{}" if method == "POST" else None, headers=h)
        r = c.getresponse()
        r.read()
        return r.status
    try:
        for method, path in (("POST", "/srs/reset"), ("GET", "/cancel?what=load"), ("GET", "/data/delete?what=all&confirm=1")):
            assert status(method, path, Origin="http://evil.example") == 403, path
            assert status(method, path, Origin="null") == 403, path
            assert status(method, path, Referer="http://evil.example/127.0.0.1") == 403, path
            assert status(method, path, Origin="http://127.0.0.1:1") == 403, path                   # autre service local
            assert status(method, path, Referer=here + "/") == 200, path                            # ancienne WebView : la page elle-même
            assert status(method, path, Origin=here) == 200, path
            assert status(method, path, **{"Sec-Fetch-Site": "cross-site", "Origin": here}) == 403, path
        assert status("POST", "/srs/reset") == 200                                                  # client sans navigateur
        assert status("GET", "/data/delete?what=all&confirm=1") == 403
    finally:
        srv.shutdown()


def test_post_unexpected_error_is_json(monkeypatch):
    import viewer
    state = State()
    state.set(*demo())
    monkeypatch.setattr(viewer.store, "set_config", lambda **k: (_ for _ in ()).throw(OSError("disque plein C:/secret")))
    srv = _server(state)
    try:
        r = _post(srv, "/organs/compute?method=regles", {})
        assert "relancez" in r["error"] and "secret" not in r["error"]
    finally:
        srv.shutdown()


def test_ct_change_during_compare_and_mip_does_not_block_them(monkeypatch):
    """Autre série CT choisie pendant le chargement de B et le calcul du MIP : même TEP, les deux vont au bout."""
    import viewer
    suv, sp, ct = demo()
    state = State()
    monkeypatch.setattr(state, "_mips", lambda vol: None)     # MIP lancé à la main plus bas
    monkeypatch.setattr(state, "_organs", lambda vol, uid: None)
    state.set(suv, sp, ct)
    state.cts = {"series": {}, "origin": None, "choices": [], "uid": "1"}
    pre = {"suv": suv * 0.5, "spacing": sp, "ct": ct, "patient": {}}

    def swap(*a):
        state._swap_ct("2", ct.copy())
        return (0, 0, 0), 1.0
    monkeypatch.setattr(viewer, "estimate_shift", swap)
    gen = state.gen
    state.cmp_status = "loading"
    state._load_compare("b", state.vol, pre)
    assert state.cmp_status == "ready" and state.cmp["folder"] == "b"
    assert state.gen > gen                                     # images de l'ancienne séance B oubliées

    def frames(sub, angles):
        for k, a in enumerate(angles):
            if k == 1:
                state._swap_ct("3", ct.copy())
            yield a, suv[:, 0]
    monkeypatch.setattr(viewer, "mip_frames", frames)
    saved = []
    monkeypatch.setattr(viewer.calc_cache, "save_mips", lambda *a: saved.append(1))
    State._mips(state, state.vol)
    assert len(state.mips) == 35 and saved == [1]
    old = state.vol
    state.set(suv.copy(), sp, ct)                              # autre séance : l'ancien fil s'arrête et n'écrit rien
    State._mips(state, old)
    assert state.mips is None and saved == [1]


def test_same_study_shown_again_drops_running_compare_and_mip(monkeypatch):
    """Séance A réaffichée depuis la liste (même tableau TEP) pendant le chargement de B : B n'est pas posée ; l'ancien MIP s'arrête."""
    import viewer
    suv, sp, ct = demo()
    state = State()
    monkeypatch.setattr(state, "_mips", lambda vol: None)     # MIP lancé à la main plus bas
    state.set(suv, sp, ct)
    pre = {"suv": suv * 0.5, "spacing": sp, "ct": ct, "patient": {}}

    def again(*a):
        state.set(suv, sp, ct)
        return (0, 0, 0), 1.0
    monkeypatch.setattr(viewer, "estimate_shift", again)
    state.cmp_status = "loading"
    state._load_compare("b", state.vol, pre)
    assert state.cmp is None and state.cmp_status == "idle"

    def frames(sub, angles):
        for k, a in enumerate(angles):
            if k == 1:
                state.set(suv, sp, ct)
            yield a, suv[:, 0]
    monkeypatch.setattr(viewer, "mip_frames", frames)
    saved = []
    monkeypatch.setattr(viewer.calc_cache, "save_mips", lambda *a: saved.append(1))
    State._mips(state, state.vol)
    assert state.mips is None and saved == []


def test_failed_organ_segmentation_is_unavailable_not_computing_forever(monkeypatch):
    import viewer
    state = State()
    state.set(*demo())
    monkeypatch.setattr(viewer, "segment_organs", lambda *a, **k: 1 / 0)
    srv = _server(state)
    try:
        assert json.loads(_get(srv, "/organs")[1])["status"] == "computing"
        state._organs(state.vol, None)
        o = json.loads(_get(srv, "/organs")[1])
        assert o["status"] == o["nodes"] == "unavailable" and "impossible" in o["message"]
        p = json.loads(_get(srv, "/percist")[1])
        assert p["computing"] is False and "impossible" in p["ref_msg"]
        n = json.loads(_get(srv, "/nodes")[1])
        assert n["status"] == "unavailable" and n["error"]
        body = _get(srv, "/avatar/data")[1]
        assert json.loads(body[4:4 + int.from_bytes(body[:4], "little")])["organs"] == "unavailable"
        monkeypatch.setattr(viewer, "segment_organs", lambda suv, *a, **k: (suv.astype("uint8") * 0, {}))
        assert _post(srv, "/organs/compute?method=regles", {}) == {"ok": True}      # nouvel essai possible
        assert _wait(lambda: not state.job["running"])
        assert json.loads(_get(srv, "/organs")[1])["status"] == "ready"
        state.set(*demo())
        assert json.loads(_get(srv, "/organs")[1])["status"] == "computing"         # autre séance : échec oublié
    finally:
        srv.shutdown()


def test_image_cache_emptied_when_generation_changes(monkeypatch):
    import viewer
    calls = []
    monkeypatch.setattr(viewer, "render_study", lambda *a: calls.append(1) or b"x" * 600_000)
    monkeypatch.setattr(viewer, "CACHE_MB", 1)               
    state = State()
    state.set(*demo())
    srv = _server(state)
    cache = dict(zip(srv.RequestHandlerClass._get_img.__code__.co_freevars, srv.RequestHandlerClass._get_img.__closure__))["cached"].cell_contents
    images = dict(zip(cache.__code__.co_freevars, cache.__closure__))["cache"].cell_contents
    try:
        url = "/img?view=axial&i=30&vmax=10"
        _get(srv, url), _get(srv, url)
        assert len(calls) == 1 and len(images) == 1
        state.set(*demo())
        monkeypatch.setattr(viewer, "CACHE_MB", 1024)
        _get(srv, url)
        assert len(calls) == 2 and len(images) == 1            # l'image de la séance précédente n'est plus en mémoire
    finally:
        srv.shutdown()


def test_img_refuses_nan_and_bounds_window():
    state = State()
    state.set(*demo())
    srv = _server(state)
    try:
        for bad in ("vmax=nan", "vmax=inf", "vmax=10&x0=nan", "vmax=10&y0=nan", "vmax=10&alpha=nan", "vmax=10&split=nan", "vmax=10&z=nan"):
            assert _get(srv, "/img?view=axial&i=30&" + bad)[0] == 400, bad
        low = _get(srv, "/img?view=axial&i=30&vmax=0")
        assert low[0] == 200 and low[1] == _get(srv, "/img?view=axial&i=30&vmax=0.5")[1]
    finally:
        srv.shutdown()


def test_front_mip_projected_once_and_freed_with_its_volume():
    import gc
    import numpy as np
    import render as r
    vol = np.random.default_rng(0).random((6, 7, 8)).astype(np.float32)
    k = id(vol)
    want = vol.max(axis=1)
    assert np.array_equal(r._slice(vol, "mip", 0), want[::-1]) and r._front(vol) is r._front(vol)
    assert np.array_equal(r._slice_off(vol, "mip", 0, (1, 0, 0))[::-1][:-1], want[1:])
    del vol
    gc.collect()
    assert k not in r._FRONT


def test_organs_overlay_same_pixels_as_whole_image():
    import matplotlib.colors
    import numpy as np
    from scipy import ndimage
    from organs import ORGANS
    from render import _organs_overlay
    lab = np.zeros((40, 50), np.uint8)
    lab[0:12, 0:15], lab[10:30, 12:40], lab[35:40, 44:50], lab[20, 5], lab[33:36, 2:9] = 4, 6, 9, 5, 200   # bords, contact, pixel seul, id inconnu
    rgb = np.random.default_rng(0).random((40, 50, 3)).astype(np.float32) * 255
    want = rgb.copy()
    for oid in np.unique(lab):
        if oid in ORGANS:
            col, m = np.array(matplotlib.colors.to_rgb(ORGANS[oid][1]), np.float32) * 255, lab == oid
            want[m] = 0.72 * want[m] + 0.28 * col
            want[m & ~ndimage.binary_erosion(m, iterations=2)] = col
    assert np.array_equal(_organs_overlay(rgb.copy(), lab), want)


def test_refused_work_file_leaves_session_list_untouched(tmp_path, monkeypatch):
    """Fichier de travail abîmé ou trop long : refusé avant de vider la liste ; trop long : déjà refusé à l'enregistrement."""
    import viewer
    dirs = [f"s{k}" for k in range(viewer.SERIES_MAX + 1)]
    for d in dirs:
        (tmp_path / d).mkdir()
    file = tmp_path / "t.netscan"
    monkeypatch.setattr(viewer, "BROWSE", True)
    monkeypatch.setattr(viewer, "browse", lambda *mode: str(file))
    state = State()
    monkeypatch.setattr(state.series, "_kick", lambda: None)   # pas de lecture des dossiers vides
    kept = state.series.add(str(tmp_path / dirs[0]))
    suivi = {"ref_date": "01/04/2026", "folder": 0, "lesions": [{"id": "L1", "vox": [1, 2, 3]}], "dates": {"01/04/2026": {"values": {}}}}
    good = {"format": "netscan-travail", "recon": "", "folders": dirs[:2], "a": 0, "b": 1, "ref": None, "page": {}, "suivi": suivi}
    without = lambda d, k: {x: v for x, v in d.items() if x != k}
    bad = [{**good, "folders": dirs}, {**good, "folders": [dirs[0]] * 2}, {**good, "a": 2}, {**good, "a": None}, {**good, "a": -1}, {**good, "b": 5},
           {**good, "ref": "0"}, {**good, "page": None}, *(without(good, k) for k in ("a", "b", "ref", "page")),
           *({**good, "suivi": s} for s in (without(suivi, "ref_date"), {**suivi, "folder": 9}, {**suivi, "lesions": [{"id": "x", "vox": [1, 2, 3]}]},
                                            {**suivi, "lesions": [{"id": "L1"}]}, {**suivi, "dates": {"01/04/2026": None}}, []))]
    srv = _server(state)
    try:
        for w in bad:
            file.write_text(json.dumps(w), encoding="utf-8")
            assert "error" in _post(srv, "/work/load", {}), w
            assert [s["id"] for s in state.series.items] == [kept] and not getattr(state, "work_wait", False), w
        file.write_text(json.dumps(good), encoding="utf-8")
        r = _post(srv, "/work/load", {})
        assert [state.series.get(r[k])["folder"] for k in "ab"] == [str(tmp_path / d) for d in dirs[:2]] and r["suivi"]
        for d in dirs[2:viewer.SERIES_MAX]:
            state.series.add(str(tmp_path / d))
        state.set(*demo(), {}, str(tmp_path / dirs[-1]))        # liste pleine et séance affichée hors liste
        file.unlink()
        assert "plus de 16" in _post(srv, "/work/save", {"page": {}})["error"] and not file.exists()
    finally:
        srv.shutdown()


def test_refs_ignores_damaged_map():
    import store
    ok = {"ref_date": "01/04/2026", "lesions": [], "dates": {"01/04/2026": {"values": {}}}}
    store.save_map("a" * 64, ok)
    store.save_map("b" * 64, {"lesions": [], "dates": {}})     # sans ref_date
    srv = _server(State())
    try:
        st, body = _get(srv, "/refs")
        assert st == 200 and [r["key"] for r in json.loads(body)["refs"]] == ["a" * 64]
    finally:
        srv.shutdown()


@pytest.mark.parametrize("fin", ["erreur", "annulation"])
def test_stale_compare_failure_leaves_status_untouched(monkeypatch, fin):
    """Séance A réaffichée pendant le chargement de B, qui échoue ou est annulé ensuite : son message ne concerne plus la page."""
    import viewer
    suv, sp, ct = demo()
    state = State()
    state.set(suv, sp, ct)

    def again(*a):
        state.set(suv, sp, ct)
        state.cmp_progress = 0.2                               # chargement d'une autre séance B déjà relancé
        raise viewer.Cancelled("compare") if fin == "annulation" else RuntimeError("x")
    monkeypatch.setattr(viewer, "estimate_shift", again)
    state.cmp_status = "loading"
    state._load_compare("b", state.vol, {"suv": suv, "spacing": sp, "ct": ct, "patient": {}})
    assert (state.cmp_status, state.cmp_message, state.cmp_progress) == ("idle", "", 0.2)


def test_data_delete_reports_files_left(monkeypatch):
    import store

    def partiel(*a):
        raise OSError("2 fichier(s) non supprimé(s)")
    monkeypatch.setattr(store, "delete", partiel)
    srv = _server(State())
    try:
        st, body = _get(srv, "/data/delete?what=all&confirm=1")
        assert st == 500 and "2 fichier(s) non supprimé(s)" in json.loads(body)["error"]
    finally:
        srv.shutdown()


def test_work_save_warns_when_followup_is_left_out(tmp_path, monkeypatch):
    """Sel local illisible : le travail est enregistré, mais la page dit que le suivi des lésions n'y est pas."""
    import store
    import viewer
    pat = {"Identifiant": "ID-1", "Naissance": "01/01/1970"}
    file = tmp_path / "essai.netscan"
    (tmp_path / "seance").mkdir()
    monkeypatch.setattr(viewer, "BROWSE", True)
    monkeypatch.setattr(viewer, "browse", lambda *mode: str(file))
    state = State()
    state.set(*demo(), pat, str(tmp_path / "seance"))
    srv = _server(state)
    try:
        assert _post(srv, "/work/save", {"page": {}}) == {"name": "essai"}   # aucun suivi sur cet appareil : rien à signaler
        store.patient_key(pat, create=True)
        (store.DIR / "salt").write_bytes(b"")
        file.unlink()
        r = _post(srv, "/work/save", {"page": {}})
        assert r["name"] == "essai" and "sans le suivi" in r["avertissement"] and "error" not in r and file.exists()   # écrit : pas une erreur
    finally:
        srv.shutdown()


def test_retry_after_failed_organs_keeps_method_preference():
    """« Réessayer » après un échec n'est pas un choix de méthode : le réglage de toutes les séances ne change pas."""
    import store
    state = State()
    state.set(*demo())
    state.organs, state.org_failed = None, state.vol
    srv = _server(state)
    try:
        assert _post(srv, "/organs/compute?method=regles", {}) == {"ok": True}
        assert "org_method" not in store.config()
        assert _wait(lambda: not state.job["running"])
        assert _post(srv, "/organs/compute?method=regles", {}) == {"ok": True}
        assert store.config()["org_method"] == "regles"
    finally:
        srv.shutdown()


def test_organs_retry_is_computing_then_unavailable_again_on_failure(monkeypatch):
    import viewer
    state = State()
    state.set(*demo())
    state.org_failed, go = state.vol, threading.Event()

    def rate(*a, **k):
        go.wait(10)
        raise ValueError("x")
    monkeypatch.setattr(viewer, "segment_organs", rate)
    srv = _server(state)
    try:
        assert _post(srv, "/organs/compute?method=regles", {}) == {"ok": True}
        assert [json.loads(_get(srv, p)[1])["status"] for p in ("/organs", "/nodes")] == ["computing"] * 2
        go.set()
        assert _wait(lambda: not state.job["running"])
        o = json.loads(_get(srv, "/organs")[1])
        assert o["status"] == "unavailable" and o["message"] and o["job"]["error"]
    finally:
        go.set()
        srv.shutdown()


def test_front_shows_failed_organs_with_retry_button():
    w = PAGE[PAGE.index("async function watchOrgans("):PAGE.index("async function watchOrgJob(")]
    assert "r.message" in w and "Réessayer" in w and "computeOrgans(" in w
    d = PAGE[PAGE.index('$("ddel").onclick'):PAGE.index('say("Données supprimées.")')]
    assert "toast(r.error)" in d


def test_front_failed_organs_refresh_percist_threshold():
    w = PAGE[PAGE.index("async function watchOrgans("):PAGE.index("function orgFailed(")]
    failed = w[w.index('"unavailable"'):w.index('"ready"')]
    assert "lesions();" in failed  # sinon « Calcul du seuil PERCIST en cours » reste affiché après l'échec
