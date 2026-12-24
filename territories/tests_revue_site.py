"""Tests de l'API, des médias privés et de la Boîte de réception Bêta (/revue-site/)."""

import io
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from PIL import Image

from profiles.models import UserProfile
from territories.models import CommentaireSite

User = get_user_model()


def _png_valide() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), color=(176, 100, 63)).save(buf, format="PNG")
    return buf.getvalue()


class RevueSiteTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.override = override_settings(REVUE_SITE_MEDIA_ROOT=self.tmp.name)
        self.override.enable()
        self.addCleanup(self.override.disable)

        self.admin = User.objects.create_superuser("yonathan_admin", "y@example.com", "pw12345678", first_name="Yonathan")
        UserProfile.objects.get_or_create(user=self.admin, defaults={"role": UserProfile.SUPERADMIN})
        self.membre = User.objects.create_user("luc_beta", "luc@example.com", "pw12345678", first_name="Luc")
        UserProfile.objects.get_or_create(user=self.membre, defaults={"role": UserProfile.MEMBER})
        self.autre = User.objects.create_user("marie_beta", "marie@example.com", "pw12345678", first_name="Marie")
        UserProfile.objects.get_or_create(user=self.autre, defaults={"role": UserProfile.MEMBER})

    def test_acces_anonyme_refuse_et_fermeture_beta(self):
        self.assertEqual(self.client.get("/api/revue-site/commentaires/").status_code, 401)
        self.assertEqual(self.client.get("/revue-site/").status_code, 302)

        self.client.force_login(self.membre)
        # En phase bêta ouverte, un membre peut consulter ses propres retours mais pas la Boîte éditeur
        self.assertEqual(self.client.get("/api/revue-site/commentaires/").status_code, 200)
        self.assertEqual(self.client.get("/revue-site/").status_code, 403)

        # Quand ALMANAK_REVUE_BETA_OUVERTE=0, un membre simple est bloqué (403)
        with patch.dict(os.environ, {"ALMANAK_REVUE_BETA_OUVERTE": "0"}):
            self.assertEqual(self.client.get("/api/revue-site/commentaires/").status_code, 403)

    def test_securite_cors_et_entete_ecriture(self):
        self.client.force_login(self.admin)
        r_no_hdr = self.client.post(
            "/api/revue-site/commentaires/",
            data=json.dumps({"chemin": "/accueil/", "texte": "Tester le bouton"}),
            content_type="application/json",
            HTTP_ORIGIN="https://neovillage.org",
        )
        self.assertEqual(r_no_hdr.status_code, 403)

        r_evil = self.client.post(
            "/api/revue-site/commentaires/",
            data=json.dumps({"chemin": "/accueil/", "texte": "Evil"}),
            content_type="application/json",
            HTTP_ORIGIN="https://evil.example",
            HTTP_X_REQUESTED_WITH="AlmanakRevue",
        )
        self.assertEqual(r_evil.status_code, 403)
        self.assertNotIn("Access-Control-Allow-Origin", r_evil)

    def test_retour_beta_vocal_capture_isolation_et_range(self):
        # Luc (bêta-testeur membre) poste un vocal + une capture sans texte obligatoire
        self.client.force_login(self.membre)
        audio = SimpleUploadedFile("retour.webm", b"OggS-fake-webm-audio-bytes-0123456789", content_type="audio/webm")
        capture = SimpleUploadedFile("bug.png", _png_valide(), content_type="image/png")

        r = self.client.post(
            "/api/revue-site/commentaires/",
            data={
                "domaine": "neovillage.org",
                "chemin": "/accueil/",
                "selecteur": "#visages",
                "viewport": "mobile 390x844",
                "categorie": "bug",
                "texte": "",
                "audio_duree_s": "14",
                "audio": audio,
                "capture": capture,
            },
            HTTP_ORIGIN="https://neovillage.org",
            HTTP_X_REQUESTED_WITH="AlmanakRevue",
        )
        self.assertEqual(r.status_code, 201)
        c = r.json()["commentaire"]
        cid = c["id"]
        self.assertTrue(c["audio_url"].endswith(f"/api/revue-site/media/{cid}/audio/"))
        self.assertTrue(c["capture_url"].endswith(f"/api/revue-site/media/{cid}/capture/"))
        self.assertEqual(c["audio_duree_label"], "00:14")

        # Luc peut lire son propre vocal (y compris Range 206 pour Safari) et sa capture
        r_aud = self.client.get(f"/api/revue-site/media/{cid}/audio/", HTTP_RANGE="bytes=0-9")
        self.assertEqual(r_aud.status_code, 206)
        self.assertEqual(r_aud["Accept-Ranges"], "bytes")
        self.assertEqual(len(b"".join(r_aud.streaming_content)), 10)

        r_cap = self.client.get(f"/api/revue-site/media/{cid}/capture/")
        self.assertEqual(r_cap.status_code, 200)
        self.assertEqual(r_cap["X-Content-Type-Options"], "nosniff")
        r_cap.close()

        # Luc ne peut pas changer le statut (réservé aux éditeurs)
        r_stat = self.client.patch(
            f"/api/revue-site/commentaires/{cid}/",
            data=json.dumps({"statut": "resolu"}),
            content_type="application/json",
            HTTP_X_REQUESTED_WITH="AlmanakRevue",
        )
        self.assertEqual(r_stat.status_code, 403)

        # Marie (autre bêta-testeuse) ne voit PAS le retour de Luc et n'a pas accès à ses médias
        self.client.force_login(self.autre)
        r_marie = self.client.get("/api/revue-site/commentaires/")
        self.assertEqual(len(r_marie.json()["commentaires"]), 0)
        self.assertEqual(self.client.get(f"/api/revue-site/media/{cid}/audio/").status_code, 403)
        self.assertEqual(
            self.client.delete(f"/api/revue-site/commentaires/{cid}/", HTTP_X_REQUESTED_WITH="AlmanakRevue").status_code,
            403,
        )

        # Yonathan (superadmin) voit tout dans la Boîte /revue-site/ et peut transcrire via CLI
        self.client.force_login(self.admin)
        r_inbox = self.client.get("/revue-site/")
        self.assertEqual(r_inbox.status_code, 200)
        self.assertContains(r_inbox, "Boîte de réception")
        self.assertContains(r_inbox, f"/api/revue-site/media/{cid}/audio/")

        out_tr = io.StringIO()
        call_command("revue_site_cli", "transcrire", str(cid), "--texte", "Le bouton mobile est un peu serré.", stdout=out_tr)
        self.assertTrue(json.loads(out_tr.getvalue())["ok"])

        out_exp = io.StringIO()
        call_command("revue_site_cli", "exporter", "--statut", "ouvert", "--format", "json", stdout=out_exp)
        exported = json.loads(out_exp.getvalue())
        self.assertEqual(exported["commentaires"][0]["transcription"], "Le bouton mobile est un peu serré.")

        # Suppression nettoie aussi les fichiers privés sur disque
        obj = CommentaireSite.objects.get(pk=cid)
        p_aud = Path(self.tmp.name) / obj.audio_relatif
        p_cap = Path(self.tmp.name) / obj.capture_relatif
        self.assertTrue(p_aud.is_file())
        self.assertTrue(p_cap.is_file())

        r_del = self.client.delete(f"/api/revue-site/commentaires/{cid}/", HTTP_X_REQUESTED_WITH="AlmanakRevue")
        self.assertEqual(r_del.status_code, 200)
        self.assertFalse(p_aud.exists())
        self.assertFalse(p_cap.exists())

    def test_rejet_capture_corrompue_et_export_markdown(self):
        self.client.force_login(self.admin)
        mauvaise_img = SimpleUploadedFile("fake.png", b"not-an-image", content_type="image/png")
        r_bad = self.client.post(
            "/api/revue-site/commentaires/",
            data={"domaine": "neovillage.org", "chemin": "/carte/", "capture": mauvaise_img},
            HTTP_X_REQUESTED_WITH="AlmanakRevue",
        )
        self.assertEqual(r_bad.status_code, 400)

        r_ok = self.client.post(
            "/api/revue-site/commentaires/",
            data=json.dumps({
                "domaine": "neovillage.org",
                "chemin": "/accueil/",
                "selecteur": "#visages > h2",
                "extrait": "Micro Ouvert Intervillage",
                "categorie": "design",
                "texte": "Agrandir un peu le sous-titre.",
            }),
            content_type="application/json",
            HTTP_ORIGIN="https://neovillage.org",
            HTTP_X_REQUESTED_WITH="AlmanakRevue",
        )
        self.assertEqual(r_ok.status_code, 201)
        r_md = self.client.get("/api/revue-site/commentaires/?format=md")
        self.assertIn("#siteneovillage", r_md.content.decode("utf-8"))
        self.assertIn("Agrandir un peu le sous-titre.", r_md.content.decode("utf-8"))

    def test_racines_medias_acceptent_sous_dossier_inscriptible_sous_parent_root(self):
        """En prod OVH, /opt/almanak/data appartient à root:root (non inscriptible par almanak),
        mais revue_site/ et mur/ appartiennent à almanak:almanak."""
        import os
        from unittest.mock import patch
        from territories.mur_views import racine_medias_mur
        from territories.revue_site import racine_medias_revue

        def _fake_access(path, mode):
            s = str(path)
            if s in ("/opt/almanak/data/revue_site", "/opt/almanak/data/mur"):
                return True
            if s == "/opt/almanak/data":
                return False
            return False

        def _fake_exists(self_path):
            return str(self_path) in ("/opt/almanak/data", "/opt/almanak/data/revue_site", "/opt/almanak/data/mur")

        with override_settings(REVUE_SITE_MEDIA_ROOT=None, MUR_MEDIA_ROOT=None), \
             patch.dict(os.environ, {}, clear=False), \
             patch("pathlib.Path.exists", _fake_exists), \
             patch("pathlib.Path.mkdir", return_value=None), \
             patch("os.access", side_effect=_fake_access):
            os.environ.pop("REVUE_SITE_MEDIA_ROOT", None)
            os.environ.pop("MUR_MEDIA_ROOT", None)
            self.assertEqual(str(racine_medias_revue()), "/opt/almanak/data/revue_site")
            self.assertEqual(str(racine_medias_mur()), "/opt/almanak/data/mur")
