import time

import numpy as np
import pytest

import calc_cache
import store
import viewer
from viewer import State, demo


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Dossier de données isolé + un « dossier de séance » modifiable avec quelques fichiers."""
    monkeypatch.setattr(store, "DIR", tmp_path / "data")
    study = tmp_path / "etude"
    (study / "tep").mkdir(parents=True)
    for i in range(3):
        (study / "tep" / f"f{i}").write_bytes(b"x" * (10 + i))
    return study


def test_on_by_default_and_opt_out_writes_nothing(env, monkeypatch):
    assert calc_cache.enabled() and calc_cache.fingerprint(env)  # activé par défaut
    for off in ("config", "forced"):
        if off == "config":
            store.set_config(calc_cache=False)  # case décochée avant l'ouverture
        else:
            store.set_config(calc_cache=True)
            monkeypatch.setattr(calc_cache, "FORCED_OFF", True)  # --no-calc-cache
        assert calc_cache.fingerprint(env) is None
        calc_cache.save_nodes(env, None, [{"a": 1}])
        assert not (env / calc_cache.NAME).exists() and calc_cache.files([env]) == []


def test_roundtrip_next_to_tep_and_invalidated_by_folder_change(env):
    store.set_config(calc_cache=True)
    fp = calc_cache.fingerprint(env, "uid1")
    lab = np.arange(24, dtype=np.uint8).reshape(2, 3, 4)
    calc_cache.save_organs(env, fp, (lab, {3: {"nom": "Cœur", "volume_ml": 1.5}}))
    calc_cache.save_nodes(env, fp, [{"centre": [1.0, 2.0, 3.0]}])
    calc_cache.save_mips(env, calc_cache.fingerprint(env), {10: np.ones((2, 2), np.float32)})
    assert (env / calc_cache.NAME / "organs.npz").is_file()  # à côté du TEP, rien dans store.DIR
    labels, info = calc_cache.load_organs(env, fp)
    assert (labels == lab).all() and info == {3: {"nom": "Cœur", "volume_ml": 1.5}}
    assert calc_cache.load_nodes(env, fp) == [{"centre": [1.0, 2.0, 3.0]}]
    assert list(calc_cache.load_mips(env, calc_cache.fingerprint(env))) == [10]
    assert calc_cache.load_organs(env, calc_cache.fingerprint(env, "autre-serie-ct")) is None  # autre série CT
    (env / "tep" / "nouveau").write_bytes(b"y")  # un fichier de plus : l'empreinte change
    assert calc_cache.load_organs(env, calc_cache.fingerprint(env, "uid1")) is None


def test_read_only_folder_falls_back_to_data_dir_and_clean(env, monkeypatch):
    store.set_config(calc_cache=True)
    blocker = env.parent / "fichier"
    blocker.write_bytes(b"")
    monkeypatch.setattr(calc_cache, "_inside", lambda f: blocker / calc_cache.NAME)  # mkdir impossible : comme un disque en lecture seule
    fp = calc_cache.fingerprint(env)
    calc_cache.save_nodes(env, fp, [1, 2])
    assert calc_cache.load_nodes(env, fp) == [1, 2]
    assert (store.DIR / "cache").is_dir() and any(f["nom"].endswith("nodes.npz") for f in calc_cache.files([env]))
    assert calc_cache.clean([env]) == 2 and calc_cache.load_nodes(env, fp) is None  # nodes.npz + manifest.json


def test_inactive_when_protection_is_set(env, monkeypatch):
    store.set_config(calc_cache=True)
    monkeypatch.setattr(store, "_secu", lambda: {"chiffre": True})
    assert calc_cache.fingerprint(env) is None


def test_state_organs_reused_from_disk_then_rebuild(env, monkeypatch):
    store.set_config(calc_cache=True)
    calls = []
    suv, sp, ct = demo()
    lab = np.zeros(suv.shape, np.uint8)
    monkeypatch.setattr(viewer, "segment_organs", lambda *a, **k: calls.append(1) or (lab, {}))
    monkeypatch.setattr(viewer, "detect_nodes", lambda *a, **k: [])
    s1 = State()
    s1.set(suv, sp, ct, None, str(env))
    s1._organs(s1.vol, "uid")
    assert calls == [1] and (env / calc_cache.NAME / "organs.npz").is_file()
    s2 = State()
    s2.set(suv, sp, ct, None, str(env))
    s2._organs(s2.vol, "uid")
    assert calls == [1] and s2.organs is not None  # relu depuis le disque, pas recalculé
    s2.cts = {"uid": "uid"}
    assert s2.rebuild_calc() > 0  # fichiers supprimés ; organes, ganglions et MIP repartent en arrière-plan
    for _ in range(100):
        if len(calls) == 2 and (env / calc_cache.NAME / "organs.npz").is_file():
            break
        time.sleep(0.05)
    assert len(calls) == 2  # recalculés une seule fois de plus
