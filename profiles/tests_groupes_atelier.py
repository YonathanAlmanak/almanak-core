"""Les groupes de l'atelier suivent les rôles d'Almanak (Q829)."""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase

from profiles import groupes_atelier as ga
from profiles.models import UserProfile, Vouch


class AtelierMemoire:
    """Un faux OCS : les groupes de chaque compte, en mémoire."""

    def __init__(self, groupes=None):
        self.groupes = groupes or {}
        self.existants = {"admin", "batisseurs"}

    def __call__(self, methode, chemin, data=None):
        if chemin == "groups":
            if methode == "POST":
                cree = data["groupid"] not in self.existants
                self.existants.add(data["groupid"])
                return cree, None
            return True, {"groups": sorted(self.existants)}
        compte = chemin.split("/")[1]
        actuels = self.groupes.setdefault(compte, set())
        if methode == "GET":
            return True, {"groups": sorted(actuels)}
        if methode == "POST":
            actuels.add(data["groupid"])
        else:
            actuels.discard(data["groupid"])
        return True, []


class GroupesAtelierTests(TestCase):
    def setUp(self):
        self.atelier = AtelierMemoire()
        for p in (patch.object(ga, "_ocs", self.atelier), patch.object(ga, "VOUTE_USER", "almanak-bot")):
            p.start()
            self.addCleanup(p.stop)
        self.boss = User.objects.create_user("boss", "b@example.org", "x", is_superuser=True)
        UserProfile.objects.create(user=self.boss, role=UserProfile.SUPERADMIN, nc_username="boss")

    def _membre(self, nom, **kw):
        user = User.objects.create_user(nom, f"{nom}@example.org", "x")
        return UserProfile.objects.create(user=user, nc_username=nom, **kw)

    def test_les_groupes_suivent_le_role_et_le_parrainage(self):
        seul = self._membre("seul")
        parraine = self._membre("marie", parrain=self.boss)
        collab = self._membre("invite", role=UserProfile.COLLABORATEUR, parrain=self.boss)
        garanti = self._membre("luc")
        Vouch.objects.create(source=self.boss, cible=garanti.user)

        for p in (seul, parraine, collab, garanti):
            self.assertTrue(ga.synchroniser(p))
        self.assertEqual(self.atelier.groupes["seul"], {"membres"})
        self.assertEqual(self.atelier.groupes["marie"], {"membres", "pionniers"})
        self.assertEqual(self.atelier.groupes["invite"], {"collaborateurs"})
        self.assertEqual(self.atelier.groupes["luc"], {"membres", "pionniers"})

    def test_trois_garants_font_un_ambassadeur(self):
        luc = self._membre("luc")
        garants = [self.boss] + [User.objects.create_user(f"g{i}", f"g{i}@example.org", "x") for i in range(2)]
        for g in garants[:2]:
            Vouch.objects.create(source=g, cible=luc.user)
        ga.synchroniser(luc)
        self.assertEqual(self.atelier.groupes["luc"], {"membres", "pionniers"})
        Vouch.objects.create(source=garants[2], cible=luc.user)
        ga.synchroniser(luc)
        self.assertEqual(self.atelier.groupes["luc"], {"membres", "pionniers", "ambassadeurs"})

    def test_almanak_retire_des_groupes_geres_sans_toucher_aux_autres(self):
        self.atelier.groupes["marie"] = {"pionniers", "batisseurs", "admin"}
        marie = self._membre("marie")  # plus de parrain : n'est plus pionnière
        self.assertTrue(ga.synchroniser(marie))
        self.assertEqual(self.atelier.groupes["marie"], {"membres", "batisseurs", "admin"})

    def test_sans_compte_sur_l_atelier_rien_n_est_tente(self):
        sans = self._membre("sans")
        sans.nc_username = ""
        self.assertFalse(ga.synchroniser(sans))
        self.assertNotIn("sans", self.atelier.groupes)

    def test_sans_acces_du_robot_aucun_appel(self):
        with patch.object(ga, "VOUTE_USER", None):
            self.assertFalse(ga.creer_groupes())

    def test_creer_groupes_accepte_les_groupes_deja_la(self):
        self.atelier.existants.add("membres")
        self.assertTrue(ga.creer_groupes())
        self.assertTrue({"membres", "pionniers", "collaborateurs", "ambassadeurs"} <= self.atelier.existants)

    def test_un_garant_retire_declenche_une_mise_a_jour(self):
        luc = self._membre("luc")
        v = Vouch.objects.create(source=self.boss, cible=luc.user)
        with patch.object(ga, "a_jour") as a_jour:
            v.delete()
        a_jour.assert_called_once_with(luc.user_id)
