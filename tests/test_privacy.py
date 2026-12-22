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
    store.set_config(marqueur="/dossier/secret")  # texte reconnaissable dans les fichiers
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
    assert store.load_map(k) == MAP and store.config()["marqueur"] == "/dossier/secret"   # aller-retour, déverrouillé
    store.save_map(k, {**MAP, "unit": "SUL"})                    # écriture chiffrée elle aussi
    assert b"SUL" not in _blob()
    store.lock()
    assert store.status()["ouvert"] is False
    with pytest.raises(store.Locked):
        store.load_map(k)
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

    def req(self, method, path, obj=None, site="same-origin"):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port)
        h = {"Host": f"127.0.0.1:{self.srv.server_port}", "Content-Type": "application/json", "Cookie": self.cookie,
             "Sec-Fetch-Site": site}
        c.request(method, path, body=None if obj is None else json.dumps(obj), headers=h)
        r = c.getresponse()
        sc = r.getheader("Set-Cookie")
        if sc:
            self.raw = sc
            self.cookie = "" if "Max-Age=0" in sc else sc.split(";")[0]
        body = r.read()
        return r.status, (json.loads(body) if r.getheader("Content-Type", "").startswith("application/json") else body)

    get = lambda self, path: self.req("GET", path)
    post = lambda self, path, obj=None, site="same-origin": self.req("POST", path, obj or {}, site)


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
        for path in ("/data", f"/data/preview?what=all", f"/ref?key={k}", f"/follow?key={k}", f"/avis?key={k}", "/settings?calc_cache=0",
                     f"/data/delete?what=all&confirm=1"):
            assert other.get(path)[0] == 423, path                   # sans jeton : lecture, écriture, suppression refusées
        assert other.post("/ref/update", {"key": k, "op": "name", "id": "L1", "value": "x"})[0] == 423
        assert other.post("/secu/disable")[0] == 423
        other.cookie = c.cookie.split("=")[0] + "=faux-jeton"
        assert other.get("/data")[0] == 423                          # jeton inventé
        assert store.config()["marqueur"] == "/dossier/secret"       # session ouverte
        clock[0] += 14 * 60
        assert c.get("/data")[0] == 200                              # activité : la session est prolongée
        clock[0] += 16 * 60
        assert c.get("/data")[0] == 423     # 16 min d'inactivité : expirée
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


def test_lock_covers_every_route_reading_the_patient_map(monkeypatch):
    """Verrou sans chiffrement (rien ne lève Locked) : sans jeton, aucune route GET ou POST n'atteint les cartes de suivi."""
    import viewer
    from test_viewer import _server
    state = viewer.State()
    suv, sp, ct = viewer.demo()
    state.set(suv, sp, ct, {**PAT, "Date de l'examen": "01/04/2026"}, "d")
    state.organs = (ct.astype("uint8") * 0, {})
    k = _seed()
    store.save_map(k, {**MAP, "lesions": []})
    monkeypatch.setattr(viewer, "browse", lambda *a: "")                 # jamais de boîte native dans un test
    monkeypatch.setattr(viewer, "_restart", lambda: None)
    srv = _server(state)
    c, other, read = Client(srv), Client(srv), []
    views = [{"view": v, "i": 10, "z": 1, "x0": 0, "y0": 0} for v in ("axial", "coronal", "sagittal")]
    pdf = {"state": {"views": views, "vmax": 10, "cmap": "jet", "mode": "fusion", "alpha": 0.6, "measures": []}}
    try:
        assert c.post("/secu/enable", {"phrase": "verrou de test", "chiffre": False})[0] == 200
        for name in ("load_map", "maps", "export_map", "patient_key"):
            real = getattr(store, name)
            monkeypatch.setattr(store, name, lambda *a, _r=real, **kw: read.append(1) or _r(*a, **kw))
        q = f"?key={k}&lesion=L1&date=01/04/2026&thr=2.5&view=axial&i=30&vmax=10&c=30,30,30&fx=0.4&fy=0.4&cmap=hot&what=all&confirm=1"
        for path in srv.RequestHandlerClass.routes:
            st = other.get(path + q)[0]
            assert not read, path
            assert st == 423 or path not in viewer.DATA_ROUTES or path == "/refs", path
        assert {"/thumbs", "/thumb"} <= set(viewer.DATA_ROUTES)
        for path in srv.RequestHandlerClass.posts:
            if not path.startswith("/secu/"):
                other.post(path, {"key": k, "op": "name", "id": "L1", "value": "x", "page": {}, **pdf, "seances": ["a"], "lesions": {"mode": "suivies"}})
                assert not read, path
        assert other.post("/export.pdf", {**pdf, "seances": ["d:2026-04-01"]})[0] == 423
        assert other.post("/export.pdf", pdf)[1].startswith(b"%PDF")     # page des coupes seule : ne lit pas la carte
        assert c.post("/export.pdf", {**pdf, "seances": ["a"]})[1].startswith(b"%PDF") and read
        assert c.get(f"/thumbs?key={k}")[0] != 423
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


IDENT = ("Alice", "TEST", "ID-123456", "1961", "02/03", "C:/Patients/DUPONT", "DUPONT", "Siemens", "secret-note")


def test_export_map_pseudonymised_no_identifying_string():
    k = store.patient_key(PAT, create=True)
    store.save_map(k, {
        "version": 1, "ref_date": "01/04/2026", "folder": "C:/Patients/DUPONT Alice ID-123456/TEP 2026", "origin": [1.5, -2, 3],
        "spacing": [2, 2, 2], "unit": "SUL", "analyse": {"cancer": "general", "methode": "percist"}, "nom": "Alice TEST",
        "lesions": [{"id": "L1", "name": "Alice TEST", "note": "secret-note 02/03/1961", "status": "valide", "vox": [1, 2, 3],
                     "mm": [4.0, 5.0, 6.0], "organe": "Foie", "since": "01/04/2026", "Identifiant": "ID-123456"}],
        "dates": {"01/04/2026": {"values": {"L1": {"suv_max": 7.5, "flags": ["excrétion possible"], "contact": []}},
                                 "acq": {"Poids": "70 kg", "Machine": "Siemens ID-123456", "Activité injectée": "02/03/1961"},
                                 "liver": {"mean": 1.2, "sd": 0.2}, "unit": "SUL"}}})
    out = store.export_map(k)
    blob = json.dumps(out, ensure_ascii=False)
    for s in IDENT + (k,):
        assert s not in blob, s
    les = out["lesions"][0]
    assert les == {"id": "L1", "status": "valide", "vox": [1, 2, 3], "mm": [4.0, 5.0, 6.0], "organe": "Foie", "since": "01/04/2026"}
    assert out["dates"]["01/04/2026"]["values"]["L1"]["suv_max"] == 7.5 and out["dates"]["01/04/2026"]["acq"] == {"Poids": "70 kg"}
    assert out["origin"] == [1.5, -2, 3] and out["analyse"]["methode"] == "percist" and "dossier" not in out
    assert store.export_map(k, dossier=True)["dossier"] == "TEP 2026"     # dernier segment seulement, sur demande
    assert store.export_map("0" * 64) is None


def test_export_route_and_pdf_without_identity(monkeypatch):
    from test_viewer import _server
    from viewer import State, demo
    import export_pdf
    k = _seed()
    srv = _server(State())
    try:
        st, body = Client(srv).get(f"/data/export?key={k}")
        assert st == 200 and body["ref_date"] == "01/04/2026" and "/dossier/secret" not in json.dumps(body)
        assert Client(srv).get("/data/export?key=../x")[0] == 400
    finally:
        srv.shutdown()
    texts = []

    class Fig(export_pdf.Figure):   # relève tous les textes posés sur la page
        def text(self, x, y, s, *a, **kw):
            texts.append(str(s))
            return super().text(x, y, s, *a, **kw)

    monkeypatch.setattr(export_pdf, "Figure", Fig)
    suv, sp, ct = demo()
    from viewer import render
    rend = lambda view, i, vmax, cmap, mode, alpha, box: render(suv, view, i, vmax, cmap, sp, ct, mode, alpha, box)
    state = {"views": [{"view": v, "i": 10, "z": 1, "x0": 0, "y0": 0} for v in ("axial", "coronal", "sagittal")],
             "vmax": 10, "cmap": "jet", "mode": "fusion", "alpha": 0.6, "measures": []}
    pat = {"Nom": "Alice TEST", "Identifiant": "ID-123456", "Naissance": "02/03/1961"}
    for st_extra in ({}, {"sans_identite": True}):                       # par défaut : sans identité
        texts.clear()
        assert export_pdf.build_pdf(rend, suv.shape, {**state, **st_extra}, pat).startswith(b"%PDF")
        assert not any(s in t for t in texts for s in IDENT) and "Patient" not in texts
    texts.clear()
    export_pdf.build_pdf(rend, suv.shape, {**state, "sans_identite": False}, pat)
    assert "Alice TEST" in texts and "Patient" in texts                  # décoché : cadre patient présent