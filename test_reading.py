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
