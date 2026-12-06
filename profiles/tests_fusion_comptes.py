"""Fusion de comptes d'une même personne (Q791, 06/12/26)."""
from io import StringIO

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import TestCase

from .fusion_comptes import ErreurFusion, fusionner_comptes
from .models import Invitation, ReponseQDJ, ResonanceMicroOuvert, UserProfile


class FusionComptesTests(TestCase):
    def setUp(self):
        self.garde = User.objects.create_user("yonathan", email="admin@almanak.org", password="x")
        UserProfile.objects.create(user=self.garde, role=UserProfile.SUPERADMIN)
        self.beta = User.objects.create_user("jonathan", email="yonathan@neovillage.org",
                                             password="y", first_name="Jonathan")
        UserProfile.objects.create(user=self.beta, village="Sainte-Émélie-de-l'Énergie",
                                   bio_courte="Artiste", role=UserProfile.MEMBER)
        self.essai = User.objects.create_user("MonsieurTest", email="jonathan@neovillage.org", password="z")
        self.autre = User.objects.create_user("joey", email="joey@exemple.ca", password="w")
        UserProfile.objects.create(user=self.autre, parrain=self.beta)

        self.rep_beta = ReponseQDJ.objects.create(user=self.beta, question_id="fierte",
                                                  question_texte="Fierté ?", corps="Mes enfants")
        ReponseQDJ.objects.create(user=self.garde, question_id="vision", question_texte="Vision ?")
        # Doublon : les deux comptes ont répondu à « vision ».
        self.doublon = ReponseQDJ.objects.create(user=self.beta, question_id="vision",
                                                 question_texte="Vision ?")
        rep_joey = ReponseQDJ.objects.create(user=self.autre, question_id="fierte", question_texte="F")
        ResonanceMicroOuvert.objects.create(user=self.beta, reponse=rep_joey)
        Invitation.objects.create(parrain=self.beta, prenom="Steve")
        groupe = Group.objects.create(name="batisseurs")
        self.essai.groups.add(groupe)

    def test_essai_a_blanc_ne_change_rien(self):
        r = fusionner_comptes(self.garde.pk, [self.beta.pk, self.essai.pk])
        self.assertFalse(r["applique"])
        self.assertIn("profiles.ReponseQDJ.user", r["deplaces"])
        self.beta.refresh_from_db()
        self.assertTrue(self.beta.is_active)
        self.assertEqual(ReponseQDJ.objects.filter(user=self.beta).count(), 2)

    def test_fusion_rattache_tout_et_desactive_sans_effacer(self):
        r = fusionner_comptes(self.garde.pk, [self.beta.pk, self.essai.pk], appliquer=True)
        self.rep_beta.refresh_from_db()
        self.assertEqual(self.rep_beta.user, self.garde)
        self.assertTrue(ResonanceMicroOuvert.objects.filter(user=self.garde).exists())
        self.assertTrue(Invitation.objects.filter(parrain=self.garde).exists())
        self.assertEqual(self.autre.profile.__class__.objects.get(user=self.autre).parrain, self.garde)
        self.assertTrue(self.garde.groups.filter(name="batisseurs").exists())
        # Le doublon reste chez le compte source, signalé au rapport.
        self.doublon.refresh_from_db()
        self.assertEqual(self.doublon.user, self.beta)
        self.assertTrue(any("doublon" in l for l in r["laisses"]))
        # Profil complété sans écraser, rôle du compte gardé intact.
        p = UserProfile.objects.get(user=self.garde)
        self.assertEqual(p.village, "Sainte-Émélie-de-l'Énergie")
        self.assertEqual(p.role, UserProfile.SUPERADMIN)
        self.garde.refresh_from_db()
        self.assertEqual(self.garde.first_name, "Jonathan")
        # Sources désactivées, conservées, courriel libéré.
        for u in (self.beta, self.essai):
            u.refresh_from_db()
            self.assertFalse(u.is_active)
            self.assertEqual(u.email, "")
        self.assertEqual(User.objects.count(), 4)
        self.assertFalse(User.objects.filter(email__iexact="jonathan@neovillage.org").exists())

    def test_le_compte_garde_se_connecte_toujours(self):
        fusionner_comptes(self.garde.pk, [self.beta.pk, self.essai.pk], appliquer=True)
        self.assertTrue(self.client.login(username="yonathan", password="x"))
        self.assertFalse(self.client.login(username="jonathan", password="y"))

    def test_refuse_de_fusionner_un_compte_avec_lui_meme(self):
        with self.assertRaises(ErreurFusion):
            fusionner_comptes(self.garde.pk, [self.garde.pk])

    def test_commande_essai_a_blanc_par_defaut(self):
        out = StringIO()
        call_command("fusionner_comptes", garder=self.garde.pk,
                     sources=f"{self.beta.pk},{self.essai.pk}", stdout=out)
        self.assertIn("ESSAI À BLANC", out.getvalue())
        self.assertIn("Courriel retiré : MonsieurTest : jonathan@neovillage.org", out.getvalue())
        self.essai.refresh_from_db()
        self.assertTrue(self.essai.is_active)
