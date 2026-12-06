"""Tests automatisés du Livrable 3 — Intégration à la carte interactive NeoVillage."""
import tempfile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from .activation_c1 import emettre_jeton_activation
from .consentements import enregistrer_consentement_carte, enregistrer_consentement_publication
from .models import (
    CONSENTEMENT_CARTE_VERSION,
    CONSENTEMENT_PUBLICATION_VERSION,
    ConsentementPublication,
    ReponseQDJ,
    UserProfile,
)

MEDIA_TMP = tempfile.mkdtemp(prefix="almanak_carte_media_")
MICRO_TMP = tempfile.mkdtemp(prefix="almanak_carte_micro_")


def _membre(username, prenom, village):
    u = User.objects.create_user(
        username=username,
        email=f"{username}@village.test",
        password="MotDePasseValide123!",
        first_name=prenom,
    )
    prof, _ = UserProfile.objects.get_or_create(user=u)
    prof.nom_artiste = prenom
    prof.village = village
    prof.save()
    return u


@override_settings(
    MEDIA_ROOT=MEDIA_TMP,
    MICRO_OUVERT_ROOT=MICRO_TMP,
    MICRO_OUVERT_ACCEL_PREFIX="",
    MICRO_OUVERT_UI_SIMPLIFIEE=True,
    GEOCODAGE_ACTIF=False,
)
class CarteNeoVillageIntegrationTest(TestCase):
    def test_aucune_exposition_sans_consentement_explicite_ni_case_precochee(self):
        membre = _membre("camille_sutton", "Camille", "Sutton")
        self.assertFalse(membre.profile.consent_carte)

        # La case sur /profil/ n'est jamais précochée
        self.client.force_login(membre)
        r_prof = self.client.get("/profil/")
        self.assertEqual(r_prof.status_code, 200)
        self.assertContains(r_prof, 'name="consent_carte"')
        self.assertNotContains(r_prof, 'id="id_consent_carte" name="consent_carte" value="1"\n                 checked')

        # Sans consentement explicite, absent de /api/carte/, /api/portraits/ et /carte/
        self.client.logout()
        self.assertEqual(self.client.get("/api/carte/").json()["membres"], [])
        self.assertEqual(self.client.get("/api/portraits/").json()["portraits"], [])
        r_carte = self.client.get("/carte/")
        self.assertEqual(r_carte.status_code, 200)
        self.assertNotContains(r_carte, 'data-carte-membre="camille_sutton"')

    def test_opt_in_village_fiche_publique_videos_autorisees_et_zero_doublon(self):
        membre = _membre("leo_emelie", "Léo", "Sainte-Émélie")
        enregistrer_consentement_publication(membre, accorde=True)
        video_publique = ReponseQDJ.objects.create(
            user=membre,
            question_id="medaille",
            question_texte="Quel voisin mérite une médaille ?",
            citation="Ma voisine Hélène pour son jardin partagé",
            publie=True,
            consent_profil=True,
            video=SimpleUploadedFile("leo_pub.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64, content_type="video/mp4"),
        )
        ReponseQDJ.objects.create(
            user=membre,
            question_id="ici",
            question_texte="Qu'est-ce qui te garde ici ?",
            citation="VIDÉO-SECRÈTE-NON-AUTORISÉE",
            publie=True,
            consent_profil=False,
            video=SimpleUploadedFile("leo_priv.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64, content_type="video/mp4"),
        )

        # Opt-in explicite depuis Mon Almanak (/profil/)
        self.client.force_login(membre)
        r_post = self.client.post("/profil/", {
            "action": "fiche_personnelle",
            "prenom": "Léo",
            "nom_complet": "Léo Tremblay",
            "village": "Sainte-Émélie",
            "courriel": "leo_emelie@village.test",
            "qui_suis_je": "Artisan du bois et jardinier communautaire.",
            "consent_carte": "1",
        })
        self.assertEqual(r_post.status_code, 302)

        membre.profile.refresh_from_db()
        self.assertTrue(membre.profile.consent_carte)
        self.assertAlmostEqual(membre.profile.lat, 46.32, places=2)
        self.assertAlmostEqual(membre.profile.lon, -73.64, places=2)
        self.assertTrue(
            ConsentementPublication.objects.filter(
                user=membre, version=CONSENTEMENT_CARTE_VERSION, accorde=True
            ).exists()
        )

        # Présence cohérente sur /api/carte/, /api/portraits/ et /carte/
        self.client.logout()
        d_carte = self.client.get("/api/carte/").json()
        self.assertEqual(d_carte["nb_membres"], 1)
        pt = d_carte["membres"][0]
        self.assertEqual(pt["id"], "leo_emelie")
        self.assertEqual(pt["identite"], "Léo de Sainte-Émélie")
        self.assertEqual(pt["lien_relatif"], "/p/leo_emelie/")
        self.assertTrue(pt["lien"].endswith("/p/leo_emelie/"))
        self.assertEqual(pt["nb_videos_publiques"], 1)
        self.assertEqual(len(pt["contributions"]), 1)
        self.assertIn("jardin partagé", pt["contributions"][0]["extrait"])
        # Le nom complet privé n'apparaît jamais dans le flux cartographique
        self.assertNotIn("Tremblay", str(d_carte))

        # Clic vers la fiche publique /p/leo_emelie/ : présente la vidéo publique, jamais la privée
        r_pub = self.client.get(pt["lien_relatif"])
        self.assertEqual(r_pub.status_code, 200)
        self.assertContains(r_pub, "Léo de Sainte-Émélie")
        self.assertContains(r_pub, "Artisan du bois et jardinier communautaire.")
        self.assertContains(r_pub, video_publique.video.url)
        self.assertNotContains(r_pub, "VIDÉO-SECRÈTE-NON-AUTORISÉE")
        self.assertNotContains(r_pub, "Tremblay")

        # Modification du profil (changement de village et de bio) : mise à jour sans doublon
        self.client.force_login(membre)
        self.client.post("/profil/", {
            "action": "fiche_personnelle",
            "prenom": "Léo",
            "village": "Neuville",
            "courriel": "leo_emelie@village.test",
            "qui_suis_je": "Maintenant installé à Neuville.",
            "consent_carte": "1",
        })
        d_maj = self.client.get("/api/carte/").json()
        self.assertEqual(d_maj["nb_membres"], 1)
        self.assertEqual(d_maj["membres"][0]["village"], "Neuville")
        self.assertEqual(d_maj["membres"][0]["identite"], "Léo de Neuville")
        self.assertAlmostEqual(d_maj["membres"][0]["lat"], 46.6989, places=3)

    def test_retrait_consentement_depublie_immediatement_carte_et_videos(self):
        membre = _membre("sophie_carte", "Sophie", "Roberval")
        enregistrer_consentement_publication(membre, accorde=True)
        enregistrer_consentement_carte(membre, accorde=True)
        ReponseQDJ.objects.create(
            user=membre,
            question_id="vision",
            question_texte="Ton village idéal ?",
            citation="Un lac vivant et accessible",
            publie=True,
            consent_profil=True,
            video=SimpleUploadedFile("sophie.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64, content_type="video/mp4"),
        )

        self.assertEqual(self.client.get("/api/carte/").json()["nb_membres"], 1)

        # 1) Retrait du consentement de publication vidéo dans /mes-droits/ : vidéos retirées immédiatement
        self.client.force_login(membre)
        self.client.post("/mes-droits/", {"action": "retirer_consentement"})
        pt_apres_retrait_pub = self.client.get("/api/carte/").json()["membres"][0]
        self.assertEqual(pt_apres_retrait_pub["nb_videos_publiques"], 0)
        self.assertEqual(pt_apres_retrait_pub["contributions"], [])

        # 2) Retrait du consentement carte dans /mes-droits/ : fiche retirée immédiatement de la carte
        r_retrait_carte = self.client.post("/mes-droits/", {"action": "retirer_carte"})
        self.assertEqual(r_retrait_carte.status_code, 302)
        r_api = self.client.get("/api/carte/")
        self.assertIn("no-store", r_api["Cache-Control"])
        self.assertEqual(r_api.json()["membres"], [])
        self.assertEqual(self.client.get("/api/portraits/").json()["portraits"], [])
        membre.profile.refresh_from_db()
        self.assertFalse(membre.profile.consent_carte)
        self.assertIsNone(membre.profile.lat)
        self.assertIsNone(membre.profile.lon)

    def test_profils_c1_en_attente_et_comptes_suspendus_jamais_sur_la_carte(self):
        # Profil C1 non encore activé : ne doit jamais apparaître même si un champ était coché par erreur
        attente = User.objects.create_user(username="attente_c1_carte", first_name="Paul")
        attente.set_unusable_password()
        attente.save()
        prof_att, _ = UserProfile.objects.get_or_create(user=attente)
        prof_att.nom_artiste = "Paul"
        prof_att.village = "Saint-Adrien"
        prof_att.consent_carte = True
        prof_att.save()
        emettre_jeton_activation(attente, source_participant_cle="c1-paul-carte")

        # Compte suspendu
        suspendu = _membre("suspendu_carte", "Denis", "Sherbrooke")
        enregistrer_consentement_carte(suspendu, accorde=True)
        suspendu.is_active = False
        suspendu.save(update_fields=["is_active"])

        self.assertEqual(self.client.get("/api/carte/").json()["membres"], [])
        self.assertEqual(self.client.get("/p/attente_c1_carte/").status_code, 404)
        self.assertEqual(self.client.get("/p/suspendu_carte/").status_code, 404)
