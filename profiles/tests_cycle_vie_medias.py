"""Tests du cycle de vie transactionnel des médias privés Micro Ouvert (Vague 3.2 / CONS-03).

Couvre les 10 exigences de validation :
1. Remplacement réussi d'une vidéo (ancien supprimé après commit, nouveau conservé).
2. Remplacement réussi d'un audio (repondre_qdj et api_audio_upload).
3. Remplacement réussi d'une miniature (remplacement et effacement sans vignette).
4. Échec de sauvegarde en base (ancien intact, nouveau nettoyé, zéro orphelin).
5. Échec de stockage (panne totale ou partielle multi-fichiers : ancien intact, zéro orphelin).
6. Rollback de transaction (ancien préservé, nouveau nettoyé ; rollback d'une suppression).
7. Suppression d'une ReponseQDJ (et suppression en cascade d'un utilisateur).
8. Fichier déjà absent sur disque (idempotent, aucune erreur) + erreur suppression stockage.
9. Fichier encore référencé ailleurs (jamais supprimé tant qu'une référence existe).
10. Conservation intégrale des fichiers appartenant à la voûte Nextcloud.
"""
import io
import logging
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, transaction
from django.test import TransactionTestCase, override_settings
from PIL import Image

from . import medias_prives
from .fixtures_medias_test import upload_audio_valide, upload_video_valide
from .models import QUESTIONS_QDJ, ReponseQDJ, UserProfile

QID_1 = QUESTIONS_QDJ[0]["id"]
QID_2 = QUESTIONS_QDJ[1]["id"]
URL_REPONDRE = "/questions/repondre/"
URL_API_AUDIO = "/api/micro-ouvert/audio/"

_COULEURS_PAR_ETIQUETTE = {
    b"VIDEO-ORIGINALE": "green",
    b"VIDEO-NOUVELLE": "blue",
    b"V1": "green",
    b"V2": "blue",
    b"V1-SAINE": "green",
    b"V2-ECHEC": "red",
    b"V2-PARTIELLE": "yellow",
    b"V1-COMMIT": "green",
    b"V-SUPPR": "green",
    b"V-CASCADE": "green",
    b"PARTAGE-VIDEO": "green",
    b"NOUVELLE-VIDEO-REP1": "blue",
    b"VIDEO-POUR-VOUTE-1": "green",
    b"VIDEO-POUR-VOUTE-2": "blue",
}

_FREQS_PAR_ETIQUETTE = {
    b"AUDIO-1": 440,
    b"AUDIO-2": 660,
    b"VOCAL-API-1": 440,
    b"VOCAL-API-2": 880,
    b"A1": 440,
    b"A1-SAIN": 440,
    b"A2-ECHEC": 880,
    b"A2-PANNE": 880,
    b"A1-INTACT": 440,
    b"A2-KO": 880,
    b"A-SUPPR": 440,
    b"A-CASCADE": 440,
    b"PARTAGE-AUDIO": 440,
}


def _video(contenu=b"VIDEO-V1", nom="clip.mp4"):
    return upload_video_valide(nom=nom, couleur=_COULEURS_PAR_ETIQUETTE.get(contenu, "green"))


def _audio(contenu=b"AUDIO-A1", nom="vocal.m4a"):
    return upload_audio_valide(nom=nom, fmt="m4a", freq=_FREQS_PAR_ETIQUETTE.get(contenu, 440))


def _vignette(couleur="green", nom="vignette.jpg"):
    buf = io.BytesIO()
    Image.new("RGB", (320, 180), couleur).save(buf, "JPEG")
    return SimpleUploadedFile(nom, buf.getvalue(), content_type="image/jpeg")


def _fichiers_dans(racine):
    """Retourne l'ensemble des chemins POSIX relatifs de tous les fichiers sous racine."""
    base = Path(racine)
    if not base.exists():
        return set()
    return {
        p.relative_to(base).as_posix()
        for p in base.rglob("*")
        if p.is_file()
    }


class CycleVieMediasTest(TransactionTestCase):
    """Vérifie le cycle de vie des médias privés avec de vrais commits/rollbacks SQL."""

    def setUp(self):
        self.dossier_prive = Path(tempfile.mkdtemp(prefix="micro_ouvert_cv_"))
        self.dossier_media = Path(tempfile.mkdtemp(prefix="media_cv_"))
        self.dossier_voute = Path(tempfile.mkdtemp(prefix="voute_cv_"))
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
        self.mock_voute = self._patcher_voute.start()
        self.addCleanup(self._patcher_voute.stop)
        self._patch("profiles.views._ecrire_alma_contexte")
        self._patch("config.twenty.synchroniser_pionnier")

        self.user = User.objects.create_user("camille", password="motdepasse-123")
        UserProfile.objects.create(user=self.user, nom_artiste="Camille")
        self.autre = User.objects.create_user("leo", password="motdepasse-123")
        UserProfile.objects.create(user=self.autre, nom_artiste="Léo")
        self.client.force_login(self.user)

    def _patch(self, cible, **kwargs):
        p = mock.patch(cible, **kwargs)
        m = p.start()
        self.addCleanup(p.stop)
        return m

    def _poster(self, qid=QID_1, **champs):
        return self.client.post(URL_REPONDRE, {"question_id": qid, **champs})

    def _rep(self, user=None, qid=QID_1):
        return ReponseQDJ.objects.get(user=user or self.user, question_id=qid)

    # ── 1. Remplacement réussi d'une vidéo ───────────────────────────────────

    def test_01_remplacement_reussi_video(self):
        r1 = self._poster(video=_video(b"VIDEO-ORIGINALE"))
        self.assertEqual(r1.status_code, 302)
        ancien_nom = self._rep().video.name
        ancien_chemin = self.dossier_prive / ancien_nom
        self.assertTrue(ancien_chemin.is_file())
        anciens_octets = ancien_chemin.read_bytes()

        r2 = self._poster(video=_video(b"VIDEO-NOUVELLE", "nouvelle.mp4"))
        self.assertEqual(r2.status_code, 302)
        rep = self._rep()
        nouveau_nom = rep.video.name
        nouveau_chemin = self.dossier_prive / nouveau_nom

        self.assertNotEqual(nouveau_nom, ancien_nom)
        self.assertFalse(ancien_chemin.exists(), "L'ancienne vidéo doit être supprimée après commit.")
        self.assertTrue(nouveau_chemin.is_file())
        self.assertNotEqual(nouveau_chemin.read_bytes(), anciens_octets)
        self.assertEqual(_fichiers_dans(self.dossier_prive), {nouveau_nom})

    # ── 2. Remplacement réussi d'un audio ────────────────────────────────────

    def test_02_remplacement_reussi_audio_repondre_qdj(self):
        self._poster(audio=_audio(b"AUDIO-1"))
        ancien_nom = self._rep().audio.name
        anciens_octets = (self.dossier_prive / ancien_nom).read_bytes()
        self.assertTrue((self.dossier_prive / ancien_nom).is_file())

        self._poster(audio=_audio(b"AUDIO-2", "vocal2.m4a"))
        nouveau_nom = self._rep().audio.name

        self.assertNotEqual(nouveau_nom, ancien_nom)
        self.assertFalse((self.dossier_prive / ancien_nom).exists())
        self.assertNotEqual((self.dossier_prive / nouveau_nom).read_bytes(), anciens_octets)
        self.assertEqual(_fichiers_dans(self.dossier_prive), {nouveau_nom})

    def test_02b_remplacement_reussi_audio_api(self):
        r1 = self.client.post(URL_API_AUDIO, {"question_id": QID_1, "audio": _audio(b"VOCAL-API-1")})
        self.assertEqual(r1.status_code, 200)
        ancien_nom = self._rep().audio.name
        anciens_octets = (self.dossier_prive / ancien_nom).read_bytes()
        self.assertTrue((self.dossier_prive / ancien_nom).is_file())

        r2 = self.client.post(
            URL_API_AUDIO,
            {"question_id": QID_1, "audio": _audio(b"VOCAL-API-2", "v2.m4a"), "consent_profil": "1"},
        )
        self.assertEqual(r2.status_code, 200)
        rep = self._rep()
        nouveau_nom = rep.audio.name

        self.assertNotEqual(nouveau_nom, ancien_nom)
        self.assertFalse((self.dossier_prive / ancien_nom).exists())
        self.assertNotEqual((self.dossier_prive / nouveau_nom).read_bytes(), anciens_octets)
        self.assertTrue(rep.consent_profil)
        self.assertFalse(rep.consent_accueil)
        self.assertEqual(_fichiers_dans(self.dossier_prive), {nouveau_nom})

    # ── 3. Remplacement réussi d'une miniature ───────────────────────────────

    def test_03_remplacement_reussi_miniature(self):
        self._poster(video=_video(b"V1"), vignette=_vignette("red"))
        rep1 = self._rep()
        ancienne_video = rep1.video.name
        ancienne_vignette = rep1.thumbnail.name
        self.assertTrue((self.dossier_prive / ancienne_vignette).is_file())

        self._poster(video=_video(b"V2"), vignette=_vignette("blue"))
        rep2 = self._rep()
        nouvelle_video = rep2.video.name
        nouvelle_vignette = rep2.thumbnail.name

        self.assertNotEqual(nouvelle_vignette, ancienne_vignette)
        self.assertFalse((self.dossier_prive / ancienne_video).exists())
        self.assertFalse((self.dossier_prive / ancienne_vignette).exists())
        self.assertTrue((self.dossier_prive / nouvelle_vignette).is_file())
        self.assertEqual(_fichiers_dans(self.dossier_prive), {nouvelle_video, nouvelle_vignette})

    def test_03b_nouvelle_video_sans_vignette_supprime_ancienne_miniature(self):
        self._poster(video=_video(b"V1"), vignette=_vignette("green"))
        rep1 = self._rep()
        ancienne_video = rep1.video.name
        ancienne_vignette = rep1.thumbnail.name

        self._poster(video=_video(b"V2"))
        rep2 = self._rep()

        self.assertFalse(rep2.thumbnail)
        self.assertFalse((self.dossier_prive / ancienne_video).exists())
        self.assertFalse(
            (self.dossier_prive / ancienne_vignette).exists(),
            "L'ancienne miniature vidée doit être supprimée après commit.",
        )
        self.assertEqual(_fichiers_dans(self.dossier_prive), {rep2.video.name})

    # ── 4. Échec de sauvegarde en base ───────────────────────────────────────

    def test_04_echec_sauvegarde_base_preserve_ancien_et_nettoie_nouveau(self):
        self._poster(video=_video(b"V1-SAINE"), vignette=_vignette("green"))
        rep_initial = self._rep()
        ancienne_video = rep_initial.video.name
        ancienne_vignette = rep_initial.thumbnail.name
        octets_v1 = (self.dossier_prive / ancienne_video).read_bytes()
        fichiers_avant = _fichiers_dans(self.dossier_prive)

        with mock.patch.object(ReponseQDJ, "save", side_effect=DatabaseError("panne base")):
            with self.assertRaises(DatabaseError):
                self._poster(video=_video(b"V2-ECHEC"), vignette=_vignette("yellow"))

        rep_apres = self._rep()
        self.assertEqual(rep_apres.video.name, ancienne_video)
        self.assertEqual(rep_apres.thumbnail.name, ancienne_vignette)
        self.assertEqual((self.dossier_prive / ancienne_video).read_bytes(), octets_v1)
        self.assertTrue((self.dossier_prive / ancienne_vignette).is_file())
        self.assertEqual(
            _fichiers_dans(self.dossier_prive),
            fichiers_avant,
            "Aucun fichier orphelin ne doit rester après un échec DB.",
        )

    def test_04b_echec_sauvegarde_base_api_audio(self):
        r1 = self.client.post(URL_API_AUDIO, {"question_id": QID_1, "audio": _audio(b"A1-SAIN")})
        self.assertEqual(r1.status_code, 200)
        ancien_audio = self._rep().audio.name
        octets_a1 = (self.dossier_prive / ancien_audio).read_bytes()

        with self.assertLogs("profiles.views", level=logging.ERROR):
            with mock.patch.object(ReponseQDJ, "save", side_effect=DatabaseError("panne base")):
                r2 = self.client.post(
                    URL_API_AUDIO, {"question_id": QID_1, "audio": _audio(b"A2-ECHEC")}
                )

        self.assertEqual(r2.status_code, 500)
        self.assertEqual(self._rep().audio.name, ancien_audio)
        self.assertEqual((self.dossier_prive / ancien_audio).read_bytes(), octets_a1)
        self.assertEqual(_fichiers_dans(self.dossier_prive), {ancien_audio})

    # ── 5. Échec de stockage ─────────────────────────────────────────────────

    def test_05_echec_stockage_partiel_preserve_ancien_et_nettoie_orphelins(self):
        self._poster(video=_video(b"V1"), audio=_audio(b"A1"))
        rep_initial = self._rep()
        ancienne_video = rep_initial.video.name
        ancien_audio = rep_initial.audio.name
        octets_v1 = (self.dossier_prive / ancienne_video).read_bytes()
        octets_a1 = (self.dossier_prive / ancien_audio).read_bytes()
        fichiers_avant = _fichiers_dans(self.dossier_prive)

        vrai_save = FileSystemStorage._save
        appels = {"n": 0}

        def save_panne_au_second(storage_self, name, content):
            appels["n"] += 1
            if appels["n"] == 2:
                raise OSError("disque plein sur le deuxième fichier")
            return vrai_save(storage_self, name, content)

        with mock.patch.object(FileSystemStorage, "_save", autospec=True, side_effect=save_panne_au_second):
            with self.assertRaises(OSError):
                self._poster(video=_video(b"V2-PARTIELLE"), audio=_audio(b"A2-PANNE"))

        rep_apres = self._rep()
        self.assertEqual(rep_apres.video.name, ancienne_video)
        self.assertEqual(rep_apres.audio.name, ancien_audio)
        self.assertEqual((self.dossier_prive / ancienne_video).read_bytes(), octets_v1)
        self.assertEqual((self.dossier_prive / ancien_audio).read_bytes(), octets_a1)
        self.assertEqual(
            _fichiers_dans(self.dossier_prive),
            fichiers_avant,
            "Le premier fichier écrit avant la panne du second doit être nettoyé.",
        )

    def test_05b_echec_stockage_api_audio_preserve_ancien(self):
        self.client.post(URL_API_AUDIO, {"question_id": QID_1, "audio": _audio(b"A1-INTACT")})
        ancien_audio = self._rep().audio.name
        octets_a1 = (self.dossier_prive / ancien_audio).read_bytes()

        with self.assertLogs("profiles.views", level=logging.ERROR):
            with mock.patch.object(FileSystemStorage, "_save", side_effect=OSError("disque KO")):
                r = self.client.post(
                    URL_API_AUDIO, {"question_id": QID_1, "audio": _audio(b"A2-KO")}
                )

        self.assertEqual(r.status_code, 500)
        self.assertEqual(self._rep().audio.name, ancien_audio)
        self.assertEqual((self.dossier_prive / ancien_audio).read_bytes(), octets_a1)
        self.assertEqual(_fichiers_dans(self.dossier_prive), {ancien_audio})

    # ── 6. Rollback de transaction ───────────────────────────────────────────

    def test_06_rollback_transaction_preserve_ancien_et_nettoie_nouveau(self):
        self._poster(video=_video(b"V1-COMMIT"), vignette=_vignette("green"))
        rep = self._rep()
        ancienne_video = rep.video.name
        ancienne_vignette = rep.thumbnail.name
        octets_v1 = (self.dossier_prive / ancienne_video).read_bytes()
        fichiers_avant = _fichiers_dans(self.dossier_prive)

        nouveaux_pendant_tx = {}
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                nouveaux_pendant_tx = medias_prives.remplacer_medias_reponse(
                    rep,
                    {
                        "video": ContentFile(b"V2-ROLLBACK", name="v2_rb.mp4"),
                        "thumbnail": _vignette("red", "rb.jpg"),
                    },
                )
                # Avant commit, l'ancien média ne doit JAMAIS être supprimé.
                self.assertTrue((self.dossier_prive / ancienne_video).is_file())
                self.assertTrue((self.dossier_prive / ancienne_vignette).is_file())
                # Les nouveaux fichiers existent temporairement pendant la transaction.
                self.assertTrue((self.dossier_prive / nouveaux_pendant_tx["video"]).is_file())
                self.assertTrue((self.dossier_prive / nouveaux_pendant_tx["thumbnail"]).is_file())
                raise RuntimeError("annulation volontaire de la transaction")

        rep_apres = self._rep()
        self.assertEqual(rep_apres.video.name, ancienne_video)
        self.assertEqual(rep_apres.thumbnail.name, ancienne_vignette)
        self.assertEqual((self.dossier_prive / ancienne_video).read_bytes(), octets_v1)
        self.assertTrue((self.dossier_prive / ancienne_vignette).is_file())
        self.assertFalse((self.dossier_prive / nouveaux_pendant_tx["video"]).exists())
        self.assertFalse((self.dossier_prive / nouveaux_pendant_tx["thumbnail"]).exists())
        self.assertEqual(_fichiers_dans(self.dossier_prive), fichiers_avant)

    def test_06b_rollback_suppression_reponse_preserve_fichiers(self):
        self._poster(video=_video(b"V1"), audio=_audio(b"A1"), vignette=_vignette("blue"))
        rep = self._rep()
        rep_id = rep.pk
        fichiers_avant = _fichiers_dans(self.dossier_prive)
        self.assertEqual(len(fichiers_avant), 3)

        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                rep.delete()
                # Même après delete() en SQL, rien ne doit être effacé du disque avant commit.
                self.assertEqual(_fichiers_dans(self.dossier_prive), fichiers_avant)
                raise RuntimeError("rollback suppression")

        self.assertTrue(ReponseQDJ.objects.filter(pk=rep_id).exists())
        self.assertEqual(_fichiers_dans(self.dossier_prive), fichiers_avant)

    # ── 7. Suppression d'une ReponseQDJ ──────────────────────────────────────

    def test_07_suppression_reponse_qdj_supprime_medias_apres_commit(self):
        self._poster(video=_video(b"V-SUPPR"), audio=_audio(b"A-SUPPR"), vignette=_vignette("green"))
        rep = self._rep()
        chemins = [
            self.dossier_prive / rep.video.name,
            self.dossier_prive / rep.audio.name,
            self.dossier_prive / rep.thumbnail.name,
        ]
        for c in chemins:
            self.assertTrue(c.is_file())

        rep.delete()

        self.assertFalse(ReponseQDJ.objects.filter(pk=rep.pk).exists())
        for c in chemins:
            self.assertFalse(c.exists(), f"{c} aurait dû être supprimé après suppression de ReponseQDJ.")
        self.assertEqual(_fichiers_dans(self.dossier_prive), set())

    def test_07b_suppression_utilisateur_cascade_supprime_medias(self):
        self._poster(video=_video(b"V-CASCADE"), audio=_audio(b"A-CASCADE"))
        self.assertEqual(len(_fichiers_dans(self.dossier_prive)), 2)

        self.user.delete()

        self.assertEqual(ReponseQDJ.objects.filter(user_id=self.user.pk).count(), 0)
        self.assertEqual(_fichiers_dans(self.dossier_prive), set())

    # ── 8. Fichier déjà absent sur disque + résilience erreurs stockage ──────

    def test_08_fichier_deja_absent_idempotent_sans_erreur(self):
        self._poster(video=_video(b"V1"), audio=_audio(b"A1"))
        rep = self._rep()
        nom_v1 = rep.video.name
        nom_a1 = rep.audio.name

        # Supprimer manuellement V1 du disque avant le remplacement.
        (self.dossier_prive / nom_v1).unlink()
        self.assertFalse((self.dossier_prive / nom_v1).exists())

        # Le remplacement doit réussir sans erreur malgré l'absence de V1.
        r = self._poster(video=_video(b"V2"))
        self.assertEqual(r.status_code, 302)
        rep = self._rep()
        nom_v2 = rep.video.name
        self.assertTrue((self.dossier_prive / nom_v2).is_file())

        # Supprimer manuellement V2 et A1 du disque avant rep.delete().
        (self.dossier_prive / nom_v2).unlink()
        (self.dossier_prive / nom_a1).unlink()
        rep.delete()
        self.assertFalse(ReponseQDJ.objects.filter(pk=rep.pk).exists())

        # Appels répétés à la fonction de suppression : strictement idempotents.
        self.assertFalse(medias_prives.supprimer_fichier_prive_si_inutilise(nom_v1))
        self.assertFalse(medias_prives.supprimer_fichier_prive_si_inutilise(nom_v2))
        self.assertFalse(medias_prives.supprimer_fichier_prive_si_inutilise(""))

    def test_08b_erreur_suppression_stockage_non_bloquante(self):
        self._poster(video=_video(b"V1"))
        rep = self._rep()
        nom_v1 = rep.video.name

        with self.assertLogs("profiles.medias_prives", level=logging.ERROR):
            with mock.patch.object(FileSystemStorage, "delete", side_effect=PermissionError("verrouillé")):
                r = self._poster(video=_video(b"V2"))

        self.assertEqual(r.status_code, 302)
        rep_apres = self._rep()
        self.assertNotEqual(rep_apres.video.name, nom_v1)
        self.assertTrue((self.dossier_prive / rep_apres.video.name).is_file())

    # ── 9. Fichier encore référencé ailleurs ─────────────────────────────────

    def test_09_fichier_encore_reference_ailleurs_jamais_supprime(self):
        self._poster(qid=QID_1, video=_video(b"PARTAGE-VIDEO"), audio=_audio(b"PARTAGE-AUDIO"))
        rep1 = self._rep(self.user, QID_1)
        video_partagee = rep1.video.name
        audio_partage = rep1.audio.name

        # Une seconde réponse référence explicitement les mêmes fichiers relatifs.
        rep2 = ReponseQDJ.objects.create(
            user=self.autre,
            question_id=QID_2,
            question_texte="Question 2",
            video=video_partagee,
            audio=audio_partage,
            publie=True,
        )

        # 1) Remplacer la vidéo de rep1 ne doit PAS supprimer video_partagee.
        self._poster(qid=QID_1, video=_video(b"NOUVELLE-VIDEO-REP1"))
        self.assertTrue(
            (self.dossier_prive / video_partagee).is_file(),
            "Le fichier encore référencé par rep2 ne doit jamais être supprimé lors du remplacement.",
        )

        # 2) Supprimer rep1 ne doit PAS supprimer audio_partage (encore référencé par rep2).
        rep1_maj = self._rep(self.user, QID_1)
        nouvelle_video_rep1 = rep1_maj.video.name
        rep1_maj.delete()
        self.assertFalse((self.dossier_prive / nouvelle_video_rep1).exists())
        self.assertTrue(
            (self.dossier_prive / audio_partage).is_file(),
            "L'audio encore référencé par rep2 ne doit pas être supprimé.",
        )
        self.assertTrue((self.dossier_prive / video_partagee).is_file())

        # 3) Supprimer la dernière référence (rep2) libère enfin les deux fichiers.
        rep2.delete()
        self.assertFalse((self.dossier_prive / video_partagee).exists())
        self.assertFalse((self.dossier_prive / audio_partage).exists())
        self.assertEqual(_fichiers_dans(self.dossier_prive), set())

    # ── 10. Conservation des fichiers appartenant à la voûte ─────────────────

    def test_10_conservation_fichiers_voute_nextcloud(self):
        # Réactiver le vrai _ecrire_qdj_dans_voute et simuler VouteAdapter sur dossier_voute.
        self._patcher_voute.stop()
        profil = self.user.profile
        profil.nc_username = "camille"
        profil.voute_initialisee = True
        profil.save(update_fields=["nc_username", "voute_initialisee"])

        appels_voute = []
        dossier_voute = self.dossier_voute

        class FauxVouteAdapter:
            def __init__(self, p):
                self.profile = p

            def creer_dossier(self, chemin):
                appels_voute.append(("creer_dossier", chemin))
                (dossier_voute / chemin).mkdir(parents=True, exist_ok=True)
                return True

            def deposer(self, chemin, contenu, mime):
                appels_voute.append(("deposer", chemin))
                cible = dossier_voute / chemin
                cible.parent.mkdir(parents=True, exist_ok=True)
                donnees = contenu.read() if hasattr(contenu, "read") else contenu
                cible.write_bytes(donnees)
                return True

            def ecrire(self, chemin, contenu):
                appels_voute.append(("ecrire", chemin))
                cible = dossier_voute / chemin
                cible.parent.mkdir(parents=True, exist_ok=True)
                cible.write_text(contenu, encoding="utf-8")
                return True

            def supprimer(self, *args, **kwargs):
                appels_voute.append(("supprimer", args))
                raise AssertionError("La voûte ne doit jamais être supprimée par le cycle de vie local.")

            def delete(self, *args, **kwargs):
                appels_voute.append(("delete", args))
                raise AssertionError("La voûte ne doit jamais être supprimée par le cycle de vie local.")

        with mock.patch("profiles.views.VouteAdapter", FauxVouteAdapter):
            # 1) Dépôt initial -> copie dans la voûte.
            r1 = self._poster(video=_video(b"VIDEO-POUR-VOUTE-1"))
            self.assertEqual(r1.status_code, 302)
            fichiers_voute_apres_depot = _fichiers_dans(dossier_voute)
            self.assertTrue(
                any(f.endswith(".mp4") for f in fichiers_voute_apres_depot),
                "La vidéo doit avoir été copiée dans la voûte simulée.",
            )
            self.assertTrue(any(f.endswith(".md") for f in fichiers_voute_apres_depot))

            # Enregistrer un fichier archive distinct déjà présent dans la voûte.
            archive_voute = dossier_voute / "Almanak/Questions du jour/videos/archive-intouchable.mp4"
            archive_voute.write_bytes(b"ARCHIVE-VOUTE")

            # 2) Remplacement de la vidéo locale : l'ancien fichier privé est supprimé, la voûte reste intacte.
            ancien_prive = self._rep().video.name
            r2 = self._poster(video=_video(b"VIDEO-POUR-VOUTE-2"))
            self.assertEqual(r2.status_code, 302)
            self.assertFalse((self.dossier_prive / ancien_prive).exists())
            self.assertTrue(archive_voute.is_file())
            self.assertEqual(archive_voute.read_bytes(), b"ARCHIVE-VOUTE")

            # 3) Suppression de la ReponseQDJ : le fichier privé est supprimé, aucun appel voûte, voûte intacte.
            nb_appels_avant_delete = len(appels_voute)
            self._rep().delete()
            self.assertEqual(len(appels_voute), nb_appels_avant_delete)
            self.assertEqual(_fichiers_dans(self.dossier_prive), set())
            self.assertTrue(archive_voute.is_file())
            self.assertTrue(_fichiers_dans(dossier_voute) >= fichiers_voute_apres_depot)
            self.assertFalse(any(op in ("supprimer", "delete") for op, _ in appels_voute))

        # 4) Garde-fou chemin : supprimer_fichier_prive_si_inutilise refuse tout chemin hors MICRO_OUVERT_ROOT
        #    (y compris un fichier legacy dans MEDIA_ROOT ou une traversée vers la voûte).
        fichier_legacy = self.dossier_media / "qdj/videos/legacy.mp4"
        fichier_legacy.parent.mkdir(parents=True, exist_ok=True)
        fichier_legacy.write_bytes(b"LEGACY-PROD")
        self.assertFalse(medias_prives.supprimer_fichier_prive_si_inutilise("qdj/videos/legacy.mp4"))
        self.assertTrue(fichier_legacy.is_file())
        self.assertFalse(medias_prives.supprimer_fichier_prive_si_inutilise(str(archive_voute)))
        self.assertTrue(archive_voute.is_file())
