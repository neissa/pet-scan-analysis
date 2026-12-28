# Tri des fixations : ce qui a été fait, mesuré et écarté

État au 28 décembre 2026. Ce document explique comment NETScan ordonne les fixations d'un TEP au FDG, ce que ce tri apporte, ce qui a été essayé sans succès et ce qui reste à faire. Le mode d'emploi est dans le [README](../README.md).

**Ce tri est une aide à l'ordre de lecture.** Le score n'est ni une probabilité de cancer, ni un avis médical. Il n'est pas validé cliniquement, et une absence de fixation ou un score bas ne rassure pas.

## En bref

- **But** : placer en haut de la liste les lésions qu'un radiologue retiendrait, sans jamais en masquer une.
- **Avant** : trois classes (« à examiner », « ambiguë », « fond ou physiologique »), puis tri par SUVmax dans chaque classe.
- **Maintenant** : un score de 0 à 100 par fixation, avec ses raisons. Les trois classes sont gardées.
- **Gain mesuré** sur 364 examens externes avec lésion : une lésion est en première ligne dans 313 examens, contre 242 avec l'ancien tri.
- **Limite principale** : le tri ne montre que ce qui est détecté. Il n'ajoute aucune fixation, sauf les petits foyers nets de la règle du sarcome.

## Comment le score est calculé

`score = intensité × explication`, dans [`relevance.py`](../relevance.py) (fonction pure `score`). Les informations sur le site viennent de [`followup.py`](../followup.py) (`_ctx`, `_site`, `_contraste`).

### 1. L'intensité, comparée au foie du patient

Le SULpeak est rapporté au foie, en échelle logarithmique :

| SULpeak | Points | Repère |
|---|---|---|
| 0,95 × foie ou moins | 0 | bas du grade 3 de Deauville en qPET (Hasenclever 2014) |
| 1,5 × foie + 2 écarts-types | 50 | seuil de mesurabilité PERCIST 1.0 (Wahl 2009) |
| 3 × foie ou plus | 100 | grade 5 de Deauville (Barrington et Kluge 2017) |

### 2. L'explication non tumorale

Une fixation normale peut être très intense (vessie, cerveau, cœur). La plus forte explication trouvée réduit donc le score. Une seule compte, car ces signes se recoupent.

| Explication trouvée | Facteur |
|---|---|
| Dans un organe à fixation normale, ou pas au-dessus du sang | × 0,1 |
| Voies urinaires, sphère ORL, périnée, zone exclue | × 0,25 |
| Autre confusion : contact d'un organe à fixation normale, graisse brune, air, volume limité à la fenêtre de mesure, tube digestif, os fixant moins de 6 fois la moelle du patient | × 0,5 |
| Aucune | × 1 |

Exemple : une fixation au seuil PERCIST vaut 50 si rien ne l'explique, 25 dans le côlon et 5 dans un organe à fixation normale.

Les repères d'intensité sont publiés. **Les trois facteurs, eux, sont un choix de conception** : c'est leur ordre qui compte, pas leur valeur exacte.

### 3. La règle du sarcome abdominal

Elle n'est active que si le type de cancer choisi dans l'onglet Suivi est « Sarcome desmoplastique à petites cellules rondes ». Après chimiothérapie, ces lésions fixent souvent peu et se lisent surtout par contraste (PMC13760126, 27 patients).

- Un foyer abdominal d'au moins 2,5 fois son voisinage (15 à 30 mm), sans autre explication, reçoit au moins 50 points.
- Il reste affiché même sous 0,1 mL, tant que le volume minimum n'est pas relevé.
- La règle relève un score, elle n'en baisse jamais.
- Son coût : des lignes en plus en haut de la liste, dont la plupart n'ont pas été confirmées. Son seuil a été réglé sur très peu d'examens.

## Comment le tri a été mesuré

### Examens externes

- Base publique autoPET ([FDG-PET-CT-Lesions](https://www.cancerimagingarchive.net/collection/fdg-pet-ct-lesions/), version « Defaced », CC BY 4.0) : 1 014 examens avec les lésions dessinées par des radiologues.
- 258 examens ont servi au réglage. Les autres ont été gardés pour le contrôle et jugés une seule fois : 755 examens de 682 patients, un patient déjà regardé ayant été retiré.
- Parmi ces 755 examens, 377 ont une lésion annotée. Dans 364 d'entre eux, au moins une lésion figure dans la liste de l'appli : les résultats portent sur ces 364.

### Examens réels

- 9 séances d'un seul patient. Seuls comptent comme lésions les 21 foyers cités un par un dans les comptes rendus et présents dans la liste, sur 7 séances.
- 102 autres fixations se trouvent dans une région dite atteinte, sans être citées une par une. On ne sait pas si ce sont des lésions : les résultats sont donnés sans elles, puis avec elles.
- Le rattachement des foyers aux comptes rendus a été fait par relecture automatique, pas par un médecin.

### Mesure utilisée

La **précision moyenne** va de 0 à 1 ; elle vaut 1 si toutes les lésions sont devant toutes les autres fixations.

## Résultats

### Examens externes (lot de contrôle)

| Tri | Précision moyenne | Lésion en 1re ligne | Lésion dans les 3 premières lignes |
|---|---|---|---|
| SUVmax seul | 0,54 | 133 / 364 | 75 % |
| Ancien tri de l'appli | 0,57 | 242 / 364 | 79 % |
| **Score de 0 à 100** | **0,71** | **313 / 364** | **91 %** |
| Score + modèles par zone (non intégré) | 0,75 | 318 / 364 | 93 % |

Écart entre le score et l'ancien tri : +0,14 (intervalle à 95 % : +0,12 à +0,17). L'ancien tri a été rejoué après coup sur les mesures enregistrées, sans rien régler.

Répartition des 49 793 fixations de ce lot selon leur classe :

| Classe | Fixations | Dont annotées comme lésion |
|---|---|---|
| À examiner | 2 916 | 1 953 (67 %) |
| Ambiguë | 43 340 | 3 980 (9 %) |
| Fond ou physiologique | 3 537 | 0 |

Aucune lésion annotée n'est donc classée « fond ou physiologique ». En revanche, deux sur trois restent « ambiguës » : il ne faut pas lire seulement la première classe.

### Examens réels

Fixations d'au moins 0,1 mL, règle du sarcome inactive.

Sans les fixations d'une région atteinte non citées :

| Tri | Précision moyenne | Foyer cité en 1re ligne | Foyers cités dans les 5 premières lignes |
|---|---|---|---|
| SUVmax seul | 0,27 | 0 / 7 | 5 / 21 |
| Ancien tri de l'appli | 0,30 | 1 / 7 | 9 / 21 |
| **Score de 0 à 100** | **0,93** | **6 / 7** | **20 / 21** |
| Score + modèles par zone (non intégré) | 0,92 | 6 / 7 | 20 / 21 |

Dans la liste complète, ces fixations prennent des lignes :

| Tri | Précision moyenne | 1re ligne citée ou en région atteinte | Foyers cités dans les 5 / 10 / 20 premières lignes |
|---|---|---|---|
| SUVmax seul | 0,23 | 0 / 7 | 2 / 13 / 20 |
| Ancien tri de l'appli | 0,22 | 3 / 7 | 7 / 9 / 16 |
| **Score de 0 à 100** | **0,58** | **7 / 7** | **11 / 18 / 20** |
| Score + modèles par zone (non intégré) | 0,60 | 7 / 7 | 11 / 18 / 20 |

En pratique, il faut donc lire au moins les 20 premières lignes, et un foyer cité sur 21 est encore plus bas. Quand la règle du sarcome est active, les petits foyers ajoutés repoussent un peu les lignes suivantes : lire alors au moins les 25 premières.

**Ces chiffres sont optimistes** : les règles ont été choisies sur ces mêmes séances. Le résultat à retenir est celui des examens externes.

### Temps de calcul

Le score ajoute environ 0,25 seconde par examen sur PC, pour 50 comme pour 296 fixations. L'attente de 3 à 8 secondes vient de la recherche des fixations, inchangée. Le temps sur tablette n'a pas été mesuré.

## Ce qui a été essayé et écarté

| Essai | Résultat | Décision |
|---|---|---|
| Rabaisser un pic très intense (« urine ou artefact ? ») | rabaissait surtout de vraies lésions | signalé, sans effet sur le score |
| Rabaisser les foyers peu contrastés | perdait des lésions près de l'aorte et du pancréas | écarté |
| Modèles appris sur les 50 premiers examens | bons sur autoPET, mauvais sur les séances réelles | écartés |
| Modèle du bassin | rendait le tri instable sur les séances réelles | retiré |
| Modèles par zone, sans le bassin | +0,045 en précision moyenne sur le lot de contrôle ; -0,014 sur les séances réelles, dans la tolérance fixée | retenus, **pas encore codés dans l'appli** |
| Réseau de neurones 3D pour trier | 0,82 à 0,85 sur autoPET, mais 0,56 à 0,87 sur les séances réelles contre 0,985 pour les règles sur la même liste | écarté |

La cause des échecs sur les séances réelles n'est pas démontrée. Ces examens ne ressemblent pas à ceux de la base d'apprentissage.

## La détection : une recherche à part

Le tri ne trouve pas les lésions manquées. Un moteur de détection a donc été étudié séparément ; **il n'est pas dans l'appli**. Il réunit deux réseaux de neurones : LesionTracer, déjà publié, et un modèle entraîné pour ce projet.

- **Examens externes** (202 examens jugés une seule fois, dont 94 malades) : 82 % des lésions trouvées en moyenne par malade, aucun malade sans lésion trouvée, environ une fausse alerte par examen. Entre 0,1 et 0,3 mL, seulement 25 % des lésions sont trouvées. La réunion des deux modèles ne fait pas mieux que LesionTracer seul de façon démontrée. LesionTracer a probablement déjà vu ces examens lors de son pré-entraînement : ce résultat peut être optimiste.
- **Séances réelles** : 38 foyers cités, dont 34 jugés (3 presque éteints et 1 non localisable sont écartés). Ce relevé est plus large que celui des 21 foyers ci-dessus. La liste de l'appli est prise ici sans volume minimum et sans la règle du sarcome.

| Recherche | Foyers retrouvés |
|---|---|
| Moteur seul | 16 |
| 10 premières lignes de l'appli | 21 |
| Moteur + 10 premières lignes | 24 |
| Les deux + emplacements déjà cités, règle fixée d'avance | 26 |
| Les deux + emplacements déjà cités, second essai | 28 |
| Liste complète de l'appli (1 168 lignes) | 29 |

Le résultat de 28 est fragile : règle modifiée après avoir vu le premier résultat, un seul patient, et des positions repérées avec le même alignement que celui de la méthode testée.

Trois pistes n'ont pas apporté de gain démontré sur les séances réelles : le grain des images, la présentation d'une image à activité augmentée et l'affinage sur des lésions affaiblies.

## Limites

- Score non calibré : 80 ne veut pas dire « 80 % de risque ».
- autoPET ne contient que des lymphomes, des mélanomes, des cancers du poumon et des examens sans lésion.
- La tête et le cou y sont masqués : la règle ORL et les ganglions du cou n'ont pas été évalués.
- Le seuil osseux (6 fois la moelle) et la règle du sarcome (2,5 fois le voisinage) ont été réglés sur très peu d'examens.
- Les résultats valent avec les organes de TotalSegmentator. Avec les organes par règles, le tube digestif n'est pas reconnu.
- Une fixation non annotée n'est pas forcément normale, et une fixation non citée par un compte rendu n'est pas une « lésion ratée » : elle est au plus à montrer au radiologue.

## Changer une règle

1. Modifier `relevance.py` et ajouter un cas à `tests/test_relevance.py`.
2. Augmenter `relevance.VERSION` si une classe ou une proposition change.
3. Mesurer sur le lot de réglage : `python scripts/mesure_score.py "<base>" "<résultats>" --lot reglage`.
4. Le lot de contrôle a déjà servi au bilan ci-dessus, à l'entraînement du moteur (553 examens) et à son examen final (202) : ne pas régler dessus. Une nouvelle preuve demandera d'autres examens.
5. Mettre à jour ce document et le README.

## Reste à faire

- Coder les modèles par zone dans l'appli, s'ils sont souhaités.
- Faire relire par un médecin le rattachement des foyers aux comptes rendus.
- Trouver des examens de sarcome abdominal annotés, pour vérifier la règle.
- Mesurer le temps de calcul sur tablette.
