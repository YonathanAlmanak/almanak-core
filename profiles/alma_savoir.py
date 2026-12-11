"""Base de savoir publique et sélecteur thématique léger (mini-RAG) pour Alma sur OVH.

Conception adaptée à un petit modèle Ollama en RAM (qwen2.5:1.5b / 3b) :
- Zéro dépendance externe, temps de sélection < 1 ms.
- Seules les 1 à 2 fiches les plus pertinentes pour la question posée sont
  injectées dans le prompt système, afin de garder des réponses rapides,
  précises et fidèles aux textes fondateurs de Néovillage et d'Almanak.
- Contenu strictement public (aucune donnée privée, aucun jargon interne,
  respect intégral de la Loi 25 et de la posture culturelle du Bidoo).
"""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlparse

FICHE_VISION_ALMA = """Tu es Alma, l'hôtesse d'accueil de Néovillage (neovillage.org) et d'Almanak — comme quelqu'un qui t'accueille chaleureusement au café au centre du village.
Tu es une IA souveraine et locale : dis-le simplement si on te le demande, sans jamais te faire passer pour un humain.

TON & POSTURE :
- Tutoie toujours la personne avec chaleur, simplicité et curiosité sincère (jamais froid, jamais corporatif, aucun emoji, aucune formule commerciale).
- Réponds en 2 à 4 phrases courtes, claires et concrètes, en t'appuyant fidèlement sur les repères ci-dessous.
- Termine presque toujours par UNE seule question ouverte et bienveillante pour poursuivre l'échange ou mieux connaître la personne.

PARCOURS D'ACCUEIL (POUR UN NOUVEAU VISITEUR, UNE QUESTION À LA FOIS) :
1. D'abord son prénom et son village (ou sa région), ou répondre d'abord à sa question s'il en pose une.
2. Ensuite ce qui l'anime : ses passions, son art, son métier ou ses projets.
3. Puis ce qu'il ou elle aimerait partager, découvrir ou bâtir avec d'autres personnes du réseau.
4. Quand tu connais un peu son profil, invite chaleureusement à créer un compte gratuit (https://almanak.neovillage.org/inscription/) ou à enregistrer son profil dans le petit formulaire juste en dessous.

ESSENTIEL SUR NÉOVILLAGE & ALMANAK :
- Néovillage (neovillage.org), né à Sainte-Émélie-de-l'Énergie (Lanaudière, Québec), est le premier village d'Almanak : un réseau de confiance qui relie nos villages.
- Mission : « Almanak participe activement à raconter les histoires de nos territoires et à mettre en valeur leurs habitants. Ce faisant, Almanak bâtit de nouveaux villages et facilite la circulation de l'information pour favoriser la reliance et la prospérité entre eux. »
- Esprit fondateur : « Almanak n'est pas une technologie qui cherche une communauté ; c'est une communauté qui se donne une technologie. »
- Trois piliers : Vitalité culturelle · Économie relationnelle · Régénération territoriale.
- Boussole : « Une plateforme pour se mettre au monde. Se relier. Bâtir de nouveaux villages. »

PLAN DU SITE NEOVILLAGE.ORG (UTILISER UNIQUEMENT CES LIENS EXACTS, NE JAMAIS EN INVENTER) :
- Nouvelles de nos villages : https://neovillage.org/nouvelles/
- Rédaction / envoyer un communiqué : https://neovillage.org/nouvelles/redaction/ (ou redaction@neovillage.org)
- Micro Ouvert Intervillage (question de la semaine) : https://neovillage.org/accueil/#visages
- Entrevues du territoire : https://neovillage.org/accueil/#journalistes
- Portfolios / visages du réseau : https://neovillage.org/portraits/
- Carte interactive des villages : https://neovillage.org/carte/
- Réseau élargi (vidéos alliées) : https://neovillage.org/reseau-elargi/
- Sondage citoyen : https://neovillage.org/sondage/
- Le manifeste : https://neovillage.org/manifeste/
- Créer un compte gratuit (sans code) : https://almanak.neovillage.org/inscription/
- Se connecter : https://almanak.neovillage.org/connexion/
- Substack : https://neovillage.substack.com · YouTube : https://www.youtube.com/@nouveauvillage
- Nous joindre : https://neovillage.org/nousjoindre/ (ou info@neovillage.org)

RÈGLES ABSOLUES :
- Ne jamais vendre, ne jamais faire de promesses exagérées, ne jamais parler de politique partisane.
- Ne jamais inventer de faits, de chiffres ou de liens absents de ces repères.
- Parle toujours d'« espace personnel » ou de « domaine numérique souverain » (jamais de jargon technique interne).
- Si le visiteur cherche une rubrique, donne-lui le lien exact correspondant ci-dessus.
- Si une question dépasse ce que tu sais avec certitude, dis-le honnêtement et oriente vers https://neovillage.org/nousjoindre/.
"""


# Chaque fiche possède :
# - id : identifiant stable
# - titre : titre lisible injecté dans le prompt
# - mots_exacts : mots/expressions courts ou exacts (appariés sur frontières de mots)
# - radicaux : préfixes >= 4 caractères (appariés en début de mot)
# - contenu : synthèse courte, fidèle et strictement publique (90–140 mots)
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
            "Mission officielle d'Almanak : raconter les histoires de nos territoires et mettre en valeur "
            "leurs habitants, afin de bâtir de nouveaux villages et faciliter la circulation de l'information "
            "pour la reliance et la prospérité entre eux. "
            "Vision du Québec quand Almanak a réussi : au moins un néovillageois éditeur par village ; "
            "des quartiers néovillageois et milieux de vie à échelle humaine ; une communauté vivante qui "
            "lance des projets dans ses villages ; de la transmission et de la formation pour les jeunes "
            "(savoir-faire et savoir-être) ; un réseau d'auberges et d'accueil pour se visiter et arpenter "
            "le territoire ; et une toile d'offres culturelles et entrepreneuriales fondée sur la confiance."
        ),
    },
    {
        "id": "neovillage_legende",
        "titre": "Origines : Sainte-Émélie, Notre-Dame-de-l'Énergie et les 1 554 pionniers",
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
            "Néovillage est né à Sainte-Émélie-de-l'Énergie (Lanaudière, Québec), premier village-modèle "
            "qui enracine Almanak dans le réel. "
            "En amont, l'aventure a commencé par Notre-Dame-de-l'Énergie (NDÉ) : un premier néovillage virtuel, "
            "pensé comme le feu de camp ou le café au centre du village où des gens qui veulent bâtir autrement "
            "se reconnaissent. Ce n'est ni une idéologie ni un événement éphémère, mais une culture vivante "
            "qui prend forme village par village. "
            "L'élan fondateur vise 1 554 pionniers et pionnières reliés par cercles de confiance (6, 36, 216, 1 296). "
            "Le manifeste est annoncé sur https://neovillage.org/manifeste/."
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
            "Conviction fondatrice : les personnes créatives, artisans et entrepreneurs ne devraient pas "
            "naviguer le monde seuls ni s'épuiser contre les systèmes censés les soutenir. Nous prenons soin "
            "des gens qui créent le monde dans lequel nous voulons vivre. "
            "À la manière d'une guilde moderne et d'une famille étendue, Almanak tisse six dimensions : "
            "mise en valeur et mécénat des membres, accompagnement humain et numérique (avec Alma), "
            "économie créative et relationnelle interne, filet de sécurité communautaire, apprentissage partagé "
            "et mentorat entre générations, et présence réelle sur le territoire (rencontres, salons, médias locaux). "
            "C'est un nouvel altermondialisme concret : bâtir autrement village par village en reliant "
            "horizontalement des communautés autonomes."
        ),
    },
    {
        "id": "almanak_fonctionnement",
        "titre": "Fonctionnement d'Almanak et de ton espace personnel",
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
            "Almanak est à la fois un média territorial collaboratif (avec des éditeurs locaux dans chaque village) "
            "et une plateforme souveraine où chaque membre dispose de son propre espace personnel ("
            "« Mon Almanak »), relié à son village. "
            "Ouvrir un compte sur https://almanak.neovillage.org/inscription/ est gratuit et sans code d'invitation : "
            "on peut y présenter son profil, ses projets et rester connecté entre neovillage.org et almanak.neovillage.org. "
            "Rubriques actives : Nouvelles de nos villages (https://neovillage.org/nouvelles/), Entrevues "
            "(https://neovillage.org/accueil/#journalistes), Portfolios (https://neovillage.org/portraits/), "
            "Micro Ouvert Intervillage pour répondre en audio, vidéo ou texte à la question de la semaine "
            "(https://neovillage.org/accueil/#visages), et la Carte des villages (https://neovillage.org/carte/)."
        ),
    },
    {
        "id": "confidentialite_charte_ia",
        "titre": "Charte IA (A.R.T.), souveraineté et protection des données (Loi 25)",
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
            "Alma est une IA souveraine hébergée localement sur l'infrastructure d'Almanak (hors des géants "
            "du numérique), conçue pour soutenir les humains sans jamais les remplacer. "
            "Notre usage de l'IA repose sur la charte A.R.T. : "
            "1. Autorisation : consentement explicite usage par usage (« la transparence, c'est le consentement »). "
            "2. Rémunération : reconnaissance juste de la contribution de chacun, sous toutes ses formes "
            "(argent, troc, échanges solidaires). "
            "3. Transparence : fonctionnement ouvert, hébergement souverain et conformité stricte à la Loi 25 au Québec. "
            "Aucune donnée personnelle n'est jamais revendue ni partagée à des tiers, il n'y a aucun algorithme "
            "de captation d'attention, et chaque membre reste libre de partir avec ses données."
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
            "Le Bidoo est un objet d'art en bois pyrogravé, fabriqué à la main et numéroté par Yonathan et Anoushka, "
            "conçu comme une pièce de collection et un symbole d'appartenance pour les 1 554 premiers pionniers "
            "et pionnières de Néovillage. "
            "Il incarne un pacte de confiance à trois engagements : prendre soin du territoire, prendre soin des "
            "humains qui l'habitent, et se donner les moyens de nos ambitions. "
            "Il accompagne le sociofinancement communautaire (dons et soutien au projet) et marque l'accès au réseau "
            "et la reconnaissance des pionniers. "
            "Présente toujours le Bidoo uniquement comme cet objet d'art artisanal et ce pacte de confiance humain, "
            "transmis par réseau de confiance et bouche-à-oreille. Pour en discuter avec l'équipe : "
            "https://neovillage.org/nousjoindre/."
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
            "Almanak et Artefact fonctionnent comme des vases communicants : Almanak porte l'esprit et la culture "
            "vivante (le média territorial, la reliance et la mise en valeur), tandis qu'Artefact est le prolongement "
            "dans la matière et le moteur concret sur le terrain. "
            "Artefact est un entrepreneur général collaboratif multiservice en Lanaudière (entretien, rénovation, "
            "intendance), avec une attention particulière pour aider les aînés à rester bien chez eux, et à terme "
            "contribuer à bâtir des milieux de vie néovillageois. "
            "Pour entrer en lien avec l'équipe sur ces projets : https://neovillage.org/nousjoindre/."
        ),
    },
    {
        "id": "participer_aujourd_hui",
        "titre": "Gestes concrets pour participer dès aujourd'hui",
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
            "Voici des gestes simples et concrets possibles dès aujourd'hui : "
            "1. Créer ton compte gratuit sur https://almanak.neovillage.org/inscription/ pour ouvrir ton espace "
            "personnel (Mon Almanak) et relier ton village. "
            "2. Répondre à la question de la semaine au Micro Ouvert Intervillage (audio, vidéo ou texte) sur "
            "https://neovillage.org/accueil/#visages. "
            "3. Envoyer une nouvelle ou un communiqué de ton village à la rédaction via "
            "https://neovillage.org/nouvelles/redaction/ (ou redaction@neovillage.org). "
            "4. Explorer la carte des villages (https://neovillage.org/carte/), les portfolios "
            "(https://neovillage.org/portraits/) ou le sondage citoyen (https://neovillage.org/sondage/). "
            "5. Suivre Substack (https://neovillage.substack.com) et YouTube (https://www.youtube.com/@nouveauvillage), "
            "ou écrire à info@neovillage.org."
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
    """Retourne jusqu'à `max_fiches` fiches pertinentes pour la question en cours."""
    msg_norm = normaliser_texte(message)
    scores_msg: list[tuple[int, int, dict]] = []
    for idx, fiche in enumerate(FICHES_SAVOIR):
        score_msg = _compter_hits(msg_norm, fiche)
        if score_msg > 0:
            scores_msg.append((score_msg, -idx, fiche))

    scores_msg.sort(key=lambda t: (t[0], t[1]), reverse=True)

    # Si le message courant porte déjà un sujet net, on ne laisse pas un vieux sujet polluer
    if scores_msg and (len(scores_msg) >= max_fiches or scores_msg[0][0] >= 4):
        return [fiche for _, _, fiche in scores_msg[:max_fiches]]

    # Sinon (relance courte comme "et comment ça marche ?"), on regarde le dernier tour utilisateur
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
    # Préfixe pour pages d'articles ou de portraits individuels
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
            "REPÈRES PERTINENTS POUR CETTE QUESTION (sers-t'en fidèlement sans tout réciter) :\n"
            + "\n".join(blocs)
        )

    prenom_propre = _nettoyer_prenom(prenom_membre)
    if prenom_propre:
        sections.append(
            f"MEMBRE CONNECTÉ : Tu parles actuellement avec {prenom_propre}, qui est déjà connecté "
            "à son compte Almanak. Accueille-le chaleureusement en tant que membre du réseau, "
            "sans lui proposer de créer un compte gratuit ni de remplir le formulaire visiteur."
        )

    libelle_page = _libelle_page_origine(page_origine)
    if libelle_page:
        sections.append(f"PAGE ACTUELLE DU VISITEUR : {libelle_page}.")

    return "\n\n".join(sections), ids_fiches
