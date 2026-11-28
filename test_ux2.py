"""Garde-fous de la barre du haut, des modales et du panneau (index.html, sans navigateur : présence des éléments et du câblage)."""
import re
from pathlib import Path

PAGE = Path(__file__).with_name("index.html").read_text(encoding="utf-8")


def _header():
    return PAGE[PAGE.index("<header"):PAGE.index("</header>")]


def test_top_bar_one_line_without_visible_tool_word():
    """Outils et icônes dans le même <header> ; plus de mot « Outil » visible (nom accessible gardé sur le sélecteur)."""
    h = _header()
    assert 'id="toolsel" aria-label="Outil"' in h and 'id="autocenter"' in h and 'id="reset"' in h
    visible = re.sub(r"<[^>]+>", " ", h)  # texte hors balises et attributs
    assert not re.search(r"\bOutil\b", visible)
    for icon, label in (("ux2-sessbtn", "Séances"), ("ux2-pdfbtn", "Exporter en PDF"), ("gear", "Réglages")):
        assert re.search(rf'id="{icon}"[^>]*aria-label="{label}"', h), icon
    # les trois icônes, dans cet ordre, à droite ; plus de champ dossier ni de case « Sans identité » dans la barre
    assert h.index('id="ux2-sessbtn"') < h.index('id="ux2-pdfbtn"') < h.index('id="gear"')
    assert 'id="folder"' not in h and 'id="pdfanon"' not in h and 'class="ux2-icon"' in h
