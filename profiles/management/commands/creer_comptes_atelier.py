"""Crée un compte sur l'atelier pour chaque personne qui n'en a pas (Q831). Essai à blanc sans --appliquer."""
from django.core.management.base import BaseCommand

from profiles import comptes_atelier
from profiles.models import UserProfile


class Command(BaseCommand):
    help = "Crée les comptes manquants sur l'atelier, avec courriel de bienvenue. Essai à blanc par défaut."

    def add_arguments(self, parser):
        parser.add_argument("--appliquer", action="store_true",
                            help="Crée vraiment les comptes (des courriels de bienvenue partent).")

    def handle(self, *args, appliquer=False, **opts):
        bilan = {}
        for p in UserProfile.objects.filter(nc_username="", user__is_active=True).select_related("user").order_by("user__date_joined"):
            etat = comptes_atelier.provisionner(p) if appliquer else comptes_atelier.a_creer(p)
            bilan[etat] = bilan.get(etat, 0) + 1
            self.stdout.write(f"{p.user.username} ({p.role}) : {etat}")
        mode = "appliqué" if appliquer else "essai à blanc, rien n'a été créé"
        self.stdout.write(f"Bilan ({mode}) : " + ", ".join(f"{e} {n}" for e, n in sorted(bilan.items())))
