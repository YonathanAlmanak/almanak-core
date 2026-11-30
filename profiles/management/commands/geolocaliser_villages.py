"""
Rattrapage (30/11/26) : donne des coordonnées aux profils qui ont un village
mais pas encore de point sur la carte du réseau.

    python manage.py geolocaliser_villages          # seulement ceux qui n'en ont pas
    python manage.py geolocaliser_villages --tous   # recalcule tout le monde
    python manage.py geolocaliser_villages --essai  # affiche sans rien écrire

Une seconde entre deux appels : c'est la règle d'usage de Nominatim.
"""
import time

from django.core.management.base import BaseCommand

from config.geocodage import geolocaliser
from profiles.models import UserProfile


class Command(BaseCommand):
    help = "Géolocalise le village des profils (point sur la carte du réseau)."

    def add_arguments(self, parser):
        parser.add_argument("--tous", action="store_true")
        parser.add_argument("--essai", action="store_true")

    def handle(self, *args, **opts):
        qs = UserProfile.objects.exclude(village="")
        if not opts["tous"]:
            qs = qs.filter(lat__isnull=True)
        faits = rates = 0
        for p in qs.select_related("user"):
            coords = geolocaliser(p.village)
            if coords:
                faits += 1
                self.stdout.write(f"{p.user.username} · {p.village} → {coords[0]}, {coords[1]}")
                if not opts["essai"]:
                    p.lat, p.lon = coords
                    p.save(update_fields=["lat", "lon"])
            else:
                rates += 1
                self.stdout.write(f"{p.user.username} · {p.village} → introuvable")
            time.sleep(1)
        self.stdout.write(self.style.SUCCESS(f"{faits} géolocalisés, {rates} introuvables."))
