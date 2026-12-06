"""Commande Django d'importation des 11 vidéos historiques Micro Ouvert (Scénario minimal C1).

Exemples :
  python manage.py importer_historique_c1 --simuler
  python manage.py importer_historique_c1 --executer --sortie-liens /var/backups/liens_c1.json
  python manage.py importer_historique_c1 --creer-demo-c1 demo-c1-essai --sortie-liens /tmp/demo.json
"""
import json
import os
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from profiles.activation_c1 import DUREE_DEFAUT_ACTIVATION_JOURS
from profiles.import_historique_c1 import (
    ErreurFormatVisagesJS,
    ErreurSecuriteImportC1,
    URL_DEFAUT_VISAGES_JS,
    creer_profil_demo_c1,
    executer_import_c1,
)


def _ecrire_json_prive(chemin, donnees):
    cible = Path(chemin)
    cible.parent.mkdir(parents=True, exist_ok=True)
    texte = json.dumps(donnees, ensure_ascii=False, indent=2)
    cible.write_text(texte, encoding="utf-8")
    try:
        os.chmod(cible, 0o600)
    except OSError:
        pass


class Command(BaseCommand):
    help = "Simule ou exécute l'importation C1 des 11 vidéos historiques Micro Ouvert sur le staging."

    def add_arguments(self, parser):
        groupe = parser.add_mutually_exclusive_group(required=True)
        groupe.add_argument(
            "--simuler",
            "--dry-run",
            action="store_true",
            dest="simuler",
            help="Simulation complète sans aucune écriture en base ni sur disque.",
        )
        groupe.add_argument(
            "--executer",
            action="store_true",
            help="Exécute réellement l'importation C1 sur l'environnement de staging.",
        )
        groupe.add_argument(
            "--creer-demo-c1",
            dest="demo_username",
            default="",
            help="Crée/réinitialise un profil synthétique de démonstration C1 (ex: demo-c1-essai).",
        )
        parser.add_argument(
            "--dossier-local",
            default="",
            help="Dossier local contenant `visages.js` et `visages/*.mp4` (optionnel).",
        )
        parser.add_argument(
            "--url-visages-js",
            default=URL_DEFAUT_VISAGES_JS,
            help="URL HTTPS de `visages.js` (par défaut https://neovillage.org/accueil/visages.js).",
        )
        parser.add_argument(
            "--duree-jours",
            type=int,
            default=DUREE_DEFAUT_ACTIVATION_JOURS,
            help="Durée de validité des liens d'activation en jours (défaut : 14).",
        )
        parser.add_argument(
            "--regenerer-liens",
            action="store_true",
            help="Régénère un nouveau jeton pour les profils encore en attente.",
        )
        parser.add_argument(
            "--sortie-liens",
            default="",
            help="Fichier privé (mode 0600) où enregistrer les liens d'activation émis (jamais affiché sur stdout).",
        )
        parser.add_argument(
            "--demo-prenom",
            default="Démo C1",
            help="Prénom public affiché pour le compte synthétique `--creer-demo-c1`.",
        )

    def handle(self, *args, **options):
        try:
            if options["demo_username"]:
                res_demo = creer_profil_demo_c1(
                    username=options["demo_username"].strip(),
                    prenom=options["demo_prenom"].strip() or "Démo C1",
                    duree_jours=options["duree_jours"],
                    regenerer_lien=True,
                )
                chemin_secret = res_demo.pop("chemin_activation", "")
                if options["sortie_liens"] and chemin_secret:
                    _ecrire_json_prive(
                        options["sortie_liens"],
                        {"demo": {**res_demo, "chemin_activation": chemin_secret}},
                    )
                self.stdout.write(json.dumps(res_demo, ensure_ascii=False, indent=2))
                return

            rapport = executer_import_c1(
                simuler=bool(options["simuler"]),
                dossier_local=options["dossier_local"].strip() or None,
                url_visages_js=options["url_visages_js"].strip(),
                duree_jours=options["duree_jours"],
                regenerer_liens=bool(options["regenerer_liens"]),
            )
        except (ErreurSecuriteImportC1, ErreurFormatVisagesJS) as exc:
            raise CommandError(str(exc)) from exc

        liens_secrets = rapport.pop("_liens_secrets", [])
        if liens_secrets and options["sortie_liens"]:
            _ecrire_json_prive(
                options["sortie_liens"],
                {
                    "avertissement": "CONFIDENTIEL — Liens individuels d'activation à usage unique.",
                    "liens": liens_secrets,
                },
            )
            rapport["fichier_liens_prives"] = options["sortie_liens"]
            rapport["nb_liens_ecrits"] = len(liens_secrets)

        self.stdout.write(json.dumps(rapport, ensure_ascii=False, indent=2))
