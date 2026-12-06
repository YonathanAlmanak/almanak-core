from django.core.management.base import BaseCommand, CommandError

from profiles.fusion_comptes import ErreurFusion, fusionner_comptes


class Command(BaseCommand):
    help = (
        "Fusionne des comptes d'une même personne dans un compte gardé (Q791). "
        "Essai à blanc par défaut ; --appliquer pour enregistrer. Rien n'est effacé."
    )

    def add_arguments(self, parser):
        parser.add_argument("--garder", type=int, required=True, help="id du compte gardé")
        parser.add_argument("--sources", required=True,
                            help="ids des comptes à verser, séparés par des virgules")
        parser.add_argument("--appliquer", action="store_true",
                            help="Enregistrer pour de vrai (sinon : essai à blanc)")

    def handle(self, *args, **opts):
        try:
            ids = [int(x) for x in opts["sources"].split(",") if x.strip()]
            r = fusionner_comptes(opts["garder"], ids, appliquer=opts["appliquer"])
        except (ErreurFusion, ValueError) as e:
            raise CommandError(str(e))

        titre = "FUSION ENREGISTRÉE" if r["applique"] else "ESSAI À BLANC (rien n'est enregistré)"
        self.stdout.write(f"=== {titre} ===")
        self.stdout.write(f"Compte gardé : {r['garde']}")
        self.stdout.write(f"Comptes versés puis désactivés : {', '.join(r['sources'])}")
        self.stdout.write("Déplacé vers le compte gardé :")
        for etiquette, n in sorted(r["deplaces"].items()):
            self.stdout.write(f"  {etiquette} : {n}")
        if not r["deplaces"]:
            self.stdout.write("  (rien)")
        if r["profil_complete"]:
            self.stdout.write(f"Profil complété (champs vides) : {', '.join(r['profil_complete'])}")
        for ligne in r["laisses"]:
            self.stdout.write(f"Laissé sur le compte source : {ligne}")
        for ligne in r["courriels_retires"]:
            self.stdout.write(f"Courriel retiré : {ligne}")
