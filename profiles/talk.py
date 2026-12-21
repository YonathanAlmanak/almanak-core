"""
Intégration Nextcloud Talk — salons communautaires et appels vidéo (21/12/26).

- /salon/creer/          : un pionnier crée un salon de groupe
- /appel/<username>/     : proposer un appel vidéo 1-à-1 (book a call)
- /api/talk/salons/      : liste des salons avec leur lien Talk
"""
import logging
import re

from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.text import slugify

from .models import Salon, UserProfile

logger = logging.getLogger(__name__)

NC_TALK_BASE = "https://atelier.neovillage.org"


@login_required
def creer_salon(request):
    """Un membre crée un salon de groupe communautaire."""
    if request.method != "POST":
        return render(request, "creer_salon.html")

    nom = request.POST.get("nom", "").strip()[:80]
    description = request.POST.get("description", "").strip()[:200]
    acces = request.POST.get("acces", Salon.TOUS)
    if acces not in dict(Salon.ACCES):
        acces = Salon.TOUS

    if not nom:
        return render(request, "creer_salon.html", {"erreur": "Donne un nom à ton salon."})

    slug = slugify(nom)[:50] or "salon"
    base_slug = slug
    n = 2
    while Salon.objects.filter(slug=slug).exists():
        slug = f"{base_slug}-{n}"
        n += 1

    from config.nextcloud import creer_conversation_talk, ajouter_participant_talk

    talk_token = ""
    token, err = creer_conversation_talk(nom, room_type=2)
    if token:
        talk_token = token
        profile = UserProfile.objects.filter(user=request.user).first()
        if profile and profile.nc_username:
            ajouter_participant_talk(token, profile.nc_username)
    else:
        logger.warning("Talk non créé pour salon %s : %s", slug, err)

    salon = Salon.objects.create(
        nom=nom, slug=slug, acces=acces, description=description,
        talk_token=talk_token, cree_par=request.user,
    )

    return redirect(f"/parvis/{salon.slug}/")


@login_required
def proposer_appel(request, username):
    """Book a call — crée ou retrouve une conversation Talk 1-à-1 et redirige."""
    cible = get_object_or_404(User, username=username, is_active=True)
    if cible == request.user:
        return redirect("/profil/")

    profil_cible = UserProfile.objects.filter(user=cible).first()
    if not profil_cible or not profil_cible.nc_username:
        return render(request, "appel_indisponible.html", {
            "cible_nom": (profil_cible.nom_artiste if profil_cible else "") or cible.first_name or username,
        })

    from config.nextcloud import conversation_one_to_one

    token, err = conversation_one_to_one(profil_cible.nc_username)
    if token:
        return redirect(f"{NC_TALK_BASE}/call/{token}")

    logger.warning("Appel Talk échoué %s→%s : %s", request.user.username, username, err)
    return render(request, "appel_indisponible.html", {
        "cible_nom": profil_cible.nom_artiste or cible.first_name or username,
        "erreur": True,
    })


@login_required
def api_salons_talk(request):
    """Liste des salons avec leur lien Talk (JSON)."""
    salons = Salon.objects.order_by("id")
    result = []
    for s in salons:
        if not s.ouvert_a(request.user):
            continue
        result.append({
            "nom": s.nom,
            "slug": s.slug,
            "description": s.description,
            "acces": s.acces,
            "talk_url": s.talk_url(),
            "cree_par": s.cree_par.first_name if s.cree_par else "",
        })
    return JsonResponse({"salons": result})
