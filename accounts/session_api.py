"""Endpoint de session léger pour relier neovillage.org à almanak.neovillage.org.

Permet au site statique neovillage.org de savoir si le visiteur est connecté à son
Almanak (sans jamais partager le cookie de session sur .neovillage.org, préservant
ainsi l'isolation d'atelier.neovillage.org et de test.neovillage.org).

Sécurité :
- Lecture seule (GET / OPTIONS).
- CORS strictement limité aux origines autorisées (jamais '*' avec credentials).
- Cache-Control: no-store, private + Vary: Origin, Cookie.
- Données minimales non sensibles (Loi 25 : aucun courriel, aucun téléphone).
"""

import re

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from profiles.models import Notification, UserProfile

ORIGINS_AUTORISES = frozenset({
    "https://neovillage.org",
    "https://www.neovillage.org",
    "https://almanak.neovillage.org",
    "https://test.neovillage.org",
})

_LOCAL_ORIGIN_RE = re.compile(r"^http://(localhost|127\.0\.0\.1)(:\d+)?$")


def _origin_autorise(origin: str) -> str:
    if not origin:
        return ""
    if origin in ORIGINS_AUTORISES:
        return origin
    if getattr(settings, "DEBUG", False) and _LOCAL_ORIGIN_RE.match(origin):
        return origin
    return ""


def _appliquer_entetes(request, response: HttpResponse) -> HttpResponse:
    origin = _origin_autorise((request.META.get("HTTP_ORIGIN") or "").strip())
    if origin:
        response["Access-Control-Allow-Origin"] = origin
        response["Access-Control-Allow-Credentials"] = "true"
        response["Access-Control-Allow-Methods"] = "GET, OPTIONS"
        response["Access-Control-Allow-Headers"] = "Content-Type"
        response["Access-Control-Max-Age"] = "600"
    response["Vary"] = "Origin, Cookie"
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    response["Pragma"] = "no-cache"
    return response


def _initiales(nom: str) -> str:
    mots = [m for m in re.split(r"[\s._-]+", (nom or "").strip()) if m]
    if not mots:
        return "?"
    if len(mots) == 1:
        return mots[0][:2].upper()
    return (mots[0][0] + mots[1][0]).upper()


def _badge_role(user, profile: UserProfile) -> str:
    if user.is_superuser or profile.is_superadmin():
        return "Superadmin"
    if profile.role == UserProfile.ADMIN:
        return "Admin"
    if profile.is_collaborateur():
        return "Collaborateur"
    return "Pionnier Néovillage"


@never_cache
@require_http_methods(["GET", "OPTIONS"])
def api_session(request):
    if request.method == "OPTIONS":
        return _appliquer_entetes(request, HttpResponse(status=204))

    if not request.user.is_authenticated:
        return _appliquer_entetes(request, JsonResponse({"connecte": False}))

    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    prenom = (
        (request.user.first_name or "").strip()
        or (getattr(profile, "nom_artiste", "") or "").strip()
        or request.user.username
    )
    nb_notifs = Notification.objects.filter(user=request.user, lu=False).count()
    est_superadmin = bool(request.user.is_superuser or profile.is_superadmin())
    est_editeur = bool(profile.is_editeur())
    est_collaborateur = bool(profile.is_collaborateur())

    avatar_url = ""
    if profile.photo:
        try:
            avatar_url = request.build_absolute_uri(profile.photo.url)
        except Exception:
            avatar_url = ""

    base = request.build_absolute_uri("/").rstrip("/")
    liens = {
        "almanak": f"{base}/profil/",
        "mur": f"{base}/mur/",
        "atelier": f"{base}/atelier/",
        "micro_ouvert": f"{base}/questions/",
        "invites": f"{base}/inviter/",
        "notifications": f"{base}/notifications/",
        "reglages": f"{base}/reglages/",
        "deconnexion": f"{base}/deconnexion/",
    }
    if est_superadmin:
        liens["super_admin"] = f"{base}/super-admin/"
        liens["sources"] = f"{base}/super-admin/sources/"
    if est_editeur or est_superadmin:
        liens["revue"] = f"{base}/revue/"
        liens["revue_site"] = f"{base}/revue-site/"

    from territories.revue_site import revue_beta_ouverte

    data = {
        "connecte": True,
        "prenom": prenom,
        "username": request.user.username,
        "initiales": _initiales(prenom),
        "avatar_url": avatar_url,
        "role": profile.role,
        "badge": _badge_role(request.user, profile),
        "est_superadmin": est_superadmin,
        "est_editeur": est_editeur,
        "est_collaborateur": est_collaborateur,
        "revue_beta_ouverte": revue_beta_ouverte(),
        "nb_notifications": nb_notifs,
        "liens": liens,
    }
    return _appliquer_entetes(request, JsonResponse(data))
