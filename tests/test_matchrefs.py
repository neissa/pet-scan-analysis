"""Point ✓ d'une lésion suivie (`matchRefs`, web/images.js) exécuté avec node, sans navigateur ; sauté si node est absent."""
import json
import shutil
import subprocess

import pytest

from page import PAGE

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node absent")

# la fonction telle qu'elle est dans la page, avec mmBetween (suivi.js) remplacé par une distance en voxels (espacement 1 mm)
SRC = PAGE[PAGE.index("function matchRefs("):PAGE.index("function renderLesions()")]
HARNESS = """
const spacing = [1, 1, 1];
const mmBetween = (a, b) => Math.hypot(...a.map((p, k) => (p - b[k]) * spacing[k]));
""" + SRC + """
const req = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const pts = req.points.map(peak => ({ peak }));
const own = matchRefs(pts, req.rp.map(r => ({ l: { id: r.id }, peak: r.peak, approx: !!r.approx })), 10);
console.log(JSON.stringify(pts.map(p => own.has(p) ? own.get(p).l.id : null)));
"""


def _match(points, rp):
    out = subprocess.run([NODE, "-e", HARNESS], input=json.dumps({"points": points, "rp": rp}),
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def test_exact_lesion_takes_only_its_nearest_point():
    """L1 exacte en 0 : le point à 3 mm est son ✓, celui à 6 mm (plus loin) n'en est pas un."""
    assert _match([[0, 0, 3], [0, 0, 6]], [{"id": "L1", "peak": [0, 0, 0]}]) == ["L1", None]


def test_approximate_position_never_gives_check():
    """L2 seulement alignée (approx) : le point voisin à 2 mm n'est pas ✓."""
    assert _match([[0, 0, 52]], [{"id": "L2", "peak": [0, 0, 50], "approx": True}]) == [None]


def test_nearest_point_beyond_ref_distance_is_not_check():
    """Point le plus proche à 15 mm (> 10 mm) : pas de ✓."""
    assert _match([[0, 0, 15]], [{"id": "L3", "peak": [0, 0, 0]}]) == [None]


def test_one_point_for_one_lesion_first_in_order_wins():
    """Deux lésions exactes dont le point le plus proche est le même : seule la première de rp le prend."""
    pts = [[0, 0, 10]]
    assert _match(pts, [{"id": "A", "peak": [0, 0, 8]}, {"id": "B", "peak": [0, 0, 12]}]) == ["A"]
    assert _match(pts, [{"id": "B", "peak": [0, 0, 12]}, {"id": "A", "peak": [0, 0, 8]}]) == ["B"]


def test_exact_lesion_with_no_peak_is_ignored():
    assert _match([[0, 0, 0]], [{"id": "N", "peak": None}]) == [None]
