"""Migre les conversations et fiches de renvoi du Mur de l'ancien chemin au nouveau (#2).

Ancien chemin voûte commune : Mur/<fichier>.md
Nouveau chemin voûte commune : 4-Ressources/Mur/<fichier>.md

Ancien chemin voûte personnelle : Almanak/Mur/<fichier>.md
Nouveau chemin voûte personnelle : 4-Ressources/Mur/<fichier>.md

La commande copie les fichiers au nouveau chemin, puis les vieux fichiers restent en place
(on ne supprime pas sans l'accord de Yonathan). Un --supprimer-anciens les retire.
"""
from django.core.management.base import BaseCommand

from config.nextcloud import VouteAdapter
from profiles.models import UserProfile
from territories import mur_voute
from territories.models import PublicationMur


ANCIEN_DOSSIER_PERSONNEL = "Almanak/Mur"
ANCIEN_DOSSIER_VILLAGE = "Mur"


class Command(BaseCommand):
    help = "Migre les fichiers du Mur vers 4-Ressources/Mur/ (conversations et fiches de renvoi)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Affiche ce qui serait fait sans rien écrire.")
        parser.add_argument("--supprimer-anciens", action="store_true",
                            help="Supprime les fichiers à l'ancien chemin après la copie.")

    def handle(self, *args, **options):
        dry = options["dry_run"]
        pubs = list(PublicationMur.objects.select_related("auteur", "auteur__profile").all())
        self.stdout.write(f"{len(pubs)} publications à migrer.")

        village = mur_voute.VouteVillage()
        if not village.base_url:
            self.stderr.write("Voûte commune non configurée (NC_VOUTE_VILLAGE), rien à migrer côté village.")
        else:
            for pub in pubs:
                ancien = f"{ANCIEN_DOSSIER_VILLAGE}/{mur_voute.nom_fichier(pub)}"
                nouveau = mur_voute.chemin_conversation(pub)
                if ancien == nouveau:
                    continue
                self.stdout.write(f"  Village : {ancien} → {nouveau}")
                if not dry:
                    contenu = mur_voute.conversation(pub)
                    village.ecrire(nouveau, contenu)

        profiles = UserProfile.objects.filter(voute_initialisee=True).exclude(nc_username="").select_related("user")
        for profile in profiles:
            adapter = VouteAdapter(profile)
            for pub in pubs:
                ancien = f"{ANCIEN_DOSSIER_PERSONNEL}/{mur_voute.nom_fichier(pub)}"
                nouveau = f"{mur_voute.DOSSIER}/{mur_voute.nom_fichier(pub)}"
                if ancien == nouveau:
                    continue
                if adapter._absent(ancien):
                    continue
                self.stdout.write(f"  {profile.nc_username} : {ancien} → {nouveau}")
                if not dry:
                    contenu = mur_voute.fiche_renvoi(pub, profile.user)
                    adapter.ecrire(nouveau, contenu)

            ancien_ctx = f"{ANCIEN_DOSSIER_PERSONNEL}/_Contexte.md"
            nouveau_ctx = f"{mur_voute.DOSSIER}/_Contexte.md"
            if ancien_ctx != nouveau_ctx and not adapter._absent(ancien_ctx):
                self.stdout.write(f"  {profile.nc_username} : {ancien_ctx} → {nouveau_ctx}")
                if not dry:
                    from django.utils import timezone
                    adapter.ecrire(nouveau_ctx, mur_voute.CONTEXTE_MUR.format(jour=timezone.localdate().isoformat()))

        self.stdout.write(self.style.SUCCESS("Migration terminée." if not dry else "Dry run terminé (rien n'a été écrit)."))
