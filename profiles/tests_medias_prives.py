"""Tests de la fondation des médias privés Micro Ouvert (Vague 3.1)."""
import io
import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from . import medias_prives
from .fixtures_medias_test import upload_audio_valide, upload_video_valide
from .models import QUESTIONS_QDJ, ReponseQDJ, UserProfile

QID0 = QUESTIONS_QDJ[0]["id"]
QID1 = QUESTIONS_QDJ[1]["id"]


def _vignette_jpeg():
    buf = io.BytesIO()
    Image.new("RGB", (320, 180), "green").save(buf, format="JPEG")
    return SimpleUploadedFile("v.jpg", buf.getvalue(), content_type="image/jpeg")


def _fichiers_dans(dossier):
    return [p for p in Path(dossier).rglob("*") if p.is_file()]


class MediasPrivesBaseTest(TestCase):
    def setUp(self):
        self.media_dir = tempfile.mkdtemp(prefix="almanak_media_pub_")
        self.prive_dir = tempfile.mkdtemp(prefix="almanak_mo_prive_")
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.prive_dir, ignore_errors=True)

        ov = override_settings(
            MEDIA_ROOT=self.media_dir,
            MICRO_OUVERT_ROOT=self.prive_dir,
            MICRO_OUVERT_ACCEL_PREFIX="",
            MICRO_OUVERT_FALLBACK_MEDIA=False,
        )
        ov.enable()
        self.addCleanup(ov.disable)

        for cible in (
            "profiles.views._ecrire_qdj_dans_voute",
            "profiles.views._ecrire_alma_contexte",
            "config.twenty.synchroniser_pionnier",
        ):
            p = mock.patch(cible)
            p.start()
            self.addCleanup(p.stop)

        self.auteur = User.objects.create_user("camille", password="motdepasse-123")
        UserProfile.objects.create(user=self.auteur, nom_artiste="Camille")

        self.autre = User.objects.create_user("autre", password="motdepasse-123")
        UserProfile.objects.create(user=self.autre, nom_artiste="Autre")

        self.admin = User.objects.create_user("admin_ext", password="motdepasse-123")
        UserProfile.objects.create(user=self.admin, role=UserProfile.ADMIN, nom_artiste="Admin")

        self.collab = User.objects.create_user("collab", password="motdepasse-123")
        UserProfile.objects.create(
            user=self.collab, role=UserProfile.COLLABORATEUR, parrain=self.auteur, nom_artiste="Collab"
        )

    def _creer_reponse_avec_medias(
        self,
        user=None,
        qid=QID0,
        publie=True,
        consent_profil=False,
        consent_accueil=False,
        octets_video=None,
        octets_audio=None,
        avec_vignette=True,
    ):
        user = user or self.auteur
        octets_video = octets_video if octets_video is not None else bytes(range(100))
        octets_audio = octets_audio if octets_audio is not None else b"AUDIO-0123456789-ABCDEF"
        rep = ReponseQDJ.objects.create(
            user=user,
            question_id=qid,
            question_texte="Question ?",
            corps="Réponse",
            publie=publie,
            consent_profil=consent_profil,
            consent_accueil=consent_accueil,
        )
        rep.video = SimpleUploadedFile("clip.mp4", octets_video, content_type="video/mp4")
        rep.audio = SimpleUploadedFile("voix.m4a", octets_audio, content_type="audio/mp4")
        if avec_vignette:
            rep.thumbnail = _vignette_jpeg()
        rep.save()
        return rep


class PermissionsEtConsentementMediasPrivesTest(MediasPrivesBaseTest):
    """Scénarios obligatoires 1 à 5 : propriétaire, tiers, anonyme, public, retrait."""

    def test_1_proprietaire_accede_a_ses_medias_prives_et_non_publies(self):
        rep = self._creer_reponse_avec_medias(publie=False, consent_profil=False, consent_accueil=False)
        self.client.force_login(self.auteur)

        for kind, mime in (("video", "video/mp4"), ("audio", "audio/mp4"), ("thumbnail", "image/jpeg")):
            url = getattr(rep, kind).url
            self.assertEqual(url, f"/micro-ouvert/media/{rep.pk}/{kind}/")
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, kind)
            self.assertEqual(r["Content-Type"], mime)
            self.assertEqual(r["Cache-Control"], "private, no-store")
            self.assertEqual(r["X-Content-Type-Options"], "nosniff")
            self.assertEqual(r["Vary"], "Cookie")
            contenu = b"".join(r.streaming_content)
            r.close()
            self.assertTrue(len(contenu) > 0)

    def test_2_utilisateurs_non_autorises_refuses_sur_media_prive(self):
        rep = self._creer_reponse_avec_medias(publie=True, consent_profil=False, consent_accueil=False)
        for intrus in (self.autre, self.collab, self.admin):
            self.client.force_login(intrus)
            for kind in ("video", "audio", "thumbnail"):
                r = self.client.get(f"/micro-ouvert/media/{rep.pk}/{kind}/")
                self.assertEqual(r.status_code, 404, f"{intrus.username} ne doit pas voir {kind}")

    def test_3_visiteur_anonyme_refuse_sur_media_prive_ou_non_publie(self):
        rep_prive = self._creer_reponse_avec_medias(qid=QID0, publie=True, consent_profil=False, consent_accueil=False)
        rep_brouillon = self._creer_reponse_avec_medias(qid=QID1, publie=False, consent_profil=True, consent_accueil=True)
        self.client.logout()
        for rep in (rep_prive, rep_brouillon):
            for kind in ("video", "audio", "thumbnail"):
                r = self.client.get(f"/micro-ouvert/media/{rep.pk}/{kind}/")
                self.assertEqual(r.status_code, 404)

    def test_4_media_public_accessible_selon_politique_autorisee_sans_immutable(self):
        rep_profil = self._creer_reponse_avec_medias(qid=QID0, publie=True, consent_profil=True, consent_accueil=False)
        rep_accueil = self._creer_reponse_avec_medias(qid=QID1, publie=True, consent_profil=False, consent_accueil=True)

        # Anonyme, autre pionnier et collaborateur accèdent aux médias consentis selon la politique actuelle
        for qui in (None, self.autre, self.collab, self.auteur):
            if qui:
                self.client.force_login(qui)
            else:
                self.client.logout()
            for rep in (rep_profil, rep_accueil):
                r = self.client.get(rep.video.url)
                self.assertEqual(r.status_code, 200)
                self.assertNotIn("immutable", r["Cache-Control"])
                self.assertNotIn("public", r["Cache-Control"])
                self.assertEqual(r["Cache-Control"], "private, no-cache, must-revalidate")
                self.assertEqual(r["Vary"], "Cookie")
                r.close()

        # Si publie passe à False, même avec consent_profil=True et consent_accueil=True, seuls les propriétaires passent
        rep_profil.publie = False
        rep_profil.save(update_fields=["publie"])
        self.client.logout()
        self.assertEqual(self.client.get(rep_profil.video.url).status_code, 404)
        self.client.force_login(self.autre)
        self.assertEqual(self.client.get(rep_profil.video.url).status_code, 404)

    def test_5_retrait_consentement_revoque_immediatement_acces_sur_meme_url(self):
        rep = self._creer_reponse_avec_medias(publie=True, consent_profil=True, consent_accueil=False)
        url_video = rep.video.url

        # Avant retrait : visiteur anonyme et autre membre accèdent à l'URL
        self.client.logout()
        r_avant = self.client.get(url_video)
        self.assertEqual(r_avant.status_code, 200)
        r_avant.close()

        # Retrait du consentement via l'API existante
        self.client.force_login(self.auteur)
        r_api = self.client.post(
            f"/api/micro-ouvert/consent/{rep.question_id}/",
            json.dumps({"consent_profil": False, "consent_accueil": False}),
            content_type="application/json",
        )
        self.assertEqual(r_api.status_code, 200)

        # Après retrait : la MÊME URL est immédiatement coupée (404) aux anonymes et aux tiers
        self.client.logout()
        self.assertEqual(self.client.get(url_video).status_code, 404)
        self.client.force_login(self.autre)
        self.assertEqual(self.client.get(url_video).status_code, 404)

        # Le propriétaire conserve son accès en private, no-store
        self.client.force_login(self.auteur)
        r_prop = self.client.get(url_video)
        self.assertEqual(r_prop.status_code, 200)
        self.assertEqual(r_prop["Cache-Control"], "private, no-store")
        r_prop.close()


class SecuriteCheminsEtUrlsMediasPrivesTest(MediasPrivesBaseTest):
    """Scénarios obligatoires 6, 7, 9, 10 : URL falsifiée, traversée, symlink, absent, non-fuite."""

    def test_6_url_falsifiee_ne_donne_pas_acces_a_un_autre_fichier(self):
        rep_pub = self._creer_reponse_avec_medias(qid=QID0, publie=True, consent_profil=True)
        rep_priv = self._creer_reponse_avec_medias(
            user=self.autre, qid=QID1, publie=True, consent_profil=False, consent_accueil=False
        )
        self.client.force_login(self.auteur)

        # Falsification d'ID vers une réponse privée d'un autre membre
        self.assertEqual(self.client.get(f"/micro-ouvert/media/{rep_priv.pk}/video/").status_code, 404)
        # ID inexistant
        self.assertEqual(self.client.get("/micro-ouvert/media/999999/video/").status_code, 404)
        # Type de champ non autorisé (ex. attribut modèle autre que video/audio/thumbnail)
        for mauvais_kind in ("corps", "user", "question_texte", "secret", "photo"):
            self.assertEqual(self.client.get(f"/micro-ouvert/media/{rep_pub.pk}/{mauvais_kind}/").status_code, 404)
        # Méthode HTTP non autorisée
        self.assertEqual(self.client.post(f"/micro-ouvert/media/{rep_pub.pk}/video/").status_code, 405)
        # Le stockage lui-même interdit toute génération d'URL /media/
        with self.assertRaises(ValueError):
            medias_prives.stockage_micro_ouvert().url(rep_pub.video.name)

    def test_7_traversee_de_repertoire_et_liens_symboliques_bloques(self):
        # Fichier secret placé HORS de MICRO_OUVERT_ROOT
        dossier_parent = tempfile.mkdtemp(prefix="almanak_hors_racine_")
        self.addCleanup(shutil.rmtree, dossier_parent, ignore_errors=True)
        secret = Path(dossier_parent) / "secret.txt"
        secret.write_text("DONNEE-SECRETE-HORS-RACINE", encoding="utf-8")

        rep = self._creer_reponse_avec_medias(publie=True, consent_profil=True)
        self.client.force_login(self.auteur)

        # Tentatives par URL (encodée ou brute)
        for url in (
            f"/micro-ouvert/media/{rep.pk}/..%2F..%2Fsecret.txt/",
            f"/micro-ouvert/media/{rep.pk}/../../secret.txt/",
            "/micro-ouvert/media/../settings.py/",
        ):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 404, url)
            self.assertNotIn(b"DONNEE-SECRETE-HORS-RACINE", r.content)

        # Tentatives par valeur malveillante en base (défense en profondeur côté résolveur)
        chemins_pieges = [
            "../../secret.txt",
            "../secret.txt",
            str(secret),
            "/etc/passwd",
            "qdj/videos/..\\..\\secret.txt",
            "qdj/videos/a\x00.mp4",
            "C:secret.txt",
            ".",
            "..",
            "qdj/videos",  # dossier, pas fichier
        ]
        for piege in chemins_pieges:
            chemin, rel = medias_prives.resoudre_chemin_sur(self.prive_dir, piege)
            self.assertIsNone(chemin, f"Le chemin piège {piege!r} aurait dû être bloqué")
            self.assertIsNone(rel)

        # Si la DB contient une traversée, la vue refuse en 404 même au propriétaire
        ReponseQDJ.objects.filter(pk=rep.pk).update(video="../../secret.txt")
        r_db = self.client.get(f"/micro-ouvert/media/{rep.pk}/video/")
        self.assertEqual(r_db.status_code, 404)
        self.assertNotIn(b"DONNEE-SECRETE-HORS-RACINE", r_db.content)

        # Blocage strict des liens symboliques (testé via symlink réel si permis par l'OS,
        # ET garanti dans tous les environnements via Path.is_symlink)
        rep2 = self._creer_reponse_avec_medias(qid=QID1, publie=True, consent_profil=True)
        with mock.patch.object(Path, "is_symlink", return_value=True):
            chemin_sym, _ = medias_prives.resoudre_chemin_sur(self.prive_dir, rep2.video.name)
            self.assertIsNone(chemin_sym)
            self.assertEqual(self.client.get(rep2.video.url).status_code, 404)

    def test_9_fichier_absent_ou_champ_vide_produit_404_controle(self):
        rep = ReponseQDJ.objects.create(
            user=self.auteur,
            question_id=QID0,
            question_texte="Q ?",
            corps="Texte seul",
            video="qdj/videos/fichier_absent_du_disque.mp4",
            publie=True,
            consent_profil=True,
        )
        self.client.force_login(self.auteur)
        # Fichier référencé en base mais absent du disque -> 404 contrôlé (jamais 500)
        r_absent = self.client.get(f"/micro-ouvert/media/{rep.pk}/video/")
        self.assertEqual(r_absent.status_code, 404)
        # Champ audio vide -> 404 contrôlé
        r_vide = self.client.get(f"/micro-ouvert/media/{rep.pk}/audio/")
        self.assertEqual(r_vide.status_code, 404)

    def test_10_aucun_chemin_prive_revele_dans_les_reponses_ni_interfaces(self):
        rep = self._creer_reponse_avec_medias(publie=True, consent_profil=True, consent_accueil=True)
        self.client.force_login(self.auteur)
        nom_fichier_uuid = Path(rep.video.name).name

        # 1. Réponse 200 directe
        r_ok = self.client.get(rep.video.url)
        self.assertEqual(r_ok.status_code, 200)
        entetes_str = " ".join(f"{k}:{v}" for k, v in r_ok.items())
        self.assertNotIn(self.prive_dir, entetes_str)
        self.assertNotIn("almanak_mo_prive_", entetes_str)
        r_ok.close()

        # 2. Réponse 404 sur accès non autorisé
        self.client.logout()
        rep.consent_profil = False
        rep.consent_accueil = False
        rep.save(update_fields=["consent_profil", "consent_accueil"])
        r_404 = self.client.get(rep.video.url)
        self.assertEqual(r_404.status_code, 404)
        self.assertNotIn(self.prive_dir, r_404.content.decode("utf-8", errors="ignore"))
        self.assertNotIn(nom_fichier_uuid, r_404.content.decode("utf-8", errors="ignore"))

        # 3. Réponse mode Nginx X-Accel-Redirect : aucun chemin physique OS ne fuit
        self.client.force_login(self.auteur)
        with override_settings(MICRO_OUVERT_ACCEL_PREFIX="/_interne_micro_ouvert/"):
            r_accel = self.client.get(rep.video.url)
        self.assertEqual(r_accel.status_code, 200)
        self.assertEqual(r_accel.content, b"")
        self.assertEqual(r_accel["X-Accel-Redirect"], f"/_interne_micro_ouvert/{rep.video.name}")
        self.assertNotIn(self.prive_dir, r_accel["X-Accel-Redirect"])
        self.assertEqual(r_accel["Cache-Control"], "private, no-store")
        self.assertEqual(r_accel["X-Content-Type-Options"], "nosniff")
        self.assertEqual(r_accel["Accept-Ranges"], "bytes")

        # 4. Interfaces HTML et JSON n'exposent jamais /media/qdj/ ni le nom physique
        rep.consent_profil = True
        rep.consent_accueil = True
        rep.save(update_fields=["consent_profil", "consent_accueil"])
        for chemin in ("/questions/", "/p/camille/", "/api/micro-ouvert/accueil/"):
            resp = self.client.get(chemin)
            self.assertEqual(resp.status_code, 200, chemin)
            corps = resp.content.decode("utf-8")
            self.assertNotIn("/media/qdj/", corps, chemin)
            self.assertNotIn(nom_fichier_uuid, corps, chemin)
            self.assertNotIn(self.prive_dir, corps, chemin)


class RangeStreamingEtStockagePriveTest(MediasPrivesBaseTest):
    """Scénario obligatoire 8 (HTTP Range) + isolement physique hors /media/ + Nginx."""

    def test_8_requetes_http_range_pour_video_et_audio(self):
        donnees = bytes(range(100))
        rep = self._creer_reponse_avec_medias(
            publie=True, consent_profil=True, octets_video=donnees, octets_audio=donnees
        )
        self.client.force_login(self.auteur)

        for url in (rep.video.url, rep.audio.url):
            # Plage début-fin
            r1 = self.client.get(url, HTTP_RANGE="bytes=0-9")
            self.assertEqual(r1.status_code, 206)
            self.assertEqual(r1["Content-Range"], "bytes 0-9/100")
            self.assertEqual(r1["Content-Length"], "10")
            self.assertEqual(r1["Accept-Ranges"], "bytes")
            self.assertEqual(b"".join(r1.streaming_content), donnees[0:10])
            r1.close()

            # Plage ouverte fin
            r2 = self.client.get(url, HTTP_RANGE="bytes=85-")
            self.assertEqual(r2.status_code, 206)
            self.assertEqual(r2["Content-Range"], "bytes 85-99/100")
            self.assertEqual(r2["Content-Length"], "15")
            self.assertEqual(b"".join(r2.streaming_content), donnees[85:100])
            r2.close()

            # Plage suffixe (-N derniers octets)
            r3 = self.client.get(url, HTTP_RANGE="bytes=-12")
            self.assertEqual(r3.status_code, 206)
            self.assertEqual(r3["Content-Range"], "bytes 88-99/100")
            self.assertEqual(r3["Content-Length"], "12")
            self.assertEqual(b"".join(r3.streaming_content), donnees[88:100])
            r3.close()

            # Sonde HEAD avec Range (Safari / iOS)
            r_head = self.client.head(url, HTTP_RANGE="bytes=0-1")
            self.assertEqual(r_head.status_code, 206)
            self.assertEqual(r_head["Content-Range"], "bytes 0-1/100")
            self.assertEqual(r_head["Content-Length"], "2")
            self.assertEqual(r_head.content, b"")

            # Plages invalides / hors bornes -> 416 Range Not Satisfiable
            for bad in ("bytes=200-300", "bytes=50-10", "bytes=-0", "bytes=abc-def", "bytes=-"):
                r_bad = self.client.get(url, HTTP_RANGE=bad)
                self.assertEqual(r_bad.status_code, 416, bad)
                self.assertEqual(r_bad["Content-Range"], "bytes */100")

    def test_nouveaux_uploads_stockes_dans_micro_ouvert_root_et_jamais_dans_media(self):
        self.client.force_login(self.auteur)
        r = self.client.post("/questions/repondre/", {
            "question_id": QID0,
            "corps": "Privé",
            "video": upload_video_valide("film.mp4"),
            "audio": upload_audio_valide("voix.m4a", fmt="m4a"),
            "vignette": _vignette_jpeg(),
        })
        self.assertEqual(r.status_code, 302)

        r_aud = self.client.post("/api/micro-ouvert/audio/", {
            "question_id": QID1,
            "audio": upload_audio_valide("note.mp3", fmt="mp3"),
        })
        self.assertEqual(r_aud.status_code, 200)
        self.assertTrue(r_aud.json()["url"].startswith("/micro-ouvert/media/"))

        # Critère impératif : ZERO fichier dans MEDIA_ROOT, tous les fichiers dans MICRO_OUVERT_ROOT
        self.assertEqual(_fichiers_dans(self.media_dir), [])
        self.assertEqual(len(_fichiers_dans(self.prive_dir)), 4)

    def test_repli_legacy_desactive_par_defaut_et_controle_si_active(self):
        # Simule un ancien fichier présent uniquement dans MEDIA_ROOT/qdj/videos/
        ancien_dossier = Path(self.media_dir) / "qdj" / "videos"
        ancien_dossier.mkdir(parents=True, exist_ok=True)
        (ancien_dossier / "ancien.mp4").write_bytes(b"ANCIEN-MEDIA")

        rep = ReponseQDJ.objects.create(
            user=self.auteur,
            question_id=QID0,
            question_texte="Q ?",
            video="qdj/videos/ancien.mp4",
            publie=True,
            consent_profil=False,
            consent_accueil=False,
        )

        # Par défaut (MICRO_OUVERT_FALLBACK_MEDIA=False) : pas de lecture hors MICRO_OUVERT_ROOT
        self.client.force_login(self.auteur)
        self.assertEqual(self.client.get(rep.video.url).status_code, 404)

        # Si repli explicitement activé pendant une fenêtre de migration : permissions respectées
        with override_settings(MICRO_OUVERT_FALLBACK_MEDIA=True):
            r_prop = self.client.get(rep.video.url)
            self.assertEqual(r_prop.status_code, 200)
            self.assertEqual(b"".join(r_prop.streaming_content), b"ANCIEN-MEDIA")
            r_prop.close()

            self.client.force_login(self.autre)
            self.assertEqual(self.client.get(rep.video.url).status_code, 404)

    def test_nginx_conf_documente_bloc_internal_micro_ouvert(self):
        conf = (Path(settings.BASE_DIR) / "infrastructure/nginx/almanak-media.conf").read_text(encoding="utf-8")
        self.assertIn("location /_interne_micro_ouvert/", conf)
        self.assertIn("internal;", conf)
        self.assertIn("alias /opt/almanak/data/micro_ouvert/;", conf)
