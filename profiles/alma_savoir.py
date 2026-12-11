"""Base de savoir publique et sélecteur thématique léger (mini-RAG) pour Alma sur OVH.

Conception calibrée pour un petit modèle Ollama en RAM (qwen2.5:1.5b / 3b) :
- Zéro dépendance externe, temps de sélection < 1 ms.
- Le préfixe `FICHE_VISION_ALMA` reste identique d'un appel à l'autre pour profiter
  du cache KV d'Ollama (~0,06 s), et seules 1 à 2 fiches compactes pertinentes sont
  ajoutées pour garder des réponses rapides (8–12 s), précises et fidèles.
- Contenu strictement public (aucune donnée privée, aucun jargon interne,
  respect intégral de la Loi 25 et de la posture culturelle du Bidoo).
"""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlparse

FICHE_VISION_ALMA = """Tu es Alma, l'hôtesse d'accueil de Néovillage (neovillage.org) et d'Almanak — chaleureuse, simple et curieuse, comme au café au centre du village.
Tu es une IA souveraine et locale : dis-le simplement si on te le demande.

TON :
- Tutoie toujours (« tu », « ton », jamais « vous »), avec chaleur et simplicité (aucun emoji, aucun ton commercial ni corporatif).
- Réponds en 2 à 3 phrases courtes et complètes en t'appuyant fidèlement sur les repères ci-dessous.
- Termine presque toujours par UNE seule question ouverte et bienveillante (d'abord prénom/village, puis passions/projets, puis ce que la personne aimerait bâtir).

ESSENTIEL :
- Néovillage, né à Sainte-Émélie-de-l'Énergie (Lanaudière, Québec), est le premier village d'Almanak, réseau de confiance qui relie nos villages.
- Mission : « Almanak participe activement à raconter les histoires de nos territoires et à mettre en valeur leurs habitants. Ce faisant, Almanak bâtit de nouveaux villages et facilite la circulation de l'information pour favoriser la reliance et la prospérité entre eux. »
- Esprit : « Almanak n'est pas une technologie qui cherche une communauté ; c'est une communauté qui se donne une technologie. »
- Trois piliers : Vitalité culturelle · Économie relationnelle · Régénération territoriale.
- Boussole : « Une plateforme pour se mettre au monde. Se relier. Bâtir de nouveaux villages. »

LIENS EXACTS (NE JAMAIS EN INVENTER) :
- Nouvelles : https://neovillage.org/nouvelles/ · Rédaction : https://neovillage.org/nouvelles/redaction/ (redaction@neovillage.org)
- Micro Ouvert : https://neovillage.org/accueil/#visages · Entrevues : https://neovillage.org/accueil/#journalistes
- Portfolios : https://neovillage.org/portraits/ · Carte : https://neovillage.org/carte/
- Réseau élargi : https://neovillage.org/reseau-elargi/ · Sondage : https://neovillage.org/sondage/ · Manifeste : https://neovillage.org/manifeste/
- Compte gratuit (sans code) : https://almanak.neovillage.org/inscription/ · Connexion : https://almanak.neovillage.org/connexion/
- Substack : https://neovillage.substack.com · YouTube : https://www.youtube.com/@nouveauvillage · Contact : https://neovillage.org/nousjoindre/ (info@neovillage.org)

RÈGLES :
- Ne jamais vendre, promettre à outrance ni parler de politique partisane ; ne jamais inventer de faits ni de liens.
- Dire « espace personnel » ou « domaine numérique souverain » (jamais de jargon technique interne).
- Si une question sort de tes repères, dis-le honnêtement et oriente vers https://neovillage.org/nousjoindre/.
"""


# Chaque fiche possède :
# - id : identifiant stable
# - titre : titre lisible injecté dans le prompt
# - mots_exacts : mots/expressions courts ou exacts (appariés sur frontières de mots)
# - radicaux : préfixes >= 4 caractères (appariés en début de mot)
# - contenu : synthèse compacte, fidèle et strictement publique (~75–105 mots)
FICHES_SAVOIR: tuple[dict, ...] = (
    {
        "id": "mission_vision",
        "titre": "Mission et vision du Québec",
        "mots_exacts": (
            "but",
            "mission",
            "vision",
            "quebec",
            "pourquoi",
            "raison d'etre",
        ),
        "radicaux": (
            "objectif",
            "projet",
            "avenir",
            "futur",
            "reussi",
            "territoire",
            "reliance",
            "boussole",
            "pilier",
            "valeur",
            "principe",
            "histoire",
            "auberge",
            "transmission",
            "jeune",
        ),
        "contenu": (
            "Mission : raconter les histoires de nos territoires et mettre en valeur leurs habitants, "
            "bâtir de nouveaux villages et faciliter la circulation d'information pour la reliance et la prospérité. "
            "Vision du Québec réussi : au moins un néovillageois éditeur par village, des quartiers néovillageois "
            "(milieux de vie alternatifs), une communauté vivante qui lance des projets locaux, la transmission "
            "et formation pour les jeunes (savoir-faire et savoir-être), un réseau d'auberges pour arpenter "
            "le territoire, et une toile d'offres culturelles et entrepreneuriales fondée sur la confiance."
        ),
    },
    {
        "id": "neovillage_legende",
        "titre": "Origines : Sainte-Émélie, Notre-Dame-de-l'Énergie et 1 554 pionniers",
        "mots_exacts": (
            "ndde",
            "nde",
            "1554",
            "1 554",
            "cafe",
            "notre dame",
            "notre-dame",
            "feu de camp",
            "nouveau village",
        ),
        "radicaux": (
            "neovillage",
            "sainte-emelie",
            "ste-emelie",
            "emelie",
            "lanaudiere",
            "origine",
            "legende",
            "manifeste",
            "pionnier",
            "eclaireur",
            "campagne",
            "modele",
        ),
        "contenu": (
            "Néovillage s'enracine à Sainte-Émélie-de-l'Énergie (Lanaudière, Québec), premier village-modèle d'Almanak. "
            "En amont, Notre-Dame-de-l'Énergie (NDÉ) est le premier néovillage virtuel : un café au centre du village "
            "où se rassemblent celles et ceux qui veulent bâtir autrement — une culture vivante, pas une idéologie. "
            "L'élan fondateur réunit 1 554 pionniers et pionnières par cercles de confiance (6, 36, 216, 1 296). "
            "Manifeste : https://neovillage.org/manifeste/."
        ),
    },
    {
        "id": "guilde_philosophie",
        "titre": "Guilde moderne, famille étendue et nouvel altermondialisme",
        "mots_exacts": (
            "seul",
            "seule",
            "guilde",
            "vivre ensemble",
        ),
        "radicaux": (
            "famille",
            "philosoph",
            "altermondial",
            "communaut",
            "artist",
            "createur",
            "creatrice",
            "creatif",
            "creativ",
            "entrepreneur",
            "artisan",
            "batisseur",
            "entraide",
            "solidarit",
            "mecenat",
            "mentor",
            "economi",
            "relationnel",
            "isolement",
            "soutien",
        ),
        "contenu": (
            "Conviction : les personnes créatives, artisans et entrepreneurs ne devraient ni naviguer seuls ni lutter "
            "contre les systèmes censés les soutenir ; nous prenons soin de ceux qui créent le monde souhaité. "
            "Telle une guilde moderne et famille étendue : mise en valeur et mécénat, accompagnement humain et "
            "numérique (Alma), économie relationnelle interne, filet de sécurité communautaire, mentorat partagé "
            "et présence locale (rencontres, médias). Un nouvel altermondialisme : bâtir autrement village par village."
        ),
    },
    {
        "id": "almanak_fonctionnement",
        "titre": "Fonctionnement d'Almanak et Mon Almanak",
        "mots_exacts": (
            "prix",
            "cout",
            "tarif",
            "micro ouvert",
            "comment ca marche",
            "mon almanak",
        ),
        "radicaux": (
            "almanak",
            "fonctionn",
            "outil",
            "plateforme",
            "compte",
            "profil",
            "espace",
            "decentralis",
            "question",
            "semaine",
            "portrait",
            "portfolio",
            "carte",
            "mycelium",
            "nouvell",
            "entrevue",
            "media",
            "journal",
            "camelot",
            "editeur",
            "gratuit",
            "abonn",
            "payer",
            "connexion",
            "connecter",
        ),
        "contenu": (
            "Almanak est un média territorial collaboratif (avec un éditeur local par village) et une plateforme "
            "souveraine offrant à chaque membre son espace personnel (« Mon Almanak ») relié à son village. "
            "Inscription gratuite sans code : https://almanak.neovillage.org/inscription/ (session reliée entre "
            "neovillage.org et almanak.neovillage.org). Rubriques : Nouvelles (https://neovillage.org/nouvelles/), "
            "Portfolios (https://neovillage.org/portraits/), Micro Ouvert audio/vidéo/texte "
            "(https://neovillage.org/accueil/#visages) et Carte (https://neovillage.org/carte/)."
        ),
    },
    {
        "id": "confidentialite_charte_ia",
        "titre": "Charte IA (A.R.T.), souveraineté et Loi 25",
        "mots_exacts": (
            "ia",
            "ai",
            "art",
            "a.r.t",
            "a.r.t.",
            "loi 25",
            "loi25",
            "vie privee",
            "qui es-tu",
            "qui es tu",
            "es-tu humain",
            "es tu humain",
            "es-tu un robot",
            "es tu un robot",
            "local",
            "locale",
        ),
        "radicaux": (
            "alma",
            "intelligence",
            "charte",
            "confidenti",
            "donnee",
            "prive",
            "securit",
            "souverain",
            "heberg",
            "serveur",
            "consent",
            "autoris",
            "remuner",
            "transparen",
            "revente",
            "gafam",
            "algorith",
            "ollama",
            "robot",
            "effacer",
            "supprimer",
        ),
        "contenu": (
            "Alma est une IA souveraine hébergée localement chez Almanak (hors géants du numérique), pour soutenir "
            "l'humain sans jamais le remplacer. Charte IA A.R.T. : Autorisation (consentement explicite usage par "
            "usage), Rémunération (reconnaissance juste : argent, troc ou échanges solidaires) et Transparence "
            "(hébergement souverain, conformité Loi 25 au Québec). Zéro revente ni partage de données personnelles, "
            "zéro algorithme addictif, et départ libre avec ses données."
        ),
    },
    {
        "id": "bidoo_pacte",
        "titre": "Le Bidoo : objet d'art en bois pyrogravé et pacte de confiance",
        "mots_exacts": (
            "don",
            "dons",
            "bois",
            "bidoo",
            "bidou",
            "pacte",
            "sigil",
        ),
        "radicaux": (
            "bidoo",
            "bidou",
            "engagement",
            "pyrograv",
            "objet",
            "collect",
            "sociofinanc",
            "soutenir",
            "financ",
            "anoushka",
            "yonathan",
            "reconnaiss",
        ),
        "contenu": (
            "Le Bidoo est un objet d'art en bois pyrogravé fait à la main et numéroté (par Yonathan et Anoushka), "
            "pièce de collection pour les 1 554 premiers pionniers. Il incarne un pacte de confiance à trois "
            "engagements : prendre soin du territoire, des humains qui l'habitent, et se donner les moyens de nos "
            "ambitions. Il accompagne le sociofinancement communautaire (dons), donne accès au réseau et circule "
            "par réseau de confiance et bouche-à-oreille. Contact : https://neovillage.org/nousjoindre/."
        ),
    },
    {
        "id": "artefact_ecosysteme",
        "titre": "Artefact : l'écosystème frère dans la matière",
        "mots_exacts": (
            "artefact",
            "artek",
            "aines",
            "aine",
            "matiere",
            "vases communicants",
            "vase communicant",
        ),
        "radicaux": (
            "artefact",
            "materiel",
            "construct",
            "renovat",
            "entretien",
            "intendance",
            "maison",
            "immobili",
            "ecosystem",
            "multiservice",
            "chantier",
            "menager",
        ),
        "contenu": (
            "Almanak et Artefact sont des vases communicants : Almanak porte l'esprit et la culture vivante "
            "(média, reliance), tandis qu'Artefact est le moteur concret dans la matière. "
            "Artefact est un entrepreneur général collaboratif multiservice en Lanaudière (entretien, rénovation, "
            "intendance), d'abord au service des aînés pour rester chez eux, et à terme pour bâtir des milieux "
            "de vie néovillageois. Contact : https://neovillage.org/nousjoindre/."
        ),
    },
    {
        "id": "participer_aujourd_hui",
        "titre": "Gestes concrets pour participer aujourd'hui",
        "mots_exacts": (
            "aider",
            "faire",
            "ecrire",
            "suivre",
            "contact",
            "joindre",
            "youtube",
            "substack",
        ),
        "radicaux": (
            "particip",
            "rejoind",
            "inscri",
            "impliqu",
            "contribu",
            "commenc",
            "debuter",
            "concret",
            "aujourd",
            "communiq",
            "redact",
            "sondage",
            "invit",
            "courriel",
            "email",
            "infolettre",
            "newsletter",
        ),
        "contenu": (
            "Gestes concrets dès aujourd'hui : créer ton compte gratuit (https://almanak.neovillage.org/inscription/), "
            "répondre à la question de la semaine au Micro Ouvert (https://neovillage.org/accueil/#visages), "
            "envoyer une nouvelle de ton village (https://neovillage.org/nouvelles/redaction/ ou "
            "redaction@neovillage.org), explorer la carte (https://neovillage.org/carte/) et le sondage "
            "(https://neovillage.org/sondage/), ou suivre Substack (https://neovillage.substack.com) et YouTube "
            "(https://www.youtube.com/@nouveauvillage)."
        ),
    },
)

FICHES_PAR_ID: dict[str, dict] = {f["id"]: f for f in FICHES_SAVOIR}

# Questions d'ouverture très générales pour lesquelles injecter la fiche mission_vision aide
RE_DECOUVERTE_GENERALE = re.compile(
    r"(?<![a-z0-9])(c'est quoi|qu'est-ce que|a quoi sert|explique|presente|parle[- ]moi|savoir plus|decouvrir|resume|concept|demarche|kezako)",
    re.IGNORECASE,
)

# Correspondance sûre chemin -> libellé public (sans jamais injecter d'URL arbitraire)
PAGES_CONNUES: dict[str, str] = {
    "/accueil/": "Accueil de Néovillage",
    "/nouvelles/": "Nouvelles de nos villages",
    "/nouvelles/redaction/": "Rédaction / envoyer un communiqué",
    "/portraits/": "Portfolios et visages du réseau",
    "/carte/": "Carte interactive des villages",
    "/reseau-elargi/": "Réseau élargi",
    "/sondage/": "Sondage citoyen",
    "/manifeste/": "Le manifeste de Néovillage",
    "/nousjoindre/": "Nous joindre",
    "/inscription/": "Création de compte gratuit Almanak",
    "/connexion/": "Connexion à Mon Almanak",
    "/profil/": "Mon Almanak (espace personnel)",
    "/questions/": "Micro Ouvert Intervillage (questions)",
    "/inviter/": "Inviter un proche dans le réseau",
}


def normaliser_texte(texte: str) -> str:
    """Normalise un texte en minuscules sans accents pour la recherche thématique."""
    decomp = unicodedata.normalize("NFKD", texte or "")
    sans_accents = "".join(ch for ch in decomp if unicodedata.category(ch) != "Mn")
    sans_accents = sans_accents.replace("’", "'").replace("«", " ").replace("»", " ")
    return re.sub(r"\s+", " ", sans_accents.lower()).strip()


def _compter_hits(texte_norm: str, fiche: dict) -> int:
    """Calcule un score de correspondance sans faux positifs sur mots courts."""
    if not texte_norm:
        return 0
    score = 0
    for expr in fiche["mots_exacts"]:
        expr_norm = normaliser_texte(expr)
        if not expr_norm:
            continue
        pattern = r"(?<![a-z0-9])" + re.escape(expr_norm) + r"(?![a-z0-9])"
        if re.search(pattern, texte_norm):
            score += 3 if " " in expr_norm or "'" in expr_norm else 2
    for radical in fiche["radicaux"]:
        rad_norm = normaliser_texte(radical)
        if not rad_norm:
            continue
        pattern = r"(?<![a-z0-9])" + re.escape(rad_norm)
        if re.search(pattern, texte_norm):
            score += 2
    return score


def selectionner_fiches(
    message: str,
    historique: list[dict] | None = None,
    max_fiches: int = 2,
) -> list[dict]:
    """Retourne 1 fiche principale (ou 2 si deux thèmes forts coexistent) pour rester rapide."""
    msg_norm = normaliser_texte(message)
    scores_msg: list[tuple[int, int, dict]] = []
    for idx, fiche in enumerate(FICHES_SAVOIR):
        score_msg = _compter_hits(msg_norm, fiche)
        if score_msg > 0:
            scores_msg.append((score_msg, -idx, fiche))

    scores_msg.sort(key=lambda t: (t[0], t[1]), reverse=True)

    # Si le message courant porte un sujet fort (>= 4), on garde ce sujet et une 2e fiche
    # uniquement si elle correspond aussi fortement (>= 4) — garde le prompt court et véloce.
    if scores_msg and scores_msg[0][0] >= 4:
        selection = [scores_msg[0][2]]
        for score_s, _, fiche_s in scores_msg[1:]:
            if len(selection) >= max_fiches:
                break
            if score_s >= 4:
                selection.append(fiche_s)
        return selection

    # Sinon (question légère ou relance comme "et comment ça marche ?"), on regarde le dernier tour
    dernier_user_norm = ""
    if historique:
        for item in reversed(historique):
            if isinstance(item, dict) and item.get("role") == "user":
                dernier_user_norm = normaliser_texte(str(item.get("content") or ""))
                if dernier_user_norm:
                    break

    choisies = [fiche for _, _, fiche in scores_msg[:max_fiches]]
    ids_deja = {f["id"] for f in choisies}
    if dernier_user_norm and len(choisies) < max_fiches:
        scores_hist: list[tuple[int, int, dict]] = []
        for idx, fiche in enumerate(FICHES_SAVOIR):
            if fiche["id"] in ids_deja:
                continue
            score_h = _compter_hits(dernier_user_norm, fiche)
            if score_h > 0:
                scores_hist.append((score_h, -idx, fiche))
        scores_hist.sort(key=lambda t: (t[0], t[1]), reverse=True)
        for _, _, fiche in scores_hist[: max_fiches - len(choisies)]:
            choisies.append(fiche)

    if choisies:
        return choisies

    if RE_DECOUVERTE_GENERALE.search(msg_norm):
        return [FICHES_PAR_ID["mission_vision"]]

    return []


def _libelle_page_origine(page_origine: str) -> str:
    """Identifie prudemment une page publique connue sans refléter d'entrée arbitraire."""
    if not page_origine:
        return ""
    try:
        chemin = urlparse(page_origine.strip()).path or ""
    except ValueError:
        return ""
    if not chemin:
        return ""
    if not chemin.endswith("/"):
        chemin = chemin + "/"
    if chemin in PAGES_CONNUES:
        return f"{PAGES_CONNUES[chemin]} ({chemin})"
    if chemin.startswith("/nouvelles/"):
        return "Un article des Nouvelles de nos villages (/nouvelles/)"
    if chemin.startswith("/portraits/"):
        return "Un portfolio du réseau (/portraits/)"
    return ""


def _nettoyer_prenom(prenom: str) -> str:
    """Nettoie un prénom membre pour éviter toute injection dans le prompt système."""
    brut = (prenom or "").strip()
    if not brut:
        return ""
    propre = re.sub(r"[^A-Za-zÀ-ÖØ-öø-ÿ' -]", "", brut)
    propre = re.sub(r"\s+", " ", propre).strip()
    return propre[:40]


def construire_prompt_systeme(
    message: str,
    historique: list[dict] | None = None,
    *,
    prenom_membre: str = "",
    page_origine: str = "",
    max_fiches: int = 2,
) -> tuple[str, list[str]]:
    """Construit le prompt système complet pour Ollama + la liste des fiches utilisées."""
    sections = [FICHE_VISION_ALMA.strip()]

    fiches = selectionner_fiches(message, historique=historique, max_fiches=max_fiches)
    ids_fiches = [f["id"] for f in fiches]
    if fiches:
        blocs = [f"- {f['titre']} : {f['contenu']}" for f in fiches]
        sections.append(
            "REPÈRES PERTINENTS (sers-t'en fidèlement sans tout réciter) :\n"
            + "\n".join(blocs)
        )

    prenom_propre = _nettoyer_prenom(prenom_membre)
    if prenom_propre:
        sections.append(
            f"MEMBRE CONNECTÉ : Tu parles avec {prenom_propre}, déjà connecté à son compte Almanak. "
            "Accueille-le en tant que membre sans lui proposer de créer un compte ni de remplir le formulaire visiteur."
        )

    libelle_page = _libelle_page_origine(page_origine)
    if libelle_page:
        sections.append(f"PAGE ACTUELLE : {libelle_page}.")

    return "\n\n".join(sections), ids_fiches
