"""Confidentialité du dossier de données : chiffrement optionnel, verrou des routes, exports pseudonymisés."""
import json

import pytest

import store

PAT = {"Nom": "Alice TEST", "Identifiant": "ID-123456", "Naissance": "02/03/1961"}
MAP = {"ref_date": "01/04/2026", "lesions": [{"id": "L1"}], "dates": {"01/04/2026": {"values": {"L1": {"suv_max": 7.5}}}}}


def _blob():
    return b"".join(p.read_bytes() for p in store.DIR.rglob("*") if p.is_file() and p.name != store.SECU)


def _seed():
    store.set_config(recent_on=True, recent=["/dossier/secret"])
    k = store.patient_key(PAT, create=True)
    store.save_map(k, MAP)
    return k


def test_without_cryptography_encryption_refused_and_files_untouched(monkeypatch):
    monkeypatch.setattr(store, "Fernet", None)
    k = _seed()
    before = _blob()
    assert store.status() == {"crypto": False, "chiffre": False, "ouvert": True}
    with pytest.raises(ValueError, match="cryptography"):
        store.enable("une phrase assez longue")
    assert _blob() == before and not (store.DIR / store.SECU).exists() and store.load_map(k) == MAP


def test_encrypt_roundtrip_wrong_phrase_lock_and_migration_back():
    pytest.importorskip("cryptography")
    k = _seed()
    with pytest.raises(ValueError):
        store.enable("court")                                   # 8 caractères au moins
    store.enable("phrase secrète de test")
    blob = _blob()
    assert b"secret" not in blob and b"suv_max" not in blob and b"7.5" not in blob     # plus rien de lisible
    assert all(p.read_bytes().startswith(b"gAAAAA") for p in store.DIR.rglob("*") if p.is_file() and p.name != store.SECU)
    assert not list(store.DIR.rglob("*.tmp"))                    # aucun temporaire (clair ou non) résiduel
    assert store.load_map(k) == MAP and store.recent() == ["/dossier/secret"]   # aller-retour, déverrouillé
    store.save_map(k, {**MAP, "unit": "SUL"})                    # écriture chiffrée elle aussi
    assert b"SUL" not in _blob()
    store.lock()
    assert store.status()["ouvert"] is False and store.recent() == []
    with pytest.raises(store.Locked):
        store.load_map(k)
    store.remember("/autre")                                     # verrouillé : rien écrit, pas d'erreur
    snap = _blob()
    with pytest.raises(ValueError, match="incorrecte"):
        store.unlock("mauvaise phrase")
    assert _blob() == snap and store.status()["ouvert"] is False   # refus sans toucher aux fichiers
    store.unlock("phrase secrète de test")
    assert store.load_map(k)["unit"] == "SUL" and store.patient_key(PAT) == k   # sel déchiffré : même pseudonyme
    store.disable()                                              # migration inverse : chiffré -> clair
    assert not (store.DIR / store.SECU).exists() and b"/dossier/secret" in _blob()
    store.lock()
    assert store.load_map(k)["unit"] == "SUL"                    # en clair : lisible sans phrase


def test_routes_encrypt_lock_unlock_without_phrase_in_url():
    pytest.importorskip("cryptography")
    from test_viewer import _get, _post, _server
    from viewer import State
    _seed()
    srv = _server(State())
    try:
        assert _post(srv, "/secu/enable", {"phrase": "phrase secrète de test"}, site="cross-site") == 403
        assert _post(srv, "/secu/enable", {"phrase": "phrase secrète de test"})["chiffre"] is True
        assert json.loads(_get(srv, "/data")[1])["patients"] == 1
        assert _post(srv, "/secu/lock", {})["ouvert"] is False
        st, body = _get(srv, "/data")
        assert st == 423 and json.loads(body)["locked"] is True
        assert json.loads(_get(srv, "/refs")[1]) == {"current": None, "refs": [], "locked": True}
        assert "incorrecte" in _post(srv, "/secu/unlock", {"phrase": "faux"})["error"]
        assert _post(srv, "/secu/unlock", {"phrase": "phrase secrète de test"})["ouvert"] is True
        assert json.loads(_get(srv, "/data")[1])["patients"] == 1
    finally:
        srv.shutdown()


def test_interrupted_migration_clear_file_still_readable():
    pytest.importorskip("cryptography")
    k = _seed()
    clear = store._pfile(k).read_bytes()
    store.enable("phrase secrète de test")
    store._pfile(k).write_bytes(clear)                           # fichier resté en clair (coupure pendant la migration)
    assert store.load_map(k) == MAP
    store.save_map(k, MAP)
    assert store._pfile(k).read_bytes().startswith(b"gAAAAA")
