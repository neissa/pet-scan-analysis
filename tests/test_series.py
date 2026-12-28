"""Pool de N séances (series.py), choix de A et B, mémoire et garde-fous de la page. Fantômes synthétiques seulement."""
import base64
import http.client
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

import calc_cache
import series
import store
import viewer
from compare import shift_volume
from test_compare import phantom
from test_viewer import _get, _mm_session, _post, _server, _wait
from viewer import State

from page import PAGE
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


def test_chosen_reference_is_remembered_and_automatic_forgets_it():
    def load():
        se = State().series
        for date in ("01/03/2026", "01/06/2026"):
            suv, ct = _sess((0, 0, 0))
            se.add(None, (suv, (2.0, 2.0, 2.0), ct, _pat(date)))
        return se, _idle(se)
    se, st = load()
    assert st["ref_auto"] and se.set_ref("2")
    _idle(se)
    se, st = load()                                    # nouveau lancement : le choix revient
    assert not st["ref_auto"] and st["ref"] == "2"
    blob = (store.DIR / "config.json").read_text(encoding="utf-8")
    assert "PH-0001" not in blob and se.get("2")["pid"] not in blob   # empreinte resalée, jamais l'identité
    assert se.set_ref(None)
    _idle(se)
    assert load()[1]["ref_auto"]


def test_default_reference_is_oldest_of_the_largest_grid_group():
    se = State().series
    def it(i, date, sp, status="ready"):
        return {"id": str(i), "order": i, "date": date, "status": status, "spacing": sp}
    se.items = [it(1, "01/01/2026", (3.0, 3.0, 3.0)), it(2, "01/02/2026", (2.0, 2.0, 2.0)),
                it(3, "01/03/2026", (2.0, 2.0, 2.01)), it(4, "01/04/2026", (4.0, 4.0, 4.0), "error")]
    assert se.default_ref()["id"] == "2" and se.ref()["id"] == "2"   # 2 séances à 2 mm (±0,5 %) battent la plus ancienne, seule à 3 mm
    se.items[0]["spacing"] = (2.0, 2.0, 2.0)
    assert se.default_ref()["id"] == "1"                             # trois à égalité de grille : la plus ancienne
    se.ref_id = "3"
    assert se.ref()["id"] == "3" and se.default_ref()["id"] == "1"   # le choix de l'utilisateur prime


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
    assert "PH-AUTRE" not in json.dumps(st) and "01/01/1950" not in json.dumps(st)   # jamais d'identité dans l'état (date entière : « 1950 » peut sortir d'un flottant)
    q = _q(se, se.get("2"), [v / 2 for v in c])                           # centre de la gaussienne de la référence
    assert max(abs(a * 2.5 - (m + d)) for a, m, d in zip(q, c, (10.0, -10.0, 5.0))) <= 5, q   # ±5 mm (précision du recalage entier ≈ 2 voxels)


def test_aligned_point_and_routes(tmp_path):
    state = State()
    se = state.series
    sp = (2.0, 2.0, 2.0)
    d = (3, -4, 5)
    for date, dd, v in (("01/01/2026", (0, 0, 0), 9.0), ("01/04/2026", d, 4.0)):
        suv, ct = _sess(dd, v)
        se.add(None, (suv, sp, ct, _pat(date)))
    _idle(se)
    for s, v in zip(se.ready(), (9.0, 4.0)):                            # même point anatomique : la lésion de chaque séance
        assert se.max_at(s, _q(se, s, LES), 4)[0] == pytest.approx(v, abs=0.06), s["date"]
    srv = _server(state)
    try:
        sid = se.ready()[1]["id"]
        st = json.loads(_get(srv, "/srs/status")[1])
        assert len(st["sessions"]) == 2 and st["bytes"] <= st["budget"] and "name" not in st["sessions"][0]
        assert st["mem_used"] == st["bytes"] + st["full_bytes"] and st["mem_budget"] == st["budget"] + st["full_budget"]
        # vue Évolution globale et ajout de la séance affichée retirés : le pool est la seule entrée
        assert _get(srv, f"/srs/img?id={sid}&view=axial&vmax=10")[0] != 200
        assert _post(srv, "/srs/add", {"current": True})["error"] and _post(srv, "/srs/offset", {"id": sid, "d": [0, 0, 1]})["error"]
        # routes qui changent l'état : POST, garde inter-sites, erreurs JSON en une phrase
        assert _post(srv, "/srs/add", {"folder": str(tmp_path)}, site="cross-site") == 403
        assert "Dossier introuvable" in _post(srv, "/srs/add", {"folder": str(tmp_path / "absent")})["error"]
        assert _post(srv, "/srs/add", {"nimporte": 1})["error"] and _post(srv, "/srs/add", [1])["error"]
        assert "introuvable" in _post(srv, "/srs/remove", {"id": "999"})["error"]
        assert "sans dossier" in _post(srv, "/srs/show", {"id": sid})["error"]
        assert "introuvable" in _post(srv, "/srs/compare", {"id": "999"})["error"]
        assert "Aucune séance ouverte" in _post(srv, "/srs/compare", {"id": sid})["error"]   # B demande une séance A affichée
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
        monkeypatch.setattr(state, "open", lambda folder, pre=None, root=False: opened.append(folder) or True)
        assert _post(srv, "/srs/retry", {"id": "1"}) == {"ok": True}
        st = _idle(state.series)
        assert st["sessions"][0]["status"] == "ready" and st["sessions"][0]["align"]["status"] == "ref"
        assert opened == [str(tmp_path)]                                  # rien d'affiché : la 1re séance prête devient A
    finally:
        srv.shutdown()


def _fake_folders(monkeypatch, vols):
    """Lecture de dossier simulée (series.py) : vols = {dossier: (suv, ct, date)} ; aucun DICOM."""
    monkeypatch.setattr(series, "_headers", lambda folder, progress=None: None)
    monkeypatch.setattr(series, "read_patient_info", lambda folder: _pat(vols[folder][2]))
    monkeypatch.setattr(series, "read_sul", lambda folder: None)
    monkeypatch.setattr(series, "load_suv", lambda folder, progress=None: (vols[folder][0], (2.0, 2.0, 2.0), (np.zeros(80), 0.0, 0.0)))
    monkeypatch.setattr(series, "ct_series", lambda folder: None)
    monkeypatch.setattr(series, "load_ct", lambda folder, *a, **k: vols[folder][1])


def test_full_volumes_fifo_keep_reference_and_ram_budget(monkeypatch):
    vols = {f"/f{i}": (*_sess((i, 0, 0)), f"0{i + 1}/01/2026") for i in range(4)}
    one = vols["/f0"][0].nbytes + vols["/f0"][1].nbytes
    _fake_folders(monkeypatch, vols)
    state = State()
    se = state.series
    monkeypatch.setattr(series, "avail_ram", lambda: int(3.5 * one / series.FULL_SHARE) - se.full_bytes())  # place pour 3,5 volumes
    for f in vols:
        se.add(f)
    st = _idle(se)
    # FIFO : les plus anciennement lus lâchés d'abord, sauf la référence (la plus ancienne : /f0)
    assert [s["full"] for s in st["sessions"]] == [True, False, True, True], st["sessions"]
    assert st["full_bytes"] == 3 * one and st["mem_used"] == st["bytes"] + 3 * one
    assert se.ref()["folder"] == "/f0" and se.ref()["full"]["suv"] is vols["/f0"][0]
    monkeypatch.setattr(series, "avail_ram", lambda: None)              # RAM inconnue : seule la référence reste
    se._evict()
    assert [bool(s["full"]) for s in se.sorted()] == [True, False, False, False] and se.full_budget() == 0


def test_avail_ram_reads_this_system():
    a = series.avail_ram()
    assert a is None or (isinstance(a, int) and a > 0)
    if sys.platform == "win32" or Path("/proc/meminfo").exists():
        assert a and a > 2 ** 20


def test_show_and_compare_from_pool_without_rereading(monkeypatch, tmp_path):
    import viewer
    f0, f1 = str(tmp_path / "f0"), str(tmp_path / "f1")
    for f in (f0, f1):
        Path(f).mkdir()
    vols = {f0: (*_sess((0, 0, 0), 9.0), "01/01/2026"), f1: (*_sess((2, -2, 3), 4.0), "01/05/2026")}
    _fake_folders(monkeypatch, vols)
    monkeypatch.setattr(series, "avail_ram", lambda: 2 ** 34)
    reread = lambda *a, **k: (_ for _ in ()).throw(AssertionError("dossier relu"))
    for f in ("load_suv", "load_ct", "ct_series", "read_patient_info", "read_sul"):
        monkeypatch.setattr(viewer, f, reread)
    state = State()
    srv = _server(state)
    try:
        for f in vols:
            assert _post(srv, "/srs/add", {"folder": f})["id"]
        _idle(state.series)
        assert _wait(lambda: state.vol is not None and state.status == "ready")      # 1re séance prête affichée, sans relecture
        assert state.vol[0] is vols[f0][0] and state.vol[4] == f0
        s1 = next(s for s in state.series.ready() if s["folder"] == f1)
        assert _post(srv, "/srs/compare", {"id": s1["id"]}) == {"started": True}        # B choisie dans le pool
        assert _wait(lambda: state.cmp_status == "ready"), state.cmp_message
        assert state.cmp["patient"]["Date de l'examen"] == "01/05/2026" and state.cmp["suv"].max() == pytest.approx(4.0)
        assert _post(srv, "/srs/show", {"id": s1["id"]}) == {"started": True}           # A changée : volume du pool
        assert _wait(lambda: state.vol[4] == f1 and state.status == "ready")
        assert state.vol[0] is vols[f1][0]
    finally:
        srv.shutdown()


def test_image_cache_follows_displayed_volume():
    """MIP de face (même URL d'une séance à l'autre) : nouvelle image au changement de séance, même si l'array réutilise
    l'adresse (id) de l'ancien."""
    state = State()
    suv, ct = _sess((0, 0, 0), 9.0)
    state.set(suv, (2.0, 2.0, 2.0), ct, _pat("01/01/2026"), "/a")
    srv = _server(state)
    try:
        url = "/img?view=mip&i=0&vmax=10&cmap=hot&mode=pet"
        a = _get(srv, url)[1]
        suv[:] = 1.0                                                          # même objet (même id), autre contenu
        state.set(suv, (2.0, 2.0, 2.0), ct, _pat("01/02/2026"), "/b")
        b = _get(srv, url)[1]
        assert a.startswith(PNG) and b.startswith(PNG) and a != b
    finally:
        srv.shutdown()


def test_browse_subprocess_skips_heavy_imports(tmp_path):
    """Sélecteur de dossier : le sous-processus `--browse` n'importe ni numpy, ni scipy, ni matplotlib (≈ 2 s de moins)."""
    fake = tmp_path / "tkinter"
    fake.mkdir()
    (fake / "__init__.py").write_text("class Tk:\n    def withdraw(self): pass\n    def attributes(self, *a): pass\n", encoding="utf-8")
    (fake / "filedialog.py").write_text(
        "import sys\ndef askdirectory(**k):\n    return ','.join(m for m in ('numpy', 'scipy', 'matplotlib', 'pydicom') if m in sys.modules) or 'leger'\n",
        encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    out = subprocess.run([sys.executable, str(Path(__file__).parents[1] / "viewer.py"), "--browse"], capture_output=True, text=True,
                         timeout=60, env=env)
    assert out.stdout.strip() == "leger", (out.stdout, out.stderr[-500:])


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


def test_page_no_duplicate_globals():
    code = PAGE[PAGE.index("<script>") + 8:PAGE.rindex("</script>")]
    code = re.sub(r"/\*.*?\*/", "", code, flags=re.S)
    code = re.sub(r"(?<![:\"'\\])//[^\n]*", "", code)
    names = re.findall(r"^(?:async function|function|class)\s+([A-Za-z_$][\w$]*)", code, flags=re.M)
    for first, rest in re.findall(r"^(?:const|let|var)\s+([A-Za-z_$][\w$]*)(.*)$", code, flags=re.M):  # déclarations globales
        names += [first] + re.findall(r",\s*([A-Za-z_$][\w$]*)\s*=(?![=>])", rest)
    dup = {n for n in names if names.count(n) > 1}
    assert not dup, dup


def _real_dirs(tmp_path, n):
    """n vrais dossiers (non vides : l'empreinte du cache lit leurs fichiers) dont le contenu DICOM est simulé par _fake_folders."""
    out = []
    for i in range(n):
        d = tmp_path / f"seance{i}"
        d.mkdir()
        (d / "f").write_bytes(b"x" * (i + 1))
        out.append(str(d))
    return out


def test_pool_reuses_reduced_sessions_and_alignments_from_disk(monkeypatch, tmp_path):
    import store
    monkeypatch.setattr(store, "DIR", tmp_path / "data")
    dirs = _real_dirs(tmp_path, 3)
    vols = {f: (*_sess((i * 2, 0, 0)), f"0{i + 1}/01/2026") for i, f in enumerate(dirs)}
    _fake_folders(monkeypatch, vols)
    s1 = State().series
    for f in dirs:
        s1.add(f)
    st1 = _idle(s1)
    assert all(s["status"] == "ready" for s in st1["sessions"]) and (Path(dirs[0]) / ".netscan_cache" / "reduced.npz").is_file()
    assert list((Path(dirs[1]) / ".netscan_cache").glob("align@*.npz"))
    # 2e session : aucune lecture DICOM possible, tout vient du disque
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("DICOM relu"))
    for name in ("_headers", "read_patient_info", "load_suv", "load_ct", "align_pair"):
        monkeypatch.setattr(series, name, boom)
    s2 = State().series
    for f in dirs:
        s2.add(f)
    st2 = _idle(s2)
    key = lambda st: [(s["date"], s["status"], s["align"], s["warnings"]) for s in st["sessions"]]
    assert key(st2) == key(st1)
    assert all(not s["full"] for s in st2["sessions"])  # volumes complets non gardés : relus à l'affichage
    for a, b in zip(s1.sorted(), s2.sorted()):
        assert np.array_equal(a["suv"], b["suv"]) and np.array_equal(a["ct"], b["ct"]) and a["suv_max"] == b["suv_max"] and a["shape"] == b["shape"]
        assert np.allclose(s1.transform(a)[0], s2.transform(b)[0]) and np.allclose(s1.transform(a)[1], s2.transform(b)[1])
    # aucune identité en clair dans la mémoire du pool ni sur disque
    assert all("PH-0001" not in str(s["pid"]) and len(s["pid"]) == 64 for s in s2.items)
    assert b"PH-0001" not in (Path(dirs[0]) / ".netscan_cache" / "reduced.npz").read_bytes()


def test_pool_reduces_from_cached_full_volume_without_reading_dicom(monkeypatch, tmp_path):
    """Séance réduite absente du cache (autre empreinte, entrée perdue) mais volume complet présent : la liste repart du volume
    complet, sans « Lecture des en-têtes » ni relecture DICOM."""
    import store
    monkeypatch.setattr(store, "DIR", tmp_path / "data")
    dirs = _real_dirs(tmp_path, 2)
    vols = {f: (*_sess((i * 2, 0, 0)), f"0{i + 1}/01/2026") for i, f in enumerate(dirs)}
    _fake_folders(monkeypatch, vols)
    s1 = State().series
    for f in dirs:
        s1.add(f)
    _idle(s1)
    assert _wait(lambda: all(calc_cache.full_cached(f, calc_cache.fingerprint(f)) for f in dirs), 1000)
    for f in dirs:
        calc_cache.delete(f, "pool")
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("DICOM relu"))
    for name in ("_headers", "read_patient_info", "load_suv", "load_ct"):
        monkeypatch.setattr(series, name, boom)
    monkeypatch.setattr(series, "read_patient_sul", lambda folder, pet: (_pat(vols[folder][2]), None))
    s2 = State().series
    for f in dirs:
        s2.add(f)
    st = _idle(s2)
    assert [(s["date"], s["status"]) for s in st["sessions"]] == [(s["date"], "ready") for s in _idle(s1)["sessions"]]
    for a, b in zip(s1.sorted(), s2.sorted()):
        assert np.array_equal(a["suv"], b["suv"]) and np.array_equal(a["ct"], b["ct"]) and not b["full"]
    assert all(calc_cache.load_reduced(f, calc_cache.fingerprint(f)) is not None for f in dirs)  # réécrite


def test_alignment_runs_while_next_session_is_still_loading(monkeypatch, tmp_path):
    import threading
    vols = {f"/g{i}": (*_sess((i * 2, 0, 0)), f"0{i + 1}/01/2026") for i in range(3)}
    _fake_folders(monkeypatch, vols)
    gate, real = threading.Event(), series.load_suv
    monkeypatch.setattr(series, "load_suv", lambda folder, progress=None: (gate.wait(60), real(folder, progress))[1] if folder == "/g2" else real(folder, progress))
    se = State().series
    for f in vols:
        se.add(f)
    try:
        # la 3e séance est bloquée en lecture : la 2e (déjà lue) doit quand même être alignée sur la référence
        assert _wait(lambda: (se.get("2")["align"] or {}).get("status") == "aligned", 1500), se.status()
        assert se.get("3")["status"] == "loading"
    finally:
        gate.set()
    st = _idle(se)
    assert [s["align"]["status"] for s in st["sessions"]] == ["ref", "aligned", "aligned"]


def test_add_listed_exam_skips_parent_rescan(tmp_path, monkeypatch):
    """Examen coché dans la liste (root) : pas de session_root, qui relisait tout le dossier parent à chaque ajout."""
    seen = []
    monkeypatch.setattr(viewer, "session_root", lambda f: seen.append(f) or f)
    monkeypatch.setattr(series.Series, "_kick", lambda self: None)
    state = State()
    srv = _server(state)
    try:
        (tmp_path / "a").mkdir(); (tmp_path / "b").mkdir()
        assert _post(srv, "/srs/add", {"folder": str(tmp_path / "a"), "root": True})["id"] and seen == []
        assert _post(srv, "/srs/add", {"folder": str(tmp_path / "b")})["id"] and seen == [str(tmp_path / "b")]
    finally:
        srv.shutdown()


def test_switching_to_pool_session_skips_parent_rescan(tmp_path, monkeypatch):
    """Changer de séance (pool) : pas de session_root, qui relisait les en-têtes de tout le dossier parent avant de charger."""
    seen = []
    monkeypatch.setattr(viewer, "session_root", lambda f: seen.append(f) or f)
    st = State()
    assert st.open(str(tmp_path), root=True) and _wait(lambda: st.status != "loading") and seen == []
    assert st.open(str(tmp_path)) and _wait(lambda: st.status != "loading") and seen == [str(tmp_path)]


def _raw(srv, obj):
    c = http.client.HTTPConnection("127.0.0.1", srv.server_port)
    c.request("POST", "/srs/cr", json.dumps(obj), {"Sec-Fetch-Site": "same-origin"})
    r = c.getresponse()
    return r.status, r.getheader("Content-Type"), r.read()


def test_radiologist_report_per_session_kept_apart_from_the_map(monkeypatch):
    vols = {"/f0": (*_sess((0, 0, 0)), "01/01/2026"), "/f1": (*_sess((2, 0, 0)), "01/05/2026")}
    _fake_folders(monkeypatch, vols)
    monkeypatch.setattr(viewer, "read_patient_info", lambda folder: _pat(vols[folder][2]))
    state = State()
    srv = _server(state)
    cr = lambda sid, **k: _post(srv, "/srs/cr", {"id": sid, **k})
    try:
        for f in vols:
            state.series.add(f)
        _idle(state.series)
        a, b = (s["id"] for s in state.series.sorted())
        assert cr(a) == {"ok": True, "texte": "", "fichier": None} and not store.DIR.exists()          # lire n'écrit rien
        assert cr(a, texte=" Foie : RAS.\nM. FANTOME ")["texte"] == "Foie : RAS.\nM. FANTOME"
        assert cr(b, texte="Progression.")["ok"] and cr(a)["texte"].startswith("Foie") and cr(b)["texte"] == "Progression."
        key = store.patient_key(_pat("01/01/2026"))
        assert store.load_map(key) is None and json.loads(_get(srv, "/refs")[1])["refs"] == []   # aucune carte créée
        store.save_map(key, {"ref_date": "01/01/2026", "lesions": [], "dates": {}})
        assert "FANTOME" not in json.dumps(store.export_map(key)) + _get(srv, f"/ref?key={key}")[1].decode()
        assert "error" in cr("999") and "error" in cr(a, texte=3) and cr(a)["texte"].startswith("Foie")
        store.enable("phrase secrète de test", chiffre=False)
        assert cr(a)["locked"] and cr(a, texte="x")["locked"]                         # verrou : ni lecture ni écriture
        store.unlock("phrase secrète de test"), store.disable()
        assert cr(b, texte=" ")["texte"] == "" and store.load_cr(key) == {"01/01/2026": "Foie : RAS.\nM. FANTOME"}
        pdf = b"%PDF-1.4 essai"
        joint = lambda nom, data=pdf: {"nom": nom, "data": base64.b64encode(data).decode()}
        assert cr(b, fichier=joint("C:\\x\\CR FANTOME.pdf"))["fichier"] == "CR FANTOME.pdf" and cr(a)["fichier"] is None   # seul, sans texte
        assert cr(b, texte="Avec fichier.")["fichier"] == "CR FANTOME.pdf"                        # texte modifié : fichier gardé
        assert _raw(srv, {"id": b, "ouvrir": True}) == (200, "application/pdf", pdf) and _raw(srv, {"id": a, "ouvrir": True})[0] == 404
        for mauvais in (joint("x.html"), joint("x.pdf", b""), {"nom": "x.pdf", "data": "é"}, {"nom": "x.pdf"}, "x"):
            assert "error" in cr(b, fichier=mauvais), mauvais
        assert cr(b)["fichier"] == "CR FANTOME.pdf" and "FANTOME" not in json.dumps(store.export_map(key))
        assert len(store.preview("patient", key)) == 3                                            # carte, textes, fichier joint
        assert cr(b, fichier=None)["fichier"] is None and len(store.preview("patient", key)) == 2
        cr(b, fichier=joint("cr.docx"))
        assert store.delete("patient", key) == 3 and store.load_cr(key) == {} and cr(b)["fichier"] is None
        with pytest.raises(ValueError):
            store.save_cr_file(key, "../../x", None)                                             # date d'en-tête DICOM : jamais un chemin
    finally:
        srv.shutdown()
