"""Registre des méthodes d'analyse d'évolution, enfichables par type de cancer.
Une méthode = un module `method_*.py` qui définit METHOD (dict des champs de `Method`) ; l'ajouter = créer le module et
l'importer ci-dessous (import explicite : PyInstaller et la copie Android ne voient que les imports statiques).
viewer.py et index.html ne connaissent aucune méthode : ils lisent `catalog()`, valident par `choose()` et appellent `avis()`."""
from dataclasses import dataclass

import relevance
from store import date_key

CANCERS = {"dsrct": "Sarcome desmoplastique à petites cellules rondes", "general": "Autre / général"}
MENTION = "Aide à la lecture calculée sur les lésions suivies : ce n'est pas un avis médical. Recherche uniquement."
RESERVE = "Analyse automatique non validée cliniquement : à confirmer par l'oncologue / le médecin nucléaire."


@dataclass(frozen=True)
class Method:
    id: str
    nom: str
    donnees: tuple             # données requises : ("TEP",), ("TEP", "CT")
    cancers: tuple             # identifiants de CANCERS concernés
    compare: object = None     # compare(reference, mesures_par_date, contexte) -> {statut, details, avertissements} ; None = « bientôt »
    defaut: tuple = ()         # types de cancer dont c'est la méthode par défaut
    note: str = ""


REGISTRY = {}


def register(m):
    REGISTRY[m.id] = m
    return m


import method_percist  # noqa: E402  (METHOD = dict des champs de Method : pas d'import circulaire)
from method_percist import _why  # noqa: E402
import method_recist  # noqa: E402

for _mod in (method_percist, method_recist):
    register(Method(**_mod.METHOD))


def default(cancer):
    """Méthode par défaut du type de cancer : celle qui s'y déclare par défaut, sinon la première disponible qui s'y applique."""
    ok = [m for m in REGISTRY.values() if cancer in m.cancers and m.compare]
    return next((m.id for m in ok if cancer in m.defaut), ok[0].id if ok else None)


def catalog():
    return {"cancers": [{"id": k, "nom": v, "defaut": default(k)} for k, v in CANCERS.items()],
            "methodes": [{"id": m.id, "nom": m.nom, "donnees": list(m.donnees), "cancers": list(m.cancers),
                          "disponible": m.compare is not None, "note": m.note} for m in REGISTRY.values()],
            "mention": MENTION}


def choose(cancer, methode):
    """Choix validé {cancer, methode} (ValueError si inconnu, non disponible ou hors du type de cancer)."""
    m = REGISTRY.get(methode)
    if cancer not in CANCERS or m is None or m.compare is None or cancer not in m.cancers:
        raise ValueError("méthode ou type de cancer invalide")
    return {"cancer": cancer, "methode": methode}


def heterogeneite(ref, dates):
    """Réponse hétérogène, commune aux méthodes : à chaque date, chaque lésion de référence retenue (hors excrétion/contact,
    comme PERCIST) classée en baisse / stable / hausse d'après son SULpeak (SULmax sous 1 ml) vs référence, mêmes seuils que
    PERCIST (≥ 30 % et ≥ 0,8). « Mixte » : au moins une en baisse et une en hausse. {date: {...}}"""
    r0 = ref["date"]
    base = (dates.get(r0) or {}).get("values", {})
    out = {}
    for d, e in dates.items():
        if date_key(d) <= date_key(r0):
            continue
        cat = {"baisse": [], "stable": [], "hausse": [], "non_evaluable": []}
        for l in ref["lesions"]:
            if l.get("status") != "valide" or date_key(l.get("since", r0)) > date_key(r0):
                continue
            vb, vc = base.get(l["id"]), e["values"].get(l["id"])
            if _why(vb) or _why(vc):
                continue
            if not vb or not vc:
                cat["non_evaluable"].append(l["name"])
                continue
            k = "sul_peak" if min(vb["vol_ml"] or 1.0, vc["vol_ml"] or 1.0) >= 1.0 else "sul_max"
            dabs = vc[k] - vb[k]
            pct = dabs / vb[k] * 100 if vb[k] > 0 else 0.0
            cat["hausse" if pct >= 30 and dabs >= 0.8 else "baisse" if pct <= -30 and dabs <= -0.8 else "stable"].append(l["name"])
        out[d] = {**cat, "comptes": {k: len(v) for k, v in cat.items()}, "mixte": bool(cat["baisse"] and cat["hausse"])}
    return out


def _grille(a, b, d):
    """Avertissement de taille de voxel de la date d (b) face à la référence (a) ; rien si elles diffèrent de 5 % au plus."""
    fmt = lambda sp: " × ".join(f"{s:.2f}".replace(".", ",") for s in sp)
    if not b:
        return [f"{d} : taille de voxel non enregistrée"]  # date ancienne
    if not a:
        return [f"{d} : taille de voxel de la référence non enregistrée"]
    if any(abs(y - x) > 0.05 * x for x, y in zip(a, b)):
        return [f"{d} : grille différente ({fmt(a)} → {fmt(b)} mm) : SUVmax et volume dépendent de la taille du voxel"]
    return []


def pertinence(ref, dates, last):
    """Classe de pertinence (`relevance.score`) des lésions qui motivent l'avis de la dernière date `last` : cible, nouvelles,
    croissance (RECIST : cibles), mesurées à leur dernière date ; {comptes, lesions: [{nom, classe}], libelle} ou None."""
    noms = set(last.get("nouvelles", []) + last.get("croissance", []) + last.get("cibles", [])
               + ([last["cible"][0]] if "cible" in last else []))
    r0, out = ref["date"], []
    for l in ref["lesions"]:
        if l["name"] not in noms:
            continue
        seen = [e for e in dates.values() if (e.get("values") or {}).get(l["id"])]
        if not seen:
            continue
        e = seen[-1]
        s = relevance.score(e["values"][l["id"]], {"foie": e.get("liver") or (dates.get(r0) or {}).get("liver")})
        out.append({"nom": l["name"], "classe": relevance.CLASSES[s["classe"]]})
    if not out:
        return None
    comptes = {c: sum(x["classe"] == c for x in out) for c in relevance.CLASSES.values()}
    return {"comptes": comptes, "lesions": out, "libelle": relevance.LIBELLE}


def sequence(meth, ref, dates):
    """Avis de séance à séance : chaque date comparée à la PRÉCÉDENTE (la précédente sert de référence), dans l'ordre
    chronologique, depuis la référence ; [{de, a, statut, libelle, texte, ...}]. Les lésions déjà présentes à la date précédente (retenues
    depuis la référence ou ajoutées avant elle) sont comparées, celles ajoutées plus tard comptent comme nouvelles.
    Le dernier élément est l'avis de la dernière séance, donné à titre d'information (l'avis officiel reste vs la référence)."""
    ds = list(dates)
    out = []
    for prev, cur in zip(ds, ds[1:]):
        if date_key(prev) < date_key(ref["date"]):  # comme l'avis officiel : rien avant la référence
            continue
        les = [{**l, "since": prev} if date_key(l.get("since", ref["date"])) <= date_key(prev) else l for l in ref["lesions"]]
        r = meth.compare({**ref, "date": prev, "lesions": les}, {prev: dates[prev], cur: dates[cur]}, {"sequence": prev != ref["date"]})
        x = (r.get("details") or [{}])[-1]
        out.append({"de": prev, "a": cur, "statut": r.get("statut"), "libelle": r.get("libelle"), "texte": x.get("texte", ""),
                    "variation_pct": x.get("variation_pct"), "nouvelles": x.get("nouvelles", []), "avertissements": r.get("avertissements", [])})
    return out


def couverture(lesions, r):
    """Pertinence de l'avis selon la méthode : lésions prises en compte / lésions suivies au total. RECIST ne compte que ses cibles
    (`cibles` : noms) ; PERCIST, les lésions comparées à la dernière date (`prises` du détail) ; à défaut, les lésions validées.
    {prises, total, pct, niveau} ; None sans lésion. Heuristique, pas une probabilité."""
    total = len(lesions)
    if not total:
        return None
    last = (r.get("details") or [{}])[-1]
    prises = len(r["cibles"]) if "cibles" in r else last.get("prises", sum(l.get("status") == "valide" for l in lesions))
    pct = round(100 * prises / total)
    return {"prises": prises, "total": total, "pct": pct, "niveau": "haute" if pct >= 75 else "moyenne" if pct >= 40 else "faible"}


def marquer_absentes(lesions, dates):
    """Copie de `dates` où les mesures des lésions déclarées absentes par le lecteur portent « absente » : valeurs de fond
    gardées, drapeaux et contacts retirés (ils excluraient la lésion de toutes les dates)."""
    out = dict(dates)
    for l in lesions:
        for d in l.get("absent", []):
            v = ((out.get(d) or {}).get("values") or {}).get(l["id"])
            if v:
                out[d] = {**out[d], "values": {**out[d]["values"], l["id"]: {**v, "absente": True, "flags": [], "contact": []}}}
    return out


def avis(m, dates, contexte=None):
    """Avis de statut de la carte `m` (store) ; dates : {date: mesures} dans l'ordre chronologique, référence comprise.
    Sans choix mémorisé : type « Autre / général » et sa méthode par défaut."""
    ch = m.get("analyse") or {"cancer": "general", "methode": default("general")}
    meth = REGISTRY.get(ch["methode"])
    if meth is None or meth.compare is None:
        return {"error": f"Méthode indisponible : {ch['methode']}"}
    ref = {"date": m["ref_date"], "lesions": m["lesions"], "unit": m.get("unit"), "spacing": m.get("spacing")}
    dates = marquer_absentes(m["lesions"], dates)
    r = meth.compare(ref, dates, contexte or {})
    het = heterogeneite(ref, dates)
    for x in r.get("details", []):
        if x["date"] in het:
            x["heterogeneite"] = het[x["date"]]
    sp0 = ref["spacing"] or (dates.get(ref["date"]) or {}).get("spacing")
    for d, e in dates.items():  # avertissements seulement : aucun statut n'en dépend ; séance affichée sans espacement ignorée
        if d != ref["date"] and (e.get("spacing") or not e.get("provisoire")):
            r["avertissements"] = [*r.get("avertissements", []), *_grille(sp0, e.get("spacing"), d)]
    last = {**(r.get("details") or [{}])[-1], "cibles": r.get("cibles", [])}
    seq = sequence(meth, ref, dates)
    return {**r, "sequence": seq, "derniere": seq[-1] if seq else None, "choix": ch, "methode": meth.nom, "mention": MENTION, "reserve": RESERVE, "pertinence": pertinence(ref, dates, last),
            "couverture": couverture(m["lesions"], r)}
