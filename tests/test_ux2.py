"""Contrats de la page qu'aucun test Python ne couvre autrement (le JS n'est pas exécuté) : export PDF et enregistrement du suivi."""
from page import PAGE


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


def test_next_session_never_records_after_a_failed_follow():
    nxt = PAGE[PAGE.index("async function goNext"):PAGE.index("async function rerunRef")]
    assert nxt.index("applyFollow(false)) return") < nxt.index('refRecord({ reviewed: true })') < nxt.index("nextSess()")
    assert "b.dataset.busy" in nxt and "finally" in nxt


def test_telephone_une_orientation_et_zones_sures():
    """Téléphone : viewport-fit=cover (zoom permis), choix d'orientation au-dessus des images, sessions hors du cadre qui défile, panneau repliable."""
    assert 'viewport-fit=cover' in PAGE and "user-scalable=no" not in PAGE and "maximum-scale" not in PAGE
    seg = PAGE[PAGE.index('id="orisel"'):PAGE.index('<div id="views">')]
    assert [v for v in ("axial", "coronal", "sagittal", "mip") if f'name="ori" value="{v}"' in seg] == ["axial", "coronal", "sagittal", "mip"]
    nav = PAGE[PAGE.index('<nav class="tools"'):PAGE.index("</nav>")]
    x = nav[nav.index('<div class="tools-x">'):nav.index('id="sessmenu"')]
    # outils dans .tools-x, fermé avant le menu des séances (dans le cadre qui défile, sa liste serait rognée)
    assert 'id="toolsel"' in x and 'id="reset"' in x and x.count("<div") == x.count("</div>") + 1   # + 1 : la div du menu elle-même
    assert "env(safe-area-inset-bottom)" in PAGE and 'data-v="${v}"' in PAGE
    assert "setInspMin(!$(\"app\").classList.contains(\"inspmin\"))" in PAGE and 'lsSet("ori"' in PAGE
