"""Un compte sur l'atelier pour tout le monde (Q831)."""

from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase

from profiles import comptes_atelier as ca
from profiles.models import UserProfile


class ComptesAtelierTests(TestCase):
    def setUp(self):
        self.crees = {}
        self.existants = {}
        patcheurs = [
            patch.object(ca, "creer_utilisateur_bienvenue", self._creer),
            patch.object(ca, "courriel_du_compte", lambda u: self.existants.get(u)),
            patch.object(ca, "assurer_voute", lambda p: False),
        ]
        for p in patcheurs:
            p.start()
            self.addCleanup(p.stop)

    def _creer(self, username, nom, courriel):
        if username in self.existants:
            return False, "User already exists"
        self.crees[username] = courriel
        return True, ""

    def _membre(self, nom, courriel="", **kw):
        user = User.objects.create_user(nom, courriel, "x", first_name=nom.capitalize())
        return UserProfile.objects.create(user=user, **kw)

    def test_compte_cree_sans_mot_de_passe_avec_courriel_de_bienvenue(self):
        p = self._membre("marie", "marie@example.org")
        self.assertEqual(ca.provisionner(p), ca.CREE)
        self.assertEqual(self.crees, {"marie": "marie@example.org"})
        p.refresh_from_db()
        self.assertEqual(p.nc_username, "marie")

    def test_un_compte_desactive_n_est_jamais_touche(self):
        p = self._membre("compte-retire-1", "ancien@example.org")
        p.user.is_active = False
        p.user.save()
        self.assertEqual(ca.provisionner(p), ca.INACTIF)
        sortie = StringIO()
        call_command("creer_comptes_atelier", "--appliquer", stdout=sortie)
        self.assertEqual(self.crees, {})
        self.assertNotIn("compte-retire-1", sortie.getvalue())

    def test_sans_courriel_rien_n_est_cree(self):
        p = self._membre("luc")
        self.assertEqual(ca.provisionner(p), ca.SANS_COURRIEL)
        self.assertEqual(self.crees, {})

    def test_compte_existant_relie_seulement_si_le_courriel_concorde(self):
        self.existants = {"anne": "anne@example.org", "admin": "autre@example.org"}
        anne = self._membre("anne", "Anne@example.org")
        intrus = self._membre("admin", "moi@example.org")
        self.assertEqual(ca.provisionner(anne), ca.RELIE)
        self.assertEqual(ca.provisionner(intrus), ca.CONFLIT)
        intrus.refresh_from_db()
        self.assertEqual(intrus.nc_username, "")

    def test_essai_a_blanc_ne_cree_rien(self):
        self._membre("marie", "marie@example.org")
        self._membre("luc")
        sortie = StringIO()
        call_command("creer_comptes_atelier", stdout=sortie)
        self.assertEqual(self.crees, {})
        self.assertIn("essai à blanc", sortie.getvalue())
        self.assertIn("marie (member) : créé", sortie.getvalue())
        call_command("creer_comptes_atelier", "--appliquer", stdout=StringIO())
        self.assertEqual(set(self.crees), {"marie"})

    def test_la_fenetre_demande_le_courriel_puis_cree_le_compte(self):
        luc = self._membre("luc")
        self.client.force_login(luc.user)
        self.assertContains(self.client.get("/mes-droits/"), 'id="demande-courriel"')

        r = self.client.post("/mon-courriel/", {"courriel": "pas-un-courriel"})
        self.assertEqual(r.status_code, 302)
        luc.user.refresh_from_db()
        self.assertEqual(luc.user.email, "")

        with patch.object(ca, "en_arriere_plan") as suite:
            self.client.post("/mon-courriel/", {"courriel": "luc@example.org"})
        luc.user.refresh_from_db()
        self.assertEqual(luc.user.email, "luc@example.org")
        suite.assert_called_once_with(luc.user_id)
        self.assertNotContains(self.client.get("/mes-droits/"), 'id="demande-courriel"')

    def test_plus_tard_cache_la_fenetre_pour_la_session(self):
        luc = self._membre("luc")
        self.client.force_login(luc.user)
        self.client.post("/mon-courriel/", {"action": "plus_tard"})
        self.assertNotContains(self.client.get("/mes-droits/"), 'id="demande-courriel"')

    def test_un_courriel_deja_pris_est_refuse(self):
        self._membre("marie", "marie@example.org")
        luc = self._membre("luc")
        self.client.force_login(luc.user)
        self.client.post("/mon-courriel/", {"courriel": "MARIE@example.org"})
        luc.user.refresh_from_db()
        self.assertEqual(luc.user.email, "")
