"""Tests automatisés PR #21 — Cercle d'accueil (« Ils t'attendaient »), Échos nuancés & Perles Micro Ouvert."""
import json
import struct
import tempfile
import wave

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from .accueil_alma import _construire_cloture_alma
from .consentements import enregistrer_consentement_publication
from .models import (
    Invitation,
    MotAccueilInvitation,
    Notification,
    ReponseQDJ,
    ResonanceMicroOuvert,
    UserProfile,
    Vouch,
)

MEDIA_TMP = tempfile.mkdtemp(prefix="almanak_pr21_media_")
MICRO_TMP = tempfile.mkdtemp(prefix="almanak_pr21_micro_")


def _user(username, prenom, *, role=UserProfile.MEMBER, village="Sainte-Émélie", is_staff=False):
    u = User.objects.create_user(
        username=username,
        email=f"{username}@village.test",
        password="MotDePasseValide123!",
        first_name=prenom,
        is_staff=is_staff,
    )
    p, _ = UserProfile.objects.get_or_create(user=u)
    p.role = role
    p.nom_artiste = prenom
    p.village = village
    p.save()
    return u


def _wav_test(nom="cercle.wav"):
    buf = tempfile.SpooledTemporaryFile()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(struct.pack("<4000h", *([0] * 4000)))
    buf.seek(0)
    return SimpleUploadedFile(nom, buf.read(), content_type="audio/wav")


@override_settings(
    MEDIA_ROOT=MEDIA_TMP,
    MICRO_OUVERT_ROOT=MICRO_TMP,
    MICRO_OUVERT_ACCEL_PREFIX="",
    MICRO_OUVERT_UI_SIMPLIFIEE=True,
    GEOCODAGE_ACTIF=False,
)
class CercleAccueilEtEchosMicroTest(TestCase):
    def test_cercle_accueil_pre_inscription_et_conversion_en_vouches_vivants(self):
        parrain = _user("yonathan_p", "Yonathan", village="Sainte-Émélie")
        amie = _user("ginette_p", "Ginette", village="Rawdon")
        inv = Invitation.objects.create(
            parrain=parrain,
            prenom="Rachel",
            village="St-Zéphirin",
            mot_accueil="Tellement content de t'accueillir ici !",
        )

        # 1. Ginette signe le Cercle d'accueil avec un mot, un vocal et des mots-clés
        self.client.force_login(amie)
        r_post = self.client.post(
            f"/inviter/cercle/{inv.jeton}/",
            {
                "lien": "Amie de longue date",
                "message": "Rachel a un humour lumineux qui rassemble tout le monde.",
                "mots_cles": json.dumps(["Humour", "Sagesse"]),
                "audio": _wav_test(),
            },
        )
        self.assertEqual(r_post.status_code, 302)
        mot = MotAccueilInvitation.objects.get(invitation=inv, auteur=amie)
        self.assertTrue(bool(mot.audio))
        # Le parrain a reçu une notification CERCLE_ACCUEIL
        self.assertTrue(
            Notification.objects.filter(user=parrain, type=Notification.CERCLE_ACCUEIL).exists()
        )

        # 2. Rachel (non connectée) ouvre son lien /inscription/<jeton>/ : elle voit « Rachel, ils t'attendaient ! »
        self.client.logout()
        r_get = self.client.get(f"/inscription/{inv.jeton}/")
        self.assertEqual(r_get.status_code, 200)
        self.assertContains(r_get, "Rachel, ils t'attendaient")
        self.assertContains(r_get, "humour lumineux")
        self.assertContains(r_get, mot.audio_url)
        # Le vocal du cercle est écoutable avant inscription via le jeton valide
        self.assertEqual(self.client.get(mot.audio_url).status_code, 200)

        # 3. Rachel valide son inscription → Ginette + Yonathan deviennent automatiquement ses garants Vouch !
        r_ins = self.client.post(
            f"/inscription/{inv.jeton}/",
            {
                "prenom": "Rachel",
                "village": "St-Zéphirin",
                "courriel": "rachel@village.test",
            },
        )
        self.assertEqual(r_ins.status_code, 302)
        rachel = User.objects.get(email="rachel@village.test")
        vouch_ginette = Vouch.objects.get(source=amie, cible=rachel)
        self.assertEqual(vouch_ginette.lien, "Amie de longue date")
        self.assertIn("humour lumineux", vouch_ginette.message)
        self.assertEqual(vouch_ginette.mots_cles, ["Humour", "Sagesse"])
        self.assertTrue(bool(vouch_ginette.audio))
        # Le parrain qui avait écrit mot_accueil est aussi converti en Vouch
        self.assertTrue(Vouch.objects.filter(source=parrain, cible=rachel).exists())
        # Ginette a été notifiée de l'arrivée de Rachel
        self.assertTrue(
            Notification.objects.filter(user=amie, type=Notification.CERCLE_ACCUEIL).exists()
        )

        # 4. Après inscription, le média du cercle n'est plus accessible à un tiers anonyme (404)
        self.client.logout()
        self.assertEqual(self.client.get(mot.audio_url).status_code, 404)

    def test_alerte_premiere_voix_echos_nuances_pepite_et_perles_api(self):
        garant = _user("steve_g", "Steve", village="Sainte-Émélie")
        admin = _user("chef_a", "Chef", role=UserProfile.ADMIN, is_staff=True)
        nouveau = _user("nadia_n", "Nadia", role=UserProfile.COLLABORATEUR, village="Sutton")
        nouveau.profile.parrain = garant
        nouveau.profile.save(update_fields=["parrain"])
        Vouch.objects.create(source=garant, cible=nouveau, message="Super voisine")
        enregistrer_consentement_publication(nouveau, accorde=True)

        # 1. Première voix publique de Nadia sur /questions/repondre/ → alerte envoyée à son garant Steve
        self.client.force_login(nouveau)
        r_rep = self.client.post(
            "/questions/repondre/",
            {
                "question_id": "ici",
                "corps": "Ce qui me garde ici, c'est l'humour tranquille de nos voisins et les jardins partagés.",
                "citation": "L'humour tranquille de nos voisins et les jardins partagés.",
                "consent_profil": "1",
                "consent_accueil": "1",
            },
        )
        self.assertEqual(r_rep.status_code, 302)
        rep = ReponseQDJ.objects.get(user=nouveau, question_id="ici")
        self.assertTrue(
            Notification.objects.filter(
                user=garant, type=Notification.ECHO_MICRO, texte__icontains="première fois"
            ).exists()
        )

        # 2. Steve réagit avec nuance "humour" + un court mot → Nadia reçoit une notif dédiée
        self.client.force_login(garant)
        r_echo = self.client.post(
            "/api/micro-ouvert/reagir/",
            data=json.dumps({
                "reponse_id": rep.pk,
                "action": "resonance",
                "nuance": "humour",
                "mot": "Tu m'as fait sourire dès le matin !",
            }),
            content_type="application/json",
        )
        self.assertEqual(r_echo.status_code, 200)
        d_echo = r_echo.json()
        self.assertEqual(d_echo["nuance"], "humour")
        self.assertEqual(d_echo["nuances"]["humour"], 1)

        notif_nadia = Notification.objects.filter(user=nouveau, type=Notification.ECHO_MICRO).first()
        self.assertIsNotNone(notif_nadia)
        self.assertIn("humour", notif_nadia.texte)
        self.assertIn("sourire", notif_nadia.texte)

        # 3. Épingle « ✨ Pépite » : refusée aux membres simples (403), autorisée aux admins (200)
        r_pep_refus = self.client.post(f"/api/micro-ouvert/{rep.pk}/pepite/")
        self.assertEqual(r_pep_refus.status_code, 403)

        self.client.force_login(admin)
        r_pep_ok = self.client.post(f"/api/micro-ouvert/{rep.pk}/pepite/")
        self.assertEqual(r_pep_ok.status_code, 200)
        self.assertTrue(r_pep_ok.json()["est_pepite"])

        # 4. API publique /api/micro-ouvert/accueil/ expose perles, nuances, nouvelle_voix et echos_publics (Loi 25)
        self.client.logout()
        d_acc = self.client.get("/api/micro-ouvert/accueil/").json()
        self.assertTrue(len(d_acc["perles"]) >= 1)
        perle = d_acc["perles"][0]
        self.assertEqual(perle["username"], "nadia_n")
        self.assertTrue(perle["est_pepite"])
        self.assertTrue(perle["nouvelle_voix"])
        self.assertEqual(perle["nuances"]["humour"], 1)
        self.assertEqual(perle["echos_publics"][0]["auteur"], "Steve")
        self.assertNotIn("@village.test", json.dumps(d_acc))

    def test_cloture_alma_met_en_valeur_phrase_etincelle(self):
        membre = _user("hugo_et", "Hugo", village="Rawdon")
        membre.profile.offre_culturelle = "Je construis des serres solaires avec les jeunes du village."
        membre.profile.save(update_fields=["offre_culturelle"])
        texte = _construire_cloture_alma(membre, membre.profile, [])
        self.assertIn("serres solaires", texte)
        self.assertIn("Micro Ouvert", texte)
