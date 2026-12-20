"""Accueil guidé par Alma — conversation pas-à-pas (façon ReTribalize) qui bâtit le portrait
et amorce la voûte Markdown du nouveau pionnier.

Endpoints :
  - GET  /accueil-alma/            : interface conversationnelle + aperçu vivant du portrait & de la voûte
  - POST /api/alma/accueil-guide/  : enregistre une étape, géolocalise le village, met à jour la voûte et renvoie l'écho d'Alma
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import unicodedata
import urllib.request
import zipfile

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from config.geocodage import (
    NOMS_MUNICIPALITES,
    centroide_village_connu,
    resoudre_coordonnees_village,
)
from config.modele_voute import fichiers as fichiers_modele_voute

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


def _cle_concept(texte: str) -> str:
    """Clé normalisée (sans accents ni casse) pour éviter les doublons de notes atomiques."""
    decomp = unicodedata.normalize("NFD", (texte or "").strip().lower())
    sans = "".join(ch for ch in decomp if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]+", "", sans)


def _nom_fichier_note(texte: str, defaut: str = "Note") -> str:
    """Nettoie un titre en nom de fichier Markdown sûr (accents français préservés, zéro traversal)."""
    propre = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", (texte or "").strip())
    propre = re.sub(r"\.{2,}", " ", propre)
    propre = re.sub(r"\s+", " ", propre).strip(" .-")
    if len(propre) > 58:
        coupe = propre[:58].rsplit(" ", 1)[0].strip(" .-,;:")
        propre = coupe or propre[:58].strip()
    if not propre:
        return defaut
    return propre[0].upper() + propre[1:]


def _decouper_items(texte: str, *, max_items: int = 8) -> list[str]:
    """Découpe une liste d'idées/projets/passions en items atomiques propres (1 note = 1 idée)."""
    brut = (texte or "").strip()
    if not brut:
        return []
    # Si plusieurs lignes ou points-virgules/puces, découpe là-dessus d'abord
    morceaux = re.split(r"[\r\n;•]+", brut)
    items: list[str] = []
    for m in morceaux:
        m = re.sub(r"^\s*[-*–—\d.)]+\s*", "", m).strip()
        if not m:
            continue
        # Si la ligne ressemble à une énumération courte séparée par virgules (ex. « Permaculture, guitare, bois »)
        sous = [s.strip() for s in m.split(",") if s.strip()]
        if len(sous) > 1 and all(len(s) <= 65 for s in sous):
            items.extend(sous)
        else:
            items.append(m)
    vus = set()
    propres = []
    for it in items:
        it_clean = it.strip(" .;,")
        cle = _cle_concept(it_clean)
        if len(it_clean) >= 2 and cle and cle not in vus:
            vus.add(cle)
            propres.append(it_clean)
        if len(propres) >= max_items:
            break
    return propres


def _frontmatter(type_note: str, tags: list[str], jour: str, extras: dict | None = None) -> str:
    lignes = [
        "---",
        f"type: {type_note}",
        f"tags: [{', '.join(tags)}]",
        f"created: {jour}",
        "status: actif",
    ]
    for k, v in (extras or {}).items():
        if v:
            lignes.append(f"{k}: {v}")
    lignes.append("---")
    return "\n".join(lignes)


def construire_voute_atomique(user, profile: UserProfile) -> list[dict]:
    """Génère la mini-voûte atomique conforme aux consignes Intelligence / modele_voute.py.

    Retourne une liste ordonnée de dicts : `{"chemin": "...", "titre": "...", "categorie": "...", "contenu": "..."}`.
    - `_Hub.md` : vue d'ensemble avec `[[wikiliens]]` uniquement (jamais le détail).
    - `Mon profil Almanak.md` : fiche générale d'identité + liens vers les notes atomiques.
    - `2-Projects/<Projet>.md` : 1 note atomique par projet actif.
    - `3-Casquettes/<Casquette>.md` : 1 note atomique par casquette.
    - `4-Resources/<Concept>.md` : 1 note atomique par passion ou savoir-faire (dédoublonné).
    """
    nom = nom_public_utilisateur(user)
    jour = timezone.localdate().isoformat()
    village = (profile.village or "").strip()
    parrain_nom = nom_public_utilisateur(profile.parrain) if profile.parrain_id else ""

    notes_projets: list[dict] = []
    notes_casquettes: list[dict] = []
    notes_ressources: list[dict] = []
    cles_ressources_vues: set[str] = set()

    # 1. Notes atomiques : Projets actifs -> 2-Projects/
    for proj in _decouper_items(profile.offre_culturelle, max_items=6):
        titre = _nom_fichier_note(proj, "Projet")
        chemin = f"2-Projects/{titre}.md"
        md = "\n".join([
            _frontmatter("projet", ["projet", "almanak"], jour, {"auteur": nom, "village": village}),
            "",
            f"# {titre}",
            "",
            f"Projet actif porté par [[Mon profil Almanak|{nom}]]" + (f" ({village})." if village else "."),
            "",
            "## En bref",
            proj,
            "",
            "## Prochaines étapes",
            "_À compléter._",
            "",
            "## Liens",
            "- [[_Hub|Vue d'ensemble de ma voûte]]",
            "- [[Mon profil Almanak]]",
            "",
        ])
        notes_projets.append({"chemin": chemin, "titre": titre, "categorie": "2-Projects", "contenu": md})

    # 2. Notes atomiques : Casquettes -> 3-Casquettes/
    for casq in profile.casquettes_liste()[:6]:
        titre = _nom_fichier_note(casq, "Casquette")
        chemin = f"3-Casquettes/{titre}.md"
        md = "\n".join([
            _frontmatter("casquette", ["casquette", "almanak"], jour, {"auteur": nom}),
            "",
            f"# {titre}",
            "",
            f"Rôle récurrent de [[Mon profil Almanak|{nom}]] au sein du Néovillage.",
            "",
            "## Projets & activités liés",
            *([f"- [[2-Projects/{p['titre']}|{p['titre']}]]" for p in notes_projets] or ["_À relier au fil du temps._"]),
            "",
            "## Liens",
            "- [[_Hub|Vue d'ensemble de ma voûte]]",
            "",
        ])
        notes_casquettes.append({"chemin": chemin, "titre": titre, "categorie": "3-Casquettes", "contenu": md})

    # 3. Notes atomiques : Passions & Savoir-faire à transmettre -> 4-Resources/ (dédoublonné)
    for passion in _decouper_items(profile.passions, max_items=6):
        cle = _cle_concept(passion)
        if not cle or cle in cles_ressources_vues:
            continue
        cles_ressources_vues.add(cle)
        titre = _nom_fichier_note(passion, "Intérêt")
        chemin = f"4-Resources/{titre}.md"
        md = "\n".join([
            _frontmatter("concept", ["passion", "almanak"], jour, {"auteur": nom}),
            "",
            f"# {titre}",
            "",
            f"Élan et sujet d'intérêt de [[Mon profil Almanak|{nom}]].",
            "",
            "## Notes & pistes",
            passion,
            "",
            "## Liens",
            "- [[_Hub|Vue d'ensemble de ma voûte]]",
            "- [[Mon profil Almanak]]",
            "",
        ])
        notes_ressources.append({"chemin": chemin, "titre": titre, "categorie": "4-Resources", "contenu": md})

    for savoir in _decouper_items(profile.peut_enseigner, max_items=6):
        cle = _cle_concept(savoir)
        if not cle or cle in cles_ressources_vues:
            continue
        cles_ressources_vues.add(cle)
        titre = _nom_fichier_note(savoir, "Savoir-faire")
        chemin = f"4-Resources/{titre}.md"
        md = "\n".join([
            _frontmatter("savoir-faire", ["savoir-faire", "partage", "almanak"], jour, {"auteur": nom}),
            "",
            f"# {titre}",
            "",
            f"Savoir-faire que [[Mon profil Almanak|{nom}]] peut transmettre ou montrer au village.",
            "",
            "## Ce que je peux partager",
            savoir,
            "",
            "## Liens",
            "- [[_Hub|Vue d'ensemble de ma voûte]]",
            "- [[Mon profil Almanak]]",
            "",
        ])
        notes_ressources.append({"chemin": chemin, "titre": titre, "categorie": "4-Resources", "contenu": md})

    # 4. Fiche générale du pionnier : Mon profil Almanak.md
    lignes_profil = [
        _frontmatter("profil", ["profil", "almanak"], jour, {"nom": nom, "village": village, "parrain": parrain_nom}),
        "",
        f"# Mon profil Almanak — {nom}",
        "",
    ]
    sections = [
        ("Village d'attache", village),
        ("Qui je suis", profile.bio_courte),
        ("Expériences de vie", profile.experience),
        ("Réseau de confiance recherché", profile.relations_cherchees or profile.je_cherche),
    ]
    a_contenu = False
    for titre_sec, val in sections:
        val_propre = (val or "").strip()
        if val_propre:
            a_contenu = True
            lignes_profil.extend([f"## {titre_sec}", val_propre, ""])
    if notes_casquettes:
        a_contenu = True
        lignes_profil.append("## Mes casquettes")
        lignes_profil.extend([f"- [[3-Casquettes/{n['titre']}|{n['titre']}]]" for n in notes_casquettes])
        lignes_profil.append("")
    if notes_projets:
        a_contenu = True
        lignes_profil.append("## Mes projets actifs")
        lignes_profil.extend([f"- [[2-Projects/{n['titre']}|{n['titre']}]]" for n in notes_projets])
        lignes_profil.append("")
    if notes_ressources:
        a_contenu = True
        lignes_profil.append("## Passions & savoir-faire")
        lignes_profil.extend([f"- [[4-Resources/{n['titre']}|{n['titre']}]]" for n in notes_ressources])
        lignes_profil.append("")
    if not a_contenu:
        lignes_profil.extend(["_En cours de rédaction avec Alma…_", ""])
    md_profil = "\n".join(lignes_profil)

    # 5. _Hub.md : vue d'ensemble (uniquement des liens, jamais le détail)
    lignes_hub = [
        _frontmatter("hub", ["hub", "almanak"], jour, {"auteur": nom, "village": village}),
        "",
        f"# Voûte de {nom}",
        "",
        "La vue d'ensemble : des liens, jamais le détail.",
        "",
        "- [[Mon profil Almanak]] : fiche générale d'identité et réseau de confiance",
        "- [[CLAUDE]] : règles d'atomisation pour l'IA (une note = une idée)",
        "- [[SKILLS]] : ce que tu peux demander à ton IA",
        "",
        "## Mes projets (`2-Projects/`)",
        *([f"- [[2-Projects/{n['titre']}|{n['titre']}]]" for n in notes_projets] or ["_À compléter._"]),
        "",
        "## Mes casquettes (`3-Casquettes/`)",
        *([f"- [[3-Casquettes/{n['titre']}|{n['titre']}]]" for n in notes_casquettes] or ["_À compléter._"]),
        "",
        "## Passions & savoir-faire (`4-Resources/`)",
        *([f"- [[4-Resources/{n['titre']}|{n['titre']}]]" for n in notes_ressources] or ["_À compléter._"]),
        "",
    ]
    md_hub = "\n".join(lignes_hub)

    return [
        {"chemin": "_Hub.md", "titre": "_Hub.md", "categorie": "Racine", "contenu": md_hub},
        {"chemin": "Mon profil Almanak.md", "titre": "Mon profil Almanak.md", "categorie": "Racine", "contenu": md_profil},
        *notes_projets,
        *notes_casquettes,
        *notes_ressources,
    ]


def construire_voute_markdown(user, profile: UserProfile) -> str:
    """Retourne le contenu Markdown principal `Mon profil Almanak.md` (compatibilité)."""
    notes = construire_voute_atomique(user, profile)
    for n in notes:
        if n["chemin"] == "Mon profil Almanak.md":
            return n["contenu"]
    return notes[0]["contenu"] if notes else ""


def _synchroniser_voute_nextcloud(user, profile: UserProfile, notes: list[dict]) -> bool:
    """Synchronise la fiche générale et les notes atomiques vers Nextcloud sans jamais écraser une note existante."""
    if not profile.nc_username:
        return False
    try:
        from config.nextcloud import VouteAdapter
        adapter = VouteAdapter(profile)
        ok_p = False
        for n in notes:
            chemin = n["chemin"]
            contenu = n["contenu"]
            if chemin == "Mon profil Almanak.md":
                ok_p = bool(adapter.ecrire("Almanak/2-Projects/Mon profil Almanak.md", contenu))
                if profile.voute_initialisee:
                    adapter.ecrire("Almanak/alma-contexte.md", contenu.replace("type: profil", "type: alma-contexte", 1))
            elif chemin == "_Hub.md":
                # Ne jamais écraser un _Hub.md déjà modifié par le pionnier
                if adapter._absent("Almanak/_Hub.md"):
                    adapter.ecrire("Almanak/_Hub.md", contenu)
            else:
                # Notes atomiques (2-Projects/, 3-Casquettes/, 4-Resources/) : création non destructive uniquement
                cible = f"Almanak/{chemin}"
                if adapter._absent(cible):
                    adapter.ecrire(cible, contenu)
        return ok_p
    except Exception as exc:
        logger.warning("Synchro voûte accueil Alma ignorée pour %s : %s", user.username, exc)
        return False


def _serialiser_profil(user, profile: UserProfile) -> dict:
    notes_voute = construire_voute_atomique(user, profile)
    md_profil = next((n["contenu"] for n in notes_voute if n["chemin"] == "Mon profil Almanak.md"), "")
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
        "voute_md": md_profil,
        "voute_notes": notes_voute,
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

    # Construit et synchronise la voûte atomique si Nextcloud relié
    notes_voute = construire_voute_atomique(request.user, profile)
    voute_sync = False
    if etape_id in ("village", "bio", "projets", "passions", "experience", "reseau") or cible_etape >= 8:
        voute_sync = _synchroniser_voute_nextcloud(request.user, profile, notes_voute)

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


@never_cache
@login_required
def telecharger_voute_zip(request):
    """Exporte la mini-voûte atomique du pionnier en .zip prêt pour Obsidian (structure Intelligence)."""
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    nom = nom_public_utilisateur(request.user)
    jour = timezone.localdate().isoformat()
    racine = f"Almanak-{re.sub(r'[^a-zA-Z0-9_-]+', '-', request.user.username).strip('-') or 'pionnier'}"

    notes = construire_voute_atomique(request.user, profile)
    modele = fichiers_modele_voute(nom, jour)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # Notes atomiques + _Hub.md + Mon profil Almanak.md
        for n in notes:
            zf.writestr(f"{racine}/{n['chemin']}", n["contenu"].encode("utf-8"))
        # Règles IA (CLAUDE.md, SKILLS.md) issues du modèle officiel
        for cle_mod in ("CLAUDE.md", "SKILLS.md"):
            if cle_mod in modele:
                zf.writestr(f"{racine}/{cle_mod}", modele[cle_mod].encode("utf-8"))
        # Dossiers complémentaires prêts à l'emploi (1-Inbox & 5-Archives)
        zf.writestr(
            f"{racine}/1-Inbox/_Contexte.md",
            (_frontmatter("contexte", ["inbox", "almanak"], jour) + "\n\n# 1-Inbox\n\nDépose ici tes idées brutes avant de les atomiser avec Alma.\n").encode("utf-8"),
        )
        zf.writestr(
            f"{racine}/5-Archives/_Contexte.md",
            (_frontmatter("contexte", ["archives", "almanak"], jour) + "\n\n# 5-Archives\n\nProjets terminés ou en pause.\n").encode("utf-8"),
        )

    resp = HttpResponse(buf.getvalue(), content_type="application/zip")
    resp["Content-Disposition"] = f'attachment; filename="voute-{racine.lower()}.zip"'
    resp["Cache-Control"] = "private, no-store"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp
