"""Commande Django : valider puis importer de façon idempotente une archive bêta NeoVillage."""
import json
from django.core.management.base import BaseCommand, CommandError

from profiles.portabilite_beta import ErreurPortabiliteBeta, importer_donnees_beta


class Command(BaseCommand):
    help = (
        "Valide et importe une archive .tar.gz du bêta NeoVillage sans doublon, "
        "en préservant les consentements et l'isolement des médias privés."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--archive",
            required=True,
            help="Chemin de l'archive .tar.gz produite par exporter_beta_neovillage.",
        )
        parser.add_argument(
            "--valider-seulement",
            action="store_true",
            help="Vérifie l'archive, les sommes SHA-256 et le schéma cible sans modifier la base.",
        )

    def handle(self, *args, **options):
        try:
            resultat = importer_donnees_beta(
                options["archive"],
                valider_seulement=bool(options["valider_seulement"]),
            )
        except ErreurPortabiliteBeta as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(self.style.SUCCESS(
            json.dumps(resultat, ensure_ascii=False, indent=2)
        ))
