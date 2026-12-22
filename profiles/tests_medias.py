"""Réparation du Micro ouvert (30/11/26) : le premier vocal et la première vidéo sont gardés."""
import io
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from . import medias
from .fixtures_medias_test import upload_audio_valide, upload_video_valide
from .models import QUESTIONS_QDJ, ReponseQDJ, UserProfile

QID = QUESTIONS_QDJ[0]["id"]
URL = "/questions/repondre/"


def video(nom="v.mp4"):
    return upload_video_valide(nom=nom)


def audio(nom="a.m4a"):
    return upload_audio_valide(nom=nom)


def image(taille=(1600, 900)):
    b = io.BytesIO()
    Image.new("RGB", taille, "green").save(b, "JPEG")
    return SimpleUploadedFile("vignette.jpg", b.getvalue(), content_type="image/jpeg")


class Base(TestCase):
    def setUp(self):
        dossier = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, dossier, ignore_errors=True)
        reglage = override_settings(MEDIA_ROOT=dossier)
        reglage.enable()
        self.addCleanup(reglage.disable)
        self.voute = self._mock("profiles.views._ecrire_qdj_dans_voute")
        self._mock("profiles.views._ecrire_alma_contexte")
        self._mock("config.twenty.synchroniser_pionnier")
        self.user = User.objects.create_user("camille", password="motdepasse-123")
        UserProfile.objects.create(user=self.user, nom_artiste="Camille")
        self.client.force_login(self.user)

    def _mock(self, cible):
        p = mock.patch(cible)
        m = p.start()
        self.addCleanup(p.stop)
        return m

    def poster(self, **champs):
        return self.client.post(URL, {"question_id": QID, **champs})

    def rep(self):
        return ReponseQDJ.objects.get(user=self.user, question_id=QID)


class PremiereReponseTest(Base):
    def test_premiere_video_gardee(self):
        self.assertRedirects(self.poster(video=video()), "/questions/merci/?q=medaille", fetch_redirect_response=False)
        with self.rep().video.open() as f:
            octets = f.read()
        self.assertGreater(len(octets), 64)
        self.assertEqual(octets[4:8], b"ftyp")

    def test_premier_vocal_garde(self):
        self.poster(audio=audio())
        with self.rep().audio.open() as f:
            octets = f.read()
        self.assertGreater(len(octets), 64)
        self.assertEqual(octets[4:8], b"ftyp")

    def test_video_et_vocal_ensemble(self):
        self.poster(video=video(), audio=audio(), corps="Bonjour")
        r = self.rep()
        self.assertTrue(r.video and r.audio)
        self.assertEqual(r.corps, "Bonjour")

    def test_la_voute_recoit_la_reponse_avec_son_media(self):
        self.poster(video=video())
        self.assertTrue(self.voute.call_args.args[1].video)

    def test_disque_en_panne_aucune_reponse_fantome(self):
        with mock.patch("django.core.files.storage.FileSystemStorage._save", side_effect=OSError):
            with self.assertRaises(OSError):
                self.poster(video=video(), consent_profil="1")
        self.assertFalse(ReponseQDJ.objects.exists())


class ModifierTest(Base):
    def test_modifier_sans_renvoyer_le_media(self):
        self.poster(video=video(), vignette=image())
        self.poster(consent_profil="1")
        r = self.rep()
        self.assertTrue(r.video and r.thumbnail and r.consent_profil)

    def test_reponse_vide_toujours_refusee(self):
        r = self.poster()
        self.assertContains(r, "Écris ta réponse")
        self.assertFalse(ReponseQDJ.objects.exists())

    def test_nouvelle_video_ne_garde_pas_l_ancienne_vignette(self):
        self.poster(video=video(), vignette=image())
        self.poster(video=video("w.mp4"))
        self.assertFalse(self.rep().thumbnail)

    def test_message_dit_vrai(self):
        for champs, attendu in (({}, "Visible par toi seulement"), ({"consent_profil": "1"}, "Ta voix est au village")):
            r = self.client.post(URL, {"question_id": QID, "corps": "x", **champs}, follow=True)
            self.assertIn(attendu, " ".join(str(m) for m in r.context["messages"]))


class LimitesTest(Base):
    def test_video_trop_lourde_le_texte_reste(self):
        with mock.patch.object(medias, "VIDEO_MAX_MO", 0):
            r = self.poster(video=video(), corps="MON-TEXTE")
        self.assertContains(r, "Vidéo trop lourde")
        self.assertContains(r, "MON-TEXTE")
        self.assertFalse(ReponseQDJ.objects.exists())

    def test_vocal_trop_lourd(self):
        with mock.patch.object(medias, "AUDIO_MAX_MO", 0):
            self.assertContains(self.poster(audio=audio()), "trop lourd")
            r = self.client.post("/api/micro-ouvert/audio/", {"question_id": QID, "audio": audio()})
        self.assertEqual(r.status_code, 400)

    def test_media_vide_refuse(self):
        vide = lambda nom: SimpleUploadedFile(nom, b"")
        self.assertContains(self.poster(audio=vide("a.m4a")), "vocal est vide")
        self.assertContains(self.poster(video=vide("v.mp4")), "vidéo est vide")
        self.assertFalse(ReponseQDJ.objects.exists())

    def test_adresse_du_media_ne_se_devine_pas(self):
        self.poster(audio=audio("vocal.m4a"), video=video("moi.mp4"))
        r = self.rep()
        self.assertNotIn("vocal", r.audio.name)
        self.assertNotIn("moi", r.video.name)
        self.assertTrue(r.audio.name.endswith(".m4a"))

    def test_page_html_deguisee_refusee(self):
        self.assertContains(self.poster(video=video("v.html")), "Format de vidéo non accepté")
        self.assertContains(self.poster(audio=audio("a.html")), "Format non accepté")
        r = self.client.post("/api/micro-ouvert/audio/", {"question_id": QID, "audio": audio("a.html")})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(ReponseQDJ.objects.exists())

    def test_refus_garde_les_cases_decochees(self):
        r = self.client.post(URL, {"question_id": QID})
        self.assertNotRegex(r.content.decode(), r"<input[^>]*[^-a-z.]checked")

    def test_formulaire_affiche_la_limite_du_serveur(self):
        self.assertContains(self.client.get(URL), f'data-video-max="{medias.VIDEO_MAX_MO}"')

    def test_nginx_laisse_passer_ce_que_le_formulaire_promet(self):
        conf = (Path(settings.BASE_DIR) / "infrastructure/nginx/almanak-media.conf").read_text(encoding="utf-8")
        limite = int(conf.split("client_max_body_size ")[1].split("M")[0])
        self.assertGreater(limite, medias.VIDEO_MAX_MO + medias.AUDIO_MAX_MO + medias.VIGNETTE_MAX_MO)


class VignetteTest(Base):
    def test_vignette_reduite_en_jpeg(self):
        self.poster(video=video(), vignette=image())
        with self.rep().thumbnail.open() as f, Image.open(f) as img:
            self.assertEqual((img.format, img.size), ("JPEG", (720, 405)))

    def test_vignette_invalide_ne_bloque_pas_la_video(self):
        self.poster(video=video(), vignette=SimpleUploadedFile("v.jpg", b"<script>", content_type="image/jpeg"))
        self.assertTrue(self.rep().video)
        self.assertFalse(self.rep().thumbnail)

    def test_vignette_demesuree_ignoree(self):
        self.poster(video=video(), vignette=image((4000, 2000)))
        self.assertFalse(self.rep().thumbnail)

    def test_vignette_sans_video_ignoree(self):
        self.poster(corps="x", vignette=image())
        self.assertFalse(self.rep().thumbnail)

    def test_le_mur_ne_precharge_plus_la_video(self):
        self.poster(video=video(), vignette=image(), consent_profil="1")
        self.assertContains(self.client.get("/questions/"), self.rep().thumbnail.url)
