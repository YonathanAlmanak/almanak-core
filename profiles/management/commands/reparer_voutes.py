"""Crée les voûtes manquantes et y copie les dépôts en attente. Lancée par deploy.sh ; sans danger à relancer."""
from django.core.management.base import BaseCommand
from django.db.models import Q

from profiles.models import OffreCulturelle, UserProfile
from profiles.voute_depots import assurer_voute, copier_depot


class Command(BaseCommand):
    help = "Crée et partage les voûtes manquantes, puis y copie les dépôts en attente."

    def handle(self, *args, **opts):
        for p in UserProfile.objects.exclude(nc_username="").filter(voute_initialisee=False).select_related("user"):
            self.stdout.write(f"voûte {p.user.username} : {'ok' if assurer_voute(p) else 'REFUSÉE'}")
        depots = OffreCulturelle.objects.filter(voute_le__isnull=True).filter(
            Q(description__gt="") | Q(fichiers__isnull=False)).distinct()
        for o in depots.select_related("user"):
            self.stdout.write(f"dépôt {o.pk} : {'ok' if copier_depot(o) else 'EN ATTENTE'}")
