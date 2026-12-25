import json
import logging
import os
import re
import uuid
from collections import Counter
from pathlib import Path

import requests as _http

from django.contrib import messages as flash
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import transaction
from django.db.models import Case, Count, Q, When
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render, redirect
from django.views.decorators.http import require_http_methods

from config.nextcloud import (nouvelles_groupe, sur_la_table, ecrire_dans_voute,
                              creer_voute_pioneer, creer_dossier_dans_voute, deposer_dans_voute,
                              VouteAdapter)
from . import images, medias, medias_prives
from .consentements import (
    a_consentement_publication,
    dernier_consentement_carte,
    dernier_consentement_publication,
    enregistrer_consentement_carte,
    enregistrer_consentement_publication,
)
from .models import (
    CONSENTEMENT_CARTE_TEXTE,
    CONSENTEMENT_CARTE_VERSION,
    CONSENTEMENT_PUBLICATION_TEXTE,
    CONSENTEMENT_PUBLICATION_VERSION,
    ConsentementPublication,
    Conversation,
    Evenement,
    JetonActivationProfil,
    MessageDirect,
    Notification,
    QUESTIONS_QDJ,
    QuestionVedette,
    QuestionVillage,
    ReponseQDJ,
    ResonanceMicroOuvert,
    UserProfile,
    Vouch,
)

logger = logging.getLogger(__name__)

PIONNIER_ROOM = "b5zpbo3j"

QUESTIONS_ONBOARDING = [
    {"etape": 1, "champ": "nom_artiste",        "label": "Comment veux-tu être connu sur Almanak ?",          "aide": "Ton nom d'artiste ou ton prénom public",                        "type": "text",     "max": 100},
    {"etape": 2, "champ": "village",             "label": "Dans quel village ou territoire es-tu enraciné ?",  "aide": "Ex : Sainte-Émélie-de-l'Énergie, Lanaudière",                   "type": "text",     "max": 100},
    {"etape": 3, "champ": "photo",               "label": "Une photo qui te représente",                       "aide": "Visage, en action, ou ce que tu veux — JPEG/PNG/WebP, 5 Mo max", "type": "photo"},
    {"etape": 4, "champ": "bio_courte",          "label": "En quelques mots, qui es-tu ?",                    "aide": "Une ligne, 280 caractères max",                                  "type": "text",     "max": 280},
    {"etape": 5, "champ": "passions",            "label": "Qu'est-ce qui t'anime profondément ?",             "aide": "Tes passions, ce qui te fait sortir du lit le matin",             "type": "textarea"},
    {"etape": 6, "champ": "experience",          "label": "Qu'est-ce que tu fais dans la vie ?",              "aide": "Ton parcours, tes compétences, ce que tu apportes",               "type": "textarea"},
    {"etape": 7, "champ": "relations_cherchees", "label": "Qu'est-ce que tu cherches comme relations ?",      "aide": "Collaborateurs, mentors, clients, amis, partenaires…",            "type": "textarea"},
    {"etape": 8, "champ": "offre_culturelle",    "label": "Ton offre en une phrase",                          "aide": "Ce que tu proposes comme artiste, artisan ou entrepreneur",        "type": "text",     "max": 200},
]


def _profil(user):
    profile, _ = UserProfile.objects.get_or_create(user=user)
    return profile


# Onboarding raccourci du collaborateur : nom, village, photo, bio, offre (30/11/26).
ETAPES_COLLABORATEUR = [1, 2, 3, 4, 8]


def _etapes_onboarding(profile):
    return ETAPES_COLLABORATEUR if profile.is_collaborateur() else [q["etape"] for q in QUESTIONS_ONBOARDING]


NC_BASE = "https://atelier.neovillage.org"



VOUTE_STRUCTURE = ["1-Inbox", "2-Projets", "3-Rôles", "4-Ressources", "5-Archives"]

# Tous les widgets du tableau de bord ; ceux que voit un collaborateur (chantier du 30/11/26).
WIDGETS_TOUS = [
    'micro-ouvert', 'qdj', 'babillard', 'sur-la-table',
    'salon-talk', 'voute', 'pionniers', 'agenda',
    'anniversaires', 'tout-doux-liste', 'escalier',
    'brief-du-jour', 'debrief-du-soir', 'casquettes', 'habitudes', 'calendrier',
    'parvis', 'offre', 'mes-collaborateurs',
]
# Base (Yonathan, 30/11/26) : son Portrait et le dépôt, rien d'autre. Questions et Le Parvis
# restent dans les onglets ; les widgets se débloqueront avec le temps.
WIDGETS_COLLABORATEUR = []


VOUTE_INBOX = "Almanak/1-Inbox"
VOUTE_MEDIAS_MICRO = "Almanak/Micro Ouvert/medias"


def _nom_note_micro_ouvert(rep):
    """« Micro Ouvert — 2026-12-22 — Qu'est-ce qui te garde ici, dans ton village.md » (sans caractères interdits)."""
    titre = re.sub(r'[\\/:*?"<>|#^\[\]]+', '', rep.question_texte or rep.question_id).strip(' .')
    titre = re.sub(r'\s+', ' ', titre)[:70].rstrip(' .') or rep.question_id
    return f"Micro Ouvert — {rep.created.strftime('%Y-%m-%d')} — {titre}.md"


def _ecrire_qdj_dans_voute(user, rep, *, inclure_media=True):
    """Dépose une réponse Micro Ouvert dans 1-Inbox/ de la voûte du membre, pour qu'Alma la trie (Q811).

    La note arrive « à trier » dans 1-Inbox/ ; le média vit dans un dossier stable
    (Almanak/Micro Ouvert/medias/) et la note l'intègre par ![[nom]], lien qui survit au tri.
    Une simple mise à jour des consentements (inclure_media=False) ne recrée jamais une note
    déjà triée hors de l'Inbox. Le média est transféré en flux (sans charger 100 Mo en RAM).
    """
    try:
        profile = user.profile
    except Exception:
        return
    if not profile.nc_username or not profile.voute_initialisee:
        return

    adapter = VouteAdapter(profile)
    date_str = rep.created.strftime('%Y-%m-%d')
    chemin = f"{VOUTE_INBOX}/{_nom_note_micro_ouvert(rep)}"
    if not inclure_media and adapter.lire_contenu(chemin) is None:
        return

    adapter.creer_dossier(VOUTE_INBOX)
    media_ref = ""
    for champ, sorte in (("video", "video"), ("audio", "audio")):
        fichier = getattr(rep, champ)
        if not fichier:
            continue
        ext = os.path.splitext(fichier.name)[1].lower() or (".mp4" if sorte == "video" else ".m4a")
        media_nom = f"{date_str}-{rep.question_id}{ext}"
        if inclure_media:
            try:
                adapter.creer_dossier(VOUTE_MEDIAS_MICRO)
                mime = medias_prives._type_mime_sur(Path(fichier.name), sorte)
                with fichier.open('rb') as flux:
                    if not adapter.deposer(f"{VOUTE_MEDIAS_MICRO}/{media_nom}", flux, mime):
                        continue
            except Exception as exc:
                logger.warning("Copie %s Micro Ouvert vers la voûte impossible (rep=%s) : %s", sorte, rep.pk, exc)
                continue
        media_ref += f"\n![[{media_nom}]]\n"

    # Frontmatter du vault + marqueurs factuels de consentement (CONS-05)
    question = (rep.question_texte or "").replace('"', "'")
    md = f"""---
type: micro-ouvert
tags: [micro-ouvert]
created: {date_str}
status: à trier
question_id: {rep.question_id}
question: "{question}"
publie: {"true" if rep.publie else "false"}
consent_profil: {"true" if rep.consent_profil else "false"}
consent_accueil: {"true" if rep.consent_accueil else "false"}
---

# {rep.question_texte}

"""
    if rep.citation:
        md += f"> « {rep.citation} »\n\n"
    if rep.corps:
        md += rep.corps.strip() + "\n"
    md += media_ref
    adapter.ecrire(chemin, md)


def _profil_vers_md(profile) -> str:
    """Génère le contenu Markdown du profil d'un pionnier pour sa voûte."""
    from django.utils.timezone import localdate
    aujourd_hui = localdate().isoformat()
    lignes = [
        "---",
        "type: profil",
        f"created: {aujourd_hui}",
        "status: actif",
        "---",
        "",
        f"# Mon profil Almanak",
        "",
    ]
    champs = [
        ("nom_artiste",        "Nom"),
        ("village",            "Village"),
        ("bio_courte",         "Bio"),
        ("passions",           "Passions"),
        ("experience",         "Expérience"),
        ("relations_cherchees","Relations cherchées"),
        ("offre_culturelle",   "Offre"),
    ]
    for attr, label in champs:
        valeur = (getattr(profile, attr, "") or "").strip()
        if valeur:
            lignes.append(f"**{label}** : {valeur}")
            lignes.append("")
    return "\n".join(lignes)


def _ecrire_alma_contexte(user):
    """Met à jour alma-contexte.md dans la voûte — mémoire persistante d'Alma pour ce pionnier."""
    try:
        profile = user.profile
    except Exception:
        return
    if not profile.nc_username or not profile.voute_initialisee:
        return
    from django.utils.timezone import localdate
    from profiles.models import Vouch, ReponseQDJ
    aujourd_hui = localdate().isoformat()
    nb_vouches = Vouch.objects.filter(cible=user).count()
    reponses = list(
        ReponseQDJ.objects.filter(user=user, publie=True)
        .values_list('question_id', 'citation', 'consent_profil', 'consent_accueil')[:10]
    )

    md = f"""---
type: alma-contexte
mis_a_jour: {aujourd_hui}
---

# Contexte Alma — {profile.nom_artiste or user.username}

## Identité
- **Nom** : {profile.nom_artiste or user.username}
- **Village** : {profile.village or '—'}
- **Bio** : {profile.bio_courte or '—'}

## Ce qu'il/elle est
- **Casquettes** : {profile.casquettes or '—'}
- **Spécialités** : {profile.specialites or '—'}
- **Peut enseigner** : {profile.peut_enseigner or '—'}

## Ce qu'il/elle cherche
{profile.je_cherche or profile.relations_cherchees or '—'}

## Ce qu'il/elle offre
{profile.offre_culturelle or '—'}

## Ce qui l'anime
{profile.passions or '—'}

## Son parcours
{profile.experience or '—'}

## Indicateurs de présence
- Garants : {nb_vouches}
- Réponses QDJ publiées : {len(reponses)}

## Réponses aux Questions du jour
"""
    for qid, citation, consent_profil, consent_accueil in reponses:
        if citation:
            suffixe = "" if (consent_profil or consent_accueil) else " *(privé)*"
            md += f"- **{qid}**{suffixe} : « {citation} »\n"

    adapter = VouteAdapter(profile)
    adapter.creer_dossier("Almanak")
    # Collaborateur : sa mémoire d'Alma est lisible sous un nom clair (voûte allégée, 30/11/26).
    chemin = "Almanak/Ce qu'Alma sait de moi.md" if profile.is_collaborateur() else "Almanak/alma-contexte.md"
    adapter.ecrire(chemin, md)


def _lien_sur(lien):
    """Un lien de profil affichable : un objet dont l'adresse est http(s), rien d'autre."""
    from urllib.parse import urlsplit
    if not isinstance(lien, dict):
        return False
    url = lien.get("url")
    if not isinstance(url, str) or any(ord(c) <= 32 for c in url):
        return False
    try:
        morceaux = urlsplit(url)
        return morceaux.scheme in ("http", "https") and bool(morceaux.hostname)
    except ValueError:
        return False


def _liste_json(request, champ, actuelle):
    """La liste envoyée par le formulaire ; absente ou illisible, on garde l'actuelle."""
    try:
        valeur = json.loads(request.POST[champ])
    except (KeyError, ValueError):
        return actuelle
    if not isinstance(valeur, list):
        return actuelle
    return [v for v in valeur if isinstance(v, dict)]


def _notifier(destinataires, type_notif, texte, lien=""):
    Notification.objects.bulk_create([
        Notification(user=u, type=type_notif, texte=texte, lien=lien)
        for u in destinataires
    ])


def notifier_nouveau_pionnier(nouveau_user):
    profile = UserProfile.objects.filter(user=nouveau_user).first()
    nom = (profile.nom_artiste if profile and profile.nom_artiste
           else nouveau_user.first_name or nouveau_user.username)
    village = f" de {profile.village}" if profile and profile.village else ""
    texte = f"{nom}{village} a rejoint le réseau."
    lien = f"/p/{nouveau_user.username}/"
    autres = User.objects.exclude(pk=nouveau_user.pk).filter(is_active=True)
    Notification.objects.bulk_create([
        Notification(user=u, type=Notification.NOUVEAU_PIONNIER, texte=texte, lien=lien)
        for u in autres
    ])


@login_required
def profil(request):
    from django.conf import settings as _settings
    from django.core.exceptions import ValidationError as _ValidationError
    from django.core.validators import validate_email as _validate_email
    from django.utils import timezone as _tz
    from .inscription import identite_village

    profile = _profil(request.user)
    profile.derniere_activite = _tz.now()
    profile.save(update_fields=['derniere_activite'])

    if request.method == "POST" and request.POST.get("action") == "fiche_personnelle":
        prenom = request.POST.get("prenom", "").strip()[:60]
        nom_complet = request.POST.get("nom_complet", "").strip()[:120]
        village = request.POST.get("village", "").strip()[:100]
        courriel = request.POST.get("courriel", "").strip()[:254]
        qui_suis_je = request.POST.get("qui_suis_je", "").strip()[:600]
        voulu_carte = request.POST.get("consent_carte") == "1"
        photo = request.FILES.get("photo")

        if not prenom:
            flash.error(request, "Ton prénom est requis.")
            return redirect("/profil/")
        if not courriel and request.user.email:
            flash.error(request, "Ton adresse courriel est requise.")
            return redirect("/profil/")
        if courriel:
            try:
                _validate_email(courriel)
            except _ValidationError:
                flash.error(request, "Cette adresse courriel ne semble pas valide.")
                return redirect("/profil/")
            if User.objects.filter(email__iexact=courriel).exclude(pk=request.user.pk).exists():
                flash.error(request, "Ce courriel est déjà lié à un autre compte.")
                return redirect("/profil/")

        image_propre = None
        if photo:
            image_propre, err_img = images.preparer_image(photo, max_mo=5)
            if err_img:
                flash.error(request, err_img)
                return redirect("/profil/")

        request.user.first_name = prenom
        request.user.last_name = nom_complet
        request.user.email = courriel
        request.user.save(update_fields=["first_name", "last_name", "email"])

        from config.geocodage import resoudre_coordonnees_village

        ancien_consent_carte = bool(profile.consent_carte)
        consent_carte_effectif = bool(voulu_carte and village)
        if voulu_carte and not village:
            flash.error(
                request,
                "Indique ton village ou ta ville d'attache pour afficher ta fiche sur la carte NeoVillage.",
            )

        profile.nom_artiste = prenom
        profile.village = village
        profile.bio_courte = qui_suis_je
        from .fetes import appliquer_saisie_fete
        erreur_fete = appliquer_saisie_fete(request, profile)
        if erreur_fete:
            flash.error(request, erreur_fete)
        if consent_carte_effectif:
            coords = resoudre_coordonnees_village(village)
            profile.lat, profile.lon = coords if coords else (None, None)
        else:
            profile.lat = None
            profile.lon = None
        if profile.onboarding_etape < 1:
            profile.onboarding_etape = 1
        champs_maj = ["nom_artiste", "village", "bio_courte", "lat", "lon", "onboarding_etape",
                      "fete_jour", "fete_mois", "fete_publique"]
        if image_propre is not None:
            try:
                images.remplacer_image_champ(
                    profile,
                    "photo",
                    image_propre,
                    update_fields=["photo", *champs_maj],
                )
            except Exception:
                logger.exception("Erreur lors de la sauvegarde de la photo de profil")
                flash.error(request, "Erreur lors de la sauvegarde de la photo.")
                return redirect("/profil/")
        else:
            profile.save(update_fields=champs_maj)

        if consent_carte_effectif != ancien_consent_carte:
            enregistrer_consentement_carte(
                request.user,
                accorde=consent_carte_effectif,
                source=ConsentementPublication.SOURCE_FICHE_CARTE,
            )

        flash.success(request, "Ta fiche personnelle est enregistrée ✦")
        return redirect("/profil/")

    ui_simplifiee = bool(getattr(_settings, "MICRO_OUVERT_UI_SIMPLIFIEE", False))
    mes_contributions = list(
        ReponseQDJ.objects.filter(user=request.user).order_by("-created")[:12]
    )
    from .fetes import fetes_a_venir, voeux_recus_aujourdhui
    if ui_simplifiee:
        est_accredite = profile.est_autonome()
        nb_vouches = Vouch.objects.filter(cible=request.user).count()
        nb_sur_neovillage = sum(1 for r in mes_contributions if r.publie and r.consent_accueil)
        return render(request, "profil.html", {
            "profile": profile,
            "est_collaborateur": profile.is_collaborateur(),
            "est_accredite": est_accredite,
            "nb_vouches": nb_vouches,
            "nb_sur_neovillage": nb_sur_neovillage,
            "consentement_pub_actif": a_consentement_publication(request.user),
            "lien_neovillage_micro": "https://neovillage.org/accueil/#visages",
            "affichage_identite": identite_village(request.user),
            "prenom_fiche": profile.nom_artiste or request.user.first_name or request.user.username,
            "mes_contributions": mes_contributions,
            "fetes": fetes_a_venir(request.user),
            "voeux_recus": voeux_recus_aujourdhui(request.user),
        })

    pionniers_recents = (
        UserProfile.objects
        .filter(onboarding_etape__gte=1)
        .exclude(user=request.user)
        .select_related("user")
        .order_by("-id")[:6]
    )
    widgets_caches = [w.strip() for w in profile.widgets_caches.split(',') if w.strip()]
    from .collaborateurs import derniers_messages_parvis, mes_collaborateurs
    from .models import OffreCulturelle
    est_collaborateur = profile.is_collaborateur()
    if est_collaborateur:
        # Filtre côté serveur : un collaborateur n'a que ses widgets, quels que soient ses réglages.
        widgets_caches = [w for w in WIDGETS_TOUS if w not in WIDGETS_COLLABORATEUR]
    hud_data = profile.hud()
    return render(request, "profil.html", {
        "profile": profile,
        "est_collaborateur": est_collaborateur,
        "affichage_identite": identite_village(request.user),
        "prenom_fiche": profile.nom_artiste or request.user.first_name or request.user.username,
        "mes_contributions": mes_contributions,
        "parvis_msgs": derniers_messages_parvis() if 'parvis' not in widgets_caches else [],
        "mes_offres": OffreCulturelle.objects.filter(user=request.user)[:3],
        "mes_depots": (OffreCulturelle.objects.filter(user=request.user).prefetch_related("fichiers")[:12]
                       if est_collaborateur else []),
        "depot_brouillon": request.session.get("depot_brouillon", {}),
        "depot_autonome": profile.est_autonome(),
        "mes_collaborateurs": None if est_collaborateur else mes_collaborateurs(request.user),
        "voute_dossiers": ["1-Inbox"] if est_collaborateur else VOUTE_STRUCTURE,
        "pionniers_recents": pionniers_recents,
        "sur_la_table": sur_la_table(),
        "nouvelles_groupe": None if est_collaborateur else nouvelles_groupe(PIONNIER_ROOM),
        "talk_room_lien": f"{NC_BASE}/call/{PIONNIER_ROOM}",
        "widgets_caches": widgets_caches,
        "hud_data": hud_data,
        "fetes": fetes_a_venir(request.user) if 'anniversaires' not in widgets_caches else [],
        "voeux_recus": voeux_recus_aujourdhui(request.user),
    })


@login_required
def onboarding(request):
    profile = _profil(request.user)

    if request.method == "POST":
        etape_post = int(request.POST.get("etape", 0))
        question = next((q for q in QUESTIONS_ONBOARDING if q["etape"] == etape_post), None)

        if question and question["type"] != "photo":
            champ = question["champ"]
            valeur = request.POST.get(champ, "").strip()
            max_len = question.get("max")
            if max_len:
                valeur = valeur[:max_len]
            if champ == "village" and valeur != profile.village:
                from config.geocodage import geolocaliser
                coords = geolocaliser(valeur)
                profile.lat, profile.lon = coords if coords else (None, None)
            setattr(profile, champ, valeur)

        if profile.onboarding_etape < etape_post:
            profile.onboarding_etape = etape_post
        profile.save()

        etapes = _etapes_onboarding(profile)
        suivantes = [e for e in etapes if e > etape_post]
        if not suivantes:
            if profile.is_collaborateur():
                # Voûte allégée : pas de 2-Projets ; Alma garde le Portrait dans sa mémoire.
                _ecrire_alma_contexte(request.user)
            elif profile.nc_username:
                contenu = _profil_vers_md(profile)
                VouteAdapter(profile).ecrire("Almanak/2-Projets/Mon profil Almanak.md", contenu)
            from config.twenty import synchroniser_pionnier, COMPLETE
            synchroniser_pionnier(request.user, COMPLETE)
            if profile.is_collaborateur():
                flash.success(request, "Ton Portrait est prêt. Tu peux l'enrichir en tout temps.")
                return redirect(f"/p/{request.user.username}/")
            return redirect("/bienvenue/")
        return redirect(f"/onboarding/?etape={suivantes[0]}")

    # GET : naviguer à une étape précise ou reprendre là où on en était
    etapes = _etapes_onboarding(profile)
    defaut = next((e for e in etapes if e > profile.onboarding_etape), etapes[0])
    try:
        etape = int(request.GET.get("etape", defaut))
    except ValueError:
        etape = defaut
    if etape not in etapes:
        etape = next((e for e in etapes if e >= etape), etapes[-1])
    question = next((q for q in QUESTIONS_ONBOARDING if q["etape"] == etape), None)
    rang = etapes.index(etape)

    return render(request, "onboarding.html", {
        "question": question,
        "profile": profile,
        "etape": etape,
        "nb_questions": len(etapes),
        "progression": int(rang / len(etapes) * 100),
        "numero": rang + 1,
        "etape_suivante": etapes[rang + 1] if rang + 1 < len(etapes) else etape + 1,
        "etape_precedente": etapes[rang - 1] if rang > 0 else None,
        "valeur_courante": getattr(profile, question["champ"], "") if question["type"] != "photo" else "",
    })


def profil_public(request, username):
    pionnier = get_object_or_404(User, username=username)
    est_moi = request.user.is_authenticated and request.user == pionnier
    if not pionnier.is_active:
        raise Http404("Ce compte n'est pas actif.")
    if not est_moi and JetonActivationProfil.objects.filter(user=pionnier, utilise_le__isnull=True).exists():
        raise Http404("Profil en attente d'activation par son participant.")
    profil_obj = _profil(pionnier)
    talk_salon = f"{NC_BASE}/call/{PIONNIER_ROOM}"
    nc_server = profil_obj.nc_server or "atelier.neovillage.org"
    talk_dm = (
        f"https://{nc_server}/apps/spreed/?callUser={profil_obj.nc_username}"
        if profil_obj.nc_username else None
    )
    # Passions comme liste de tags (séparées par virgule ou retour à la ligne)
    import re as _re
    passions_tags = []
    if profil_obj.passions:
        raw = profil_obj.passions.strip()
        passions_tags = [t.strip() for t in _re.split(r'[,\n]', raw) if t.strip()][:10]

    casquettes_tags = profil_obj.casquettes_liste()
    specialites_tags = profil_obj.specialites_liste()
    # Autres pionniers du même village
    meme_village = []
    if profil_obj.village:
        meme_village = (
            UserProfile.objects
            .filter(village__iexact=profil_obj.village)
            .exclude(user=pionnier)
            .select_related("user")
            .order_by("-id")[:4]
        )
    # Vouches (garants + témoignages vivants : écrit, vocal, vidéo, mots-clés)
    from .toile import (
        LIENS_RECONNAISSANCE,
        QUALITES_RECONNAISSANCE,
        cle_mot_cle,
        decouper_passions_profil,
    )
    vouches_qs = Vouch.objects.filter(cible=pionnier, source__is_active=True).select_related("source__profile")
    vouches = list(vouches_qs[:12])
    nb_vouches = vouches_qs.count()
    temoignages_qs = vouches_qs.filter(
        Q(message__gt="") | Q(audio__gt="") | Q(video__gt="") | ~Q(mots_cles=[])
    )
    if not est_moi:
        temoignages_qs = temoignages_qs.filter(masque_par_cible=False)
    vouches_temoignages = list(temoignages_qs[:16])
    vouches_avec_message = [v for v in vouches_temoignages if not v.masque_par_cible][:8]
    # Mots de fête épinglés par la personne elle-même (Q817)
    from .models import VoeuFete
    mots_de_fete = (VoeuFete.objects.filter(cible=pionnier, epingle=True, source__is_active=True)
                    .select_related("source__profile").order_by("-annee", "-created")[:6])
    mon_vouch = None
    est_pionnier_visiteur = False
    mes_passions_cles = set()
    if request.user.is_authenticated:
        profil_visiteur = _profil(request.user)
        est_pionnier_visiteur = not profil_visiteur.is_collaborateur()
        mes_passions_cles = {
            cle_mot_cle(t) for t in decouper_passions_profil(profil_visiteur, inclure_specialites=False, max_items=30)
        }
        if not est_moi:
            mon_vouch = Vouch.objects.filter(source=request.user, cible=pionnier).first()
    j_ai_vouche = mon_vouch is not None
    progression = profil_obj.progression_vouch()
    progression["anneaux_remplis"] = range(min(progression["nb"], progression["seuil"]))
    progression["anneaux_vides"] = range(max(0, progression["seuil"] - progression["nb"]))
    passions_avec_etat = [
        {"label": t, "partagee": cle_mot_cle(t) in mes_passions_cles}
        for t in passions_tags
    ]
    # Réponses QDJ publiées (toutes, pour la section Questions du jour)
    reponses_qdj = (
        ReponseQDJ.objects
        .filter(user=pionnier, publie=True, consent_profil=True)
        .order_by('-created')[:5]
    )
    # Micro Ouvert — audio et vidéo avec consent_profil (widget vedette du profil)
    micro_ouvert = (
        ReponseQDJ.objects
        .filter(user=pionnier, publie=True, consent_profil=True)
        .exclude(audio='', video='')
        .order_by('-created')[:6]
    )
    pourcentage = profil_obj.pourcentage_profil()
    # Prochaine étape suggérée pour compléter le profil (visible uniquement pour est_moi)
    prochaine_etape = None
    if est_moi and pourcentage < 100:
        if not profil_obj.photo:
            prochaine_etape = ("photo", "Ajoute une photo de profil")
        elif not profil_obj.photo_action:
            prochaine_etape = ("photo_action", "Ajoute une photo « en action »")
        elif not profil_obj.bio_courte:
            prochaine_etape = ("bio", "Raconte ton parcours en quelques mots")
        elif not profil_obj.casquettes:
            prochaine_etape = ("casquettes", "Quels rôles portes-tu dans la vie ?")
        elif not profil_obj.specialites:
            prochaine_etape = ("specialites", "Quelles sont tes spécialités ?")
        elif not profil_obj.passions:
            prochaine_etape = ("passions", "Qu'est-ce qui t'anime ?")
        elif not profil_obj.offre_culturelle:
            prochaine_etape = ("offre", "Dis en une phrase ce que tu apportes")
    peut_enseigner_tags = profil_obj.peut_enseigner_liste()
    from .models import OffreCulturelle
    offres = [o for o in OffreCulturelle.objects.filter(user=pionnier, publie=True)
              if o.visible_sur_portrait()][:6]
    peut_ecrire = (request.user.is_authenticated and not est_moi
                   and _profil(request.user).peut_ecrire_a(pionnier))
    if not peut_ecrire:
        talk_dm = None
    og_title = profil_obj.nom_artiste or pionnier.username
    og_description = profil_obj.bio_courte or profil_obj.offre_culturelle or f"Pionnier du réseau Almanak — {profil_obj.village or 'Québec'}"
    og_image = request.build_absolute_uri(profil_obj.photo.url) if profil_obj.photo else ""

    # Carousel bas : sources actives (par défaut tout si non configuré)
    sources = profil_obj.carrousel_sources or ["liens", "photos", "qdj"]
    from .inscription import identite_village

    reponses_publiques_nv = list(
        ReponseQDJ.objects.filter(user=pionnier, publie=True, consent_profil=True)
        .order_by("-created", "-id")[:20]
    )
    vignette_avatar_public = ""
    for rep_v in reponses_publiques_nv:
        if rep_v.video and rep_v.thumbnail:
            vignette_avatar_public = rep_v.thumbnail.url
            break

    parrain_public = profil_obj.parrain
    if parrain_public and (
        not parrain_public.is_active
        or JetonActivationProfil.objects.filter(user=parrain_public, utilise_le__isnull=True).exists()
    ):
        parrain_public = None

    return render(request, "profil_public.html", {
        "pionnier": pionnier,
        "profil": profil_obj,
        "identite_publique": identite_village(pionnier),
        "reponses_publiques_nv": reponses_publiques_nv,
        "vignette_avatar_public": vignette_avatar_public,
        "est_moi": est_moi,
        "est_connecte": request.user.is_authenticated,
        "talk_salon": talk_salon,
        "talk_dm": talk_dm,
        "peut_ecrire": peut_ecrire,
        "offres": offres,
        "est_collaborateur": profil_obj.is_collaborateur(),
        "parrain": parrain_public,
        "passions_tags": passions_tags,
        "casquettes_tags": casquettes_tags,
        "specialites_tags": specialites_tags,
        "peut_enseigner_tags": peut_enseigner_tags,
        "engagements": profil_obj.engagements or [],
        "liens": [l for l in (profil_obj.liens or []) if _lien_sur(l)],
        "photos_carrousel": profil_obj.photos_carrousel or [],
        "carrousel_sources": sources,
        "hud": profil_obj.hud(public=True),
        "meme_village": meme_village,
        "vouches": vouches,
        "vouches_avec_message": vouches_avec_message,
        "vouches_temoignages": vouches_temoignages,
        "mon_vouch": mon_vouch,
        "est_pionnier_visiteur": est_pionnier_visiteur,
        "progression_vouch": progression,
        "qualites_reconnaissance": QUALITES_RECONNAISSANCE,
        "liens_reconnaissance": LIENS_RECONNAISSANCE,
        "passions_avec_etat": passions_avec_etat,
        "prenom_public": profil_obj.nom_artiste or pionnier.first_name or pionnier.username,
        "mots_de_fete": mots_de_fete,
        "nb_vouches": nb_vouches,
        "j_ai_vouche": j_ai_vouche,
        "reponses_qdj": reponses_qdj,
        "micro_ouvert": micro_ouvert,
        "pourcentage": pourcentage,
        "prochaine_etape": prochaine_etape,
        "og_title": og_title,
        "og_description": og_description,
        "og_image": og_image,
    })


@login_required
@require_http_methods(["POST"])
def api_photo_upload(request):
    if "photo" not in request.FILES:
        return JsonResponse({"erreur": "Aucune photo"}, status=400)

    image_propre, erreur = images.preparer_image(request.FILES["photo"], max_mo=5)
    if erreur:
        return JsonResponse({"erreur": erreur}, status=400)

    profile = _profil(request.user)
    try:
        images.remplacer_image_champ(profile, "photo", image_propre, update_fields=["photo"])
    except Exception:
        logger.exception("Erreur lors de la sauvegarde de la photo de profil")
        return JsonResponse({"erreur": "Erreur lors de la sauvegarde."}, status=500)

    return JsonResponse({"ok": True, "url": profile.photo.url})


@login_required
@require_http_methods(["POST"])
def api_photo_action_upload(request):
    if "photo_action" not in request.FILES:
        return JsonResponse({"erreur": "Aucune photo"}, status=400)

    image_propre, erreur = images.preparer_image(request.FILES["photo_action"], max_mo=5)
    if erreur:
        return JsonResponse({"erreur": erreur}, status=400)

    profile = _profil(request.user)
    try:
        images.remplacer_image_champ(profile, "photo_action", image_propre, update_fields=["photo_action"])
    except Exception:
        logger.exception("Erreur lors de la sauvegarde de la photo en action")
        return JsonResponse({"erreur": "Erreur lors de la sauvegarde."}, status=500)
    return JsonResponse({"ok": True, "url": profile.photo_action.url})


@login_required
@require_http_methods(["POST"])
def api_banniere_upload(request):
    if "banniere" not in request.FILES:
        return JsonResponse({"erreur": "Aucune image"}, status=400)

    image_propre, erreur = images.preparer_image(request.FILES["banniere"], max_mo=8)
    if erreur:
        return JsonResponse({"erreur": erreur}, status=400)

    profile = _profil(request.user)
    try:
        images.remplacer_image_champ(profile, "photo_banniere", image_propre, update_fields=["photo_banniere"])
    except Exception:
        logger.exception("Erreur lors de la sauvegarde de la bannière")
        return JsonResponse({"erreur": "Erreur lors de la sauvegarde."}, status=500)

    return JsonResponse({"ok": True, "url": profile.photo_banniere.url})


@login_required
@require_http_methods(["POST"])
def api_carrousel_photo_upload(request):
    if "photo" not in request.FILES:
        return JsonResponse({"erreur": "Aucune photo"}, status=400)

    image_propre, erreur = images.preparer_image(request.FILES["photo"], max_mo=8)
    if erreur:
        return JsonResponse({"erreur": erreur}, status=400)

    from django.core.files.storage import default_storage
    nom = f"carrousel/{request.user.username}/{image_propre.name}"
    try:
        chemin = default_storage.save(nom, image_propre)
    except Exception:
        logger.exception("Erreur lors de la sauvegarde de la photo carrousel")
        return JsonResponse({"erreur": "Erreur lors de la sauvegarde."}, status=500)
    url = default_storage.url(chemin)
    label = request.POST.get("label", "").strip()[:80]
    profile = _profil(request.user)
    photos = list(profile.photos_carrousel or [])
    photos.append({"url": url, "label": label})
    profile.photos_carrousel = photos
    try:
        profile.save(update_fields=["photos_carrousel"])
    except Exception:
        try:
            default_storage.delete(chemin)
        except Exception:
            logger.exception("Nettoyage impossible du fichier orphelin %s", chemin)
        logger.exception("Erreur lors de la sauvegarde de la photo carrousel")
        return JsonResponse({"erreur": "Erreur lors de la sauvegarde."}, status=500)
    return JsonResponse({"ok": True, "url": url, "label": label, "index": len(photos) - 1})


@login_required
@require_http_methods(["POST"])
def api_carrousel_photo_supprimer(request, index):
    profile = _profil(request.user)
    photos = list(profile.photos_carrousel or [])
    if 0 <= index < len(photos):
        from django.core.files.storage import default_storage
        url = photos[index].get("url", "")
        # Supprimer le fichier si c'est un chemin local
        if url.startswith("/media/"):
            chemin = url.removeprefix("/media/")
            if default_storage.exists(chemin):
                default_storage.delete(chemin)
        photos.pop(index)
        profile.photos_carrousel = photos
        profile.save(update_fields=["photos_carrousel"])
    return JsonResponse({"ok": True})


@login_required
def notifications(request):
    notifs = Notification.objects.filter(user=request.user).order_by('-created')[:50]
    # Marquer toutes comme lues à la visite
    Notification.objects.filter(user=request.user, lu=False).update(lu=True)
    return render(request, "notifications.html", {"notifs": notifs})


@login_required
@require_http_methods(["POST"])
def api_notifs_lues(request):
    Notification.objects.filter(user=request.user, lu=False).update(lu=True)
    return JsonResponse({"ok": True})


@login_required
@require_http_methods(["POST"])
def api_vouch(request, username):
    """Un pionnier reconnaît un membre (garant) et peut lui laisser un témoignage écrit, vocal ou vidéo."""
    from .toile import parser_mots_cles

    profil_source = _profil(request.user)
    if profil_source.is_collaborateur():
        return JsonResponse(
            {"erreur": "Le vouch et les témoignages de garant sont réservés aux pionniers."},
            status=403,
        )
    cible = get_object_or_404(User, username=username, is_active=True)
    if cible == request.user:
        return JsonResponse({"erreur": "Tu ne peux pas te voucher toi-même."}, status=400)

    # Lire champs depuis JSON ou FormData
    payload = {}
    if request.content_type and "application/json" in request.content_type:
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            payload = {}
    else:
        payload = request.POST

    lien = str(payload.get("lien") or "").strip()[:80]
    message = str(payload.get("message") or "").strip()[:360]
    if "mots_cles" in payload:
        mots_cles = parser_mots_cles(payload.get("mots_cles"), max_items=5)
    elif hasattr(request.POST, "getlist") and request.POST.getlist("mots_cles"):
        mots_cles = parser_mots_cles(request.POST.getlist("mots_cles"), max_items=5)
    else:
        mots_cles = None

    fichier_video = request.FILES.get("video")
    fichier_audio = request.FILES.get("audio")
    fichier_thumb = request.FILES.get("thumbnail")

    video_propre = None
    audio_propre = None
    thumb_propre = None
    try:
        if fichier_video:
            video_propre, err_v = medias.preparer_video(fichier_video)
            if err_v:
                return JsonResponse({"erreur": err_v}, status=400)
        if fichier_audio:
            audio_propre, err_a = medias.preparer_audio(fichier_audio)
            if err_a:
                return JsonResponse({"erreur": err_a}, status=400)
        if fichier_thumb:
            thumb_propre = medias.vignette_propre(fichier_thumb)

        vouch, created = Vouch.objects.get_or_create(source=request.user, cible=cible)
        avait_temoignage = vouch.a_temoignage()
        champs_maj = []

        if "lien" in payload:
            vouch.lien = lien
            champs_maj.append("lien")
        if "message" in payload:
            vouch.message = message
            champs_maj.append("message")
        if mots_cles is not None:
            vouch.mots_cles = mots_cles
            champs_maj.append("mots_cles")
        if video_propre is not None:
            vouch.video.save(video_propre.name, video_propre, save=False)
            champs_maj.append("video")
            if vouch.audio:
                vouch.audio = ""
                champs_maj.append("audio")
        elif audio_propre is not None:
            vouch.audio.save(audio_propre.name, audio_propre, save=False)
            champs_maj.append("audio")
            if vouch.video:
                vouch.video = ""
                champs_maj.append("video")
        if thumb_propre is not None:
            vouch.thumbnail.save(thumb_propre.name, thumb_propre, save=False)
            champs_maj.append("thumbnail")

        if champs_maj:
            vouch.save(update_fields=list(dict.fromkeys(champs_maj)))
    finally:
        if video_propre is not None:
            video_propre.nettoyer()
        if audio_propre is not None:
            audio_propre.nettoyer()

    nb = Vouch.objects.filter(cible=cible).count()
    seuil = UserProfile.SEUIL_VOUCHES_INITIATION
    nom = profil_source.nom_artiste or request.user.first_name or request.user.username
    village = f" de {profil_source.village}" if profil_source.village else ""

    if created or (not avait_temoignage and vouch.a_temoignage()):
        if vouch.video:
            nature = "une courte vidéo de reconnaissance"
        elif vouch.audio:
            nature = "un témoignage vocal"
        elif vouch.message:
            nature = "un mot de confiance"
        else:
            nature = ""
        if nature:
            texte = f"{nom}{village} te reconnaît et t'a laissé {nature} sur ton portrait !"
            lien_notif = f"/p/{cible.username}/#reconnaissances"
        else:
            texte = f"{nom}{village} a confirmé sa confiance en toi ({nb}/{seuil} garants)."
            lien_notif = f"/p/{request.user.username}/"
        Notification.objects.create(
            user=cible,
            type=Notification.NOUVEAU_PIONNIER,
            texte=texte[:255],
            lien=lien_notif,
        )

    if created and nb == seuil:
        Notification.objects.create(
            user=cible,
            type=Notification.INITIATION,
            texte=f"🎉 Bravo ! Tu as réuni {seuil} garants de confiance : te voilà Membre en règle du Néovillage !",
            lien=f"/p/{cible.username}/#reconnaissances",
        )

    return JsonResponse({
        "ok": True,
        "cree": created,
        "vouch_id": vouch.pk,
        "nb_vouches": nb,
        "seuil_vouches": seuil,
        "en_regle": nb >= seuil,
        "lien": vouch.lien,
        "message": vouch.message,
        "mots_cles": vouch.mots_cles,
        "audio_url": vouch.audio_url,
        "video_url": vouch.video_url,
        "thumbnail_url": vouch.thumbnail_url,
    })


@login_required
@require_http_methods(["POST"])
def api_unvouch(request, username):
    if _profil(request.user).is_collaborateur():
        return JsonResponse({"erreur": "Action réservée aux pionniers."}, status=403)
    cible = get_object_or_404(User, username=username)
    Vouch.objects.filter(source=request.user, cible=cible).delete()
    nb = Vouch.objects.filter(cible=cible).count()
    return JsonResponse({"ok": True, "nb_vouches": nb})


@login_required
@require_http_methods(["POST"])
def api_vouch_masquer(request, pk):
    """Permet à la personne concernée de masquer ou réafficher un témoignage sur son portrait."""
    vouch = get_object_or_404(Vouch, pk=pk)
    if vouch.cible_id != request.user.pk:
        return JsonResponse(
            {"erreur": "Seule la personne concernée peut masquer ou réafficher ce témoignage."},
            status=403,
        )
    valeur = None
    if request.content_type and "application/json" in request.content_type:
        try:
            data = json.loads(request.body.decode("utf-8") or "{}")
            if "masque" in data:
                valeur = bool(data["masque"])
        except (ValueError, UnicodeDecodeError):
            pass
    elif "masque" in request.POST:
        valeur = request.POST.get("masque") in ("1", "true", "True", "oui")

    vouch.masque_par_cible = (not vouch.masque_par_cible) if valeur is None else valeur
    vouch.save(update_fields=["masque_par_cible"])
    return JsonResponse({"ok": True, "masque": vouch.masque_par_cible})


def vouch_media(request, pk, kind):
    """Diffuse de façon sûre la vidéo, l'audio ou la vignette d'un témoignage Vouch."""
    vouch = get_object_or_404(Vouch.objects.select_related("source", "cible"), pk=pk)
    return medias_prives.servir_media_vouch(request, vouch, kind)


@login_required
@require_http_methods(["POST"])
def api_fete(request, username):
    """Écrire un mot de fête (22/12/26). Il s'ouvre le jour de la fête : avant, pas d'avis."""
    from .fetes import annee_de_la_fete, est_sa_fete
    from .models import VoeuFete
    cible = get_object_or_404(User, username=username, is_active=True)
    if cible == request.user:
        return JsonResponse({"erreur": "On ne s'écrit pas son propre mot de fête."}, status=400)
    profil_cible = _profil(cible)
    if not profil_cible.fete_mois:
        return JsonResponse({"erreur": "Cette personne garde sa date pour elle."}, status=400)
    message = request.POST.get("message", "").strip()[:280]
    if not message:
        return JsonResponse({"erreur": "Un mot, même court."}, status=400)
    voeu, cree = VoeuFete.objects.get_or_create(
        source=request.user, cible=cible, annee=annee_de_la_fete(profil_cible),
        defaults={"message": message},
    )
    if not cree:
        return JsonResponse({"erreur": "Ton mot est déjà parti."}, status=400)
    if est_sa_fete(profil_cible):
        profil_source = _profil(request.user)
        nom = profil_source.nom_artiste or request.user.first_name or request.user.username
        Notification.objects.create(
            user=cible, type=Notification.FETE,
            texte=f"{nom} t'a écrit un mot de fête.", lien="/profil/#widget-fetes",
        )
    return JsonResponse({"ok": True})

@login_required
@require_http_methods(["POST"])
def api_fete_epingler(request, pk):
    """Q817 : épingler (ou retirer) un mot de fête reçu sur son Portrait. Seulement un mot ouvert."""
    from .fetes import voeu_ouvert
    from .models import VoeuFete
    voeu = get_object_or_404(VoeuFete.objects.select_related("cible__profile"), pk=pk, cible=request.user)
    if not voeu_ouvert(voeu):
        return JsonResponse({"erreur": "Ce mot s'ouvre le jour de ta fête."}, status=400)
    voeu.epingle = request.POST.get("epingle") == "1"
    voeu.save(update_fields=["epingle"])
    return JsonResponse({"ok": True, "epingle": voeu.epingle})


@require_http_methods(["GET"])
def api_fetes_du_jour(request):
    """Q818 : « On fête aujourd'hui… » pour neovillage.org. Prénom et village seulement,
    et seulement pour qui a coché « rendre ma fête publique »."""
    from .fetes import fetes_publiques_du_jour
    fetes = [{
        "prenom": p.nom_artiste or p.user.first_name or p.user.username,
        "village": p.village or "",
        "portrait": request.build_absolute_uri(f"/p/{p.user.username}/"),
        "ecrire": request.build_absolute_uri("/profil/#widget-fetes"),
    } for p in fetes_publiques_du_jour()]
    reponse = JsonResponse({"fetes": fetes})
    reponse["Access-Control-Allow-Origin"] = "*"
    reponse["Cache-Control"] = "public, max-age=600"
    return reponse


def _carte_intro(profil_a, profil_b):
    """Génère une phrase d'accroche entre deux pionniers (v0.1 — règles de profil)."""
    nom_a = profil_a.nom_artiste or profil_a.user.username
    nom_b = profil_b.nom_artiste or profil_b.user.username

    if profil_a.village and profil_b.village:
        if profil_a.village.strip().lower() == profil_b.village.strip().lower():
            return f"{nom_a} et {nom_b} sont tous les deux enracinés à {profil_a.village}."

    if profil_a.passions and profil_b.passions:
        mots_a = set(w.lower().strip(".,;:!?") for w in profil_a.passions.split() if len(w) > 4)
        mots_b = set(w.lower().strip(".,;:!?") for w in profil_b.passions.split() if len(w) > 4)
        communs = mots_a & mots_b
        if communs:
            mot = sorted(communs, key=len, reverse=True)[0]
            return f"{nom_a} et {nom_b} ont tous les deux mentionné « {mot} » dans leur profil."

    if profil_b.village:
        return (f"{nom_a} ({profil_a.village or '?'}) et {nom_b} ({profil_b.village}) "
                f"— deux pionniers du réseau de confiance Almanak.")
    return f"{nom_a} et {nom_b} — deux pionniers du réseau de confiance Almanak."


def _conv_liste(user):
    """Retourne la liste des conversations d'un utilisateur, triée par dernier message."""
    convs = (
        Conversation.objects
        .filter(Q(user1=user) | Q(user2=user))
        .select_related('user1__profile', 'user2__profile')
    )
    items = []
    for c in convs:
        autre = c.autre(user)
        dernier = c.dernier_message()
        try:
            ap = autre.profile
        except UserProfile.DoesNotExist:
            ap = None
        items.append({
            'conv': c,
            'autre': autre,
            'autre_profile': ap,
            'dernier': dernier,
            'nb_non_lus': c.nb_non_lus(user),
        })
    items.sort(
        key=lambda x: x['dernier'].created if x['dernier'] else x['conv'].created,
        reverse=True,
    )
    return items


@login_required
def messages(request):
    conv_list = _conv_liste(request.user)
    return render(request, "messages.html", {
        "conv_list": conv_list,
        "conversation_active": None,
    })


@login_required
def conversation(request, username):
    autre_user = get_object_or_404(User, username=username)
    if autre_user == request.user:
        return redirect('/messages/')

    if not _profil(request.user).peut_ecrire_a(autre_user):
        flash.info(request, "En tant que collaborateur, tu écris à ton parrain et à l'équipe ; "
                            "pour tout le monde, il y a Le Parvis.")
        return redirect('/messages/')

    conv = Conversation.entre(request.user, autre_user)

    if request.method == 'POST':
        corps = request.POST.get('corps', '').strip()
        if corps and len(corps) <= 2000:
            MessageDirect.objects.create(conversation=conv, auteur=request.user, corps=corps)
            try:
                nom_moi = request.user.profile.nom_artiste or request.user.username
            except UserProfile.DoesNotExist:
                nom_moi = request.user.username
            Notification.objects.create(
                user=autre_user,
                type=Notification.MESSAGE,
                texte=f"Nouveau message de {nom_moi}",
                lien=f"/messages/{request.user.username}/",
            )
        return redirect(f'/messages/{username}/')

    conv.messages_conv.filter(lu=False).exclude(auteur=request.user).update(lu=True)

    messages_fil = list(conv.messages_conv.select_related('auteur__profile').all())

    nb_mes_messages = sum(1 for m in messages_fil if m.auteur == request.user)
    carte_intro = None
    if nb_mes_messages == 0:
        try:
            carte_intro = _carte_intro(request.user.profile, autre_user.profile)
        except UserProfile.DoesNotExist:
            pass

    conv_list = _conv_liste(request.user)
    for item in conv_list:
        item['active'] = item['conv'].id == conv.id

    try:
        autre_profile = autre_user.profile
    except UserProfile.DoesNotExist:
        autre_profile = None

    try:
        vouch_donne = Vouch.objects.filter(source=request.user, cible=autre_user).exists()
    except Exception:
        vouch_donne = False

    reponses_qdj = list(
        ReponseQDJ.objects.filter(user=autre_user, publie=True, consent_profil=True).order_by('-created')[:3]
    )
    ma_prochaine_question = _prochaine_question(request.user)

    return render(request, "messages.html", {
        "conv_list": conv_list,
        "conversation_active": conv,
        "autre_user": autre_user,
        "autre_profile": autre_profile,
        "messages_fil": messages_fil,
        "carte_intro": carte_intro,
        "vouch_donne": vouch_donne,
        "reponses_qdj": reponses_qdj,
        "ma_prochaine_question": ma_prochaine_question,
    })


@login_required
@require_http_methods(["POST"])
def api_envoyer_message(request, username):
    autre_user = get_object_or_404(User, username=username)
    if autre_user == request.user:
        return JsonResponse({"erreur": "Impossible de s'écrire à soi-même."}, status=400)
    if not _profil(request.user).peut_ecrire_a(autre_user):
        return JsonResponse({"erreur": "Un collaborateur écrit à son parrain et à l'équipe."}, status=403)

    try:
        data = json.loads(request.body)
        corps = data.get('corps', '').strip()
    except (json.JSONDecodeError, ValueError):
        corps = request.POST.get('corps', '').strip()

    if not corps:
        return JsonResponse({'erreur': 'Message vide.'}, status=400)
    if len(corps) > 2000:
        return JsonResponse({'erreur': 'Message trop long (max 2000 caractères).'}, status=400)

    conv = Conversation.entre(request.user, autre_user)
    msg = MessageDirect.objects.create(conversation=conv, auteur=request.user, corps=corps)

    try:
        nom_moi = request.user.profile.nom_artiste or request.user.username
    except UserProfile.DoesNotExist:
        nom_moi = request.user.username
    Notification.objects.create(
        user=autre_user,
        type=Notification.MESSAGE,
        texte=f"Nouveau message de {nom_moi}",
        lien=f"/messages/{request.user.username}/",
    )

    return JsonResponse({
        'ok': True,
        'id': msg.id,
        'corps': msg.corps,
        'created': msg.created.isoformat(),
        'auteur': request.user.username,
    })


def pionniers(request):
    from datetime import timedelta
    from django.utils import timezone
    from .inscription import nom_public_utilisateur
    from .toile import (
        decouper_passions_profil,
        meilleure_photo_profil,
        stats_tisseur_pionnier,
        _vignettes_videos_par_user,
    )

    ids_attente_c1 = set(
        JetonActivationProfil.objects.filter(utilise_le__isnull=True).values_list("user_id", flat=True)
    )
    qs = (
        UserProfile.objects
        .filter(user__is_active=True)
        .exclude(user_id__in=ids_attente_c1)
        .exclude(user__username__istartswith="profiltest")
        .select_related("user")
        .order_by("-user__date_joined", "-id")
    )
    q_nom = request.GET.get("q", "").strip()
    q_specialite = request.GET.get("specialite", "").strip()
    q_village = request.GET.get("village", "").strip()
    q_enseigne = request.GET.get("enseigne", "").strip()
    onglet = request.GET.get("onglet", "").strip().lower()
    if onglet not in ("tous", "nouveaux"):
        onglet = "tous"

    if q_nom:
        qs = qs.filter(
            Q(nom_artiste__icontains=q_nom)
            | Q(user__first_name__icontains=q_nom)
            | Q(user__username__icontains=q_nom)
            | Q(village__icontains=q_nom)
            | Q(passions__icontains=q_nom)
            | Q(specialites__icontains=q_nom)
            | Q(bio_courte__icontains=q_nom)
        )
    if q_specialite:
        qs = qs.filter(Q(specialites__icontains=q_specialite) | Q(passions__icontains=q_specialite))
    if q_village:
        qs = qs.filter(village__icontains=q_village)
    if q_enseigne:
        qs = qs.filter(peut_enseigner__icontains=q_enseigne)

    profils_liste = list(qs)
    user_ids = [p.user_id for p in profils_liste]
    garants_map = {}
    if user_ids:
        for cid in Vouch.objects.filter(cible_id__in=user_ids).values_list("cible_id", flat=True):
            garants_map[cid] = garants_map.get(cid, 0) + 1

    mes_vouches_ids = set()
    est_pionnier = False
    mon_profil = None
    if request.user.is_authenticated:
        mon_profil = _profil(request.user)
        est_pionnier = not mon_profil.is_collaborateur()
        mes_vouches_ids = set(
            Vouch.objects.filter(source=request.user).values_list("cible_id", flat=True)
        )

    vignettes = _vignettes_videos_par_user(request, user_ids)
    seuil_nouveau = timezone.now() - timedelta(days=30)
    seuil_initiation = UserProfile.SEUIL_VOUCHES_INITIATION

    cartes = []
    nb_nouveaux_total = 0
    for p in profils_liste:
        u = p.user
        nb_g = garants_map.get(u.pk, 0)
        en_regle = (not p.is_collaborateur()) or (nb_g >= seuil_initiation)
        est_nouveau = (u.date_joined >= seuil_nouveau) or (p.is_collaborateur() and nb_g < seuil_initiation)
        if est_nouveau:
            nb_nouveaux_total += 1
        photo_url, a_vrai_visage = meilleure_photo_profil(request, p, vignette_video=vignettes.get(u.pk, ""))
        nom = nom_public_utilisateur(u)
        cartes.append({
            "profil": p,
            "user": u,
            "nom": nom,
            "initiale": (nom[:1] or "N").upper(),
            "photo_url": photo_url,
            "a_vrai_visage": a_vrai_visage,
            "passions": decouper_passions_profil(p, inclure_specialites=True, max_items=4),
            "nb_garants": nb_g,
            "seuil_garants": seuil_initiation,
            "anneaux_remplis": range(min(nb_g, seuil_initiation)),
            "anneaux_vides": range(max(0, seuil_initiation - nb_g)),
            "en_regle": en_regle,
            "est_nouveau": est_nouveau,
            "deja_reconnu": u.pk in mes_vouches_ids,
            "est_moi": request.user.is_authenticated and u.pk == request.user.pk,
        })

    if onglet == "nouveaux":
        cartes_affichees = [c for c in cartes if c["est_nouveau"]]
        cartes_affichees.sort(key=lambda c: (0 if c["a_vrai_visage"] else 1, c["nb_garants"], -c["user"].pk))
    else:
        cartes_affichees = list(cartes)
        cartes_affichees.sort(key=lambda c: (0 if c["a_vrai_visage"] else 1, -c["user"].pk))

    villages = (
        UserProfile.objects
        .filter(user__is_active=True)
        .exclude(village="")
        .values_list("village", flat=True)
        .distinct()
        .order_by("village")
    )

    tisseur = stats_tisseur_pionnier(request.user, request=request) if est_pionnier else None

    return render(request, "pionniers.html", {
        "profils": [c["profil"] for c in cartes_affichees],
        "cartes": cartes_affichees,
        "nb_total": len(cartes),
        "nb_nouveaux_total": nb_nouveaux_total,
        "onglet": onglet,
        "est_connecte": request.user.is_authenticated,
        "est_pionnier": est_pionnier,
        "mon_profil": mon_profil,
        "tisseur": tisseur,
        "q_nom": q_nom,
        "q_specialite": q_specialite,
        "q_village": q_village,
        "q_enseigne": q_enseigne,
        "villages": villages,
    })


@login_required
def mixer(request):
    mon_profil = _profil(request.user)
    passes = set(request.session.get('mixer_passes', []))

    if request.method == 'POST':
        action = request.POST.get('action', '')
        username = request.POST.get('username', '')
        if action in ('pass', 'keep'):
            passes.add(username)
            request.session['mixer_passes'] = list(passes)
        if action == 'keep' and username:
            return redirect(f'/messages/{username}/')
        if action == 'reset':
            request.session['mixer_passes'] = []
        return redirect('/mixer/')

    vouches_donnes = set(
        Vouch.objects.filter(source=request.user).values_list('cible__username', flat=True)
    )
    exclus = {request.user.username} | vouches_donnes | passes

    candidats = (
        UserProfile.objects
        .exclude(user__username__in=exclus)
        .filter(onboarding_etape__gte=1)
        .select_related('user')
        .order_by('-id')
    )

    # Même village en premier
    cible = None
    if mon_profil.village:
        cible = candidats.filter(village__iexact=mon_profil.village).first()
    if not cible:
        cible = candidats.first()

    nb_restants = candidats.count()
    carte_intro = None
    if cible:
        try:
            carte_intro = _carte_intro(mon_profil, cible)
        except Exception:
            pass

    return render(request, 'mixer.html', {
        'cible': cible,
        'nb_restants': nb_restants,
        'carte_intro': carte_intro,
        'nb_passes': len(passes),
    })


@login_required
def voutes(request):
    profile = _profil(request.user)
    return render(request, "voutes.html", {"profile": profile})


@login_required
def reglages(request):
    from django.conf import settings as _settings
    profile = _profil(request.user)
    defaut_section = "motdepasse" if getattr(_settings, "MICRO_OUVERT_UI_SIMPLIFIEE", False) else "ma_voute"
    section_active = request.GET.get("section", defaut_section)

    if request.method == "POST":
        section = request.POST.get("section", "")

        if section == "nextcloud":
            ancien_username = profile.nc_username
            profile.nc_username = request.POST.get("nc_username", "").strip()
            profile.nc_server = request.POST.get("nc_server", "atelier.neovillage.org").strip()
            # Créer la voûte si l'username vient d'être défini ou changé
            if profile.nc_username and (profile.nc_username != ancien_username or not profile.voute_initialisee):
                ok = VouteAdapter(profile).creer_structure(prenom=request.user.first_name)
                if ok:
                    profile.voute_initialisee = True
            profile.save()
            flash.success(request, "Voûte Nextcloud enregistrée.")
            return redirect("/reglages/?section=nextcloud")

        elif section == "motdepasse":
            actuel = request.POST.get("mot_de_passe_actuel", "")
            nouveau = request.POST.get("nouveau_mot_de_passe", "")
            confirmation = request.POST.get("confirmation_mot_de_passe", "")

            if not request.user.check_password(actuel):
                flash.error(request, "Mot de passe actuel incorrect.")
            elif len(nouveau) < 10:
                flash.error(request, "Le nouveau mot de passe doit avoir au moins 10 caractères.")
            elif nouveau != confirmation:
                flash.error(request, "Le nouveau mot de passe et la confirmation ne correspondent pas.")
            else:
                request.user.set_password(nouveau)
                request.user.save()
                update_session_auth_hash(request, request.user)
                flash.success(request, "Mot de passe changé avec succès.")

            return redirect("/reglages/?section=motdepasse")

        elif section == "courriel":
            from django.core.validators import validate_email
            from django.core.exceptions import ValidationError
            courriel = request.POST.get("courriel", "").strip()
            try:
                if courriel:
                    validate_email(courriel)
            except ValidationError:
                flash.error(request, "Ce courriel ne semble pas valide.")
            else:
                if courriel and User.objects.filter(email__iexact=courriel).exclude(pk=request.user.pk).exists():
                    flash.error(request, "Ce courriel est déjà lié à un autre compte.")
                else:
                    request.user.email = courriel
                    request.user.save(update_fields=["email"])
                    flash.success(request, "Courriel enregistré." if courriel else "Courriel retiré.")
            return redirect("/reglages/?section=motdepasse")

        elif section == "ma_voute":
            profile.nc_externe_url = request.POST.get("nc_externe_url", "").strip().rstrip("/")
            token_entrant = request.POST.get("nc_externe_token", "").strip()
            if token_entrant:
                profile.nc_externe_token_clair = token_entrant
            profile.save()
            if profile.nc_externe_url and profile.nc_externe_token and not profile.voute_initialisee:
                from config.nextcloud import VouteAdapter
                adapter = VouteAdapter(profile)
                if adapter.creer_structure(prenom=request.user.first_name):
                    profile.voute_initialisee = True
                    profile.save()
            flash.success(request, "Voûte externe enregistrée.")
            return redirect("/reglages/?section=ma_voute")

        elif section == "agence":
            profile.casquettes = request.POST.get("casquettes", "").strip()[:300]
            profile.specialites = request.POST.get("specialites", "").strip()[:300]
            profile.peut_enseigner = request.POST.get("peut_enseigner", "").strip()[:300]
            profile.je_cherche = request.POST.get("je_cherche", "").strip()[:500]
            from .fetes import appliquer_saisie_fete
            erreur_fete = appliquer_saisie_fete(request, profile)
            if erreur_fete:
                flash.error(request, erreur_fete)
            profile.engagements = _liste_json(request, "engagements", profile.engagements)
            liens = _liste_json(request, "liens", profile.liens)
            profile.liens = [l for l in liens if _lien_sur(l)]
            if len(profile.liens) < len(liens):
                flash.error(request, "Un lien n'a pas été gardé : son adresse doit commencer par https:// ou http://.")
            profile.save()
            _ecrire_alma_contexte(request.user)
            from config.twenty import synchroniser_pionnier
            synchroniser_pionnier(request.user)
            flash.success(request, "Profil d'artiste enregistré.")
            return redirect("/reglages/?section=agence")

        elif section == "carrousel":
            sources_valides = {"liens", "photos", "qdj"}
            profile.carrousel_sources = [s for s in request.POST.getlist("carrousel_sources") if s in sources_valides]
            profile.save(update_fields=["carrousel_sources"])
            flash.success(request, "Carrousel enregistré.")
            return redirect("/reglages/?section=agence")

        elif section == "widgets":
            tous_widgets = WIDGETS_TOUS
            visibles = request.POST.getlist('widgets')
            caches = [w for w in tous_widgets if w not in visibles]
            profile.widgets_caches = ','.join(caches)
            profile.save()
            flash.success(request, "Tableau de bord enregistré.")
            return redirect("/reglages/?section=widgets")

    widgets_caches_liste = [w.strip() for w in profile.widgets_caches.split(',') if w.strip()]

    from .fetes import voeux_ouverts
    return render(request, "reglages.html", {
        "profile": profile,
        "engagements_json": json.dumps(profile.engagements or [], ensure_ascii=False),
        "liens_json": json.dumps(profile.liens or [], ensure_ascii=False),
        "section_active": section_active,
        "widgets_caches": widgets_caches_liste,
        "voeux_ouverts": voeux_ouverts(request.user),
    })


# ── Questions du jour (Vox Pop interne) ──────────────────────────────────────

AMORCES_QDJ = {
    'ici': [
        "Ce qui me garde ici avant tout, c'est…",
        "Un lieu ou un voisin qui me fait sentir chez moi…",
        "Si j'avais à décrire mon village en une scène…",
    ],
    'medaille': [
        "Je remets une médaille à… parce que…",
        "Ce que cette personne fait discrètement pour le village…",
    ],
    'gloire': [
        "Si tout le village m'écoutait pendant une minute, je dirais…",
        "Ce que j'aimerais qu'on bâtisse ensemble cette année…",
    ],
    'matin': [
        "Ce qui me donne envie de me lever le matin ici…",
        "Un petit rituel de village qui me fait du bien…",
    ],
    'transmettre': [
        "Un geste ou un savoir-faire que j'aimerais partager…",
        "Quelqu'un dans mon entourage m'a appris…",
    ],
    'projet': [
        "S'il y avait une chose à lancer ensemble cette année…",
        "Ce qui manque dans notre village et qu'on pourrait créer…",
    ],
    'fierte': [
        "Un moment récent dont je suis fier ou fière ici…",
        "Ce qui m'a surpris positivement chez mes voisins…",
    ],
    'entraide': [
        "La dernière fois qu'un voisin m'a donné un coup de main…",
        "Comment l'entraide se vit concrètement autour de moi…",
    ],
    'lieu': [
        "Mon endroit préféré pour croiser du monde au village…",
        "Si un ami vient me visiter, je l'amène d'abord à…",
    ],
    'demain': [
        "Dans cinq ans, j'aimerais que mon village ressemble à…",
        "Un premier pas tout simple pour aller vers ça…",
    ],
}

AMORCES_DEFAUT_GENERIQUES = [
    "Chez nous, ce que j'observe vraiment, c'est…",
    "Un exemple tout simple tiré de mon village…",
]


def _formater_question_village(qv, request=None):
    """Formate une QuestionVillage avec son porteur public, son contexte et ses amorces."""
    porteur = qv.porteur_infos()

    def _url(u):
        if not u:
            return ''
        return request.build_absolute_uri(u) if request else u

    amorces_perso = qv.amorces_liste()
    return {
        'id': qv.slug,
        'texte': qv.texte,
        'phrase_cle': qv.phrase_cle,
        'auteur_nom': porteur['nom'],
        'porteur_nom': porteur['nom'],
        'porteur_village': porteur['village'],
        'porteur_photo': _url(porteur['photo_url']),
        'porteur_username': porteur['username'],
        'porteur_signature': porteur['signature'],
        'contexte': qv.contexte,
        'amorces': amorces_perso or list(AMORCES_DEFAUT_GENERIQUES),
        'amorces_perso': amorces_perso,
        'video_url': _url(qv.video.url) if qv.video else '',
        'thumbnail_url': _url(qv.thumbnail.url) if qv.thumbnail else '',
        'citoyenne': True,
    }


def _question_par_id(qid, request=None):
    fixe = next((q for q in QUESTIONS_QDJ if q['id'] == qid), None)
    if fixe:
        return {
            **fixe,
            'porteur_nom': '',
            'porteur_village': '',
            'porteur_photo': '',
            'porteur_username': '',
            'porteur_signature': '',
            'contexte': '',
            'amorces': list(AMORCES_QDJ.get(qid, AMORCES_DEFAUT_GENERIQUES)),
            'amorces_perso': [],
            'video_url': '',
            'thumbnail_url': '',
        }
    if not qid:
        return None
    qv = (
        QuestionVillage.objects
        .select_related('auteur', 'auteur__profile')
        .filter(publie=True, slug=qid)
        .first()
    )
    if not qv:
        return None
    return _formater_question_village(qv, request=request)


def _catalogue_questions():
    """Questions citoyennes publiées suivies des 10 questions fondatrices."""
    citoyennes = [
        _formater_question_village(qv)
        for qv in QuestionVillage.objects.filter(publie=True).select_related('auteur', 'auteur__profile').order_by('-created')[:50]
    ]
    return citoyennes, citoyennes + list(QUESTIONS_QDJ)


def _prochaine_question(user):
    """Retourne la prochaine question sans réponse pour cet utilisateur."""
    repondues = set(
        ReponseQDJ.objects.filter(user=user).values_list('question_id', flat=True)
    )
    for q in QUESTIONS_QDJ:
        if q['id'] not in repondues:
            return q
    return None


def _nom_public(user):
    profil = getattr(user, 'profile', None)
    return (profil and profil.nom_artiste) or user.first_name or user.username


def _sans_orphelin(texte):
    """Le point d'interrogation ne tombe jamais seul sur une ligne."""
    return texte.replace(' ?', '\u00a0?')


def _copier_reponse_dans_voute(rep_id):
    rep = ReponseQDJ.objects.select_related('user').filter(pk=rep_id).first()
    if rep:
        _ecrire_qdj_dans_voute(rep.user, rep, inclure_media=True)
        _ecrire_alma_contexte(rep.user)


def _synchroniser_consentement_voute(rep_id):
    """Met à jour les marqueurs de consentement dans la voûte sans renvoyer le média."""
    rep = ReponseQDJ.objects.select_related('user').filter(pk=rep_id).first()
    if rep:
        _ecrire_qdj_dans_voute(rep.user, rep, inclure_media=False)
        _ecrire_alma_contexte(rep.user)


def _intercaler_par_auteur(items, cle_auteur=lambda x: x.user_id):
    """Alterne les auteurs (round-robin) pour éviter qu'une seule personne monopolise le haut du flux."""
    groupes = {}
    ordre = []
    for item in items:
        cid = cle_auteur(item)
        if cid not in groupes:
            groupes[cid] = []
            ordre.append(cid)
        groupes[cid].append(item)
    resultat = []
    pos = 0
    while True:
        ajoute = False
        for cid in ordre:
            pile = groupes[cid]
            if pos < len(pile):
                resultat.append(pile[pos])
                ajoute = True
        if not ajoute:
            break
        pos += 1
    return resultat


def _exemples_micro_ouvert(qid, user=None, max_items=2):
    """Retourne jusqu'à 2 voix publiques (vidéo/vocal) pour décomplexer la prise de parole sur /questions/repondre/."""
    base_qs = (
        ReponseQDJ.objects
        .filter(publie=True, consent_profil=True, en_attente_confirmation=False, user__is_active=True)
        .exclude(video='', audio='')
        .select_related('user', 'user__profile')
        .order_by('-user__profile__est_en_vedette', '-created')
    )
    if user and getattr(user, 'is_authenticated', False):
        base_qs = base_qs.exclude(user=user)
    candidats = list(base_qs.filter(question_id=qid)[:12])
    if len(candidats) < max_items:
        vus_ids = {r.pk for r in candidats}
        for r in base_qs.exclude(question_id=qid)[:16]:
            if r.pk not in vus_ids:
                candidats.append(r)
    choisis = _intercaler_par_auteur(candidats)[:max_items]
    exemples = []
    for rep in choisis:
        p = getattr(rep.user, 'profile', None)
        nom = _nom_public(rep.user)
        exemples.append({
            'id': rep.pk,
            'nom': nom,
            'village': (p.village or '').strip() if p else '',
            'photo': p.photo.url if (p and p.photo) else '',
            'type': rep.type_reponse(),
            'video_url': rep.video.url if rep.video else '',
            'audio_url': rep.audio.url if rep.audio else '',
            'thumbnail_url': rep.thumbnail.url if rep.thumbnail else '',
            'citation': (rep.extrait() or '')[:110],
            'meme_question': rep.question_id == qid,
        })
    return exemples


def questions(request):
    """Le Micro ouvert : trois questions en circulation, puis les voix du village."""
    from django.utils import timezone
    from .affiches import affiche, en_circulation

    q_active = request.GET.get('q')
    u_active = request.GET.get('user')
    moi = request.user if request.user.is_authenticated else None

    # Le public ne voit que ce qui est accepté (et issu d'un compte actif) ; l'auteur revoit aussi ce qu'il garde pour lui.
    visibles = Q(consent_profil=True, user__is_active=True)
    if moi:
        visibles |= Q(user=moi)
    toutes = ReponseQDJ.objects.filter(visibles, publie=True).select_related('user__profile')
    qs = toutes
    if q_active:
        qs = qs.filter(question_id=q_active)
    if u_active:
        qs = qs.filter(user__username=u_active)

    reactions = {}
    mes_nuances = {}
    mes_mots = {}
    if moi:
        for rid, rtype, rnuance, rmot in (
            ResonanceMicroOuvert.objects.filter(user=moi)
            .values_list('reponse_id', 'type', 'nuance', 'mot')
        ):
            reactions[rid] = rtype
            if rtype == 'resonance':
                mes_nuances[rid] = rnuance or 'resonance'
                mes_mots[rid] = rmot or ''

    # Les visages d'abord (Yonathan, 01/12/26), puis alternance par auteur pour qu'un seul membre ne monopolise jamais le haut.
    # Un vocal compte comme un visage : il porte une voix (Yonathan, 06/12/26).
    brutes = list(qs.annotate(sans_visage=Case(When(video='', audio='', then=1), default=0))
                    .order_by('-est_pepite', 'sans_visage', '-created')[:90])
    avec_media = _intercaler_par_auteur([r for r in brutes if r.sans_visage == 0])
    texte_seul = _intercaler_par_auteur([r for r in brutes if r.sans_visage == 1])
    reponses = (avec_media + texte_seul)[:60]

    rep_ids = [r.id for r in reponses]
    auteurs_ids = {r.user_id for r in reponses}
    nb_voix_auteur = dict(
        ReponseQDJ.objects.filter(user_id__in=auteurs_ids, publie=True, consent_profil=True)
        .values('user_id').annotate(n=Count('id')).values_list('user_id', 'n')
    ) if auteurs_ids else {}
    nuances_par_rep = {}
    echos_par_rep = {}
    if rep_ids:
        for res in (
            ResonanceMicroOuvert.objects
            .filter(reponse_id__in=rep_ids, type='resonance', user__is_active=True)
            .select_related('user', 'user__profile')
            .order_by('-created')
        ):
            d_n = nuances_par_rep.setdefault(
                res.reponse_id, {'resonance': 0, 'sagesse': 0, 'humour': 0, 'lumineux': 0}
            )
            cle_n = res.nuance if res.nuance in d_n else 'resonance'
            d_n[cle_n] += 1
            if res.mot and len(echos_par_rep.get(res.reponse_id, [])) < 3:
                echos_par_rep.setdefault(res.reponse_id, []).append({
                    'auteur': _nom_public(res.user),
                    'nuance': cle_n,
                    'mot': res.mot,
                })

    from datetime import timedelta as _td
    seuil_nouvelle_voix = timezone.now() - _td(days=21)
    for rep in reponses:
        rep.nom = _nom_public(rep.user)
        rep.question = _sans_orphelin(rep.question_texte)
        rep.affiche = affiche(rep.question_id)
        rep.a_moi = moi is not None and rep.user_id == moi.id
        rep.resonne = reactions.get(rep.id) == 'resonance'
        rep.ma_nuance = mes_nuances.get(rep.id, '')
        rep.mon_mot = mes_mots.get(rep.id, '')
        rep.nuances = nuances_par_rep.get(rep.id, {'resonance': 0, 'sagesse': 0, 'humour': 0, 'lumineux': 0})
        rep.echos = echos_par_rep.get(rep.id, [])
        rep.nouvelle_voix = (
            rep.user.date_joined >= seuil_nouvelle_voix
            or nb_voix_auteur.get(rep.user_id, 0) <= 2
        )
        # Sans phrase-clé, la citation est le début du texte : ne pas l'écrire deux fois.
        repete = bool(rep.citation) and rep.corps.startswith(rep.citation)
        rep.phrase = rep.corps if repete or not rep.citation else rep.citation
        rep.suite = '' if repete or not rep.citation else rep.corps

    # Les têtes : une par personne, la plus récente d'abord, sans moi ni les réponses gardées pour soi.
    tetes, deja = [], {}
    for rep in toutes.filter(consent_profil=True).order_by('-created')[:200]:
        if moi and rep.user_id == moi.id:
            continue
        tete = deja.get(rep.user_id)
        if tete is None:
            profil = getattr(rep.user, 'profile', None)
            tete = deja[rep.user_id] = {
                'username': rep.user.username, 'nom': _nom_public(rep.user),
                'photo': profil.photo.url if profil and profil.photo else '', 'nouveau': False,
            }
            tetes.append(tete)
        if not tete['photo'] and rep.video and rep.thumbnail:
            tete['photo'] = rep.thumbnail.url
        if moi and rep.id not in reactions:
            tete['nouveau'] = True
    tetes.sort(key=lambda t: not t['photo'])

    counts = dict(
        ReponseQDJ.objects.filter(publie=True, consent_profil=True, user__is_active=True)
            .values('question_id')
            .annotate(n=Count('id'))
            .values_list('question_id', 'n')
    )
    mes_reponses = set(ReponseQDJ.objects.filter(user=moi)
                       .values_list('question_id', flat=True)) if moi else set()

    # Une question montre ses visages dès qu'une vidéo ou un vocal est accepté ici ; sinon, son dessin.
    # Le plus récent en grand : on voit sa propre voix sur le dessus en revenant (06/12/26).
    # Le cadenas tient aussi en haut de page : jamais une réponse gardée pour soi.
    circulation = en_circulation(timezone.localdate())
    questions_citoyennes, catalogue_complet = _catalogue_questions()
    vedette_obj = QuestionVedette.objects.filter(active=True).first()
    question_vedette = None
    if vedette_obj and vedette_obj.question_id:
        question_vedette = _question_par_id(vedette_obj.question_id)
    ids_avec_visages = [q['id'] for q in circulation] + [q['id'] for q in questions_citoyennes]
    if question_vedette and question_vedette['id'] not in ids_avec_visages:
        ids_avec_visages.append(question_vedette['id'])
    visages = {}
    for rep in (ReponseQDJ.objects.filter(publie=True, consent_profil=True, user__is_active=True,
                                          question_id__in=ids_avec_visages)
                .exclude(video='', audio='').select_related('user__profile').order_by('-created')[:90]):
        rep.nom = _nom_public(rep.user)
        profil = getattr(rep.user, 'profile', None)
        rep.photo = profil.photo.url if profil and profil.photo else ''
        visages.setdefault(rep.question_id, []).append(rep)

    # Comme au Vox Pop : un onglet par question qui a plusieurs voix.
    onglets = []
    if not (q_active or u_active):
        voix = Counter(r.question_id for r in reponses)
        onglets = [{**q, 'nb': voix[q['id']]} for q in catalogue_complet if voix[q['id']] > 1]

    def enrichir(q):
        return {**q, 'texte': _sans_orphelin(q['texte']), 'affiche': affiche(q['id']), 'nb_reponses': counts.get(q['id'], 0),
                'repondu': q['id'] in mes_reponses}

    question_active = _question_par_id(q_active) if q_active else None
    personne = User.objects.filter(username=u_active).first() if u_active else None
    vedette_contexte = (
        {**enrichir(question_vedette),
         'visage': (visages.get(question_vedette['id']) or [None])[0],
         'autres_visages': visages.get(question_vedette['id'], [])[1:4]}
        if question_vedette else None
    )
    from .questions_village import _est_admin_question
    return render(request, 'questions.html', {
        'reponses': reponses,
        'tetes': tetes,
        'question_vedette': vedette_contexte,
        'est_admin_question': _est_admin_question(request.user),
        'circulation': [{**enrichir(q), 'visage': (visages.get(q['id']) or [None])[0],
                         'autres_visages': visages.get(q['id'], [])[1:4]} for q in circulation],
        'questions_village': [{**enrichir(q), 'visage': (visages.get(q['id']) or [None])[0],
                               'autres_visages': visages.get(q['id'], [])[1:4]} for q in questions_citoyennes],
        'onglets': onglets,
        'toutes_questions': [enrichir(q) for q in QUESTIONS_QDJ],
        'question_active': enrichir(question_active) if question_active else None,
        'nom_actif': _nom_public(personne) if personne else u_active,
        'filtre': bool(q_active or u_active),
    })


def repondre_qdj(request):
    """Répondre au Micro Ouvert. Sans compte, on répond d'abord et on signe ensuite (Q808)."""
    from django.conf import settings as _settings
    from django.contrib.auth import login as auth_login
    from . import repondre_d_abord as rda
    ui_simplifiee = bool(getattr(_settings, 'MICRO_OUVERT_UI_SIMPLIFIEE', False))
    anonyme = not request.user.is_authenticated
    qid = request.POST.get('question_id') or request.GET.get('q', QUESTIONS_QDJ[0]['id'])
    question = _question_par_id(qid)
    if not question:
        return redirect('/questions/')

    from .affiches import affiche
    question = {**question, 'affiche': affiche(qid)}
    _, catalogue_complet = _catalogue_questions()
    source_choix = catalogue_complet if ui_simplifiee else QUESTIONS_QDJ
    toutes = [{**q, 'texte': _sans_orphelin(q['texte']), 'affiche': affiche(q['id'])} for q in source_choix]
    consent_pub_actif = (not anonyme) and a_consentement_publication(request.user)
    est_accredite = (not anonyme) and _profil(request.user).est_autonome()
    relais_par = rda.nom_usager_relais(request.POST.get('relais_par') or request.GET.get('par'))
    relais_nom = ''
    if relais_par:
        u_relais = User.objects.filter(username=relais_par, is_active=True).select_related('profile').first()
        if u_relais:
            relais_nom = _nom_public(u_relais)
    voix_exemples = _exemples_micro_ouvert(qid, request.user)

    if request.method == 'POST':
        if anonyme and rda.est_un_robot(request.POST):
            return redirect('/questions/')
        corps = request.POST.get('corps', '').strip()[:1200]
        citation = request.POST.get('citation', '').strip()[:280]
        video = request.FILES.get('video')
        audio = request.FILES.get('audio')
        consent_profil = request.POST.get('consent_profil') == '1'
        consent_accueil = request.POST.get('consent_accueil') == '1'
        identite = {}
        existante = None if anonyme else ReponseQDJ.objects.filter(user=request.user, question_id=qid).first()
        media_garde = existante and (existante.video or existante.audio)

        erreur = ''
        video_propre = None
        audio_propre = None
        proprietaire = None if anonyme else request.user
        compte_connu = None
        nouveau_membre = None
        if not corps and not video and not audio and not media_garde:
            erreur = 'Écris ta réponse, filme une vidéo ou enregistre un message vocal.'
        if anonyme:
            identite, erreur_identite = rda.lire_identite(request.POST)
            erreur = erreur or erreur_identite
            if not erreur and rda.limite_depassee(request):
                erreur = 'Trop d’envois rapprochés depuis cet appareil. Réessaie dans une heure.'
            if not erreur:
                compte_connu = rda.compte_existant(identite['courriel'])
                if compte_connu and ReponseQDJ.objects.filter(user=compte_connu, question_id=qid).exists():
                    erreur = 'Ce courriel a déjà répondu à cette question. Connecte-toi pour modifier ta réponse.'
        try:
            if not erreur and video:
                video_propre, erreur = medias.preparer_video(video)
            if not erreur and audio:
                audio_propre, erreur = medias.preparer_audio(audio)
            if erreur:
                # Ce qui a été écrit reste dans le formulaire (un fichier, lui, doit être choisi de nouveau).
                mode_err = (
                    'texte' if corps and not (video or audio)
                    else 'vocal' if audio and not video
                    else 'video'
                )
                resp_err = render(request, 'repondre_qdj.html', {
                    'question': question,
                    'toutes_questions': toutes,
                    'existante': existante,
                    'anonyme': anonyme,
                    'identite': identite,
                    'saisie': {'corps': corps, 'citation': citation,
                               'consent_profil': consent_profil, 'consent_accueil': consent_accueil},
                    'consentement_pub_actif': consent_pub_actif,
                    'est_accredite': est_accredite,
                    'video_max_mo': medias.VIDEO_MAX_MO,
                    'audio_max_mo': medias.AUDIO_MAX_MO,
                    'mode': mode_err,
                    'erreur': erreur,
                    'relais_par': relais_par,
                    'relais_nom': relais_nom,
                    'voix_exemples': voix_exemples,
                })
                resp_err['Permissions-Policy'] = 'camera=(self), microphone=(self)'
                return resp_err

            # Tout ou rien : jamais une réponse publiée sans le média ou le texte qui l'accompagne.
            with transaction.atomic():
                if anonyme and compte_connu:
                    proprietaire = compte_connu
                elif anonyme:
                    from .inscription import coordonnees_village, creer_membre
                    nouveau_membre = creer_membre(
                        identite['prenom'], identite['courriel'], village=identite['village'],
                        coords=coordonnees_village(identite['village']),
                        consentement_pub=consent_profil or consent_accueil,
                        source_consentement=ConsentementPublication.SOURCE_CONTRIBUTION,
                    )
                    proprietaire = nouveau_membre[0]
                en_attente = bool(compte_connu)
                rep, cree = ReponseQDJ.objects.get_or_create(
                    user=proprietaire,
                    question_id=qid,
                    defaults={'question_texte': question['texte'], 'publie': not en_attente,
                              'en_attente_confirmation': en_attente,
                              'consent_profil': False, 'consent_accueil': False},
                )
                if cree and relais_par:
                    rep.relais_par = User.objects.filter(
                        username=relais_par, is_active=True).exclude(pk=proprietaire.pk).first()
                rep.corps = corps
                rep.citation = citation or corps[:180]
                rep.consent_profil = consent_profil
                rep.consent_accueil = consent_accueil
                modifs_medias = {}
                if video_propre is not None:
                    modifs_medias['video'] = video_propre
                    # Une nouvelle vidéo ne garde jamais la vignette de l'ancienne.
                    modifs_medias['thumbnail'] = medias.vignette_propre(request.FILES.get('vignette')) or ''
                if audio_propre is not None:
                    modifs_medias['audio'] = audio_propre
                medias_prives.remplacer_medias_reponse(rep, modifs_medias)
                if not anonyme and (consent_profil or consent_accueil) and not consent_pub_actif:
                    enregistrer_consentement_publication(
                        request.user,
                        accorde=True,
                        source=ConsentementPublication.SOURCE_CONTRIBUTION,
                    )
        finally:
            if video_propre is not None:
                video_propre.nettoyer()
            if audio_propre is not None:
                audio_propre.nettoyer()

        merci = f'/questions/merci/?q={qid}'
        if compte_connu:
            # Jamais de connexion d'office sur un compte existant : le code prouve que c'est bien la personne.
            from accounts.connexion_magique import (CLE_SESSION_GARDER, CLE_SESSION_IDENT,
                                                    CLE_SESSION_NEXT, creer_et_envoyer_jeton)
            creer_et_envoyer_jeton(request, compte_connu, next_url=merci, garder_session=True)
            request.session[CLE_SESSION_IDENT] = identite['courriel']
            request.session[CLE_SESSION_NEXT] = merci
            request.session[CLE_SESSION_GARDER] = True
            flash.info(request, "Ta réponse est prête ✦ Ce courriel a déjà un compte : entre le code qu’on vient de t’envoyer pour la publier.")
            return redirect('connexion_code')

        if nouveau_membre:
            user_neuf, profil_neuf = nouveau_membre
            auth_login(request, user_neuf, backend="accounts.auth.NomOuCourrielBackend")
            from .inscription import _provisionner_nextcloud
            medias.en_arriere_plan(_provisionner_nextcloud, user_neuf, profil_neuf,
                                   identite['prenom'], identite['courriel'])

        medias.en_arriere_plan(_copier_reponse_dans_voute, rep.pk)
        from django.utils import timezone as _tz
        prof_prop = _profil(proprietaire)
        prof_prop.derniere_activite = _tz.now()
        prof_prop.save(update_fields=['derniere_activite'])

        # Alerter le parrain, les garants et le passeur de micro à la 1re voix publique d'un nouvel arrivant
        if cree and rep.publie and rep.consent_profil:
            nb_publiques = ReponseQDJ.objects.filter(
                user=proprietaire, publie=True, consent_profil=True
            ).count()
            if nb_publiques == 1:
                destinataires = set(
                    Vouch.objects.filter(cible=proprietaire, source__is_active=True)
                    .values_list('source_id', flat=True)
                )
                if prof_prop.parrain_id and prof_prop.parrain.is_active:
                    destinataires.add(prof_prop.parrain_id)
                if rep.relais_par_id and rep.relais_par.is_active:
                    destinataires.add(rep.relais_par_id)
                destinataires.discard(proprietaire.pk)
                nom_voix = _nom_public(proprietaire)
                for uid_dest in destinataires:
                    Notification.objects.create(
                        user_id=uid_dest,
                        type=Notification.ECHO_MICRO,
                        texte=f"✨ {nom_voix} vient de prendre le micro pour la première fois — viens l'écouter et lui faire écho !",
                        lien=f"/questions/?user={proprietaire.username}",
                    )

        if nouveau_membre:
            flash.success(request, f"Bienvenue au Néovillage, {identite['prenom']} ✦ Ta voix est au village.")
        elif consent_profil or consent_accueil:
            if consent_accueil and est_accredite:
                flash.success(request, "Ta voix est au village et synchronisée sur neovillage.org ✦")
            elif consent_accueil:
                flash.success(request, "Ta voix est au village ✦ Elle paraîtra aussi sur neovillage.org dès ton 1er garant.")
            else:
                flash.success(request, "Ta voix est au village ✦")
        else:
            flash.success(request, "Réponse enregistrée ✦ Visible par toi seulement.")
        return redirect(merci)

    # GET — afficher le formulaire
    existante = None if anonyme else ReponseQDJ.objects.filter(user=request.user, question_id=qid).first()
    mode_demande = (request.GET.get('mode') or '').strip().lower()
    alias_modes = {'video': 'video', 'vocal': 'vocal', 'audio': 'vocal', 'texte': 'texte', 'ecrit': 'texte'}
    if mode_demande in alias_modes:
        mode_get = alias_modes[mode_demande]
    elif existante:
        mode_get = {'audio': 'vocal', 'texte': 'texte'}.get(existante.type_reponse(), 'video')
    else:
        mode_get = 'video'
    resp_get = render(request, 'repondre_qdj.html', {
        'question': question,
        'toutes_questions': toutes,
        'existante': existante,
        'anonyme': anonyme,
        'consentement_pub_actif': consent_pub_actif,
        'est_accredite': est_accredite,
        # La vidéo d'abord par défaut, ou le mode demandé (?mode=video|vocal|texte).
        'mode': mode_get,
        'video_max_mo': medias.VIDEO_MAX_MO,
        'audio_max_mo': medias.AUDIO_MAX_MO,
        'relais_par': relais_par,
        'relais_nom': relais_nom,
        'voix_exemples': voix_exemples,
    })
    resp_get['Permissions-Policy'] = 'camera=(self), microphone=(self)'
    return resp_get


@login_required
def merci_qdj(request):
    """Après une réponse : passer le micro à quelqu'un (le relais viral, Q809)."""
    from urllib.parse import urlencode
    qid = request.GET.get('q', '')
    question = _question_par_id(qid)
    if not question:
        return redirect('/questions/')
    rep = ReponseQDJ.objects.filter(user=request.user, question_id=qid).first()
    prenom = (request.user.first_name or '').strip() or _nom_public(request.user)
    lien = 'https://neovillage.org/accueil/?' + urlencode(
        {'q': qid, 'relais': '1', 'de': prenom, 'par': request.user.username}) + '#visages'
    texte = question['texte'].strip()
    porteur_nom = (question.get('porteur_nom') or '').strip()
    porteur_village = (question.get('porteur_village') or '').strip()
    if porteur_nom and porteur_village:
        message = (
            f"{prenom} te passe le micro 🎙️ {porteur_nom} ({porteur_village}) pose cette question cette semaine : "
            f"« {texte} » Une minute pour répondre en vidéo, en vocal ou par écrit (même sans compte). "
            "Puis passe-le à ton tour !"
        )
    elif porteur_nom:
        message = (
            f"{prenom} te passe le micro 🎙️ {porteur_nom} pose cette question au village : "
            f"« {texte} » Une minute pour répondre en vidéo, en vocal ou par écrit (même sans compte). "
            "Puis passe-le à ton tour !"
        )
    else:
        message = (
            f"{prenom} te passe le micro 🎙️ « {texte} » Une minute pour répondre depuis ton village, "
            "en vidéo, en vocal ou par écrit (même sans compte). Puis passe-le à ton tour !"
        )
    from .affiches import affiche
    return render(request, 'micro_ouvert/merci.html', {
        'question': {**question, 'affiche': affiche(qid)},
        'reponse': rep,
        'prenom': prenom,
        'lien_relais': lien,
        'message_relais': message,
        'nouveau': _profil(request.user).onboarding_etape == 0 and not _profil(request.user).photo,
        'voix_amenees': ReponseQDJ.objects.filter(relais_par=request.user, publie=True).count(),
    })


@login_required
def api_micro_cartes(request):
    """GET: retourne les prochaines cartes Micro Ouvert non encore vues par l'utilisateur.
    ?n=5 pour choisir le nombre (défaut 10, max 20). ?preview=1 pour 2 cartes (widget dashboard).
    """
    n = min(int(request.GET.get('n', 10)), 20)
    preview = request.GET.get('preview') == '1'
    if preview:
        n = 2

    # Réponses déjà réagies par cet utilisateur
    dejà_vues = ResonanceMicroOuvert.objects.filter(user=request.user).values_list('reponse_id', flat=True)

    cartes_qs = (
        ReponseQDJ.objects
        .filter(publie=True, consent_profil=True)
        .exclude(user=request.user)
        .exclude(id__in=dejà_vues)
        .select_related('user__profile')
        .order_by('?')[:n]
    )

    cartes = []
    for c in cartes_qs:
        try:
            p = c.user.profile
        except Exception:
            p = None
        nom = ''
        village = ''
        photo_url = ''
        casquettes = []
        if p:
            nom = p.nom_artiste or c.user.first_name or c.user.username
            village = p.village or ''
            photo_url = p.photo.url if p.photo else ''
            try:
                casquettes = p.casquettes_liste()[:3]
            except Exception:
                casquettes = []
        else:
            nom = c.user.first_name or c.user.username
        cartes.append({
            'id': c.id,
            'question': c.question_texte,
            'reponse': c.corps or c.citation or '',
            'citation': c.citation or '',
            'type': c.type_reponse(),
            'audio_url': c.audio.url if c.audio else '',
            'video_url': c.video.url if c.video else '',
            'thumbnail_url': c.thumbnail.url if c.thumbnail else '',
            'auteur': nom,
            'village': village,
            'photo_url': photo_url,
            'casquettes': casquettes,
            'nb_resonances': c.resonances.filter(type='resonance').count(),
        })

    total_restant = (
        ReponseQDJ.objects
        .filter(publie=True, consent_profil=True)
        .exclude(user=request.user)
        .exclude(id__in=dejà_vues)
        .count()
    )

    return JsonResponse({'ok': True, 'cartes': cartes, 'total_restant': max(0, total_restant - len(cartes))})


@login_required
@require_http_methods(["POST"])
def api_micro_reagir(request):
    """POST {reponse_id, action: 'resonance'|'passe'|'retirer', nuance?, mot?} → enregistre l'écho et notifie l'auteur."""
    nuances_valides = {
        ResonanceMicroOuvert.NUANCE_RESONANCE,
        ResonanceMicroOuvert.NUANCE_SAGESSE,
        ResonanceMicroOuvert.NUANCE_HUMOUR,
        ResonanceMicroOuvert.NUANCE_LUMINEUX,
    }
    try:
        data = json.loads(request.body)
        reponse_id = data.get('reponse_id')
        action = data.get('action')
        nuance = (data.get('nuance') or '').strip().lower()
        mot = " ".join(str(data.get('mot') or '').split())[:180]
        if not action:
            action = 'resonance' if nuance in nuances_valides else 'passe'
        if nuance not in nuances_valides:
            nuance = ResonanceMicroOuvert.NUANCE_RESONANCE
        reponse = ReponseQDJ.objects.select_related('user').get(id=reponse_id, publie=True, consent_profil=True)
    except (ReponseQDJ.DoesNotExist, Exception):
        return JsonResponse({'ok': False, 'erreur': 'Introuvable'}, status=404)

    if action == 'retirer':
        ResonanceMicroOuvert.objects.filter(user=request.user, reponse=reponse).delete()
    elif action == 'passe':
        ResonanceMicroOuvert.objects.update_or_create(
            user=request.user, reponse=reponse, defaults={'type': 'passe', 'nuance': 'resonance', 'mot': ''}
        )
    elif action == 'resonance':
        res_obj, _ = ResonanceMicroOuvert.objects.update_or_create(
            user=request.user,
            reponse=reponse,
            defaults={'type': 'resonance', 'nuance': nuance, 'mot': mot},
        )
        # Notifier chaleureusement l'auteur (dédupliqué par auteur d'écho + lien de la réponse)
        if reponse.user_id != request.user.pk and reponse.user.is_active:
            verbes = {
                'sagesse': 'a souligné ta sagesse 🦉',
                'humour': 'a adoré ton humour 😄',
                'lumineux': 'a trouvé ta parole lumineuse 💡',
                'resonance': 'a fait résonner ta voix ✦',
            }
            nom_echo = _nom_public(request.user)
            verbe = verbes.get(nuance, verbes['resonance'])
            suffixe = f" : « {mot[:110]} »" if mot else "."
            texte = f"{nom_echo} {verbe} sur ton Micro Ouvert{suffixe}"[:255]
            lien_rep = f"/questions/?q={reponse.question_id}&user={reponse.user.username}"
            existante = Notification.objects.filter(
                user=reponse.user,
                type=Notification.ECHO_MICRO,
                lien=lien_rep,
                texte__startswith=f"{nom_echo} ",
            ).first()
            if existante:
                existante.texte = texte
                existante.lu = False
                existante.save(update_fields=['texte', 'lu'])
            else:
                Notification.objects.create(
                    user=reponse.user,
                    type=Notification.ECHO_MICRO,
                    texte=texte,
                    lien=lien_rep,
                )
    else:
        return JsonResponse({'ok': False, 'erreur': 'Action inconnue'}, status=400)

    compteurs = {'resonance': 0, 'sagesse': 0, 'humour': 0, 'lumineux': 0}
    for n_val in reponse.resonances.filter(type='resonance').values_list('nuance', flat=True):
        cle = n_val if n_val in compteurs else 'resonance'
        compteurs[cle] += 1
    nb = sum(compteurs.values())
    return JsonResponse({
        'ok': True,
        'nb_resonances': nb,
        'nuance': nuance if action == 'resonance' else '',
        'mot': mot if action == 'resonance' else '',
        'nuances': compteurs,
    })


@login_required
@require_http_methods(["POST"])
def api_micro_pepite(request, pk):
    """Épingle ou retire une voix comme « ✨ Pépite » (réservé aux admins et éditeurs)."""
    prof = _profil(request.user)
    if not (request.user.is_staff or request.user.is_superuser or prof.is_admin() or prof.is_editeur()):
        return JsonResponse({'ok': False, 'erreur': 'Réservé aux admins et éditeurs.'}, status=403)
    rep = get_object_or_404(ReponseQDJ, pk=pk)
    rep.est_pepite = not rep.est_pepite
    rep.save(update_fields=['est_pepite'])
    return JsonResponse({'ok': True, 'est_pepite': rep.est_pepite})


def api_micro_ouvert_accueil(request):
    """Flux continu des réponses accréditées pour neovillage.org — CORS ouvert, cache 5 min.

    Règle d'accréditation (Q727 + flux continu neovillage.org) :
    - Publie en continu : tout pionnier/admin/superadmin, tout collaborateur ayant reçu
      au moins un vouch (garant), et les archives éditoriales historiques (`source_id`).
    - Exige dans tous les cas : `publie=True`, `consent_accueil=True`, compte actif,
      profil non bloqué en attente d'activation C1, et (hors archive importée en mode
      simplifié) consentement de publication actif (`neovillage-pub-v1`).
    - Prend en charge les 3 formats : vidéo, vocal (son) et texte.
    """
    from django.conf import settings as _settings
    from .carte_neovillage import avatar_svg_initiale

    ui_simplifiee = bool(getattr(_settings, 'MICRO_OUVERT_UI_SIMPLIFIEE', False))
    vedette = QuestionVedette.objects.filter(active=True).first()
    ids_attente_c1 = set(
        JetonActivationProfil.objects.filter(utilise_le__isnull=True)
        .values_list('user_id', flat=True)
    )
    ids_vouches = set(
        Vouch.objects.values_list('cible_id', flat=True).distinct()
    )

    reponses_qs = (
        ReponseQDJ.objects
        .filter(publie=True, consent_accueil=True, user__is_active=True)
        .exclude(user_id__in=ids_attente_c1)
        .select_related('user', 'user__profile')
        .annotate(nb_resonances=Count('resonances', filter=Q(resonances__type='resonance')))
        .order_by('-created')[:120]
    )

    reponses_list = list(reponses_qs)
    rep_ids_acc = [r.pk for r in reponses_list]
    auteurs_ids_acc = {r.user_id for r in reponses_list}
    nb_voix_auteur_acc = dict(
        ReponseQDJ.objects.filter(user_id__in=auteurs_ids_acc, publie=True, consent_profil=True)
        .values('user_id').annotate(n=Count('id')).values_list('user_id', 'n')
    ) if auteurs_ids_acc else {}
    nuances_acc = {}
    echos_publics_acc = {}
    if rep_ids_acc:
        for res in (
            ResonanceMicroOuvert.objects
            .filter(reponse_id__in=rep_ids_acc, type='resonance', user__is_active=True)
            .select_related('user', 'user__profile')
            .order_by('-created')
        ):
            dn = nuances_acc.setdefault(
                res.reponse_id, {'resonance': 0, 'sagesse': 0, 'humour': 0, 'lumineux': 0}
            )
            cle = res.nuance if res.nuance in dn else 'resonance'
            dn[cle] += 1
            if res.mot and len(echos_publics_acc.get(res.reponse_id, [])) < 2:
                p_res = getattr(res.user, 'profile', None)
                echos_publics_acc.setdefault(res.reponse_id, []).append({
                    'auteur': _nom_public(res.user),
                    'village': (p_res.village or '').strip() if p_res else '',
                    'nuance': cle,
                    'mot': res.mot,
                })

    # Précharger le dernier consentement neovillage-pub-v1 par utilisateur (zéro N+1).
    consentements_actifs = {}
    if ui_simplifiee:
        user_ids = {r.user_id for r in reponses_list if not r.source_id}
        if user_ids:
            for cid_uid, accorde in (
                ConsentementPublication.objects
                .filter(user_id__in=user_ids, version=CONSENTEMENT_PUBLICATION_VERSION)
                .order_by('user_id', '-created', '-id')
                .values_list('user_id', 'accorde')
            ):
                if cid_uid not in consentements_actifs:
                    consentements_actifs[cid_uid] = bool(accorde)

    from datetime import timedelta as _td_acc
    from django.utils import timezone as _tz_acc
    seuil_nv_acc = _tz_acc.now() - _td_acc(days=21)

    data = []
    reponses_publiques = []
    questions_vues_reponses = {}
    for rep in reponses_list:
        p = getattr(rep.user, 'profile', None)
        if p is None:
            continue
        est_archive = bool(rep.source_id)
        est_accredite = (not p.is_collaborateur()) or (rep.user_id in ids_vouches)
        if not est_accredite and not est_archive:
            continue
        if ui_simplifiee and not est_archive and not consentements_actifs.get(rep.user_id, False):
            continue

        nom = p.nom_artiste or rep.user.first_name or rep.user.username
        type_rep = rep.type_reponse()
        photo_url = request.build_absolute_uri(p.photo.url) if p.photo else None
        thumb_url = request.build_absolute_uri(rep.thumbnail.url) if rep.thumbnail else None
        avatar_url = photo_url or thumb_url or avatar_svg_initiale(nom)
        duree = (rep.duree_texte or '').strip() or (
            'Vocal' if type_rep == 'audio' else ('Texte' if type_rep == 'texte' else 'Vidéo')
        )
        rep_nuances = nuances_acc.get(rep.pk, {'resonance': 0, 'sagesse': 0, 'humour': 0, 'lumineux': 0})
        nouvelle_voix = (
            not est_archive
            and (rep.user.date_joined >= seuil_nv_acc or nb_voix_auteur_acc.get(rep.user_id, 0) <= 2)
        )
        item = {
            'id': f"{rep.user.username}-{rep.question_id}",
            'username': rep.user.username,
            'nom': nom,
            'village': p.village,
            'signature': rep.signature_source or (f"{nom}, de {p.village}" if p.village else nom),
            'question': rep.question_texte,
            'question_id': rep.question_id,
            'citation': rep.extrait(),
            'texte': rep.corps,
            'type': type_rep,
            'duree': duree,
            'accredite': True,
            'est_en_vedette': bool(p.est_en_vedette),
            'est_pepite': bool(rep.est_pepite),
            'nouvelle_voix': nouvelle_voix,
            'nuances': rep_nuances,
            'echos_publics': echos_publics_acc.get(rep.pk, []),
            'statut': 'collaborateur' if p.is_collaborateur() else 'pionnier',
            'nb_resonances': rep.nb_resonances,
            'created': rep.created.isoformat(),
            'lien_profil': f'https://almanak.neovillage.org/p/{rep.user.username}/',
            'avatar_url': avatar_url,
            'lat': p.lat if p.consent_carte else None,
            'lon': p.lon if p.consent_carte else None,
        }
        if rep.audio:
            item['audio_url'] = request.build_absolute_uri(rep.audio.url)
        if rep.video:
            item['video_url'] = request.build_absolute_uri(rep.video.url)
        if thumb_url:
            item['thumbnail_url'] = thumb_url
        if photo_url:
            item['photo_url'] = photo_url
        data.append(item)
        reponses_publiques.append(rep)
        if rep.question_id and rep.question_id not in questions_vues_reponses:
            questions_vues_reponses[rep.question_id] = rep.question_texte
        if len(data) >= 80:
            break

    # Alterner par auteur (en mettant les voix vedettes en tête) pour que l'accueil montre toujours des visages variés.
    vedettes_items = [it for it in data if it.get('est_en_vedette')]
    autres_items = [it for it in data if not it.get('est_en_vedette')]
    data = _intercaler_par_auteur(vedettes_items + autres_items, cle_auteur=lambda it: it['username'])[:50]

    qv_publiees = list(
        QuestionVillage.objects
        .filter(publie=True)
        .select_related('auteur', 'auteur__profile')
        .order_by('-created')[:50]
    )
    qv_par_slug = {qv.slug: _formater_question_village(qv, request=request) for qv in qv_publiees}

    def _entree_q(qid, qtexte):
        entree = {'id': qid, 'texte': qtexte}
        qv_info = qv_par_slug.get(qid)
        if qv_info:
            entree.update({
                'phrase_cle': qv_info['phrase_cle'],
                'porteur_nom': qv_info['porteur_nom'],
                'porteur_village': qv_info['porteur_village'],
                'porteur_photo': qv_info['porteur_photo'],
                'porteur_username': qv_info['porteur_username'],
                'porteur_signature': qv_info['porteur_signature'],
                'contexte': qv_info['contexte'],
                'amorces': qv_info['amorces_perso'],
                'video_url': qv_info['video_url'],
                'thumbnail_url': qv_info['thumbnail_url'],
            })
        return entree

    questions = []
    ids_q_ajoutes = set()
    if vedette and vedette.question_id:
        questions.append(_entree_q(vedette.question_id, vedette.question_texte))
        ids_q_ajoutes.add(vedette.question_id)
    for qv in qv_publiees[:12]:
        if qv.slug not in ids_q_ajoutes:
            questions.append(_entree_q(qv.slug, qv.texte))
            ids_q_ajoutes.add(qv.slug)
    for q in QUESTIONS_QDJ:
        if q['id'] not in ids_q_ajoutes:
            questions.append(_entree_q(q['id'], q['texte']))
            ids_q_ajoutes.add(q['id'])
    for qid, qtexte in questions_vues_reponses.items():
        if qid not in ids_q_ajoutes:
            questions.append(_entree_q(qid, qtexte))
            ids_q_ajoutes.add(qid)

    # Tendance : l'élan récent des voix publiques (Yonathan, 21/12/26 : « celles qui sont trending »).
    from .tendances import en_vogue, scores_par_question
    scores = scores_par_question((r.question_id, r.created, r.nb_resonances) for r in reponses_publiques)
    relais = Counter(r.question_id for r in reponses_publiques if r.relais_par_id)
    for q in questions:
        q['tendance'] = round(scores.get(q['id'], 0.0), 3)
        q['relais'] = relais.get(q['id'], 0)

    # Sélectionner jusqu'à 6 « Perles des voix du village » (pépites, sagesse/humour/lumineux, nouvelles voix)
    def _score_perle(it):
        nu = it.get('nuances') or {}
        nuances_riches = nu.get('sagesse', 0) + nu.get('humour', 0) + nu.get('lumineux', 0)
        return (
            1 if it.get('est_pepite') else 0,
            nuances_riches,
            1 if it.get('nouvelle_voix') else 0,
            it.get('nb_resonances', 0),
        )

    candidats_perles = [it for it in data if (it.get('citation') or it.get('texte'))]
    candidats_perles.sort(key=_score_perle, reverse=True)
    perles = _intercaler_par_auteur(candidats_perles, cle_auteur=lambda it: it['username'])[:6]

    resp = JsonResponse({
        'question_vedette': vedette.question_texte if vedette else None,
        'question_vedette_id': vedette.question_id if vedette else None,
        'questions': questions,
        'tendances': en_vogue(scores, exclure=[vedette.question_id] if vedette else []),
        'reponses': data,
        'perles': perles,
    }, json_dumps_params={'ensure_ascii': False})
    resp['Access-Control-Allow-Origin'] = '*'
    resp['Cache-Control'] = 'public, max-age=300'
    return resp


@login_required
@require_http_methods(["POST"])
def api_micro_ouvert_consent(request, question_id):
    """Met à jour les consentements d'une réponse QDJ (Micro Ouvert)."""
    rep = ReponseQDJ.objects.filter(user=request.user, question_id=question_id).first()
    if not rep:
        return JsonResponse({'erreur': 'Réponse introuvable.'}, status=404)
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({'erreur': 'JSON invalide.'}, status=400)
    from django.conf import settings as _settings
    veut_publier = bool(data.get('consent_profil')) or bool(data.get('consent_accueil'))
    if veut_publier and getattr(_settings, 'MICRO_OUVERT_UI_SIMPLIFIEE', False) and not a_consentement_publication(request.user):
        return JsonResponse(
            {'erreur': "Autorise d'abord la publication de tes contributions (neovillage-pub-v1) dans Mes droits & données."},
            status=403,
        )
    if 'consent_profil' in data:
        rep.consent_profil = bool(data['consent_profil'])
    if 'consent_accueil' in data:
        rep.consent_accueil = bool(data['consent_accueil'])
    rep.save(update_fields=['consent_profil', 'consent_accueil'])
    medias.en_arriere_plan(_synchroniser_consentement_voute, rep.pk)
    return JsonResponse({'ok': True, 'consent_profil': rep.consent_profil, 'consent_accueil': rep.consent_accueil})


@login_required
@require_http_methods(["POST"])
def api_audio_upload(request):
    """Upload d'un message vocal QDJ (Micro Ouvert)."""
    fichier = request.FILES.get('audio')
    if not fichier:
        return JsonResponse({'erreur': 'Aucun fichier audio.'}, status=400)
    qid = request.POST.get('question_id', '')
    q = _question_par_id(qid)
    if not q:
        return JsonResponse({'erreur': 'Question introuvable.'}, status=400)
    audio_propre, erreur = medias.preparer_audio(fichier)
    if erreur:
        return JsonResponse({'erreur': erreur}, status=400)
    try:
        try:
            with transaction.atomic():
                rep, _ = ReponseQDJ.objects.get_or_create(
                    user=request.user,
                    question_id=qid,
                    defaults={'question_texte': q['texte'], 'publie': True},
                )
                # Un nouveau vocal est privé tant que la personne n'a pas dit oui, même si l'ancienne réponse était publique.
                rep.consent_profil = request.POST.get('consent_profil') == '1'
                rep.consent_accueil = request.POST.get('consent_accueil') == '1'
                medias_prives.remplacer_medias_reponse(rep, {'audio': audio_propre})
        except Exception:
            logger.exception("Erreur lors de la sauvegarde du message vocal QDJ")
            return JsonResponse({'erreur': 'Erreur lors de la sauvegarde.'}, status=500)
    finally:
        audio_propre.nettoyer()
    _ecrire_qdj_dans_voute(request.user, rep)
    return JsonResponse({'ok': True, 'url': rep.audio.url, 'question_id': qid})


@require_http_methods(["GET", "HEAD"])
def micro_ouvert_media(request, rep_id, kind):
    """Diffusion protégée des médias Micro Ouvert (vidéo, audio, vignette)."""
    rep = get_object_or_404(ReponseQDJ, pk=rep_id)
    return medias_prives.servir_media_micro_ouvert(request, rep, kind)


@login_required
def api_voute_lire(request):
    """
    Retourne les fichiers .md récents dans la voûte du pionnier (JSON).
    Si la voûte n'est pas initialisée, tente de créer la structure automatiquement.
    """
    profile = _profil(request.user)
    if not profile.nc_username:
        return JsonResponse({"fichiers": [], "etat": "non_liee"})

    adapter = VouteAdapter(profile)

    if not profile.voute_initialisee:
        ok = adapter.creer_structure(prenom=request.user.first_name)
        if ok:
            profile.voute_initialisee = True
            profile.save(update_fields=["voute_initialisee"])

    fichiers = adapter.lire_liste("Almanak")

    # Si PROPFIND échoue (Almanak/ absent malgré voute_initialisee=True),
    # on retente une création et on retourne [] proprement.
    if not isinstance(fichiers, list):
        fichiers = []

    return JsonResponse({"fichiers": fichiers[:8], "etat": "ok"})


@login_required
@require_http_methods(["GET"])
def api_voute_brief(request):
    """Lit Almanak/brief-du-jour.md en lecture seule dans la voûte du pionnier."""
    from .rituel import _exiger_pionnier_api, lire_document_voute

    profile, refus = _exiger_pionnier_api(request)
    if refus is not None:
        return refus
    resultat = lire_document_voute(
        profile,
        "Almanak/brief-du-jour.md",
        message_absent="Aucun brief pour aujourd'hui.",
        adapter_cls=VouteAdapter,
    )
    return JsonResponse(resultat)


@login_required
@require_http_methods(["GET"])
def api_voute_debrief(request):
    """Lit Almanak/debrief-du-soir.md en lecture seule dans la voûte du pionnier."""
    from .rituel import _exiger_pionnier_api, lire_document_voute

    profile, refus = _exiger_pionnier_api(request)
    if refus is not None:
        return refus
    resultat = lire_document_voute(
        profile,
        "Almanak/debrief-du-soir.md",
        message_absent="Aucun debrief pour ce soir.",
        adapter_cls=VouteAdapter,
    )
    return JsonResponse(resultat)


@login_required
def api_voute_toutdoux(request):
    """Lit et met à jour Almanak/Tout-doux Liste.md dans la voûte du pionnier.

    GET  → {ok, taches: [{index, cochee, texte}], nb_total, nb_faites}
    POST → {action: "toggle"|"ajouter"|"supprimer", index?, texte?}
           → {ok, taches: [...]}
    """
    import re as _re
    CHEMIN = "Almanak/Tout-doux Liste.md"

    profile = _profil(request.user)
    if not profile.nc_username:
        return JsonResponse({"ok": False, "etat": "non_liee"})
    adapter = VouteAdapter(profile)

    def _lire_taches():
        contenu = adapter.lire_contenu(CHEMIN) or ""
        corps = contenu
        if contenu.startswith("---"):
            fin = contenu.find("---", 3)
            if fin != -1:
                corps = contenu[fin + 3:].lstrip("\n")
        lignes = corps.splitlines()
        taches = []
        for i, ligne in enumerate(lignes):
            m = _re.match(r'^- \[( |x|X)\] (.+)', ligne)
            if m:
                taches.append({"index": i, "cochee": m.group(1).lower() == "x", "texte": m.group(2).strip()})
        return lignes, taches

    def _ecrire_lignes(lignes):
        from datetime import date
        entete = f"---\ntype: toutdoux\ncreated: {date.today().isoformat()}\n---\n\n"
        raw = adapter.lire_contenu(CHEMIN) or ""
        if raw.startswith("---"):
            fin = raw.find("---", 3)
            if fin != -1:
                adapter.ecrire(CHEMIN, raw[:fin + 3] + "\n\n" + "\n".join(lignes) + "\n")
            else:
                adapter.ecrire(CHEMIN, entete + "\n".join(lignes) + "\n")
        else:
            adapter.ecrire(CHEMIN, entete + "\n".join(lignes) + "\n")

    if request.method == "POST":
        try:
            data = json.loads(request.body)
        except Exception:
            return JsonResponse({"ok": False, "erreur": "JSON invalide"}, status=400)
        action = data.get("action", "")
        lignes, _ = _lire_taches()

        if action == "toggle":
            idx = data.get("index")
            if idx is None or not (0 <= idx < len(lignes)):
                return JsonResponse({"ok": False, "erreur": "Index invalide"}, status=400)
            if "- [ ]" in lignes[idx]:
                lignes[idx] = lignes[idx].replace("- [ ]", "- [x]", 1)
            elif "- [x]" in lignes[idx] or "- [X]" in lignes[idx]:
                import re as r2
                lignes[idx] = r2.sub(r'- \[[xX]\]', '- [ ]', lignes[idx], count=1)
            _ecrire_lignes(lignes)

        elif action == "ajouter":
            texte = (data.get("texte") or "").strip()
            if not texte:
                return JsonResponse({"ok": False, "erreur": "Texte vide"}, status=400)
            # Chercher la dernière ligne non vide pour insérer juste après
            lignes.append(f"- [ ] {texte}")
            _ecrire_lignes(lignes)

        elif action == "supprimer":
            idx = data.get("index")
            if idx is None or not (0 <= idx < len(lignes)):
                return JsonResponse({"ok": False, "erreur": "Index invalide"}, status=400)
            lignes.pop(idx)
            _ecrire_lignes(lignes)
        else:
            return JsonResponse({"ok": False, "erreur": "Action inconnue"}, status=400)

        # Relire pour retourner l'état à jour
        _, taches = _lire_taches()
        return JsonResponse({"ok": True, "taches": taches,
                             "nb_total": len(taches),
                             "nb_faites": sum(1 for t in taches if t["cochee"])})

    # GET
    contenu_brut = adapter.lire_contenu(CHEMIN)
    if not contenu_brut:
        return JsonResponse({"ok": False, "etat": "absent", "taches": []})
    _, taches = _lire_taches()
    return JsonResponse({"ok": True, "etat": "ok", "taches": taches,
                         "nb_total": len(taches),
                         "nb_faites": sum(1 for t in taches if t["cochee"])})


HABITUDES_CHEMIN = "Almanak/Habitudes.md"
HABITUDES_MAX = 6
HABITUDES_JOURS = 61


def _parse_habitudes(contenu: str):
    """
    Parse Almanak/Habitudes.md → (liste_noms, coches_dict)
    coches_dict = { 'YYYY-MM-DD': {0, 2, 4} }
    """
    import re as _re
    corps = contenu
    if contenu.startswith("---"):
        fin = contenu.find("---", 3)
        if fin != -1:
            corps = contenu[fin + 3:].lstrip("\n")

    liste = []
    coches = {}
    section = None
    for ligne in corps.splitlines():
        h = ligne.strip()
        if h == "## Objectifs":
            section = "objectifs"
        elif h == "## Coches":
            section = "coches"
        elif h.startswith("## "):
            section = None
        elif section == "objectifs" and h.startswith("- "):
            nom = h[2:].strip()
            if nom and len(liste) < HABITUDES_MAX:
                liste.append(nom)
        elif section == "coches" and h:
            m = _re.match(r'^(\d{4}-\d{2}-\d{2}):\s*([\d,\s]*)$', h)
            if m:
                date_str = m.group(1)
                indices_str = m.group(2).strip()
                indices = set()
                if indices_str:
                    for x in indices_str.split(','):
                        x = x.strip()
                        if x.isdigit():
                            indices.add(int(x))
                coches[date_str] = indices
    return liste, coches


def _serialiser_habitudes(liste: list, coches: dict) -> str:
    from datetime import date
    aujourd_hui = date.today().isoformat()
    entete = f"---\ntype: habitudes\ncreated: {aujourd_hui}\n---\n\n"
    corps = "## Objectifs\n"
    for nom in liste:
        corps += f"- {nom}\n"
    corps += "\n## Coches\n"
    for date_str in sorted(coches.keys(), reverse=True):
        indices = coches[date_str]
        if indices:
            corps += f"{date_str}: {','.join(str(i) for i in sorted(indices))}\n"
    return entete + corps


def _calculer_serie(idx: int, coches: dict, aujourd_hui) -> int:
    """Nombre de jours d'affilée (streak) pour l'habitude d'index idx, à partir d'aujourd'hui."""
    from datetime import timedelta
    serie = 0
    jour = aujourd_hui
    while True:
        date_str = jour.isoformat()
        if idx in coches.get(date_str, set()):
            serie += 1
            jour = jour - timedelta(days=1)
        else:
            break
    return serie


@login_required
def api_voute_habitudes(request):
    """Lit et met à jour Almanak/Habitudes.md dans la voûte du pionnier.

    GET  → {ok, habitudes:[{nom,serie}], coches:{'YYYY-MM-DD':[0,2]}, etat}
    POST {action:"toggle", index:N, date:"YYYY-MM-DD"}
         {action:"ajouter", nom:"..."}
         {action:"renommer", index:N, nom:"..."}
         {action:"supprimer", index:N}
    """
    from datetime import date, timedelta, datetime as _dt
    CHEMIN = HABITUDES_CHEMIN

    profile = _profil(request.user)
    if not profile.nc_username:
        return JsonResponse({"ok": False, "etat": "non_liee"})
    adapter = VouteAdapter(profile)

    aujourd_hui = date.today()
    fenetre_debut = (aujourd_hui - timedelta(days=HABITUDES_JOURS - 1)).isoformat()

    def _lire():
        contenu = adapter.lire_contenu(CHEMIN) or ""
        return _parse_habitudes(contenu)

    def _ecrire(liste, coches):
        coches_nettoyees = {d: v for d, v in coches.items() if d >= fenetre_debut and v}
        adapter.ecrire(CHEMIN, _serialiser_habitudes(liste, coches_nettoyees))

    def _enrichir(liste, coches):
        return [{"nom": nom, "serie": _calculer_serie(i, coches, aujourd_hui)}
                for i, nom in enumerate(liste)]

    def _coches_json(coches):
        return {d: sorted(v) for d, v in coches.items()}

    if request.method == "POST":
        try:
            data = json.loads(request.body)
        except Exception:
            return JsonResponse({"ok": False, "erreur": "JSON invalide"}, status=400)

        action = data.get("action", "")
        liste, coches = _lire()

        if action == "toggle":
            idx = data.get("index")
            date_str = data.get("date", aujourd_hui.isoformat())
            if not isinstance(idx, int) or not (0 <= idx < len(liste)):
                return JsonResponse({"ok": False, "erreur": "Index invalide"}, status=400)
            try:
                _dt.strptime(date_str, "%Y-%m-%d")
            except ValueError:
                return JsonResponse({"ok": False, "erreur": "Date invalide"}, status=400)
            ensemble = coches.setdefault(date_str, set())
            if idx in ensemble:
                ensemble.discard(idx)
            else:
                ensemble.add(idx)
            _ecrire(liste, coches)

        elif action == "ajouter":
            nom = (data.get("nom") or "").strip()[:100]
            if not nom:
                return JsonResponse({"ok": False, "erreur": "Nom vide"}, status=400)
            if len(liste) >= HABITUDES_MAX:
                return JsonResponse({"ok": False, "erreur": f"Maximum {HABITUDES_MAX} habitudes atteint"}, status=400)
            liste.append(nom)
            _ecrire(liste, coches)

        elif action == "renommer":
            idx = data.get("index")
            nom = (data.get("nom") or "").strip()[:100]
            if not isinstance(idx, int) or not (0 <= idx < len(liste)):
                return JsonResponse({"ok": False, "erreur": "Index invalide"}, status=400)
            if not nom:
                return JsonResponse({"ok": False, "erreur": "Nom vide"}, status=400)
            liste[idx] = nom
            _ecrire(liste, coches)

        elif action == "supprimer":
            idx = data.get("index")
            if not isinstance(idx, int) or not (0 <= idx < len(liste)):
                return JsonResponse({"ok": False, "erreur": "Index invalide"}, status=400)
            nouvelles_coches = {}
            for d, ensemble in coches.items():
                nouvel_ensemble = set()
                for i in ensemble:
                    if i < idx:
                        nouvel_ensemble.add(i)
                    elif i > idx:
                        nouvel_ensemble.add(i - 1)
                if nouvel_ensemble:
                    nouvelles_coches[d] = nouvel_ensemble
            liste.pop(idx)
            coches = nouvelles_coches
            _ecrire(liste, coches)

        else:
            return JsonResponse({"ok": False, "erreur": "Action inconnue"}, status=400)

        liste, coches = _lire()
        return JsonResponse({
            "ok": True,
            "habitudes": _enrichir(liste, coches),
            "coches": _coches_json(coches),
        })

    # GET
    contenu = adapter.lire_contenu(CHEMIN)
    if not contenu:
        return JsonResponse({"ok": False, "etat": "absent", "habitudes": [], "coches": {}})

    liste, coches = _parse_habitudes(contenu)
    return JsonResponse({
        "ok": True,
        "etat": "ok",
        "habitudes": _enrichir(liste, coches),
        "coches": _coches_json(coches),
    })


# ── Calendrier iCal ─────────────────────────────────────────────────────────

def _parse_ical(contenu: str) -> list:
    """Parse un flux iCal et retourne une liste d'événements.

    Chaque événement : {titre, debut, fin, journee_entiere, description}
    debut/fin : 'YYYY-MM-DD' (date locale, UTC pour les horodatages sans fuseau).
    """
    if not contenu.strip():
        return []

    # Dépliage des lignes de continuation (RFC 5545 §3.1)
    lines = contenu.splitlines()
    unfolded = []
    for line in lines:
        if line.startswith((' ', '\t')) and unfolded:
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)

    def _prop(name, props):
        """Retourne la valeur d'une propriété iCal (insensible à la casse, ignore les params)."""
        name_up = name.upper()
        for key, val in props:
            # La clé peut contenir des paramètres : "DTSTART;TZID=..."
            base = key.split(';')[0].upper()
            if base == name_up:
                return val
        return None

    def _prop_param(name, param, props):
        """Retourne un paramètre de propriété, ex. VALUE pour DTSTART;VALUE=DATE."""
        name_up = name.upper()
        for key, val in props:
            parts = key.split(';')
            if parts[0].upper() == name_up:
                for p in parts[1:]:
                    if '=' in p:
                        k, v = p.split('=', 1)
                        if k.upper() == param.upper():
                            return v
        return None

    def _to_date(dt_str):
        """Convertit une chaîne iCal en 'YYYY-MM-DD'."""
        if not dt_str:
            return None
        s = dt_str.replace('Z', '').replace('-', '').replace(':', '')
        if len(s) >= 8:
            return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
        return None

    evenements = []
    in_event = False
    props = []

    for line in unfolded:
        if line.strip() == 'BEGIN:VEVENT':
            in_event = True
            props = []
        elif line.strip() == 'END:VEVENT':
            in_event = False
            dtstart_val = _prop('DTSTART', props)
            dtend_val   = _prop('DTEND',   props)
            value_param = _prop_param('DTSTART', 'VALUE', props)
            journee_entiere = (value_param == 'DATE') or (dtstart_val and 'T' not in dtstart_val)
            titre = _prop('SUMMARY', props) or ''
            # Désescappe les caractères iCal (\\n, \\,, \\;)
            titre = titre.replace('\\n', '\n').replace('\\,', ',').replace('\\;', ';')
            evenements.append({
                'titre': titre,
                'debut': _to_date(dtstart_val),
                'fin':   _to_date(dtend_val),
                'journee_entiere': journee_entiere,
                'description': (_prop('DESCRIPTION', props) or '').replace('\\n', '\n'),
            })
        elif in_event and ':' in line:
            key, _, val = line.partition(':')
            props.append((key, val))

    return evenements


@login_required
def api_calendrier(request):
    """Lit le calendrier iCal du pionnier et retourne ses événements.

    GET  → {ok, etat, evenements: [{titre, debut, fin, journee_entiere}]}
           etat: 'non_configure' si ical_url vide
    POST {action:'sauvegarder_url', ical_url:'...'} → sauvegarde l'URL
    """
    import urllib.request
    profile = request.user.profile

    if request.method == 'POST':
        data = json.loads(request.body)
        if data.get('action') == 'sauvegarder_url':
            url = (data.get('ical_url') or '').strip()
            profile.ical_url = url
            profile.save(update_fields=['ical_url'])
            return JsonResponse({'ok': True})
        return JsonResponse({'ok': False, 'erreur': 'Action inconnue'}, status=400)

    # GET
    if not profile.ical_url:
        return JsonResponse({'ok': False, 'etat': 'non_configure', 'evenements': []})

    try:
        req = urllib.request.Request(
            profile.ical_url,
            headers={'User-Agent': 'Almanak/1.0'},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            contenu = resp.read().decode('utf-8', errors='replace')
    except Exception:
        return JsonResponse({'ok': False, 'etat': 'erreur_reseau', 'evenements': []})

    evenements = _parse_ical(contenu)
    return JsonResponse({'ok': True, 'etat': 'ok', 'evenements': evenements})


@login_required
def api_voute_escalier(request):
    """Lit et met à jour Almanak/Escalier.md dans la voûte du pionnier.

    GET  → {ok, contenu, intention} (intention = première ligne non vide du corps)
    POST → {intention: "..."} → écrit l'intention dans le fichier
    """
    CHEMIN = "Almanak/Escalier.md"
    profile = _profil(request.user)
    if not profile.nc_username:
        return JsonResponse({"ok": False, "etat": "non_liee"})
    adapter = VouteAdapter(profile)

    if request.method == "POST":
        try:
            data = json.loads(request.body)
        except Exception:
            return JsonResponse({"ok": False, "erreur": "JSON invalide"}, status=400)
        intention = (data.get("intention") or "").strip()
        if not intention:
            return JsonResponse({"ok": False, "erreur": "Intention vide"}, status=400)
        from datetime import date
        contenu_nouveau = (
            f"---\ntype: escalier\ncreated: {date.today().isoformat()}\n---\n\n"
            f"# La UNE chose aujourd'hui\n\n{intention}\n"
        )
        ok = adapter.ecrire(CHEMIN, contenu_nouveau)
        return JsonResponse({"ok": ok, "intention": intention if ok else ""})

    # GET
    contenu = adapter.lire_contenu(CHEMIN)
    if not contenu:
        return JsonResponse({"ok": False, "etat": "absent", "intention": "", "contenu": ""})
    corps = contenu
    if contenu.startswith("---"):
        fin = contenu.find("---", 3)
        if fin != -1:
            corps = contenu[fin + 3:].lstrip("\n")
    # Extraire la première ligne non vide et non-titre comme "intention"
    intention = ""
    for ligne in corps.splitlines():
        ligne = ligne.strip()
        if ligne and not ligne.startswith("#"):
            intention = ligne
            break
    return JsonResponse({"ok": True, "etat": "ok", "contenu": corps, "intention": intention})


def mes_droits(request):
    from config.geocodage import resoudre_coordonnees_village

    profil_connecte = _profil(request.user) if request.user.is_authenticated else None
    if request.method == "POST" and request.user.is_authenticated:
        action = request.POST.get("action", "")
        if action == "accorder_consentement":
            enregistrer_consentement_publication(
                request.user,
                accorde=True,
                source=ConsentementPublication.SOURCE_MES_DROITS,
            )
            flash.success(request, "Ton autorisation explicite de publication est enregistrée ✦")
            return redirect("/mes-droits/")
        if action == "retirer_consentement":
            with transaction.atomic():
                enregistrer_consentement_publication(
                    request.user,
                    accorde=False,
                    source=ConsentementPublication.SOURCE_MES_DROITS,
                )
                ReponseQDJ.objects.filter(user=request.user).update(
                    consent_profil=False,
                    consent_accueil=False,
                )
            flash.success(
                request,
                "Ton autorisation de publication a été retirée et tes contributions existantes sont repassées en privé.",
            )
            return redirect("/mes-droits/")
        if action == "accorder_carte" and profil_connecte is not None:
            if not (profil_connecte.village or "").strip():
                flash.error(
                    request,
                    "Indique d'abord ton village d'attache dans Mon Almanak avant d'activer la carte.",
                )
                return redirect("/profil/")
            with transaction.atomic():
                coords = resoudre_coordonnees_village(profil_connecte.village)
                profil_connecte.lat, profil_connecte.lon = coords if coords else (None, None)
                profil_connecte.save(update_fields=["lat", "lon"])
                enregistrer_consentement_carte(
                    request.user,
                    accorde=True,
                    source=ConsentementPublication.SOURCE_MES_DROITS,
                )
            flash.success(
                request,
                "Ta fiche publique est maintenant affichée à l'échelle de ton village sur la carte NeoVillage ✦",
            )
            return redirect("/mes-droits/")
        if action == "retirer_carte" and profil_connecte is not None:
            with transaction.atomic():
                profil_connecte.lat = None
                profil_connecte.lon = None
                profil_connecte.save(update_fields=["lat", "lon"])
                enregistrer_consentement_carte(
                    request.user,
                    accorde=False,
                    source=ConsentementPublication.SOURCE_MES_DROITS,
                )
            flash.success(
                request,
                "Ta fiche a été retirée immédiatement de la carte interactive NeoVillage.",
            )
            return redirect("/mes-droits/")

    dernier = dernier_consentement_publication(request.user)
    dernier_carte = dernier_consentement_carte(request.user)
    historique = (
        list(ConsentementPublication.objects.filter(user=request.user).order_by("-created", "-id")[:20])
        if request.user.is_authenticated
        else []
    )
    return render(request, "mes_droits.html", {
        "est_connecte": request.user.is_authenticated,
        "dernier_consentement": dernier,
        "consentement_actif": bool(dernier and dernier.accorde),
        "dernier_consentement_carte": dernier_carte,
        "consentement_carte_actif": bool(profil_connecte and profil_connecte.consent_carte),
        "village_membre": (profil_connecte.village if profil_connecte else ""),
        "historique_consentements": historique,
        "texte_consentement": CONSENTEMENT_PUBLICATION_TEXTE,
        "version_consentement": CONSENTEMENT_PUBLICATION_VERSION,
        "texte_consentement_carte": CONSENTEMENT_CARTE_TEXTE,
        "version_consentement_carte": CONSENTEMENT_CARTE_VERSION,
    })


def _export_mur(user):
    from territories import mur_voute
    from territories.models import PublicationMur

    pubs = (PublicationMur.objects.filter(suivis__personne=user)
            | PublicationMur.objects.filter(commentaires__auteur=user)
            | PublicationMur.objects.filter(auteur=user))
    return [
        {"publication": p.pk, "titre": p.titre_affiche(), "conversation": mur_voute.conversation(p)}
        for p in pubs.distinct().select_related("auteur", "auteur__profile").order_by("cree_le")
    ]


@login_required
def api_exporter_profil(request):
    """Exporte le profil du pionnier en JSON (souveraineté — ses données lui appartiennent)."""
    profile = _profil(request.user)
    from django.utils.timezone import now as _now
    consentements_export = [
        {
            "accorde": c.accorde,
            "version": c.version,
            "identite_membre": c.identite_membre,
            "texte_consentement": c.texte_consentement,
            "source": c.source,
            "created": c.created.isoformat(),
        }
        for c in ConsentementPublication.objects.filter(user=request.user).order_by("-created", "-id")
    ]
    data = {
        "username": request.user.username,
        "email": request.user.email,
        "first_name": request.user.first_name,
        "exporte_le": _now().isoformat(),
        "profil": {
            "nom_artiste": profile.nom_artiste,
            "village": profile.village,
            "consent_carte": bool(profile.consent_carte),
            "consent_carte_le": profile.consent_carte_le.isoformat() if profile.consent_carte_le else None,
            "bio_courte": profile.bio_courte,
            "passions": profile.passions,
            "experience": profile.experience,
            "relations_cherchees": profile.relations_cherchees,
            "offre_culturelle": profile.offre_culturelle,
            "casquettes": profile.casquettes,
            "specialites": profile.specialites,
            "peut_enseigner": profile.peut_enseigner,
            "je_cherche": profile.je_cherche,
            "engagements": profile.engagements,
            "liens": profile.liens,
        },
        "consentements_publication": consentements_export,
        "stats": profile.hud(),
        "fete": ({"jour": profile.fete_jour, "mois": profile.fete_mois,
                  "publique": profile.fete_publique}
                 if profile.fete_mois else None),
        "mots_de_fete_recus": [
            {"de": v.source.username, "annee": v.annee, "message": v.message, "epingle": v.epingle}
            for v in request.user.voeux_recus.select_related("source")
        ],
        # Copie complète des conversations du Mur qu'on suit (décision de Steve, 22/12/26) :
        # à l'export ou au départ seulement ; le reste du temps, des fiches de renvoi.
        "mur": _export_mur(request.user),
    }
    import json as _json
    response = JsonResponse(data, json_dumps_params={"ensure_ascii": False, "indent": 2})
    response["Content-Disposition"] = f'attachment; filename="almanak-{request.user.username}.json"'
    return response


@login_required
@require_http_methods(["POST"])
def api_voute_init(request):
    """Force la (re)création de la structure Almanak/ dans la voûte du pionnier."""
    profile = _profil(request.user)
    if not profile.nc_username:
        return JsonResponse({"ok": False, "erreur": "Aucun username Nextcloud configuré."}, status=400)
    adapter = VouteAdapter(profile)
    ok = adapter.creer_structure(prenom=request.user.first_name)
    if ok:
        profile.voute_initialisee = True
        profile.save(update_fields=["voute_initialisee"])
    return JsonResponse({"ok": ok})


def api_portraits(request):
    """Profils publics pour la carte interactive NeoVillage."""
    from django.conf import settings as _settings

    if getattr(_settings, 'MICRO_OUVERT_UI_SIMPLIFIEE', False):
        from .carte_neovillage import api_carte_neovillage
        return api_carte_neovillage(request)

    profils = (
        UserProfile.objects
        .filter(onboarding_etape__gte=2, user__is_active=True)
        .exclude(village='')
        .exclude(bio_courte='')
        .select_related('user')
        .order_by('-id')
    )
    portraits = []
    for p in profils:
        item = {
            'id': p.user.username,
            'nom': p.nom_artiste or p.user.first_name or p.user.username,
            'village': p.village,
            'citation': p.bio_courte,
            'lien': f'https://almanak.neovillage.org/p/{p.user.username}/',
            'photo': request.build_absolute_uri(p.photo.url) if p.photo else None,
            'role': p.role,
            # Lu par l'accueil et /portraits/ de neovillage.org (badge collaborateur).
            'statut': 'collaborateur' if p.is_collaborateur() else 'pionnier',
            # Position seulement avec le consentement à la carte (bêta NeoVillage).
            'lat': p.lat if p.consent_carte else None,
            'lon': p.lon if p.consent_carte else None,
        }
        portraits.append(item)
    resp = JsonResponse({'portraits': portraits}, json_dumps_params={'ensure_ascii': False})
    resp['Access-Control-Allow-Origin'] = '*'
    resp['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return resp


@login_required
def bienvenue(request):
    profile = _profil(request.user)
    return render(request, 'bienvenue.html', {'profile': profile})
