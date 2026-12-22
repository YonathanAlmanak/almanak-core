"""Crée les voûtes manquantes, y copie les dépôts en attente et les conversations du Mur. Lancée par deploy.sh ; sans danger à relancer."""
from django.core.management.base import BaseCommand
from django.db.models import Q

from profiles.models import OffreCulturelle, UserProfile
from profiles.voute_depots import assurer_voute, copier_depot
from territories import mur_voute
from territories.models import PublicationMur


class Command(BaseCommand):
    help = "Crée et partage les voûtes manquantes, puis y copie les dépôts en attente."

    def handle(self, *args, **opts):
        for p in UserProfile.objects.exclude(nc_username="").filter(voute_initialisee=False).select_related("user"):
            self.stdout.write(f"voûte {p.user.username} : {'ok' if assurer_voute(p) else 'REFUSÉE'}")
        depots = OffreCulturelle.objects.filter(voute_le__isnull=True).filter(
            Q(description__gt="") | Q(fichiers__isnull=False)).distinct()
        for o in depots.select_related("user"):
            self.stdout.write(f"dépôt {o.pk} : {'ok' if copier_depot(o) else 'EN ATTENTE'}")
        for pub in PublicationMur.objects.filter(voute_en_attente=True).select_related("auteur", "auteur__profile"):
            self.stdout.write(f"mur {pub.pk} : {'ok' if mur_voute.synchroniser(pub) else 'EN ATTENTE'}")
