"""Tests automatisés du Livrable 2 — Super Admin : Gestion centralisée des comptes."""
import tempfile
from pathlib import Path

from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, RequestFactory, TestCase, override_settings

from .activation_c1 import emettre_jeton_activation
from .consentements import enregistrer_consentement_publication
from .models import (
    ConsentementPublication,
    Invitation,
    JetonActivationProfil,
    JournalActionAdmin,
    ReponseQDJ,
    UserProfile,
)
from .super_admin import detecter_environnement

MEDIA_TMP = tempfile.mkdtemp(prefix="almanak_sa_media_")
MICRO_TMP = tempfile.mkdtemp(prefix="almanak_sa_micro_")
DEPOTS_TMP = tempfile.mkdtemp(prefix="almanak_sa_depots_")


def _creer_utilisateur(username, *, prenom="Membre", village="Sainte-Émélie", role=UserProfile.COLLABORATEUR, email=""):
    u = User.objects.create_user(
        username=username,
        email=email or f"{username}@exemple.test",
        password="MotDePasseValide123!",
        first_name=prenom,
    )
    prof, _ = UserProfile.objects.get_or_create(user=u)
    prof.nom_artiste = prenom
    prof.village = village
    prof.role = role
    prof.save()
    return u


@override_settings(
    MEDIA_ROOT=MEDIA_TMP,
    MICRO_OUVERT_ROOT=MICRO_TMP,
    DEPOTS_ROOT=DEPOTS_TMP,
    MICRO_OUVERT_ACCEL_PREFIX="",
    MICRO_OUVERT_UI_SIMPLIFIEE=True,
    ALLOWED_HOSTS=["testserver", "localhost", "test.neovillage.org", "neovillage.org", "almanak.neovillage.org"],
)
class SuperAdminComptesTest(TestCase):
    def setUp(self):
        self.superadmin = _creer_utilisateur(
            "super_chef",
            prenom="Admin",
            village="Sainte-Émélie",
            role=UserProfile.SUPERADMIN,
        )
        self.admin_ordinaire = _creer_utilisateur(
            "admin_simple",
            prenom="Éditeur",
            village="Rawdon",
            role=UserProfile.ADMIN,
        )
        self.membre = _creer_utilisateur(
            "claire_village",
            prenom="Claire",
            village="Sutton",
            role=UserProfile.MEMBER,
            email="claire@sutton.test",
        )
        self.collab = _creer_utilisateur(
            "marc_collab",
            prenom="Marc",
            village="Roberval",
            role=UserProfile.COLLABORATEUR,
        )

    def test_permissions_strictes_super_admin(self):
        # Visiteur anonyme redirigé vers /connexion/
        r_anon = self.client.get("/super-admin/")
        self.assertEqual(r_anon.status_code, 302)
        self.assertIn("/connexion/", r_anon["Location"])

        # Un compte Django is_staff seul (sans rôle métier superadmin ni is_superuser) est refusé (403)
        staff_seul = _creer_utilisateur("staff_tech", prenom="Tech", village="Rawdon", role=UserProfile.ADMIN)
        staff_seul.is_staff = True
        staff_seul.save(update_fields=["is_staff"])

        # Collaborateur, membre ordinaire, admin non-superadmin et is_staff seul reçoivent TOUS un vrai 403
        for non_autorise in (self.collab, self.membre, self.admin_ordinaire, staff_seul):
            self.client.force_login(non_autorise)
            r_refus = self.client.get("/super-admin/")
            self.assertEqual(r_refus.status_code, 403)
            self.assertContains(r_refus, f"@{non_autorise.username}", status_code=403)
            self.assertContains(r_refus, "Changer de compte", status_code=403)
            self.assertEqual(self.client.get("/super-admin/invitations/").status_code, 403)
            self.assertEqual(self.client.get("/super-admin/journal/").status_code, 403)
            self.assertEqual(
                self.client.post(f"/super-admin/membres/{self.membre.pk}/action/", {"action": "retablir_compte"}).status_code,
                403,
            )

        # Superadmin autorisé accède à toutes les vues avec Cache-Control: no-store
        self.client.force_login(self.superadmin)
        r_ok = self.client.get("/super-admin/")
        self.assertEqual(r_ok.status_code, 200)
        self.assertIn("no-store", r_ok["Cache-Control"])
        self.assertContains(r_ok, "DÉVELOPPEMENT LOCAL")

    def test_identification_et_isolation_des_trois_environnements(self):
        rf = RequestFactory()

        # 1. Développement local
        env_local = detecter_environnement(rf.get("/super-admin/", HTTP_HOST="localhost:8000"))
        self.assertEqual(env_local["code"], "local")
        self.assertIn("LOCAL", env_local["etiquette"])

        # 2. Staging (test.neovillage.org)
        env_staging = detecter_environnement(rf.get("/super-admin/", HTTP_HOST="test.neovillage.org"))
        self.assertEqual(env_staging["code"], "staging")
        self.assertEqual(env_staging["etiquette"], "STAGING — test.neovillage.org")

        # 3. Production (neovillage.org)
        env_prod = detecter_environnement(rf.get("/super-admin/", HTTP_HOST="neovillage.org"))
        self.assertEqual(env_prod["code"], "production")
        self.assertEqual(env_prod["etiquette"], "PRODUCTION — neovillage.org")

        # Garde-fou d'isolation : blocage immédiat si test.neovillage.org pointe vers /opt/almanak/data
        with self.settings(MICRO_OUVERT_ROOT=Path("/opt/almanak/data/micro_ouvert")):
            with self.assertRaises(PermissionDenied):
                detecter_environnement(rf.get("/super-admin/", HTTP_HOST="test.neovillage.org"))

    def test_recherche_fiche_detail_et_non_exposition_des_secrets(self):
        attente = User.objects.create_user(username="citoyen_c1", first_name="Gaston")
        attente.set_unusable_password()
        attente.save()
        UserProfile.objects.update_or_create(user=attente, defaults={"nom_artiste": "Gaston", "village": "Neuville"})
        jeton_obj, jeton_brut, _ = emettre_jeton_activation(
            attente,
            source_participant_cle="c1-gaston",
        )

        self.client.force_login(self.superadmin)
        r_q = self.client.get("/super-admin/?q=claire@sutton.test")
        self.assertContains(r_q, "claire_village")
        self.assertNotContains(r_q, "marc_collab")

        r_detail = self.client.get(f"/super-admin/membres/{attente.pk}/")
        self.assertEqual(r_detail.status_code, 200)
        self.assertContains(r_detail, "Gaston de Neuville")
        self.assertContains(r_detail, "En attente")
        # Ni l'empreinte SHA-256 ni le jeton brut ni un hash de mot de passe ne sont exposés sur la fiche
        self.assertNotContains(r_detail, jeton_obj.jeton_hash)
        self.assertNotContains(r_detail, jeton_brut)
        self.assertNotContains(r_detail, self.membre.password)

    def test_activation_sans_auto_publication_et_emission_lien_c1(self):
        attente = User.objects.create_user(username="voix_attente", first_name="Lucie")
        attente.set_unusable_password()
        attente.save()
        UserProfile.objects.update_or_create(user=attente, defaults={"nom_artiste": "Lucie", "village": "Saint-Adrien"})
        emettre_jeton_activation(attente, source_participant_cle="c1-lucie")
        rep = ReponseQDJ.objects.create(
            user=attente,
            question_id="medaille",
            question_texte="Quel voisin mérite une médaille ?",
            citation="Ma vidéo historique privée",
            publie=True,
            consent_profil=False,
            consent_accueil=False,
            video=SimpleUploadedFile("lucie.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64, content_type="video/mp4"),
        )

        self.client.force_login(self.superadmin)

        # 1) Génération d'un lien d'activation individuel C1 affiché une seule fois, jamais en base d'audit
        r_lien = self.client.post(
            f"/super-admin/membres/{attente.pk}/action/",
            {"action": "emettre_lien_activation"},
            follow=True,
        )
        self.assertEqual(r_lien.status_code, 200)
        self.assertContains(r_lien, "/activer-profil/")
        # Un second affichage ne remontre plus le lien à usage unique
        r_second = self.client.get(f"/super-admin/membres/{attente.pk}/")
        self.assertNotContains(r_second, 'id="sa-url-unique"')

        # 2) Activation administrative directe : compte actif, MAIS zéro consentement fabriqué et vidéo toujours privée !
        r_act = self.client.post(
            f"/super-admin/membres/{attente.pk}/action/",
            {"action": "activer_compte", "confirmer_action": "1"},
            follow=True,
        )
        self.assertEqual(r_act.status_code, 200)
        attente.refresh_from_db()
        rep.refresh_from_db()
        self.assertTrue(attente.is_active)
        self.assertFalse(rep.consent_profil)
        self.assertFalse(rep.consent_accueil)
        self.assertEqual(ConsentementPublication.objects.filter(user=attente).count(), 0)
        self.assertTrue(
            JournalActionAdmin.objects.filter(
                action=JournalActionAdmin.ACTION_ACTIVER_COMPTE, cible_username="voix_attente"
            ).exists()
        )

    def test_suspension_invalide_session_masque_public_et_retablissement(self):
        enregistrer_consentement_publication(self.membre, accorde=True)
        rep = ReponseQDJ.objects.create(
            user=self.membre,
            question_id="ici",
            question_texte="Qu'est-ce qui te garde ici ?",
            citation="Parole de Claire",
            publie=True,
            consent_profil=True,
            audio=SimpleUploadedFile("claire.mp3", b"ID3" + b"\x00" * 64, content_type="audio/mpeg"),
        )

        # Session active de Claire dans un second navigateur
        client_claire = Client()
        client_claire.force_login(self.membre)
        self.assertEqual(client_claire.get("/profil/").status_code, 200)
        self.assertGreaterEqual(Session.objects.count(), 1)

        # Suspension par Super Admin
        self.client.force_login(self.superadmin)
        r_susp = self.client.post(
            f"/super-admin/membres/{self.membre.pk}/action/",
            {"action": "suspendre_compte", "confirmer_action": "1", "motif": "Vérification sécurité"},
            follow=True,
        )
        self.assertEqual(r_susp.status_code, 200)
        self.membre.refresh_from_db()
        self.assertFalse(self.membre.is_active)

        # Session de Claire immédiatement révoquée, fiche publique en 404 et média bloqué au public
        self.assertEqual(client_claire.get("/profil/").status_code, 302)
        client_anon = Client()
        self.assertEqual(client_anon.get(f"/p/{self.membre.username}/").status_code, 404)
        self.assertEqual(client_anon.get(rep.audio.url).status_code, 404)

        # Rétablissement
        self.client.post(
            f"/super-admin/membres/{self.membre.pk}/action/",
            {"action": "retablir_compte"},
            follow=True,
        )
        self.membre.refresh_from_db()
        self.assertTrue(self.membre.is_active)
        self.assertEqual(client_anon.get(f"/p/{self.membre.username}/").status_code, 200)
        r_media_ok = client_anon.get(rep.audio.url)
        self.assertEqual(r_media_ok.status_code, 200)
        r_media_ok.close()

    def test_reinitialisation_securisee_et_invitations(self):
        self.client.force_login(self.superadmin)

        # Réinitialisation d'accès
        r_reset = self.client.post(
            f"/super-admin/membres/{self.membre.pk}/action/",
            {"action": "reinitialiser_acces"},
            follow=True,
        )
        self.assertEqual(r_reset.status_code, 200)
        self.assertContains(r_reset, "/connexion/nouveau-mot-de-passe/")
        entree_reset = JournalActionAdmin.objects.get(
            action=JournalActionAdmin.ACTION_REINITIALISER_ACCES, cible_username=self.membre.username
        )
        self.assertNotIn("token", str(entree_reset.details))
        self.assertNotIn("nouveau-mot-de-passe", entree_reset.resume)

        # Création et révocation d'invitation
        r_inv = self.client.post(
            "/super-admin/invitations/",
            {"action": "creer_invitation", "prenom": "Émile", "village": "Joliette"},
            follow=True,
        )
        self.assertEqual(r_inv.status_code, 200)
        inv = Invitation.objects.get(prenom="Émile")
        self.assertEqual(inv.parrain, self.superadmin)

        r_rev = self.client.post(
            "/super-admin/invitations/",
            {"action": "revoquer_invitation", "invitation_id": str(inv.pk), "confirmer_action": "1"},
            follow=True,
        )
        self.assertEqual(r_rev.status_code, 200)
        self.assertFalse(Invitation.objects.filter(pk=inv.pk).exists())

    def test_suppression_et_anonymisation_controlees_purgent_medias_et_protegent_filleuls(self):
        # Cas A : Anonymisation contrôlée avec filleul et média privé
        a_retirer = _creer_utilisateur("membre_depart", prenom="Nadia", village="Alma")
        filleul = _creer_utilisateur("filleul_nadia", prenom="Hugo", village="Alma")
        filleul.profile.parrain = a_retirer
        filleul.profile.save(update_fields=["parrain"])
        rep_a = ReponseQDJ.objects.create(
            user=a_retirer,
            question_id="vision",
            question_texte="Vision ?",
            publie=True,
            consent_profil=False,
            audio=SimpleUploadedFile("nadia.mp3", b"ID3" + b"\x00" * 64, content_type="audio/mpeg"),
        )
        chemin_audio_a = Path(MICRO_TMP) / rep_a.audio.name
        self.assertTrue(chemin_audio_a.exists())

        self.client.force_login(self.superadmin)

        # Refusé sans saisie exacte de l'identifiant
        self.client.post(
            f"/super-admin/membres/{a_retirer.pk}/action/",
            {
                "action": "anonymiser_compte",
                "confirmer_action": "1",
                "confirmation_identifiant": "erreur",
                "environnement_confirme": "local",
            },
        )
        a_retirer.refresh_from_db()
        self.assertTrue(a_retirer.is_active)

        # Exécuté avec confirmation complète
        with self.captureOnCommitCallbacks(execute=True):
            r_anon = self.client.post(
                f"/super-admin/membres/{a_retirer.pk}/action/",
                {
                    "action": "anonymiser_compte",
                    "confirmer_action": "1",
                    "confirmation_identifiant": "membre_depart",
                    "environnement_confirme": "local",
                    "motif": "Demande du membre",
                },
                follow=True,
            )
        self.assertEqual(r_anon.status_code, 200)
        a_retirer.refresh_from_db()
        a_retirer.profile.refresh_from_db()
        self.assertFalse(a_retirer.is_active)
        self.assertEqual(a_retirer.email, "")
        self.assertEqual(a_retirer.first_name, "")
        self.assertEqual(a_retirer.profile.nom_artiste, "Compte retiré")
        self.assertFalse(chemin_audio_a.exists())
        self.assertTrue(User.objects.filter(pk=filleul.pk, is_active=True).exists())

        # Cas B : Suppression définitive complète
        a_suppr = _creer_utilisateur("membre_suppr", prenom="Bruno", village="Lévis")
        rep_b = ReponseQDJ.objects.create(
            user=a_suppr,
            question_id="offre",
            question_texte="Offre ?",
            publie=True,
            consent_profil=False,
            audio=SimpleUploadedFile("bruno.mp3", b"ID3" + b"\x00" * 64, content_type="audio/mpeg"),
        )
        chemin_audio_b = Path(MICRO_TMP) / rep_b.audio.name
        pk_suppr = a_suppr.pk
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                f"/super-admin/membres/{pk_suppr}/action/",
                {
                    "action": "supprimer_compte",
                    "confirmer_action": "1",
                    "confirmation_identifiant": "membre_suppr",
                    "environnement_confirme": "local",
                    "motif": "Compte test en double",
                },
            )
        self.assertFalse(User.objects.filter(pk=pk_suppr).exists())
        self.assertFalse(chemin_audio_b.exists())
        self.assertTrue(
            JournalActionAdmin.objects.filter(
                action=JournalActionAdmin.ACTION_SUPPRIMER_COMPTE, cible_username="membre_suppr"
            ).exists()
        )

    def test_parcours_connexion_deconnexion_reconnexion_et_anti_elevation(self):
        from io import StringIO
        from django.core.management import call_command
        from django.core.management.base import CommandError

        # 1. Connexion réelle par formulaire POST /connexion/ (sans ?next=) -> redirige vers /super-admin/
        r_login = self.client.post("/connexion/", {
            "username": "super_chef",
            "password": "MotDePasseValide123!",
            "garder_session": "on",
        })
        self.assertRedirects(r_login, "/super-admin/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/super-admin/").status_code, 200)
        # Le lien Super Admin est aussi visible sur /profil/ pour ce compte
        self.assertContains(self.client.get("/profil/"), 'href="/super-admin/"')

        # 2. Déconnexion puis reconnexion avec ?next=/super-admin/
        r_logout = self.client.post("/deconnexion/")
        self.assertRedirects(r_logout, "/deconnexion/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/super-admin/").status_code, 302)

        r_relogin = self.client.post("/connexion/?next=/super-admin/", {
            "username": "super_chef@exemple.test",
            "password": "MotDePasseValide123!",
            "next": "/super-admin/",
        })
        self.assertRedirects(r_relogin, "/super-admin/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/super-admin/").status_code, 200)

        # 3. Bascule de compte depuis un 403 membre ordinaire + blocage open-redirect externe
        self.client.force_login(self.collab)
        r_bascule = self.client.post("/deconnexion/", {"next": "/connexion/?next=/super-admin/"})
        self.assertRedirects(r_bascule, "/connexion/?next=/super-admin/", fetch_redirect_response=False)

        self.client.force_login(self.collab)
        r_open = self.client.post("/deconnexion/", {"next": "https://attaquant.exemple/phish"})
        self.assertRedirects(r_open, "/deconnexion/", fetch_redirect_response=False)

        # 4. Aucune élévation de privilèges par injection de paramètres sur /profil/ ou /inscription/
        self.client.force_login(self.collab)
        self.client.post("/profil/", {
            "action": "fiche_personnelle",
            "prenom": "Marc",
            "village": "Roberval",
            "courriel": "marc_collab@exemple.test",
            "role": "superadmin",
            "is_superuser": "1",
            "is_staff": "1",
        })
        self.collab.refresh_from_db()
        self.collab.profile.refresh_from_db()
        self.assertFalse(self.collab.is_superuser)
        self.assertFalse(self.collab.is_staff)
        self.assertEqual(self.collab.profile.role, UserProfile.COLLABORATEUR)
        self.assertEqual(self.client.get("/super-admin/").status_code, 403)

        # 5. Commande reproductible gerer_superadmin : diagnostic, récupération et refus sur profil C1 non activé
        out_diag = StringIO()
        call_command("gerer_superadmin", "--diagnostic", stdout=out_diag)
        self.assertIn("@super_chef", out_diag.getvalue())

        out_recup = StringIO()
        call_command(
            "gerer_superadmin",
            "--username", "super_chef",
            "--lien-recuperation",
            "--domaine", "https://test.neovillage.org",
            stdout=out_recup,
        )
        ligne_lien = out_recup.getvalue().strip()
        self.assertIn("LIEN_RECUPERATION_UNIQUE=https://test.neovillage.org/connexion/nouveau-mot-de-passe/", ligne_lien)
        chemin_reset = ligne_lien.split("https://test.neovillage.org", 1)[1]
        self.client.logout()
        r_reset_page = self.client.get(chemin_reset, follow=True)
        self.assertEqual(r_reset_page.status_code, 200)

        attente_c1 = User.objects.create_user(username="citoyen_protege", first_name="Paul")
        attente_c1.set_unusable_password()
        attente_c1.save()
        emettre_jeton_activation(attente_c1, source_participant_cle="c1-protege")
        with self.assertRaises(CommandError):
            call_command("gerer_superadmin", "--username", "citoyen_protege", "--promouvoir")

        # 6. Association d'un courriel existant sans altérer le membre citoyen + envoi SMTP ciblé sans fuite de jeton
        from django.core import mail
        mail.outbox.clear()
        out_mail = StringIO()
        call_command(
            "gerer_superadmin",
            "--username", "super_chef",
            "--courriel", "marc_collab@exemple.test",
            "--envoyer-courriel-recuperation",
            "--domaine", "https://test.neovillage.org",
            stdout=out_mail,
        )
        self.superadmin.refresh_from_db()
        self.collab.refresh_from_db()
        self.assertEqual(self.superadmin.email, "marc_collab@exemple.test")
        self.assertEqual(self.collab.email, "marc_collab@exemple.test")
        self.assertNotIn("nouveau-mot-de-passe", out_mail.getvalue())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("super_chef", mail.outbox[0].body)
        self.assertNotIn("marc_collab\n", mail.outbox[0].body)


