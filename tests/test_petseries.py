"""Choix de la reconstruction TEP : même série pour le volume et le patient, cache distinct, avertissement du suivi."""
import pytest
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

import calc_cache
import petscan
from method_percist import _acq
from patient import read_patient_info


def _series(folder, prefix, recon):
    uid = generate_uid()
    for i in range(3):
        m = FileMetaDataset()
        m.TransferSyntaxUID = ExplicitVRLittleEndian
        m.MediaStorageSOPClassUID, m.MediaStorageSOPInstanceUID = "1.2.840.10008.5.1.4.1.1.128", generate_uid()
        path = str(folder / f"{prefix}{i}")
        d = FileDataset(path, {}, file_meta=m, preamble=b"\0" * 128)
        d.Modality, d.SeriesInstanceUID, d.ReconstructionMethod, d.PatientID = "PT", uid, recon, "X"
        d.is_little_endian, d.is_implicit_VR = True, False
        d.save_as(path)


@pytest.mark.parametrize("order", [("a", "b"), ("b", "a")])
def test_preferred_reconstruction_wins_whatever_the_file_order(tmp_path, monkeypatch, order):
    _series(tmp_path, order[0], "OSEM")
    _series(tmp_path, order[1], "BSREM")
    for recon in ("OSEM", "BSREM"):
        monkeypatch.setattr(petscan, "pet_pref", lambda: recon)
        assert petscan.recon_of(petscan.pet_series(petscan._scan(tmp_path, "PT"))) == recon
        assert read_patient_info(tmp_path)["Reconstruction"] == recon
    monkeypatch.setattr(petscan, "pet_pref", lambda: "absente")  # préférence introuvable : une série quand même
    assert petscan.recon_of(petscan.pet_series(petscan._scan(tmp_path, "PT"))) in ("OSEM", "BSREM")


def test_cache_fingerprint_follows_preference(tmp_path, monkeypatch):
    monkeypatch.setattr(calc_cache, "enabled", lambda: True)
    prints = []
    for recon in ("", "OSEM", "BSREM"):
        monkeypatch.setattr(petscan, "pet_pref", lambda: recon)
        prints.append(calc_cache.fingerprint(tmp_path))
    assert len(set(prints)) == 3


def test_percist_warns_on_other_or_unknown_reconstruction():
    a = {"Activité injectée": "200 MBq", "Poids": "60 kg", "Incorporation": "60 min", "Reconstruction": "OSEM"}
    assert _acq(a, dict(a), "d") == []
    assert "différente" in _acq(a, {**a, "Reconstruction": "BSREM"}, "d")[0]
    assert "non enregistrée" in _acq(a, {k: v for k, v in a.items() if k != "Reconstruction"}, "d")[0]


def test_pool_reload_keeps_sessions_and_reference(tmp_path, monkeypatch):
    import threading

    from series import Series
    monkeypatch.setattr(Series, "_kick", lambda self: None)  # pas de lecture : seule la liste est testée
    se = Series(threading.Event())
    ids = [se.add(str(tmp_path / n)) for n in ("a", "b")]
    old = list(se.items)
    old[0].update(status="ready", full={"suv": 1})
    se.ref_id = ids[1]
    se.reload()
    assert [s["id"] for s in se.items] == ids and se.ref_id == ids[1]
    assert all(s["status"] == "pending" and not s["full"] for s in se.items) and all(s["removed"] for s in old)
