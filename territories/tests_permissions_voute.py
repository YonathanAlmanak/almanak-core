"""Tests de séparation des robots — table de permissions (avis du Grand Conseil, 29/12/26).

Vérifie que chaque robot reste dans son périmètre et qu'un accès hors périmètre
est bloqué structurellement (PermissionError), pas seulement par convention.
"""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from profiles.models import UserProfile
from territories.models import ConsentementRobot
from territories.permissions_voute import (
    ACTION_ANALYSER, ACTION_ECRIRE, ACTION_LIRE, ACTION_RESUMER,
    DOSSIERS_COMMUNAUTAIRES, DOSSIERS_PARTAGEABLES, DOSSIERS_PRIVES,
    ROBOT_ALMA, ROBOT_BIBLIOTHECAIRE, ROBOT_VILLAGE,
    verifier_acces,
)
from territories import mur_voute


class VouteMemoire:
    """Double en mémoire de VouteAdapter pour les tests."""
    ecrits = {}
    supprimes = set()

    def __init__(self, nc_username="village", base_url="https://atelier.test"):
        self.nc_username = nc_username
        self.base_url = base_url

    def ecrire(self, chemin, contenu):
        self.ecrits[(self.nc_username, chemin)] = contenu
        return True

    def supprimer(self, chemin):
        self.supprimes.add((self.nc_username, chemin))
        return True

    def _absent(self, chemin):
        return (self.nc_username, chemin) not in self.ecrits


# ── Tests du garde-fou structurel (verifier_acces) ───────────────────────────

class PerimetreStructurelTests(TestCase):
    """Le périmètre structurel de chaque robot est respecté."""

    def test_village_peut_ecrire_dans_mur(self):
        self.assertTrue(verifier_acces(ROBOT_VILLAGE, "Mur/conversation.md", ACTION_ECRIRE))

    def test_village_peut_lire_mur(self):
        self.assertTrue(verifier_acces(ROBOT_VILLAGE, "Mur/conversation.md", ACTION_LIRE))

    def test_village_bloque_hors_mur(self):
        for dossier in ("Almanak/Bienvenue.md", "1-Inbox/brut.md", "2-Projets/x.md",
                        "3-Rôles/y.md", "4-Ressources/z.md", "5-Archives/a.md"):
            self.assertFalse(verifier_acces(ROBOT_VILLAGE, dossier, ACTION_ECRIRE), dossier)

    def test_village_ne_peut_pas_analyser(self):
        self.assertFalse(verifier_acces(ROBOT_VILLAGE, "Mur/x.md", ACTION_ANALYSER))

    def test_bibliothecaire_peut_lire_partageables(self):
        for d in DOSSIERS_PARTAGEABLES:
            self.assertTrue(verifier_acces(ROBOT_BIBLIOTHECAIRE, f"{d}/note.md", ACTION_LIRE), d)

    def test_bibliothecaire_ne_peut_pas_ecrire(self):
        self.assertFalse(verifier_acces(ROBOT_BIBLIOTHECAIRE, "4-Ressources/x.md", ACTION_ECRIRE))

    def test_bibliothecaire_bloque_prives(self):
        for d in DOSSIERS_PRIVES:
            self.assertFalse(verifier_acces(ROBOT_BIBLIOTHECAIRE, f"{d}/note.md", ACTION_LIRE), d)

    def test_alma_peut_lire_analyser_resumer_partageables(self):
        for action in (ACTION_LIRE, ACTION_ANALYSER, ACTION_RESUMER):
            self.assertTrue(verifier_acces(ROBOT_ALMA, "4-Ressources/note.md", action), action)

    def test_alma_bloque_prives(self):
        for d in DOSSIERS_PRIVES:
            self.assertFalse(verifier_acces(ROBOT_ALMA, f"{d}/secret.md", ACTION_LIRE), d)

    def test_robot_inconnu_bloque(self):
        self.assertFalse(verifier_acces("pirate", "Mur/x.md", ACTION_LIRE))


# ── Tests du garde-fou intégré dans VouteVillage ─────────────────────────────

@override_settings(NC_VOUTE_VILLAGE="neovillage")
class VouteVillageGardeTests(TestCase):
    """VouteVillage bloque les écritures hors de Mur/ au niveau du code."""

    def setUp(self):
        VouteMemoire.ecrits = {}
        VouteMemoire.supprimes = set()

    def _village(self):
        with patch.object(mur_voute, "VILLAGE_USER", "robot-village"), \
             patch.object(mur_voute, "_VILLAGE_AUTH", ("robot-village", "s")):
            return mur_voute.VouteVillage()

    def test_ecrire_dans_mur_passe(self):
        v = self._village()
        appels = []
        with patch.object(mur_voute.VouteAdapter, "ecrire",
                          lambda self, c, t: appels.append(c) or True):
            self.assertTrue(v.ecrire("Mur/conversation.md", "contenu"))
        self.assertEqual(appels, ["Mur/conversation.md"])

    def test_supprimer_dans_mur_passe(self):
        v = self._village()
        appels = []
        with patch.object(mur_voute.VouteAdapter, "supprimer",
                          lambda self, c: appels.append(c) or True):
            self.assertTrue(v.supprimer("Mur/Archives/ancien.md"))
        self.assertEqual(appels, ["Mur/Archives/ancien.md"])

    def test_ecrire_dans_inbox_leve_permission_error(self):
        v = self._village()
        with self.assertRaises(PermissionError):
            v.ecrire("1-Inbox/capture.md", "contenu")

    def test_ecrire_dans_projets_leve_permission_error(self):
        v = self._village()
        with self.assertRaises(PermissionError):
            v.ecrire("2-Projets/secret.md", "contenu")

    def test_ecrire_dans_roles_leve_permission_error(self):
        v = self._village()
        with self.assertRaises(PermissionError):
            v.ecrire("3-Rôles/personnel.md", "contenu")

    def test_ecrire_dans_ressources_leve_permission_error(self):
        v = self._village()
        with self.assertRaises(PermissionError):
            v.ecrire("4-Ressources/reference.md", "contenu")

    def test_ecrire_dans_almanak_leve_permission_error(self):
        v = self._village()
        with self.assertRaises(PermissionError):
            v.ecrire("Almanak/Bienvenue.md", "pirate")

    def test_supprimer_hors_mur_leve_permission_error(self):
        v = self._village()
        with self.assertRaises(PermissionError):
            v.supprimer("5-Archives/vieux.md")


# ── Tests du modèle ConsentementRobot ─────────────────────────────────────────

class ConsentementRobotTests(TestCase):
    """Le modèle de consentement enregistre les permissions dossier par dossier."""

    def setUp(self):
        self.user = User.objects.create_user("luc", password="pass1234")

    def test_accorder_et_verifier(self):
        ConsentementRobot.objects.create(
            user=self.user, robot=ConsentementRobot.ROBOT_ALMA,
            dossier="4-Ressources", action=ConsentementRobot.ACTION_LIRE,
            accorde=True,
        )
        self.assertTrue(
            ConsentementRobot.objects.filter(
                user=self.user, robot="alma", dossier="4-Ressources",
                action="lire", accorde=True,
            ).exists()
        )

    def test_refuser_par_defaut(self):
        ConsentementRobot.objects.create(
            user=self.user, robot=ConsentementRobot.ROBOT_BIBLIOTHECAIRE,
            dossier="4-Ressources", action=ConsentementRobot.ACTION_LIRE,
        )
        c = ConsentementRobot.objects.get(user=self.user)
        self.assertFalse(c.accorde)

    def test_unicite_par_combinaison(self):
        ConsentementRobot.objects.create(
            user=self.user, robot="alma", dossier="4-Ressources",
            action="lire", accorde=True,
        )
        from django.db import IntegrityError
        with self.assertRaises(IntegrityError):
            ConsentementRobot.objects.create(
                user=self.user, robot="alma", dossier="4-Ressources",
                action="lire", accorde=False,
            )

    def test_deux_actions_meme_dossier(self):
        for action in ("lire", "analyser"):
            ConsentementRobot.objects.create(
                user=self.user, robot="alma", dossier="4-Ressources",
                action=action, accorde=True,
            )
        self.assertEqual(
            ConsentementRobot.objects.filter(user=self.user).count(), 2
        )
