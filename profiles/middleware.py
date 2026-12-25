"""
Cloisonnement des collaborateurs (chantier collaborateur, 30/11/26).

Fermé par défaut : un collaborateur ne voit que les pages de cette liste.
Une page ajoutée plus tard à Almanak lui reste fermée tant qu'on ne l'ajoute pas ici.
"""
import re

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import redirect

from .models import UserProfile

# Préfixes permis (le chemin doit commencer par l'un d'eux).
CHEMINS_PERMIS = (
    "/profil/",
    "/accueil-alma/",
    "/api/alma/accueil-guide/",
    "/onboarding/",
    "/bienvenue-collaborateur/",
    "/reglages/",
    "/questions/",
    "/messages/",
    "/api/messages/",
    "/parvis/",
    "/offre/",
    "/depot/",
    "/p/",
    "/notifications/",
    "/api/notifications/",
    "/api/profil/",            # photos, carrousel, export
    "/api/question-du-jour/",
    "/api/micro-ouvert/",
    "/micro-ouvert/media/",
    "/mur/media/",
    "/api/portraits/",
    "/pionniers/",
    "/toile/",
    "/api/toile/",
    "/api/passion/moi-aussi/",
    "/portrait/",
    "/api/portrait/",
    "/api/carte/",
    "/carte/",
    "/mes-droits/",
    "/rejoindre/",             # passage à pionnier avec un Bidoo
    "/inscription/",           # création de compte gratuit (autonome ou sur invitation)
    "/activer-profil/",        # activation sécurisée d'un profil en attente (C1)
    "/inviter/",               # parrainage ouvert à tout membre authentifié
    "/connexion/",
    "/deconnexion/",
    "/manifest.webmanifest",
    "/sw.js",
    "/apple-touch-icon.png",
    "/apple-touch-icon-precomposed.png",
    "/offline/",
    "/static/",
    "/media/",
)

# Sections des réglages permises au collaborateur.
SECTIONS_REGLAGES = ("agence", "carrousel", "motdepasse", "courriel")


_RE_VOUCH_COLLAB = re.compile(r"^/api/vouch/\d+/(?:masquer|media/(?:audio|video|thumbnail))/$")


def chemin_permis(chemin):
    return (
        chemin == "/"
        or chemin.startswith(CHEMINS_PERMIS)
        or bool(_RE_VOUCH_COLLAB.match(chemin))
        # Laisser `/super-admin/` atteindre son décorateur dédié afin de renvoyer un vrai HTTP 403
        # explicite (avec bascule de compte) plutôt qu'une redirection 302 silencieuse vers `/profil/`.
        or chemin.startswith("/super-admin/")
    )


class CollaborateurMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            profile = UserProfile.objects.filter(user=user).only("role").first()
            if profile and profile.is_collaborateur():
                request.est_collaborateur = True
                if not chemin_permis(request.path):
                    if request.path.startswith("/api/"):
                        return JsonResponse(
                            {"erreur": "Réservé aux pionniers."}, status=403)
                    return redirect("/profil/")
                if request.path.startswith("/reglages/"):
                    ui_simplifiee = bool(getattr(settings, "MICRO_OUVERT_UI_SIMPLIFIEE", False))
                    sections_permises = SECTIONS_REGLAGES + (("",) if ui_simplifiee else ())
                    # L'adresse dit ce qu'on voit, le formulaire ce qu'on change : on vérifie les deux.
                    demandees = [request.GET.get("section", "")]
                    if request.method == "POST":
                        demandees.append(request.POST.get("section", ""))
                    if any(s not in sections_permises for s in demandees):
                        cible = "motdepasse" if ui_simplifiee else "agence"
                        return redirect(f"/reglages/?section={cible}")
        return self.get_response(request)
