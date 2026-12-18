"""Tests complets de la connexion sans mot de passe (lien magique + code 6 chiffres par courriel)."""

import re
from datetime import timedelta

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from accounts.models import JetonConnexionCourriel
from profiles.models import UserProfile


class ConnexionMagiqueTests(TestCase):
    def setUp(self):
        cache.clear()
        mail.outbox.clear()
        self.superadmin = User.objects.create_user("boss", "boss@example.org", "Pass1234!", is_superuser=True)
        UserProfile.objects.create(user=self.superadmin, role=UserProfile.SUPERADMIN)
        self.user = User.objects.create_user(
            "sophie", "sophie@example.org", "Pass1234!", first_name="Sophie"
        )
        UserProfile.objects.create(user=self.user, role=UserProfile.MEMBER, parrain=self.superadmin)

    def _extraire_code_et_lien(self):
        self.assertEqual(len(mail.outbox), 1)
        m = mail.outbox[0]
        mc = re.search(r"(\d{3})\s?(\d{3})", m.subject)
        self.assertIsNotNone(mc, f"Code absent du sujet : {m.subject}")
        code = mc.group(1) + mc.group(2)
        ml = re.search(r"(/connexion/magique/[A-Za-z0-9_\-]+/)", m.body)
        self.assertIsNotNone(ml, f"Lien absent du corps : {m.body}")
        return code, ml.group(1)

    def test_page_connexion_affiche_option_sans_mdp_et_classique(self):
        r = self.client.get("/connexion/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Bienvenue au Néovillage")
        self.assertContains(r, "/connexion/magique/demander/")
        self.assertContains(r, "Ou entrer avec mon mot de passe")

    def test_anti_enumeration_adresse_inconnue(self):
        r = self.client.post("/connexion/magique/demander/", {"identifiant": "inexistant@example.org"})
        self.assertRedirects(r, "/connexion/code/", fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(JetonConnexionCourriel.objects.count(), 0)

    def test_connexion_par_code_6_chiffres_et_usage_unique_et_next_securise(self):
        r = self.client.post(
            "/connexion/magique/demander/",
            {
                "identifiant": "sophie@example.org",
                "garder_session": "on",
                "next": "https://neovillage.org/accueil/",
            },
        )
        self.assertRedirects(r, "/connexion/code/", fetch_redirect_response=False)
        code, _ = self._extraire_code_et_lien()

        # Jamais de code en clair en base de données
        jeton = JetonConnexionCourriel.objects.get(user=self.user)
        self.assertNotIn(code, jeton.code_hash)
        self.assertNotIn(code, jeton.jeton_hash)

        # Saisie avec espace au milieu (ex. "123 456") -> connexion réussie vers neovillage.org
        r_ok = self.client.post("/connexion/code/", {"code": f"{code[:3]} {code[3:]}"})
        self.assertEqual(r_ok.status_code, 302)
        self.assertEqual(r_ok["Location"], "https://neovillage.org/accueil/")
        self.assertIn("_auth_user_id", self.client.session)

        # Réutilisation du même code après déconnexion : refusée (400)
        self.client.logout()
        r_dup = self.client.post("/connexion/code/", {"identifiant": "sophie@example.org", "code": code})
        self.assertEqual(r_dup.status_code, 400)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_lien_magique_anti_scanner_get_puis_post(self):
        self.client.post("/connexion/magique/demander/", {"identifiant": "sophie"})
        _, lien = self._extraire_code_et_lien()

        # GET par un antivirus / pré-scanner ne consomme PAS le lien
        r_get1 = self.client.get(lien)
        self.assertEqual(r_get1.status_code, 200)
        self.assertContains(r_get1, "Confirmer ma connexion")
        self.assertNotIn("_auth_user_id", self.client.session)

        r_get2 = self.client.get(lien)
        self.assertEqual(r_get2.status_code, 200)

        # POST humain connecte et redirige le pionnier parrainé directement sur /mur/
        r_post = self.client.post(lien)
        self.assertRedirects(r_post, "/mur/", fetch_redirect_response=False)
        self.assertIn("_auth_user_id", self.client.session)

        # Une fois consommé, le lien est mort
        self.client.logout()
        self.assertEqual(self.client.get(lien).status_code, 400)

    def test_anti_bruteforce_5_echecs_brule_le_code(self):
        self.client.post("/connexion/magique/demander/", {"identifiant": "sophie@example.org"})
        code, _ = self._extraire_code_et_lien()
        mauvais = "000000" if code != "000000" else "999999"

        for _ in range(5):
            r = self.client.post("/connexion/code/", {"code": mauvais})
            self.assertEqual(r.status_code, 400)

        # Au 6e essai, même le bon code est refusé car le jeton est brûlé
        r_bon = self.client.post("/connexion/code/", {"code": code})
        self.assertEqual(r_bon.status_code, 400)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_expiration_10_minutes_et_rejet_next_malveillant(self):
        self.client.post(
            "/connexion/magique/demander/",
            {"identifiant": "sophie@example.org", "next": "https://evil.exemple/vol"},
        )
        code, lien = self._extraire_code_et_lien()
        jeton = JetonConnexionCourriel.objects.get(user=self.user)
        self.assertEqual(jeton.next_url, "")  # next malveillant nettoyé

        # Force l'expiration
        JetonConnexionCourriel.objects.filter(pk=jeton.pk).update(expire_le=timezone.now() - timedelta(seconds=5))
        self.assertEqual(self.client.post("/connexion/code/", {"code": code}).status_code, 400)
        self.assertEqual(self.client.get(lien).status_code, 400)

    def test_rate_limiting_demandes(self):
        for _ in range(5):
            r = self.client.post("/connexion/magique/demander/", {"identifiant": "sophie@example.org"})
            self.assertEqual(r.status_code, 302)
        r_trop = self.client.post("/connexion/magique/demander/", {"identifiant": "sophie@example.org"})
        self.assertEqual(r_trop.status_code, 429)
