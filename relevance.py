"""Pertinence d'une fixation : une CLASSE et ses raisons, d'après des critères publiés ; aucune note ni poids réglés à la main.
Aide à l'ordre de lecture seulement : ni une probabilité, ni un avis médical, et aucune fixation n'est masquée par défaut.

- Mesurabilité : SULpeak >= 1,5 x SUL moyen du foie + 2 écarts-types (repli : 2 x sang aortique + 2 écarts-types). PERCIST 1.0
  (Wahl et al., J Nucl Med 2009) : critère de mesurabilité, pas de malignité.
- Intensité : repères médiastin (sang) / foie de l'échelle de Deauville (classification de Lugano 2014), validés pour le
  lymphome seulement.
- Petite lésion : intensité sous-estimée sous environ 3 fois la résolution (effet de volume partiel, Soret et al., J Nucl Med
  2007) ; signalée, jamais pénalisée.
- Confusions : organe à fixation physiologique, excrétion urinaire, graisse brune (-190 à -10 HU, BARCIST 1.0), air.
"""
import re

from organs import ORGANS, PHYSIO
from petscan import BELOW, EXCL_EDGE, EXCL_HEAD, EXCL_ZONES, WINDOW

VERSION = 1  # à incrémenter quand une règle change la classe ou la proposition
LIBELLE = "classe de pertinence (critères publiés ; ni une probabilité ni un avis médical)"
CLASSES = {"haute": "à examiner", "moyenne": "ambiguë", "faible": "fond ou physiologique"}
RANG = {"haute": 2, "moyenne": 1, "faible": 0}  # ordre de tri
PROPOSITIONS = {"suivre": "suivre", "ecarter": "écarter", "revoir": "à revoir"}  # libellés ; la décision reste au lecteur
PHYSIO_NOMS = {ORGANS[k][0] for k in PHYSIO}
# résolution supposée de 6 mm : 3 x 6 = 18 mm de diamètre, soit environ 3 ml
PETITE_ML = 3.0
HU_GRAISSE, HU_AIR = (-190, -10), -500
# shortcut: seuils empiriques repris de l'ancien indice (réglés sur une seule séance) ; ils ne font que demander une vérification
SPIKE_SUV, SPIKE_Q = 15.0, 2.0
A_VERIFIER, FOND = "à vérifier", "fond"
# motifs mémorisés avec une décision : noms des critères de `score` qui peuvent porter un effet (vocabulaire fermé, exporté)
MOTIFS = ("intensité", "localisation", "excrétion possible", "zone exclue", "pic focal très intense", "volume", "densité CT au pic")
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


def score(lesion, ctx=None):
    """lesion : champs de `petscan.analyze` ou `petscan.measure_at` (+ organe, exclu). ctx, tout facultatif : foie et sang =
    {mean, sd} en SUL (`liver_reference`, `blood_pool_reference`), hu = densité CT au pic, excretion, ganglion (booléens).
    Retourne {classe, rang, proposition, criteres: [{nom, valeur, effet}]} ; effet : « » (information), « à vérifier » ou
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
    if ctx.get("excretion") or "excrétion possible" in flags:
        add("excrétion possible", "oui", A_VERIFIER)
    zone = next((z for z in (lesion.get("exclu"), *flags) if z in (EXCL_EDGE, EXCL_HEAD)), None)  # lésion suivie : dans flags
    if zone:
        add("zone exclue", zone, A_VERIFIER)
    mean, mx = lesion.get("suv_mean"), lesion.get("suv_max")
    if mean and mx and mx >= SPIKE_SUV and mx / mean >= SPIKE_Q:
        add("pic focal très intense", "urine ou artefact ?", A_VERIFIER)
    for f in (WINDOW, BELOW):
        if f in flags:
            add("volume", f, A_VERIFIER if f == WINDOW else "")

    hu = ctx.get("hu")
    if hu is not None and hu < HU_AIR:
        add("densité CT au pic", f"{hu:.0f} HU : air (recalage ou artefact ?)", A_VERIFIER)
    elif hu is not None and HU_GRAISSE[0] <= hu <= HU_GRAISSE[1]:
        add("densité CT au pic", f"{hu:.0f} HU : graisse (graisse brune ?)", A_VERIFIER)
    if ctx.get("ganglion"):
        add("ganglion candidat au CT (≤ 10 mm)", "oui")

    effets = {c["effet"] for c in cr}
    classe = "faible" if FOND in effets else "haute" if mesurable and A_VERIFIER not in effets else "moyenne"
    exclue = any(z in EXCL_ZONES for z in (lesion.get("exclu"), *flags))  # hors calcul PERCIST : ne jamais proposer de suivre
    proposition = "revoir" if mesurable is None or exclue else {"haute": "suivre", "faible": "ecarter"}.get(classe, "revoir")
    return {"classe": classe, "rang": RANG[classe], "proposition": proposition, "criteres": cr}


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


def annotate(lesion, ctx=None):
    """Ajoute à lesion les champs pertinence (rang de tri), pertinence_classe, pertinence_proposition, pertinence_detail ;
    renvoie lesion."""
    r = score(lesion, ctx)
    lesion.update(pertinence=r["rang"], pertinence_classe=r["classe"],
                  pertinence_proposition=r["proposition"], pertinence_detail=r["criteres"])
    return lesion
