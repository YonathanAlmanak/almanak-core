"""Commande Django pour importer et synchroniser les sources de veille sur OVH.

Usage :
  python manage.py sync_sources                   Synchronise toutes les sources actives
  python manage.py sync_sources --importer-defauts Importe les 10 sources historiques puis synchronise
  python manage.py sync_sources --id <pk>         Synchronise une seule source
"""

from django.core.management.base import BaseCommand

from territories.models import SourceVeille
from territories.veille_sources import importer_sources_defaut, synchroniser_source


class Command(BaseCommand):
    help = "Synchronise les sources de veille (YouTube, Substack, podcasts, RSS) pour /api/catalogue/."

    def add_arguments(self, parser):
        parser.add_argument("--importer-defauts", action="store_true", help="Importe les 10 sources initiales si absentes.")
        parser.add_argument("--id", type=int, default=None, help="Synchroniser uniquement la source d'ID donné.")

    def handle(self, *args, **options):
        if options["importer_defauts"]:
            aj = importer_sources_defaut()
            self.stdout.write(f"Import initial : {aj} nouvelle(s) source(s) ajoutée(s).")

        qs = SourceVeille.objects.filter(actif=True)
        if options["id"]:
            qs = SourceVeille.objects.filter(pk=options["id"])

        total_nouveaux = 0
        erreurs = 0
        sources = list(qs)
        for src in sources:
            res = synchroniser_source(src)
            if res["ok"]:
                total_nouveaux += res["nouveaux"]
                self.stdout.write(f"[OK] {src.nom} ({src.plateforme}) : +{res['nouveaux']} nouveau(x) / {res['total']} lu(s)")
            else:
                erreurs += 1
                self.stderr.write(f"[ERR] {src.nom} : {res['erreur']}")

        self.stdout.write(f"Terminé : {len(sources)} source(s), +{total_nouveaux} nouveau(x), {erreurs} erreur(s).")
