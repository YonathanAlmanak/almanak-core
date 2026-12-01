"""
Cloisonnement des collaborateurs (chantier collaborateur, 30/11/26).

Fermé par défaut : un collaborateur ne voit que les pages de cette liste.
Une page ajoutée plus tard à Almanak lui reste fermée tant qu'on ne l'ajoute pas ici.
"""
from django.http import JsonResponse
from django.shortcuts import redirect

from .models import UserProfile

# Préfixes permis (le chemin doit commencer par l'un d'eux).
CHEMINS_PERMIS = (
    "/profil/",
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
    "/api/portraits/",
    "/mes-droits/",
    "/rejoindre/",             # passage à pionnier avec un Bidoo
    "/connexion/",
    "/deconnexion/",
    "/static/",
    "/media/",
)

# Sections des réglages permises au collaborateur.
SECTIONS_REGLAGES = ("agence", "carrousel", "motdepasse", "courriel")


def chemin_permis(chemin):
    return chemin == "/" or chemin.startswith(CHEMINS_PERMIS)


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
                    # L'adresse dit ce qu'on voit, le formulaire ce qu'on change : on vérifie les deux.
                    demandees = [request.GET.get("section", "")]
                    if request.method == "POST":
                        demandees.append(request.POST.get("section", ""))
                    if any(s not in SECTIONS_REGLAGES for s in demandees):
                        return redirect("/reglages/?section=agence")
        return self.get_response(request)
