"""Tests de l'API de revue et d'annotations en temps réel sur neovillage.org."""

import json

from django.contrib.auth import get_user_model
from django.test import TestCase

from profiles.models import UserProfile
from territories.models import CommentaireSite

User = get_user_model()


class RevueSiteTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("yonathan_admin", "y@example.com", "pw12345678", first_name="Yonathan")
        UserProfile.objects.get_or_create(user=self.admin, defaults={"role": UserProfile.SUPERADMIN})
        self.membre = User.objects.create_user("visiteur_normal", "v@example.com", "pw12345678", first_name="Luc")
        UserProfile.objects.get_or_create(user=self.membre, defaults={"role": UserProfile.MEMBER})

    def test_acces_refuse_anonyme_et_membre_simple(self):
        r_anon = self.client.get("/api/revue-site/commentaires/")
        self.assertEqual(r_anon.status_code, 401)

        self.client.force_login(self.membre)
        r_membre = self.client.get("/api/revue-site/commentaires/")
        self.assertEqual(r_membre.status_code, 403)

    def test_securite_cors_et_entete_ecriture(self):
        self.client.force_login(self.admin)
        # Sans X-Requested-With -> 403
        r_no_hdr = self.client.post(
            "/api/revue-site/commentaires/",
            data=json.dumps({"chemin": "/accueil/", "texte": "Tester le bouton"}),
            content_type="application/json",
            HTTP_ORIGIN="https://neovillage.org",
        )
        self.assertEqual(r_no_hdr.status_code, 403)

        # Origine tierce non autorisée -> 403 et pas d'Access-Control-Allow-Origin
        r_evil = self.client.post(
            "/api/revue-site/commentaires/",
            data=json.dumps({"chemin": "/accueil/", "texte": "Evil"}),
            content_type="application/json",
            HTTP_ORIGIN="https://evil.example",
            HTTP_X_REQUESTED_WITH="AlmanakRevue",
        )
        self.assertEqual(r_evil.status_code, 403)
        self.assertNotIn("Access-Control-Allow-Origin", r_evil)

    def test_cycle_complet_commentaire_et_export_markdown(self):
        self.client.force_login(self.admin)
        # Création cross-origin depuis neovillage.org
        r_create = self.client.post(
            "/api/revue-site/commentaires/",
            data=json.dumps({
                "domaine": "neovillage.org",
                "chemin": "/accueil/?foo=bar#visages",
                "selecteur": "#visages > h2",
                "extrait": "Micro Ouvert Intervillage",
                "viewport": "desktop 1440x900",
                "categorie": "design",
                "texte": "Agrandir un peu le sous-titre et espacer les cartes.",
            }),
            content_type="application/json",
            HTTP_ORIGIN="https://neovillage.org",
            HTTP_X_REQUESTED_WITH="AlmanakRevue",
        )
        self.assertEqual(r_create.status_code, 201)
        self.assertEqual(r_create["Access-Control-Allow-Origin"], "https://neovillage.org")
        self.assertEqual(r_create["Access-Control-Allow-Credentials"], "true")
        cid = r_create.json()["commentaire"]["id"]
        self.assertEqual(r_create.json()["commentaire"]["chemin"], "/accueil/")

        # Liste filtrée par chemin
        r_list = self.client.get(
            "/api/revue-site/commentaires/?domaine=neovillage.org&chemin=/accueil/",
            HTTP_ORIGIN="https://neovillage.org",
        )
        self.assertEqual(r_list.status_code, 200)
        self.assertEqual(len(r_list.json()["commentaires"]), 1)
        self.assertEqual(r_list.json()["nb_ouverts_total"], 1)

        # Export Markdown prêt pour #siteneovillage
        r_md = self.client.get("/api/revue-site/commentaires/?format=md")
        self.assertEqual(r_md.status_code, 200)
        md = r_md.content.decode("utf-8")
        self.assertIn("#siteneovillage", md)
        self.assertIn("`neovillage.org/accueil/`", md)
        self.assertIn("Agrandir un peu le sous-titre", md)

        # Résolution via PATCH
        r_patch = self.client.patch(
            f"/api/revue-site/commentaires/{cid}/",
            data=json.dumps({"statut": "resolu"}),
            content_type="application/json",
            HTTP_ORIGIN="https://neovillage.org",
            HTTP_X_REQUESTED_WITH="AlmanakRevue",
        )
        self.assertEqual(r_patch.status_code, 200)
        self.assertEqual(r_patch.json()["commentaire"]["statut"], "resolu")
        self.assertIsNotNone(r_patch.json()["commentaire"]["resolu_le"])

        # Suppression via DELETE
        r_del = self.client.delete(
            f"/api/revue-site/commentaires/{cid}/",
            HTTP_ORIGIN="https://neovillage.org",
            HTTP_X_REQUESTED_WITH="AlmanakRevue",
        )
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(CommentaireSite.objects.count(), 0)
