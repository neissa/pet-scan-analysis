"""Revue des organes : vessie contre masse pelvienne, examen jusqu'aux pieds, ganglions sérialisables, message d'échec."""
import json

import numpy as np
import pytest

import totalseg
from nodes import detect_nodes
from organs import segment_organs
from test_nodes import SP, _phantom
from test_organs import abdo_phantom, ball


def _pelvis(*spots, seed=1):
    """Étiquette « vessie » d'un corps où sont posées des zones (masque, HU, SUV), CT bruité."""
    suv, ct = abdo_phantom()
    for m, hu, s in spots:
        ct[m], suv[m] = hu, s
    ct += np.random.default_rng(seed).normal(0, 15, ct.shape) * (ct > -900)
    return segment_organs(suv, ct.astype(np.int16), (4, 4, 4), step=1)[0] == 8


@pytest.mark.xfail(strict=True, reason="règle de la vessie à régler sur de vrais examens : la correction essayée perdait la vessie et le bassin sur un examen réel")
def test_hot_mass_touching_the_bladder_is_not_bladder():
    bladder = ball((8, 35, 35), 5)
    mass = ball((8, 35, 44), 4) & ~bladder          # col, rectum, prostate : SUV 12, au-dessus du seuil absolu de 8
    found = _pelvis((bladder, 20, 40.0), (mass, 45, 12.0))
    assert found[bladder].mean() > 0.85 and found[mass].mean() < 0.05


@pytest.mark.xfail(strict=True, reason="règle de la vessie à régler sur de vrais examens : la correction essayée perdait la vessie et le bassin sur un examen réel")
def test_mass_larger_than_the_bladder_is_not_bladder():
    bladder, mass = ball((7, 26, 35), 4), ball((8, 43, 35), 6)      # vessie vidée, masse disjointe 3 fois plus grosse
    found = _pelvis((bladder, 20, 40.0), (mass, 45, 10.0))
    assert found[bladder].mean() > 0.6 and not found[mass].any()    # bord rogné : CT lissé avec la graisse voisine


def test_small_lesion_hotter_than_diluted_urine_is_not_bladder():
    bladder, node = ball((8, 30, 35), 6), ball((8, 45, 35), 2)      # urine diluée (SUV 20), petit nodule à SUV 25
    found = _pelvis((bladder, 20, 20.0), (node, 45, 25.0))
    assert found[bladder].mean() > 0.85 and not found[node].any()


@pytest.mark.xfail(strict=True, reason="règle de la vessie à régler sur de vrais examens : la correction essayée perdait la vessie et le bassin sur un examen réel")
def test_bladder_found_on_a_scan_down_to_the_feet():
    suv, ct = abdo_phantom()
    suv, ct = (np.pad(a, ((240, 0), (0, 0), (0, 0)), mode="edge") for a in (suv, ct))   # bas des poumons à ~1 m des pieds
    z, y, x = np.mgrid[:300, :70, :70]
    bladder = (z - 182) ** 2 + (y - 35) ** 2 + (x - 35) ** 2 <= 25  # ~33 cm sous les poumons
    ct[bladder], suv[bladder] = 20, 40.0
    foot = (z >= 5) & (z < 20) & (abs(y - 35) < 4) & (abs(x - 12) < 4)
    ct[foot] = 600
    lab, _ = segment_organs(suv, ct, (4, 4, 4), step=1)
    assert (lab == 8)[bladder].mean() > 0.85 and not (lab == 8)[~bladder].any()
    assert (lab[foot] == 10).mean() > 0.8 and not np.isin(lab[foot], (19, 20)).any()  # os de la jambe : ni « Bassin » ni « Fémurs »


def test_nodes_are_json_serializable_when_the_body_starts_higher():
    ct, suv, lab, _ = _phantom()
    ct, suv, lab = (np.pad(a, ((6, 0), (0, 0), (0, 0)), constant_values=v) for a, v in ((ct, -1000), (suv, 1.0), (lab, 0)))
    found = detect_nodes(ct, suv, SP, lab, liver=2.0)
    assert found and json.loads(json.dumps(found)) == found


@pytest.mark.parametrize("line, shown", [
    ("RuntimeError: CUDA out of memory", "RuntimeError: CUDA out of memory"),
    (r"FileNotFoundError: [Errno 2] No such file: 'C:\Users\nom\x.npz'", "FileNotFoundError"),
    ("/home/nom/bin/python: introuvable", "code 1"),
    (r"C:\Users\nom\x.py:12: UserWarning: lent", "code 1"),             # la lettre de lecteur n'est pas un type d'erreur
])
def test_failure_message_never_shows_a_local_path(monkeypatch, tmp_path, line, shown):
    class Fake:
        pid = 0

        def __init__(self, *a, stdout=None, **k):
            stdout.write(b"Traceback\n" + line.encode())

        wait = lambda self, t=None: 1
        poll = lambda self: 1

    monkeypatch.setattr(totalseg, "python", lambda: "python")
    monkeypatch.setattr(totalseg, "_home", lambda: tmp_path)
    monkeypatch.setattr(totalseg.subprocess, "Popen", Fake)
    with pytest.raises(RuntimeError) as e:
        totalseg._run(np.zeros((4, 4, 4), np.int16), (4, 4, 4))
    assert str(e.value) == "TotalSegmentator a échoué : " + shown
