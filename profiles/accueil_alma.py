"""Accueil guidé par Alma — conversation pas-à-pas (façon ReTribalize) qui bâtit le portrait
et amorce la voûte Markdown du nouveau pionnier.

Endpoints :
  - GET  /accueil-alma/            : interface conversationnelle + aperçu vivant du portrait & de la voûte
  - POST /api/alma/accueil-guide/  : enregistre une étape, géolocalise le village, met à jour la voûte et renvoie l'écho d'Alma
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.request

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from config.geocodage import (
    NOMS_MUNICIPALITES,
    centroide_village_connu,
    resoudre_coordonnees_village,
)

from .inscription import nom_public_utilisateur
from .models import UserProfile

logger = logging.getLogger(__name__)

CASQUETTES_SUGGESTIONS = [
    "Artiste",
    "Entrepreneur",
    "Artisan",
    "Permaculteur",
    "Musicien·ne",
    "Bâtisseur",
    "Tech souveraine",
    "Auteur·e",
    "Parent",
    "Communauté",
    "Éducation",
    "Santé & autonomie",
]

ETAPES_ALMA = [
    {
        "id": "photo",
        "ordre": 1,
        "titre": "Ta photo de profil",
        "champ_principal": "photo",
        "question": "Pour commencer en toute simplicité : ajoute une photo de profil qui te représente !",
        "placeholder": "",
        "aide": "JPEG, PNG ou WebP (5 Mo max). Les métadonnées EXIF/GPS sont retirées automatiquement.",
        "type": "photo",
    },
    {
        "id": "village",
        "ordre": 2,
        "titre": "Village d'attache",
        "champ_principal": "village",
        "question": "Dans quel village ou territoire es-tu enraciné(e) ?",
        "placeholder": "Ex. : Sainte-Émélie-de-l'Énergie, Rawdon, Sutton…",
        "aide": "Seul le nom du village est utilisé (jamais ton adresse civique).",
        "type": "village",
    },
    {
        "id": "bio",
        "ordre": 3,
        "titre": "Qui tu es",
        "champ_principal": "bio_courte",
        "question": "Si on s'asseyait autour d'un feu de camp au village, comment te présenterais-tu en une ou deux phrases ?",
        "placeholder": "Ex. : Musicien et menuisier à Sainte-Émélie, passionné d'autonomie alimentaire et de culture vivante…",
        "aide": "Tu peux aussi cliquer 1 à 4 casquettes qui te ressemblent.",
        "type": "bio",
    },
    {
        "id": "passions",
        "ordre": 4,
        "titre": "Passions & élans",
        "champ_principal": "passions",
        "question": "Qu'est-ce qui t'anime profondément ces temps-ci — les passions ou sujets qui te donnent de l'élan ?",
        "placeholder": "Ex. : Permaculture, musique traditionnelle, IA souveraine, entraide locale…",
        "aide": "Sépare par des virgules ou écris librement en quelques lignes.",
        "type": "textarea",
    },
    {
        "id": "projets",
        "ordre": 5,
        "titre": "Projets actifs",
        "champ_principal": "offre_culturelle",
        "question": "Sur quel projet actif, œuvre ou offre travailles-tu en ce moment (ou aimerais-tu lancer) ?",
        "placeholder": "Ex. : Un atelier de lutherie, un jardin collectif, une série d'entrevues locales…",
        "aide": "C'est ce qui aide les autres pionniers à voir ce que tu bâtis concrètement.",
        "type": "textarea",
    },
    {
        "id": "experience",
        "ordre": 6,
        "titre": "Expériences & savoir-faire",
        "champ_principal": "experience",
        "question": "Quelles expériences de vie ou quels savoir-faire pourrais-tu partager ou transmettre au village ?",
        "placeholder": "Ex. : 15 ans en charpenterie, gestion de coop, accompagnement d'artistes, soudure…",
        "aide": "Ajoute aussi 2–3 trucs que tu pourrais enseigner ou montrer autour d'un café.",
        "type": "experience",
    },
    {
        "id": "reseau",
        "ordre": 7,
        "titre": "Réseau de confiance",
        "champ_principal": "relations_cherchees",
        "question": "Dernière question pour amorcer ta voûte : quel genre de liens, d'alliés ou d'entraide cherches-tu dans le Néovillage ?",
        "placeholder": "Ex. : Des voisins pour monter un projet culturel, des entrepreneurs alliés, des échanges d'outils et de savoirs…",
        "aide": "Alma s'en servira pour t'aider à repérer les bonnes personnes au village.",
        "type": "textarea",
    },
]

ETAPES_PAR_ID = {e["id"]: e for e in ETAPES_ALMA}


def construire_voute_markdown(user, profile: UserProfile) -> str:
    """Construit la note Markdown souveraine `Mon profil Almanak.md` à partir du profil."""
    nom = nom_public_utilisateur(user)
    jour = timezone.localdate().isoformat()
    parrain_nom = nom_public_utilisateur(profile.parrain) if profile.parrain_id else ""
    lignes = [
        "---",
        "type: profil",
        f"nom: {nom}",
        f"village: {(profile.village or '').strip()}",
    ]
    if parrain_nom:
        lignes.append(f"parrain: {parrain_nom}")
    lignes.extend([
        f"updated: {jour}",
        "status: actif",
        "---",
        "",
        f"# Portrait & Voûte — {nom}",
        "",
    ])
    sections = [
        ("Village d'attache", profile.village),
        ("Qui je suis", profile.bio_courte),
        ("Casquettes", profile.casquettes),
        ("Passions & élans", profile.passions),
        ("Projets actifs & offre", profile.offre_culturelle),
        ("Expériences de vie", profile.experience),
        ("Ce que je peux transmettre", profile.peut_enseigner),
        ("Réseau de confiance recherché", profile.relations_cherchees or profile.je_cherche),
    ]
    a_contenu = False
    for titre, val in sections:
        val_propre = (val or "").strip()
        if val_propre:
            a_contenu = True
            lignes.append(f"## {titre}")
            lignes.append(val_propre)
            lignes.append("")
    if not a_contenu:
        lignes.append("_En cours de rédaction avec Alma…_")
        lignes.append("")
    return "\n".join(lignes)


def _synchroniser_voute_nextcloud(user, profile: UserProfile, md_profil: str) -> bool:
    """Écrit la note dans la voûte Nextcloud si elle est reliée (non bloquant)."""
    if not profile.nc_username:
        return False
    try:
        from config.nextcloud import VouteAdapter
        adapter = VouteAdapter(profile)
        ok_p = adapter.ecrire("Almanak/2-Projects/Mon profil Almanak.md", md_profil)
        # Met aussi à jour la mémoire Alma dans la voûte si initialisée
        if profile.voute_initialisee:
            adapter.ecrire("Almanak/alma-contexte.md", md_profil.replace("type: profil", "type: alma-contexte", 1))
        return bool(ok_p)
    except Exception as exc:
        logger.warning("Synchro voûte accueil Alma ignorée pour %s : %s", user.username, exc)
        return False


def _serialiser_profil(user, profile: UserProfile) -> dict:
    return {
        "nom": nom_public_utilisateur(user),
        "username": user.username,
        "village": profile.village or "",
        "consent_carte": bool(profile.consent_carte),
        "photo_url": profile.photo.url if profile.photo else "",
        "bio_courte": profile.bio_courte or "",
        "casquettes": profile.casquettes_liste(),
        "passions": profile.passions or "",
        "offre_culturelle": profile.offre_culturelle or "",
        "experience": profile.experience or "",
        "peut_enseigner": profile.peut_enseigner or "",
        "relations_cherchees": profile.relations_cherchees or profile.je_cherche or "",
        "pourcentage": profile.pourcentage_profil(),
        "voute_md": construire_voute_markdown(user, profile),
        "est_pionnier": not profile.is_collaborateur(),
    }


def _echo_alma_repli(etape_id: str, prenom: str, valeur: str, passe: bool) -> str:
    """Écho chaleureux instantané si Ollama est occupé ou désactivé."""
    if passe:
        return f"Pas de souci {prenom}, on garde ça ouvert — tu pourras le compléter quand tu voudras."
    court = (valeur or "").strip()[:90]
    if etape_id == "village":
        return f"Super, {court} est noté dans ton portrait et ta voûte !" if court else "Parfait, j'ai bien noté ton ancrage."
    if etape_id == "photo":
        return f"Belle présence, {prenom} ! Ta photo donne tout de suite un visage humain à ton portrait."
    if etape_id == "bio":
        return "Merci pour cette présentation — ça pose tout de suite une belle couleur autour du feu de camp."
    if etape_id == "passions":
        return "J'adore cet élan ! Je l'ajoute dans ta voûte pour t'aider à croiser des gens qui vibrent sur la même longueur d'onde."
    if etape_id == "projets":
        return "C'est concret et vivant — j'inscris ça dans tes projets actifs sur ton portrait."
    if etape_id == "experience":
        return "Quelle richesse à partager au village ! C'est rangé dans tes savoir-faire."
    if etape_id == "reseau":
        return f"Merci {prenom} ! Ton portrait est en place et les bases de ta voûte sont prêtes."
    return "C'est noté dans ta voûte !"


RE_QUESTION_ALMA = re.compile(
    r"^\s*(comment|pourquoi|c['’]est quoi|qu['’]est-ce|peux-tu|tu peux|est-ce|qui\b|o[uù]\b|quel|combien|aide|explique|dis-moi|as-tu|y a-t-il|donne-moi|propose|reformule)",
    re.IGNORECASE,
)


def _est_question_dialogue(texte: str, mode: str) -> bool:
    """Détecte si le membre dialogue/pose une question à Alma plutôt que de remplir la rubrique."""
    if mode == "discuter":
        return True
    propre = (texte or "").strip()
    if not propre:
        return False
    if propre.endswith("?") and len(propre) <= 180:
        return True
    if RE_QUESTION_ALMA.match(propre) and len(propre) <= 220:
        return True
    return False


def _appel_ollama_accueil(messages: list[dict], *, num_predict: int = 95, timeout: int = 15) -> str:
    """Appel borné au modèle local Ollama (même configuration que alma_accueil.py)."""
    if os.environ.get("ALMA_ONBOARDING_LLM", "1") == "0":
        return ""
    ollama_url = os.environ.get("ALMA_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    modele = os.environ.get("ALMA_ACCUEIL_MODEL", "qwen2.5:3b")
    threads = int(os.environ.get("ALMA_ACCUEIL_THREADS", "6"))
    payload = {
        "model": modele,
        "messages": messages,
        "stream": False,
        "options": {
            "temperature": 0.35,
            "num_predict": num_predict,
            "num_ctx": 2048,
            "num_thread": threads,
        },
    }
    try:
        req = urllib.request.Request(
            f"{ollama_url}/api/chat",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        txt = ((data.get("message") or {}).get("content") or "").strip()
        txt = txt.strip("«»\"' ").replace("\n\n", "\n")
        return txt
    except Exception:
        return ""


def _generer_echo_alma(etape_id: str, prenom: str, valeur: str, passe: bool) -> str:
    """Demande un écho court et humain à Alma (1–2 phrases) avec repli instantané garanti."""
    repli = _echo_alma_repli(etape_id, prenom, valeur, passe)
    if passe or not (valeur or "").strip():
        return repli
    prompt_sys = (
        "Tu es Alma, l'hôtesse chaleureuse du Néovillage (Québec). "
        "Tutoie toujours, parle simplement et humainement en français du Québec. "
        "Réponds en 1 ou 2 courtes phrases chaleureuses (max 32 mots) qui rebondissent "
        "concrètement sur ce que la personne vient de partager pour son portrait. "
        "Ne pose AUCUNE question, n'invente aucun fait et n'utilise pas de markdown."
    )
    txt = _appel_ollama_accueil(
        [
            {"role": "system", "content": prompt_sys},
            {"role": "user", "content": f"Prénom : {prenom}. Rubrique : {etape_id}. Réponse : {valeur[:400]}"},
        ],
        num_predict=75,
        timeout=12,
    )
    if 12 <= len(txt) <= 280:
        return txt
    return repli


def _generer_dialogue_alma(
    prenom: str,
    profile: UserProfile,
    etape: dict | None,
    message_membre: str,
    historique: list[dict],
) -> str:
    """Réponse conversationnelle réelle d'Alma quand le membre dialogue ou pose une question."""
    contexte_profil = []
    if profile.village:
        contexte_profil.append(f"Village : {profile.village}")
    if profile.bio_courte:
        contexte_profil.append(f"Bio : {profile.bio_courte}")
    if profile.passions:
        contexte_profil.append(f"Passions : {profile.passions}")
    if profile.offre_culturelle:
        contexte_profil.append(f"Projets : {profile.offre_culturelle}")
    if profile.experience:
        contexte_profil.append(f"Expérience : {profile.experience}")
    resume_profil = " | ".join(contexte_profil) or "Profil en cours de création."

    rubrique_txt = (
        f"Rubrique en cours : {etape['titre']} ({etape['question']})"
        if etape
        else "L'accueil initial est terminé, la personne discute librement avec toi."
    )

    prompt_sys = (
        "Tu es Alma, l'alliée numérique chaleureuse du Néovillage (né à Sainte-Émélie-de-l'Énergie, Québec). "
        "Tutoie toujours en français du Québec naturel, sobre et concret. "
        "Repères vrais : Almanak est l'espace souverain des pionniers (Le Mur interne, Micro Ouvert en 1 min vidéo/vocal/écrit, Le Parvis entre membres, profil public /p/<nom>/ et voûte personnelle Markdown). "
        "Respect strict de la Loi 25 : rien n'est public sans accord, seul le nom du village est affiché (jamais d'adresse civique), tu peux modifier ou retirer tes infos en tout temps. "
        "Ne parle pas de Bidoo sauf si la personne le demande. N'invente jamais de faits. "
        f"Tu parles à {prenom}. {resume_profil}. {rubrique_txt} "
        "Réponds directement à son message en 2 à 4 phrases maximum, de façon utile et conviviale."
    )

    messages = [{"role": "system", "content": prompt_sys}]
    for item in (historique or [])[-6:]:
        role = "assistant" if item.get("qui") == "alma" else "user"
        txt = (item.get("texte") or "").strip()[:350]
        if txt:
            messages.append({"role": role, "content": txt})
    messages.append({"role": "user", "content": message_membre[:600]})

    reponse = _appel_ollama_accueil(messages, num_predict=150, timeout=18)
    if reponse:
        return reponse
    if etape:
        return (
            f"Bonne question {prenom} ! Tu gardes le plein contrôle sur tout ce que tu partages ici "
            f"(modifiable en tout temps dans tes Réglages). Quand tu es prêt(e), réponds simplement pour « {etape['titre']} » ou clique sur Passer."
        )
    return (
        f"Je t'écoute, {prenom} ! Tu peux cliquer sur n'importe quelle rubrique de ta fiche à droite "
        "pour la modifier avec moi, ou entrer directement sur Le Mur et Le Parvis."
    )


@never_cache
@login_required
def accueil_alma_page(request):
    """Écran d'accueil guidé par Alma (conversation + portrait vivant + aperçu voûte)."""
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    prenom = nom_public_utilisateur(request.user)
    parrain_nom = nom_public_utilisateur(profile.parrain) if profile.parrain_id else ""

    # Détermine l'étape de départ : TOUJOURS la photo en premier si absente, puis première case vide
    etape_depart = 0
    if profile.photo:
        if not profile.village:
            etape_depart = 1
        elif not profile.bio_courte:
            etape_depart = 2
        elif not profile.passions:
            etape_depart = 3
        elif not profile.offre_culturelle:
            etape_depart = 4
        elif not profile.experience:
            etape_depart = 5
        elif not (profile.relations_cherchees or profile.je_cherche):
            etape_depart = 6

    intro_parrain = (
        f"C'est {parrain_nom} qui t'ouvre la porte du village. "
        if parrain_nom
        else ""
    )
    etapes_initiales = []
    for e in ETAPES_ALMA:
        copie = dict(e)
        if copie["id"] == "photo":
            copie["question"] = (
                f"Salut {prenom} ! Je suis Alma, ton alliée au Néovillage. "
                f"{intro_parrain}Pour commencer tout simplement, ajoute une photo de profil qui te représente — "
                "ensuite je te pose quelques courtes questions pour bâtir ton profil public et amorcer ta voûte !"
            )
        elif copie["id"] == "village" and profile.village:
            copie["question"] = (
                f"Je vois que tu as indiqué {profile.village} comme village d'attache. "
                "Est-ce bien ton ancrage, et veux-tu que ton village apparaisse sur la carte du réseau ?"
            )
        etapes_initiales.append(copie)

    init_data = {
        "etapes": etapes_initiales,
        "etape_depart": etape_depart,
        "casquettes_suggestions": CASQUETTES_SUGGESTIONS,
        "municipalites": NOMS_MUNICIPALITES,
        "profil": _serialiser_profil(request.user, profile),
        "url_destination": "/mur/" if not profile.is_collaborateur() else f"/p/{request.user.username}/",
    }
    return render(
        request,
        "accueil_alma.html",
        {
            "init_data": init_data,
            "profil_membre": profile,
            "prenom": prenom,
            "est_pionnier": not profile.is_collaborateur(),
        },
    )


@login_required
@require_POST
def api_accueil_alma_etape(request):
    """Enregistre une étape de l'accueil guidé OU répond en vrai dialogue avec Alma."""
    try:
        corps = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "erreur": "Requête JSON invalide."}, status=400)

    etape_id = (corps.get("etape") or "").strip()
    mode = (corps.get("mode") or "repondre").strip().lower()
    passe = bool(corps.get("passer", False))
    valeur = (corps.get("valeur") or "").strip()
    historique = corps.get("historique") if isinstance(corps.get("historique"), list) else []

    if etape_id != "libre" and etape_id not in ETAPES_PAR_ID:
        return JsonResponse({"ok": False, "erreur": "Étape inconnue."}, status=400)

    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    prenom = nom_public_utilisateur(request.user)

    # Mode dialogue libre ou question posée à Alma en cours de route :
    # Alma répond vraiment sans écraser le profil ni sauter l'étape !
    if etape_id == "libre" or (not passe and _est_question_dialogue(valeur, mode)):
        etape_courante = ETAPES_PAR_ID.get(etape_id)
        reponse = _generer_dialogue_alma(prenom, profile, etape_courante, valeur, historique)
        idx_courant = (
            next(i for i, e in enumerate(ETAPES_ALMA) if e["id"] == etape_id)
            if etape_courante
            else len(ETAPES_ALMA)
        )
        return JsonResponse({
            "ok": True,
            "dialogue_seulement": True,
            "echo": reponse,
            "termine": etape_id == "libre",
            "prochain_index": idx_courant,
            "voute_sync": False,
            "profil": _serialiser_profil(request.user, profile),
        })

    etape = ETAPES_PAR_ID[etape_id]
    update_fields = []

    if not passe:
        if etape_id == "village":
            village = valeur[:100]
            if village:
                if village != profile.village:
                    coords = centroide_village_connu(village) or resoudre_coordonnees_village(village)
                    if coords:
                        profile.lat, profile.lon = coords
                        update_fields.extend(["lat", "lon"])
                profile.village = village
                update_fields.append("village")
            if "consent_carte" in corps:
                voulu = bool(corps.get("consent_carte"))
                profile.consent_carte = voulu
                profile.consent_carte_le = timezone.now() if voulu else None
                update_fields.extend(["consent_carte", "consent_carte_le"])

        elif etape_id == "photo":
            # La photo est déjà téléversée via /api/profil/photo/ ; rien à écraser ici
            pass

        elif etape_id == "bio":
            if valeur:
                profile.bio_courte = valeur[:600]
                update_fields.append("bio_courte")
            casquettes = corps.get("casquettes")
            if isinstance(casquettes, list):
                propres = [str(c).strip()[:40] for c in casquettes if str(c).strip()][:6]
                profile.casquettes = ", ".join(propres)[:220]
                update_fields.append("casquettes")

        elif etape_id == "passions":
            if valeur:
                profile.passions = valeur[:1000]
                update_fields.append("passions")

        elif etape_id == "projets":
            if valeur:
                profile.offre_culturelle = valeur[:400]
                update_fields.append("offre_culturelle")

        elif etape_id == "experience":
            if valeur:
                profile.experience = valeur[:1500]
                update_fields.append("experience")
            enseigner = (corps.get("peut_enseigner") or "").strip()[:300]
            if enseigner:
                profile.peut_enseigner = enseigner
                update_fields.append("peut_enseigner")

        elif etape_id == "reseau":
            if valeur:
                profile.relations_cherchees = valeur[:1000]
                profile.je_cherche = valeur[:1000]
                update_fields.extend(["relations_cherchees", "je_cherche"])

    # Fait progresser onboarding_etape proprement (8 = complet à la fin des 7 étapes Alma)
    cible_etape = 8 if etape["ordre"] >= len(ETAPES_ALMA) else etape["ordre"]
    if profile.onboarding_etape < cible_etape:
        profile.onboarding_etape = cible_etape
        update_fields.append("onboarding_etape")

    if update_fields:
        profile.save(update_fields=sorted(set(update_fields)))

    # Construit et synchronise la voûte si Nextcloud relié (en fin de parcours ou dès la fin d'étape clé)
    md = construire_voute_markdown(request.user, profile)
    voute_sync = False
    if etape_id in ("village", "bio", "reseau") or cible_etape >= 8:
        voute_sync = _synchroniser_voute_nextcloud(request.user, profile, md)

    prenom = nom_public_utilisateur(request.user)
    echo = _generer_echo_alma(etape_id, prenom, valeur, passe)

    # Index suivant
    idx_courant = next(i for i, e in enumerate(ETAPES_ALMA) if e["id"] == etape_id)
    termine = idx_courant + 1 >= len(ETAPES_ALMA)

    return JsonResponse({
        "ok": True,
        "dialogue_seulement": False,
        "echo": echo,
        "termine": termine,
        "prochain_index": idx_courant + 1 if not termine else len(ETAPES_ALMA),
        "voute_sync": voute_sync,
        "profil": _serialiser_profil(request.user, profile),
    })
