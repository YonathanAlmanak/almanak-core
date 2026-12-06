"""Commande Django : exporter les données recueillies sur le bêta NeoVillage."""
import json
from django.core.management.base import BaseCommand

from profiles.portabilite_beta import exporter_donnees_beta


class Command(BaseCommand):
    help = (
        "Exporte les comptes, profils, chaînes de parrainage, invitations et "
        "contributions Micro Ouvert (avec médias et consentements) vers une archive .tar.gz."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--sortie",
            required=True,
            help="Chemin de l'archive .tar.gz à générer.",
        )
        parser.add_argument(
            "--exclure-comptes",
            default="demo_village,camille_demo,leo_demo",
            help="Liste de usernames fictifs de démo à exclure (séparés par des virgules).",
        )

    def handle(self, *args, **options):
        exclus = [u.strip() for u in (options["exclure_comptes"] or "").split(",") if u.strip()]
        stats = exporter_donnees_beta(options["sortie"], exclure_usernames=exclus)
        self.stdout.write(self.style.SUCCESS(
            f"Exportation bêta NeoVillage terminée → {options['sortie']}\n"
            + json.dumps(stats, ensure_ascii=False, indent=2)
        ))
