"""Confidentialité du dossier de données : chiffrement optionnel, verrou des routes, exports pseudonymisés."""
import http.client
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
    assert store.status() == {"crypto": False, "verrou": False, "chiffre": False, "ouvert": True, "idle_min": 15}
    with pytest.raises(ValueError, match="cryptography"):
        store.enable("une phrase assez longue")
    assert _blob() == before and not (store.DIR / store.SECU).exists() and store.load_map(k) == MAP


def test_encrypt_roundtrip_wrong_phrase_lock_and_migration_back(monkeypatch):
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
    store._S["until"] = 0                                        # délai de rejeu : testé plus bas
    assert _blob() == snap and store.status()["ouvert"] is False   # refus sans toucher aux fichiers
    store.unlock("phrase secrète de test")
    assert store.load_map(k)["unit"] == "SUL" and store.patient_key(PAT) == k   # sel déchiffré : même pseudonyme
    store.disable()                                              # migration inverse : chiffré -> clair
    assert not (store.DIR / store.SECU).exists() and b"/dossier/secret" in _blob()
    store.lock()
    assert store.load_map(k)["unit"] == "SUL"                    # en clair : lisible sans phrase


class Client:
    """Client HTTP du test : garde le cookie de session comme le navigateur."""
    def __init__(self, srv):
        self.srv, self.cookie = srv, ""

    def req(self, method, path, obj=None, site=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port)
        h = {"Host": f"127.0.0.1:{self.srv.server_port}", "Content-Type": "application/json", "Cookie": self.cookie,
             **({"Sec-Fetch-Site": site} if site else {})}
        c.request(method, path, body=None if obj is None else json.dumps(obj), headers=h)
        r = c.getresponse()
        sc = r.getheader("Set-Cookie")
        if sc:
            self.raw = sc
            self.cookie = "" if "Max-Age=0" in sc else sc.split(";")[0]
        body = r.read()
        return r.status, (json.loads(body) if r.getheader("Content-Type", "").startswith("application/json") else body)

    get = lambda self, path: self.req("GET", path)
    post = lambda self, path, obj=None, site=None: self.req("POST", path, obj or {}, site)


def test_routes_encrypt_lock_unlock_without_phrase_in_url():
    pytest.importorskip("cryptography")
    from test_viewer import _server
    from viewer import State
    _seed()
    srv = _server(State())
    c = Client(srv)
    try:
        assert c.post("/secu/enable", {"phrase": "phrase secrète de test"}, site="cross-site")[0] == 403
        st, s = c.post("/secu/enable", {"phrase": "phrase secrète de test"})
        assert st == 200 and s["chiffre"] and s["ouvert"] and "HttpOnly; SameSite=Strict" in c.raw and c.cookie.startswith("netscan_")
        assert c.get("/data")[1]["patients"] == 1
        assert c.post("/secu/lock")[1]["ouvert"] is False and c.cookie == ""
        st, body = c.get("/data")
        assert st == 423 and body["locked"] is True
        assert c.get("/refs")[1] == {"current": None, "refs": [], "locked": True}
        assert c.post("/secu/unlock", {"phrase": "phrase secrète de test"})[1]["ouvert"] is True
        assert c.get("/data")[1]["patients"] == 1
    finally:
        srv.shutdown()


def test_lock_without_encryption_token_required_expiry_and_backoff(monkeypatch):
    from test_viewer import _server
    from viewer import State
    clock = [1000.0]
    monkeypatch.setattr(store, "_now", lambda: clock[0])
    k = _seed()
    srv = _server(State())
    c, other = Client(srv), Client(srv)
    try:
        st, s = c.post("/secu/enable", {"phrase": "verrou de test", "chiffre": False, "idle_min": 15})
        assert st == 200 and s == {"crypto": store.crypto_ok(), "verrou": True, "chiffre": False, "ouvert": True, "idle_min": 15}
        assert b"/dossier/secret" in _blob()                         # verrou seul : fichiers en clair
        assert c.get(f"/ref?key={k}")[1]["ref_date"] == "01/04/2026"
        for path in ("/data", f"/data/preview?what=all", f"/ref?key={k}", f"/follow?key={k}", f"/avis?key={k}", "/settings?recent_on=0",
                     f"/data/delete?what=all&confirm=1"):
            assert other.get(path)[0] == 423, path                   # sans jeton : lecture, écriture, suppression refusées
        assert other.post("/ref/update", {"key": k, "op": "name", "id": "L1", "value": "x"})[0] == 423
        assert other.post("/secu/disable")[0] == 423
        other.cookie = c.cookie.split("=")[0] + "=faux-jeton"
        assert other.get("/data")[0] == 423                          # jeton inventé
        assert store.recent() == ["/dossier/secret"]                 # session ouverte
        clock[0] += 14 * 60
        assert c.get("/data")[0] == 200                              # activité : la session est prolongée
        clock[0] += 16 * 60
        assert c.get("/data")[0] == 423 and store.recent() == []     # 16 min d'inactivité : expirée
        assert c.post("/secu/unlock", {"phrase": "faux 1"})[0] == 400
        st, r = c.post("/secu/unlock", {"phrase": "verrou de test"})
        assert st == 429 and r["retry"] == 1                         # délai après un échec, même avec la bonne phrase
        clock[0] += 1.5
        assert c.post("/secu/unlock", {"phrase": "faux 2"})[0] == 400
        clock[0] += 1.5
        assert c.post("/secu/unlock", {"phrase": "verrou de test"})[1]["retry"] == 1   # 2 s après le 2e échec
        clock[0] += 1
        assert c.post("/secu/unlock", {"phrase": "verrou de test"})[1]["ouvert"] is True
        assert store._S["fails"] == 0 and c.get("/data")[0] == 200
        assert c.post("/secu/lock")[0] == 200 and c.get("/data")[0] == 423      # « Verrouiller maintenant »
        c.post("/secu/unlock", {"phrase": "verrou de test"})
        assert c.post("/secu/disable")[1] == {"crypto": store.crypto_ok(), "verrou": False, "chiffre": False, "ouvert": True, "idle_min": 15}
        assert other.get("/data")[0] == 200                          # plus de verrou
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
