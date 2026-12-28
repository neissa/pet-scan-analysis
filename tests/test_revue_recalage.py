"""Revue du recalage, de la lecture DICOM et du suivi : fantômes et DICOM synthétiques, aucune donnée réelle."""
import shutil
import threading
import time

import numpy as np
import pydicom
import pytest
from scipy import ndimage

import patient
import petscan
import tracking
from compare import estimate_shift, refine_rigid, refine_shift, shift_volume
from dicom_synth import write_ct, write_pet
from petscan import load_ct, load_suv, measure_at
from test_compare import _rotated, _trimmed, phantom
from test_dicom_suv import SUV_10000, SUV_10000_ADMIN, _raw


# --- compare.py ---

def test_rigid_score_does_not_depend_on_bone_subsampling():
    a, sp = _trimmed(), (4.0, 4.0, 4.0)
    b, *_ = _rotated(a, (5, 0, 0), (0, 0, 0))
    d, _ = estimate_shift(a, b)
    full, part = (refine_rigid(a, b, d, sp, max_points=n)[1] for n in (60000, 1500))
    assert full["use"] and part["use"], (full, part)
    assert part["before"] == pytest.approx(full["before"], abs=0.03) and part["after"] == pytest.approx(full["after"], abs=0.03)


@pytest.mark.parametrize("vide", ["a", "b"])
@pytest.mark.parametrize("zone", [{}, {"center": (40, 45, 45), "half": (20, 20, 20), "step": 1, "margin": 5}])
def test_refine_shift_without_bone_does_not_move(vide, zone):
    air = np.full((80, 90, 90), -1000, np.int16)
    a, b = (air, phantom()) if vide == "a" else (phantom(), air)
    assert refine_shift(a, b, **zone) == ((0, 0, 0), 0.0)


def test_refine_shift_margin_per_axis():
    a = phantom()
    b = shift_volume(a, (-2, 4, -6), a.shape, fill=-1000)
    kw = {"center": (40, 45, 45), "half": (30, 30, 30), "step": 1}
    assert refine_shift(a, b, margin=(3, 5, 7), **kw)[0] == (2, -4, 6)
    e, _ = refine_shift(a, b, margin=(3, 5, 2), **kw)
    assert abs(e[2]) <= 2


# --- tracking.py ---

@pytest.mark.parametrize("spacing", [(3.27, 5.47, 5.47), (3.27, 1.37, 1.37), (4.0, 4.0, 4.0)])
def test_local_shift_searches_15_then_45_mm_on_each_axis(monkeypatch, spacing):
    vu = []
    monkeypatch.setattr(tracking, "refine_shift", lambda *a, margin, **k: vu.append(margin) or ((0, 0, 0), 0.7))
    ct = np.zeros((20, 20, 20), np.int16)
    tracking.local_shift(ct, ct, (0, 0, 0), (10, 10, 10), spacing)
    assert all(abs(n * s - mm) <= s / 2 for m, mm in ((vu[0], 15), (vu[-1], 45)) for n, s in zip(m, spacing))


@pytest.mark.parametrize("large, attendu", [(0.75, (1, 0, 0)), (0.85, (9, 0, 0))])
def test_wide_search_needs_a_clear_gain(monkeypatch, large, attendu):
    """Une vertèbre voisine s'ajuste presque aussi bien : on ne saute pas dessus pour quelques centièmes."""
    rep = iter([((1, 0, 0), 0.8), ((0, 0, 0), 0.7), ((9, 0, 0), large)])
    monkeypatch.setattr(tracking, "refine_shift", lambda *a, **k: next(rep))
    ct = np.zeros((20, 20, 20), np.int16)
    assert tracking.local_shift(ct, ct, (0, 0, 0), (10, 10, 10), (4.0, 4.0, 4.0)) == attendu


def test_track_same_result_without_peak_and_one_urinary_check(monkeypatch):
    rng = np.random.default_rng(0)
    suv = rng.uniform(0, 1, (40, 50, 50)).astype(np.float32)
    labels = np.zeros(suv.shape, np.uint8)
    labels[2:8, 20:30, 20:30] = 8                                     # vessie seule : voies urinaires incomplètes
    for k, (z, y, x) in enumerate([(12, 12, 12), (25, 35, 35), (33, 12, 38), (9, 24, 24)]):
        suv[z - 1:z + 2, y - 1:y + 2, x - 1:x + 2] = 25 + k
    m = {"lesions": [{"id": "L1", "vox": [12, 12, 12]}], "ref_date": "20200101"}
    run = lambda: tracking.track(m, suv, (4.0, 4.0, 4.0), 0.8, labels, thr=2.5, date="20200101")
    appels, analyse, voies = [], petscan.analyze, petscan._urinary_found
    monkeypatch.setattr(tracking, "analyze", lambda *a, **k: appels.append(k) or analyse(*a))    # avec SULpeak et contacts
    avant = run()
    monkeypatch.setattr(tracking, "analyze", analyse)
    n = []
    for mod in (tracking, petscan):
        monkeypatch.setattr(mod, "_urinary_found", lambda *a: n.append(1) or voies(*a))
    assert run() == avant and len(avant[1]) >= 2 and appels == [{"peak": False}] and len(n) == 1


# --- petscan.py : mesures ---

@pytest.mark.parametrize("pos", [(15, 20, 20), (1, 20, 38)])   # au milieu, puis dans un coin du volume (bords répliqués)
def test_measure_at_sul_peak_equals_direct_correlation(pos):
    rng = np.random.default_rng(1)
    suv, sp = rng.uniform(0, 1, (30, 40, 40)).astype(np.float32), (3.0, 2.0, 2.0)
    g = np.ogrid[:30, :40, :40]
    suv += 12 * np.exp(-sum(((a - p) * s) ** 2 for a, p, s in zip(g, pos, sp)) / 60).astype(np.float32)
    r = measure_at(suv, sp, pos)
    ker = petscan._sphere(petscan.PEAK_R_MM, sp, sub=5)
    lab, _ = ndimage.label(suv >= max(0.5 * r["suv_max"], petscan.VOL_FLOOR_SUV))
    region = lab == lab[tuple(r["peak"])]
    attendu = ndimage.correlate(suv.astype(float), ker / ker.sum(), mode="nearest")[region].max()
    assert r["sul_peak"] == pytest.approx(attendu, rel=1e-5)


# --- petscan.py : lecture ---

def test_series_copied_twice_is_read_once(tmp_path):
    src, z = tmp_path / "a", [0.0, 3.0, 6.0]
    src.mkdir()
    write_pet(src, _raw(10000, 20000, 30000), z=z)
    write_ct(src, [np.full((8, 10), v) for v in (0, 30, 60)], z=z)
    shutil.copytree(src, tmp_path / "copie")
    suv, spacing, origin = load_suv(tmp_path)
    assert suv[:, 0, 0] == pytest.approx([SUV_10000, 2 * SUV_10000, 3 * SUV_10000], rel=1e-4) and spacing[0] == 3.0
    assert [len(hs) for hs in petscan.ct_series(tmp_path).values()] == [3]
    assert list(load_ct(tmp_path, suv.shape, spacing, origin)[:, 0, 0]) == [0, 30, 60]


@pytest.mark.parametrize("z, mot", [
    ([0.0, 3.0, 9.0, 12.0], "manquantes"),            # une coupe absente
    ([0.0, 0.0, 3.0, 3.0, 6.0, 6.0], "même position"),  # deux images différentes par position (dynamique, synchronisée)
    ([0.0, 3.0, 3.0, 6.0, 9.0], "même position"),
])
def test_irregular_pet_slices_are_refused(tmp_path, z, mot):
    write_pet(tmp_path, _raw(*[10000] * len(z)), z=z)
    with pytest.raises(SystemExit, match=mot):
        load_suv(tmp_path)


def test_slightly_uneven_positions_are_accepted(tmp_path):
    write_pet(tmp_path, _raw(*[10000] * 4), z=[0.0, 3.27, 6.53, 9.8])
    assert load_suv(tmp_path)[1][0] == pytest.approx(3.27, abs=0.01)


@pytest.mark.parametrize("kw, mot", [
    ({"weight": 0}, "Poids"), ({"weight": None}, "Poids"), ({"weight": 7000}, "Poids"),
    ({"dose": 0}, "Activité"), ({"dose": None}, "Activité"), ({"dose": 370}, "Activité"),   # 370 : MBq au lieu de Bq
    ({"half_life": 0}, "période"), ({"half_life": None}, "période"),
    ({"injected": None}, "Heure d'injection"),
])
def test_missing_or_absurd_suv_parameters_are_explained(tmp_path, kw, mot):
    write_pet(tmp_path, _raw(10000, 10000), z=[0.0, 3.0], **kw)
    with pytest.raises(SystemExit, match=mot):
        load_suv(tmp_path)


def _edit(folder, change):
    for p in folder.iterdir():
        ds = pydicom.dcmread(p)
        change(ds, ds.RadiopharmaceuticalInformationSequence[0])
        ds.save_as(p)


@pytest.mark.parametrize("debut, acquis", [("20200101100000.00", "110000"), ("20200101233000", "003000")])
def test_injection_datetime_used_when_time_is_missing(tmp_path, debut, acquis):
    write_pet(tmp_path, _raw(10000, 10000), z=[0.0, 3.0], acquired=acquis)

    def change(ds, rp):
        del rp.RadiopharmaceuticalStartTime
        rp.RadiopharmaceuticalStartDateTime = debut
    _edit(tmp_path, change)
    assert load_suv(tmp_path)[0][0, 0, 0] == pytest.approx(SUV_10000, rel=1e-4)
    info = patient.read_patient_info(tmp_path)
    assert info["Incorporation"] == "60 min" and info["Heure d'injection"] == f"{debut[8:10]}:{debut[10:12]}:00"


def test_absent_tags_are_explained_too(tmp_path):
    write_pet(tmp_path, _raw(10000, 10000), z=[0.0, 3.0])
    _edit(tmp_path, lambda ds, rp: ds.__delattr__("RadiopharmaceuticalInformationSequence"))
    with pytest.raises(SystemExit, match="Activité"):
        load_suv(tmp_path)


def test_injection_time_not_needed_when_corrected_to_injection(tmp_path):
    write_pet(tmp_path, _raw(10000, 10000), z=[0.0, 3.0], decay="ADMIN", injected=None)
    assert load_suv(tmp_path)[0][0, 0, 0] == pytest.approx(SUV_10000_ADMIN, rel=1e-4)


# --- petscan.py : cache des en-têtes ---

@pytest.fixture
def lectures(monkeypatch):
    petscan._headers_cache.clear()
    lus, lire = [], petscan._header
    monkeypatch.setattr(petscan, "_header", lambda p: (lus.append(p), time.sleep(0.01), lire(p))[-1])
    yield lus
    petscan._headers_cache.clear()


def _dossiers(tmp_path, noms):
    out = [tmp_path / n for n in noms]
    for d in out:
        d.mkdir()
        write_pet(d, _raw(1, 1), z=[0.0, 3.0])
    return out


def test_headers_of_two_folders_are_kept(tmp_path, lectures):
    a, b, c = _dossiers(tmp_path, "abc")
    for d in (a, b, a, b):
        assert len(petscan._headers(d)) == 2
    assert len(lectures) == 4                       # chaque fichier lu une fois
    petscan._headers(c)
    assert len(petscan._headers_cache) == 2         # mémoire bornée : le plus ancien est oublié


def test_headers_read_once_by_concurrent_threads(tmp_path, lectures):
    [d] = _dossiers(tmp_path, "a")
    fils = [threading.Thread(target=petscan._headers, args=(d,)) for _ in range(4)]
    for f in fils:
        f.start()
    for f in fils:
        f.join()
    assert len(lectures) == 2


# --- patient.py ---

def test_cached_pet_path_cannot_leave_the_folder(tmp_path):
    seance, autre = _dossiers(tmp_path, ["seance", "autre"])
    for f in ("../autre/pt000", "..\\autre\\pt000", str(autre / "pt000")):
        assert patient.read_patient_sul(seance, {"file": f}) is None
    assert patient.read_patient_sul(seance, {"file": "pt000"})[0]["Poids"] == "70 kg"
