"""Contrôles statiques de la revue du lot F (interface, images, données, séances) : le JS n'est pas exécuté, on lit la page réassemblée."""
from page import PAGE


def _segment(debut, fin):
    """Texte de PAGE entre le premier `debut` et le premier `fin` qui le suit."""
    i = PAGE.index(debut)
    return PAGE[i:PAGE.index(fin, i)]


def test_legende_organes_echappee():
    """Nom et couleur des organes viennent du cache disque : jamais injectés bruts dans le tableau (XSS)."""
    assert "${o.nom}" not in PAGE and "color:${o.couleur}" not in PAGE
    assert "${esc(o.nom)}" in PAGE
    assert "/^#[0-9a-f]{6}$/i.test(o.couleur)" in PAGE


def test_build_vide_la_liste_de_la_seance_precedente():
    """Une nouvelle séance n'hérite pas des points et des cibles de l'ancienne tant que /lesions n'a pas répondu."""
    b = _segment("async function build(info)", "\n}\n")
    assert "lesionList = []; lesRows = [];" in b and '$("tbl").replaceChildren()' in b
    assert '$("iatbl").hidden = true; $("iatblbox").pour = null; $("iatblbox").replaceChildren();' in b  # ni bouton ni aperçu IA de l'ancienne séance


def test_suppression_lit_la_reponse_du_serveur():
    """« Données supprimées. » seulement si /data/delete a réussi ; sinon le message du serveur, et le navigateur n'est pas vidé."""
    d = _segment('$("ddel").onclick', "applyTheme(); if (lesionList")
    assert "r.error" in d and "return;" in d[d.index("r.error"):d.index("r.error") + 120]
    assert d.index("r.error") < d.index('say("Données supprimées.")') and d.index("r.error") < d.index("localStorage.clear()")


def test_liste_des_seances_reconstruite_seulement_si_elle_change():
    """Pendant une lecture, la liste et la barre de séances ne sont pas reconstruites à chaque tick (un appui serait perdu)."""
    r = _segment("function srsRender(", "\nasync function srsAddOne")
    assert "else list.replaceChildren(" in r and r.index("if (!change)") < r.index("else list.replaceChildren(")
    assert 'querySelector(".srs-etat")' in r and "p.value = s.progress" in r
    p = _segment("async function srsPoll()", "\n// La modale se referme")
    assert "if (change) renderSteps();" in p and "srsRender(change)" in p


def test_focus_garde_apres_redessin_du_tableau():
    """Après une action au clavier (Entrée, Espace), la ligne (ou la case) gardée au focus reprend le focus dans le tableau redessiné."""
    assert 'data-fid="${lesId(l)}"' in PAGE and 'tr class="les' in PAGE
    assert "function renderLesionsKeepFocus(l)" in PAGE
    g = _segment("function gotoLesion(l)", "\n}\n")
    t = _segment("function toggleValid(l)", "\n}\n")
    assert "renderLesionsKeepFocus(l)" in g and "renderLesionsKeepFocus(l)" in t


def test_focus_rendu_seulement_au_clavier():
    """Après un clic à la souris, la ligne ne reprend pas le focus : ↑ / ↓ (exclues sur `tr`, demarrage.js) doivent encore changer de coupe."""
    f = _segment("function renderLesionsKeepFocus(l)", "\n}\n")
    assert 'a.matches(":focus-visible")' in f and f.index(":focus-visible") < f.index("renderLesions();")
