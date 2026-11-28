<p align="center"><img src="assets/netscan-256.png" alt="NETScan" width="160"></p>

# NETScan

[![tests](https://github.com/neissa/pet-scan-analysis/actions/workflows/tests.yml/badge.svg)](https://github.com/neissa/pet-scan-analysis/actions/workflows/tests.yml)

**NETScan** est une visionneuse locale pour études TEP/CT (18F-FDG) au format DICOM : SUV, points de fixation, mesures, comparaison de deux séances.

> Recherche / apprentissage uniquement, **pas un dispositif médical**. Les données restent sur votre machine.

## Téléchargement

Les applications prêtes à l'emploi sont dans la section [**Releases**](../../releases) :

- `PetScan-win64.zip` : Windows, sans installer Python (décompresser, lancer `PetScan.exe` ; SmartScreen peut avertir, exécutable non signé).
- `PetScan-android-debug.apk` : tablette Android 8.0+ (APK de debug, à autoriser en « sources inconnues »).

Ou depuis les sources (**Python 3.10 ou plus**, numpy ≥ 1.23, scipy ≥ 1.8.1, matplotlib ≥ 3.6, pydicom, pillow ; ce sont les versions embarquées dans l'APK, testées aussi en 3.15) :

```
pip install -e .
python viewer.py "<dossier DICOM>"   # http://127.0.0.1:8000
python viewer.py --demo              # volume synthétique, sans DICOM
python petscan.py <dossier> --thr 2.5 --mip mip.png   # ligne de commande
pytest -q   # ~110 tests sur fantômes synthétiques, rejoués à chaque push (Python 3.10 avec les versions de l'APK, et 3.13)
```

## Fonctions

### Chargement et SUV
- **Lecture DICOM rapide** : ouvre un dossier de séries TEP (et CT) en quelques secondes. Lecture parallèle adaptée au nombre de cœurs, barre de progression, en-têtes mis en cache.
- **SUV poids corporel** : valeurs quantitatives. Correction de la décroissance entre l'injection et l'acquisition.
- **Fenêtre « Séances »** (icône dossier de la barre du haut, ou « Ouvrir un dossier DICOM » de l'écran d'accueil) : champs « Séance A / Charger » et « Séance B / Comparer » dans une boîte modale (Échap ferme, le focus revient au bouton) ; elle se referme d'elle-même une fois la séance A chargée. La progression du chargement reste visible au premier plan.
- **Sélecteur de dossier au clic** : un clic dans le champ A ou B ouvre le sélecteur natif (Windows, Android). A et B sont indépendants ; « Charger » valide un chemin saisi.
- **Série CT au choix** : plusieurs CT dans l'examen ? Un menu permet de changer (les séries partielles sont signalées).
- **Infos patient** : lues dans les en-têtes, cadre replié par défaut, jamais enregistrées.

### Visualisation
- **Trois coupes** : axial, coronal, sagittal synchronisés, avec fenêtre SUV réglable et fusion TEP + CT.
- **Préréglages de fenêtre SUV** : « Corps entier », « Foie », « Cerveau », « Lésions » (SUV max 5, 3, 10 et 8 ; touches 1 à 4) en plus du curseur ; dès que la référence foie PERCIST est connue, corps, foie et lésions deviennent 2,5 ×, 1,5 × et 4 × le SUV moyen du foie (arrondis à 0,5). Le préréglage actif est rempli et coché.
- **Opacité du TEP** : curseur de 0 à 100 %. En mesure, réglé automatiquement (TEP ≥ 70 %, CT ≤ 20 %), modifiable ensuite.
- **MIP rotatif** : projection d'intensité maximale, curseur d'angle et lecture ; trois MIP alignés sur une ligne en comparaison.
- **Zoom et navigation** : molette = coupe, Ctrl + molette = zoom sous la souris, curseur de zoom, boutons −/+ à répétition, réinitialisation.
- **Raccourcis clavier** (touche `?` ou bouton « Raccourcis » : aide en boîte de dialogue modale, Échap ferme et rend le focus) : ↑ / ↓ coupe suivante / précédente de la vue survolée ou cliquée (Maj ×10), Page↑ / Page↓ 10 coupes, + / − / 0 zoom, N / R / M outil (Naviguer, Règle, Mesure auto), 1 à 4 préréglages SUV, < / > SUV max ∓ 0,5, J / K lésion suivante / précédente, B alterner A / B. Inactifs pendant la saisie (champ, liste) et avec Ctrl / Alt / Cmd ; les flèches restent aux curseurs, onglets, boutons radio et lignes de tableau qui s'en servent ; chiffres lus par position (mêmes touches en AZERTY et QWERTY).
- **Autocentrage** : recentre l'image sur le point courant à chaque changement.
- **Thème** : clair, sombre ou identique au système (menu Réglages, roue crantée).
- **Barre du haut** : icône dossier (fenêtre « Séances »), « Exporter PDF » (case « Sans identité ») ; la roue crantée ouvre le menu Réglages (thème, panneau latéral affiché ou non, accès aux données enregistrées).
- **Lisibilité** : texte de base 13 px (jamais sous 12 px), espacements sur une échelle de 4/8 px, contrastes ≥ 4,5:1 en thèmes clair et sombre (valeurs mesurées en commentaire des jetons), accent cyan tiré du logo réservé à l'action principale et à l'état actif, cibles d'au moins 28 px (44 px au tactile). Les tableaux larges défilent seuls, sans faire défiler le panneau de côté.
- **Écran d'accueil** : sans séance chargée, une carte centrée propose « Ouvrir un dossier DICOM » et les dossiers récents (s'ils sont activés), avec une phrase de confidentialité ; outils, séance B, export et panneau latéral n'apparaissent qu'une fois la séance ouverte.
- **Panneau à onglets** : Image (affichage, mesures, organes, comparaison et alignement fin), Lésions (points de fixation, ganglions candidats), Suivi (carte de référence, avis, courbes, vignettes), Données (patient, données enregistrées). Flèches, Début et Fin au clavier ; badges de compteur (points affichés, avertissements du suivi) ; seul le contenu de l'onglet défile ; onglet actif mémorisé dans le navigateur (listé et supprimable dans « Données enregistrées »).
- **Dates des séances** : JJ/mm, ou JJ/mm/aaaa si l'année diffère de l'année en cours.

### Points de fixation
- **Détection par seuil SUV** : SUVmax, SUVmean, MTV, TLG et pic par lésion. Seuil, volume minimum et durée du verrou se règlent avec un bouton − à gauche et un bouton + à droite du champ, sur la même ligne que l'intitulé (répétition en maintenant), ou au clavier.
- **Filtre de volume** : masque les petites lésions sous un volume minimal (mL), avec compteur.
- **Tableau triable** : tri par n'importe quelle colonne, y compris la distance au dernier point cliqué.
- **Favoris** : étoile pour garder des points et y revenir.
- **Filtre de pertinence** : « Afficher : toutes / moyennes et hautes / hautes » (contrôle segmenté) et case « Masquer les excrétions et fixations physiologiques » (au contact ou près d'un organe à fixation physiologique, ou excrétion possible) ; compteur « 27 points affichés sur 611 » ; le filtre ne change que l'affichage (les totaux PERCIST portent sur tous les points retenus). Choix mémorisé dans le navigateur (clé `lesfilter`, comptée parmi les préférences dans « Données enregistrées »).
- **Navigation entre lésions** : J / K (ou ◀ ▶ au-dessus du tableau) vont au point suivant / précédent dans l'ordre affiché (tri et filtres compris), comme un clic sur la ligne : les trois vues se centrent dessus, la ligne est surlignée (fond et barre à gauche) et défile dans le tableau, un lecteur d'écran annonce « Point de fixation 3 sur 27 : SUVmax … ». Même chose pour les ganglions candidats et les nouvelles fixations du suivi : J / K suivent le dernier tableau utilisé, sinon celui de l'onglet affiché. L'ordre est figé pendant les sauts (le tri par distance ne bascule pas d'un point à l'autre) et s'arrête aux bouts.
- **Survol** : un anneau sur les trois vues repère la lésion survolée dans le tableau.
- **Localisation** : organe dans ou près duquel se trouve le point.
- **Pertinence** (indice heuristique 0–100, classe haute / moyenne / faible ; tri par défaut, décroissant) : range les points du plus probablement lésionnel au moins probable. Base 50 + points : contraste SULmax / foie (bonus annulé près d'un organe physiologique : débord possible), volume (quelques voxels = bruit ; pénalité levée pour une lésion contrastée, SULmax / foie ≥ 1,5, dont le SULpeak garde au moins la moitié du SULmax : au seuil PERCIST le volume dépend du seuil), pic isolé (SUVmax / SUVmean), localisation (dans / au contact / près du cœur, des reins, de la vessie, du cerveau), excrétion possible (trajet urétéral à < 20 mm), densité CT au pic (tissu, air, os dense), et pour un point apparié à une lésion de la carte suivie : validée, persistance sur plusieurs dates, présente à la référence (exclue = plafonnée à 20). Un critère non évaluable (pas de CT, pas de foie) vaut 0 et est listé ; le détail des critères s'ouvre en cliquant sur l'indice. Poids en tête de `relevance.py`. Les nouvelles fixations du suivi sont aussi triées par pertinence (100 mesurées, 30 affichées, nombre total indiqué).
- **PERCIST** : SUL (masse maigre, James ; repli SUV poids signalé sans taille ni sexe), SULpeak (sphère de 1 cm³) et SULmax par lésion, référence foie (sphère de 3 cm placée automatiquement, repli marge 0 puis sphère de 2 cm si le foie segmenté est étroit, moyenne ± écart-type, seuil 1,5 × moy. + 2 σ), seuil de détection PERCIST (référence foie ramenée en SUV) ou manuel, voxels de la vessie, des reins, du cerveau et du cœur (+ 1 cm) retirés avant détection (une lésion à leur contact est signalée), case « retenir » par ligne et totaux MTV / TLG des lésions retenues.

### Mesures
- **Règle** : distance en mm sur 2 clics, recalculée en direct.
- **Mesure auto** : région connexe autour du clic, sur le TEP (≥ X % du max local) ou le CT (± tolérance HU). Plus grand diamètre et étendue perpendiculaire.
- **Loupe ×4** : viseur creux pour placer les points précisément ; au tactile, appui long.

### Comparaison de deux séances
- **Recalage automatique** : B recalée sur A par translation (corrélation du squelette au CT), avec score.
- **Alignement fin** : curseurs z/y/x par séance, et bouton « Aligner B sur A (auto) » (zone locale ou corps entier).
- **Mix et différence** : A | B avec poignée de séparation, ou différence A − B (bleu = baisse, rouge = hausse).
- **Alterner A / B** (contrôle du recalage) : la ligne du bas montre la même coupe en A puis en B recalée ; bouton « Alterner A / B » ou touche B, curseur « Fondu A → B », clignotement facultatif (une image toutes les 0,5 s, jamais automatique quand le système demande de réduire les animations). La séance affichée est écrite en grand dans le coin de chaque image (« A 01/01 », « B 01/06 », « A → B 50 % ») ; une mesure auto ou un PDF depuis cette ligne portent sur la séance montrée. Aucune route serveur en plus : les deux images sont chargées, la bascule est instantanée.
- **Évolution par lésion** : SUVmax B et Δ % dans le tableau.

### Suivi multi-dates (carte de référence)
- **Avis en tête de l'onglet Suivi** : statut en grand (code, mot et symbole : ✓ réponse complète, ↘ partielle, → stable, ↗ progression, ? non évaluable), détail par date et tableau repliés dessous ; avertissements (comparabilité, conditions, grille) regroupés en un seul bloc repliable avec leur nombre, repris en badge sur l'onglet.
- **Parcours guidé** : bandeau « 1 Référence → 2 Appliquer → 3 Avis » en tête de l'onglet Suivi ; chaque étape est marquée fait (coche), en cours (cadre épais, pastille pleine) ou bloquée (cadre pointillé) avec sa raison en une phrase (« aucune référence définie », « séance non recalée », « avis provisoire : enregistrer la date »…) ; seule l'action de l'étape en cours est en style primaire. État déduit des données déjà chargées par la page, rien de plus côté serveur.
- **Définir comme référence** : les points retenus (✓) deviennent la carte du patient (position DICOM et voxel, date, SUVmax/SULmax, SULpeak, volume à 50 % du max local, organe) ; ajout d'un point au clic, renommage, note, exclusion, retrait.
- **Patient reconnu** à l'ouverture d'une séance ; « Appliquer le suivi » (jamais automatique) recale la séance sur la référence (squelette au CT ; petite rotation rigide, ≤ 10° par axe, et translation sous-voxel retenues seulement si la corrélation gagne au moins 0,03, appliquées aux positions des lésions et non au TEP ; raffiné à ±15 mm par lésion ; corrélations avant/après, angles et translation affichés), puis mesure chaque lésion à sa position, sans seuil global (voxels de la vessie, des reins, du cœur et du cerveau écartés ; ⚠ « excrétion possible » si max > 20 ou à < 20 mm d'un rein, de la vessie ou de l'uretère estimé, la lésion restant mesurée) et propose les nouvelles fixations.
- **Tableau de suivi** : une colonne par date (n dates), Δ % du SUVmax vs référence et vs date précédente ; « Enregistrer cette date » ajoute les mesures (nombres seulement) et les conditions de la séance (activité, poids, incorporation, machine, unité SUL/SUV, référence foie). MTV/TLG ne servent à aucun statut.
- **Courbes d'évolution** (SVG, sans dépendance) : cible PERCIST par date (référence en trait pointillé, nadir repéré) et lésions suivies (SULpeak, SUVmax ou diamètre CT ; légende cliquable ; lésions exclues en pointillé gris) ; axe des dates proportionnel au temps, tableau de valeurs repliable.
- **Méthode d'analyse** : « Type de cancer » (sarcome desmoplastique à petites cellules rondes, autre / général) puis « Méthode » (PERCIST 1.0 par défaut, ou RECIST 1.1), choix mémorisé avec le patient pseudonymisé. Registre extensible (`methods.py`, un module `method_*.py` par méthode).
- **Avis de statut PERCIST** (aide à la lecture, pas un avis médical), calculé sur les lésions suivies à chaque date (et sur la séance affichée si le suivi y est appliqué sans être enregistré) : cible = lésion retenue la plus active (SULpeak ; SULmax si elle fait moins de 1 ml) ; RMC (cibles ≤ moyenne du foie), RMP (≥ 30 % et ≥ 0,8 de baisse), PMP (≥ 30 % et ≥ 0,8 de hausse, nouvelle lésion retenue par l'utilisateur, ou volume d'une lésion ≥ +75 % et ≥ +1 ml), sinon MMS. Lésions « excrétion possible » ou au contact du cœur, des reins, de la vessie ou du cerveau : exclues et listées. Avertissements : conditions d'acquisition différentes ou illisibles, SUL de repli, référence foie absente ou variable (> 20 %), cible sous le seuil de mesurabilité, volume « limité à la fenêtre ». Nadir de la cible (plus basse valeur depuis la référence incluse) et % vs nadir par date, dans le texte et le tableau ; une remontée ≥ 30 % et ≥ 0,8 depuis le nadir est signalée (« remontée depuis le nadir », avertissement) sans changer le statut officiel, calculé vs référence.
- **Vignettes** (panneau repliable du suivi, chargé à l'ouverture) : une ligne par lésion retenue, une colonne par date ; coupe axiale (ou coronale) de ±40 mm centrée sur la lésion mesurée à cette date, fusion TEP sur CT, fenêtre SUV commune, croix au centre. Positions issues du suivi déjà appliqué (aucun recalage refait). Gardées en mémoire seulement, jamais sur disque : une date n'a de vignette que si sa séance a été ouverte avec le suivi appliqué depuis le lancement de l'application.
- **Rapport de suivi (PDF)** (bouton du panneau de suivi, construit en mémoire) : méthode et type de cancer, avis de statut (détail par date, mention « aide à la lecture, pas un avis médical, recherche uniquement »), courbes (cible PERCIST avec référence et nadir, lésions suivies en SULpeak), tableau de suivi par date (SUVmax, SULpeak, Δ % vs référence et vs date précédente), vignettes (au plus 6 lésions × 6 dates, sinon renvoi vers l'écran), avertissements de comparabilité. **Sans identité** : ni nom, ni identifiant, ni naissance, ni dossier ; dates d'examen seulement.
- **Réponse hétérogène** (PERCIST et RECIST, aide à la lecture) : à chaque date, chaque lésion de référence retenue (mêmes exclusions) est classée en baisse / stable / hausse d'après son SULpeak (SULmax sous 1 ml) vs référence, seuils PERCIST (≥ 30 % et ≥ 0,8) ; « Lésions : x en baisse, y stables, z en hausse » (et non évaluables), ⚠ « réponse mixte » si au moins une baisse et une hausse à la même date.
- **Avis de statut RECIST 1.1** (aide à la lecture, pas un avis médical) : à chaque mesure d'une lésion suivie, son diamètre est mesuré sur le CT de la séance, dans le plan axial, à la position de la lésion (région par tolérance ± 50 HU ; plus grand diamètre et petit axe), et enregistré avec la date (nombres seulement). Cibles choisies à la référence parmi les lésions retenues, plus grandes d'abord : 5 au plus, 2 par organe ; mesurable si ≥ 10 mm (2 × l'épaisseur de coupe si elle dépasse 5 mm) ; ganglion (bouton « G » de la carte) : petit axe ≥ 15 mm (10–15 mm : non cible). Somme des diamètres par date, % vs référence et vs nadir : RC (cibles disparues, ganglions < 10 mm), RP (≤ −30 % vs référence), PE (≥ +20 % et ≥ +5 mm vs nadir, nouvelle lésion retenue, ou progression sans équivoque des non-cibles cochée par le lecteur), sinon MS ; NE si un diamètre manque. Mêmes exclusions que PERCIST (à une date au moins).

### Organes et export
- **Segmentation d'organes** (approximative) : poumons (sans trachée), cœur, foie, rate (sans la maladie périsplénique hyperfixante), reins, vessie, cerveau, squelette, aorte thoracique descendante (référence pool sanguin PERCIST affichée si le foie est atteint) et liquide libre (ascite, approximatif), uretères estimés (chemin de coût minimal rein → vessie dans le rétropéritoine, attiré par une fixation urinaire tubulaire ; à défaut, ligne droite rein → vessie), par règles CT + TEP, hors ligne. Seuls cœur, reins, vessie et cerveau sont exclus des mesures (marge 10 mm, 5 mm autour du cœur).
- **Ganglions candidats** (section repliable, détection approximative, règles CT + TEP sans apprentissage, `nodes.py`) : calculés en arrière-plan après les organes. Tissu mou (−10 à 110 HU) hors organes segmentés, ouvert (boule de 2,5 mm) pour détacher les ponts fins ; composante retenue si petit axe axial ≥ 6 mm, plus grand diamètre ≤ 40 mm, étendue 3D ≤ 45 mm (vaisseaux, œsophage, muscles rejetés), grand / petit axe 3D ≤ 3, forme pleine (volume / ellipsoïde d'inertie ≥ 0,6), ≤ 30 ml, au moins 50 % de graisse (ou de poumon) dans la couronne de 3 mm, pas de gaz digestif ni d'organe segmenté au contact. Petit et grand axe mesurés dans le plan axial par la même géométrie que RECIST (`_describe`), bord à −30 HU. Chaîne par règles grossières (médiastinale, hilaire, axillaire, para-aortique / rétropéritonéale, iliaque, inguinale, mésentérique / péritonéale, autre) d'après poumons, rachis, vessie et hauteur ; fixant si SUVmax ≥ moyenne de la référence foie (sans foie : ≥ 1,5 × le fond des tissus mous) ; confiance 0–1 heuristique. Tableau triable, clic = aller au centre, « Ajouter au suivi » = ajout à la carte. Une lésion suivie à ≤ 10 mm d'un candidat (définition de la référence, ajout, enregistrement d'une date) est marquée ganglion automatiquement, « (auto, à confirmer) » ; le bouton « G » prime et la détection n'y revient plus. Le critère « ganglion candidat au CT » ajoute 5 points à l'indice de pertinence.
- **Export PDF** : coupes avec mesures, liste des mesures et, si « Sans identité » (coché par défaut, à côté du bouton) est décoché, le cadre patient (nom, identifiant, naissance…) : ce PDF-là contient l'identité, à partager avec précaution.

### Tactile (tablette)
- **Appui long** : loupe ×4 qui suit le doigt.
- **Pincement** : zoom et déplacement à deux doigts.
- **Glisser-déposer natif désactivé** : pas de gêne au toucher.
- **Portrait (< 1000 px)** : le panneau passe sous l'image ; sa hauteur se règle avec la poignée en haut du panneau (cible de 44 px au tactile ; au clavier : flèches ↑ ↓, Page préc./suiv., Début, Fin) et reste mémorisée dans le navigateur (clé `insph`, listée dans « Données enregistrées »). Le tableau des points de fixation n'y garde que les colonnes prioritaires (favori, retenu, n°, pertinence, SUVmax, localisation) ; un bouton par ligne déplie le détail (distance, SULpeak, SULmax, SUVmean, MTV, TLG, évolution B). Page à la largeur réelle de l'appareil (`<meta name="viewport">`, zoom du navigateur permis), sans défilement horizontal.

### Retours d'état
- **Calculs longs visibles et annulables** : chargement d'une séance (A ou B, ou d'une autre série CT) et suivi affichent leur étape et leur avancement (« Mesure des lésions (3 sur 8)… », barre `role="progressbar"`, indéterminée quand la durée est inconnue) avec un bouton **Annuler** : l'arrêt a lieu entre deux étapes (lot de fichiers lus, lésion suivante) et la séance affichée, la séance B et le suivi précédent restent inchangés (`/cancel?what=load|compare|follow`, route qui change l'état : `Sec-Fetch-Site` exigé ; étape du suivi lue sur `/fstatus`). Segmentation des organes, ganglions candidats, vignettes et rapports PDF annoncent leur calcul (texte et `aria-busy`), sans bouton Annuler : leur arrêt en cours de route n'est pas sûr ou ne ferait rien gagner.
- **Pas de double clic** : pendant un calcul, son bouton est désactivé et dit pourquoi (« Suivi en cours… », « Préparation du PDF… ») ; le serveur refuse aussi un second suivi simultané.
- **Messages d'erreur utiles** : une phrase qui dit ce qui ne va pas puis que faire (« Alignement automatique impossible : il faut le CT des deux séances. Alignez à la main avec les curseurs. »), sans trace technique, nom d'exception ni chemin de dossier ; toute erreur du serveur, y compris 403/404/500, est du JSON `{"error": …}` lisible par la page. Serveur local arrêté : « Le serveur local ne répond pas… » au lieu d'une page qui ne réagit plus.
- **Accessibilité** : ordre de tabulation de la page (aucun `tabindex` > 0) ; nom accessible pour chaque contrôle, avec la lésion concernée sur les boutons icônes (« Renommer L2 », « Favori, point n° 3 », « Retenir le point n° 3 ») ; tableaux nommés (`aria-label`), en-têtes triables = vrai bouton dans un en-tête de colonne portant `aria-sort`, le focus reste sur l'en-tête après le tri ; curseurs de coupe lus « 31 sur 60 », zoom « × 2,0 », poignée A | B « A 50 %, B 50 % » ; coupe annoncée poliment (une fois la molette au repos) quand elle change hors de son curseur ; focus visible ≥ 3:1 partout (liseré de fond ; blanc cerné de noir sur l'image) ; menu Réglages non modal qui se ferme quand le focus le quitte, Échap rend le focus à la roue crantée (les seules boîtes modales sont celles du navigateur, `confirm`/`prompt`, qui gèrent leur focus). Préférences système : mouvement réduit (animations coupées, lecture du MIP à 1 image/s), transparence réduite (filigrane retiré du fond, mention « Recherche uniquement · pas un dispositif médical » dans la barre du haut, légendes et toast opaques), contraste accru (filigrane estompé, légendes noir sur blanc, bordures renforcées) ; au tactile, cibles de 44 px (en-têtes, favoris, curseurs, poignée A | B, lignes des tableaux). Vérifié par un audit scripté (noms vides, identifiants dupliqués, rôles ARIA invalides, `aria-sort` mal placé, références ARIA cassées, tableaux et images sans nom) ; non vérifié avec un vrai lecteur d'écran.
- **Annonces** pour lecteurs d'écran : erreurs dans une zone `role="alert"` (assertive), succès et étapes de calcul dans une zone `aria-live="polite"` ; le pourcentage de progression est porté par la barre (`aria-valuenow`), pas relu à chaque tic.

### Confidentialité
- **Local uniquement** : serveur sur 127.0.0.1, contrôle de l'hôte, pas de journal des requêtes.
- **Seule exception au « rien sur disque »** : un dossier unique (`~/.netscan`, à côté de `PETSCAN_CONFIG` sur Android) avec les cartes de référence pseudonymisées (empreinte salée de l'identifiant + naissance, jamais le nom, l'identifiant ni la naissance) et les réglages ; dossiers récents désactivés par défaut ; tout est listé et supprimable (aperçu, confirmation) dans le panneau « Données enregistrées », favoris du navigateur compris.
- **Chiffrement optionnel** (désactivé par défaut ; bloc « Protection des données » du panneau) : avec `pip install -e .[chiffrement]` (bibliothèque `cryptography`), une phrase secrète (8 caractères au moins) chiffre en place cartes de référence, sel du pseudonyme et réglages (clé dérivée par scrypt, chiffrement authentifié Fernet ; écriture atomique, chiffrée avant d'atteindre le disque) ; « Déchiffrer » fait la migration inverse. La phrase est envoyée en corps de requête POST, jamais dans l'URL, et la clé n'est gardée qu'en mémoire du serveur (« Verrouiller maintenant » l'oublie, comme l'arrêt de l'appli). **Phrase oubliée = données perdues** (aucune récupération ; il reste à supprimer le dossier `~/.netscan` à la main). Sans `cryptography`, l'option est désactivée et expliquée.
- **Verrou des données** (avec le chiffrement, ou seul, fichiers en clair) : tant qu'il est actif, les routes du dossier de données (inventaire, aperçu, suppression, réglages, références, suivi, avis, export) exigent un jeton de session aléatoire, créé au déverrouillage, gardé en mémoire du serveur et dans un cookie de session `HttpOnly`, `SameSite=Strict` (jamais dans l'URL) ; il expire après une durée d'inactivité choisie à l'activation (15 min par défaut ; la clé de chiffrement est alors oubliée) ; bouton « Verrouiller maintenant ». Chaque phrase fausse impose un délai croissant côté serveur (1, 2, 4… s, 5 min au plus) pendant lequel tout essai est refusé. Les contrôles existants (hôte, `Sec-Fetch-Site`, `no-store`) restent en place.
- **Export pseudonymisé** (bloc du panneau « Données enregistrées ») : la carte de suivi d'un patient en JSON, nombres, dates et positions seulement (lésions : numéro, statut, organe segmenté, voxel, mm ; mesures et conditions chiffrées par date) ; ni nom, identifiant, naissance, ni nom ou note des lésions, machine, pseudonyme ou chemin. Le dossier de référence n'y figure que si on le demande, et par son seul dernier segment (qui peut lui-même nommer le patient).

## Publier une version

Les fichiers des releases ne sont plus construits à la main : poser un tag suffit (`git tag v0.3.0 && git push origin v0.3.0`). Le workflow [`release.yml`](.github/workflows/release.yml) construit Windows, Linux et l'APK sur GitHub et crée la release avec les trois fichiers ; les notes viennent de `release-notes/<tag>.md` si ce fichier existe, sinon elles sont générées. « Run workflow » (onglet Actions) construit sans publier, pour tester.

## Construire soi-même

`build/`, `dist/` et `*.spec` sont ignorés par git.

**Windows** (icône `assets/netscan.ico`) :

```
pip install -e . pyinstaller
python -m PyInstaller --noconfirm --clean --onedir --name PetScan --icon assets/netscan.ico --add-data "index.html;." viewer.py
```

Résultat : `dist/PetScan/` (à garder entier). Le build est propre à l'OS ; à refaire après toute modification.

**Android** : projet Gradle dans `android/` (serveur Python embarqué via [Chaquopy](https://chaquo.com/chaquopy/), Python 3.10, WebView, `arm64-v8a` et `x86_64`, minSdk 26). Prérequis : JDK 17 ou 21 (pas 25), SDK Android (platform 37, Android 17 ; AGP 9.5, Gradle 9.9, Chaquopy 17.2), Python 3.10, et `android/local.properties` (non commité) :

```
sdk.dir=C:/Users/<vous>/AppData/Local/Android/Sdk
```

```
$env:JAVA_HOME = "C:\chemin\vers\jdk-21"
cd android
.\gradlew.bat assembleDebug
adb install -r app\build\outputs\apk\debug\app-debug.apk
```

À la première ouverture, l'appli demande l'accès à tous les fichiers (le serveur lit les DICOM par chemin). Copier l'examen dans un dossier de la galerie, puis toucher le champ de la séance.

**Exports dans l'appli** (PDF d'écran, rapport de suivi, carte JSON pseudonymisée) : la page passe le fichier au pont Android `NetScanAndroid.saveFile`, qui l'écrit dans **Téléchargements** (Android 10+, sans permission ; Android 8-9 : `Android/data/fr.petscan/files/Download`) puis propose « Ouvrir » / « Partager ». Le pont n'accepte que la page du serveur local (`http://127.0.0.1:8000/`), les types PDF et JSON, 64 Mo au plus, et un nom nettoyé ; il ne journalise ni le contenu ni le nom. **Attention** : le fichier enregistré sort du dossier privé de l'appli, Téléchargements est lisible par les autres applications ; garder « Sans identité » coché sauf besoin. Tests JVM : `.\gradlew.bat testDebugUnitTest`.

## Limites

- **Android** : un examen réel demande beaucoup de RAM ; lecture DICOM séquentielle (plus lente) ; exports vérifiés sur émulateur (Android 17) avec un PDF d'essai, pas encore avec un examen réel ni sur Android 8-9 ; chiffrement du dossier de données indisponible (`cryptography` n'est pas dans les paquets installés par Chaquopy, `android/app/build.gradle.kts`) ; APK de debug non signé ; carte SD non testée.
- **Mesure** : le seuil fixe capte aussi les fixations physiologiques (cerveau, cœur, vessie, reins) ; segmentation d'organes heuristique ; uretère estimé, approximatif (une chaîne ganglionnaire allongée et fixante peut passer pour un uretère et être marquée « excrétion possible » ; repli sur la droite rein → vessie sans CT ou si le chemin dépasse 2 fois cette droite).
- **Comparaison** : translation seule en A/B, rotation rigide légère possible en suivi (pas de déformation) ; SUV comparables seulement si dose, poids, incorporation et machine sont proches. Comparaison A/B : si les espacements diffèrent de plus de 0,5 %, B (TEP et CT) est rééchantillonnée sur l'espacement de A (linéaire, même origine) et un avertissement « B rééchantillonnée de … à … mm » le signale ; le TEP interpolé ne sert qu'à l'affichage (différence, mélange), le SUVmax de B du tableau des lésions est lu sur sa grille native (la mesure manuelle sur B reste approchée). Suivi multi-dates : grilles d'espacements différents acceptées (ex. 1,37 → 1,56 mm) ; le CT de référence est rééchantillonné (linéaire, même origine DICOM) pour le recalage sur la zone commune des deux CT, les positions sont converties en mm et les SUV mesurées sur la grille native de chaque séance (jamais interpolées) ; un avertissement le signale, car SUVmax et volume dépendent de la taille du voxel (volume partiel).
- **Avis de statut** : PERCIST simplifié (référence = première date, le nadir est affiché sans changer le statut officiel ; croissance jugée sur le volume à 50 % du max local, pas sur le TLG) ; les nouvelles fixations ne comptent que si vous les avez ajoutées à la carte ; dates enregistrées avant cette version sans conditions d'acquisition (comparabilité non vérifiée) ni taille de voxel (« taille de voxel non enregistrée » ; grille différente de plus de 5 % signalée, y compris pour la séance affichée non enregistrée, SUVmax et volume en dépendent). RECIST 1.1 : mesures sur le CT basse dose sans injection de la TEP-CT (non diagnostiques), diamètre par tolérance HU approximatif (région fuyante, non bornée ou de densité non tissulaire = lésion non mesurable, jamais de valeur inventée ; une lésion disparue fait souvent « fuir » la région, la RC est donc rarement conclue), cible non ganglionnaire considérée disparue sous 5 mm, ganglions marqués à la main ou proposés par la détection approximative (à confirmer), dates enregistrées avant cette version « diamètre non enregistré » (NE).
- **Pertinence** : heuristique non calibrée (poids réglés à la main, aucune base annotée) : ce n'est ni une probabilité ni un avis médical. Au seuil PERCIST, les volumes sont petits : la pénalité « petit volume » est levée pour une fixation contrastée qui n'est pas un pic d'un voxel, ce qui fait aussi passer en « moyenne » une partie des petites taches de bruit des reconstructions bruitées (seul le suivi départage une vraie petite lésion d'une tache de même intensité) ; l'intestin n'est pas segmenté et l'uretère n'est qu'estimé (excrétion jugée sur un trajet rein → vessie calculé au CT, ligne droite en repli ; une petite fixation ronde, osseuse ou loin des reins et de la vessie, à moins de 20 mm de ce trajet est aussi marquée).
- **Ganglions candidats** : règles fixées à la main, sans base annotée ni sensibilité / spécificité mesurées. Un ganglion collé à un vaisseau, une anse ou un muscle (même densité) n'est pas vu, ni un ganglion de moins de ~6 mm ; une anse collabée (surtout dans le mésentère, confiance abaissée), un vaisseau coupé court ou une glande peuvent passer pour un ganglion. Sur 4 examens réels d'un même patient : 54 à 86 candidats par examen, ~3 s chacun, surtout de petit axe < 10 mm, ~5 % fixants ; candidats peu reproductibles d'une date à l'autre après recalage global par translation (~10 % retrouvés à ≤ 10 mm, mieux pour les chaînes inguinales et para-aortiques) : liste de pistes, pas un inventaire.
- **Absent** : DICOM multi-séries.
- Ne committez jamais de DICOM (`.gitignore` les exclut).

## Licence

[MIT](LICENSE). Le logiciel est fourni tel quel, sans garantie ; ce n'est pas un dispositif médical.
