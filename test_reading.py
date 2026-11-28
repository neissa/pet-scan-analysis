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


def test_ab_flip():
    """Alterner A / B : option de la ligne du bas, calque B (cmp=b), fondu, clignotement coupé si réduction des animations."""
    assert '<option value="flip">Alterner A / B</option>' in PAGE
    assert 'id="flipbtn"' in PAGE and 'aria-keyshortcuts="B"' in PAGE and 'id="flipfade"' in PAGE and 'id="flipblink"' in PAGE
    assert 'r === "b" || r === "f" ? "b"' in PAGE  # le calque B passe par le rendu existant (/img, cmp=b), pas de nouvelle route
    assert "prefers-reduced-motion: reduce" in PAGE and "!reduceMotion.matches" in PAGE
    assert 'class="fliplab"' in PAGE  # libellé A / B en coin


def test_keyboard_shortcuts_and_help():
    """Touche ? : onglet « Raccourcis » du panneau listant les raccourcis ; touches de lecture câblées ; jamais pendant la saisie ni avec Ctrl / Alt / Cmd."""
    assert 'id="tab-raccourcis"' in PAGE and 'id="pane-raccourcis"' in PAGE and 'id="keylist"' in PAGE
    assert 'if (e.key === "?") { e.preventDefault(); return ux2ShowKeys(); }' in PAGE and 'selectTab("raccourcis", true)' in PAGE
    assert "e.ctrlKey || e.metaKey || e.altKey || typing(e.target)" in PAGE
    for k in ("j:", "k:", "b:", "n:", "r:", "m:", '"+":', '"-":', '"<":', '">":', "ArrowUp:", "PageDown:", "Digit0:", "Digit4:"):
        assert k in PAGE, k
    for label in ("↑ / ↓", "Page↑ / Page↓", "+ / −", "1 / 2 / 3 / 4", "< / >", "J / K", '["B",', '["?",'):
        assert label in PAGE, label  # chaque raccourci figure dans l'aide


def test_index_no_duplicate_toplevel_declarations():
    """Deux `const x` / `let x` de même nom au niveau racine du script font planter toute la page (SyntaxError) :
    ce test attrape ce que pytest ne voit pas, faute d'exécuter le JavaScript (déjà arrivé en fusionnant deux travaux)."""
    import re
    from collections import Counter
    html = open("index.html", encoding="utf-8").read()
    names = Counter(m.group(2) for m in re.finditer(r"^(const|let) (\w+)\b", html, re.M))
    assert not [n for n, c in names.items() if c > 1], [n for n, c in names.items() if c > 1]


def test_numeric_inputs_have_minus_left_plus_right():
    """Seuil, volume minimum et durée du verrou : [−] champ [+] (− à gauche, + à droite)."""
    import re
    html = open("index.html", encoding="utf-8").read()
    found = {}
    for m in re.finditer(r'<span class="stepper">(.*?)</span>', html, re.S):
        body = m.group(1)
        inp = re.search(r'<input[^>]*id="(\w+)"', body).group(1)
        assert body.index('data-d="-1"') < body.index(f'id="{inp}"') < body.index('data-d="1"'), inp
        found[inp] = True
    assert set(found) == {"thr", "volmin", "sidle"}, found
