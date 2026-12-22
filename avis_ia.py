"""Second avis par IA sur les nouvelles fixations du suivi ou sur des points du tableau des fixations (API Claude, Messages) :
DÉSACTIVÉ par défaut (réglage « ia » de `store.config()`), et seul code de l'appli qui envoie quelque chose hors de l'appareil.
Importé à l'usage seulement (jamais par `import viewer`) ; bibliothèque standard seule.

- Où : HOTE, fixe dans le code, en https ; aucune adresse ne vient de l'utilisateur, une redirection est refusée (la clé suivrait).
- Quand : au clic sur « Second avis IA », après l'aperçu (`apercu`) que le lecteur confirme ; un seul appel (`avis`), DELAI
  secondes, aucune relance. Rien au démarrage ni à l'ouverture d'une séance.
- Quoi (`fixation`, liste blanche champ par champ, jamais une liste noire) : nombres arrondis, booléens, libellés de l'appli
  (`store._vocab`), indice local remélangé à chaque aperçu, et deux vignettes sans texte ni croix (TEP seul, CT seul). Jamais :
  identité, pseudonyme, date, chemin, nom ou note de lésion, position, numéro L<n>, machine, poids, activité.
- Retour (`valider`) : seuls des mots de listes fermées sont gardés ; toute sortie invalide, hors liste ou manquante devient
  « indetermine ». Aucun texte écrit par le modèle n'atteint la page.
Ni une décision ni un avis médical : la classe, le tri, les totaux, `methods.avis` et le PDF n'en dépendent pas.
Format de l'API (documentation Anthropic) : en-têtes x-api-key et anthropic-version, images en base64, sortie structurée
`output_config.format` (json_schema ; le choix d'outil forcé est refusé par MODELE). Les données envoyées sont conservées par
Anthropic selon les conditions du compte de la clé (MODELE exige une conservation de 30 jours)."""
import base64
import http.client
import json
import math
import numbers
import random
import re
import secrets
import threading
import time
import urllib.error
import urllib.request

import followup
import relevance
import store
from render import thumb_png
from thumbs import thumb_crop
from tracking import NEW_MAX

HOTE = "api.anthropic.com"
URL = f"https://{HOTE}/v1/messages"
VERSION_API = "2026-10-21"
MODELE = "claude-opus-5-6"
DELAI = 30  # secondes : sans réponse d'ici là, erreur ; jamais de second essai
MAX_FIX = 8  # fixations par envoi (16 vignettes au plus) : les plus pertinentes du suivi, ou les premières demandées du tableau ; dit dans la page (donnees.js, IA_MAX de images.js)
VMAX = 10.0  # fenêtre SUV fixe des vignettes TEP, la même pour tous, dite dans la consigne
PROPOSITIONS = relevance.AVIS_IA
CONFIANCES = ("faible", "moyenne", "forte")
SENS = ("pour", "contre")
# noms des critères de `relevance.score` : seuls libellés de critères envoyés, et seuls acceptés en retour
CRITERES = ("mesurabilité PERCIST", "petite lésion", "ganglion candidat au CT (≤ 10 mm)", *relevance.MOTIFS)
EFFETS = ("", relevance.A_VERIFIER, relevance.FOND)
CONSIGNE = (
    "Tu donnes un second avis sur des fixations d'un examen TEP/CT au FDG, repérées par un logiciel de suivi. Un lecteur humain "
    "lira ton avis à côté de celui du logiciel et décidera seul : un désaccord motivé lui est utile, une réponse au hasard non.\n"
    "Pour chaque fixation (indice i) tu reçois : sul_peak, sul_max et suv_mean (g/ml), volume_ml, hu (densité CT au pic, "
    "arrondie à la dizaine), rapport_foie et rapport_sang (SULmax divisé par la moyenne du foie et du sang aortique), excretion "
    "(excrétion urinaire possible) et ganglion (ganglion candidat au CT), l'organe, les organes au contact, les drapeaux et la "
    "zone exclue posés par le logiciel, puis sa classe, sa proposition et les critères qui les fondent (effet « fond » ou « à "
    "vérifier »). null veut dire « non mesuré ». Suivent une coupe axiale TEP seule (palette « hot », de 0 à 10 SUV) et la même "
    "coupe au CT seul (fenêtre de −160 à 240 HU), de 8 cm de côté, centrées sur le pic.\n"
    "Pour chaque indice, donne : proposition (« suivre » : à suivre comme lésion ; « ecarter » : physiologique, excrétion "
    "urinaire, graisse brune, artefact ou fond ; « revoir » : à regarder de près par le lecteur ; « indetermine » : tu ne peux "
    "pas te prononcer), confiance, et raisons : les critères de la liste qui pèsent pour ou contre le suivi. Juge d'après les "
    "chiffres et les images plutôt que d'après la proposition du logiciel, et réponds « indetermine » plutôt que de deviner.")
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["avis"], "properties": {"avis": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["i", "proposition", "confiance", "raisons"], "properties": {
        "i": {"type": "integer"}, "proposition": {"type": "string", "enum": list(PROPOSITIONS)},
        "confiance": {"type": "string", "enum": list(CONFIANCES)},
        "raisons": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["critere", "sens"], "properties": {
            "critere": {"type": "string", "enum": list(CRITERES)}, "sens": {"type": "string", "enum": list(SENS)}}}}}}}}}
# fin de réponse sans avis exploitable -> phrase de l'appli (jamais le texte de l'API ni du modèle)
NOTES = {"refusal": "le modèle a refusé de répondre", "max_tokens": "réponse tronquée", "schema_enforcement_failed": "réponse hors format"}
HTTP = {400: "demande refusée par l'API (format, ou compte sans la conservation de données qu'exige ce modèle)",
        401: "clé refusée par l'API : enregistrez-en une valide dans Réglages › Données enregistrées", 403: "clé sans droit sur ce modèle",
        404: "modèle inconnu de ce compte", 413: "envoi trop volumineux", 429: "quota ou débit du compte dépassé : réessayez plus tard"}
TARD = f"Second avis IA : pas de réponse en {DELAI} s. Rien n'est relancé : réessayez plus tard."


class Erreur(Exception):
    """Refus ou échec à dire au lecteur : `str(e)` est une phrase de l'appli, sans clé, chemin ni texte venu du réseau."""
    def __init__(self, message, code=409):
        super().__init__(message)
        self.code = code


def _actif():
    if store.config().get("ia") is not True:
        raise Erreur("Second avis par IA désactivé : cochez-le dans Réglages › Données enregistrées, puis réessayez.")


def _nombre(v, nd=1):
    ok = isinstance(v, numbers.Real) and not isinstance(v, bool) and math.isfinite(v)
    return round(float(v), nd) if ok else None


def fixation(lesion, ctx, classe, proposition, criteres):
    """Ce qui part pour une fixation, champ par champ : nombres arrondis, booléens, libellés connus de l'appli. Tout autre
    champ de `lesion` ou de `ctx` est ignoré, et un texte qui n'est pas un libellé de l'appli devient None."""
    v = store._vocab()
    mot = lambda x, k: x if isinstance(x, str) and x in v[k] else None
    mots = lambda xs, k: sorted(x for x in xs if isinstance(x, str) and x in v[k]) if isinstance(xs, (list, tuple)) else []
    moyenne = lambda k: _nombre((ctx.get(k) or {}).get("mean"), 3) if isinstance(ctx.get(k), dict) else None
    sm, hu = _nombre(lesion.get("sul_max", lesion.get("suv_max")), 3), _nombre(ctx.get("hu"))  # sm : comme relevance.score
    rapport = lambda r: None if sm is None or not r or r <= 0 else round(sm / r, 1)
    return {"sul_peak": _nombre(lesion.get("sul_peak")), "sul_max": _nombre(lesion.get("sul_max")), "suv_mean": _nombre(lesion.get("suv_mean")),
            "volume_ml": _nombre(lesion.get("mtv_ml", lesion.get("vol_ml"))), "hu": None if hu is None else int(round(hu, -1)),
            "rapport_foie": rapport(moyenne("foie")), "rapport_sang": rapport(moyenne("sang")),
            "excretion": ctx.get("excretion") is True, "ganglion": ctx.get("ganglion") is True,
            "organe": mot(lesion.get("organe"), "organe"), "contact": mots(lesion.get("contact"), "contact"),
            "drapeaux": mots(lesion.get("flags"), "flags"), "zone_exclue": mot(lesion.get("exclu"), "exclu"),
            "classe": relevance.CLASSES.get(classe) if isinstance(classe, str) else None,
            "proposition": proposition if isinstance(proposition, str) and proposition in relevance.PROPOSITIONS else None,
            "criteres": [{"nom": c["nom"], "effet": c["effet"]} for c in criteres if c.get("nom") in CRITERES and c.get("effet") in EFFETS]}


def corps(charge, vignettes):
    """Corps de la demande : la charge chiffrée en JSON, puis par fixation ses vignettes (base64) ; sortie structurée SCHEMA."""
    image = lambda b: {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b}}
    contenu = [{"type": "text", "text": json.dumps(charge, ensure_ascii=False, sort_keys=True)}]
    for g in vignettes:
        contenu += [{"type": "text", "text": f"Fixation {g['i']} : TEP" + (" puis CT" if g["ct"] else " (pas de CT)")}, image(g["tep"])]
        contenu += [image(g["ct"])] if g["ct"] else []
    # effort « low » : une classification courte, à rendre dans le délai (la réflexion ne se coupe pas sur ce modèle)
    return {"model": MODELE, "max_tokens": 16000, "system": CONSIGNE, "messages": [{"role": "user", "content": contenu}],
            "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}}}


def valider(sortie, indices):
    """{indice: {proposition, confiance, raisons: [{critere, sens}]}} pour chaque indice envoyé. Un avis absent, en double, hors
    liste ou mal formé (un seul champ suffit) devient « indetermine » ; un indice inconnu est ignoré."""
    out = {i: {"proposition": "indetermine", "confiance": "faible", "raisons": []} for i in indices}
    vus = set()
    liste = sortie.get("avis") if isinstance(sortie, dict) else None
    for a in liste if isinstance(liste, list) else []:
        i = a.get("i") if isinstance(a, dict) else None
        if type(i) is not int or i not in out:
            continue
        r = a.get("raisons")
        ok = (i not in vus and a.get("proposition") in PROPOSITIONS and a.get("confiance") in CONFIANCES and isinstance(r, list)
              and len(r) <= len(CRITERES) and all(isinstance(x, dict) and x.get("critere") in CRITERES and x.get("sens") in SENS for x in r))
        out[i] = {"proposition": a["proposition"], "confiance": a["confiance"],
                  "raisons": [{"critere": x["critere"], "sens": x["sens"]} for x in r]} if ok else {"proposition": "indetermine", "confiance": "faible", "raisons": []}
        vus.add(i)
    return out


class _SansRedirection(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None  # jamais suivie : la clé partirait vers un autre hôte


urlopen = urllib.request.build_opener(_SansRedirection).open  # remplacé dans les tests : aucun réseau


def _envoi(octets, cle):
    """Un appel, DELAI secondes ; la réponse JSON de l'API, ou Erreur (phrase fixe : jamais le texte reçu, qui peut citer la demande)."""
    req = urllib.request.Request(URL, data=octets, method="POST",
                                 headers={"Content-Type": "application/json", "x-api-key": cle, "anthropic-version": VERSION_API})
    try:
        with urlopen(req, timeout=DELAI) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        quoi = HTTP.get(e.code, "service indisponible : réessayez plus tard" if e.code >= 500 else "demande refusée par l'API")
        raise Erreur(f"Second avis IA impossible (code {e.code}) : {quoi}.", 502) from None
    except (OSError, http.client.HTTPException) as e:  # URLError comprise ; réponse coupée ou ligne d'état illisible
        if any(isinstance(x, TimeoutError) for x in (e, getattr(e, "reason", None))):
            raise Erreur(TARD, 504) from None
        raise Erreur(f"Second avis IA impossible : {HOTE} est injoignable. Vérifiez la connexion Internet, puis réessayez.", 502) from None
    except ValueError:
        raise Erreur("Second avis IA impossible : réponse illisible de l'API. Réessayez plus tard.", 502) from None


def _attendre(fn, annule):
    """Résultat de fn(), lancée dans un fil à part ; None dès que annule() est vrai (la réponse en route est alors ignorée :
    l'envoi, lui, a pu avoir lieu). DELAI est aussi une limite totale, pas seulement entre deux octets reçus."""
    out, fin = {}, time.monotonic() + DELAI + 2

    def run():
        try:
            out["r"] = fn()
        except Erreur as e:
            out["e"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    while t.is_alive():
        if annule():
            return None
        if time.monotonic() > fin:
            raise Erreur(TARD, 504)
        t.join(0.1)
    if "e" in out:
        raise out["e"]
    return out["r"]


def apercu(state, vol, pics=None):
    """Ce qui partirait pour des fixations de la séance affichée, sans rien envoyer : {hote, modele, fixations, images, octets,
    listees, plafond, consigne, charge, vignettes, jeton, cle_presente}. pics None : les nouvelles fixations listées par le suivi
    appliqué, les plus pertinentes d'abord. Sinon le tableau des fixations (dernier /lesions) : `pics` = « z.y.x,z.y.x » demandés
    par la page, dans son ordre ; ce sont de simples identifiants, cherchés dans `state.les_last` (inconnu, mal formé, en double
    ou déjà suivi : ignoré). Les caractéristiques viennent toujours de l'état du serveur, jamais de la page. Gardé dans
    `state.ia` : `avis` enverra ces octets-là."""
    _actif()
    f, tab = state.follow, None
    if pics is None:
        lot = f["new"][:NEW_MAX] if f and f["vol"] is vol[0] and f.get("new") else []
        if not lot:
            raise Erreur("Aucune nouvelle fixation listée sur cette séance : appliquez le suivi, puis réessayez.")
        juge = followup._juge(state, vol)
        # shortcut: une fixation décidée depuis le dernier suivi reste dans le lot ; réappliquer le suivi avant l'aperçu pour l'en retirer
        vus = [(n["peak"], v) for n, v in ((n, juge(n["peak"])) for n in lot[:MAX_FIX]) if v]
    else:
        last, tab = state.les_last, state.ia_tab
        par = {tuple(l["peak"]): l for l in last[2]} if last and tab and last[0] is vol[0] is tab["vol"] and tab["thr"] == last[1] else {}
        suivis = followup._suivis_tableau(state, vol, last[2]) if par else ()
        demandes = (tuple(map(int, s.split("."))) for s in pics.split(",") if re.fullmatch(r"\d{1,6}\.\d{1,6}\.\d{1,6}", s))
        lot = [p for p in dict.fromkeys(demandes) if p in par and p not in suivis]
        if not lot:
            raise Erreur("Aucun point du tableau à envoyer (déjà suivi, ou tableau changé) : relancez la détection dans l'onglet Fixations, puis réessayez.")
        ctx = followup._ctx(state, vol)[0]

        def vu(l):  # la ligne du tableau, avec le même contexte que sa classe affichée
            e = relevance.entree(l, ctx(l))
            s = relevance.score(**e)
            return {"entree": e, "classe": s["classe"], "proposition": s["proposition"]}
        vus = [(list(p), vu(par[p])) for p in lot[:MAX_FIX]]
    random.shuffle(vus)  # l'indice envoyé ne dit ni le rang ni la position de la fixation
    fixations, vignettes, ou, internes = [], [], {}, {}
    for i, (pic, v) in enumerate(vus, 1):
        e = v["entree"]
        fixations.append({"i": i, **fixation(e["lesion"], e["ctx"], v["classe"], v["proposition"], relevance.score(**e)["criteres"])})
        crop = thumb_crop(vol[0], vol[2], vol[1], pic, None)
        png = lambda seul: base64.b64encode(thumb_png(crop, "axial", VMAX, "hot", seul=seul)).decode("ascii")
        vignettes.append({"i": i, "tep": png("pet"), "ct": png("ct") if vol[2] is not None else None})
        ou[i], internes[i] = list(pic), v["proposition"]
    charge = {"fixations": fixations}
    octets = json.dumps(corps(charge, vignettes), ensure_ascii=False).encode("utf-8")
    resume = {"hote": HOTE, "modele": MODELE, "fixations": len(fixations), "images": sum(1 + bool(g["ct"]) for g in vignettes), "octets": len(octets)}
    # new, tab : la liste jugée (nouvelles fixations du suivi, ou avis du tableau) ; remplacée depuis, l'aperçu est périmé
    state.ia = {"jeton": secrets.token_hex(8), "vol": vol[0], "new": None if tab else f["new"], "tab": tab, "octets": octets, "pics": ou, "internes": internes,
                "journal": {"le": time.strftime("%d/%m/%Y"), **resume, "charge": charge}}
    return {**resume, "listees": len(lot), "plafond": MAX_FIX, "consigne": CONSIGNE, "charge": charge, "vignettes": vignettes,
            "jeton": state.ia["jeton"], "cle_presente": bool(store.ia_key())}


def avis(state, vol, jeton, annule=lambda: False):
    """Envoie l'aperçu `jeton` (une seule fois, tel qu'il a été montré) et rend {avis: [{peak, proposition, confiance, raisons,
    desaccord}], modele, note} ; {cancelled: True} si annulé. L'avis est rangé avec le suivi de la séance (`f["ia"]`), ou avec
    le tableau des fixations (`state.ia_tab`) s'il a été demandé de là, pour être réaffiché et noté dans le journal des
    décisions ; il ne change ni classe, ni ordre, ni total."""
    _actif()
    cle = store.ia_key()
    if not cle:
        raise Erreur("Clé de l'API absente : enregistrez-la dans Réglages › Données enregistrées (ou variable PETSCAN_IA_KEY), puis réessayez.")
    a, f, state.ia = getattr(state, "ia", None), state.follow, None  # un aperçu ne sert qu'à un envoi
    tab = a and a["tab"]
    frais = a and (state.ia_tab is tab if tab else f and f.get("new") is a["new"])
    if not (frais and isinstance(jeton, str) and jeton == a["jeton"] and vol is not None and a["vol"] is vol[0]):
        raise Erreur("Aperçu périmé (séance, seuil ou suivi changés) : rouvrez « Second avis IA », puis confirmez l'envoi.")
    store.ia_log(a["journal"])  # avant l'appel : ce qui part est au journal même si la réponse n'arrive jamais
    rep = _attendre(lambda: _envoi(a["octets"], cle), annule)
    if rep is None:
        return {"cancelled": True}
    fin, sortie = (rep.get("stop_reason") if isinstance(rep, dict) else None), None
    if fin == "end_turn":
        textes = [b.get("text") for b in rep.get("content") or [] if isinstance(b, dict) and b.get("type") == "text"]
        try:
            sortie = json.loads(textes[-1])
        except (IndexError, TypeError, ValueError):
            pass
    out, garde = [], tab["avis"] if tab else f.setdefault("ia", {})
    for i, x in valider(sortie, a["pics"]).items():
        x["desaccord"] = {x["proposition"], a["internes"][i]} == {"suivre", "ecarter"}  # opposés ; « revoir » n'oppose rien
        garde[tuple(a["pics"][i])] = x
        out.append({"peak": a["pics"][i], **x})
    for n in () if tab else f["new"]:
        if tuple(n["peak"]) in garde:
            n["ia"] = garde[tuple(n["peak"])]
    return {"avis": out, "modele": MODELE, "note": "" if sortie is not None else NOTES.get(fin, "réponse illisible")}
