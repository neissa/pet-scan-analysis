"""Garde-fous de la barre du haut, des modales et du panneau (index.html, sans navigateur : présence des éléments et du câblage)."""
import re
from pathlib import Path

from page import PAGE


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


def test_modals_keep_ids_and_pdf_contract():
    """Modales natives « Séances » (mêmes ids A et B) et « Exporter en PDF » ; contrat seances / lesions, anciens champs retirés."""
    s = PAGE[PAGE.index('<dialog id="ux2-sessions"'):]
    s = s[:s.index("</dialog>")]
    for i in ("folder", "open", "srs-a", "srs-b", "cload"):
        assert f'id="{i}"' in s, i
    d = PAGE[PAGE.index('<dialog id="ux2-pdfdlg"'):]
    d = d[:d.index("</dialog>")]
    assert 'id="pdfanon" checked' in d and 'id="pdf"' in d and "Annuler" in d and 'id="ux2-pdfsess"' in d and 'id="ux2-pdfles"' in d
    assert "toutes_lesions" not in PAGE and "toutes_seances" not in PAGE
    assert '"d:" + ux2Iso(d)' in PAGE and 'lesions: { mode, ids: mode === "suivies" ? [] : ux2PdfLesions()[mode].map(l => l.peak) }' in PAGE
    for k in ("aucune", "cochees", "toutes", "suivies"):
        assert f'["{k}", ' in PAGE, k
    assert "sans_identite: state.sans_identite, ...opts" in PAGE
    assert '$("ux2-sessbtn").onclick = () => ux2Open("ux2-sessions")' in PAGE
    # accueil : la modale puis directement le sélecteur de dossier natif
    assert '$("eopen").onclick = () => { ux2Open("ux2-sessions"); if (browseOk || window.PetScanAndroid) $("sfolder").click(); }' in PAGE
    assert "showModal()" in PAGE and 'if ($("ux2-sessions").open) $("ux2-sessions").close()' not in PAGE  # reste ouverte pendant le chargement


def test_favorites_removed():
    """Plus de favoris : ni étoile, ni filtre « Favoris », ni mode d'export ; les choix ✓ restent."""
    for s in ("favb", "toggleFav", "favSet", "--fav", 'name="relf" value="fav"', "ux2-star"):
        assert s not in PAGE, s
    assert "const valKey" in PAGE


def test_threshold_gear_and_exclusions_layout():
    """Roue à côté du seuil (ouvre les réglages), zones exclues après le seuil et contenant « Masquer les excrétions »."""
    sec = PAGE[PAGE.index("<summary>Points de fixation</summary>"):]
    assert sec.index('id="thrgear"') < sec.index('id="detset"') < sec.index('id="exclset"') < sec.index('id="tbl"')
    ex = sec[sec.index('id="exclset"'):sec.index("</details>", sec.index('id="exclset"'))]
    assert 'id="card-seuil"' in sec and sec.index('id="card-seuil"') < sec.index('id="thrgear"')
    assert 'id="hidephysio"' in ex and 'id="exedge"' in ex and 'id="exbone"' in ex and 'id="exspleen"' in ex


def test_tabs_and_settings_dialogs():
    """Trois onglets Image, Fixations, Suivi (dans cet ordre) ; Raccourcis et Données sortis du panneau, en modales
    ouvertes par la roue des réglages (et la touche ?), hors du panneau latéral (qui peut être masqué)."""
    tabs = PAGE[PAGE.index('role="tablist" aria-label="Panneau"'):PAGE.index('id="vgrip"')]
    assert tabs.count('role="tab"') == 3 and 'data-tab="suivies"' not in tabs and 'id="pane-suivies"' not in PAGE
    assert tabs.index('data-tab="image"') < tabs.index('data-tab="lesions"') < tabs.index('data-tab="suivi"')
    assert ">Fixations<" in tabs and 'data-tab="donnees"' not in tabs and 'data-tab="raccourcis"' not in tabs
    assert 'id="keyhelp"' not in PAGE and 'id="keysbtn"' not in PAGE and "openHelp" not in PAGE
    aside = PAGE[PAGE.index('id="inspector"'):PAGE.index("</aside>")]
    for d in ("pane-raccourcis", "pane-donnees"):
        assert f'<dialog id="{d}" class="ux2-dlg"' in PAGE and f'id="{d}"' not in aside, d
    pane = PAGE[PAGE.index('id="pane-raccourcis"'):]
    pane = pane[:pane.index("</dialog>")]
    assert 'id="keylist"' in pane and "Molette sur une image" in pane
    menu = PAGE[PAGE.index('id="settings"'):PAGE.index("</header>")]
    assert 'id="gotodata"' in menu and 'id="gotokeys"' in menu
    assert 'ux2Open("pane-donnees")' in PAGE and 'ux2Open("pane-raccourcis")' in PAGE and "dataopen" not in PAGE


def test_fixations_tab_validate_session_and_followed_card():
    """Zones exclues repliées dans Fixations ; une seule carte « Lésions suivies », ouverte en tête de l'onglet Suivi ;
    le bouton du bas applique et enregistre le suivi avant de passer à la séance suivante, jamais après un échec."""
    assert '<details class="card subsec" id="exclset">' in PAGE
    assert PAGE.count('id="card-ref"') == 1 and PAGE.count('id="reftbl"') == 1 and "refOpen" not in PAGE
    suivi = PAGE[PAGE.index('id="pane-suivi"'):]
    assert suivi.index('<details class="card subsec" id="card-ref" open hidden>') < suivi.index('id="followsec"')
    assert ">↻ Réappliquer le suivi<" in PAGE and ">Appliquer à cette séance seulement<" in PAGE and "↻ Relancer" not in PAGE
    assert ">Cliquez Suivre sur un point pour créer les lésions suivies<" in PAGE
    nxt = PAGE[PAGE.index("async function goNext"):PAGE.index("async function rerunRef")]
    assert nxt.index("applyFollow(false)) return") < nxt.index('refRecord({ reviewed: true })') < nxt.index("nextSess()")
    assert "b.dataset.busy" in nxt and "finally" in nxt
    assert "a_valider" not in PAGE and "pendingN" not in PAGE and '$("fapply").disabled = !has || !frefsN;' in PAGE
    assert 'id="fstep4"' in PAGE and 'id="fstep5"' not in PAGE
    img = PAGE[PAGE.index('id="pane-image"'):]
    assert "Molette sur une image" not in img[:img.index("</section>")]


def test_single_calc_box_ganglion_button_and_sessions_autoclose():
    """Une seule case « Garder les calculs » (Données) ; « Ganglion » : bouton direct à état pressé, plus dans le menu ☰ ;
    la modale Séances se referme à la transition « pas de A -> A affichée » ; la lecture du pool reste dans le widget « series »."""
    assert 'id="ecalc"' not in PAGE and 'id="scalc"' not in PAGE and 'id="dcalc"' in PAGE and 'CALC_BOXES = ["dcalc"]' in PAGE
    assert ">Ouvrir un dossier DICOM<" in PAGE
    assert 'data-op="ganglion" aria-pressed="${!!l.ganglion}"' in PAGE and '["ganglion", "",' not in PAGE
    assert 'srsCloseOnA(noA, watch())' in PAGE and 'srsCloseOnA(true, watch())' in PAGE
    close = PAGE[PAGE.index("async function srsCloseOnA"):]
    assert 'was = noA && dlg.open' in close[:close.index("}")] and 'busy("series"' in PAGE


def test_autocenter_zooms_on_current_lesion():
    """Autocentrage : centré sur le curseur croisé (dernier point cliqué ou lésion choisie, jamais un ancien repère), fenêtre
    ≈ 80 mm bornée au zoom max, effet dès l'appui et dès le premier clic ; le curseur bougé (MIP compris) est rafraîchi."""
    assert "const UX2_WIN_MM = 80;" in PAGE and "/ UX2_WIN_MM, 1, 16)" in PAGE and "mmSize(v)" in PAGE
    zoomfn = PAGE[PAGE.index("function ux2AutoZoom"):PAGE.index('$("autocenter").onclick')]
    assert "marker" not in zoomfn                                             # pas de repère périmé
    assert "if (autoCenter) { ux2AutoZoom(); refresh(); }" in PAGE           # bouton : effet immédiat
    assert "if (autoCenter) ux2AutoZoom(true);" in PAGE                       # clic sur une image (pick)
    assert "if (autoCenter) ux2AutoZoom(); else recenter();" in PAGE         # lésion choisie
    assert "autoCenter ? new Set([...SLICES, v]) : [v]" in PAGE              # MIP rafraîchi avec l'autocentrage
    assert '$("reset").onclick = () => { for (const [v] of views) zoom[v] = { z: 1, x0: 0, y0: 0 }' in PAGE


def test_data_panel_toolbar_and_evolution_contract():
    """Données : chiffrement retiré de l'affichage (#secu caché sauf protection déjà posée, activation jamais montrée), plus
    de bouton « Aperçu » (description uniforme au choix du menu) ; opacité du TEP toujours visible ; autocentrage = aussi
    autoalignement en A/B ; vignettes cliquables ; bouton Évolution par point de fixation et par lésion suivie."""
    assert 'id="secu" hidden' in PAGE and '$("secu").hidden = !s.verrou;' in PAGE and '$("senable").hidden = true;' in PAGE
    assert 'id="dprev"' not in PAGE and ">Aperçu<" not in PAGE and '$("dwhat").onchange = dataPreview;' in PAGE
    assert 'id="alphabox" title=' in PAGE and '$("alphabox").hidden' not in PAGE
    assert "if (autoCenter && cmpReady) autoAlign(true);" in PAGE and '$("autoalign").onclick = () => autoAlign();' in PAGE
    assert PAGE.count("vignette(") >= 3 and 'class="vignette"' in PAGE and PAGE.count('class="vignette"') == 1 and "goDate(b.dataset.d" in PAGE and "return watch();" in PAGE
    assert '<td class="evo">' in PAGE and '["evo", "line-chart-line"' in PAGE and "/srs/evo?c=" in PAGE and 'id="evodlg"' in PAGE


def test_threshold_status_block():
    """Bloc d'état du seuil en tête de « Points de fixation » : zone polie, aria-busy, barre indéterminée sans animation si réduite."""
    sec = PAGE[PAGE.index("<summary>Points de fixation</summary>"):]
    assert sec.index('id="ux2-thr"') < sec.index('id="thrmode"')
    assert 'id="ux2-thr" class="ux2-thr" aria-live="polite" aria-busy="false"' in PAGE
    assert "@media (prefers-reduced-motion: reduce) { .ux2-indet i { animation: none" in PAGE
    for s in ("Calcul du seuil PERCIST en cours : segmentation du foie", "Seuil utilisé : ", "PERCIST : 1,5 × ",
              "Référence foie indisponible → seuil manuel", "Détection des fixations…", "détectée"):
        assert s in PAGE, s


def test_resize_grip_merged_into_tab_bar():
    """Poignée de hauteur dans la barre des onglets (hors du tablist), clavier et mémorisation « insph » gardés."""
    bar = PAGE[PAGE.index('<div class="ux2-tabbar">'):PAGE.index('id="panes"')]
    assert 'role="tablist"' in bar and 'id="vgrip" role="separator"' in bar
    tablist = bar[bar.index('role="tablist"'):bar.index("</div>")]
    assert "vgrip" not in tablist  # un tablist ne contient que des onglets
    for k in ("ArrowUp:", "PageUp:", "Home:", "End:"):
        assert k in PAGE
    assert 'lsSet("insph"' in PAGE and "#vgrip { min-height: 44px; }" in PAGE


def test_lesions_tab_shows_origin_and_followed_evolution():
    """Onglet Lésions : tranche et date d'origine d'une lésion suivie sous son nom ; son bouton Évolution ouvre l'évolution de la lésion."""
    assert "function originTxt(l)" in PAGE and "originTxt(l.reflesion)" in PAGE
    assert "l.reflesion ? evoLesion(l.reflesion)" in PAGE


def test_followed_card_shows_origin():
    card = PAGE[PAGE.index("function renderRefCard"):PAGE.index("async function addRef")]
    assert "originTxt(r.l)" in card and 'data-op="evo"' in card and "evoLesion(r.l)" in card


def test_plus_button_adds_validated_lesion():
    """＋ : la lésion est intégrée d'emblée, sans étape de validation."""
    add = PAGE[PAGE.index("async function addRef"):PAGE.index("let frefsN")]
    assert "pending" not in add and "à valider" not in add.split("{", 1)[1]


def test_evolution_popup_captions_show_slice_number():
    assert "`${abbr} ${it.pos[axis] + 1}`" in PAGE and 'id="evoplane"' in PAGE


def test_followed_card_click_without_measure_still_moves_or_says_why():
    assert "return gotoRef(r);" in PAGE and "position inconnue sur cette séance" in PAGE
