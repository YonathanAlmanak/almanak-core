"""Tests complets du Mur interne des pionniers parrainés (V1 Mon Almanak)."""

import io
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from profiles.models import ReponseQDJ, UserProfile, Vouch
from territories.models import CommentaireMur, PublicationMur


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (60, 40), color=(46, 74, 51)).save(buf, format="PNG")
    return buf.getvalue()


class MurPionniersTests(TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)

        self.superadmin = User.objects.create_user("boss", "boss@example.org", "pass1234", is_superuser=True)
        UserProfile.objects.create(user=self.superadmin, role=UserProfile.SUPERADMIN, nom_artiste="Yonathan", village="Sainte-Émélie")

        self.pionnier = User.objects.create_user("marie", "marie@example.org", "pass1234", first_name="Marie")
        UserProfile.objects.create(user=self.pionnier, role=UserProfile.MEMBER, parrain=self.superadmin, village="Val-David")

        self.pionnier2 = User.objects.create_user("luc", "luc@example.org", "pass1234", first_name="Luc")
        UserProfile.objects.create(user=self.pionnier2, role=UserProfile.MEMBER, village="Sutton")
        Vouch.objects.create(source=self.superadmin, cible=self.pionnier2)

        # Membre inscrit sans parrain ni vouch
        self.nouveau_sans_vouch = User.objects.create_user("inconnu", "inc@example.org", "pass1234", first_name="Inconnu")
        UserProfile.objects.create(user=self.nouveau_sans_vouch, role=UserProfile.MEMBER)

        # Collaborateur non promu pionnier
        self.collab = User.objects.create_user("invite", "inv@example.org", "pass1234", first_name="Invité")
        UserProfile.objects.create(user=self.collab, role=UserProfile.COLLABORATEUR, parrain=self.superadmin)

    def test_acces_strictement_reserve_aux_pionniers_parraines(self):
        # Anonyme -> redirection connexion
        r_anon = self.client.get("/mur/")
        self.assertEqual(r_anon.status_code, 302)
        self.assertIn("/connexion/", r_anon["Location"])

        # Crée une publication interne secrète
        PublicationMur.objects.create(auteur=self.pionnier, texte="Discussion confidentielle entre pionniers")

        # Nouveau membre sans parrain/vouch : voit l'écran parrainage, JAMAIS le contenu interne
        self.client.force_login(self.nouveau_sans_vouch)
        r_nov = self.client.get("/mur/")
        self.assertEqual(r_nov.status_code, 200)
        self.assertContains(r_nov, "réservé aux pionniers parrainés")
        self.assertNotContains(r_nov, "Discussion confidentielle entre pionniers")
        self.assertEqual(self.client.post("/mur/publier/", {"texte": "Hack"}).status_code, 403)

        # Collaborateur : bloqué du Mur (redirigé par le middleware collaborateur ou écran parrainage)
        self.client.force_login(self.collab)
        r_col = self.client.get("/mur/")
        self.assertIn(r_col.status_code, (200, 302))
        self.assertNotContains(r_col, "Discussion confidentielle entre pionniers", status_code=r_col.status_code)
        self.assertIn(self.client.post("/mur/publier/", {"texte": "Hack"}).status_code, (302, 403))

        # Pionnier parrainé (par Vouch) : voit le Mur et ses publications
        self.client.force_login(self.pionnier2)
        r_ok = self.client.get("/mur/")
        self.assertEqual(r_ok.status_code, 200)
        self.assertContains(r_ok, "Discussion confidentielle entre pionniers")

    def test_publication_photo_privee_puis_visibilite_page_publique_et_suppression(self):
        with override_settings(MUR_MEDIA_ROOT=self.tmpdir.name):
            self.client.force_login(self.pionnier)
            img = SimpleUploadedFile("village.png", _png_bytes(), content_type="image/png")
            r = self.client.post(
                "/mur/publier/",
                {"type": "texte", "titre": "Matin au village", "texte": "Belle neige fraîche.", "photo": img},
                follow=False,
            )
            self.assertEqual(r.status_code, 302)
            pub = PublicationMur.objects.get(auteur=self.pionnier)
            self.assertFalse(pub.visible_page_publique)
            self.assertTrue(pub.image_relatif)
            chemin_photo = Path(self.tmpdir.name) / pub.image_relatif
            self.assertTrue(chemin_photo.is_file())

            # Photo interne : 401 anonyme, 403 non-parrainé, 200 pionnier parrainé
            self.client.logout()
            self.assertEqual(self.client.get(f"/mur/media/{pub.pk}/").status_code, 401)
            self.assertNotContains(self.client.get(f"/p/{self.pionnier.username}/"), "Matin au village")

            self.client.force_login(self.nouveau_sans_vouch)
            self.assertEqual(self.client.get(f"/mur/media/{pub.pk}/").status_code, 403)

            self.client.force_login(self.pionnier2)
            self.assertEqual(self.client.get(f"/mur/media/{pub.pk}/").status_code, 200)

            # L'auteur bascule en « visible sur ma page publique »
            self.client.force_login(self.pionnier)
            self.client.post(f"/mur/{pub.pk}/action/", {"action": "bascule_public"})
            pub.refresh_from_db()
            self.assertTrue(pub.visible_page_publique)

            # Maintenant visible par un visiteur anonyme sur /p/marie/ ET photo servie en 200
            self.client.logout()
            r_pub = self.client.get(f"/p/{self.pionnier.username}/")
            self.assertEqual(r_pub.status_code, 200)
            self.assertContains(r_pub, "Matin au village")
            self.assertEqual(self.client.get(f"/mur/media/{pub.pk}/").status_code, 200)

            # Suppression par l'auteur nettoie aussi le fichier privé
            self.client.force_login(self.pionnier)
            self.client.post(f"/mur/{pub.pk}/action/", {"action": "supprimer"})
            self.assertFalse(PublicationMur.objects.filter(pk=pub.pk).exists())
            self.assertFalse(chemin_photo.exists())

    @patch("territories.mur_views.verifier_url_publique", side_effect=lambda u: u)
    @patch("territories.mur_views.lire_url_publique", return_value=b"<html><head><title>Entrevue Villages</title></head></html>")
    def test_republication_youtube_ssrf_et_pont_editorial_vers_api_catalogue(self, _mock_lire, _mock_ssrf):
        self.client.force_login(self.pionnier)
        r = self.client.post(
            "/mur/publier/",
            {
                "type": "republication",
                "lien": "https://www.youtube.com/watch?v=RDIUggZ6hSY",
                "texte": "À écouter absolument !",
                "theme": "villages",
                "propose_neovillage": "1",
            },
        )
        self.assertEqual(r.status_code, 302)
        pub = PublicationMur.objects.get(auteur=self.pionnier)
        self.assertEqual(pub.youtube_id, "RDIUggZ6hSY")
        self.assertEqual(pub.titre_lien, "Entrevue Villages")
        self.assertEqual(pub.statut_editorial, PublicationMur.EN_ATTENTE)

        # Tant que non approuvé par la rédaction, absent de /api/catalogue/
        self.assertEqual(self.client.get("/api/catalogue/").json()["nb"], 0)

        # Superadmin le voit dans /super-admin/sources/ et l'approuve en 1 clic
        self.client.force_login(self.superadmin)
        self.assertContains(self.client.get("/super-admin/sources/"), "Entrevue Villages")
        self.client.post(f"/super-admin/sources/mur/{pub.pk}/action/", {"action": "publier_site"})
        cat = self.client.get("/api/catalogue/").json()
        self.assertEqual(cat["nb"], 1)
        self.assertEqual(cat["contenus"][0]["youtube"], "RDIUggZ6hSY")
        self.assertEqual(cat["contenus"][0]["signature"], "Marie @ Val-David")

        # Droit de retrait Loi 25 : Marie retire sa proposition -> disparaît instantanément de /api/catalogue/
        self.client.force_login(self.pionnier)
        self.client.post(f"/mur/{pub.pk}/action/", {"action": "bascule_site"})
        self.assertEqual(self.client.get("/api/catalogue/").json()["nb"], 0)

    def test_republication_bloque_ssrf_local(self):
        self.client.force_login(self.pionnier)
        self.client.post(
            "/mur/publier/",
            {"type": "republication", "lien": "http://127.0.0.1:8000/admin/", "texte": "Test"},
        )
        self.assertEqual(PublicationMur.objects.count(), 0)

    def test_resonance_sobre_commentaires_et_micro_ouvert(self):
        rep = ReponseQDJ.objects.create(
            user=self.pionnier, question_id="q-reve", question_texte="Ton rêve pour le village ?",
            corps="Un four à pain collectif.", publie=True,
        )
        pub = PublicationMur.objects.create(
            auteur=self.pionnier, type=PublicationMur.MICRO_OUVERT, reponse_qdj=rep, texte="Ma capsule du jour !"
        )

        # Résonance AJAX par Marie puis par Luc
        self.client.force_login(self.pionnier)
        r1 = self.client.post(f"/mur/{pub.pk}/reagir/", HTTP_ACCEPT="application/json")
        self.assertEqual(r1.status_code, 200)
        self.assertTrue(r1.json()["actif"])
        self.assertIn("toi", r1.json()["texte"])

        self.client.force_login(self.pionnier2)
        r2 = self.client.post(f"/mur/{pub.pk}/reagir/", HTTP_ACCEPT="application/json")
        self.assertEqual(r2.json()["texte"], "Résonne avec toi et Marie")

        # Commentaire court par Luc
        self.client.post(f"/mur/{pub.pk}/commenter/", {"texte": "Super idée le four à pain !"})
        c = CommentaireMur.objects.get(publication=pub)
        self.assertEqual(c.auteur, self.pionnier2)
        self.assertContains(self.client.get("/mur/"), "Super idée le four à pain !")

        # Marie ne peut pas retirer le commentaire de Luc (403), Luc oui (soft-delete, phase 2)
        self.client.force_login(self.pionnier)
        self.assertEqual(self.client.post(f"/mur/commentaire/{c.pk}/supprimer/").status_code, 403)
        self.client.force_login(self.pionnier2)
        self.client.post(f"/mur/commentaire/{c.pk}/supprimer/")
        c.refresh_from_db()
        self.assertTrue(c.retire)
        self.assertEqual(c.texte, "")

        # Non-régression /atelier/
        self.assertEqual(self.client.get("/atelier/").status_code, 200)

    def test_capsules_micro_ouvert_relayables_depuis_le_compositeur(self):
        # Retours bêta n° 5–6 (21/12/26) : le carrousel façon TikTok est retiré du Mur ;
        # une capsule se relaie depuis le compositeur, et le filtre « Micro Ouvert » reste.
        ReponseQDJ.objects.create(
            user=self.pionnier,
            question_id="q-swipe",
            question_texte="Ce qui te donne de l'élan cette semaine ?",
            corps="Construire le Néovillage ensemble.",
            publie=True,
        )
        self.client.force_login(self.pionnier)
        r = self.client.get("/mur/")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'id="mur-reels-track"')
        self.assertContains(r, 'name="reponse_qdj_id"')
        self.assertContains(r, "Ce qui te donne de l&#x27;élan cette semaine ?")
        self.assertContains(r, "/mur/?filtre=micro_ouvert")

        # Les capsules d'un autre membre ne sont jamais proposées au relais
        self.client.force_login(self.pionnier2)
        self.assertNotContains(self.client.get("/mur/"), "Ce qui te donne de l&#x27;élan cette semaine ?")

    def test_parvis_affiche_membres_et_pont_talk_selon_role(self):
        from profiles.models import Salon
        Salon.objects.get_or_create(slug="parvis", defaults={"nom": "Le Parvis", "acces": Salon.TOUS})

        # Un pionnier voit les autres membres, le lien message privé ET le pont Salon Talk
        self.client.force_login(self.pionnier)
        r_p = self.client.get("/parvis/")
        self.assertEqual(r_p.status_code, 200)
        self.assertContains(r_p, "Au village")
        self.assertContains(r_p, "Yonathan")
        self.assertContains(r_p, f'/messages/{self.pionnier2.username}/')
        self.assertContains(r_p, "atelier.neovillage.org/call/")

        # Un collaborateur voit les membres du Parvis, mais JAMAIS le lien du Salon Talk pionniers
        self.client.force_login(self.collab)
        r_c = self.client.get("/parvis/")
        self.assertEqual(r_c.status_code, 200)
        self.assertContains(r_c, "Au village")
        self.assertNotContains(r_c, "atelier.neovillage.org/call/")

    def test_mur_personnel_compte_gratuit_publie_commente_resonne_sans_fuite_sur_mur_pionniers(self):
        with override_settings(MUR_MEDIA_ROOT=self.tmpdir.name, MICRO_OUVERT_UI_SIMPLIFIEE=True):
            # 1. Le collaborateur (compte gratuit niveau 1) voit son compositeur sur /p/invite/
            self.client.force_login(self.collab)
            r_page = self.client.get(f"/p/{self.collab.username}/")
            self.assertEqual(r_page.status_code, 200)
            self.assertContains(r_page, f'action="/p/{self.collab.username}/publier/"')
            self.assertContains(r_page, "Moi seulement (privé)")

            # 2. Il publie un statut public avec photo sur son mur personnel
            img = SimpleUploadedFile("jardin.png", _png_bytes(), content_type="image/png")
            r_pub = self.client.post(
                f"/p/{self.collab.username}/publier/",
                {
                    "titre": "Mes semis du printemps",
                    "texte": "Premiers plants de tomates sous la fenêtre !",
                    "visibilite": "public",
                    "photo": img,
                },
            )
            self.assertEqual(r_pub.status_code, 302)
            pub_pub = PublicationMur.objects.get(auteur=self.collab, titre="Mes semis du printemps")
            self.assertTrue(pub_pub.visible_page_publique)
            # La photo est servie au collaborateur lui-même ET à un visiteur anonyme
            self.assertEqual(self.client.get(f"/mur/media/{pub_pub.pk}/").status_code, 200)

            # 3. Il publie aussi une note privée (moi seulement) avec photo
            img_priv = SimpleUploadedFile("note.png", _png_bytes(), content_type="image/png")
            self.client.post(
                f"/p/{self.collab.username}/publier/",
                {
                    "texte": "Journal personnel privé uniquement pour moi",
                    "visibilite": "prive",
                    "photo": img_priv,
                },
            )
            pub_priv = PublicationMur.objects.get(auteur=self.collab, visible_page_publique=False)
            # Propriétaire voit sa publication privée ET sa photo
            self.assertContains(self.client.get(f"/p/{self.collab.username}/"), "Journal personnel privé")
            self.assertEqual(self.client.get(f"/mur/media/{pub_priv.pk}/").status_code, 200)

            # 4. Visiteur anonyme voit le post public, JAMAIS le privé ni le compositeur
            self.client.logout()
            r_anon = self.client.get(f"/p/{self.collab.username}/")
            self.assertContains(r_anon, "Premiers plants de tomates")
            self.assertNotContains(r_anon, "Journal personnel privé")
            self.assertNotContains(r_anon, f'action="/p/{self.collab.username}/publier/"')
            self.assertEqual(self.client.get(f"/mur/media/{pub_pub.pk}/").status_code, 200)
            self.assertEqual(self.client.get(f"/mur/media/{pub_priv.pk}/").status_code, 401)

            # 5. CRITIQUE : les posts d'un collaborateur ne fuient JAMAIS sur le Mur interne des pionniers (/mur/)
            #    et même un pionnier parrainé ne peut PAS lire la photo privée du collaborateur (403)
            self.client.force_login(self.pionnier)
            r_mur = self.client.get("/mur/")
            self.assertEqual(r_mur.status_code, 200)
            self.assertNotContains(r_mur, "Premiers plants de tomates")
            self.assertNotContains(r_mur, "Journal personnel privé")
            self.assertEqual(self.client.get(f"/mur/media/{pub_priv.pk}/").status_code, 403)

            # 6. Marie ne peut pas publier sur le mur de `invite` (403) ni commenter son post privé (403)
            self.assertEqual(
                self.client.post(f"/p/{self.collab.username}/publier/", {"texte": "Intrusion"}).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(f"/p/{self.collab.username}/pub/{pub_priv.pk}/commenter/", {"texte": "Coucou"}).status_code,
                403,
            )

            # 7. Marie peut résonner et commenter le post PUBLIC de `invite`
            r_res = self.client.post(
                f"/p/{self.collab.username}/pub/{pub_pub.pk}/reagir/",
                HTTP_ACCEPT="application/json",
            )
            self.assertEqual(r_res.status_code, 200)
            self.assertTrue(r_res.json()["actif"])
            self.client.post(
                f"/p/{self.collab.username}/pub/{pub_pub.pk}/commenter/",
                {"texte": "Magnifiques semis !"},
            )
            comm = CommentaireMur.objects.get(publication=pub_pub)
            self.assertContains(self.client.get(f"/p/{self.collab.username}/"), "Magnifiques semis !")

            # 8. Décision du 22 déc. : le propriétaire du mur NE PEUT PAS retirer le commentaire d'un autre (403).
            #    Seul l'auteur du commentaire (Marie) peut le retirer — et sur un mur gratuit aussi,
            #    il reste dans le fil comme « Commentaire retiré par Marie, le … » (soft-delete, jamais c.delete()).
            from territories import mur_voute
            self.client.force_login(self.collab)
            self.assertEqual(
                self.client.post(f"/p/{self.collab.username}/commentaire/{comm.pk}/supprimer/").status_code,
                403,
            )
            comm.refresh_from_db()
            self.assertFalse(comm.retire)
            self.assertEqual(comm.texte, "Magnifiques semis !")

            self.client.force_login(self.pionnier)
            r_ret = self.client.post(f"/p/{self.collab.username}/commentaire/{comm.pk}/supprimer/")
            self.assertEqual(r_ret.status_code, 302)
            comm.refresh_from_db()
            self.assertTrue(comm.retire)
            self.assertEqual(comm.texte, "")
            self.assertIsNotNone(comm.retire_le)
            r_apres = self.client.get(f"/p/{self.collab.username}/")
            self.assertContains(r_apres, f"Commentaire retiré par Marie, le {mur_voute.date_courte(comm.retire_le)}")
            self.assertNotContains(r_apres, "Magnifiques semis !")

            # Le propriétaire peut toujours supprimer sa propre publication (+ nettoyage fichier photo)
            self.client.force_login(self.collab)
            chemin_photo = Path(self.tmpdir.name) / pub_pub.image_relatif
            self.assertTrue(chemin_photo.is_file())
            self.client.post(f"/p/{self.collab.username}/pub/{pub_pub.pk}/action/", {"action": "supprimer"})
            self.assertFalse(PublicationMur.objects.filter(pk=pub_pub.pk).exists())
            self.assertFalse(chemin_photo.exists())

            # 9. Blocage SSRF sur le mur personnel
            self.client.post(
                f"/p/{self.collab.username}/publier/",
                {"lien": "http://127.0.0.1:8000/admin/", "texte": ""},
            )
            self.assertFalse(PublicationMur.objects.filter(auteur=self.collab, lien__contains="127.0.0.1").exists())

    def test_mur_personnel_affiche_aussi_en_mode_classique_et_revoquer_sessions(self):
        from profiles.super_admin import revoquer_sessions_utilisateur

        with override_settings(MICRO_OUVERT_UI_SIMPLIFIEE=False):
            self.client.force_login(self.pionnier)
            r = self.client.get(f"/p/{self.pionnier.username}/")
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, f'action="/p/{self.pionnier.username}/publier/"')
            self.assertContains(r, "Pionniers seulement")

        # Vérifie le durcissement de revoquer_sessions_utilisateur (suppression hors curseur)
        c1 = self.client
        c1.force_login(self.collab)
        nb = revoquer_sessions_utilisateur(self.collab)
        self.assertGreaterEqual(nb, 1)
        self.assertEqual(revoquer_sessions_utilisateur(self.collab), 0)
