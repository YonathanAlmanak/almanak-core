"""Intégration des membres Micro Ouvert à la carte interactive NeoVillage.

Architecture et garanties :
- Un seul moteur Micro Ouvert et une seule identité membre (`User` + `UserProfile`).
- Affichage public sur la carte strictement conditionné à :
  1. un compte actif (`user.is_active=True`) ;
  2. un profil non en attente d'activation C1 (`JetonActivationProfil` absent ou utilisé) ;
  3. un consentement explicite de géolocalisation village (`profile.consent_carte=True`) ;
  4. un village renseigné et résolu à l'échelle municipale uniquement (`lat`, `lon` centroïde).
- Un clic sur un point cartographique mène directement à la fiche publique `/p/<username>/`,
  qui ne présente que les contributions Micro Ouvert explicitement autorisées (`consent_profil=True`).
- Le retrait du consentement (`consent_carte=False` ou retrait `neovillage-pub-v1`) dépublie
  immédiatement le point ou les vidéos (`Cache-Control: no-cache, no-store, must-revalidate`).
"""
from datetime import timedelta
from urllib.parse import quote

from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from config.geocodage import resoudre_coordonnees_village

from .inscription import identite_village, nom_public_utilisateur
from .models import JetonActivationProfil, ReponseQDJ, UserProfile, Vouch
from .toile import decouper_passions_profil, meilleure_photo_profil


def avatar_svg_initiale(lettre):
    """Avatar SVG autonome en data-URI lorsqu'un membre n'a pas encore de photo publique."""
    ch = ((lettre or "?")[:1]).upper()
    if not ch.isalnum():
        ch = "N"
    svg = (
        f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 80 80'>"
        f"<circle cx='40' cy='40' r='40' fill='#1c2a1f'/>"
        f"<circle cx='40' cy='40' r='37' fill='none' stroke='#E1A43B' stroke-width='3'/>"
        f"<text x='40' y='51' text-anchor='middle' font-family='Georgia,serif' "
        f"font-size='32' font-weight='600' fill='#E1A43B'>{ch}</text></svg>"
    )
    return "data:image/svg+xml," + quote(svg)


def resoudre_centroide_profil(profile):
    """Retourne `(lat, lon)` à l'échelle du village pour un profil ayant consenti à la carte."""
    if not profile or not profile.consent_carte:
        return None
    village = (profile.village or "").strip()
    if not village:
        return None
    coords = resoudre_coordonnees_village(village)
    if coords is not None:
        lat, lon = round(float(coords[0]), 4), round(float(coords[1]), 4)
        if profile.lat != lat or profile.lon != lon:
            profile.lat = lat
            profile.lon = lon
            if profile.pk:
                profile.save(update_fields=["lat", "lon"])
        return (lat, lon)
    if profile.lat is not None and profile.lon is not None:
        return (round(float(profile.lat), 4), round(float(profile.lon), 4))
    return None


def construire_points_carte(request):
    """Construit la liste dédupliquée des membres autorisés sur la carte NeoVillage."""
    ids_attente_c1 = set(
        JetonActivationProfil.objects.filter(utilise_le__isnull=True).values_list("user_id", flat=True)
    )
    profils = list(
        UserProfile.objects.filter(consent_carte=True, user__is_active=True)
        .exclude(village="")
        .exclude(user_id__in=ids_attente_c1)
        .select_related("user")
        .order_by("village", "user__id")
    )

    user_ids = [p.user_id for p in profils]
    garants_par_user = {}
    if user_ids:
        for cid in Vouch.objects.filter(cible_id__in=user_ids).values_list("cible_id", flat=True):
            garants_par_user[cid] = garants_par_user.get(cid, 0) + 1
    ids_vouches = set(garants_par_user.keys())
    seuil_nouveau = timezone.now() - timedelta(days=30)
    seuil_initiation = UserProfile.SEUIL_VOUCHES_INITIATION
    reponses_par_user = {}
    if user_ids:
        for rep in (
            ReponseQDJ.objects.filter(
                user_id__in=user_ids,
                publie=True,
                consent_profil=True,
            )
            .order_by("-created", "-id")
        ):
            reponses_par_user.setdefault(rep.user_id, []).append(rep)

    points = []
    usernames_vus = set()
    for p in profils:
        u = p.user
        if u.username in usernames_vus or u.username.lower().startswith("profiltest"):
            continue
        coords = resoudre_centroide_profil(p)
        if coords is None:
            continue
        usernames_vus.add(u.username)

        lat, lon = coords
        nom = nom_public_utilisateur(u)
        identite = identite_village(u)
        reponses_publiques = reponses_par_user.get(u.pk, [])

        vignette_video = ""
        contribs_json = []
        nb_videos = 0
        for rep in reponses_publiques[:6]:
            type_r = rep.type_reponse()
            if type_r == "video":
                nb_videos += 1
                if not vignette_video and rep.thumbnail:
                    vignette_video = request.build_absolute_uri(rep.thumbnail.url)
            contribs_json.append({
                "question_id": rep.question_id,
                "question_texte": rep.question_texte,
                "type_reponse": type_r,
                "extrait": rep.extrait(),
                "duree_texte": rep.duree_texte or "",
                "video_url": request.build_absolute_uri(rep.video.url) if rep.video else "",
                "audio_url": request.build_absolute_uri(rep.audio.url) if rep.audio else "",
                "thumbnail_url": request.build_absolute_uri(rep.thumbnail.url) if rep.thumbnail else "",
            })

        photo_reelle, a_vrai_visage = meilleure_photo_profil(
            request, p, vignette_video=vignette_video
        )
        photo_url = photo_reelle if a_vrai_visage else avatar_svg_initiale(nom)

        citation = (p.bio_courte or "").strip()
        if not citation and contribs_json and contribs_json[0]["extrait"]:
            citation = contribs_json[0]["extrait"]
        if not citation:
            citation = f"Membre du néovillage à {p.village}."

        nb_garants = garants_par_user.get(u.pk, 0)
        en_regle = (not p.is_collaborateur()) or (nb_garants >= seuil_initiation)
        est_nouveau = (u.date_joined >= seuil_nouveau) or (p.is_collaborateur() and nb_garants < seuil_initiation)
        passions = decouper_passions_profil(p, inclure_specialites=True, max_items=4)

        chemin_fiche = f"/p/{u.username}/"
        points.append({
            "id": u.username,
            "username": u.username,
            "nom": nom,
            "identite": identite,
            "village": p.village,
            "citation": citation[:240],
            "lien": request.build_absolute_uri(chemin_fiche),
            "lien_relatif": chemin_fiche,
            "photo": photo_url,
            "a_vrai_visage": a_vrai_visage,
            "initiale": (nom[:1] or "N").upper(),
            "statut": "collaborateur" if p.is_collaborateur() else "pionnier",
            "est_en_vedette": bool(p.est_en_vedette),
            "accredite": (not p.is_collaborateur()) or (u.pk in ids_vouches),
            "nb_garants": nb_garants,
            "seuil_garants": seuil_initiation,
            "en_regle": en_regle,
            "est_nouveau": est_nouveau,
            "passions": passions,
            "bouton": "▶ Voir la fiche & vidéo" if nb_videos else "Voir la fiche publique",
            "lat": lat,
            "lon": lon,
            "nb_contributions_publiques": len(reponses_publiques),
            "nb_videos_publiques": nb_videos,
            "contributions": contribs_json,
        })

    return points


@never_cache
def api_carte_neovillage(request):
    """Flux JSON souverain et sans cache obsolète pour la carte interactive NeoVillage."""
    points = construire_points_carte(request)
    villages_uniques = sorted({pt["village"] for pt in points})
    resp = JsonResponse(
        {
            "portraits": points,
            "membres": points,
            "nb_membres": len(points),
            "nb_villages": len(villages_uniques),
            "villages": villages_uniques,
        },
        json_dumps_params={"ensure_ascii": False},
    )
    resp["Access-Control-Allow-Origin"] = "*"
    resp["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


@never_cache
def carte_neovillage(request):
    """Page interactive mobile et bureau de la carte des membres NeoVillage (`/carte/`)."""
    points = construire_points_carte(request)
    villages = sorted({pt["village"] for pt in points})
    nb_videos = sum(pt["nb_videos_publiques"] for pt in points)
    membre_focus = request.GET.get("membre", "").strip()

    mon_profil = None
    if request.user.is_authenticated:
        mon_profil = UserProfile.objects.filter(user=request.user).only("village", "consent_carte").first()

    resp = render(
        request,
        "carte_neovillage.html",
        {
            "points_carte": points,
            "villages_carte": villages,
            "nb_membres_carte": len(points),
            "nb_villages_carte": len(villages),
            "nb_videos_carte": nb_videos,
            "membre_focus": membre_focus,
            "mon_profil_carte": mon_profil,
        },
    )
    resp["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp
