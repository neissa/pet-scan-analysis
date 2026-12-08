"""Chaîne DICOM -> SUV et DICOM -> HU sur des séries synthétiques, valeurs attendues calculées à la main."""
import numpy as np
import pytest

from dicom_synth import write_ct, write_pet
from petscan import load_ct, load_suv

# 70 kg, 370 MBq de 18F (T½ 6586,2 s), 60 min après l'injection :
# dose restante = 370e6 × 2^(-3600/6586,2) = 253,314 MBq ; SUV = Bq/ml × 70000 / 253,314e6
SUV_10000 = 2.7634          # SUV de 10 000 Bq/ml
SUV_10000_ADMIN = 1.8919    # image déjà corrigée à l'injection : 10000 × 70000 / 370e6


def _raw(*values):
    return [np.full((4, 5), v, np.uint16) for v in values]


def test_suv_slope_per_slice_slices_sorted_and_geometry(tmp_path):
    # écrites dans le désordre (z = 6, 0, 3) ; chaque coupe a sa pente : 5000×2, 10000×1, 2500×4 = 10000 Bq/ml partout
    write_pet(tmp_path, _raw(5000, 10000, 2500), z=[6.0, 0.0, 3.0], slopes=[2.0, 1.0, 4.0], x0=-10.0, y0=20.0, ps=(4.0, 5.0))
    suv, spacing, (zs, y0, x0) = load_suv(tmp_path)
    assert suv.shape == (3, 4, 5) and suv.dtype == np.float32
    assert spacing == (3.0, 4.0, 5.0) and list(zs) == [0.0, 3.0, 6.0] and (y0, x0) == (20.0, -10.0)
    assert np.allclose(suv, SUV_10000, rtol=1e-4)


def test_suv_follows_slice_position_not_file_order(tmp_path):
    write_pet(tmp_path, _raw(30000, 10000, 20000), z=[6.0, 0.0, 3.0])
    suv, *_ = load_suv(tmp_path)
    assert suv[:, 0, 0] == pytest.approx([SUV_10000, 2 * SUV_10000, 3 * SUV_10000], rel=1e-4)


def test_suv_injection_before_midnight(tmp_path):
    write_pet(tmp_path, _raw(10000, 10000), z=[0.0, 3.0], injected="233000", acquired="003000")
    assert load_suv(tmp_path)[0][0, 0, 0] == pytest.approx(SUV_10000, rel=1e-4)


def test_series_already_corrected_to_injection_time_is_not_decayed_twice(tmp_path):
    write_pet(tmp_path, _raw(10000, 10000), z=[0.0, 3.0], decay="ADMIN")
    assert load_suv(tmp_path)[0][0, 0, 0] == pytest.approx(SUV_10000_ADMIN, rel=1e-4)


def test_missing_decay_correction_tag_means_start(tmp_path):
    write_pet(tmp_path, _raw(10000, 10000), z=[0.0, 3.0], decay=None)
    assert load_suv(tmp_path)[0][0, 0, 0] == pytest.approx(SUV_10000, rel=1e-4)


@pytest.mark.parametrize("kw, mot", [
    ({"decay": "NONE"}, "décroissance"),
    ({"injected": "100100", "acquired": "100000"}, "injection"),  # acquisition 1 min avant l'injection : pas +24 h
    ({"units": "CNTS"}, "unités"),
    ({"orientation": (1, 0, 0, 0, 0, -1)}, "axiales"),
])
def test_series_that_cannot_give_a_right_suv_is_refused(tmp_path, kw, mot):
    write_pet(tmp_path, _raw(10000, 10000), z=[0.0, 3.0], **kw)
    with pytest.raises(SystemExit, match=mot):
        load_suv(tmp_path)


def test_ct_resampled_on_pet_grid_with_offsets_and_air_outside(tmp_path):
    # CT : coupes de z = -2 à 10 (pas 4), pixels de 2 mm à partir de x = -8, y = -6 ; HU = x + 2y + 3z (mm).
    # L'interpolation linéaire d'une fonction linéaire est exacte : chaque voxel TEP doit lire HU(sa position).
    zc, yc, xc = np.array([-2.0, 2.0, 6.0, 10.0]), -6.0 + 2.0 * np.arange(20), -8.0 + 2.0 * np.arange(24)
    write_ct(tmp_path, [xc[None, :] + 2 * yc[:, None] + 3 * z for z in zc], z=zc, x0=-8.0, y0=-6.0)
    zp, spacing, shape = np.array([0.0, 4.0, 8.0, 12.0]), (4.0, 4.0, 4.0), (4, 5, 6)
    ct = load_ct(tmp_path, shape, spacing, (zp, 0.0, 0.0))
    z, y, x = np.meshgrid(zp[:3], 4.0 * np.arange(5), 4.0 * np.arange(6), indexing="ij")
    assert ct.shape == shape
    assert np.abs(ct[:3] - (x + 2 * y + 3 * z)).max() <= 1  # int16 : au plus 1 HU de troncature
    assert (ct[3] == -1000).all()                            # z = 12 hors du CT : air


def test_ct_outside_in_plane_is_air_and_no_ct_is_none(tmp_path):
    write_pet(tmp_path, _raw(1, 1), z=[0.0, 4.0])
    assert load_ct(tmp_path, (2, 4, 5), (4.0, 4.0, 4.0), (np.array([0.0, 4.0]), 0.0, 0.0)) is None
    ct_dir = tmp_path / "ct"
    ct_dir.mkdir()
    write_ct(ct_dir, [np.full((4, 4), 40)] * 2, z=[0.0, 4.0])  # CT de 6 mm de côté, TEP de 16 mm
    ct = load_ct(ct_dir, (2, 4, 4), (4.0, 4.0, 4.0), (np.array([0.0, 4.0]), 0.0, 0.0))
    assert ct[0, 0, 0] == 40 and ct[0, 3, 3] == -1000
