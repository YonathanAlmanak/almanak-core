"""Tests du parcours pionnier V1 : inscription sans mot de passe, parrainage, accueil guidé par Alma et 4 missions sur Le Mur."""

import io
import json
import os
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from profiles.models import Invitation, MessageSalon, ReponseQDJ, Salon, UserProfile
from territories.models import PublicationMur


def _png_file(nom="portrait.png"):
    buf = io.BytesIO()
    Image.new("RGB", (120, 120), color=(46, 74, 51)).save(buf, format="PNG")
    return SimpleUploadedFile(nom, buf.getvalue(), content_type="image/png")


@override_settings(MICRO_OUVERT_UI_SIMPLIFIEE=False, GEOCODAGE_ACTIF=False)
class ParcoursPionnierEtAccueilAlmaTests(TestCase):
    def setUp(self):
        self.parrain = User.objects.create_user(
            "yonathan", "yonathan@example.org", "mot-de-passe-solide", first_name="Yonathan"
        )
        UserProfile.objects.create(
            user=self.parrain,
            role=UserProfile.SUPERADMIN,
            nom_artiste="Yonathan",
            village="Sainte-Émélie-de-l'Énergie",
        )
        self.inv = Invitation.objects.create(
            parrain=self.parrain,
            prenom="Camille",
            village="Rawdon",
            courriel="camille@example.org",
        )

    def test_inscription_parrainee_sans_mdp_ouvre_accueil_alma_et_mur(self):
        r = self.client.post(
            f"/inscription/{self.inv.jeton}/",
            {
                "prenom": "Camille",
                "village": "Rawdon",
                "courriel": "camille@example.org",
                "password": "",
            },
        )
        self.assertRedirects(r, "/accueil-alma/", fetch_redirect_response=False)

        camille = User.objects.get(email="camille@example.org")
        self.assertFalse(camille.has_usable_password())
        self.assertEqual(camille.profile.role, UserProfile.MEMBER)
        self.assertEqual(camille.profile.parrain, self.parrain)
        # Rawdon résolu automatiquement depuis le référentiel hors-ligne
        self.assertIsNotNone(camille.profile.lat)
        self.assertIsNotNone(camille.profile.lon)

        # Accès immédiat à /accueil-alma/ et au Mur des pionniers (/mur/) avec les 4 missions
        r_alma = self.client.get("/accueil-alma/")
        self.assertEqual(r_alma.status_code, 200)
        self.assertContains(r_alma, "Bienvenue au Néovillage, Camille")
        self.assertContains(r_alma, "Yonathan")

        r_mur = self.client.get("/mur/")
        self.assertEqual(r_mur.status_code, 200)
        self.assertContains(r_mur, "Tes 4 premiers pas au Néovillage")
        self.assertContains(r_mur, "0 / 4")

    def test_inscription_libre_sans_invitation_acces_alma_mais_hors_mur(self):
        r = self.client.post(
            "/inscription/",
            {
                "prenom": "Alex",
                "village": "Sutton",
                "courriel": "alex@example.org",
                "password": "",
            },
        )
        self.assertRedirects(r, "/accueil-alma/", fetch_redirect_response=False)
        alex = User.objects.get(email="alex@example.org")
        self.assertEqual(alex.profile.role, UserProfile.COLLABORATEUR)
        self.assertIsNone(alex.profile.parrain)

        # Peut utiliser l'accueil guidé par Alma malgré le statut collaborateur
        self.assertEqual(self.client.get("/accueil-alma/").status_code, 200)
        # Reste bloqué hors du Mur interne (redirigé par CollaborateurMiddleware)
        r_mur = self.client.get("/mur/")
        self.assertEqual(r_mur.status_code, 302)

    @patch.dict(os.environ, {"ALMA_ONBOARDING_LLM": "0"})
    def test_parcours_7_etapes_alma_remplit_profil_et_batit_voute_md(self):
        self.client.post(
            f"/inscription/{self.inv.jeton}/",
            {"prenom": "Camille", "village": "", "courriel": "camille@example.org", "password": ""},
        )
        camille = User.objects.get(email="camille@example.org")

        etapes = [
            {"etape": "photo", "passer": True},
            {"etape": "village", "valeur": "Sainte-Émélie-de-l'Énergie", "consent_carte": True},
            {"etape": "bio", "valeur": "Artisane bois et permacultrice au village.", "casquettes": ["Artisan", "Permaculteur"]},
            {"etape": "passions", "valeur": "Forêt nourricière, menuiserie, musique trad"},
            {"etape": "projets", "valeur": "Atelier communautaire de réparation et d'ébénisterie"},
            {"etape": "experience", "valeur": "12 ans d'ébénisterie et d'animation d'ateliers", "peut_enseigner": "Affûtage, tournage sur bois"},
            {"etape": "reseau", "valeur": "Des voisins bricoleurs et des artistes pour co-créer"},
        ]

        dernier = None
        for payload in etapes:
            r = self.client.post(
                "/api/alma/accueil-guide/",
                data=json.dumps(payload),
                content_type="application/json",
            )
            self.assertEqual(r.status_code, 200, payload["etape"])
            dernier = r.json()
            self.assertTrue(dernier["ok"])
            self.assertTrue(dernier["echo"])

        self.assertTrue(dernier["termine"])
        camille.profile.refresh_from_db()
        self.assertEqual(camille.profile.village, "Sainte-Émélie-de-l'Énergie")
        self.assertTrue(camille.profile.consent_carte)
        self.assertEqual(camille.profile.bio_courte, "Artisane bois et permacultrice au village.")
        self.assertEqual(camille.profile.casquettes, "Artisan, Permaculteur")
        self.assertIn("Forêt nourricière", camille.profile.passions)
        self.assertIn("ébénisterie", camille.profile.offre_culturelle)
        self.assertIn("Affûtage", camille.profile.peut_enseigner)
        self.assertIn("voisins bricoleurs", camille.profile.relations_cherchees)
        self.assertEqual(camille.profile.onboarding_etape, 8)

        voute_md = dernier["profil"]["voute_md"]
        self.assertIn("# Mon profil Almanak — Camille", voute_md)
        self.assertIn("Sainte-Émélie-de-l'Énergie", voute_md)
        self.assertIn("[[2-Projets/", voute_md)
        self.assertIn("[[3-Casquettes/Artisan|Artisan]]", voute_md)
        self.assertIn("[[4-Ressources/", voute_md)
        self.assertIn("parrain: Yonathan", voute_md)

        # Notes atomiques distinctes : _Hub.md + Mon profil Almanak.md + projets + casquettes + passions/savoir-faire
        chemins = {n["chemin"] for n in dernier["profil"]["voute_notes"]}
        self.assertIn("_Hub.md", chemins)
        self.assertIn("Mon profil Almanak.md", chemins)
        self.assertIn("3-Casquettes/Artisan.md", chemins)
        self.assertIn("3-Casquettes/Permaculteur.md", chemins)
        self.assertTrue(any(c.startswith("2-Projets/") for c in chemins))
        self.assertTrue(any(c.startswith("4-Ressources/") and "nourricière" in c for c in chemins))
        self.assertTrue(any(c.startswith("4-Ressources/") and "Affûtage" in c for c in chemins))

        # Téléchargement ZIP Obsidian complet (structure Intelligence)
        import zipfile
        r_zip = self.client.get("/accueil-alma/voute.zip")
        self.assertEqual(r_zip.status_code, 200)
        self.assertEqual(r_zip["Content-Type"], "application/zip")
        with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
            noms_zip = zf.namelist()
        self.assertTrue(any(n.endswith("/_Hub.md") for n in noms_zip))
        self.assertTrue(any(n.endswith("/CLAUDE.md") for n in noms_zip))
        self.assertTrue(any(n.endswith("/SKILLS.md") for n in noms_zip))
        self.assertTrue(any(n.endswith("/1-Inbox/_Contexte.md") for n in noms_zip))
        self.assertTrue(any(n.endswith("/3-Casquettes/Artisan.md") for n in noms_zip))

    def test_missions_depart_mur_se_cochent_automatiquement_puis_disparaissent(self):
        self.client.post(
            f"/inscription/{self.inv.jeton}/",
            {"prenom": "Camille", "village": "Rawdon", "courriel": "camille@example.org", "password": ""},
        )
        camille = User.objects.get(email="camille@example.org")

        # 0 / 4 au départ
        r0 = self.client.get("/mur/")
        self.assertContains(r0, "0 / 4")

        # 1. Portrait complet (village + bio + photo)
        camille.profile.bio_courte = "Bonjour depuis Rawdon !"
        camille.profile.photo.save("camille.png", _png_file(), save=True)
        self.assertContains(self.client.get("/mur/"), "1 / 4")

        # 2. Micro Ouvert
        ReponseQDJ.objects.create(
            user=camille, question_id="q-test", question_texte="Ta vision ?", corps="Entraide.", publie=True
        )
        self.assertContains(self.client.get("/mur/"), "2 / 4")

        # 3. Parvis
        parvis, _ = Salon.objects.get_or_create(slug="parvis", defaults={"nom": "Le Parvis", "acces": Salon.TOUS})
        MessageSalon.objects.create(salon=parvis, auteur=camille, corps="Salut tout le monde !")
        self.assertContains(self.client.get("/mur/"), "3 / 4")

        # 4. Première publication sur Le Mur -> la carte des missions disparaît !
        PublicationMur.objects.create(auteur=camille, texte="Mon premier partage sur Le Mur !")
        r4 = self.client.get("/mur/")
        self.assertEqual(r4.status_code, 200)
        self.assertNotContains(r4, 'id="mur-missions-card"')

    @patch.dict(os.environ, {"ALMA_ONBOARDING_LLM": "0"})
    def test_dialogue_libre_et_question_en_cours_de_route_ne_saute_pas_l_etape(self):
        self.client.post(
            f"/inscription/{self.inv.jeton}/",
            {"prenom": "Camille", "village": "Rawdon", "courriel": "camille@example.org", "password": ""},
        )
        camille = User.objects.get(email="camille@example.org")

        # Pose une question à Alma pendant l'étape bio : reste sur bio (index 2), n'écrase pas bio_courte
        r_q = self.client.post(
            "/api/alma/accueil-guide/",
            data=json.dumps({"etape": "bio", "valeur": "Qui pourra voir ma bio publique ?"}),
            content_type="application/json",
        )
        self.assertEqual(r_q.status_code, 200)
        d = r_q.json()
        self.assertTrue(d["ok"])
        self.assertTrue(d["dialogue_seulement"])
        self.assertEqual(d["prochain_index"], 2)
        camille.profile.refresh_from_db()
        self.assertEqual(camille.profile.bio_courte, "")

        # Dialogue libre après les 7 étapes
        r_l = self.client.post(
            "/api/alma/accueil-guide/",
            data=json.dumps({"etape": "libre", "mode": "discuter", "valeur": "C'est quoi la suite sur Le Mur ?"}),
            content_type="application/json",
        )
        self.assertEqual(r_l.status_code, 200)
        self.assertTrue(r_l.json()["dialogue_seulement"])
        self.assertTrue(r_l.json()["termine"])

        # Vérifie que le bouton avatar cliquable est présent sur la page
        r_page = self.client.get("/accueil-alma/")
        self.assertContains(r_page, 'id="aa-fiche-avatar-btn"')
        self.assertContains(r_page, 'id="aa-quick-photo"')
