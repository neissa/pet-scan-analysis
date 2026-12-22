"""Revue des caches disque et du pool (series.py, calc_cache.py, rebuild.py) : dossiers temporaires et volumes synthétiques."""
import json
import os
import threading
import types

import numpy as np
import pytest

import calc_cache
import petscan
import rebuild
import series
import store
from series import Series
from test_viewer import _wait

ORIGIN = (np.zeros(4), 0.0, 0.0)
SP = (4.0, 4.0, 4.0)


@pytest.fixture
def study(tmp_path):
    d = tmp_path / "exam"
    d.mkdir()
    (d / "a").write_bytes(b"1234")
    return str(d)


def _vol(v=1.0):
    return np.full((4, 4, 4), v, np.float32), np.zeros((4, 4, 4), np.int16)


def _save_full(folder, fp, v=1.0, **k):
    suv, ct = _vol(v)
    return calc_cache.save_full(folder, fp, suv, ct, SP, ORIGIN, "ct1", [], **k)


def _disk(monkeypatch, free):
    monkeypatch.setattr(calc_cache.shutil, "disk_usage", lambda d: types.SimpleNamespace(free=free))


# --- calc_cache ---
def test_nothing_written_once_the_option_is_unchecked(study):
    fp = calc_cache.fingerprint(study)          # empreinte gardée en mémoire par la liste
    store.set_config(calc_cache=False)
    calc_cache.save_mips(study, fp, {10: np.zeros((2, 2))})
    _save_full(study, fp)
    assert not os.path.exists(os.path.join(study, calc_cache.NAME))


def test_refused_replacement_keeps_the_previous_result_readable(study, monkeypatch):
    """Fichier en cours de lecture (Windows) : l'écriture d'une autre empreinte échoue sans faire oublier l'ancien résultat."""
    calc_cache.save_mips(study, "A", {10: np.zeros((2, 2))})
    real = os.replace
    monkeypatch.setattr(calc_cache.os, "replace", lambda a, b: real(a, b) if str(b).endswith(calc_cache.MANIFEST) else (_ for _ in ()).throw(PermissionError()))
    assert calc_cache.save_mips(study, "B", {10: np.ones((2, 2))}) is False
    assert calc_cache.load_mips(study, "B") is None and calc_cache.load_mips(study, "A")[10].sum() == 0


@pytest.mark.parametrize("content", [b"", b'{"mips": "ab', b"\0" * 20, b"[]"])
def test_damaged_manifest_is_rewritten_without_waiting(study, monkeypatch, content):
    fp = calc_cache.fingerprint(study)
    calc_cache.save_mips(study, fp, {10: np.zeros((2, 2))})
    (calc_cache._inside(study) / calc_cache.MANIFEST).write_bytes(content)
    monkeypatch.setattr(calc_cache.time, "sleep", lambda s: pytest.fail("attente inutile"))
    assert calc_cache.load_mips(study, fp) is None
    calc_cache.save_mips(study, fp, {10: np.zeros((2, 2))})
    assert calc_cache.load_mips(study, fp) is not None


def test_inventory_walks_the_folder_once(study, monkeypatch):
    fp = calc_cache.fingerprint(study)
    suv, ct = _vol()
    calc_cache.save_full(study, fp, suv, ct, SP, ORIGIN, "ct1", [{"uid": "ct1"}, {"uid": "ct2"}])
    walks, real = [], calc_cache._signature
    monkeypatch.setattr(calc_cache, "_signature", lambda f: walks.append(f) or real(f))
    assert calc_cache.inventory(study)["volume"]["etat"] == "ok" and len(walks) == 1


def test_interrupted_write_never_leaves_new_data_under_the_old_fingerprint(study, monkeypatch):
    """Autre reconstruction (empreinte B) dont l'écriture s'arrête après le TEP : l'empreinte A ne doit pas rendre les SUV de B."""
    _save_full(study, "A", 1.0)
    real = os.replace

    def stop(src, dst):
        if str(dst).endswith("full_ct.npy"):
            raise OSError("arrêt voulu")
        real(src, dst)
    monkeypatch.setattr(calc_cache.os, "replace", stop)
    assert not _save_full(study, "B", 9.0)
    assert calc_cache.load_full(study, "A") is None and calc_cache.load_full(study, "B") is None
    assert not list(calc_cache._inside(study).glob("*.tmp"))


def test_failed_write_keeps_the_previous_volume(study, monkeypatch):
    _save_full(study, "A", 1.0)
    monkeypatch.setattr(calc_cache, "_npy", lambda p, a: (_ for _ in ()).throw(OSError("disque plein")))
    assert not _save_full(study, "B", 9.0)
    assert calc_cache.load_full(study, "A")["suv"].max() == 1


def test_simultaneous_volumes_never_mix(study):
    ts = [threading.Thread(target=_save_full, args=(study, k, v)) for k, v in (("A", 1.0), ("B", 2.0)) * 6]
    [t.start() for t in ts], [t.join() for t in ts]
    got = {k: calc_cache.load_full(study, k) for k in "AB"}
    assert any(got.values())
    assert all(z is None or z["suv"].max() == {"A": 1, "B": 2}[k] for k, z in got.items())


def test_pet_file_of_the_cache_stays_inside_the_folder(study, monkeypatch):
    seen = []
    monkeypatch.setattr(petscan, "_header", lambda p: seen.append(p) or {"ReconstructionMethod": "OSEM"})
    for i, rel in enumerate(("../dehors", "..\\dehors", os.path.abspath(os.path.join(study, "..", "dehors")))):
        _save_full(study, str(i), pet={"file": rel})
        calc_cache._note_recon(study, str(i))
    store.set_config(pet_recon="OSEM")
    base = calc_cache.hashlib.sha256(f"{calc_cache.ALGO_VERSION}|None|sig".encode()).hexdigest()
    _save_full(study, base, pet={"file": "../dehors"})
    assert calc_cache._read_as(study, "sig", "OSEM") is False and seen == []


def test_organ_names_and_colours_read_from_disk_are_restricted(study):
    fp = calc_cache.fingerprint(study, "ct1")
    info = {4: {"nom": "Foie", "couleur": "#c8802a", "volume_ml": 1.5}, 5: {"nom": "x" * 5000, "couleur": "red;background:url(//x)", "suv_max": "<b>"},
            6: {"nom": ["liste"], "couleur": 3}}
    calc_cache.save_organs(study, fp, (np.zeros((2, 2, 2), np.uint8), info), "ct1")
    got = calc_cache.load_organs(study, fp, None, "ct1")[1]
    assert got[4] == info[4]
    assert len(got[5]["nom"]) <= 80 and got[5]["couleur"] == "#888888" and "suv_max" not in got[5]
    assert isinstance(got[6]["nom"], str) and got[6]["couleur"] == "#888888"


# --- rebuild ---
def _state(study, **kw):
    item = {"id": "1", "folder": study, "date": "31/01/2000", "pid": "p", "status": "ready", **kw}
    se = types.SimpleNamespace(sorted=lambda: [item], retry=lambda sid: True)
    return types.SimpleNamespace(series=se, cjob=None, vol=None, cancel={"cache": threading.Event()})


def _rebuild(state, groups):
    assert rebuild.start(state, None, groups) is None
    assert _wait(lambda: not state.cjob["running"])
    return state.cjob["errors"]


@pytest.fixture
def dicom(monkeypatch):
    suv, ct = _vol(3.0)
    monkeypatch.setattr(rebuild, "load_suv", lambda f: (suv, SP, ORIGIN))
    monkeypatch.setattr(rebuild, "ct_series", lambda f: {})
    monkeypatch.setattr(rebuild, "load_ct", lambda *a: ct)
    monkeypatch.setattr(rebuild, "pet_files_of", lambda f: {})


@pytest.mark.parametrize("status", ["pending", "loading", "cancelled", "error"])
def test_rebuild_skips_a_session_not_read_yet(study, dicom, status):
    state = _state(study, status=status, date=None, pid=None)
    assert "Rien à recréer" in rebuild.start(state, None, ["pool"])
    assert len(rebuild.status(state)["seances"]) == 1       # toujours listée : son cache peut être vidé
    assert calc_cache.load_reduced(study, calc_cache.fingerprint(study)) is None


def test_rebuild_volume_keeps_the_old_one_and_reports_when_it_fails(study, dicom, monkeypatch):
    fp = calc_cache.fingerprint(study)
    suv, ct = np.ones((32, 32, 32), np.float32), np.zeros((32, 32, 32), np.int16)
    calc_cache.save_full(study, fp, suv, ct, SP, ORIGIN, "ct1", [])
    monkeypatch.setattr(rebuild, "load_suv", lambda f: (suv * 3, SP, ORIGIN))
    monkeypatch.setattr(rebuild, "load_ct", lambda *a: ct)
    _disk(monkeypatch, 10)
    assert "volume complet" in _rebuild(_state(study), ["volume"])[0]
    assert calc_cache.load_full(study, fp)["suv"].max() == 1
    _disk(monkeypatch, 1.7 * 32 ** 3 * 6)                      # la place de l'ancien volume compte : il est remplacé
    assert _rebuild(_state(study), ["volume"]) == []
    assert calc_cache.load_full(study, fp)["suv"].max() == 3


def test_rebuild_pool_keeps_follow_and_survives_a_failed_write(study, dicom, monkeypatch):
    fp = calc_cache.fingerprint(study)
    meta = {"spacing": list(SP), "shape": [4, 4, 4], "k": 1, "suv_max": 1.0, "date": "31/01/2000", "pid": "p"}
    q = np.zeros((4, 4, 4), np.uint8)
    calc_cache.save_reduced(study, fp, q, q, meta)
    calc_cache.save_align(study, "k" * 64, np.eye(3), np.zeros(3), {})
    calc_cache.save(study, "follow@x", "f", a=np.zeros(1))
    real = calc_cache._savez
    monkeypatch.setattr(calc_cache, "_savez", lambda p, a: (_ for _ in ()).throw(OSError("disque plein")))
    assert "liste des séances" in _rebuild(_state(study), ["pool"])[0]
    assert calc_cache.load_reduced(study, fp)[2]["suv_max"] == 1 and calc_cache.load_align(study, "k" * 64) is not None
    monkeypatch.setattr(calc_cache, "_savez", real)
    assert _rebuild(_state(study), ["pool"]) == []
    assert calc_cache.load_reduced(study, fp)[2]["suv_max"] == 3 and calc_cache.load_align(study, "k" * 64) is None
    assert calc_cache.load(study, "follow@x", "f") is not None


# --- series ---
def test_exact_position_ignores_a_hotter_neighbour_block():
    q = np.zeros((5, 5, 5), np.uint8)
    q[2, 2, 2], q[2, 2, 3], q[4, 2, 2] = 40, 255, 70
    s = {"k": 2, "spacing": (2.0, 2.0, 2.0), "shape": (11, 10, 10), "suv": q}
    se = Series(threading.Event())
    for p in ((4, 4, 4), (5, 5, 4)):
        assert se.max_at(s, p, 0.1)[0] == pytest.approx(4.0)
    assert se.max_at(s, (4, 4, 4))[0] == pytest.approx(25.5)
    assert se.max_at(s, (10, 4, 4), 0.1)[0] == pytest.approx(7.0)     # dernière coupe, hors des blocs entiers : bloc du bord
    assert se.max_at(s, (30, 4, 4), 0.1) == (None, None)


@pytest.mark.parametrize("k", [1, 2, 3])
def test_exact_position_one_voxel_off_the_peak_reads_the_peak(k):
    """Point cliqué ou replacé à un voxel du pic : le pic est lu, même dans le bloc réduit voisin ; à plus d'un bloc, non."""
    suv = np.zeros((12, 12, 12), np.float32)
    suv[4, 4, 6], suv[4, 4, 11] = 10, 20
    s = {"k": k, "spacing": (2.0, 2.0, 2.0), "shape": suv.shape, "suv": series.reduce(suv, None, k)[0]}
    se = Series(threading.Event())
    for p in ((4, 4, 5), (4, 4, 6), (4, 4, 7), (3, 4, 6), (5, 5, 5)):
        assert se.max_at(s, p, 0.1)[0] == pytest.approx(10.0), p


def _fake_dicom(monkeypatch, read, fail=()):
    monkeypatch.setattr(series, "_headers", lambda f, progress=None: [])
    monkeypatch.setattr(series, "read_patient_info", lambda f: {"Identifiant": "PH-1", "Naissance": "01/01/1950", "Date de l'examen": read[f]})

    def load_suv(f, progress=None):
        if f in fail:
            raise SystemExit("série refusée")
        return _vol()[0], SP, ORIGIN
    monkeypatch.setattr(series, "load_suv", load_suv)
    monkeypatch.setattr(series, "ct_series", lambda f: {})
    monkeypatch.setattr(series, "load_ct", lambda *a: _vol()[1])
    monkeypatch.setattr(series, "read_sul", lambda f: None)
    monkeypatch.setattr(series, "pet_files_of", lambda f: {})


def test_reduced_session_without_date_nor_patient_is_read_again(study, monkeypatch):
    fp = calc_cache.fingerprint(study)
    q = np.zeros((4, 4, 4), np.uint8)
    calc_cache.save_reduced(study, fp, q, q, {"spacing": list(SP), "shape": [4, 4, 4], "k": 1, "suv_max": 1.0, "date": None, "pid": None})
    _fake_dicom(monkeypatch, {study: "02/03/2026"})
    se = Series(threading.Event())
    se.add(study)
    assert _wait(lambda: not se.busy) and se.items[0]["date"] == "02/03/2026" and se.items[0]["pid"]


def _warm(se, *items):
    se.items = [{"id": str(i), "order": i, "folder": f, "fp": fp, "status": "ready", "date": None} for i, (f, fp) in enumerate(items)]


def test_warm_thread_survives_a_refused_series(study, tmp_path, monkeypatch):
    other = str(tmp_path / "refus")
    os.mkdir(other)
    _fake_dicom(monkeypatch, {}, fail=(other,))
    se = Series(threading.Event())
    _warm(se, (other, "o"), (study, "s"))
    se._warm_full(other, "o", 384)
    se._warm_full(study, "s", 384)
    assert _wait(lambda: se._wthread is None) and calc_cache.full_cached(study, "s")


def test_warm_thread_reads_nothing_in_vain(study, monkeypatch):
    """Disque trop plein, séance retirée de la liste ou relue sous une autre reconstruction : pas de lecture DICOM."""
    read = []
    monkeypatch.setattr(series, "load_suv", lambda *a: read.append(a) or (_ for _ in ()).throw(ValueError()))
    se = Series(threading.Event())
    _warm(se, (study, "s"))
    store.set_config(calc_cache=False)                                 # option décochée après la mise en file
    se._warm_full(study, "s", 384)
    assert _wait(lambda: se._wthread is None) and read == [] and not calc_cache.room_for_full(study, 1)
    assert not os.path.exists(os.path.join(study, calc_cache.NAME))    # rien de créé dans le dossier de la séance
    store.set_config(calc_cache=True)
    _disk(monkeypatch, 700)
    se._warm_full(study, "s", 384)
    assert _wait(lambda: se._wthread is None) and read == []
    _disk(monkeypatch, 10 ** 9)
    se._warm_full(study, "ancienne", 384)
    assert _wait(lambda: se._wthread is None) and read == []
    se.reset()
    se._warm_full(study, "s", 384)
    assert _wait(lambda: se._wthread is None) and read == []


def test_only_the_headers_of_the_folder_read_are_forgotten(study, monkeypatch):
    monkeypatch.setattr(petscan, "_headers_cache", series._headers_cache)
    series._headers_cache.clear()
    series._headers_cache.update({("/en-cours", 3): [], (study, 1): []})
    try:
        _fake_dicom(monkeypatch, {study: "02/03/2026"})
        se = Series(threading.Event())
        se.add(study)
        assert _wait(lambda: not se.busy) and list(series._headers_cache) == [("/en-cours", 3)]
    finally:
        series._headers_cache.clear()


def test_cache_size_measured_outside_the_lock_and_once_per_change(study, monkeypatch):
    se = Series(threading.Event())
    _warm(se, (study, "s"))
    se.items[0].update(status="error", progress=None, message="", align=None, pid=None)
    calls = []

    def size(f):
        free = []
        t = threading.Thread(target=lambda: free.append(se._lock.acquire(timeout=1) and (se._lock.release() or True)))
        t.start(), t.join()
        calls.append(free[0])
        return 7
    monkeypatch.setattr(calc_cache, "folder_bytes", size)
    se._thread = object()                                              # lecture en cours : la page interroge toutes les 0,7 s
    assert [se.status()["sessions"][0]["cache"] for _ in range(3)] == [7, 7, 7] and calls == [True]
    t = series.time.monotonic()
    monkeypatch.setattr(series.time, "monotonic", lambda: t + 5)      # « Vider le cache » ne change pas `rev` : relu après 3 s
    assert se.status()["sessions"][0]["cache"] == 7 and calls == [True, True]
    se._thread = None                                                  # au repos (cache vidé, volume écrit) : toujours relu
    se.status()
    assert len(calls) == 3


def test_sessions_added_newest_first_are_aligned_once(monkeypatch):
    pairs = []
    monkeypatch.setattr(series, "align_pair", lambda r, s, check=None: pairs.append((r["folder"], s["folder"])) or (
        np.eye(3), np.zeros(3), {"status": "aligned", "warnings": []}))
    dates = {f"/n{i}": f"0{9 - i}/01/2026" for i in range(6)}
    _fake_dicom(monkeypatch, dates)
    real = series.load_suv
    se = Series(threading.Event())

    def slow(f, progress=None):                                        # l'alignement a le temps de tout faire entre deux lectures
        assert _wait(lambda: se._athread is None)
        return real(f)
    monkeypatch.setattr(series, "load_suv", slow)
    with se._lock:
        for f in dates:
            se.add(f)
    assert _wait(lambda: not se.busy)
    assert sorted(pairs) == [("/n5", f"/n{i}") for i in range(5)]


def test_alignment_still_runs_when_the_awaited_session_fails(monkeypatch):
    monkeypatch.setattr(series, "align_pair", lambda r, s, check=None: (np.eye(3), np.zeros(3), {"status": "aligned", "warnings": []}))
    dates = {"/a": "03/01/2026", "/b": "02/01/2026", "/c": "01/01/2026"}
    _fake_dicom(monkeypatch, dates, fail=("/c",))
    se = Series(threading.Event())
    with se._lock:
        for f in dates:
            se.add(f)
    assert _wait(lambda: not se.busy)
    st = json.loads(json.dumps(se.status()))["sessions"]
    assert {s["date"]: (s["align"] or {}).get("status") for s in st if s["status"] == "ready"} == {"03/01/2026": "aligned", "02/01/2026": "ref"}
