"""Tests de durcissement du pipeline vidéo/audio et transferts (Vague 3.3 : MED-04, MED-05, CONS-05).

Couvre l'ensemble des 10 catégories obligatoires :
1. Vidéo valide acceptée (.mp4, .mov, .webm, rotation Display Matrix conservée).
2. Audio valide accepté (.m4a, .mp3, .ogg, .wav, .webm MediaRecorder sans durée d'en-tête).
3. Fichier falsifié ou malformé refusé (HTML/JS/SVG/image/texte renommé, vidéo muette en audio,
   MP3 pochette en vidéo, discordance de conteneur).
4. Fichier tronqué refusé (MP4 faststart, MOV, WebM, WAV, OGG, MP3 Xing).
5. Taille, durée ou résolution excessives refusées proprement.
6. Métadonnées GPS et personnelles absentes des fichiers produits et servis (vidéo, audio, vignette).
7. Échec de traitement (ffmpeg/ffprobe en erreur ou absent) sans perte de l'ancien média.
8. Échec de transfert (stockage / voûte Nextcloud) sans fichier orphelin + streaming sans .read().
9. Lecture et requêtes HTTP Range (GET 200, HEAD 200, GET/HEAD 206, 416) sans régression.
10. Préservation des fichiers de la voûte Nextcloud + marqueurs factuels CONS-05.
"""
import io
import json
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TransactionTestCase, override_settings
from PIL import Image
from PIL.TiffImagePlugin import IFDRational

from config.nextcloud import VouteAdapter
from . import medias
from .fixtures_medias_test import (
    GPS_TEST,
    octets_audio,
    octets_mov,
    octets_mp4,
    octets_video_muette,
    octets_webm_audio_live,
    octets_webm_video,
    upload_audio_valide,
    upload_video_valide,
)
from .models import QUESTIONS_QDJ, ReponseQDJ, UserProfile

QID_1 = QUESTIONS_QDJ[0]["id"]
QID_2 = QUESTIONS_QDJ[1]["id"]
URL_REPONDRE = "/questions/repondre/"
URL_API_AUDIO = "/api/micro-ouvert/audio/"


def _fichiers_dans(racine):
    base = Path(racine)
    if not base.exists():
        return set()
    return {p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file()}


def _sonder_json(chemin):
    ffprobe, _ = medias.outils_ffmpeg()
    brut = subprocess.check_output(
        [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(chemin)],
        text=True,
    )
    return json.loads(brut)


def _jpeg_avec_exif_gps():
    img = Image.new("RGB", (640, 360), "orange")
    exif = img.getexif()
    exif[0x010F] = "Apple"
    exif[0x0110] = "iPhone 15 Pro"
    exif[0x013B] = "AuteurVignetteSecret"
    gps = exif.get_ifd(0x8825)
    gps[1] = "N"
    gps[2] = (IFDRational(45, 1), IFDRational(30, 1), IFDRational(6, 1))
    gps[3] = "W"
    gps[4] = (IFDRational(73, 1), IFDRational(34, 1), IFDRational(2, 1))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    return SimpleUploadedFile("vignette.jpg", buf.getvalue(), content_type="image/jpeg")


class PipelineMediasTest(TransactionTestCase):
    def setUp(self):
        self.dossier_prive = Path(tempfile.mkdtemp(prefix="micro_ouvert_w33_"))
        self.dossier_media = Path(tempfile.mkdtemp(prefix="media_w33_"))
        self.dossier_voute = Path(tempfile.mkdtemp(prefix="voute_w33_"))
        self.addCleanup(shutil.rmtree, self.dossier_prive, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.dossier_media, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.dossier_voute, ignore_errors=True)

        reglage = override_settings(
            MICRO_OUVERT_ROOT=self.dossier_prive,
            MEDIA_ROOT=self.dossier_media,
            MICRO_OUVERT_ACCEL_PREFIX="",
            VOUTE_EN_ARRIERE_PLAN=False,
        )
        reglage.enable()
        self.addCleanup(reglage.disable)

        self._patcher_voute = mock.patch("profiles.views._ecrire_qdj_dans_voute")
        self._patcher_voute.start()
        self.addCleanup(self._patcher_voute.stop)
        self._patcher_alma = mock.patch("profiles.views._ecrire_alma_contexte")
        self._patcher_alma.start()
        self.addCleanup(self._patcher_alma.stop)
        p_twenty = mock.patch("config.twenty.synchroniser_pionnier")
        p_twenty.start()
        self.addCleanup(p_twenty.stop)

        self.user = User.objects.create_user("camille", password="motdepasse-123")
        UserProfile.objects.create(user=self.user, nom_artiste="Camille")
        self.client.force_login(self.user)

    def _poster(self, qid=QID_1, **champs):
        return self.client.post(URL_REPONDRE, {"question_id": qid, **champs})

    def _rep(self, qid=QID_1):
        return ReponseQDJ.objects.get(user=self.user, question_id=qid)

    # ── 1. Vidéo valide acceptée ─────────────────────────────────────────────

    def test_01_videos_valides_acceptees_mp4_mov_webm(self):
        cas = [
            ("clip.mp4", octets_mp4(couleur="green", rotation=90), "video/mp4"),
            ("iphone.mov", octets_mov(avec_gps=False), "video/quicktime"),
            ("web.webm", octets_webm_video(avec_gps=False), "video/webm"),
        ]
        for idx, (nom, contenu, mime) in enumerate(cas):
            qid = QUESTIONS_QDJ[idx]["id"]
            r = self._poster(qid=qid, video=SimpleUploadedFile(nom, contenu, content_type=mime), consent_profil="1")
            self.assertEqual(r.status_code, 302, nom)
            rep = self._rep(qid=qid)
            chemin = self.dossier_prive / rep.video.name
            self.assertTrue(chemin.is_file(), nom)
            sonde = _sonder_json(chemin)
            flux_vid = [s for s in sonde["streams"] if s.get("codec_type") == "video"]
            self.assertEqual(len(flux_vid), 1, nom)
            if nom == "clip.mp4":
                # L'orientation portrait/mobile (Display Matrix) doit rester intacte.
                side = flux_vid[0].get("side_data_list") or []
                self.assertTrue(any(sd.get("rotation") == 90 for sd in side))

    # ── 2. Audio valide accepté (y compris WebM MediaRecorder sans Duration) ─

    def test_02_audios_valides_acceptes_dont_webm_mediarecorder(self):
        cas = [
            ("v.m4a", octets_audio("m4a"), "audio/mp4"),
            ("v.mp3", octets_audio("mp3"), "audio/mpeg"),
            ("v.ogg", octets_audio("ogg"), "audio/ogg"),
            ("v.wav", octets_audio("wav"), "audio/wav"),
            ("live.webm", octets_webm_audio_live(), "audio/webm"),
        ]
        for idx, (nom, contenu, mime) in enumerate(cas):
            qid = QUESTIONS_QDJ[idx]["id"]
            r = self.client.post(
                URL_API_AUDIO,
                {"question_id": qid, "audio": SimpleUploadedFile(nom, contenu, content_type=mime)},
            )
            self.assertEqual(r.status_code, 200, f"{nom}: {r.content}")
            rep = self._rep(qid=qid)
            chemin = self.dossier_prive / rep.audio.name
            self.assertTrue(chemin.is_file(), nom)
            sonde = _sonder_json(chemin)
            self.assertGreater(float(sonde["format"]["duration"]), 0, nom)
            self.assertTrue(any(s.get("codec_type") == "audio" for s in sonde["streams"]), nom)

    # ── 3. Fichier falsifié ou malformé refusé ───────────────────────────────

    def test_03_fichiers_falsifies_ou_malformes_refuses(self):
        # Fausse vidéo (.mp4 contenant HTML, texte, JPEG, WAV, ou en-tête ftyp corrompu)
        jpeg_buf = io.BytesIO()
        Image.new("RGB", (64, 64), "red").save(jpeg_buf, "JPEG")
        faux_videos = [
            SimpleUploadedFile("piege.mp4", b"<html><script>alert(1)</script></html>", content_type="video/mp4"),
            SimpleUploadedFile("texte.mp4", b"ceci n est pas une video", content_type="video/mp4"),
            SimpleUploadedFile("photo.mp4", jpeg_buf.getvalue(), content_type="video/mp4"),
            SimpleUploadedFile("wav_deguise.mp4", octets_audio("wav"), content_type="video/mp4"),
            SimpleUploadedFile("audio_seul.mp4", octets_audio("m4a"), content_type="video/mp4"),
            SimpleUploadedFile("ftyp_corrompu.mp4", b"\x00\x00\x00\x18ftypisom\x00\x00\x00\x00corrompu", content_type="video/mp4"),
        ]
        for faux in faux_videos:
            r = self._poster(video=faux)
            self.assertEqual(r.status_code, 200, faux.name)
            self.assertContains(r, "Format de vidéo non accepté")

        # Faux audio (.m4a/.mp3 contenant HTML, SVG, vidéo muette, WAV renommé .mp3)
        faux_audios = [
            SimpleUploadedFile("piege.mp3", b"<svg onload=alert(1)/>", content_type="audio/mpeg"),
            SimpleUploadedFile("texte.m4a", b"pas un audio", content_type="audio/mp4"),
            SimpleUploadedFile("muette.mp4", octets_video_muette(), content_type="audio/mp4"),
            SimpleUploadedFile("wav_en_mp3.mp3", octets_audio("wav"), content_type="audio/mpeg"),
            SimpleUploadedFile("corrompu.webm", b"\x1a\x45\xdf\xa3" + b"\x00" * 64, content_type="audio/webm"),
        ]
        for faux in faux_audios:
            r = self.client.post(URL_API_AUDIO, {"question_id": QID_1, "audio": faux})
            self.assertEqual(r.status_code, 400, faux.name)

        self.assertFalse(ReponseQDJ.objects.exists())
        self.assertEqual(_fichiers_dans(self.dossier_prive), set())

    # ── 4. Fichier tronqué refusé ────────────────────────────────────────────

    def test_04_fichiers_tronques_refuses(self):
        # Vidéos tronquées : MP4 faststart (moov en tête, mdat coupé), MOV, WebM
        mp4_brut = octets_mp4(faststart=True)
        mov_brut = octets_mov(avec_gps=False)
        webm_brut = octets_webm_video(avec_gps=False)

        for nom, donnees, mime in (
            ("trunc_faststart.mp4", mp4_brut[: int(len(mp4_brut) * 0.6)], "video/mp4"),
            ("trunc.mov", mov_brut[: int(len(mov_brut) * 0.6)], "video/quicktime"),
            ("trunc.webm", webm_brut[: int(len(webm_brut) * 0.6)], "video/webm"),
        ):
            r = self._poster(video=SimpleUploadedFile(nom, donnees, content_type=mime))
            self.assertEqual(r.status_code, 200, nom)
            self.assertContains(r, "Format de vidéo non accepté")

        # Audios tronqués : WAV, OGG, M4A, WebM, MP3 (Xing tronqué)
        for ext, mime in (
            ("wav", "audio/wav"),
            ("ogg", "audio/ogg"),
            ("m4a", "audio/mp4"),
            ("webm", "audio/webm"),
            ("mp3", "audio/mpeg"),
        ):
            brut = octets_audio(ext)
            coupe = brut[: int(len(brut) * 0.5)]
            r = self.client.post(
                URL_API_AUDIO,
                {"question_id": QID_1, "audio": SimpleUploadedFile(f"trunc.{ext}", coupe, content_type=mime)},
            )
            self.assertEqual(r.status_code, 400, f"Audio tronqué non refusé : {ext}")

        self.assertFalse(ReponseQDJ.objects.exists())
        self.assertEqual(_fichiers_dans(self.dossier_prive), set())

    # ── 5. Taille, durée et résolution excessives refusées proprement ────────

    def test_05_limites_taille_duree_et_resolution_refusees(self):
        with mock.patch.object(medias, "VIDEO_MAX_MO", 0):
            r = self._poster(video=upload_video_valide(), corps="TEXTE-CONSERVE")
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, "Vidéo trop lourde")
            self.assertContains(r, "TEXTE-CONSERVE")

        with mock.patch.object(medias, "AUDIO_MAX_MO", 0):
            r = self.client.post(URL_API_AUDIO, {"question_id": QID_1, "audio": upload_audio_valide()})
            self.assertEqual(r.status_code, 400)
            self.assertIn("trop lourd", r.json()["erreur"])

        with mock.patch.object(medias, "VIDEO_MAX_DUREE_S", 0.05):
            r = self._poster(video=upload_video_valide())
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, "Vidéo trop longue")

        with mock.patch.object(medias, "AUDIO_MAX_DUREE_S", 0.05):
            r = self.client.post(URL_API_AUDIO, {"question_id": QID_1, "audio": upload_audio_valide()})
            self.assertEqual(r.status_code, 400)
            self.assertIn("Vocal trop long", r.json()["erreur"])

        with mock.patch.object(medias, "VIDEO_MAX_PIXELS", 100):
            r = self._poster(video=upload_video_valide())
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, "Format de vidéo non accepté")

        self.assertFalse(ReponseQDJ.objects.exists())
        self.assertEqual(_fichiers_dans(self.dossier_prive), set())

    # ── 6. Métadonnées GPS et personnelles non diffusées ─────────────────────

    def test_06_metadonnees_gps_et_personnelles_absentes_video_audio_vignette(self):
        # Vérifier d'abord que nos fichiers sources contiennent bien les traces GPS/EXIF.
        mp4_gps = octets_mp4(avec_gps=True, rotation=90)
        mov_gps = octets_mov(avec_gps=True)
        aud_tags = octets_audio("mp3", avec_tags=True)
        self.assertIn(b"45.5017", mp4_gps)
        self.assertIn(b"iPhone 15 Pro", mp4_gps)
        self.assertIn(b"45.5017", mov_gps)
        self.assertIn(b"45.5017", aud_tags)

        # 1) Upload MP4 GPS + vignette JPEG avec EXIF GPS + audio MP3 avec GPS/tags
        r = self._poster(
            qid=QID_1,
            video=SimpleUploadedFile("mobile.mp4", mp4_gps, content_type="video/mp4"),
            vignette=_jpeg_avec_exif_gps(),
            audio=SimpleUploadedFile("vocal.mp3", aud_tags, content_type="audio/mpeg"),
            consent_profil="1",
        )
        self.assertEqual(r.status_code, 302)
        rep = self._rep(qid=QID_1)

        # Récupérer les octets réellement servis par la vue protégée (ce que reçoit le navigateur).
        servi_vid = b"".join(self.client.get(rep.video.url).streaming_content)
        servi_aud = b"".join(self.client.get(rep.audio.url).streaming_content)
        servi_vig = b"".join(self.client.get(rep.thumbnail.url).streaming_content)

        for marqueur in (b"45.5017", b"073.5673", b"TitreConfidentiel", b"AuteurSecret", b"iPhone 15 Pro"):
            self.assertNotIn(marqueur, servi_vid, f"Fuite métadonnée vidéo : {marqueur}")
        for marqueur in (b"45.5017", b"TitreAudioSecret", b"ArtisteSecret", b"CommentaireAudioSecret"):
            self.assertNotIn(marqueur, servi_aud, f"Fuite métadonnée audio : {marqueur}")

        # Vérification ffprobe sur les fichiers stockés
        sonde_vid = _sonder_json(self.dossier_prive / rep.video.name)
        tags_vid = {k.lower(): v for k, v in (sonde_vid["format"].get("tags") or {}).items()}
        for cle in ("location", "location-eng", "com.apple.quicktime.location.iso6709", "title", "artist", "comment"):
            self.assertNotIn(cle, tags_vid)

        # Vérification EXIF/GPS absents de la vignette servie
        with Image.open(io.BytesIO(servi_vig)) as img_vig:
            exif_vig = img_vig.getexif()
            self.assertEqual(len(exif_vig), 0)
            self.assertEqual(exif_vig.get_ifd(0x8825), {})
        self.assertNotIn(b"AuteurVignetteSecret", servi_vig)

        # 2) Upload QuickTime .mov (iPhone) avec GPS
        r2 = self._poster(
            qid=QID_2,
            video=SimpleUploadedFile("iphone.mov", mov_gps, content_type="video/quicktime"),
            consent_profil="1",
        )
        self.assertEqual(r2.status_code, 302)
        rep2 = self._rep(qid=QID_2)
        servi_mov = b"".join(self.client.get(rep2.video.url).streaming_content)
        self.assertNotIn(b"45.5017", servi_mov)
        self.assertNotIn(b"TitreMovSecret", servi_mov)
        self.assertNotIn(b"iPhone 15 Pro", servi_mov)

    # ── 7. Échec de traitement sans perte de l'ancien média ──────────────────

    def test_07_echec_traitement_preserve_ancien_media(self):
        self._poster(video=upload_video_valide(couleur="green"), audio=upload_audio_valide(freq=440))
        rep = self._rep()
        ancienne_video = rep.video.name
        ancien_audio = rep.audio.name
        octets_v1 = (self.dossier_prive / ancienne_video).read_bytes()
        octets_a1 = (self.dossier_prive / ancien_audio).read_bytes()
        fichiers_avant = _fichiers_dans(self.dossier_prive)

        # a) Panne ffmpeg pendant le remux vidéo
        with mock.patch.object(medias, "_remuxer_sans_metadonnees", return_value=False):
            r = self._poster(video=upload_video_valide(couleur="blue"))
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, "Format de vidéo non accepté")

        # b) Outils ffmpeg/ffprobe absents (échec fermé, aucune perte)
        with self.assertLogs("profiles.medias", level=logging.ERROR):
            with mock.patch.object(medias, "outils_ffmpeg", return_value=(None, None)):
                r_vid = self._poster(video=upload_video_valide(couleur="red"))
                self.assertEqual(r_vid.status_code, 200)
                self.assertContains(r_vid, "Traitement média indisponible")
                r_aud = self.client.post(
                    URL_API_AUDIO, {"question_id": QID_1, "audio": upload_audio_valide(freq=880)}
                )
                self.assertEqual(r_aud.status_code, 400)

        rep_apres = self._rep()
        self.assertEqual(rep_apres.video.name, ancienne_video)
        self.assertEqual(rep_apres.audio.name, ancien_audio)
        self.assertEqual((self.dossier_prive / ancienne_video).read_bytes(), octets_v1)
        self.assertEqual((self.dossier_prive / ancien_audio).read_bytes(), octets_a1)
        self.assertEqual(_fichiers_dans(self.dossier_prive), fichiers_avant)

    # ── 8. Échec de transfert sans fichier orphelin + streaming sans .read() ─

    def test_08_streaming_voute_sans_read_integral_et_echec_sans_orphelin(self):
        self._patcher_voute.stop()
        profil = self.user.profile
        profil.nc_username = "camille"
        profil.voute_initialisee = True
        profil.save(update_fields=["nc_username", "voute_initialisee"])

        # a) Vérifier que _ecrire_qdj_dans_voute passe un flux binaire streamé (jamais bytes chargés par .read())
        flux_recus = []

        class SpyAdapter:
            def __init__(self, p):
                pass

            def creer_dossier(self, dossier):
                return True

            def deposer(self, chemin, contenu, mime):
                flux_recus.append((chemin, contenu, mime, hasattr(contenu, "read")))
                return True

            def ecrire(self, chemin, md):
                return True

        with mock.patch("profiles.views.VouteAdapter", SpyAdapter):
            r = self._poster(video=upload_video_valide())
            self.assertEqual(r.status_code, 302)

        self.assertEqual(len(flux_recus), 1)
        chemin_dav, obj, mime, est_flux = flux_recus[0]
        self.assertTrue(est_flux, "La vidéo vers la voûte doit être transmise en flux fichier, pas en bytes RAM.")
        self.assertFalse(isinstance(obj, (bytes, bytearray)))
        self.assertTrue(chemin_dav.endswith(".mp4"))
        self.assertEqual(mime, "video/mp4")

        # b) Vérifier VouteAdapter._put rembobine (seek(0)) un flux en cas de retry 404/409
        tailles_put = []

        def faux_put(url, data=None, **kwargs):
            tailles_put.append(len(data.read()))
            resp = mock.Mock()
            resp.status_code = 404 if len(tailles_put) == 1 else 201
            return resp

        adapter = VouteAdapter(profil)
        adapter.base_url = "https://cloud.exemple.test"
        adapter._auth = ("bot", "secret")
        with mock.patch("config.nextcloud.requests.put", side_effect=faux_put), mock.patch.object(
            adapter, "_assurer_parents", return_value=True
        ):
            ok = adapter.deposer("Almanak/Questions du jour/videos/test.mp4", io.BytesIO(b"STREAM-DATA-123"), "video/mp4")
        self.assertTrue(ok)
        self.assertEqual(tailles_put, [15, 15], "Le flux doit être rembobiné avant une nouvelle tentative HTTP PUT.")

        # c) Échec réseau vers la voûte : journalisé proprement, zéro orphelin local, média local intact
        class FailingAdapter(SpyAdapter):
            def deposer(self, chemin, contenu, mime):
                raise ConnectionError("Nextcloud injoignable")

        fichiers_avant = _fichiers_dans(self.dossier_prive)
        with self.assertLogs("profiles.views", level=logging.WARNING):
            with mock.patch("profiles.views.VouteAdapter", FailingAdapter):
                r2 = self._poster(video=upload_video_valide(couleur="blue"))
        self.assertEqual(r2.status_code, 302)
        self.assertEqual(len(_fichiers_dans(self.dossier_prive)), 1)
        self.assertNotEqual(_fichiers_dans(self.dossier_prive), fichiers_avant)

        # d) Échec d'écriture stockage local : zéro orphelin local ni dossier temporaire laissé
        fichiers_courants = _fichiers_dans(self.dossier_prive)
        with mock.patch.object(FileSystemStorage, "_save", side_effect=OSError("disque plein")):
            with self.assertRaises(OSError):
                self._poster(video=upload_video_valide(couleur="red"))
        self.assertEqual(_fichiers_dans(self.dossier_prive), fichiers_courants)

    # ── 9. Lecture et requêtes HTTP Range sans régression ────────────────────

    def test_09_lecture_et_requetes_range_sur_medias_nettoyes(self):
        r = self._poster(
            video=upload_video_valide(avec_gps=True),
            audio=upload_audio_valide("voix.m4a", fmt="m4a", avec_tags=True),
            consent_profil="1",
        )
        self.assertEqual(r.status_code, 302)
        rep = self._rep()

        for url, mime_attendu in (
            (rep.video.url, "video/mp4"),
            (rep.audio.url, "audio/mp4"),
        ):
            # GET complet -> 200
            r_full = self.client.get(url)
            self.assertEqual(r_full.status_code, 200)
            self.assertEqual(r_full["Content-Type"], mime_attendu)
            self.assertEqual(r_full["Accept-Ranges"], "bytes")
            self.assertEqual(r_full["X-Content-Type-Options"], "nosniff")
            self.assertEqual(r_full["Vary"], "Cookie")
            complet = b"".join(r_full.streaming_content)
            taille = len(complet)
            self.assertGreater(taille, 128)

            # HEAD -> 200 sans corps
            r_head = self.client.head(url)
            self.assertEqual(r_head.status_code, 200)
            self.assertEqual(int(r_head["Content-Length"]), taille)
            self.assertEqual(r_head.content, b"")

            # GET Range partiel -> 206 Partial Content
            r_206 = self.client.get(url, HTTP_RANGE="bytes=0-63")
            self.assertEqual(r_206.status_code, 206)
            self.assertEqual(r_206["Content-Range"], f"bytes 0-63/{taille}")
            self.assertEqual(r_206["Content-Length"], "64")
            self.assertEqual(b"".join(r_206.streaming_content), complet[:64])

            # HEAD Range -> 206 sans corps
            r_head_206 = self.client.head(url, HTTP_RANGE="bytes=10-29")
            self.assertEqual(r_head_206.status_code, 206)
            self.assertEqual(r_head_206["Content-Range"], f"bytes 10-29/{taille}")
            self.assertEqual(r_head_206["Content-Length"], "20")
            self.assertEqual(r_head_206.content, b"")

            # Range hors bornes -> 416 Range Not Satisfiable
            r_416 = self.client.get(url, HTTP_RANGE=f"bytes={taille + 100}-{taille + 200}")
            self.assertEqual(r_416.status_code, 416)
            self.assertEqual(r_416["Content-Range"], f"bytes */{taille}")

    # ── 10. Préservation voûte Nextcloud + marqueurs factuels CONS-05 ────────

    def test_10_preservation_voute_nextcloud_et_marqueurs_consentement_cons05(self):
        self._patcher_voute.stop()
        self._patcher_alma.stop()
        profil = self.user.profile
        profil.nc_username = "camille"
        profil.voute_initialisee = True
        profil.save(update_fields=["nc_username", "voute_initialisee"])

        appels = []
        dossier_voute = self.dossier_voute

        class VouteLocaleSimulee:
            def __init__(self, p):
                self.profile = p

            def creer_dossier(self, chemin):
                appels.append(("creer_dossier", chemin))
                (dossier_voute / chemin).mkdir(parents=True, exist_ok=True)
                return True

            def deposer(self, chemin, contenu, mime):
                appels.append(("deposer", chemin))
                cible = dossier_voute / chemin
                cible.parent.mkdir(parents=True, exist_ok=True)
                donnees = contenu.read() if hasattr(contenu, "read") else contenu
                cible.write_bytes(donnees)
                return True

            def ecrire(self, chemin, contenu):
                appels.append(("ecrire", chemin))
                cible = dossier_voute / chemin
                cible.parent.mkdir(parents=True, exist_ok=True)
                cible.write_text(contenu, encoding="utf-8")
                return True

            def lire_contenu(self, chemin):
                cible = dossier_voute / chemin
                return cible.read_text(encoding="utf-8") if cible.is_file() else None

            def delete(self, *args, **kwargs):
                raise AssertionError("Aucune suppression dans la voûte Nextcloud n'est autorisée.")

        with mock.patch("profiles.views.VouteAdapter", VouteLocaleSimulee):
            # 1) Dépôt privé (sans consentement public)
            r = self._poster(
                video=upload_video_valide(avec_gps=True),
                corps="Ma réflexion privée",
            )
            self.assertEqual(r.status_code, 302)

            notes_qdj = list((dossier_voute / "Almanak/1-Inbox").glob("Micro Ouvert — *.md"))
            self.assertEqual(len(notes_qdj), 1)
            texte_note = notes_qdj[0].read_text(encoding="utf-8")
            self.assertIn("consent_profil: false", texte_note)
            self.assertIn("consent_accueil: false", texte_note)

            # La vidéo déposée dans la voûte est déjà dépourvue de GPS (nettoyée avant stockage).
            videos_voute = list((dossier_voute / "Almanak/Micro Ouvert/medias").glob("*.mp4"))
            self.assertEqual(len(videos_voute), 1)
            self.assertNotIn(b"45.5017", videos_voute[0].read_bytes())

            # Le contexte Alma annote explicitement la réponse privée.
            alma_md = (dossier_voute / "Almanak/alma-contexte.md").read_text(encoding="utf-8")
            self.assertIn("*(privé)*", alma_md)

            # 2) Mise à jour de consentement via api_micro_ouvert_consent : met à jour les marqueurs
            #    sans ré-uploader la vidéo ni supprimer aucun fichier de la voûte.
            nb_deposer_avant = sum(1 for op, _ in appels if op == "deposer")
            r_cons = self.client.post(
                f"/api/micro-ouvert/consent/{QID_1}/",
                json.dumps({"consent_profil": True, "consent_accueil": False}),
                content_type="application/json",
            )
            self.assertEqual(r_cons.status_code, 200)
            self.assertEqual(sum(1 for op, _ in appels if op == "deposer"), nb_deposer_avant)
            texte_note_maj = notes_qdj[0].read_text(encoding="utf-8")
            self.assertIn("consent_profil: true", texte_note_maj)
            self.assertIn("consent_accueil: false", texte_note_maj)

            # 3) Suppression de la ReponseQDJ : fichiers locaux supprimés, voûte intacte.
            self._rep().delete()
            self.assertEqual(_fichiers_dans(self.dossier_prive), set())
            self.assertTrue(videos_voute[0].is_file())
            self.assertTrue(notes_qdj[0].is_file())
