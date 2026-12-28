"""scripts/mesure_score.py : lecture de la segmentation DICOM, zone masquée, reprise et résumé, sur données synthétiques."""
import importlib.util
from pathlib import Path

import numpy as np
import pytest
from pydicom.dataset import Dataset

from dicom_synth import _save, write_ct, write_pet

_spec = importlib.util.spec_from_file_location("mesure_score", Path(__file__).parents[1] / "scripts" / "mesure_score.py")
ms = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ms)


def _seg(folder, masque, z, x0=0.0, y0=0.0, sens=(1, 0, 0, 0, 1, 0)):
    ds = Dataset()
    ds.Modality, ds.Rows, ds.Columns, ds.NumberOfFrames = "SEG", *masque.shape[1:], len(z)
    ds.SamplesPerPixel, ds.PhotometricInterpretation, ds.PixelRepresentation = 1, "MONOCHROME2", 0
    ds.BitsAllocated, ds.BitsStored, ds.HighBit = 1, 1, 0
    ds.PixelData = np.packbits(masque.astype(np.uint8).ravel(), bitorder="little").tobytes()
    ds.PerFrameFunctionalGroupsSequence = []
    for zk in z:
        f, p = Dataset(), Dataset()
        p.ImagePositionPatient = [x0, y0, zk]
        f.PlanePositionSequence = [p]
        ds.PerFrameFunctionalGroupsSequence.append(f)
    commun, o = Dataset(), Dataset()
    o.ImageOrientationPatient = list(sens)
    commun.PlaneOrientationSequence = [o]
    ds.SharedFunctionalGroupsSequence = [commun]
    folder.mkdir(parents=True)
    _save(folder / "1.dcm", ds, "1.2.840.10008.5.1.4.1.1.66.4")


def test_segmentation_is_placed_by_position_not_by_order(tmp_path):
    m = np.zeros((4, 8, 8), bool)
    m[1, 2, 3] = m[3, 6, 5] = True
    z = [0.0, 3.0, 6.0, 9.0]
    _seg(tmp_path / "s", m[::-1], z[::-1], 5.0, -7.0)                  # coupes écrites de la tête aux pieds
    g = lambda origine: ms.lire_seg(tmp_path / "s", m.shape, (3.0, 2.0, 2.0), origine)
    assert np.array_equal(g((z, -7.0, 5.0)), m)
    _seg(tmp_path / "inverse", m[:, ::-1], z, 5.0, -7.0 + 7 * 2.0, (1, 0, 0, 0, -1, 0))   # lignes écrites de bas en haut
    assert np.array_equal(ms.lire_seg(tmp_path / "inverse", m.shape, (3.0, 2.0, 2.0), (z, -7.0, 5.0)), m)
    for faux in ((z, -7.0, 9.0), ([v + 40 for v in z], -7.0, 5.0)):    # autre grille : refus, jamais un décalage silencieux
        with pytest.raises(ValueError):
            g(faux)


def test_exam_matches_annotations_and_ignores_the_masked_zone():
    from test_petscan import _phantom
    suv, sp, lab = _phantom()
    seg = np.zeros(lab.shape, bool)
    seg[43:48, 73:78, 73:78] = True                                    # la grosse lésion
    seg[2, 95, 95] = True                                              # lésion annotée que rien ne détecte
    seg[58, 5:8, 5:8] = True
    suv[57:] = 0                                                       # zone masquée : sa lésion ne compte pas comme manquée
    x = {"patient": "p", **ms.examen(suv, np.full(suv.shape, 40, np.int16), seg, sp, (lab, {}))}
    assert x["foie"] and (x["annotees"], x["masquees"], x["touchees"]) == (2, 1, 1)
    assert [f["suv_max"] for f in x["fixations"] if f["y"]] == [20.0] and any(not f["y"] for f in x["fixations"])
    t = ms.bilan([x, {**x, "patient": "q", "annotees": 0, "masquees": 0, "touchees": 0, "fixations": []}, {**x, "annotees": 0, "fixations": []}])
    assert "3 examens de 2 patients, dont 1 avec" in t and "examens sans lésion : 0 / 1" in t


def test_one_exam_from_dicom_then_reread(tmp_path, monkeypatch):
    d, z = tmp_path / "PAT" / "examen-00001", [3.0 * k for k in range(20)]
    raw = np.full((20, 24, 24), 500, np.uint16)
    raw[9:12, 10:13, 10:13] = 60000
    for nom in ("1-CT", "2-PET"):
        (d / nom).mkdir(parents=True)
    write_pet(d / "2-PET", raw, z)
    write_ct(d / "1-CT", np.full((20, 48, 48), 40), z)
    assert "incomplet" in ms.mesurer(d, tmp_path, True)["erreur"]       # segmentation pas encore reçue
    _seg(d / "300-Segmentation-1", raw > 1000, z)
    x = ms.mesurer(d, tmp_path, True)
    assert (x["patient"], x["annotees"], x["touchees"]) == ("PAT", 1, 1) and x["fixations"][0]["y"]
    monkeypatch.setattr(ms.petscan, "load_suv", None)                  # déjà mesuré : relu, pas recalculé
    assert ms.mesurer(d, tmp_path, True) == x


def test_totalsegmentator_runs_once_per_exam(tmp_path, monkeypatch):
    ct, suv = np.full((20, 24, 24), 40, np.int16), np.ones((20, 24, 24), np.float32)
    brut, appels = np.zeros(ct.shape, np.uint8), []
    brut[8:12, 8:12, 8:12] = 5
    monkeypatch.setattr(ms.totalseg, "_run", lambda c, sp: appels.append(1) or brut.copy())
    a, b = (ms.organes_ts(suv, ct, (4.0, 4.0, 4.0), tmp_path / "x-totalseg.npz") for _ in range(2))
    assert len(appels) == 1 and np.array_equal(a[2], b[2]) and (a[2][8:12, 8:12, 8:12] == 5).all()
    with np.load(tmp_path / "x-totalseg.npz") as z:
        assert np.array_equal(z["labels"], brut)                       # sortie du modèle, sans les retouches des règles
    assert [f.name for f in tmp_path.iterdir()] == ["x-totalseg.npz"]


def test_average_precision_and_fixed_lots():
    f = [{"y": y, "score": s} for y, s in ((True, 9), (False, 8), (True, 7))]
    assert ms.precision(f, lambda g: g["score"]) == pytest.approx((1 + 2 / 3) / 2)
    assert ms.precision([{"y": False, "score": 1}], lambda g: g["score"]) is None
    n = [ms.lot(f"P{i}") for i in range(400)]
    assert 60 < n.count("reglage") < 140 and n == [ms.lot(f"P{i}") for i in range(400)]
