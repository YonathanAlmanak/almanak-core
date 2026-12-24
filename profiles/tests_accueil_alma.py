"""Tests du parcours pionnier V1 : inscription sans mot de passe, parrainage, accueil guidé par Alma et 4 missions sur Le Mur."""

import io
import json
import os
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image

from profiles.models import Invitation, JetonActivationProfil, MessageSalon, ReponseQDJ, Salon, UserProfile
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
        self.assertContains(r_mur, "Tes premiers pas")
        self.assertContains(r_mur, "0/4")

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
        self.assertIn("[[3-Rôles/Artisan|Artisan]]", voute_md)
        self.assertIn("[[4-Ressources/", voute_md)
        self.assertIn("parrain: Yonathan", voute_md)

        # Notes atomiques distinctes : _Hub.md + Mon profil Almanak.md + projets + casquettes + passions/savoir-faire
        chemins = {n["chemin"] for n in dernier["profil"]["voute_notes"]}
        self.assertIn("_Hub.md", chemins)
        self.assertIn("Mon profil Almanak.md", chemins)
        self.assertIn("3-Rôles/Artisan.md", chemins)
        self.assertIn("3-Rôles/Permaculteur.md", chemins)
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
        self.assertTrue(any(n.endswith("/3-Rôles/Artisan.md") for n in noms_zip))

    def test_missions_depart_mur_se_cochent_automatiquement_puis_disparaissent(self):
        self.client.post(
            f"/inscription/{self.inv.jeton}/",
            {"prenom": "Camille", "village": "Rawdon", "courriel": "camille@example.org", "password": ""},
        )
        camille = User.objects.get(email="camille@example.org")

        # 0 / 4 au départ
        r0 = self.client.get("/mur/")
        self.assertContains(r0, "0/4")

        # 1. Portrait complet (village + bio + photo)
        camille.profile.bio_courte = "Bonjour depuis Rawdon !"
        camille.profile.photo.save("camille.png", _png_file(), save=True)
        self.assertContains(self.client.get("/mur/"), "1/4")

        # 2. Micro Ouvert
        ReponseQDJ.objects.create(
            user=camille, question_id="q-test", question_texte="Ta vision ?", corps="Entraide.", publie=True
        )
        self.assertContains(self.client.get("/mur/"), "2/4")

        # 3. Parvis
        parvis, _ = Salon.objects.get_or_create(slug="parvis", defaults={"nom": "Le Parvis", "acces": Salon.TOUS})
        MessageSalon.objects.create(salon=parvis, auteur=camille, corps="Salut tout le monde !")
        self.assertContains(self.client.get("/mur/"), "3/4")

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
        self.assertContains(r_page, 'id="aa-voisins-live"')
        self.assertContains(r_page, 'class="aa-voute-details"')

    @patch.dict(os.environ, {"ALMA_ONBOARDING_LLM": "0"})
    def test_mini_reflets_orientation_parvis_micro_et_affinites_niveau1_loi25(self):
        # 1. Membres publics actifs pour les affinités
        steve = User.objects.create_user("steve", "steve@example.org", "pass1234", first_name="Steve")
        UserProfile.objects.create(
            user=steve,
            role=UserProfile.MEMBER,
            nom_artiste="Steve",
            village="Sainte-Émélie-de-l'Énergie",
            passions="Menuiserie, autonomie énergétique, forêt",
            bio_courte="Bâtisseur et menuisier passionné.",
        )

        ginette = User.objects.create_user("ginette", "ginette@example.org", "pass1234", first_name="Ginette")
        UserProfile.objects.create(
            user=ginette,
            role=UserProfile.MEMBER,
            nom_artiste="Ginette",
            village="Rawdon",
            passions="Permaculture, potager, entraide",
            bio_courte="Jardinière communautaire.",
        )
        ReponseQDJ.objects.create(
            user=ginette,
            question_id="q-ginette",
            question_texte="Qu'est-ce qui t'anime au village ?",
            corps="Partager nos semences et faire grandir la permaculture locale.",
            publie=True,
            consent_profil=True,
        )

        # 2. Comptes qui ne doivent JAMAIS être recommandés (Loi 25 / inactif / C1 non activé / non consenti)
        secret = User.objects.create_user("secret", "secret@example.org", "pass1234", first_name="Secret")
        UserProfile.objects.create(
            user=secret,
            role=UserProfile.MEMBER,
            nom_artiste="Secret",
            saboteur="menuiserie permaculture confidentiel",
        )
        ReponseQDJ.objects.create(
            user=secret,
            question_id="q-secret",
            question_texte="Question privée",
            corps="Menuiserie secrète non consentie.",
            publie=True,
            consent_profil=False,
        )

        inactif = User.objects.create_user("inactif", "inactif@example.org", "pass1234", first_name="Inactif", is_active=False)
        UserProfile.objects.create(user=inactif, passions="Menuiserie, permaculture")

        en_attente = User.objects.create_user("en_attente", "att@example.org", "pass1234", first_name="Attente")
        UserProfile.objects.create(user=en_attente, passions="Menuiserie, permaculture", bio_courte="En attente")
        JetonActivationProfil.objects.create(
            user=en_attente,
            jeton_hash="hash-test-c1-inactif",
            expire_le=timezone.now() + timedelta(days=7),
        )

        # 3. Un compte gratuit niveau 1 (collaborateur) complète sa fiche avec Alma
        self.client.post(
            "/inscription/",
            {"prenom": "Julie", "village": "", "courriel": "julie@example.org", "password": ""},
        )
        etapes = [
            {"etape": "photo", "passer": True},
            {"etape": "village", "valeur": "Rawdon", "consent_carte": True},
            {"etape": "bio", "valeur": "J'adore travailler le bois et le jardinage.", "casquettes": ["Artisan"]},
            {"etape": "passions", "valeur": "Menuiserie, permaculture"},
            {"etape": "projets", "valeur": "Un atelier de menuiserie partagé"},
            {"etape": "experience", "valeur": "10 ans en ébénisterie", "peut_enseigner": "Affûtage de ciseaux"},
            {"etape": "reseau", "valeur": "Des voisins pour échanger outils et semences"},
        ]
        echos = {}
        dernier = None
        for payload in etapes:
            r = self.client.post(
                "/api/alma/accueil-guide/",
                data=json.dumps(payload),
                content_type="application/json",
            )
            self.assertEqual(r.status_code, 200)
            dernier = r.json()
            echos[payload["etape"]] = dernier["echo"]

        # Mini-reflets personnalisés : Alma reprend des éléments concrets de chaque réponse
        self.assertIn("Rawdon", echos["village"])
        self.assertIn("bois", echos["bio"].lower())
        self.assertIn("Menuiserie", echos["passions"])
        self.assertIn("atelier de menuiserie", echos["projets"].lower())
        self.assertIn("Affûtage", echos["experience"])
        self.assertIn("outils", echos["reseau"].lower())

        # Fin de fiche : orientation Parvis + Micro Ouvert + affinités publiques niveau 1
        self.assertTrue(dernier["termine"])
        cloture = dernier["message_cloture"]
        self.assertIn("Parvis", cloture)
        self.assertIn("Micro Ouvert", cloture)

        affs = dernier["affinites"]
        self.assertGreaterEqual(len(affs), 1)
        self.assertLessEqual(len(affs), 2)
        usernames_aff = {a["username"] for a in affs}
        self.assertIn("steve", usernames_aff)
        self.assertIn("ginette", usernames_aff)
        # Jamais de fuite Loi 25 / comptes non publics
        self.assertNotIn("secret", usernames_aff)
        self.assertNotIn("inactif", usernames_aff)
        self.assertNotIn("en_attente", usernames_aff)
        for a in affs:
            self.assertNotIn("@", json.dumps(a))
            self.assertNotIn("confidentiel", json.dumps(a).lower())
            if a["username"] == "ginette":
                self.assertEqual(a["type"], "micro_ouvert")
                self.assertEqual(a["url"], "/p/ginette/#micro-ouvert")
            if a["username"] == "steve":
                self.assertEqual(a["url"], "/p/steve/")
                self.assertIn("Menuiserie", a["phrase"])
