"""Pertinence d'une fixation : un SCORE de 0 à 100 qui ordonne la lecture, une classe et ses raisons.
Ni une probabilité, ni un avis médical ; aucune fixation n'est masquée par défaut.

score = intensité x explication. Intensité : SULpeak rapporté au foie du patient, en échelle logarithmique entre des repères
publiés (0 : 0,95 x foie, bas du grade 3 de Deauville en qPET, Hasenclever et al. 2014 ; 50 : seuil PERCIST ; 100 : 3 x foie,
borne haute du grade 5, Barrington et Kluge 2017). Explication : la plus forte cause non tumorale trouvée compte seule (les
signes sont redondants) : x 0,1 dans un organe à fixation physiologique ou pas au-dessus du sang, x 0,25 pour un site
physiologique habituel (`FORTS`), x 0,5 pour une autre confusion. Ces trois facteurs sont un choix de conception, pas des valeurs
publiées : leur ordre de grandeur compte, pas leur valeur exacte (mesure : scripts/mesure_score.py).

- Mesurabilité : SULpeak >= 1,5 x SUL moyen du foie + 2 écarts-types (repli : 2 x sang aortique + 2 écarts-types). PERCIST 1.0
  (Wahl et al., J Nucl Med 2009) : critère de mesurabilité, pas de malignité.
- Intensité : repères médiastin (sang) / foie de l'échelle de Deauville (classification de Lugano 2014), validés pour le
  lymphome seulement.
- Petite lésion : intensité sous-estimée sous environ 3 fois la résolution (effet de volume partiel, Soret et al., J Nucl Med
  2007) ; signalée, jamais pénalisée.
- Confusions : organe à fixation physiologique, excrétion urinaire, graisse brune (-190 à -10 HU, BARCIST 1.0), air.
- Os : la fixation se compare à la moelle du patient (stimulée par la chimiothérapie ou le G-CSF, elle dépasse le foie) ; sans
  anomalie au CT, 42 % seulement des foyers osseux étaient malins (Zamora et al., Ann Nucl Med 2021).
- Sphère ORL : amygdales, glandes salivaires et cordes vocales fixent normalement, de façon symétrique ou médiane (rapport
  droite / gauche des amygdales normales : 0,70 à 1,36).
- Tube digestif : sa fixation normale est fréquente et variable, d'où « à vérifier » ; jamais « fond », car un foyer colique focal
  est néoplasique dans 70 % des cas (Kousgaard et al. 2017).
- Contraste avec le voisinage (15-30 mm) : essayé pour rabaisser, puis écarté (il perdait des lésions près de l'aorte et du pancréas).
- Expert sarcome abdominal (ctx « contraste », fourni pour ce seul type de cancer) : après chimiothérapie, les lésions de la tumeur
  desmoplastique fixent souvent peu (SUVmax médian 3,3) et l'intensité ne les sépare pas du reste ; elles se lisent par contraste
  avec le fond voisin (PMC13760126, 27 patients). Un foyer abdominal net et sans autre explication est donc « à examiner » même
  sous le seuil PERCIST. Il relève seulement, ne rabaisse jamais.
"""
import math
import re

from organs import ORGANS, PHYSIO
from petscan import BELOW, EXCL_ZONES, WINDOW

VERSION = 4  # à incrémenter quand une règle change la classe ou la proposition
LIBELLE = "score de pertinence et classe (critères publiés ; ni une probabilité ni un avis médical)"
CLASSES = {"haute": "à examiner", "moyenne": "ambiguë", "faible": "fond ou physiologique"}
PROPOSITIONS = {"suivre": "suivre", "ecarter": "écarter", "revoir": "à revoir"}  # libellés ; la décision reste au lecteur
PHYSIO_NOMS = {ORGANS[k][0] for k in PHYSIO}
# résolution supposée de 6 mm : 3 x 6 = 18 mm de diamètre, soit environ 3 ml
PETITE_ML = 3.0
HU_GRAISSE, HU_AIR = (-190, -10), -500
# signalé sans effet depuis la version 3 : sur autoPET, ce signe rabaissait surtout de vraies lésions très actives
SPIKE_SUV, SPIKE_Q = 15.0, 2.0
A_VERIFIER, FOND = "à vérifier", "fond"
SOUS, PLAFOND = 0.95, 3.0  # x foie : score d'intensité 0 et 100
FOIE_SUPPOSE = {"mean": 1.5, "sd": 0.25}  # SUL du foie normal (Wahl 2009), sans référence mesurée : pour ordonner seulement
FORTS = ("excrétion possible", "sphère ORL", "périnée", "zone exclue")  # sites physiologiques habituels
# shortcut: seuil choisi sur très peu d'examens ; à revoir sur d'autres patients
OS_MOELLE = 6.0
# shortcut: seuil réglé sur très peu d'examens (résultat proche de 2 à 4 ; 1,5 dans l'article) ; aucune base publique de ces tumeurs pour le vérifier
FOYER_NET = 2.5
VENTRE = re.compile("Côlon|Intestin|Duod|Estomac|Foie|Rate|Pancréas|Surrénale|Vésicule|porte|cave inf|Rein|iliaque|psoas|Prostate|Aorte")
DIGESTIF = ("Côlon", "Intestin grêle", "Duodénum", "Estomac")  # noms de TotalSegmentator ; les organes par règles n'en ont aucun
# motifs mémorisés avec une décision : noms des critères de `score` qui portent, ou ont porté, un effet (vocabulaire fermé, exporté)
MOTIFS = ("intensité", "localisation", "excrétion possible", "zone exclue", "pic focal très intense", "volume", "densité CT au pic",
          "sphère ORL", "périnée", "os", "tube digestif")
# champs d'une fixation lus par `score` : avec le contexte, tout ce qu'il faut pour rejouer une décision (`entree`)
_LUS = ("suv_max", "suv_mean", "sul_max", "sul_peak", "mtv_ml", "vol_ml", "physio", "organe", "contact", "flags", "exclu")


def _nombre(v):
    return f"{v:.2f}".replace(".", ",")


def _localisation(lesion):
    """(texte, effet) : « dans » un organe physiologique = fond ; contact ou voisinage = à vérifier (un implant peut s'y coller)."""
    org, phys = lesion.get("organe"), lesion.get("physio")
    if org:
        nom = org.split(" ", 1)[1] if org.startswith("dans ") else org[len("près de "):] if org.startswith("près de ") else ""
        if nom in PHYSIO_NOMS:
            return org, FOND if org.startswith("dans ") else A_VERIFIER
    contact = sorted(PHYSIO_NOMS & set(lesion.get("contact") or ())) or ([phys] if phys else [])
    if contact:
        return "au contact : " + ", ".join(contact), A_VERIFIER
    return org or "hors organe physiologique", ""


def _intensite(peak, foie, seuil):
    """0 à 100 : 0 à SOUS x foie, 50 au seuil PERCIST, 100 à PLAFOND x foie ; logarithmique entre ces repères."""
    bas, haut = SOUS * foie, max(PLAFOND * foie, 1.2 * seuil)
    if not peak or peak <= bas:
        return 0.0
    if peak < seuil:
        return 50 * math.log(peak / bas) / math.log(seuil / bas)
    return min(100.0, 50 + 50 * math.log(peak / seuil) / math.log(haut / seuil))


def score(lesion, ctx=None):
    """lesion : champs de `petscan.analyze` ou `petscan.measure_at` (+ organe, exclu). ctx, tout facultatif : foie et sang =
    {mean, sd} en SUL (`liver_reference`, `blood_pool_reference`), hu = densité CT au pic, moelle = SUL médian du rachis,
    excretion, ganglion, orl, perinee, os (booléens : site du pic, `followup._ctx`), contraste = SUVmax sur SUV médian autour (sarcome abdominal seulement).
    Retourne {score, classe, proposition, criteres: [{nom, valeur, effet}]} ; effet : « » (information), « à vérifier » ou
    « fond » ; proposition : clé de PROPOSITIONS, « revoir » dès que la mesurabilité n'a pas pu être évaluée
    ou que le point est dans une zone exclue (EXCL_ZONES, pegfilgrastim compris)."""
    ctx = ctx or {}
    foie, sang = ctx.get("foie"), ctx.get("sang")
    flags = lesion.get("flags") or []
    cr = []
    add = lambda nom, valeur, effet="": cr.append({"nom": nom, "valeur": valeur, "effet": effet})

    sm, peak = lesion.get("sul_max", lesion.get("suv_max")), lesion.get("sul_peak")
    seuil = 1.5 * foie["mean"] + 2 * foie["sd"] if foie else 2 * sang["mean"] + 2 * sang["sd"] if sang else None
    mesurable = None if seuil is None or peak is None else peak >= seuil
    if mesurable is None:
        add("mesurabilité PERCIST", "non évaluée (pas de référence foie ni sang)")
    else:
        add("mesurabilité PERCIST", f"SULpeak {_nombre(peak)} {'≥' if mesurable else '<'} {_nombre(seuil)}"
            + ("" if foie else " (repli sang)"))

    if sm is not None and sang and sm <= sang["mean"]:
        add("intensité", "pas au-dessus du sang", FOND)
    elif sm is not None and foie:
        add("intensité", "au-dessus du foie" if sm > foie["mean"] else "pas au-dessus du foie")

    v = lesion.get("mtv_ml", lesion.get("vol_ml"))
    if v is not None and v < PETITE_ML:
        add("petite lésion", f"{_nombre(v)} ml : intensité probablement sous-estimée (volume partiel)")

    add("localisation", *_localisation(lesion))
    if (lesion.get("organe") or "").startswith("dans ") and lesion["organe"][len("dans "):] in DIGESTIF:
        add("tube digestif", "fixation normale fréquente ; un foyer isolé reste à vérifier", A_VERIFIER)
    if ctx.get("excretion") or "excrétion possible" in flags:
        add("excrétion possible", "oui", A_VERIFIER)
    zone = next((z for z in (lesion.get("exclu"), *flags) if z in EXCL_ZONES), None)  # lésion suivie : dans flags
    if zone:
        add("zone exclue", zone, A_VERIFIER)
    mean, mx = lesion.get("suv_mean"), lesion.get("suv_max")
    if mean and mx and mx >= SPIKE_SUV and mx / mean >= SPIKE_Q:
        add("pic focal très intense", "urine ou artefact ?")
    for f in (WINDOW, BELOW):
        if f in flags:
            add("volume", f, A_VERIFIER if f == WINDOW else "")

    hu = ctx.get("hu")
    if hu is not None and hu < HU_AIR:
        add("densité CT au pic", f"{hu:.0f} HU : air (recalage ou artefact ?)", A_VERIFIER)
    elif hu is not None and HU_GRAISSE[0] <= hu <= HU_GRAISSE[1]:
        add("densité CT au pic", f"{hu:.0f} HU : graisse (graisse brune ?)", A_VERIFIER)
    if ctx.get("orl"):
        add("sphère ORL", "symétrique ou médiane (amygdales, glandes salivaires, cordes vocales ?)", A_VERIFIER)
    if ctx.get("perinee"):
        add("périnée", "sous la vessie, près de la ligne médiane (urine, testicules, canal anal ?)", A_VERIFIER)
    if ctx.get("os") and ctx.get("moelle") and sm is not None:
        k = sm / ctx["moelle"]
        add("os", f"{_nombre(k)} x la moelle du patient", "" if k >= OS_MOELLE else A_VERIFIER)
    if ctx.get("ganglion"):
        add("ganglion candidat au CT (≤ 10 mm)", "oui")

    effets, k = {c["effet"] for c in cr}, ctx.get("contraste")
    net = (k is not None and k >= FOYER_NET and mesurable is not None and effets == {""} and not ctx.get("os")
           and bool(VENTRE.search(lesion.get("organe") or "")))
    if net:
        add("foyer abdominal net", f"{_nombre(k)} x le voisinage (lecture d'un sarcome abdominal)")
    f = foie or (sang and {"mean": sang["mean"] * 4 / 3}) or FOIE_SUPPOSE  # PERCIST : 2 x sang vaut 1,5 x foie
    note = _intensite(sm if peak is None else peak, f["mean"], seuil or 1.5 * f["mean"] + 2 * f["sd"])
    note *= 0.1 if FOND in effets else 0.25 if any(c["effet"] and c["nom"] in FORTS for c in cr) else 0.5 if A_VERIFIER in effets else 1
    note = max(note, 50) if net else note
    classe = "faible" if FOND in effets else "haute" if (mesurable or net) and A_VERIFIER not in effets else "moyenne"
    exclue = any(z in EXCL_ZONES for z in (lesion.get("exclu"), *flags))  # hors calcul PERCIST : ne jamais proposer de suivre
    proposition = "revoir" if mesurable is None or exclue else {"haute": "suivre", "faible": "ecarter"}.get(classe, "revoir")
    return {"classe": classe, "score": round(note), "proposition": proposition, "criteres": cr}


def entree(lesion, ctx=None):
    """Entrées de `score` à ranger avec une décision : `score(**entree(lesion, ctx))` rend le même résultat, sans l'image."""
    ref = lambda r: r and {"mean": r["mean"], "sd": r["sd"]}
    return {"lesion": {k: lesion[k] for k in _LUS if k in lesion},
            "ctx": {k: ref(v) if k in ("foie", "sang") else v for k, v in (ctx or {}).items()}}


def motifs(criteres):
    return [c["nom"] for c in criteres if c["effet"]]


_DATE = re.compile(r"^\d{2}/\d{2}/\d{4}$")  # seule forme de date rendue par `bilan` (une carte peut venir d'un fichier importé)
DECISIONS = ("suivre", "ecarter", "revoir")  # « annuler » retire la décision : la fixation n'est plus comptée
AVIS_IA = ("suivre", "ecarter", "revoir", "indetermine")  # second avis par IA (avis_ia.py) connu à la décision : champ `ia` du journal


def bilan(cartes, regles=VERSION, mm=10):
    """Ce que l'appli classait contre ce que le lecteur a décidé, en COMPTES BRUTS : jamais un taux (le lecteur voyait la
    proposition, et les fixations d'un même patient ne sont pas indépendantes : lire le nombre de patients). cartes : [(nom,
    carte)]. De chaque journal `decisions`, seule la dernière décision de chaque fixation compte (même date, à ≤ mm d'après
    l'espacement enregistré à cette date, à défaut celui de la carte ; « annuler » la retire ; celles d'un LLM, source « pilote », ne sont pas du lecteur : ignorées) et `score` est rejoué sur son
    `entree` avec les règles d'aujourd'hui. Rend {regles, decisions, patients, seances, seances_revues, illisibles (entrées
    abîmées, non comptées), classe_decision, proposition_decision et ia_decision (décisions prises avec un second avis IA
    connu, champ `ia`) {ligne: {décision: nombre}}, retenues_faibles, hautes_ecartees, changements} ; ces trois listes :
    [{patient, date, decision, classe, motifs}], `changements` (classe
    enregistrée sous une autre version que `regles` et différente de la classe rejouée) avec `avant` et `regles` en plus."""
    table = lambda lignes: {l: dict.fromkeys(DECISIONS, 0) for l in lignes}
    out = {"regles": regles, "decisions": 0, "patients": 0, "seances": 0, "seances_revues": 0, "illisibles": 0,
           "classe_decision": table(CLASSES), "proposition_decision": table((*PROPOSITIONS, "inconnue")), "ia_decision": table(AVIS_IA),
           "retenues_faibles": [], "hautes_ecartees": [], "changements": []}
    for nom, m in cartes:
        garde = []  # dernière décision de chaque fixation
        for d in m.get("decisions") or []:
            try:
                if d.get("source") == "pilote":
                    continue
                sp = ((m.get("dates") or {}).get(d["date"]) or {}).get("spacing") or m.get("spacing") or (1, 1, 1)
                loin = [x for x in garde if x["date"] != d["date"] or sum(((a - b) * s) ** 2 for a, b, s in zip(x["vox"], d["vox"], sp)) > mm * mm]
                if d["decision"] in DECISIONS:
                    loin.append({**d, "rejoue": score(**d["entree"])})
                garde = loin
            except (KeyError, TypeError, ValueError, AttributeError):  # carte importée, entrée abîmée : comptée à part
                out["illisibles"] += 1
        for x in garde:
            c, p = x["rejoue"]["classe"], x.get("proposition")
            out["classe_decision"][c][x["decision"]] += 1
            out["proposition_decision"][p if p in PROPOSITIONS else "inconnue"][x["decision"]] += 1
            if x.get("ia") in AVIS_IA:
                out["ia_decision"][x["ia"]][x["decision"]] += 1
            ligne = {"patient": nom, "date": x["date"] if _DATE.match(str(x["date"])) else "?", "decision": x["decision"], "classe": c, "motifs": motifs(x["rejoue"]["criteres"])}
            if c == "faible" and x["decision"] == "suivre":
                out["retenues_faibles"].append(ligne)
            if c == "haute" and x["decision"] == "ecarter":
                out["hautes_ecartees"].append(ligne)
            if x.get("regles") != regles and x.get("classe") != c:
                v = x.get("regles")
                out["changements"].append({**ligne, "avant": x["classe"] if x.get("classe") in CLASSES else None,
                                           "regles": v if type(v) is int else None})
        out["decisions"] += len(garde)
        out["patients"] += bool(garde)
        out["seances"] += len({x["date"] for x in garde})
        out["seances_revues"] += len(m.get("seances_revues") or [])
    return out


VOL_MIN = 0.1  # ml : volume minimum par défaut de la page


def vol_ok(lesion, vmin):
    """Règle du volume minimum, la même que `volOk` de web/commun.js : un foyer net de l'expert sarcome reste affiché sous 0,1 ml ;
    un volume minimum relevé par le lecteur vaut pour tous."""
    return lesion["mtv_ml"] >= vmin or vmin <= VOL_MIN and bool(lesion.get("pertinence_net"))


def annotate(lesion, ctx=None):
    """Ajoute à lesion les champs pertinence (score, 0 à 100 : clé de tri), pertinence_classe, pertinence_proposition, pertinence_detail,
    pertinence_net (foyer net de l'expert sarcome abdominal) ; renvoie lesion."""
    r = score(lesion, ctx)
    lesion.update(pertinence=r["score"], pertinence_classe=r["classe"],
                  pertinence_proposition=r["proposition"], pertinence_detail=r["criteres"],
                  pertinence_net=any(c["nom"] == "foyer abdominal net" for c in r["criteres"]))
    return lesion
