"""Garde-fous de la lecture de l'image et des lésions dans index.html (pas de navigateur : présence des contrôles et du câblage)."""
from pathlib import Path

PAGE = Path(__file__).with_name("index.html").read_text(encoding="utf-8")


def test_suv_presets():
    """Préréglages de fenêtre SUV : 4 boutons, valeurs fixes 5 / 3 / 10 / 8, adaptés au foie quand la référence est connue."""
    for k in ("corps", "foie", "cerveau", "lesions"):
        assert f'data-vp="{k}"' in PAGE
    assert 'corps: ["Corps entier", 5,' in PAGE and 'foie: ["Foie", 3,' in PAGE
    assert 'cerveau: ["Cerveau", 10,' in PAGE and 'lesions: ["Lésions", 8,' in PAGE
    assert ".presets button[aria-pressed=true]::before" in PAGE  # état actif : forme (coche) en plus de la couleur
    assert "syncPresets();" in PAGE and "liverSuv()" in PAGE


def test_relevance_filter():
    """Filtre de pertinence : 3 segments radio, case physiologique, compteur filtré, clé localStorage documentée dans Données."""
    for v in ("all", "mid", "high"):
        assert f'name="relf" value="{v}"' in PAGE
    assert 'id="hidephysio"' in PAGE and "non calibré" in PAGE
    assert "lesKeep(l)" in PAGE and 'localStorage.setItem("lesfilter"' in PAGE
    assert "filtre des lésions" in PAGE  # inventaire du panneau « Données enregistrées »


def test_lesion_navigation():
    """J / K et ◀ ▶ pour les trois tableaux (points, ganglions, nouvelles fixations), annonce polie, ligne courante marquée."""
    for name in ("les", "node", "new"):
        assert f'data-nav="{name}"' in PAGE and f'navSync("{name}"' in PAGE
    assert 'id="navlive"' in PAGE and 'aria-live="polite"' in PAGE
    assert "j: () => navStep(1)" in PAGE and "k: () => navStep(-1)" in PAGE
    assert "tr.navcur td:first-child" in PAGE and 'setAttribute("aria-current", "true")' in PAGE
