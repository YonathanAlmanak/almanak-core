"""Tests du flux continu compte privé (Almanak) ↔ vitrine publique (neovillage.org).

Vérifie :
1. Les 3 formats Micro Ouvert en mode simplifié : vidéo, vocal (son) et texte.
2. Le filtre d'accréditation sur /api/micro-ouvert/accueil/ :
   - pionnier (ou admin) -> synchronisé en continu ;
   - collaborateur sans garant (vouch) -> exclu de l'accueil neovillage.org ;
   - collaborateur ayant reçu un garant (vouch) -> synchronisé en continu ;
   - révocation du consentement Loi 25 -> dépublication immédiate ;
   - compte inactif ou en attente d'activation C1 -> jamais exposé.
3. Le pont visible dans le compte privé (/profil/) selon l'état d'accréditation.
4. L'exposition audio_url et accredite sur /api/portraits/.
"""
from datetime import timedelta
import tempfile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from .consentements import enregistrer_consentement_carte, enregistrer_consentement_publication
from .models import (
    ConsentementPublication,
    JetonActivationProfil,
    QuestionVedette,
    ReponseQDJ,
    ResonanceMicroOuvert,
    UserProfile,
    Vouch,
)

MEDIA_TMP = tempfile.mkdtemp(prefix="almanak_flux_pub_")
MICRO_TMP = tempfile.mkdtemp(prefix="almanak_flux_priv_")


def _creer_utilisateur(username, prenom, village, *, role=UserProfile.MEMBER, consent_pub=True):
    user = User.objects.create_user(
        username=username,
        email=f"{username}@exemple.ca",
        password="MotDePasseRobuste!2026",
        first_name=prenom,
    )
    profile, _ = UserProfile.objects.get_or_create(user=user)
    profile.role = role
    profile.nom_artiste = prenom
    profile.village = village
    profile.bio_courte = f"Présent à {village}."
    profile.onboarding_etape = 3
    profile.save()
    if consent_pub:
        enregistrer_consentement_publication(
            user,
            accorde=True,
            source=ConsentementPublication.SOURCE_INSCRIPTION,
        )
    return user, profile


@override_settings(
    MICRO_OUVERT_UI_SIMPLIFIEE=True,
    MEDIA_ROOT=MEDIA_TMP,
    MICRO_OUVERT_MEDIA_ROOT=MICRO_TMP,
)
class FluxPrivePublicMicroOuvertTest(TestCase):
    def setUp(self):
        self.pionnier, self.p_pionnier = _creer_utilisateur(
            "yonathan_p", "Yonathan", "Sainte-Émélie-de-l'Énergie", role=UserProfile.MEMBER
        )
        self.collab, self.p_collab = _creer_utilisateur(
            "sophie_c", "Sophie", "Ripon", role=UserProfile.COLLABORATEUR
        )

    def test_trois_formats_ouverts_et_publication_texte_seul(self):
        self.client.force_login(self.pionnier)

        # Le paramètre ?mode=texte ouvre directement l'onglet Texte
        r_get = self.client.get("/questions/repondre/?q=ici&mode=texte")
        self.assertEqual(r_get.status_code, 200)
        self.assertContains(r_get, 'data-mode="texte"')
        self.assertContains(r_get, 'data-panneau="video"')
        self.assertContains(r_get, 'data-panneau="vocal"')
        self.assertContains(r_get, 'data-panneau="texte"')
        self.assertContains(r_get, "Contributeur accrédité")

        # Publication d'une réponse texte seule synchronisée sur neovillage.org
        r_post = self.client.post("/questions/repondre/", {
            "question_id": "ici",
            "corps": "La forêt qui respire autour du village et les voisins qui s'entraident.",
            "citation": "La forêt et l'entraide des voisins.",
            "consent_profil": "1",
            "consent_accueil": "1",
        })
        self.assertRedirects(r_post, "/questions/merci/?q=ici", fetch_redirect_response=False)
        rep = ReponseQDJ.objects.get(user=self.pionnier, question_id="ici")
        self.assertEqual(rep.type_reponse(), "texte")
        self.assertEqual(rep.citation, "La forêt et l'entraide des voisins.")
        self.assertTrue(rep.consent_accueil)

        # Elle remonte immédiatement sur /api/micro-ouvert/accueil/ avec les métadonnées attendues
        data = self.client.get("/api/micro-ouvert/accueil/").json()
        items = {r["id"]: r for r in data["reponses"]}
        cle = f"{self.pionnier.username}-ici"
        self.assertIn(cle, items)
        self.assertEqual(items[cle]["type"], "texte")
        self.assertEqual(items[cle]["duree"], "Texte")
        self.assertTrue(items[cle]["accredite"])
        self.assertEqual(items[cle]["statut"], "pionnier")
        self.assertTrue(items[cle]["avatar_url"].startswith("data:image/svg+xml,"))

    def test_accreditation_collaborateur_exclu_puis_synchro_apres_vouch(self):
        # Collaborateur non accrédité : même avec consent_accueil=True, exclu de la vitrine continue
        rep_c = ReponseQDJ.objects.create(
            user=self.collab,
            question_id="matin",
            question_texte="Qu'est-ce qui te fait sortir du lit le matin ?",
            corps="Le pain chaud au marché du village.",
            citation="Le pain chaud du matin.",
            publie=True,
            consent_profil=True,
            consent_accueil=True,
        )
        # Avant vouch : absent de l'API publique d'accueil
        avant = self.client.get("/api/micro-ouvert/accueil/").json()["reponses"]
        self.assertEqual([r["username"] for r in avant], [])

        # Dans le compte privé du collaborateur : message clair d'attente de garant
        self.client.force_login(self.collab)
        r_profil_avant = self.client.get("/profil/")
        self.assertContains(r_profil_avant, "Nouveau membre")
        self.assertContains(r_profil_avant, "En attente d'accréditation")

        # Un pionnier accorde un garant (vouch) au collaborateur
        Vouch.objects.create(source=self.pionnier, cible=self.collab)

        # Après vouch : apparaît immédiatement en continu sur /api/micro-ouvert/accueil/
        apres = self.client.get("/api/micro-ouvert/accueil/").json()["reponses"]
        self.assertEqual(len(apres), 1)
        self.assertEqual(apres[0]["username"], self.collab.username)
        self.assertEqual(apres[0]["statut"], "collaborateur")
        self.assertTrue(apres[0]["accredite"])
        self.assertEqual(apres[0]["texte"], rep_c.corps)

        # Et dans son compte privé : bandeau accrédité + badge de synchro continue
        r_profil_apres = self.client.get("/profil/")
        self.assertContains(r_profil_apres, "Contributeur accrédité")
        self.assertContains(r_profil_apres, "En continu sur neovillage.org")

    def test_revocation_loi25_et_compte_inactif_depublient_immediatement(self):
        rep_audio = ReponseQDJ.objects.create(
            user=self.pionnier,
            question_id="medaille",
            question_texte="Quel voisin mérite une médaille, et pourquoi ?",
            corps="Jean-Luc pour le déneigement.",
            audio=SimpleUploadedFile("voix.mp3", b"ID3" + b"\x00" * 64, content_type="audio/mpeg"),
            publie=True,
            consent_profil=True,
            consent_accueil=True,
        )
        ResonanceMicroOuvert.objects.create(user=self.collab, reponse=rep_audio, type="resonance")

        data = self.client.get("/api/micro-ouvert/accueil/").json()
        self.assertEqual(len(data["reponses"]), 1)
        self.assertEqual(data["reponses"][0]["type"], "audio")
        self.assertIn("audio_url", data["reponses"][0])
        self.assertEqual(data["reponses"][0]["nb_resonances"], 1)

        # Révocation du consentement Loi 25 -> dépublication immédiate
        enregistrer_consentement_publication(
            self.pionnier,
            accorde=False,
            source=ConsentementPublication.SOURCE_MES_DROITS,
        )
        self.assertEqual(len(self.client.get("/api/micro-ouvert/accueil/").json()["reponses"]), 0)

        # Ré-autorisation puis compte en attente C1 -> reste masqué
        enregistrer_consentement_publication(
            self.pionnier,
            accorde=True,
            source=ConsentementPublication.SOURCE_MES_DROITS,
        )
        JetonActivationProfil.objects.create(
            user=self.pionnier,
            source_participant_cle="c1:yonathan-test",
            jeton_hash="a" * 64,
            expire_le=timezone.now() + timedelta(days=7),
        )
        self.assertEqual(len(self.client.get("/api/micro-ouvert/accueil/").json()["reponses"]), 0)

    def test_question_vedette_en_tete_et_api_portraits_audio_accredite(self):
        QuestionVedette.objects.create(
            question_id="projet",
            question_texte="Un projet qui te tient à cœur en ce moment ?",
            active=True,
        )
        enregistrer_consentement_carte(self.pionnier, accorde=True)
        self.p_pionnier.lat = 46.204
        self.p_pionnier.lon = -73.635
        self.p_pionnier.save(update_fields=["lat", "lon"])
        ReponseQDJ.objects.create(
            user=self.pionnier,
            question_id="projet",
            question_texte="Un projet qui te tient à cœur en ce moment ?",
            corps="Bâtir le marché coopératif.",
            audio=SimpleUploadedFile("proj.mp3", b"ID3" + b"\x00" * 64, content_type="audio/mpeg"),
            publie=True,
            consent_profil=True,
            consent_accueil=True,
        )

        micro = self.client.get("/api/micro-ouvert/accueil/").json()
        self.assertEqual(micro["questions"][0]["id"], "projet")

        portraits = self.client.get("/api/portraits/").json()["portraits"]
        moi = next(p for p in portraits if p["username"] == self.pionnier.username)
        self.assertTrue(moi["accredite"])
        self.assertEqual(moi["nb_contributions_publiques"], 1)
        self.assertTrue(moi["contributions"][0]["audio_url"])
