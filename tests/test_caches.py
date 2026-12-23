"""Fenêtre « Caches » (état, suppression, recréation) et reprise d'un calcul TotalSegmentator après copie du dossier."""
import json
import os
import threading
import time
import types

import numpy as np
import pytest

import calc_cache
import rebuild
import store
import totalseg


@pytest.fixture
def study(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DIR", tmp_path / "data")
    d = tmp_path / "exam"
    d.mkdir()
    (d / "a").write_bytes(b"1234")
    return str(d)


def _ts(shape=(4, 4, 4)):
    return np.ones(shape, np.uint8), {4: {"nom": "Foie"}}, np.full(shape, 5, np.uint8)


def test_totalseg_cache_survives_a_copy_but_not_a_change(study):
    calc_cache.save_organs(study, calc_cache.fingerprint(study, "ct1"), _ts(), "ct1")
    os.utime(os.path.join(study, "a"), (1, 1))                  # copie sur tablette : les dates changent
    fp = calc_cache.fingerprint(study, "ct1")
    assert len(calc_cache.load_organs(study, fp, None, "ct1")) == 3
    assert len(calc_cache.load_organs(study, fp, "totalseg", "ct1")) == 3
    assert calc_cache.load_organs(study, fp, "regles", "ct1") is None
    assert calc_cache.inventory(study)["totalseg"]["etat"] in ("ok", "present")
    assert calc_cache.load_organs(study, fp, "totalseg", "autre-ct") is None
    with open(os.path.join(study, "a"), "ab") as f:             # contenu changé : périmé
        f.write(b"x")
    assert calc_cache.load_organs(study, calc_cache.fingerprint(study, "ct1"), None, "ct1") is None


def test_each_ct_series_keeps_its_own_organs(study):
    """Afficher une autre série CT ne doit pas rendre périmés (ni écraser) les organes et ganglions de la première."""
    a, b = calc_cache.fingerprint(study, "ct1"), calc_cache.fingerprint(study, "ct2")
    calc_cache.save_organs(study, a, _ts(), "ct1")
    calc_cache.save_nodes(study, a, [{"n": 1}], "totalseg", "ct1")
    calc_cache.save_organs(study, b, _ts((2, 2, 2)), "ct2")
    assert calc_cache.load_organs(study, a, "totalseg", "ct1")[0].shape == (4, 4, 4)
    assert calc_cache.load_organs(study, b, "totalseg", "ct2")[0].shape == (2, 2, 2)
    assert calc_cache.load_nodes(study, a, "totalseg", "ct1") == [{"n": 1}] and calc_cache.load_nodes(study, b, "totalseg", "ct2") is None
    assert calc_cache.active_method(study, a, "ct1") == "totalseg"
    assert calc_cache.delete(study, "totalseg") == 3 and calc_cache.load_organs(study, a, "totalseg", "ct1") is None


def test_inventory_and_delete_one_group(study):
    fp = calc_cache.fingerprint(study)
    calc_cache.save_mips(study, fp, {10: np.zeros((3, 3), np.uint8)})
    calc_cache.save_organs(study, fp, _ts(), None)
    inv = calc_cache.inventory(study)
    assert inv["mip"]["etat"] == "ok" and inv["mip"]["octets"] > 0 and inv["volume"] == {"etat": "absent", "octets": 0}
    assert calc_cache.delete(study, "totalseg") == 1
    assert calc_cache.inventory(study)["totalseg"]["etat"] == "absent" and calc_cache.load_mips(study, fp) is not None


def _state(study):
    item = {"id": "1", "folder": study, "date": "2000-01-31", "pid": "p"}
    series = types.SimpleNamespace(sorted=lambda: [item], retry=lambda sid: True)
    return types.SimpleNamespace(series=series, cjob=None, vol=None, cancel={"cache": threading.Event()})


def _wait(state):
    for _ in range(200):
        if not state.cjob["running"]:
            return state.cjob
        time.sleep(0.05)
    raise AssertionError("recréation non terminée")


def test_rebuild_writes_totalseg_and_keeps_the_old_one_on_failure(study, monkeypatch):
    suv, ct = np.ones((4, 4, 4), np.float32), np.zeros((4, 4, 4), np.int16)
    monkeypatch.setattr(calc_cache, "load_full", lambda f, fp: {"suv": suv, "ct": ct, "spacing": (4, 4, 4), "uid": "ct1"})
    monkeypatch.setattr(totalseg, "python", lambda: "py")
    monkeypatch.setattr(totalseg, "segment", lambda *a: _ts())
    monkeypatch.setattr(rebuild, "detect_nodes", lambda *a: [])
    state = _state(study)
    assert rebuild.start(state, None, ["totalseg"]) is None
    job = _wait(state)
    assert job["errors"] == [] and job["done"] == job["total"] == 1
    fp = calc_cache.fingerprint(study, "ct1")
    assert len(calc_cache.load_organs(study, fp, "totalseg", "ct1")) == 3 and calc_cache.load_nodes(study, fp, "totalseg", "ct1") == []

    def boom(*a):
        raise RuntimeError("panne voulue")
    monkeypatch.setattr(totalseg, "segment", boom)
    rebuild.start(state, ["1"], ["totalseg"])
    assert "panne voulue" in _wait(state)["errors"][0]
    assert calc_cache.load_organs(study, fp, "totalseg", "ct1") is not None
    monkeypatch.setattr(totalseg, "python", lambda: None)       # tablette : TotalSegmentator ne se recrée pas
    assert "Rien à recréer" in rebuild.start(state, None, ["totalseg"])
    json.dumps(rebuild.status(state))


def test_rebuild_cli_skips_done_sessions_and_counts_failures(monkeypatch, capsys):
    """`python rebuild.py <dossier>` (conteneur totalseg) : une séance déjà calculée est passée, un échec est compté."""
    import calc_cache, rebuild, totalseg, viewer
    monkeypatch.setattr(totalseg, "python", lambda: "python")
    monkeypatch.setattr(calc_cache, "enabled", lambda: True)
    monkeypatch.setattr(viewer, "subdirs", lambda root: {"single": False, "dirs": [{"path": f"{root}/{n}"} for n in ("a", "b", "c", "d", "e")]})
    monkeypatch.setattr(rebuild, "ct_series", lambda f: {} if f.endswith("d") else {"uid": []})
    monkeypatch.setattr(calc_cache, "signature", lambda f: "sig")
    monkeypatch.setattr(calc_cache, "fingerprint", lambda f, u=None, sig=None: "fp")
    saved = {"/data/a"}  # dossiers dont le cache est relisible
    monkeypatch.setattr(calc_cache, "load_organs", lambda f, *a: () if f in saved else None)
    seen = []

    def session(state, job, s, groups):
        seen.append((s["folder"], groups))
        assert not state.cancel["cache"].is_set()
        if s["folder"].endswith("c"):
            job["errors"].append("c : séance illisible.")
        elif s["folder"].endswith("b"):
            saved.add(s["folder"])  # e : calculé mais rien de relisible après coup
    monkeypatch.setattr(rebuild, "_session", session)
    assert rebuild.main(["/data"]) == 2
    assert seen == [(f"/data/{n}", ["totalseg"]) for n in "bce"]
    out = capsys.readouterr()
    assert "a : déjà calculé." in out.out and "b : fait" in out.out and "c : échec." in out.out and "illisible" in out.err
    assert "d : passé" in out.out and "e : échec." in out.out and "non enregistrés" in out.err
