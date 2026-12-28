import json
import time
from pathlib import Path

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
    assert any((env / calc_cache.NAME).glob("organs_regles*.npz"))  # à côté du TEP, rien dans store.DIR
    labels, info = calc_cache.load_organs(env, fp)
    assert (labels == lab).all() and info == {3: {"nom": "Cœur", "volume_ml": 1.5}}
    assert calc_cache.load_nodes(env, fp) == [{"centre": [1.0, 2.0, 3.0]}]
    assert list(calc_cache.load_mips(env, calc_cache.fingerprint(env))) == [10]
    assert calc_cache.load_organs(env, calc_cache.fingerprint(env, "autre-serie-ct")) is None  # autre série CT
    for d in (env, env / "tep"):  # desktop.ini écrit par l'Explorateur Windows : l'empreinte ne change pas
        (d / "desktop.ini").write_bytes(b"[.ShellClassInfo]")
    assert calc_cache.fingerprint(env, "uid1") == fp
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
    assert (store.DIR / "cache").is_dir() and any(f["nom"].endswith("nodes_regles.npz") for f in calc_cache.files([env]))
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
    assert calls == [1] and any((env / calc_cache.NAME).glob("organs_regles*.npz"))
    s2 = State()
    s2.set(suv, sp, ct, None, str(env))
    s2._organs(s2.vol, "uid")
    assert calls == [1] and s2.organs is not None  # relu depuis le disque, pas recalculé
    s2.cts = {"uid": "uid"}
    assert s2.rebuild_calc() > 0  # fichiers supprimés ; organes, ganglions et MIP repartent en arrière-plan
    for _ in range(100):
        if len(calls) == 2 and any((env / calc_cache.NAME).glob("organs_regles*.npz")):
            break
        time.sleep(0.05)
    assert len(calls) == 2  # recalculés une seule fois de plus


def test_full_volume_roundtrip_exact_and_cleaned(env):
    store.set_config(calc_cache=True)
    fp = calc_cache.fingerprint(env)
    rng = np.random.default_rng(1)
    suv, ct = rng.random((4, 5, 6)).astype(np.float32) * 20, rng.integers(-1000, 1500, (4, 5, 6)).astype(np.int16)
    origin = (np.array([1.5, 4.0, 6.5, 9.0]), -100.25, -90.5)
    assert calc_cache.load_full(env, fp) is None and not calc_cache.full_cached(env, fp)
    calc_cache.save_full(env, fp, suv, ct, (2.5, 1.5, 1.5), origin, "uid.1", [{"uid": "uid.1", "desc": "CT", "n": 4, "couverture": 1.0}])
    z = calc_cache.load_full(env, fp)
    assert np.array_equal(z["suv"], suv) and z["suv"].dtype == np.float32 and np.array_equal(z["ct"], ct)   # sans perte
    assert z["spacing"] == (2.5, 1.5, 1.5) and z["uid"] == "uid.1" and np.array_equal(z["origin"][0], origin[0]) and z["origin"][1:] == origin[1:]
    assert z["choices"][0]["desc"] == "CT" and calc_cache.full_cached(env, fp)
    calc_cache.save_full(env, fp, suv * 2, None, (1, 1, 1), origin, None, [])   # déjà écrit : inchangé
    assert np.array_equal(calc_cache.load_full(env, fp)["suv"], suv)
    (env / "tep" / "f9").write_bytes(b"new")                                      # le dossier change : volume relu
    assert calc_cache.load_full(env, calc_cache.fingerprint(env)) is None
    assert any(f["nom"].endswith("full_suv.npy") for f in calc_cache.files([env]))
    assert calc_cache.clean([env]) >= 4 and calc_cache.load_full(env, fp) is None


def test_tablet_adopts_recon_read_on_pc(env):
    """Réglage « reconstruction préférée » posé sur le PC, absent de la tablette : la tablette reprend la reconstruction notée dans
    le cache, donc mêmes SUV et même empreinte (sinon tout était relu, et TotalSegmentator « pas disponible »)."""
    store.set_config(calc_cache=True, pet_recon="OSEM")
    pc = calc_cache.fingerprint(env, "uid1")
    calc_cache.save_full(env, calc_cache.fingerprint(env), np.ones((2, 2, 2), np.float32), None, (1, 1, 1),
                         (np.array([0.0, 1.0]), 0.0, 0.0), None, [], {"file": "tep\\f0", "acq": "", "recon": "OSEM"})
    calc_cache.save_organs(env, pc, (np.zeros((2, 2, 2), np.uint8), {}, np.zeros(1)), "uid1")
    store.set_config(pet_recon="")                                                        # tablette
    assert calc_cache.fingerprint(env, "uid1") == pc and store.config()["pet_recon"] == "OSEM"
    assert calc_cache.load_organs(env, pc, "totalseg", "uid1") is not None


def test_pet_file_written_on_windows_read_elsewhere(env, monkeypatch):
    import patient
    seen = []
    monkeypatch.setattr(patient, "_header", lambda p: seen.append(p.parts[-2:]))
    patient.read_patient_sul(env, {"file": "tep\\f0"})
    assert seen == [("tep", "f0")]


def test_full_volume_without_ct_and_disabled(env):
    store.set_config(calc_cache=True)
    fp = calc_cache.fingerprint(env)
    calc_cache.save_full(env, fp, np.ones((2, 2, 2), np.float32), None, (1, 1, 1), (np.array([0.0, 1.0]), 0.0, 0.0), None, [])
    assert calc_cache.load_full(env, fp)["ct"] is None
    store.set_config(calc_cache=False)
    assert calc_cache.fingerprint(env) is None and calc_cache.load_full(env, None) is None


def test_clean_one_folder_only(env, tmp_path):
    store.set_config(calc_cache=True)
    other = tmp_path / "autre"
    (other / "tep").mkdir(parents=True)
    (other / "tep" / "f0").write_bytes(b"y")
    for f in (env, other):
        calc_cache.save_nodes(f, calc_cache.fingerprint(f), [{"a": 1}])
    assert calc_cache.folder_bytes(env) > 0 and calc_cache.folder_bytes(other) > 0
    assert calc_cache.clean_folder(env) >= 1
    assert calc_cache.folder_bytes(env) == 0 and calc_cache.folder_bytes(other) > 0   # l'autre séance garde son cache


def test_concurrent_writers_keep_every_manifest_entry(env):
    """Volume, liste, MIP et organes s'écrivent depuis des fils différents : aucune entrée du manifeste ne doit se perdre."""
    import threading
    store.set_config(calc_cache=True)
    fp = calc_cache.fingerprint(env)
    kinds = [f"k{i}" for i in range(24)]
    ts = [threading.Thread(target=calc_cache.save, args=(env, k, fp), kwargs={"a": np.zeros(3)}) for k in kinds]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert all(calc_cache.load(env, k, fp) is not None for k in kinds)
    assert set(calc_cache._manifest(calc_cache._inside(env))) == set(kinds)    # aucune rangée dans le dossier de repli


def test_a_reader_never_makes_a_writer_lose_its_entry(env, monkeypatch):
    """Windows refuse de remplacer le manifeste pendant qu'un autre fil le lit : l'écriture attend la fin de la lecture."""
    import threading
    store.set_config(calc_cache=True)
    fp, d, ouvert = calc_cache.fingerprint(env), calc_cache._inside(env), threading.Event()
    assert calc_cache.save(env, "k0", fp, a=np.zeros(3))
    lit = Path.read_text

    def lent(p, *a, **k):
        if threading.current_thread() is not lecteur or p.name != calc_cache.MANIFEST:
            return lit(p, *a, **k)
        with open(p, encoding="utf-8") as f:
            ouvert.set()
            time.sleep(0.3)
            return f.read()
    monkeypatch.setattr(Path, "read_text", lent)
    lecteur = threading.Thread(target=calc_cache._manifest, args=(d,))
    lecteur.start()
    assert ouvert.wait(5) and calc_cache.save(env, "k1", fp, a=np.zeros(3))
    lecteur.join()
    assert set(calc_cache._manifest(d)) == {"k0", "k1"}


def test_alignments_against_two_references_both_kept(env):
    """La liste aligne sur la référence par défaut puis sur celle enregistrée : les deux restent en cache (avant, la 2e écrasait
    la 1re et les deux étaient recalculées à chaque ouverture)."""
    store.set_config(calc_cache=True)
    fp = calc_cache.fingerprint(env)
    k1, k2 = calc_cache.align_key(fp, "ref1"), calc_cache.align_key(fp, "ref2")
    calc_cache.save_align(env, k1, np.eye(3), np.zeros(3), {"status": "aligned"})
    calc_cache.save_align(env, k2, 2 * np.eye(3), np.ones(3), {"status": "aligned"})
    assert calc_cache.load_align(env, k1)[0][0, 0] == 1 and calc_cache.load_align(env, k2)[0][0, 0] == 2
    assert calc_cache.load_align(env, None) is None
    calc_cache.delete(env, "pool")
    assert calc_cache.load_align(env, k1) is None and not list((env / calc_cache.NAME).glob("align*"))


def test_follow_alignment_kept_on_disk_and_reused_without_reference_ct(env, tmp_path, monkeypatch):
    """Suivi : le recalage d'une séance sur la référence est gardé dans le cache de la séance ; à la réouverture il sert sans
    le CT de référence ; une lésion qui a changé de voxel de référence est seule recentrée. La clé ne dépend pas du patient local."""
    import followup
    from test_viewer import _get, _post, _server, _session
    store.set_config(calc_cache=True)
    ref, sp = tmp_path / "ref", (2.0, 2.0, 2.0)
    ref.mkdir()
    (ref / "f").write_bytes(b"x")
    pat = lambda date: {"Identifiant": "PH-0001", "Naissance": "01/01/1950", "Date de l'examen": date}
    state = State()
    srv = _server(state)
    try:
        suv, ct, lab = _session((0, 0, 0), 8.0)
        state.set(suv, sp, ct, pat("01/04/2026"), str(ref))
        state.organs = (lab, {})
        key = _post(srv, "/ref/define", {"lesions": [{"vox": [40, 45, 30]}]})["key"]
        suv2, ct2, lab2 = _session((3, -4, 5), 6.0)

        def reopen(ref_ct):
            state.set(suv2.copy(), sp, ct2, pat("01/07/2026"), str(env))
            state.organs, state._refct = (lab2, {}), (str(ref), ref_ct)
            return json.loads(_get(srv, f"/follow?key={key}&thr=3")[1])
        a = reopen(ct)
        assert a["method"].startswith("squelette") and list((env / calc_cache.NAME).glob("follow@*.npz"))
        b = reopen(None)  # CT de référence indisponible : sans le cache, le recalage retomberait sur les coordonnées DICOM
        assert b == a and b["rows"]["L1"]["peak"] == [43, 41, 35]
        assert _post(srv, "/ref/record", {"key": key}) == {"ok": True}  # suivi relu du cache : enregistrable comme un autre
        # la date enregistrée garde la position de la lésion : la page l'affiche à la réouverture, avant tout calcul
        assert store.load_map(key)["dates"]["01/07/2026"]["values"]["L1"]["peak"] == [43, 41, 35]
        m = store.load_map(key)
        m["lesions"][0]["vox"] = [41, 45, 30]
        store.save_map(key, m)
        # lésion replacée : elle seule est recentrée (CT de référence relu pour elle), le recalage global du cache est gardé
        monkeypatch.setattr(followup, "estimate_shift", lambda *a: pytest.fail("recalage global refait"))
        c = reopen(ct)
        assert c["method"] == a["method"] and c["shift_mm"] == a["shift_mm"] and c["rows"]["L1"]["peak"] == [43, 41, 35]
        assert calc_cache.load_follow(str(env), calc_cache.align_key(state.fp(str(env)), calc_cache.fingerprint(str(ref))))["vox"] == {"L1": [41, 45, 30]}
        assert calc_cache.delete(env, "pool") and not list((env / calc_cache.NAME).glob("follow@*"))
    finally:
        srv.shutdown()


def test_old_full_volume_gets_its_recon_noted_on_pc(env, monkeypatch):
    """Volume complet écrit par une version sans le champ recon : le PC (réglage posé) le note d'après l'en-tête du fichier PET
    de référence ; la tablette sans réglage retrouve ensuite la même empreinte."""
    store.set_config(calc_cache=True, pet_recon="OSEM")
    fp = calc_cache.fingerprint(env)
    calc_cache.save_full(env, fp, np.ones((2, 2, 2), np.float32), None, (1, 1, 1),
                         (np.array([0.0, 1.0]), 0.0, 0.0), None, [], {"file": "tep\\f0", "acq": ""})
    read = []
    monkeypatch.setattr(calc_cache.petscan, "_header", lambda p: read.append(p.name) or {"ReconstructionMethod": "OSEM"})
    assert calc_cache.fingerprint(env) == fp and read == ["f0"]                             # un seul fichier lu
    calc_cache.fingerprint(env)
    assert read == ["f0"]                                                                     # noté : plus relu
    store.set_config(pet_recon="")                                                            # tablette
    assert calc_cache.fingerprint(env) == fp and store.config()["pet_recon"] == "OSEM"


def test_cache_read_without_setting_kept_after_setting_same_recon(env, monkeypatch):
    """Cache écrit sans réglage, puis réglage adopté (autre dossier) : même reconstruction dans l'en-tête -> même empreinte, rien
    n'est relu ; autre reconstruction -> autre empreinte (autres SUV)."""
    store.set_config(calc_cache=True, pet_recon="")
    fp, fpo = calc_cache.fingerprint(env), calc_cache.fingerprint(env, "uid1")
    calc_cache.save_full(env, fp, np.ones((2, 2, 2), np.float32), None, (1, 1, 1),
                         (np.array([0.0, 1.0]), 0.0, 0.0), None, [], {"file": "tep\\f0", "acq": "", "recon": ""})
    full = calc_cache._inside(env) / "full.json"
    meta = json.loads(full.read_text(encoding="utf-8"))
    meta["pet"].pop("recon")                                                                  # écrit sans réglage
    full.write_text(json.dumps(meta), encoding="utf-8")
    monkeypatch.setattr(calc_cache.petscan, "_header", lambda p: {"ReconstructionMethod": "OSEM"})
    store.set_config(pet_recon="OSEM")
    assert calc_cache.fingerprint(env) == fp and calc_cache.fingerprint(env, "uid1") == fpo
    calc_cache._READ_AS.clear()
    monkeypatch.setattr(calc_cache.petscan, "_header", lambda p: {"ReconstructionMethod": "VPHDS"})
    assert calc_cache.fingerprint(env) != fp


def test_damaged_cache_file_counts_as_missing(env):
    """Fichier .npz abîmé (copie sur carte SD, CRC faux) : load rend None (recalcul) au lieu de lever BadZipFile, qui laissait
    le calcul du MIP bloqué à 3 % sans message."""
    store.set_config(calc_cache=True)
    fp = calc_cache.fingerprint(env)
    calc_cache.save_mips(env, fp, {10: np.arange(4000, dtype=np.float32).reshape(40, 100)})
    f = calc_cache._inside(env) / "mips.npz"
    b = bytearray(f.read_bytes())
    b[len(b) // 3] ^= 0xFF                                                                   # un octet des données change
    f.write_bytes(bytes(b))
    assert calc_cache.load_mips(env, fp) is None


def test_one_folder_walk_for_mip_and_organs(env, monkeypatch):
    """Chargement, MIP et organes partagent un seul parcours du dossier (~2,5 s chacun sur une carte SD de téléphone)."""
    store.set_config(calc_cache=True)
    walks, real = [], calc_cache._signature
    monkeypatch.setattr(calc_cache, "_signature", lambda f: walks.append(f) or real(f))
    monkeypatch.setattr(viewer, "segment_organs", lambda suv, *a, **k: (np.zeros(suv.shape, np.uint8), {}))
    monkeypatch.setattr(viewer, "detect_nodes", lambda *a, **k: [])
    suv, sp, ct = demo()
    s = State()
    s.set(suv, sp, ct, None, str(env))  # lance le MIP en arrière-plan
    s._organs(s.vol, "uid")
    for _ in range(400):
        if calc_cache.load_mips(str(env), s.fp(str(env))) is not None:
            break
        time.sleep(0.05)
    assert calc_cache.load_mips(str(env), s.fp(str(env))) is not None and len(walks) == 1


def test_copy_to_exfat_card_keeps_fingerprint(env, tmp_path):
    """Une carte exFAT garde les dates à 2 s près (305,489 s -> 306 s) : même empreinte, le cache copié reste valable."""
    import os
    store.set_config(calc_cache=True)
    copy = tmp_path / "carte"
    (copy / "tep").mkdir(parents=True)
    for i, f in enumerate(sorted((env / "tep").iterdir())):
        (copy / "tep" / f.name).write_bytes(f.read_bytes())
        os.utime(f, ns=(0, (1_795_627_300 + i) * 10**9 + 489_000_000))
        os.utime(copy / "tep" / f.name, ns=(0, (1_795_627_300 + i + 2 - i % 2) * 10**9))  # carte : 2 s supérieures (300,489 -> 302)
    assert calc_cache.fingerprint(str(env)) == calc_cache.fingerprint(str(copy))
    os.utime(copy / "tep" / f.name, ns=(0, 1_795_627_310 * 10**9))  # fichier vraiment modifié : autre empreinte
    assert calc_cache.fingerprint(str(env)) != calc_cache.fingerprint(str(copy))


def test_reference_ct_read_from_full_volume_cache_and_no_auto_show_while_a_work_opens(env, monkeypatch):
    """CT de la référence du suivi : pris dans le volume complet du cache, sans relire le DICOM. Travail en cours d'ouverture :
    la première séance lue n'est pas affichée d'office (la page affiche la séance A du travail)."""
    ct = np.arange(24, dtype=np.int16).reshape(2, 3, 4)
    calc_cache.save_full(env, calc_cache.fingerprint(env), np.zeros(ct.shape, np.float32), ct, (2.0, 1.0, 1.0), (np.zeros(2), 0.0, 0.0), "u", [])
    monkeypatch.setattr(viewer, "load_suv", lambda *a, **k: pytest.fail("DICOM relu"))
    state, opened = State(), []
    assert np.array_equal(state.ref_ct(str(env)), ct)
    monkeypatch.setattr(state, "open", lambda *a, **k: opened.append(a))
    state.work_wait = True
    state._series_ready({"folder": "x"})
    assert not opened
    state.work_wait = False
    state._series_ready({"folder": "x"})
    assert opened
