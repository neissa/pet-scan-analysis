"""Organes et os par TotalSegmentator (réseau publié, tâche « total », Apache-2.0), à la demande, à la place des règles
d'`organs.segment_organs`. Il n'est pas embarqué : il vit dans un Python à part (`~/.netscan-totalseg`, ou PETSCAN_TOTALSEG),
installé par l'utilisateur (`guide`) et appelé en sous-processus. Non validé pour un usage clinique.
Seuls les voxels du CT passent par un dossier temporaire (`netscan-ts-*`), supprimé ensuite ; aucune identité."""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
from scipy import ndimage

from organs import BONES, ORGANS, URETER, _body, grow_heart, segment_organs, trace_ureter

TIMEOUT_S = 3600
_LOCK = threading.Lock()  # un seul calcul à la fois (mémoire de la carte graphique)
_procs = {}  # {processus en cours: son dossier temporaire}
last_device = ""  # "gpu" ou "cpu" : ce qui a fait le dernier calcul (affiché par la page)


def _table():
    """({id: (nom, couleur)}, {id: id des règles}, ids osseux) pour les 117 classes de la tâche « total » (ids de
    TotalSegmentator, `class_map["total"]`), plus 118 à 121 : ce que les règles ajoutent. Une structure sans équivalent
    dans les règles a la base 0 (affichée, sans effet sur les mesures)."""
    names, base, bones = {}, {}, []

    def add(i, name, color, b=0, bone=False):
        names[i], base[i] = (name, color), b
        if bone:
            bones.append(i)

    def rule(i, b, name=None):  # structure équivalente à une des règles : même couleur, et même nom sauf précision
        add(i, name or ORGANS[b][0], ORGANS[b][1], b, b in BONES)

    for i, b in ((1, 5), (2, 6), (3, 7), (5, 4), (21, 8), (51, 3), (90, 9)):
        rule(i, b)
    for i, b in ((23, 7), (24, 6), (61, 3)):  # kystes rénaux et auricule : le nom de l'organe (pertinence, exclusions)
        rule(i, b)
    for i, b, lobe in ((10, 2, "supérieur"), (11, 2, "inférieur"), (12, 1, "supérieur"), (13, 1, "moyen"), (14, 1, "inférieur")):
        add(i, f"{ORGANS[b][0]}, lobe {lobe}", {"supérieur": "#4aa3ff", "moyen": "#7fc4ff", "inférieur": "#2f6fd0"}[lobe], b)
    for i, name, color in ((4, "Vésicule biliaire", "#8bc34a"), (6, "Estomac", "#f48fb1"), (7, "Pancréas", "#ffcc80"),
                           (8, "Surrénale droite", "#ffab40"), (9, "Surrénale gauche", "#ffd180"), (15, "Œsophage", "#ce93d8"),
                           (16, "Trachée", "#b3e5fc"), (17, "Thyroïde", "#80cbc4"), (18, "Intestin grêle", "#e6a57e"),
                           (19, "Duodénum", "#d4895c"), (20, "Côlon", "#bc8f6f"), (22, "Prostate", "#9575cd"),
                           (53, "Veines pulmonaires", "#e57373"), (54, "Tronc brachio-céphalique", "#ff8a65"),
                           (55, "Artère subclavière droite", "#ff7043"), (56, "Artère subclavière gauche", "#ff8a65"),
                           (57, "Carotide commune droite", "#f4511e"), (58, "Carotide commune gauche", "#ff7043"),
                           (59, "Veine brachio-céphalique gauche", "#7986cb"), (60, "Veine brachio-céphalique droite", "#5c6bc0"),
                           (62, "Veine cave supérieure", "#3f51b5"), (63, "Veine cave inférieure", "#303f9f"),
                           (64, "Veines porte et splénique", "#6a5acd"), (65, "Artère iliaque gauche", "#ff7043"),
                           (66, "Artère iliaque droite", "#f4511e"), (67, "Veine iliaque gauche", "#7986cb"),
                           (68, "Veine iliaque droite", "#5c6bc0"), (79, "Moelle épinière", "#fff59d")):
        add(i, name, color)
    add(52, "Aorte", ORGANS[11][1], 11)  # base 11 au niveau thoracique seulement (`segment`)
    for i, name in enumerate(("Grand fessier", "Moyen fessier", "Petit fessier")):
        add(80 + 2 * i, f"{name} gauche", "#a1665e")
        add(81 + 2 * i, f"{name} droit", "#8d5a52")
    for i, name, color in ((86, "Muscles paravertébraux", "#b5766d"), (88, "Muscle ilio-psoas", "#c4857b")):
        add(i, f"{name} gauches" if i == 86 else f"{name} gauche", color)
        add(i + 1, f"{name} droits" if i == 86 else f"{name} droit", color)
    add(25, "Sacrum", "#c9a05a", 16, True)
    spine = ["S1"] + [f"L{k}" for k in range(5, 0, -1)] + [f"T{k}" for k in range(12, 0, -1)] + [f"C{k}" for k in range(7, 0, -1)]
    for k, v in enumerate(spine):  # 26 à 50 ; deux teintes alternées pour distinguer les voisines
        add(26 + k, f"Vertèbre {v}", ("#d9b46c", "#f0d9a8")[k % 2], 16, True)
    for i, name, b in ((69, "Humérus gauche", 18), (70, "Humérus droit", 18), (71, "Omoplate gauche", 18),
                       (72, "Omoplate droite", 18), (73, "Clavicule gauche", 18), (74, "Clavicule droite", 18),
                       (75, "Fémur gauche", 20), (76, "Fémur droit", 20), (77, "Os coxal gauche", 19), (78, "Os coxal droit", 19)):
        add(i, name, ORGANS[b][1], b, True)
    rule(91, 15)
    for start, side in ((92, "gauche"), (104, "droite")):
        for k in range(12):
            add(start + k, f"Côte {side} {k + 1}", ("#c9d6e8", "#8fa8c9")[k % 2], 17, True)
    add(116, "Sternum", "#e3ecf7", 17, True)
    add(117, "Cartilages costaux", "#9fb4c7", 17, True)
    for i, b in ((118, 13), (119, 14), (120, 12)):
        rule(i, b)
    rule(121, 10, "Os (hors modèle)")
    return names, base, tuple(bones)


NAMES, BASE, BONE_IDS = _table()
_LUT = np.array([BASE.get(i, 0) for i in range(256)], np.uint8)


def shown(res):
    """(volume, {id: (nom, couleur)}, ids osseux) à nommer et afficher d'un résultat d'organes : le détail de
    TotalSegmentator s'il y en a un, sinon les étiquettes des règles."""
    return (res[2], NAMES, BONE_IDS) if len(res) > 2 else (res[0], ORGANS, BONES)


# --- environnement externe ---

def _env_dir():
    return Path.home() / ".netscan-totalseg"


def _android():
    return hasattr(sys, "getandroidapilevel")


def python():
    """Interpréteur qui a TotalSegmentator et ses poids, ou None. Ne vient jamais de la page : emplacement fixe, ou
    variable PETSCAN_TOTALSEG (chemin de l'interpréteur)."""
    if _android():
        return None
    win = os.name == "nt"
    exe = Path(os.environ.get("PETSCAN_TOTALSEG") or _env_dir() / ("Scripts/python.exe" if win else "bin/python"))
    if not exe.is_file():
        return None
    root = exe.parent.parent
    libs = [root / "Lib" / "site-packages"] if win else list(root.glob("lib/python*/site-packages"))
    weights = _home() / "nnunet" / "results"
    ok = any((lib / "totalsegmentator").is_dir() for lib in libs) and weights.is_dir() and any(weights.iterdir())
    return str(exe) if ok else None


_CONFIG = {"totalseg_id": "netscan", "send_usage_stats": False, "prediction_counter": 0}


def _home():
    """Dossier de TotalSegmentator (réglages et poids), à part de celui qu'il utiliserait seul."""
    return _env_dir() / "home"


def guide():
    """Étapes d'installation pour ce système : [{titre, commande}] ; vide sur Android. La page les affiche, ne les lance pas."""
    if _android():
        return []
    cpu = "https://download.pytorch.org/whl/cpu"
    gpu = "https://download.pytorch.org/whl/cu128"
    if os.name == "nt":
        env, py = '"$HOME\\.netscan-totalseg"', '"$HOME\\.netscan-totalseg"'
        uv = "winget install astral-sh.uv"
        weights = ('$env:TOTALSEG_HOME_DIR="$HOME\\.netscan-totalseg\\home"; '
                   'New-Item -ItemType Directory -Force $env:TOTALSEG_HOME_DIR | Out-Null; '
                   f'Set-Content "$env:TOTALSEG_HOME_DIR\\config.json" \'{json.dumps(_CONFIG)}\'; '
                   '& "$HOME\\.netscan-totalseg\\Scripts\\totalseg_download_weights.exe" -t total')
    else:
        env, py = '"$HOME/.netscan-totalseg"', '"$HOME/.netscan-totalseg"'
        uv = "curl -LsSf https://astral.sh/uv/install.sh | sh"
        weights = ('export TOTALSEG_HOME_DIR="$HOME/.netscan-totalseg/home"; mkdir -p "$TOTALSEG_HOME_DIR"; '
                   f'echo \'{json.dumps(_CONFIG)}\' > "$TOTALSEG_HOME_DIR/config.json"; '
                   '"$HOME/.netscan-totalseg/bin/totalseg_download_weights" -t total')
    return [
        {"titre": "Installer uv (gestionnaire Python), puis rouvrir le terminal", "commande": uv},
        {"titre": "Créer un Python 3.12 réservé à TotalSegmentator", "commande": f"uv venv --python 3.12 {env}"},
        {"titre": f"Installer PyTorch (carte NVIDIA ; sans carte, remplacer l'adresse par {cpu}, calcul bien plus lent)",
         "commande": f"uv pip install --python {py} torch --index-url {gpu}"},
        {"titre": "Installer TotalSegmentator", "commande": f"uv pip install --python {py} TotalSegmentator"},
        {"titre": "Vérifier que la carte graphique est vue (doit afficher True ; sinon le calcul se fera sur le processeur)",
         "commande": ('& "$HOME\\.netscan-totalseg\\Scripts\\python.exe"' if os.name == "nt" else '"$HOME/.netscan-totalseg/bin/python"')
         + ' -c "import torch; print(torch.cuda.is_available())"'},
        {"titre": "Couper l'envoi de statistiques et télécharger le modèle", "commande": weights},
    ]


# --- exécution ---

# Lancé par l'interpréteur externe : `run.py <pid de NETScan>` dans le dossier temporaire. S'arrête, avec ses propres
# processus, si NETScan disparaît (l'appli ne laisse aucun processus derrière elle).
_RUNNER = r'''
import os, shutil, signal, subprocess, sys, threading, time


def drop():  # NETScan a disparu : il ne supprimera pas le dossier temporaire lui-même
    tmp = os.getcwd()
    os.chdir(os.path.dirname(tmp))
    shutil.rmtree(tmp, ignore_errors=True)


def watch(pid):
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = ctypes.c_void_p
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        h = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if h:
            k.WaitForSingleObject(h, 0xFFFFFFFF)
        drop()
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(os.getpid())], capture_output=True)
    else:
        while os.getppid() == pid:
            time.sleep(1.0)
        drop()
        os.killpg(0, signal.SIGKILL)
    os._exit(1)


if __name__ == "__main__":
    threading.Thread(target=watch, args=(int(sys.argv[1]),), daemon=True).start()
    import nibabel as nib
    import numpy as np
    import torch
    from totalsegmentator.python_api import totalsegmentator
    device = "gpu" if torch.cuda.is_available() else "cpu"  # la carte graphique dès qu'il y en a une
    with open("device.txt", "w") as f:
        f.write(device)
    with np.load("ct.npz") as z:
        data, affine = z["data"], z["affine"]
    os.remove("ct.npz")  # lu : les voxels ne restent pas sur disque
    img = nib.Nifti1Image(data, affine)
    # un seul processus d'export : à six (défaut), ils manquent de mémoire vive sur un corps entier
    long = data.shape[2] * affine[2, 2] > 600  # plus de 60 cm : en trois tronçons, pour la même raison
    seg = totalsegmentator(img, None, ml=True, quiet=True, nr_thr_saving=1, device=device, force_split=bool(long))
    np.save("seg.npy", np.asarray(seg.dataobj).astype(np.uint8))
'''


def _kill(p):
    if p.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        import signal
        os.killpg(p.pid, signal.SIGKILL)


@atexit.register
def _close():
    for p, tmp in list(_procs.items()):
        _kill(p)
        shutil.rmtree(tmp, ignore_errors=True)


def _purge():
    """Supprime les dossiers temporaires laissés par un arrêt brutal (plus vieux qu'un calcul ne peut durer)."""
    for d in Path(tempfile.gettempdir()).glob("netscan-ts-*"):
        try:
            if time.time() - d.stat().st_mtime > TIMEOUT_S:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


_purge()


def _body_box(ct):
    """Boîte englobante du corps (tranches z, y, x), avec une petite marge ; tout le volume si le corps n'est pas trouvé."""
    body = _body(ct[::2, ::2, ::2])
    if not body.any():
        return (slice(None),) * 3
    box = []
    for axis, n in enumerate(ct.shape):
        i = np.flatnonzero(body.any(axis=tuple(a for a in range(3) if a != axis)))
        box.append(slice(max(0, 2 * int(i[0]) - 4), min(n, 2 * int(i[-1]) + 6)))
    return tuple(box)


def _run(ct, spacing):
    """Étiquettes TotalSegmentator (uint8, ids de la tâche « total ») du CT (z, y, x) ; RuntimeError avec un motif lisible."""
    exe = python()
    if exe is None:
        raise RuntimeError("TotalSegmentator n'est pas installé")
    sz, sy, sx = spacing
    home = _home()
    cfg = home / "config.json"
    try:
        raw = cfg.read_text(encoding="utf-8")
        conf = json.loads(raw)
    except (OSError, ValueError):  # absent, illisible ou avec BOM : réécrit
        conf = {}
    # TotalSegmentator envoie des statistiques par défaut ; il exige aussi les deux autres clés dans un fichier existant
    want = {**_CONFIG, **conf, "send_usage_stats": False}
    if want != conf:
        home.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps(want), encoding="utf-8")
    _purge()
    crop = _body_box(ct)  # l'air autour du patient coûterait autant de mémoire que le corps
    with tempfile.TemporaryDirectory(prefix="netscan-ts-", ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        # NIfTI : axes (x, y, z) en repère RAS ; les volumes DICOM croissent vers la gauche, l'arrière et la tête
        np.savez(tmp / "ct.npz", data=np.ascontiguousarray(ct[crop].transpose(2, 1, 0), np.int16),
                 affine=np.diag([-sx, -sy, sz, 1.0]))
        (tmp / "run.py").write_text(_RUNNER, encoding="utf-8")
        with open(tmp / "log.txt", "w+b") as log:
            p = subprocess.Popen([exe, "-E", "run.py", str(os.getpid())], cwd=tmp, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                                 # TMP : les copies du CT que fait TotalSegmentator restent dans ce dossier, supprimé avec lui
                                 env={**os.environ, "TOTALSEG_HOME_DIR": str(home), **dict.fromkeys(("TMP", "TEMP", "TMPDIR"), str(tmp))},
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), start_new_session=os.name != "nt")
            _procs[p] = tmp
            try:
                code = p.wait(TIMEOUT_S)
            except subprocess.TimeoutExpired:
                raise RuntimeError("TotalSegmentator : délai dépassé") from None
            finally:
                _kill(p)
                _procs.pop(p, None)
            if code or not (tmp / "seg.npy").is_file():
                log.seek(0)
                lines = log.read().decode("utf-8", "replace").strip().splitlines()
                if lines and "insufficient available CPU RAM" in lines[-1]:
                    raise RuntimeError("TotalSegmentator a manqué de mémoire vive : fermez d'autres applications, puis réessayez.")
                raise RuntimeError("TotalSegmentator a échoué : " + (lines[-1][:300] if lines else f"code {code}"))
        global last_device
        last_device = (tmp / "device.txt").read_text() if (tmp / "device.txt").is_file() else ""
        out = np.zeros(ct.shape, np.uint8)
        out[crop] = np.load(tmp / "seg.npy").transpose(2, 1, 0)
        return out


# --- résultat au format des organes ---

def segment(suv, ct, spacing):
    """Comme `organs.segment_organs`, par TotalSegmentator : (labels, infos, detail). labels : identifiants des règles (ce
    que lisent exclusions, références, ganglions et pertinence) ; detail : identifiants de NAMES, pour nommer et afficher.
    Les règles complètent ce que le modèle ne donne pas : liquide libre, os des extrémités, uretères estimés.
    shortcut: le modèle lit le CT ramené sur la grille du TEP, pas le CT natif ; à changer si les petites structures sont
    mal découpées."""
    with _LOCK:
        detail = _run(ct, spacing)
    if detail.shape != ct.shape:
        raise RuntimeError("TotalSegmentator a rendu un volume d'une autre taille")
    for part, whole in ((61, 51), (23, 3), (24, 2)):  # auricule et kystes : une seule ligne avec leur organe
        detail[detail == part] = whole
    rules = segment_organs(suv, ct, spacing)[0]
    sz, sy, sx = spacing
    labels = _LUT[detail]

    # aorte thoracique (référence sanguine) : le niveau où les règles la cherchent, entre les poumons
    lungs = np.flatnonzero(np.isin(labels, (1, 2)).any(axis=(1, 2)))
    thoracic = np.zeros(len(labels), bool)
    if lungs.size:
        z0, z1 = lungs[0], lungs[-1]
        thoracic[int(z1 - 0.85 * (z1 - z0)):int(z1 - 0.30 * (z1 - z0))] = True
    labels[(labels == 11) & ~thoracic[:, None, None]] = 0

    def put(mask, did):
        mask = mask & (detail == 0)
        detail[mask], labels[mask] = did, _LUT[did]

    bone = np.isin(detail, BONE_IDS)
    # os hors modèle (mains, avant-bras, jambes) : à plus d'1 cm des os du modèle, sinon c'est leur bord
    near = ndimage.binary_dilation(bone[:, ::2, ::2], iterations=max(1, int(round(10 / (2 * sx)))))
    near = near.repeat(2, axis=1).repeat(2, axis=2)[:, :ct.shape[1], :ct.shape[2]]
    put(np.isin(rules, BONES) & ~near, 121)
    put(rules == 12, 120)

    before = labels == 3
    grow_heart(labels, suv, (ct > -300) & ~(ct > 250), max(1, int(round(25 / sx))))
    detail[(labels == 3) & ~before] = 51

    s = (slice(None, None, 2),) * 3
    p, lab, c = suv[s], labels[s], ct[s]
    sp = tuple(2 * v for v in spacing)
    body = _body(c)
    xs = np.flatnonzero(body.any(axis=(0, 1)))
    zone = body & (c > -200) & (c < 300) & ~np.isin(lab, BONES)
    for (kid, rid), did in zip(URETER.items(), (118, 119)):
        path = trace_ureter(p, lab, sp, kid, (xs[0] + xs[-1]) / 2, zone) if xs.size else None
        if path is not None:
            tube = np.zeros(c.shape, bool)
            tube[tuple(path.T)] = True
            tube = ndimage.binary_dilation(tube, iterations=max(1, int(6 // sp[2])))
            put(tube.repeat(2, axis=0).repeat(2, axis=1).repeat(2, axis=2)[tuple(map(slice, ct.shape))], did)

    ids = [int(i) for i in np.unique(detail) if i and int(i) in NAMES]
    vox_ml = sz * sy * sx / 1000
    count = np.bincount(detail.ravel(), minlength=256)
    smax = ndimage.maximum(suv, detail, ids) if ids else []
    smean = ndimage.mean(suv, detail, ids) if ids else []
    hu = ndimage.mean(ct, detail, ids) if ids else []
    info = {i: {"nom": NAMES[i][0], "couleur": NAMES[i][1], "volume_ml": float(count[i] * vox_ml), "suv_max": float(a),
                "suv_mean": float(m), "hu_mean": float(h)} for i, a, m, h in zip(ids, smax, smean, hu)}
    return labels, info, detail
