"""Liste de N séances (series.py), vue « Évolution » et garde-fous de la page. Fantômes synthétiques seulement."""
import http.client
import json
import re
import time
from pathlib import Path

import numpy as np
import pytest

import series
from compare import shift_volume
from test_compare import phantom
from test_viewer import _get, _mm_session, _post, _server, _wait
from viewer import State

PAGE = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
PNG = b"\x89PNG"
LES = (40, 45, 30)  # lésion de la référence (voxels)


def _pat(date, pid="PH-0001"):
    return {"Identifiant": pid, "Naissance": "01/01/1950", "Date de l'examen": date}


def _sess(d, v=8.0, ct=True):
    """Séance décalée de d voxels (s[p + d] = ref[p]) : squelette au CT, lésion de SUVmax v en LES + d."""
    a = phantom()
    z, y, x = np.mgrid[:80, :90, :90]
    suv = np.ones(a.shape, np.float32)
    suv[(z - LES[0]) ** 2 + (y - LES[1]) ** 2 + (x - LES[2]) ** 2 <= 9] = v
    back = tuple(-c for c in d)
    return shift_volume(suv, back, a.shape, 1.0), (shift_volume(a, back, a.shape, -1000) if ct else None)


def _idle(se, n=1500):
    assert _wait(lambda: not se.busy, n), se.task
    return se.status()


def _q(se, s, p):
    A, b = se.transform(s)
    return A @ np.asarray(p, float) + b


def test_budget_constants_and_reduction():
    assert series.SERIES_MAX * series.SESSION_BYTES <= series.SERIES_BUDGET
    k = series.factor((420, 384, 384), True)                      # examen réel : TEP + CT réduits ×2
    assert k == 2 and 2 * (210 * 192 * 192) <= series.SESSION_BYTES
    suv = np.zeros((6, 6, 6), np.float32)
    suv[3, 4, 5] = 7.04
    ct = np.full((6, 6, 6), 300, np.int16)
    q, c = series.reduce(suv, ct, 2)
    assert q.shape == (3, 3, 3) and q.max() == 70 and q[1, 2, 2] == 70   # max par bloc, pas 0,1 SUV : le pic n'est pas perdu
    assert abs(float(series._hu(c).mean()) - 300) <= series.CT_STEP


def test_sort_reference_alignment_incremental_and_no_ct(monkeypatch):
    calls = []
    real = series.align_pair
    monkeypatch.setattr(series, "align_pair", lambda r, s, check=None: calls.append(s["id"]) or real(r, s, check or (lambda: None)))
    state = State()
    se = state.series
    sp = (2.0, 2.0, 2.0)
    ds = {"01/09/2026": (4, -6, 8), "01/03/2026": (0, 0, 0), "01/06/2026": (-3, 4, -5)}
    for date, d in ds.items():                                       # ajoutées dans le désordre
        suv, ct = _sess(d)
        se.add(None, (suv, sp, ct, _pat(date)))
    st = _idle(se)
    assert [s["date"] for s in st["sessions"]] == ["01/03/2026", "01/06/2026", "01/09/2026"]   # tri par date d'examen
    assert st["ref_auto"] and st["sessions"][0]["ref"] and st["sessions"][0]["ref_default"]        # la plus ancienne par défaut
    assert sorted(calls) == ["1", "3"]                                 # la référence n'est pas recalée sur elle-même
    ref = se.ref()
    for s in se.ready():
        d = ds[s["date"]]
        q = _q(se, s, LES)
        assert max(abs(a - (p + c)) for a, p, c in zip(q, LES, d)) <= 1, (s["date"], q)   # décalage retrouvé (±1 voxel)
        if s is not ref:
            a = s["align"]
            assert a["status"] == "aligned" and a["score"] > 0.5 and a["method"].startswith("squelette"), a
    # incrémental : une séance plus récente ne recalcule pas les autres ; une séance sans CT est « non alignée »
    calls.clear()
    suv, _ = _sess((2, 2, 2))
    se.add(None, (suv, sp, None, _pat("01/12/2026")))
    st = _idle(se)
    assert calls == ["4"]
    no_ct = st["sessions"][-1]
    assert no_ct["align"]["status"] == "unaligned" and "non alignée" in no_ct["warnings"][0] and no_ct["has_ct"] is False
    assert _q(se, se.get("4"), LES).tolist() == list(map(float, LES))  # affichée sans décalage
    # référence modifiable : toutes les autres sont réalignées sur elle
    calls.clear()
    assert se.set_ref("1")
    st = _idle(se)
    assert st["ref"] == "1" and not st["ref_auto"] and sorted(calls) == ["2", "3", "4"]
    q = _q(se, se.get("2"), [p + c for p, c in zip(LES, ds["01/09/2026"])])   # point de la nouvelle référence -> séance du 01/03
    assert max(abs(a - b) for a, b in zip(q, LES)) <= 2, q
    assert not se.set_ref("999") and se.set_ref(None) and _idle(se)["ref"] == "2"


def test_patient_warning_grid_difference_and_coverage():
    state = State()
    se = state.series
    c = (80.0, 70.0, 100.0)
    suv_a, ct_a = _mm_session((2.0, 2.0, 2.0), (0, 0, 0), 200, c)
    suv_b, ct_b = _mm_session((2.5, 2.5, 2.5), (10.0, -10.0, 5.0), 120, c)   # autre grille, plus courte, autre patient
    se.add(None, (suv_a, (2.0, 2.0, 2.0), ct_a, _pat("01/01/2026")))
    se.add(None, (suv_b, (2.5, 2.5, 2.5), ct_b, _pat("01/02/2026", "PH-AUTRE")))
    st = _idle(se)
    b = st["sessions"][1]
    assert b["align"]["status"] == "aligned" and b["align"]["score"] > 0.5, b
    w = " ".join(b["warnings"])
    assert "Grille différente" in w and "Couverture différente" in w and "Patient différent" in w
    assert "PH-AUTRE" not in json.dumps(st) and "1950" not in json.dumps(st)   # jamais d'identité dans l'état
    q = _q(se, se.get("2"), [v / 2 for v in c])                           # centre de la gaussienne de la référence
    assert max(abs(a * 2.5 - (m + d)) for a, m, d in zip(q, c, (10.0, -10.0, 5.0))) <= 5, q   # ±5 mm (précision du recalage entier ≈ 2 voxels)


def test_evolution_images_coherent_at_current_point_and_routes(tmp_path):
    state = State()
    se = state.series
    sp = (2.0, 2.0, 2.0)
    d = (3, -4, 5)
    for date, dd, v in (("01/01/2026", (0, 0, 0), 9.0), ("01/04/2026", d, 4.0)):
        suv, ct = _sess(dd, v)
        se.add(None, (suv, sp, ct, _pat(date)))
    _idle(se)
    for s, v in zip(se.ready(), (9.0, 4.0)):                            # même point anatomique : la lésion au point courant
        for view in ("axial", "coronal", "sagittal"):
            img, ct, _, (fr, fc) = se.plane(s, view, list(LES))
            r, c = int(fr * img.shape[0]), int(fc * img.shape[1])
            assert img[r - 1:r + 2, c - 1:c + 2].max() == pytest.approx(v, abs=0.06), (s["date"], view)
            assert ct is not None and ct.shape == img.shape
    srv = _server(state)
    try:
        sid = se.ready()[1]["id"]
        ok = f"/srs/img?id={sid}&view=coronal&vmax=10&cmap=hot&mode=fusion&zoom=2&p=40,45,30"
        st, body = _get(srv, ok)
        assert st == 200 and body.startswith(PNG)
        assert _get(srv, ok.replace("view=coronal", "view=mip"))[0] == 400
        assert _get(srv, ok.replace("zoom=2", "zoom=99"))[0] == 400
        assert _get(srv, ok.replace("p=40,45,30", "p=1,2"))[0] == 400
        st, body = _get(srv, ok.replace(f"id={sid}", "id=999"))
        assert st == 404 and "error" in json.loads(body)
        st = json.loads(_get(srv, "/srs/status")[1])
        assert len(st["sessions"]) == 2 and st["bytes"] <= st["budget"] and "name" not in st["sessions"][0]
        # routes qui changent l'état : POST, garde inter-sites, erreurs JSON en une phrase
        assert _post(srv, "/srs/add", {"folder": str(tmp_path)}, site="cross-site") == 403
        assert "Dossier introuvable" in _post(srv, "/srs/add", {"folder": str(tmp_path / "absent")})["error"]
        assert _post(srv, "/srs/add", {"nimporte": 1})["error"] and _post(srv, "/srs/add", [1])["error"]
        assert "Aucune séance ouverte" in _post(srv, "/srs/add", {"current": True})["error"]
        assert "introuvable" in _post(srv, "/srs/remove", {"id": "999"})["error"]
        assert _post(srv, "/srs/offset", {"id": sid, "d": [1, 2]})["error"] and _post(srv, "/srs/offset", {"id": sid, "d": [1, 2, 300]})["error"]
        rev = se.rev
        assert _post(srv, "/srs/offset", {"id": sid, "d": [0, 0, 1]}) == {"ok": True} and se.rev > rev
        assert se.transform(se.get(sid))[1][2] - se.get(sid)["T"][2][2] == pytest.approx(1.0, abs=0.05)   # q = A (p + m) + b
        assert "sans dossier" in _post(srv, "/srs/show", {"id": sid})["error"]
        assert _post(srv, "/srs/nimporte", {})["error"]
        assert _post(srv, "/srs/remove", {"id": sid}) == {"ok": True} and len(se.items) == 1
        assert _post(srv, "/srs/reset", {}) == {"ok": True} and se.items == []
    finally:
        srv.shutdown()


def _slow(folder, progress=None):
    for k in range(400):
        if progress:
            progress(k / 400)
        time.sleep(0.01)
    raise AssertionError("aurait dû être annulé")


def test_add_folder_reads_headers_then_cancel_and_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(series, "_headers", lambda folder, progress=None: progress and progress(1.0))
    monkeypatch.setattr(series, "read_patient_info", lambda folder: _pat("14/08/2025"))
    monkeypatch.setattr(series, "load_suv", _slow)
    state = State()
    srv = _server(state)
    try:
        r = _post(srv, "/srs/add", {"folder": str(tmp_path)})
        assert r["id"] == "1" and "déjà" in _post(srv, "/srs/add", {"folder": str(tmp_path)})["error"]
        assert _wait(lambda: state.series.get("1")["date"] == "14/08/2025")          # en-têtes lus d'abord : date connue
        assert _wait(lambda: (state.series.task or {}).get("step", "").startswith("Lecture du TEP"))
        assert _get(srv, "/cancel?what=series", site="cross-site")[0] == 403
        assert json.loads(_get(srv, "/cancel?what=series")[1]) == {"cancelling": True}
        st = _idle(state.series)
        assert st["sessions"][0]["status"] == "cancelled" and not st["running"] and state.vol is None
        assert "name" in json.loads(_get(srv, "/srs/status?names=1")[1])["sessions"][0]   # dernier segment seulement, sur demande
        assert json.loads(_get(srv, "/srs/status?names=1")[1])["sessions"][0]["name"] == tmp_path.name
        suv, ct = _sess((0, 0, 0))
        monkeypatch.setattr(series, "load_suv", lambda folder, progress=None: (suv, (2.0, 2.0, 2.0), (0, 0, 0)))
        monkeypatch.setattr(series, "ct_series", lambda folder: None)
        monkeypatch.setattr(series, "load_ct", lambda *a, **k: ct)
        opened = []
        monkeypatch.setattr(state, "open", lambda folder: opened.append(folder) or True)
        assert _post(srv, "/srs/retry", {"id": "1"}) == {"ok": True}
        st = _idle(state.series)
        assert st["sessions"][0]["status"] == "ready" and st["sessions"][0]["align"]["status"] == "ref"
        assert opened == [str(tmp_path)]                                  # rien d'affiché : la 1re séance prête devient A
    finally:
        srv.shutdown()


def test_budget_respected_with_many_sessions(monkeypatch):
    monkeypatch.setattr(series, "SESSION_BYTES", 200_000)                # budget minuscule : réduction plus forte
    monkeypatch.setattr(series, "SERIES_BUDGET", 200_000 * series.SERIES_MAX)
    state = State()
    se = state.series
    for i in range(5):
        suv, ct = _sess((i, 0, -i))
        se.add(None, (suv, (2.0, 2.0, 2.0), ct, _pat(f"0{i + 1}/01/2026")))
    st = _idle(se)
    assert all(s["status"] == "ready" for s in st["sessions"]) and all(s["k"] >= 2 for s in se.items)
    assert all(s["suv"].nbytes + s["ct"].nbytes <= 200_000 for s in se.items)
    assert st["bytes"] == se.nbytes() <= series.SERIES_BUDGET
    for i in range(series.SERIES_MAX - 5):
        se.add(f"/x{i}")                                                    # dossiers fictifs : en erreur, mais comptés
    with pytest.raises(ValueError, match="au plus"):
        se.add("/encore")
    se.reset()


def test_pdf_section_for_series_session():
    from test_pdf_sections import STATE, _raw
    state = State()
    sp = (2.0, 2.0, 2.0)
    suv, ct = _sess((0, 0, 0), 9.0)
    state.set(suv, sp, ct, _pat("01/01/2026"), "/dossier/ref")
    se = state.series
    se.add("/dossier/ref", (suv, sp, ct, _pat("01/01/2026")))
    suv2, ct2 = _sess((2, -2, 3), 4.5)
    se.add(None, (suv2, sp, ct2, _pat("01/05/2026")))
    _idle(se)
    srv = _server(state)
    try:
        st, ctype, body = _raw(srv, {"state": STATE, "seances": ["a", "s:2", "s:999"], "lesions": {"mode": "toutes"}})
        assert st == 200 and body.startswith(b"%PDF"), body[:300]
        assert _raw(srv, {"state": STATE, "seances": ["s:x"]})[0] == 400
    finally:
        srv.shutdown()



# --- garde-fous de la page (pytest n'exécute pas le JS : présence des éléments et du câblage) ---
def _between(a, b):
    s = PAGE[PAGE.index(a):]
    return s[:s.index(b)]


def test_page_sessions_modal_and_evolution_view():
    m = _between('<dialog id="ux2-sessions"', "</dialog>")
    for i in ("sfolder", "srs-add", "srs-addcur", "srs-list", "srs-msg", "srs-evo", "srs-reset", "srs-cancel", "srs-names",
              "folder", "recent", "open", "cfolder", "cload"):
        assert f'id="{i}"' in m, i
    assert "Comparer deux séances (A/B)" in m and m.index('id="srs-list"') < m.index('id="cfolder"')
    e = _between('<dialog id="srs-evodlg"', "</dialog>")
    for i in ("srs-range", "srs-prev", "srs-next", "srs-play", "srs-fps", "srs-img", "srs-date", "srs-al", "srs-pos"):
        assert f'id="{i}"' in e, i
    assert 'type="range" id="srs-range"' in e and "aria-valuetext" in PAGE
    for f in ("0.5", "1", "2", "4"):
        assert f'<option value="{f}"' in e, f
    assert "reduceMotion.matches" in PAGE[PAGE.index("function srsPlay"):] and "/srs/img?" in PAGE
    assert 'id="srs-evobtn"' in _between('id="pane-image"', "</section>")        # bouton dans l'onglet Image aussi
    assert '["sfolder", () => srsAddFolder()]' in PAGE                          # même sélecteur natif que A et B
    assert '"s:" + s.id' in PAGE                                                 # séances de la liste dans l'export PDF
    assert '["Évolution", [' in PAGE and '"Espace"' in PAGE                      # onglet Raccourcis
    java = (Path(__file__).parent / "android/app/src/main/java/fr/petscan/MainActivity.java").read_text(encoding="utf-8")
    assert '"sfolder".equals(field)' in java and "srsAddFolder" in java


def test_page_no_native_dialogs_and_no_duplicate_globals():
    code = PAGE[PAGE.index("<script>") + 8:PAGE.rindex("</script>")]
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    code = re.sub(r"(?<![:\"'\\])//[^\n]*", "", code)
    assert not re.findall(r"(?<![\w$.])(?:confirm|prompt|alert)\s*\(", code)
    names = re.findall(r"^(?:async function|function|class)\s+([A-Za-z_$][\w$]*)", code, flags=re.M)
    for first, rest in re.findall(r"^(?:const|let|var)\s+([A-Za-z_$][\w$]*)(.*)$", code, flags=re.M):  # déclarations globales
        names += [first] + re.findall(r",\s*([A-Za-z_$][\w$]*)\s*=(?![=>])", rest)
    dup = {n for n in names if names.count(n) > 1}
    assert not dup, dup
    srs = [n for n in re.findall(r"^(?:const|let|function|async function)\s+([A-Za-z_$][\w$]*)", code, flags=re.M) if n.lower().startswith("srs")]
    assert len(srs) >= 8                                                        # nouveaux noms globaux préfixés srs
