import re

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase

from accounts.auth import normaliser_temp_pass, temp_pass_valide


class ConnexionTest(TestCase):
    def setUp(self):
        cache.clear()
        self.joey = User.objects.create_user(
            "Joey", email="joey@exemple.ca", password="un-mot-de-passe-solide", first_name="Joey")

    def _connecter(self, ident, mdp="un-mot-de-passe-solide", **extra):
        return self.client.post("/connexion/", {"username": ident, "password": mdp, **extra})

    def test_page_connexion_a_le_lien_oublie(self):
        r = self.client.get("/connexion/")
        self.assertContains(r, "/connexion/mot-de-passe-oublie/")

    def test_page_connexion_affiche_bienvenue_souverain(self):
        r = self.client.get("/connexion/")
        self.assertContains(r, "Bienvenue au Néovillage")
        self.assertContains(r, "Votre domaine numérique souverain")
        self.assertNotContains(r, "Le village prend la parole.")

    def test_nom_exact(self):
        self.assertRedirects(self._connecter("Joey", garder_session="on"), "/profil/",
                             fetch_redirect_response=False)

    def test_nom_insensible_a_la_casse_et_espaces(self):
        r = self._connecter("  joey ")
        self.assertEqual(r.status_code, 302)

    def test_courriel(self):
        r = self._connecter("JOEY@exemple.ca")
        self.assertEqual(r.status_code, 302)

    def test_mauvais_mot_de_passe(self):
        r = self._connecter("joey", "faux")
        self.assertContains(r, "incorrect")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_blocage_apres_cinq_echecs(self):
        for _ in range(5):
            self._connecter("joey", "faux")
        r = self._connecter("joey")  # même le bon mot de passe est refusé
        self.assertContains(r, "Trop d")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_session_courte_si_non_cochee(self):
        self._connecter("joey")
        self.assertTrue(self.client.session.get_expire_at_browser_close())

    def test_session_longue_si_cochee(self):
        self._connecter("joey", garder_session="on")
        self.assertFalse(self.client.session.get_expire_at_browser_close())


class MotDePasseOublieTest(TestCase):
    def setUp(self):
        cache.clear()
        self.joey = User.objects.create_user(
            "joey", email="joey@exemple.ca", password="ancien-mot-de-passe", first_name="Joey")

    def _lien_du_courriel(self):
        self.assertEqual(len(mail.outbox), 1)
        return re.search(r"https?://[^/]+(/connexion/nouveau-mot-de-passe/\S+)", mail.outbox[0].body).group(1)

    def test_parcours_complet_par_nom(self):
        r = self.client.post("/connexion/mot-de-passe-oublie/", {"email": "Joey"})
        self.assertRedirects(r, "/connexion/mot-de-passe-oublie/envoye/")
        self.assertEqual(mail.outbox[0].to, ["joey@exemple.ca"])
        self.assertIn("joey", mail.outbox[0].body)

        lien = self._lien_du_courriel()
        r = self.client.get(lien, follow=True)  # Django redirige vers .../set-password/
        self.assertContains(r, "Choisis ton nouveau mot de passe")
        r = self.client.post(r.redirect_chain[-1][0], {
            "new_password1": "nouvelle-phrase-de-passe", "new_password2": "nouvelle-phrase-de-passe"})
        self.assertRedirects(r, "/connexion/mot-de-passe-change/")

        self.joey.refresh_from_db()
        self.assertTrue(self.joey.check_password("nouvelle-phrase-de-passe"))

        # Le lien ne sert qu'une fois
        r = self.client.get(lien, follow=True)
        self.assertContains(r, "Ce lien ne fonctionne plus")

    def test_par_courriel(self):
        self.client.post("/connexion/mot-de-passe-oublie/", {"email": "JOEY@exemple.ca"})
        self.assertEqual(len(mail.outbox), 1)

    def test_compte_inconnu_meme_reponse(self):
        r = self.client.post("/connexion/mot-de-passe-oublie/", {"email": "personne"})
        self.assertRedirects(r, "/connexion/mot-de-passe-oublie/envoye/")
        self.assertEqual(len(mail.outbox), 0)

    def test_compte_sans_courriel(self):
        User.objects.create_user("sanscourriel", password="x" * 12)
        r = self.client.post("/connexion/mot-de-passe-oublie/", {"email": "sanscourriel"})
        self.assertRedirects(r, "/connexion/mot-de-passe-oublie/envoye/")
        self.assertEqual(len(mail.outbox), 0)


class TempPassTest(TestCase):
    def test_tolerant(self):
        self.assertTrue(temp_pass_valide("K7QM-P2XD", "k7qm p2xd"))
        self.assertTrue(temp_pass_valide("K7QM-P2XD", "K7QMP2XD"))
        self.assertTrue(temp_pass_valide("aB3_xY9-kLm", " ab3_xy9klm "))
        self.assertFalse(temp_pass_valide("K7QM-P2XD", "K7QM-P2XE"))
        self.assertFalse(temp_pass_valide("", ""))

    def test_normaliser(self):
        self.assertEqual(normaliser_temp_pass(" k7qm-p2xd "), "K7QMP2XD")


class ReglagesCourrielTest(TestCase):
    def setUp(self):
        self.u = User.objects.create_user("marie", password="mot-de-passe-123")
        User.objects.create_user("autre", email="pris@exemple.ca", password="x" * 12)
        self.client.login(username="marie", password="mot-de-passe-123")

    def test_ajouter_courriel(self):
        self.client.post("/reglages/?section=motdepasse", {"section": "courriel", "courriel": "marie@exemple.ca"})
        self.u.refresh_from_db()
        self.assertEqual(self.u.email, "marie@exemple.ca")

    def test_courriel_deja_pris(self):
        self.client.post("/reglages/?section=motdepasse", {"section": "courriel", "courriel": "PRIS@exemple.ca"})
        self.u.refresh_from_db()
        self.assertEqual(self.u.email, "")


class PagesTest(TestCase):
    def test_pages_s_affichent(self):
        for url, texte in [
            ("/connexion/mot-de-passe-oublie/", "Mot de passe oublié"),
            ("/connexion/mot-de-passe-oublie/envoye/", "Vérifie tes courriels"),
            ("/connexion/mot-de-passe-change/", "C'est fait"),
            ("/connexion/nouveau-mot-de-passe/MQ/faux-jeton/", "Ce lien ne fonctionne plus"),
        ]:
            self.assertContains(self.client.get(url), texte, msg_prefix=url)


class DeconnexionTest(TestCase):
    AU_REVOIR = "Au revoir et à bientôt au village!"

    def setUp(self):
        User.objects.create_user("marie", password="mot-de-passe-123")
        self.client = Client(enforce_csrf_checks=True)
        self.client.login(username="marie", password="mot-de-passe-123")

    def connecte(self):
        return "_auth_user_id" in self.client.session

    def test_bouton_deconnecte_et_dit_au_revoir(self):
        page = self.client.get("/deconnexion/")
        jeton = str(page.context["csrf_token"])
        r = self.client.post("/deconnexion/", {"csrfmiddlewaretoken": jeton}, follow=True)
        self.assertContains(r, self.AU_REVOIR)
        self.assertFalse(self.connecte())

    def test_jeton_perime_deja_deconnecte(self):
        self.client.logout()
        r = self.client.post("/deconnexion/", {"csrfmiddlewaretoken": "x" * 64}, follow=True)
        self.assertContains(r, self.AU_REVOIR)

    def test_jeton_perime_encore_connecte_demande_confirmation(self):
        r = self.client.post("/deconnexion/", {"csrfmiddlewaretoken": "x" * 64}, follow=True)
        self.assertContains(r, "Veux-tu te déconnecter")
        self.assertTrue(self.connecte())

    def test_lien_direct_ne_deconnecte_pas(self):
        self.assertContains(self.client.get("/deconnexion/"), "Veux-tu te déconnecter")
        self.assertTrue(self.connecte())

    def test_csrf_reste_protege_ailleurs(self):
        self.client.logout()
        r = self.client.post("/connexion/", {"username": "marie", "password": "mot-de-passe-123"})
        self.assertEqual(r.status_code, 403)
