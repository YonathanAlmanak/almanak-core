"""Tests sécurité uploads & médias — Phase 2.4 (MED-02 / XSS-02, PROD-02, Nginx)."""
import io
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from PIL import Image
from PIL.TiffImagePlugin import IFDRational

from . import images
from .models import OffreCulturelle, QUESTIONS_QDJ, ReponseQDJ, UserProfile


def _image_valide(fmt="JPEG", nom="photo.jpg", taille=(120, 90), mode="RGB", avec_exif=False):
    buf = io.BytesIO()
    img = Image.new(mode, taille, (40, 120, 70, 128) if mode == "RGBA" else (40, 120, 70))
    kw = {}
    if avec_exif and fmt in ("JPEG", "WEBP"):
        exif = img.getexif()
        exif[0x010F] = "Camera-Test-Privee"
        exif[0x0110] = "Telephone-Prive"
        exif[0x0112] = 6  # Orientation 90° horaire -> (90, 120) après exif_transpose
        gps = exif.get_ifd(0x8825)  # Véritable sous-IFD GPS EXIF
        gps[1] = "N"
        gps[2] = (IFDRational(46, 1), IFDRational(10, 1), IFDRational(30, 1))
        gps[3] = "W"
        gps[4] = (IFDRational(73, 1), IFDRational(40, 1), IFDRational(15, 1))
        kw["exif"] = exif.tobytes()
        if fmt == "JPEG":
            kw["comment"] = b"COMMENTAIRE-SECRET-GPS"
    img.save(buf, format=fmt, **kw)
    mime = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}[fmt]
    return SimpleUploadedFile(nom, buf.getvalue(), content_type=mime)


def _fichiers_dans(dossier):
    return [p for p in Path(dossier).rglob("*") if p.is_file()]


class PreparerImageUnitTest(TestCase):
    def test_accepte_jpeg_png_rgba_et_webp(self):
        cas = (
            ("JPEG", "mon_fichier_jpeg.jpg", "RGB", ".jpg"),
            ("PNG", "mon_fichier_png.png", "RGBA", ".png"),
            ("WEBP", "mon_fichier_webp.webp", "RGBA", ".webp"),
        )
        for fmt, nom, mode, ext_attendue in cas:
            propre, erreur = images.preparer_image(_image_valide(fmt=fmt, nom=nom, mode=mode))
            self.assertEqual(erreur, "", fmt)
            self.assertIsNotNone(propre, fmt)
            self.assertTrue(propre.name.endswith(ext_attendue), f"{fmt} -> {propre.name}")
            self.assertNotIn(nom.split(".")[0], propre.name)
            with Image.open(io.BytesIO(propre.read())) as verif:
                self.assertEqual(verif.format, fmt)

    def test_supprime_metadonnees_exif_gps(self):
        for fmt, nom in (("JPEG", "gps.jpg"), ("WEBP", "gps.webp")):
            source = _image_valide(fmt=fmt, nom=nom, taille=(120, 90), avec_exif=True)
            brut = source.read()
            with Image.open(io.BytesIO(brut)) as avant:
                exif_avant = avant.getexif()
                gps_avant = exif_avant.get_ifd(0x8825)
                self.assertEqual(exif_avant.get(0x010F), "Camera-Test-Privee", fmt)
                self.assertEqual(gps_avant.get(1), "N", fmt)
                self.assertEqual(gps_avant.get(3), "W", fmt)
            source.seek(0)

            propre, erreur = images.preparer_image(source)
            self.assertEqual(erreur, "", fmt)
            sortie = propre.read()
            with Image.open(io.BytesIO(sortie)) as apres:
                self.assertEqual(len(apres.getexif()), 0, fmt)
                self.assertEqual(dict(apres.getexif().get_ifd(0x8825)), {}, fmt)
                self.assertEqual(apres.size, (90, 120), f"exif_transpose attendu pour {fmt}")
                self.assertIsNone(apres.info.get("comment"))
            self.assertNotIn(b"Camera-Test-Privee", sortie)
            self.assertNotIn(b"COMMENTAIRE-SECRET-GPS", sortie)

    def test_rejette_images_tronquees(self):
        img = Image.new("RGB", (200, 200))
        px = img.load()
        for y in range(200):
            for x in range(200):
                px[x, y] = ((x * 3) % 256, (y * 5) % 256, ((x + y) * 7) % 256)

        for fmt, ext in (("JPEG", "jpg"), ("PNG", "png"), ("WEBP", "webp")):
            buf = io.BytesIO()
            img.save(buf, format=fmt)
            raw = buf.getvalue()
            for ratio in (0.5, 0.9):
                tronque = SimpleUploadedFile(
                    f"tronque.{ext}",
                    raw[:int(len(raw) * ratio)],
                    content_type="image/jpeg",
                )
                propre, erreur = images.preparer_image(tronque)
                self.assertIsNone(propre, f"{fmt} tronqué à {int(ratio * 100)} % aurait dû être refusé")
                self.assertTrue(bool(erreur), fmt)

    def test_rejette_html_svg_gif_vide_et_bombe(self):
        mauvais = (
            SimpleUploadedFile("evil.html", b"<html><script>alert(1)</script></html>", content_type="image/jpeg"),
            SimpleUploadedFile("evil.svg", b"<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>", content_type="image/jpeg"),
            SimpleUploadedFile("vide.jpg", b"", content_type="image/jpeg"),
            SimpleUploadedFile("fake.jpg", b"\xff\xd8\xff\xe0corrompu", content_type="image/jpeg"),
        )
        for f in mauvais:
            propre, erreur = images.preparer_image(f)
            self.assertIsNone(propre, f.name)
            self.assertTrue(bool(erreur), f.name)

        # GIF réel déguisé en JPEG : doit être refusé (seuls JPEG/PNG/WebP autorisés)
        gif_buf = io.BytesIO()
        Image.new("RGB", (10, 10), "red").save(gif_buf, format="GIF")
        propre, erreur = images.preparer_image(SimpleUploadedFile("anim.gif", gif_buf.getvalue(), content_type="image/jpeg"))
        self.assertIsNone(propre)
        self.assertIn("JPEG, PNG ou WebP", erreur)

        # Dépassement plafond de pixels
        propre, erreur = images.preparer_image(_image_valide(taille=(200, 200)), max_pixels=1000)
        self.assertIsNone(propre)
        self.assertIn("Dimensions", erreur)

    def test_extension_forcee_meme_si_nom_client_trompeur(self):
        # Vrai JPEG renommé en .html : l'extension finale DOIT être .jpg
        propre, erreur = images.preparer_image(_image_valide(fmt="JPEG", nom="piege.html"))
        self.assertEqual(erreur, "")
        self.assertTrue(propre.name.endswith(".jpg"))
        self.assertNotIn(".html", propre.name)


class EndpointsImagesSecuriteTest(TestCase):
    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        ov = override_settings(MEDIA_ROOT=self.media_dir)
        ov.enable()
        self.addCleanup(ov.disable)

        for cible in (
            "profiles.views._ecrire_alma_contexte",
            "profiles.views._ecrire_qdj_dans_voute",
            "profiles.collaborateurs.copier_en_arriere_plan",
            "config.twenty.synchroniser_pionnier",
        ):
            p = mock.patch(cible)
            p.start()
            self.addCleanup(p.stop)

        self.user = User.objects.create_user("camille", password="motdepasse-123")
        self.profile = UserProfile.objects.create(user=self.user, nom_artiste="Camille")
        self.client.force_login(self.user)

    def test_html_et_svg_deguises_en_jpeg_refuses_sur_les_4_api_et_rien_sur_disque(self):
        endpoints = (
            ("/api/profil/photo/", "photo"),
            ("/api/profil/photo-action/", "photo_action"),
            ("/api/profil/banniere/", "banniere"),
            ("/api/profil/carrousel/photo/", "photo"),
        )
        charges = (
            ("piege.html", b"<!doctype html><script>alert(1)</script>", "image/jpeg"),
            ("piege.svg", b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>', "image/jpeg"),
            ("piege2.svg", b'<svg xmlns="http://www.w3.org/2000/svg"/>', "image/svg+xml"),
        )
        for url, champ in endpoints:
            for nom, contenu, mime in charges:
                r = self.client.post(url, {champ: SimpleUploadedFile(nom, contenu, content_type=mime)})
                self.assertEqual(r.status_code, 400, f"{url} aurait dû refuser {nom}")
        self.assertEqual(_fichiers_dans(self.media_dir), [])

    def test_html_et_svg_deguises_refuses_sur_offre_et_rien_sur_disque(self):
        for nom, contenu in (
            ("evil.html", b"<script>alert(1)</script>"),
            ("evil.svg", b"<svg onload=alert(1)/>"),
        ):
            r = self.client.post("/offre/", {
                "titre": "Atelier test",
                "type": "atelier",
                "image": SimpleUploadedFile(nom, contenu, content_type="image/jpeg"),
            }, follow=True)
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, "Format non accepté")
        self.assertFalse(OffreCulturelle.objects.exists())
        self.assertEqual(_fichiers_dans(self.media_dir), [])

    def test_upload_invalide_ne_supprime_pas_une_photo_existante(self):
        # 3 endpoints UserProfile
        cas_profil = (
            ("/api/profil/photo/", "photo", "photo"),
            ("/api/profil/photo-action/", "photo_action", "photo_action"),
            ("/api/profil/banniere/", "banniere", "photo_banniere"),
        )
        for url, champ_post, champ_modele in cas_profil:
            r1 = self.client.post(url, {champ_post: _image_valide(fmt="PNG", nom="ok.png")})
            self.assertEqual(r1.status_code, 200, url)
            self.profile.refresh_from_db()
            nom_initial = getattr(self.profile, champ_modele).name
            avant_disque = set(_fichiers_dans(self.media_dir))

            r2 = self.client.post(url, {
                champ_post: SimpleUploadedFile("bad.html", b"<script>x</script>", content_type="image/jpeg"),
            })
            self.assertEqual(r2.status_code, 400, url)
            self.profile.refresh_from_db()
            self.assertEqual(getattr(self.profile, champ_modele).name, nom_initial, url)
            self.assertTrue((Path(self.media_dir) / nom_initial).exists(), url)
            self.assertEqual(set(_fichiers_dans(self.media_dir)), avant_disque, url)

        # 4e endpoint : modification d'OffreCulturelle avec image invalide
        self.client.post("/offre/", {
            "titre": "Atelier initial",
            "type": "atelier",
            "image": _image_valide(fmt="PNG", nom="offre.png"),
        })
        offre = OffreCulturelle.objects.get(user=self.user)
        nom_offre_initial = offre.image.name
        avant_disque = set(_fichiers_dans(self.media_dir))

        r_bad = self.client.post("/offre/", {
            "id": offre.pk,
            "titre": "Atelier modifié",
            "type": "atelier",
            "image": SimpleUploadedFile("bad.svg", b"<svg onload=alert(1)/>", content_type="image/jpeg"),
        }, follow=True)
        self.assertContains(r_bad, "Format non accepté")
        offre.refresh_from_db()
        self.assertEqual(offre.image.name, nom_offre_initial)
        self.assertTrue((Path(self.media_dir) / nom_offre_initial).exists())
        self.assertEqual(set(_fichiers_dans(self.media_dir)), avant_disque)

    def test_remplacement_reussi_supprime_ancienne_image_sans_orphelin(self):
        cas_profil = (
            ("/api/profil/photo/", "photo", "photo"),
            ("/api/profil/photo-action/", "photo_action", "photo_action"),
            ("/api/profil/banniere/", "banniere", "photo_banniere"),
        )
        for url, champ_post, champ_modele in cas_profil:
            self.assertEqual(self.client.post(url, {champ_post: _image_valide(fmt="PNG")}).status_code, 200)
            self.profile.refresh_from_db()
            ancien = getattr(self.profile, champ_modele).name
            self.assertTrue((Path(self.media_dir) / ancien).exists())

            self.assertEqual(self.client.post(url, {champ_post: _image_valide(fmt="JPEG")}).status_code, 200)
            self.profile.refresh_from_db()
            nouveau = getattr(self.profile, champ_modele).name
            self.assertNotEqual(nouveau, ancien)
            self.assertTrue((Path(self.media_dir) / nouveau).exists())
            self.assertFalse((Path(self.media_dir) / ancien).exists(), f"Ancien fichier orphelin sur {url}")

        self.client.post("/offre/", {"titre": "Offre 1", "type": "atelier", "image": _image_valide(fmt="PNG")})
        offre = OffreCulturelle.objects.get(user=self.user)
        ancien_offre = offre.image.name
        self.client.post("/offre/", {
            "id": offre.pk, "titre": "Offre 1", "type": "atelier", "image": _image_valide(fmt="WEBP"),
        })
        offre.refresh_from_db()
        self.assertNotEqual(offre.image.name, ancien_offre)
        self.assertTrue((Path(self.media_dir) / offre.image.name).exists())
        self.assertFalse((Path(self.media_dir) / ancien_offre).exists())

    def test_echec_save_modele_conserve_ancienne_image_et_supprime_nouveau_fichier(self):
        # Prépare une image initiale valide sur les 3 champs UserProfile et sur une OffreCulturelle
        for url, champ_post in (
            ("/api/profil/photo/", "photo"),
            ("/api/profil/photo-action/", "photo_action"),
            ("/api/profil/banniere/", "banniere"),
        ):
            self.assertEqual(self.client.post(url, {champ_post: _image_valide(fmt="PNG")}).status_code, 200)
        self.client.post("/offre/", {"titre": "Offre", "type": "atelier", "image": _image_valide(fmt="PNG")})
        self.profile.refresh_from_db()
        offre = OffreCulturelle.objects.get(user=self.user)

        anciens = {
            "photo": self.profile.photo.name,
            "photo_action": self.profile.photo_action.name,
            "photo_banniere": self.profile.photo_banniere.name,
            "offre": offre.image.name,
        }
        fichiers_initiaux = set(_fichiers_dans(self.media_dir))
        self.assertEqual(len(fichiers_initiaux), 4)

        # Échec de UserProfile.save() sur les 3 endpoints profil + carrousel
        for url, champ_post, champ_modele in (
            ("/api/profil/photo/", "photo", "photo"),
            ("/api/profil/photo-action/", "photo_action", "photo_action"),
            ("/api/profil/banniere/", "banniere", "photo_banniere"),
        ):
            with mock.patch("profiles.models.UserProfile.save", side_effect=OSError("DB-SECRET-ERROR")):
                r = self.client.post(url, {champ_post: _image_valide(fmt="JPEG")})
            self.assertEqual(r.status_code, 500, url)
            self.assertNotIn("DB-SECRET-ERROR", r.content.decode())
            self.profile.refresh_from_db()
            self.assertEqual(getattr(self.profile, champ_modele).name, anciens[champ_modele], url)
            self.assertTrue((Path(self.media_dir) / anciens[champ_modele]).exists(), url)
            self.assertEqual(set(_fichiers_dans(self.media_dir)), fichiers_initiaux, f"Orphelin sur {url}")

        with mock.patch("profiles.models.UserProfile.save", side_effect=OSError("DB-SECRET-CARROUSEL")):
            r_car = self.client.post("/api/profil/carrousel/photo/", {"photo": _image_valide(fmt="JPEG")})
        self.assertEqual(r_car.status_code, 500)
        self.assertNotIn("DB-SECRET-CARROUSEL", r_car.content.decode())
        self.assertEqual(set(_fichiers_dans(self.media_dir)), fichiers_initiaux)

        # Échec de OffreCulturelle.save() sur modification d'offre
        with mock.patch("profiles.models.OffreCulturelle.save", side_effect=OSError("DB-SECRET-OFFRE")):
            r_off = self.client.post("/offre/", {
                "id": offre.pk, "titre": "Offre", "type": "atelier", "image": _image_valide(fmt="JPEG"),
            }, follow=True)
        self.assertContains(r_off, "Erreur lors de la sauvegarde")
        self.assertNotContains(r_off, "DB-SECRET-OFFRE")
        offre.refresh_from_db()
        self.assertEqual(offre.image.name, anciens["offre"])
        self.assertTrue((Path(self.media_dir) / anciens["offre"]).exists())
        self.assertEqual(set(_fichiers_dans(self.media_dir)), fichiers_initiaux)

    def test_echec_stockage_conserve_ancienne_image_sans_orphelin(self):
        self.assertEqual(self.client.post("/api/profil/photo/", {"photo": _image_valide(fmt="PNG")}).status_code, 200)
        self.assertEqual(self.client.post("/api/profil/photo-action/", {"photo_action": _image_valide(fmt="PNG")}).status_code, 200)
        self.assertEqual(self.client.post("/api/profil/banniere/", {"banniere": _image_valide(fmt="PNG")}).status_code, 200)
        self.client.post("/offre/", {"titre": "Offre", "type": "atelier", "image": _image_valide(fmt="PNG")})
        self.profile.refresh_from_db()
        offre = OffreCulturelle.objects.get(user=self.user)
        fichiers_initiaux = set(_fichiers_dans(self.media_dir))

        for url, champ_post, champ_modele in (
            ("/api/profil/photo/", "photo", "photo"),
            ("/api/profil/photo-action/", "photo_action", "photo_action"),
            ("/api/profil/banniere/", "banniere", "photo_banniere"),
        ):
            ancien = getattr(self.profile, champ_modele).name
            with mock.patch("django.core.files.storage.FileSystemStorage._save", side_effect=OSError("DISQUE-PLEIN")):
                r = self.client.post(url, {champ_post: _image_valide(fmt="JPEG")})
            self.assertEqual(r.status_code, 500, url)
            self.assertNotIn("DISQUE-PLEIN", r.content.decode())
            self.profile.refresh_from_db()
            self.assertEqual(getattr(self.profile, champ_modele).name, ancien)
            self.assertEqual(set(_fichiers_dans(self.media_dir)), fichiers_initiaux)

        ancien_offre = offre.image.name
        with mock.patch("django.core.files.storage.FileSystemStorage._save", side_effect=OSError("DISQUE-PLEIN")):
            r_off = self.client.post("/offre/", {
                "id": offre.pk, "titre": "Offre", "type": "atelier", "image": _image_valide(fmt="JPEG"),
            }, follow=True)
        self.assertContains(r_off, "Erreur lors de la sauvegarde")
        self.assertNotContains(r_off, "DISQUE-PLEIN")
        offre.refresh_from_db()
        self.assertEqual(offre.image.name, ancien_offre)
        self.assertEqual(set(_fichiers_dans(self.media_dir)), fichiers_initiaux)

    def test_images_valides_jpeg_png_webp_acceptees_sur_les_5_endpoints(self):
        r = self.client.post("/api/profil/photo/", {"photo": _image_valide(fmt="JPEG", nom="moi.jpg", avec_exif=True)})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["url"].endswith(".jpg"))
        self.profile.refresh_from_db()
        with self.profile.photo.open("rb") as f, Image.open(f) as img:
            self.assertEqual(len(img.getexif()), 0)

        r = self.client.post("/api/profil/photo-action/", {"photo_action": _image_valide(fmt="PNG", nom="act.png", mode="RGBA")})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["url"].endswith(".png"))

        r = self.client.post("/api/profil/banniere/", {"banniere": _image_valide(fmt="WEBP", nom="ban.webp")})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["url"].endswith(".webp"))

        r = self.client.post("/api/profil/carrousel/photo/", {"photo": _image_valide(fmt="PNG", nom="evil.html")})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["url"].endswith(".png"))
        self.assertNotIn(".html", r.json()["url"])

        r = self.client.post("/offre/", {
            "titre": "Concert valide",
            "type": "spectacle",
            "image": _image_valide(fmt="WEBP", nom="affiche.webp"),
        })
        self.assertEqual(r.status_code, 302)
        offre = OffreCulturelle.objects.get(user=self.user)
        self.assertTrue(offre.image.name.endswith(".webp"))

    def test_aucune_fuite_exception_serveur_sur_erreur_disque(self):
        for url, champ in (("/api/profil/photo/", "photo"), ("/api/profil/banniere/", "banniere")):
            with mock.patch("profiles.models.UserProfile.save", side_effect=OSError("CHEMIN-INTERNE-SECRET")):
                r = self.client.post(url, {champ: _image_valide()})
            self.assertEqual(r.status_code, 500)
            self.assertNotIn("CHEMIN-INTERNE-SECRET", r.content.decode())

    def test_auth_et_csrf_conserves_sur_endpoints_images(self):
        # Anonyme redirigé vers /connexion/
        self.client.logout()
        for url in ("/api/profil/photo/", "/api/profil/photo-action/",
                    "/api/profil/banniere/", "/api/profil/carrousel/photo/", "/offre/"):
            r = self.client.post(url, {})
            self.assertEqual(r.status_code, 302, url)

        # POST authentifié sans jeton CSRF -> 403
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        for url, champ in (
            ("/api/profil/photo/", "photo"),
            ("/api/profil/banniere/", "banniere"),
            ("/api/profil/carrousel/photo/", "photo"),
        ):
            r = csrf_client.post(url, {champ: _image_valide()})
            self.assertEqual(r.status_code, 403, url)

    def test_prod02_repondre_qdj_et_audio_refusent_html_et_svg(self):
        qid = QUESTIONS_QDJ[0]["id"]
        for nom in ("piege.html", "piege.svg"):
            r_vid = self.client.post("/questions/repondre/", {
                "question_id": qid,
                "video": SimpleUploadedFile(nom, b"<script>alert(1)</script>", content_type="video/mp4"),
            })
            self.assertContains(r_vid, "Format de vidéo non accepté")

            r_aud = self.client.post("/api/micro-ouvert/audio/", {
                "question_id": qid,
                "audio": SimpleUploadedFile(nom, b"<svg onload=alert(1)/>", content_type="audio/mpeg"),
            })
            self.assertEqual(r_aud.status_code, 400)
        self.assertFalse(ReponseQDJ.objects.exists())
        self.assertEqual(_fichiers_dans(self.media_dir), [])


class NginxEnTetesSecuriteTest(TestCase):
    def test_almanak_media_conf_definit_nosniff_csp_adaptee_et_refus_actifs(self):
        conf = (Path(settings.BASE_DIR) / "infrastructure/nginx/almanak-media.conf").read_text(encoding="utf-8")
        self.assertIn('add_header X-Content-Type-Options "nosniff" always;', conf)
        self.assertIn("default-src 'none'", conf)
        self.assertIn("img-src 'self'", conf)
        self.assertIn("media-src 'self'", conf)
        self.assertIn("script-src 'none'", conf)
        self.assertIn("object-src 'none'", conf)
        self.assertNotIn("sandbox", conf)
        self.assertIn(r"location ~* ^/media/.*\.(html?|xhtml|svg|xml|js|mjs)$", conf)
        self.assertIn("return 404;", conf)
