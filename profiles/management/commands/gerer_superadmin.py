"""Commande d'administration sécurisée et reproductible du compte Super Admin.

Garanties :
- Ne recrée jamais aveuglément un compte existant et ne touche jamais aux mots de passe
  des membres citoyens.
- Distingue explicitement `UserProfile.SUPERADMIN`, `user.is_superuser` et `user.is_staff`.
- N'écrit jamais de mot de passe ou de jeton secret dans les journaux applicatifs ou dans
  `JournalActionAdmin`.
- Fournit une procédure reproductible de diagnostic (`--diagnostic`), de mise à jour du
  courriel de récupération (`--courriel`) et d'émission d'un lien cryptographique à usage
  unique de récupération d'accès (`--lien-recuperation`).
"""
from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email
from django.db import transaction
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from profiles.models import JetonActivationProfil, JournalActionAdmin, UserProfile
from profiles.super_admin import detecter_environnement, est_superadmin_autorise


class Command(BaseCommand):
    help = "Diagnostique, configure ou génère un lien de récupération sécurisé pour un compte Super Admin."

    def add_arguments(self, parser):
        parser.add_argument(
            "--diagnostic",
            action="store_true",
            help="Affiche l'état complet de l'environnement et des comptes Super Admin (lecture seule).",
        )
        parser.add_argument(
            "--username",
            default="",
            help="Identifiant du compte Super Admin cible (ex. superadmin_staging).",
        )
        parser.add_argument(
            "--promouvoir",
            action="store_true",
            help="Attribue le rôle métier Super Admin au compte cible (sans modifier son mot de passe).",
        )
        parser.add_argument(
            "--creer-si-absent",
            action="store_true",
            help="Crée le compte Super Admin uniquement s'il n'existe pas encore (sans mot de passe en clair ; utiliser --lien-recuperation pour l'initialiser).",
        )
        parser.add_argument(
            "--courriel",
            default="",
            help="Met à jour l'adresse courriel de récupération du compte Super Admin cible.",
        )
        parser.add_argument(
            "--envoyer-courriel-recuperation",
            action="store_true",
            help="Expédie par SMTP un courriel officiel de réinitialisation (valide 48 h) uniquement pour ce compte Super Admin, sans afficher de jeton dans le terminal.",
        )
        parser.add_argument(
            "--lien-recuperation",
            action="store_true",
            help="Génère un lien à usage unique (48 h) pour définir ou réinitialiser le mot de passe du Super Admin.",
        )
        parser.add_argument(
            "--domaine",
            default="https://test.neovillage.org",
            help="URL racine publique pour construire le lien de récupération (défaut : https://test.neovillage.org).",
        )

    def handle(self, *args, **options):
        env = detecter_environnement(None)
        db_name = settings.DATABASES.get("default", {}).get("NAME", "")

        if options["diagnostic"]:
            self.stdout.write(f"Environnement détecté : {env['etiquette']} (code={env['code']})")
            self.stdout.write(f"Base de données       : {db_name}")
            self.stdout.write(f"SESSION_ENGINE        : {settings.SESSION_ENGINE}")
            self.stdout.write(f"EMAIL_BACKEND         : {settings.EMAIL_BACKEND}")
            comptes_sa = []
            for u in User.objects.select_related("profile").order_by("id"):
                if est_superadmin_autorise(u):
                    prof = getattr(u, "profile", None)
                    comptes_sa.append(
                        f"  - id={u.pk} @{u.username} | actif={u.is_active} | "
                        f"role={prof.role if prof else 'aucun'} | is_staff={u.is_staff} | "
                        f"is_superuser={u.is_superuser} | mdp_initialise={u.has_usable_password()} | "
                        f"courriel={u.email or '(vide)'}"
                    )
            self.stdout.write(f"Comptes Super Admin autorisés ({len(comptes_sa)}) :")
            for ligne in comptes_sa:
                self.stdout.write(ligne)
            return

        username = (options["username"] or "").strip()
        if not username:
            raise CommandError("Précise --diagnostic ou --username <identifiant>.")

        user = User.objects.filter(username=username).first()
        if user is None:
            if not options["creer_si_absent"]:
                raise CommandError(
                    f"Le compte @{username} n'existe pas (ajoute --creer-si-absent pour le créer proprement)."
                )
            with transaction.atomic():
                user = User(username=username, first_name="Super Admin", is_active=True)
                user.set_unusable_password()
                user.save()
                prof, _ = UserProfile.objects.get_or_create(user=user)
                prof.role = UserProfile.SUPERADMIN
                prof.nom_artiste = "Super Admin"
                prof.save()
                JournalActionAdmin.objects.create(
                    acteur=None,
                    acteur_username="cli:gerer_superadmin",
                    cible_user=user,
                    cible_username=user.username,
                    action=JournalActionAdmin.ACTION_ACTIVER_COMPTE,
                    environnement=env["code"],
                    hote=env["hote"][:120],
                    resume=f"Création contrôlée du compte Super Admin @{user.username} via CLI.",
                    details={"methode": "cli_creer_si_absent"},
                )
            self.stdout.write(self.style.SUCCESS(f"Compte Super Admin @{user.username} créé (sans mot de passe initial)."))

        # Garde-fou absolu : ne jamais promouvoir aveuglément un profil citoyen C1 non activé !
        if JetonActivationProfil.objects.filter(user=user, utilise_le__isnull=True).exists():
            raise CommandError(
                f"Refus de sécurité : @{user.username} est un profil citoyen C1 en attente d'activation."
            )

        prof, _ = UserProfile.objects.get_or_create(user=user)
        if options["promouvoir"] and prof.role != UserProfile.SUPERADMIN:
            prof.role = UserProfile.SUPERADMIN
            prof.save(update_fields=["role"])
            if not user.is_active:
                user.is_active = True
                user.save(update_fields=["is_active"])
            JournalActionAdmin.objects.create(
                acteur=None,
                acteur_username="cli:gerer_superadmin",
                cible_user=user,
                cible_username=user.username,
                action=JournalActionAdmin.ACTION_ACTIVER_COMPTE,
                environnement=env["code"],
                hote=env["hote"][:120],
                resume=f"Attribution contrôlée du rôle Super Admin à @{user.username} via CLI.",
                details={"methode": "cli_promouvoir"},
            )
            self.stdout.write(self.style.SUCCESS(f"Rôle Super Admin attribué à @{user.username}."))

        if not est_superadmin_autorise(user):
            raise CommandError(
                f"Le compte @{user.username} n'est pas un Super Admin actif (utilise --promouvoir si souhaité)."
            )

        courriel = (options["courriel"] or "").strip()
        if courriel:
            try:
                validate_email(courriel)
            except ValidationError as exc:
                raise CommandError(f"Courriel invalide : {courriel}") from exc
            partages = list(
                User.objects.filter(email__iexact=courriel)
                .exclude(pk=user.pk)
                .values_list("username", flat=True)
            )
            user.email = courriel
            user.save(update_fields=["email"])
            self.stdout.write(self.style.SUCCESS(f"Courriel de récupération mis à jour pour @{user.username}."))
            if partages:
                noms = ", ".join(f"@{u}" for u in partages)
                self.stdout.write(
                    self.style.WARNING(
                        f"Note : ce courriel reste également rattaché sans modification à {noms} ; "
                        f"privilégie l'identifiant @{user.username} à la connexion."
                    )
                )

        if options["envoyer_courriel_recuperation"]:
            from urllib.parse import urlparse
            from accounts.auth import MotDePasseOublieForm

            if not user.email:
                raise CommandError(f"Aucun courriel configuré sur @{user.username} (fournis --courriel).")
            domaine = (options["domaine"] or "https://test.neovillage.org").strip().rstrip("/")
            parsed = urlparse(domaine)
            if parsed.scheme not in ("https", "http") or not parsed.netloc:
                raise CommandError("--domaine doit être une URL complète (ex. https://test.neovillage.org).")
            contexte = {
                "email": user.email,
                "domain": parsed.netloc,
                "site_name": parsed.netloc,
                "uid": urlsafe_base64_encode(force_bytes(user.pk)),
                "user": user,
                "token": default_token_generator.make_token(user),
                "protocol": parsed.scheme,
            }
            MotDePasseOublieForm().send_mail(
                "auth/courriel_reinitialisation_sujet.txt",
                "auth/courriel_reinitialisation.txt",
                contexte,
                None,
                user.email,
            )
            JournalActionAdmin.objects.create(
                acteur=None,
                acteur_username="cli:gerer_superadmin",
                cible_user=user,
                cible_username=user.username,
                action=JournalActionAdmin.ACTION_REINITIALISER_ACCES,
                environnement=env["code"],
                hote=env["hote"][:120],
                resume=f"Expédition SMTP d'un lien de réinitialisation Super Admin pour @{user.username}.",
                details={"methode": "cli_courriel_recuperation"},
            )
            self.stdout.write(
                self.style.SUCCESS(
                    f"Courriel de réinitialisation expédié par SMTP pour @{user.username} (aucun secret affiché)."
                )
            )

        if options["lien_recuperation"]:
            domaine = (options["domaine"] or "https://test.neovillage.org").strip().rstrip("/")
            if not domaine.startswith(("https://", "http://")):
                raise CommandError("--domaine doit commencer par https:// ou http://.")
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            chemin = reverse("mdp_nouveau", kwargs={"uidb64": uid, "token": token})
            JournalActionAdmin.objects.create(
                acteur=None,
                acteur_username="cli:gerer_superadmin",
                cible_user=user,
                cible_username=user.username,
                action=JournalActionAdmin.ACTION_REINITIALISER_ACCES,
                environnement=env["code"],
                hote=env["hote"][:120],
                resume=f"Génération d'un lien à usage unique de récupération Super Admin pour @{user.username} via CLI.",
                details={"methode": "cli_lien_recuperation"},
            )
            # Affiché uniquement sur la sortie standard interactive de l'opérateur (jamais dans les logs).
            self.stdout.write(f"LIEN_RECUPERATION_UNIQUE={domaine}{chemin}")
