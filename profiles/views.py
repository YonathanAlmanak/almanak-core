import json
import uuid
from collections import Counter

import requests as _http

from django.contrib import messages as flash
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import transaction
from django.db.models import Case, Count, Q, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render, redirect
from django.views.decorators.http import require_http_methods

from config.nextcloud import (nouvelles_groupe, sur_la_table, ecrire_dans_voute,
                              creer_voute_pioneer, creer_dossier_dans_voute, deposer_dans_voute,
                              VouteAdapter)
from . import medias
from .models import UserProfile, Notification, Vouch, Conversation, MessageDirect, ReponseQDJ, QUESTIONS_QDJ, Evenement, QuestionVedette, ResonanceMicroOuvert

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



VOUTE_STRUCTURE = ["1-Inbox", "2-Projects", "3-Casquettes", "4-Resources", "5-Archives"]

# Tous les widgets du tableau de bord ; ceux que voit un collaborateur (chantier du 30/11/26).
WIDGETS_TOUS = [
    'micro-ouvert', 'qdj', 'babillard', 'sur-la-table',
    'salon-talk', 'voute', 'pionniers', 'agenda',
    'orenda', 'tout-doux-liste', 'escalier',
    'brief-du-jour', 'debrief-du-soir', 'casquettes', 'habitudes', 'calendrier',
    'parvis', 'offre', 'mes-collaborateurs',
]
# Base (Yonathan, 30/11/26) : son Portrait et le dépôt, rien d'autre. Questions et Le Parvis
# restent dans les onglets ; les widgets se débloqueront avec le temps.
WIDGETS_COLLABORATEUR = []


def _ecrire_qdj_dans_voute(user, rep):
    """Écrit/met à jour une réponse QDJ dans la voûte Nextcloud du pionnier."""
    try:
        profile = user.profile
    except Exception:
        return
    if not profile.nc_username or not profile.voute_initialisee:
        return

    adapter = VouteAdapter(profile)
    date_str = rep.created.strftime('%Y-%m-%d')

    # Dossiers
    adapter.creer_dossier("Almanak/Questions du jour")
    if rep.video:
        adapter.creer_dossier("Almanak/Questions du jour/videos")

    # Vidéo — upload binaire
    video_ref = ""
    if rep.video:
        try:
            video_nom = f"{date_str}-{rep.question_id}.mp4"
            video_chemin = f"Almanak/Questions du jour/videos/{video_nom}"
            rep.video.open('rb')
            octets = rep.video.read()
            rep.video.close()
            if adapter.deposer(video_chemin, octets, "video/mp4"):
                video_ref = f"\n[▶ Vidéo](videos/{video_nom})\n"
        except Exception:
            pass

    # Fichier Markdown
    md = f"""---
type: question-du-jour
question_id: {rep.question_id}
created: {date_str}
publie: {"true" if rep.publie else "false"}
---

# {rep.question_texte}

"""
    if rep.citation:
        md += f"> « {rep.citation} »\n\n"
    if rep.corps:
        md += rep.corps.strip() + "\n"
    md += video_ref

    chemin = f"Almanak/Questions du jour/{date_str} — {rep.question_id}.md"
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
    reponses = list(ReponseQDJ.objects.filter(user=user, publie=True).values_list('question_id', 'citation')[:10])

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
    for qid, citation in reponses:
        if citation:
            md += f"- **{qid}** : « {citation} »\n"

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
    from django.utils import timezone as _tz
    profile = _profil(request.user)
    profile.derniere_activite = _tz.now()
    profile.save(update_fields=['derniere_activite'])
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
    orenda = profile.orenda_score()
    # SVG arc : circumférence du cercle r=54 ≈ 339.3
    # dashoffset = 339.3 * (1 - score/100) → arc rempli de score%
    orenda_offset = round(339.3 * (1 - orenda / 100), 1)
    hud_data = profile.hud()
    return render(request, "profil.html", {
        "profile": profile,
        "est_collaborateur": est_collaborateur,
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
        "orenda_score": orenda,
        "orenda_offset": orenda_offset,
        "hud_data": hud_data,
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
                # Voûte allégée : pas de 2-Projects ; Alma garde le Portrait dans sa mémoire.
                _ecrire_alma_contexte(request.user)
            elif profile.nc_username:
                contenu = _profil_vers_md(profile)
                VouteAdapter(profile).ecrire("Almanak/2-Projects/Mon profil Almanak.md", contenu)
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
    profil_obj = _profil(pionnier)
    est_moi = request.user.is_authenticated and request.user == pionnier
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
    # Vouches (garants + témoignages)
    vouches = Vouch.objects.filter(cible=pionnier).select_related("source__profile")[:8]
    vouches_avec_message = Vouch.objects.filter(
        cible=pionnier
    ).exclude(message="").select_related("source__profile")[:5]
    nb_vouches = Vouch.objects.filter(cible=pionnier).count()
    j_ai_vouche = (
        request.user.is_authenticated
        and not est_moi
        and Vouch.objects.filter(source=request.user, cible=pionnier).exists()
    )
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

    return render(request, "profil_public.html", {
        "pionnier": pionnier,
        "profil": profil_obj,
        "est_moi": est_moi,
        "est_connecte": request.user.is_authenticated,
        "talk_salon": talk_salon,
        "talk_dm": talk_dm,
        "peut_ecrire": peut_ecrire,
        "offres": offres,
        "est_collaborateur": profil_obj.is_collaborateur(),
        "parrain": profil_obj.parrain,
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

    fichier = request.FILES["photo"]

    types_autorises = {"image/jpeg", "image/png", "image/webp"}
    if fichier.content_type not in types_autorises:
        return JsonResponse({"erreur": "Format non accepté (JPEG, PNG ou WebP)"}, status=400)

    if fichier.size > 5 * 1024 * 1024:
        return JsonResponse({"erreur": "Photo trop lourde (5 Mo max)"}, status=400)

    profile = _profil(request.user)
    if profile.photo:
        profile.photo.delete(save=False)

    profile.photo = fichier
    try:
        profile.save()
    except Exception as e:
        return JsonResponse({"erreur": f"Erreur lors de la sauvegarde : {e}"}, status=500)

    return JsonResponse({"ok": True, "url": profile.photo.url})


@login_required
@require_http_methods(["POST"])
def api_photo_action_upload(request):
    if "photo_action" not in request.FILES:
        return JsonResponse({"erreur": "Aucune photo"}, status=400)
    fichier = request.FILES["photo_action"]
    if fichier.content_type not in {"image/jpeg", "image/png", "image/webp"}:
        return JsonResponse({"erreur": "Format non accepté (JPEG, PNG ou WebP)"}, status=400)
    if fichier.size > 5 * 1024 * 1024:
        return JsonResponse({"erreur": "Photo trop lourde (5 Mo max)"}, status=400)
    profile = _profil(request.user)
    if profile.photo_action:
        profile.photo_action.delete(save=False)
    profile.photo_action = fichier
    profile.save()
    return JsonResponse({"ok": True, "url": profile.photo_action.url})


@login_required
@require_http_methods(["POST"])
def api_banniere_upload(request):
    if "banniere" not in request.FILES:
        return JsonResponse({"erreur": "Aucune image"}, status=400)

    fichier = request.FILES["banniere"]

    types_autorises = {"image/jpeg", "image/png", "image/webp"}
    if fichier.content_type not in types_autorises:
        return JsonResponse({"erreur": "Format non accepté (JPEG, PNG ou WebP)"}, status=400)

    if fichier.size > 8 * 1024 * 1024:
        return JsonResponse({"erreur": "Image trop lourde (8 Mo max)"}, status=400)

    profile = _profil(request.user)
    if profile.photo_banniere:
        profile.photo_banniere.delete(save=False)

    profile.photo_banniere = fichier
    try:
        profile.save()
    except Exception as e:
        return JsonResponse({"erreur": f"Erreur lors de la sauvegarde : {e}"}, status=500)

    return JsonResponse({"ok": True, "url": profile.photo_banniere.url})


@login_required
@require_http_methods(["POST"])
def api_carrousel_photo_upload(request):
    if "photo" not in request.FILES:
        return JsonResponse({"erreur": "Aucune photo"}, status=400)
    fichier = request.FILES["photo"]
    if fichier.content_type not in {"image/jpeg", "image/png", "image/webp"}:
        return JsonResponse({"erreur": "Format non accepté (JPEG, PNG ou WebP)"}, status=400)
    if fichier.size > 8 * 1024 * 1024:
        return JsonResponse({"erreur": "Photo trop lourde (8 Mo max)"}, status=400)
    from django.core.files.storage import default_storage
    from django.core.files.base import ContentFile
    ext = fichier.name.rsplit(".", 1)[-1].lower() if "." in fichier.name else "jpg"
    nom = f"carrousel/{request.user.username}/{uuid.uuid4().hex}.{ext}"
    chemin = default_storage.save(nom, ContentFile(fichier.read()))
    url = default_storage.url(chemin)
    label = request.POST.get("label", "").strip()[:80]
    profile = _profil(request.user)
    photos = list(profile.photos_carrousel or [])
    photos.append({"url": url, "label": label})
    profile.photos_carrousel = photos
    profile.save(update_fields=["photos_carrousel"])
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
    cible = get_object_or_404(User, username=username)
    if cible == request.user:
        return JsonResponse({"erreur": "Tu ne peux pas te voucher toi-même."}, status=400)
    vouch, created = Vouch.objects.get_or_create(source=request.user, cible=cible)
    if created:
        # Notifier la cible
        profil_source = _profil(request.user)
        nom = profil_source.nom_artiste or request.user.first_name or request.user.username
        village = f" de {profil_source.village}" if profil_source.village else ""
        texte = f"{nom}{village} a confirmé sa confiance en toi."
        lien = f"/p/{request.user.username}/"
        Notification.objects.create(
            user=cible, type=Notification.NOUVEAU_PIONNIER,
            texte=texte, lien=lien,
        )
    nb = Vouch.objects.filter(cible=cible).count()
    return JsonResponse({"ok": True, "cree": created, "nb_vouches": nb})


@login_required
@require_http_methods(["POST"])
def api_unvouch(request, username):
    cible = get_object_or_404(User, username=username)
    Vouch.objects.filter(source=request.user, cible=cible).delete()
    nb = Vouch.objects.filter(cible=cible).count()
    return JsonResponse({"ok": True, "nb_vouches": nb})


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
    qs = (
        UserProfile.objects
        .filter(onboarding_etape__gte=1)
        .select_related("user")
        .order_by("-id")
    )
    q_specialite = request.GET.get("specialite", "").strip()
    q_village = request.GET.get("village", "").strip()
    q_enseigne = request.GET.get("enseigne", "").strip()

    if q_specialite:
        qs = qs.filter(specialites__icontains=q_specialite)
    if q_village:
        qs = qs.filter(village__icontains=q_village)
    if q_enseigne:
        qs = qs.filter(peut_enseigner__icontains=q_enseigne)

    villages = (
        UserProfile.objects
        .filter(onboarding_etape__gte=1)
        .exclude(village="")
        .values_list("village", flat=True)
        .distinct()
        .order_by("village")
    )

    return render(request, "pionniers.html", {
        "profils": qs,
        "est_connecte": request.user.is_authenticated,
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
    profile = _profil(request.user)
    section_active = request.GET.get("section", "ma_voute")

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
                profile.nc_externe_token = token_entrant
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

    return render(request, "reglages.html", {
        "profile": profile,
        "engagements_json": json.dumps(profile.engagements or [], ensure_ascii=False),
        "liens_json": json.dumps(profile.liens or [], ensure_ascii=False),
        "section_active": section_active,
        "widgets_caches": widgets_caches_liste,
    })


# ── Questions du jour (Vox Pop interne) ──────────────────────────────────────

def _question_par_id(qid):
    return next((q for q in QUESTIONS_QDJ if q['id'] == qid), None)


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
        _ecrire_qdj_dans_voute(rep.user, rep)
        _ecrire_alma_contexte(rep.user)


def questions(request):
    """Le Micro ouvert : trois questions en circulation, puis les voix du village."""
    from django.utils import timezone
    from .affiches import affiche, en_circulation

    q_active = request.GET.get('q')
    u_active = request.GET.get('user')
    moi = request.user if request.user.is_authenticated else None

    # Le public ne voit que ce qui est accepté ; l'auteur revoit aussi ce qu'il garde pour lui.
    visibles = Q(consent_profil=True)
    if moi:
        visibles |= Q(user=moi)
    toutes = ReponseQDJ.objects.filter(visibles, publie=True).select_related('user__profile')
    qs = toutes
    if q_active:
        qs = qs.filter(question_id=q_active)
    if u_active:
        qs = qs.filter(user__username=u_active)

    reactions = {}
    if moi:
        reactions = dict(ResonanceMicroOuvert.objects.filter(user=moi)
                         .values_list('reponse_id', 'type'))

    # Les visages d'abord (Yonathan, 01/12/26), puis le plus récent.
    reponses = list(qs.annotate(sans_visage=Case(When(video='', then=1), default=0))
                    .order_by('sans_visage', '-created')[:60])
    for rep in reponses:
        rep.nom = _nom_public(rep.user)
        rep.question = _sans_orphelin(rep.question_texte)
        rep.affiche = affiche(rep.question_id)
        rep.a_moi = moi is not None and rep.user_id == moi.id
        rep.resonne = reactions.get(rep.id) == 'resonance'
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
        ReponseQDJ.objects.filter(publie=True, consent_profil=True)
            .values('question_id')
            .annotate(n=Count('id'))
            .values_list('question_id', 'n')
    )
    mes_reponses = set(ReponseQDJ.objects.filter(user=moi)
                       .values_list('question_id', flat=True)) if moi else set()

    # Une question montre ses visages dès qu'une vidéo est acceptée ici ; sinon, son dessin.
    # Le cadenas tient aussi en haut de page : jamais une réponse gardée pour soi.
    circulation = en_circulation(timezone.localdate())
    visages = {}
    for rep in (ReponseQDJ.objects.filter(publie=True, consent_profil=True,
                                          question_id__in=[q['id'] for q in circulation])
                .exclude(video='').select_related('user__profile').order_by('-created')[:60]):
        rep.nom = _nom_public(rep.user)
        visages.setdefault(rep.question_id, []).append(rep)

    # Comme au Vox Pop : un onglet par question qui a plusieurs voix.
    onglets = []
    if not (q_active or u_active):
        voix = Counter(r.question_id for r in reponses)
        onglets = [{**q, 'nb': voix[q['id']]} for q in QUESTIONS_QDJ if voix[q['id']] > 1]

    def enrichir(q):
        return {**q, 'texte': _sans_orphelin(q['texte']), 'affiche': affiche(q['id']), 'nb_reponses': counts.get(q['id'], 0),
                'repondu': q['id'] in mes_reponses}

    question_active = _question_par_id(q_active) if q_active else None
    personne = User.objects.filter(username=u_active).first() if u_active else None
    return render(request, 'questions.html', {
        'reponses': reponses,
        'tetes': tetes,
        'circulation': [{**enrichir(q), 'visage': (visages.get(q['id']) or [None])[0],
                         'autres_visages': visages.get(q['id'], [])[1:4]} for q in circulation],
        'onglets': onglets,
        'toutes_questions': [enrichir(q) for q in QUESTIONS_QDJ],
        'question_active': enrichir(question_active) if question_active else None,
        'nom_actif': _nom_public(personne) if personne else u_active,
        'filtre': bool(q_active or u_active),
    })


@login_required
def repondre_qdj(request):
    qid = request.POST.get('question_id') or request.GET.get('q', QUESTIONS_QDJ[0]['id'])
    question = _question_par_id(qid)
    if not question:
        return redirect('/questions/')

    from .affiches import affiche
    question = {**question, 'affiche': affiche(qid)}
    toutes = [{**q, 'texte': _sans_orphelin(q['texte']), 'affiche': affiche(q['id'])} for q in QUESTIONS_QDJ]

    if request.method == 'POST':
        corps = request.POST.get('corps', '').strip()[:1200]
        citation = request.POST.get('citation', '').strip()[:280]
        video = request.FILES.get('video')
        audio = request.FILES.get('audio')
        consent_profil = request.POST.get('consent_profil') == '1'
        consent_accueil = request.POST.get('consent_accueil') == '1'
        existante = ReponseQDJ.objects.filter(user=request.user, question_id=qid).first()
        media_garde = existante and (existante.video or existante.audio)

        erreur = ''
        if not corps and not video and not audio and not media_garde:
            erreur = 'Écris ta réponse, envoie une vidéo ou un message vocal.'
        if not erreur and video:
            erreur = medias.erreur_video(video)
        if not erreur and audio:
            erreur = medias.erreur_audio(audio)
        if erreur:
            # Ce qui a été écrit reste dans le formulaire (un fichier, lui, doit être choisi de nouveau).
            return render(request, 'repondre_qdj.html', {
                'question': question,
                'toutes_questions': toutes,
                'existante': existante,
                'saisie': {'corps': corps, 'citation': citation,
                           'consent_profil': consent_profil, 'consent_accueil': consent_accueil},
                'video_max_mo': medias.VIDEO_MAX_MO,
                'audio_max_mo': medias.AUDIO_MAX_MO,
                'mode': 'texte' if corps and not (video or audio) else 'vocal' if audio and not video else 'video',
                'erreur': erreur,
            })

        # Tout ou rien : jamais une réponse publiée sans le vocal ou la vidéo qui l'accompagne.
        with transaction.atomic():
            rep, _ = ReponseQDJ.objects.get_or_create(
                user=request.user,
                question_id=qid,
                defaults={'question_texte': question['texte'], 'publie': True,
                          'consent_profil': False, 'consent_accueil': False},
            )
            rep.corps = corps
            rep.citation = citation or corps[:180]
            rep.consent_profil = consent_profil
            rep.consent_accueil = consent_accueil
            if video:
                rep.video = medias.nom_discret(video)
                # Une nouvelle vidéo ne garde jamais la vignette de l'ancienne.
                rep.thumbnail = medias.vignette_propre(request.FILES.get('vignette')) or ''
            if audio:
                rep.audio = medias.nom_discret(audio)
            rep.save()

        medias.en_arriere_plan(_copier_reponse_dans_voute, rep.pk)
        from django.utils import timezone as _tz
        _profil(request.user).derniere_activite = _tz.now()
        _profil(request.user).save(update_fields=['derniere_activite'])

        if consent_profil or consent_accueil:
            flash.success(request, "Ta voix est au village ✦")
        else:
            flash.success(request, "Réponse enregistrée ✦ Visible par toi seulement.")
        return redirect('/questions/')

    # GET — afficher le formulaire
    existante = ReponseQDJ.objects.filter(user=request.user, question_id=qid).first()
    return render(request, 'repondre_qdj.html', {
        'question': question,
        'toutes_questions': toutes,
        'existante': existante,
        # La vidéo d'abord : c'est elle qui montre un visage.
        'mode': {'audio': 'vocal', 'texte': 'texte'}.get(existante.type_reponse(), 'video') if existante else 'video',
        'video_max_mo': medias.VIDEO_MAX_MO,
        'audio_max_mo': medias.AUDIO_MAX_MO,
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
    """POST {reponse_id, action: 'resonance'|'passe'|'retirer'} → enregistre la réaction."""
    try:
        data = json.loads(request.body)
        reponse_id = data.get('reponse_id')
        action = data.get('action', 'passe')
        reponse = ReponseQDJ.objects.get(id=reponse_id, publie=True, consent_profil=True)
    except (ReponseQDJ.DoesNotExist, Exception):
        return JsonResponse({'ok': False, 'erreur': 'Introuvable'}, status=404)

    if action == 'retirer':
        ResonanceMicroOuvert.objects.filter(user=request.user, reponse=reponse).delete()
    elif action in ('resonance', 'passe'):
        ResonanceMicroOuvert.objects.update_or_create(
            user=request.user, reponse=reponse, defaults={'type': action})
    else:
        return JsonResponse({'ok': False, 'erreur': 'Action inconnue'}, status=400)
    nb = reponse.resonances.filter(type='resonance').count()
    return JsonResponse({'ok': True, 'nb_resonances': nb})


def api_micro_ouvert_accueil(request):
    """Réponses publiques pour l'accueil Néovillage — CORS ouvert, cache 5 min."""
    vedette = QuestionVedette.objects.filter(active=True).first()
    reponses = (
        ReponseQDJ.objects
        .filter(publie=True, consent_accueil=True)
        .select_related('user__profile')
        .order_by('-created')[:30]
    )
    data = []
    for rep in reponses:
        p = rep.user.profile
        item = {
            'username': rep.user.username,
            'nom': p.nom_artiste or rep.user.first_name or rep.user.username,
            'village': p.village,
            'question': rep.question_texte,
            'question_id': rep.question_id,
            'citation': rep.extrait(),
            'type': rep.type_reponse(),
            'lien_profil': f'https://almanak.neovillage.org/p/{rep.user.username}/',
        }
        if rep.audio:
            item['audio_url'] = request.build_absolute_uri(rep.audio.url)
        if rep.video:
            item['video_url'] = request.build_absolute_uri(rep.video.url)
        if p.photo:
            item['photo_url'] = request.build_absolute_uri(p.photo.url)
        data.append(item)

    resp = JsonResponse({
        'question_vedette': vedette.question_texte if vedette else None,
        'reponses': data,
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
    if 'consent_profil' in data:
        rep.consent_profil = bool(data['consent_profil'])
    if 'consent_accueil' in data:
        rep.consent_accueil = bool(data['consent_accueil'])
    rep.save(update_fields=['consent_profil', 'consent_accueil'])
    return JsonResponse({'ok': True, 'consent_profil': rep.consent_profil, 'consent_accueil': rep.consent_accueil})


@login_required
@require_http_methods(["POST"])
def api_audio_upload(request):
    """Upload d'un message vocal QDJ (Micro Ouvert)."""
    fichier = request.FILES.get('audio')
    if not fichier:
        return JsonResponse({'erreur': 'Aucun fichier audio.'}, status=400)
    erreur = medias.erreur_audio(fichier)
    if erreur:
        return JsonResponse({'erreur': erreur}, status=400)
    qid = request.POST.get('question_id', '')
    q = _question_par_id(qid)
    if not q:
        return JsonResponse({'erreur': 'Question introuvable.'}, status=400)
    rep, _ = ReponseQDJ.objects.get_or_create(
        user=request.user,
        question_id=qid,
        defaults={'question_texte': q['texte'], 'publie': True},
    )
    if rep.audio:
        rep.audio.delete(save=False)
    rep.audio = medias.nom_discret(fichier)
    # Un nouveau vocal est privé tant que la personne n'a pas dit oui, même si l'ancienne réponse était publique.
    rep.consent_profil = request.POST.get('consent_profil') == '1'
    rep.consent_accueil = request.POST.get('consent_accueil') == '1'
    rep.save()
    _ecrire_qdj_dans_voute(request.user, rep)
    return JsonResponse({'ok': True, 'url': rep.audio.url, 'question_id': qid})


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
def api_voute_brief(request):
    """Lit Almanak/brief-du-jour.md dans la voûte du pionnier et retourne le contenu."""
    from datetime import date
    profile = _profil(request.user)
    if not profile.nc_username:
        return JsonResponse({"ok": False, "etat": "non_liee"})
    adapter = VouteAdapter(profile)
    contenu = adapter.lire_contenu("Almanak/brief-du-jour.md")
    if not contenu:
        return JsonResponse({"ok": False, "etat": "absent", "message": "Aucun brief pour aujourd'hui."})
    # Retirer le frontmatter YAML (délimité par ---)
    corps = contenu
    if contenu.startswith("---"):
        fin = contenu.find("---", 3)
        if fin != -1:
            corps = contenu[fin + 3:].lstrip("\n")
    return JsonResponse({"ok": True, "etat": "ok", "contenu": corps, "date": date.today().isoformat()})


@login_required
def api_voute_debrief(request):
    """Lit Almanak/debrief-du-soir.md dans la voûte du pionnier et retourne le contenu."""
    from datetime import date
    profile = _profil(request.user)
    if not profile.nc_username:
        return JsonResponse({"ok": False, "etat": "non_liee"})
    adapter = VouteAdapter(profile)
    contenu = adapter.lire_contenu("Almanak/debrief-du-soir.md")
    if not contenu:
        return JsonResponse({"ok": False, "etat": "absent", "message": "Aucun debrief pour ce soir."})
    corps = contenu
    if contenu.startswith("---"):
        fin = contenu.find("---", 3)
        if fin != -1:
            corps = contenu[fin + 3:].lstrip("\n")
    return JsonResponse({"ok": True, "etat": "ok", "contenu": corps, "date": date.today().isoformat()})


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
    return render(request, "mes_droits.html", {
        "est_connecte": request.user.is_authenticated,
    })


@login_required
def api_exporter_profil(request):
    """Exporte le profil du pionnier en JSON (souveraineté — ses données lui appartiennent)."""
    profile = _profil(request.user)
    from django.utils.timezone import now as _now
    data = {
        "username": request.user.username,
        "email": request.user.email,
        "first_name": request.user.first_name,
        "exporte_le": _now().isoformat(),
        "profil": {
            "nom_artiste": profile.nom_artiste,
            "village": profile.village,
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
        "stats": profile.hud(),
        "orenda_score": profile.orenda_score(),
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
    """Profils publics pour neovillage.org/portraits — CORS ouvert, cache 5 min."""
    profils = (
        UserProfile.objects
        .filter(onboarding_etape__gte=2)
        .exclude(village='')
        .exclude(bio_courte='')
        .select_related('user')
        .order_by('-id')
    )
    portraits = []
    for p in profils:
        if not p.photo:
            continue
        portraits.append({
            'id': p.user.username,
            'nom': p.nom_artiste or p.user.first_name or p.user.username,
            'village': p.village,
            'citation': p.bio_courte,
            'lien': f'https://almanak.neovillage.org/p/{p.user.username}/',
            'photo': request.build_absolute_uri(p.photo.url),
            'statut': 'collaborateur' if p.is_collaborateur() else 'pionnier',
            'lat': p.lat,
            'lon': p.lon,
        })
    resp = JsonResponse({'portraits': portraits}, json_dumps_params={'ensure_ascii': False})
    resp['Access-Control-Allow-Origin'] = '*'
    resp['Cache-Control'] = 'public, max-age=300'
    return resp


@login_required
def bienvenue(request):
    profile = _profil(request.user)
    return render(request, 'bienvenue.html', {'profile': profile})
