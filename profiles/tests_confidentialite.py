"""Audit du profil (30/11/26) : consentement, perte de données, cloisonnement."""
import html
import json
import re
import tempfile
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from .fixtures_medias_test import upload_audio_valide
from .models import Conversation, QUESTIONS_QDJ, ReponseQDJ, UserProfile


class Base(TestCase):
    def setUp(self):
        for cible in ("config.twenty.synchroniser_pionnier", "profiles.views._ecrire_alma_contexte",
                      "profiles.views._ecrire_qdj_dans_voute"):
            p = mock.patch(cible)
            p.start()
            self.addCleanup(p.stop)
        self.user = User.objects.create_user("camille", password="motdepasse-123")
        self.profile = UserProfile.objects.create(user=self.user, nom_artiste="Camille")
        self.autre = User.objects.create_user("autre", password="motdepasse-123")
        UserProfile.objects.create(user=self.autre, nom_artiste="Autre")


class ConsentementTest(Base):
    def setUp(self):
        super().setUp()
        self.rep = ReponseQDJ.objects.create(
            user=self.user, question_id=QUESTIONS_QDJ[0]["id"], question_texte="Q ?",
            corps="TEXTE-REFUSE", video="qdj/videos/refusee.mp4", consent_profil=False)

    def _cache(self, chemin):
        r = self.client.get(chemin)
        self.assertEqual(r.status_code, 200, chemin)
        self.assertNotContains(r, "TEXTE-REFUSE")
        self.assertNotContains(r, "refusee.mp4")

    def test_refus_cache_aux_visiteurs(self):
        for chemin in ("/p/camille/", "/questions/", "/questions/?user=camille",
                       f"/questions/?q={self.rep.question_id}"):
            self._cache(chemin)

    def test_refus_cache_aux_autres_membres(self):
        self.client.force_login(self.autre)
        for chemin in ("/p/camille/", "/questions/?user=camille", "/messages/camille/"):
            self._cache(chemin)

    def test_refus_ne_compte_pas_en_public(self):
        self.assertEqual(self.profile.hud(public=True)["nb_qdj"], 0)
        self.assertEqual(self.profile.hud()["nb_qdj"], 1)
        compte = next(q for q in self.client.get("/questions/").context["toutes_questions"]
                      if q["id"] == self.rep.question_id)
        self.assertEqual(compte["nb_reponses"], 0)

    def test_auteur_revoit_sa_reponse(self):
        self.client.force_login(self.user)
        r = self.client.get("/questions/?user=camille")
        self.assertContains(r, "TEXTE-REFUSE")
        self.assertContains(r, "Visible par toi seulement")

    def test_pas_de_resonance_sur_une_reponse_refusee(self):
        self.client.force_login(self.autre)
        r = self.client.post("/api/micro-ouvert/reagir/", json.dumps(
            {"reponse_id": self.rep.pk, "action": "resonance"}), content_type="application/json")
        self.assertEqual(r.status_code, 404)

    def test_accord_reste_visible(self):
        self.rep.consent_profil = True
        self.rep.save()
        self.assertContains(self.client.get("/p/camille/"), "TEXTE-REFUSE")
        r = self.client.get("/questions/?user=camille")
        self.assertContains(r, "TEXTE-REFUSE")
        self.assertNotContains(r, "Visible par toi seulement")


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class VocalTest(Base):
    def _deposer(self, **champs):
        self.client.force_login(self.user)
        r = self.client.post("/api/micro-ouvert/audio/", {
            "question_id": QUESTIONS_QDJ[0]["id"],
            "audio": upload_audio_valide("v.mp3", fmt="mp3"), **champs})
        self.assertEqual(r.status_code, 200)
        return ReponseQDJ.objects.get(user=self.user)

    def test_prive_sans_accord(self):
        rep = self._deposer()
        self.assertFalse(rep.consent_profil)
        self.assertFalse(rep.consent_accueil)
        self.client.logout()
        self.assertNotContains(self.client.get("/p/camille/"), rep.audio.url)

    def test_public_avec_accord(self):
        rep = self._deposer(consent_profil="1")
        self.assertTrue(rep.consent_profil)
        self.assertFalse(rep.consent_accueil)

    def test_nouveau_vocal_ne_reprend_pas_un_vieil_accord(self):
        ReponseQDJ.objects.create(user=self.user, question_id=QUESTIONS_QDJ[0]["id"],
                                  question_texte="Q", corps="x", publie=False,
                                  consent_profil=True, consent_accueil=True)
        rep = self._deposer()
        self.assertFalse(rep.consent_profil)
        self.assertFalse(rep.consent_accueil)
        self.assertFalse(rep.publie)


class ReglagesTest(Base):
    ENG = [{"nom": "Chœur d'ici \"2\"", "type": "musique"}]
    LIENS = [{"type": "site", "label": "L'atelier", "url": "https://exemple.org/?a=1&b=2"}]

    def setUp(self):
        super().setUp()
        self.profile.engagements, self.profile.liens = self.ENG, self.LIENS
        self.profile.carrousel_sources = ["qdj"]
        self.profile.save()
        self.client.force_login(self.user)

    def _formulaires(self):
        page = self.client.get("/reglages/?section=agence").content.decode()
        res = []
        for f in re.findall(r'<form method="post" action="/reglages/.*?</form>', page, re.S):
            champs = re.findall(r'<input type="hidden" name="(\w+)"[^>]*?value="([^"]*)"', f)
            res.append({n: html.unescape(v) for n, v in champs if n != "csrfmiddlewaretoken"})
        return res

    def _verifier(self, sources):
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.engagements, self.ENG)
        self.assertEqual(self.profile.liens, self.LIENS)
        self.assertEqual(self.profile.carrousel_sources, sources)

    def test_profil_enregistre_sans_retouche(self):
        self.client.post("/reglages/?section=agence", self._formulaires()[0])
        self._verifier(["qdj"])

    def test_carrousel_ne_touche_que_le_carrousel(self):
        self.profile.casquettes = "Artiste"
        self.profile.save()
        self.client.post("/reglages/?section=agence",
                         {**self._formulaires()[1], "carrousel_sources": ["liens"]})
        self._verifier(["liens"])
        self.assertEqual(self.profile.casquettes, "Artiste")

    def test_json_illisible_ou_absent_garde_l_existant(self):
        for envoi in ({"engagements": "[{'a'", "liens": "pas du json"}, {}, {"liens": "{}", "engagements": "3"}):
            self.client.post("/reglages/", {"section": "agence", **envoi})
            self._verifier(["qdj"])

    def test_vider_volontairement_fonctionne(self):
        self.client.post("/reglages/", {"section": "agence", "engagements": "[]", "liens": "[]"})
        self.profile.refresh_from_db()
        self.assertEqual((self.profile.engagements, self.profile.liens), ([], []))


class LiensTest(Base):
    MAUVAIS = ["javascript:alert(1)", " JavaScript:alert(1)", "java\tscript:alert(1)",
               "data:text/html,x", "vbscript:x", "//exemple.org", "http://"]

    def test_refuses_a_l_enregistrement(self):
        self.client.force_login(self.user)
        liens = [{"type": "site", "label": "x", "url": u} for u in self.MAUVAIS]
        liens.append({"type": "site", "label": "bon", "url": "https://bon.org"})
        r = self.client.post("/reglages/?section=agence",
                             {"section": "agence", "liens": json.dumps(liens)}, follow=True)
        self.profile.refresh_from_db()
        self.assertEqual([l["url"] for l in self.profile.liens], ["https://bon.org"])
        self.assertContains(r, "https://")

    def test_anciens_liens_pieges_non_affiches(self):
        self.profile.liens = [{"type": "site", "label": "PIEGE", "url": u} for u in self.MAUVAIS] + ["brut"]
        self.profile.save()
        self.assertNotContains(self.client.get("/p/camille/"), "PIEGE")


class ConversationsTest(Base):
    def test_nombre_absent_du_portrait(self):
        Conversation.objects.create(user1=self.user, user2=self.autre)
        for qui in (None, self.autre, self.user):
            if qui:
                self.client.force_login(qui)
            r = self.client.get("/p/camille/")
            self.assertNotContains(r, "Conversations</span>")
            self.assertNotIn("nb_conversations", r.context["hud"])


class CloisonnementTest(Base):
    def setUp(self):
        super().setUp()
        self.profile.role = UserProfile.COLLABORATEUR
        self.profile.save()
        self.client.force_login(self.user)

    def test_sections_reservees_refusees(self):
        for envoi in ({"section": "ma_voute", "nc_externe_url": "https://x.org", "nc_externe_token": "JETON"},
                      {"section": "nextcloud", "nc_username": "steve"},
                      {"section": "widgets", "widgets": ["qdj"]}):
            for url in ("/reglages/?section=agence", "/reglages/?section=motdepasse"):
                r = self.client.post(url, envoi)
                self.assertEqual(r.status_code, 302)
        avant = self.profile.widgets_caches
        self.profile.refresh_from_db()
        self.assertEqual((self.profile.nc_externe_url, self.profile.nc_externe_token,
                          self.profile.nc_username, self.profile.widgets_caches), ("", "", "", avant))

    def test_sections_permises(self):
        self.client.post("/reglages/?section=agence", {"section": "agence", "casquettes": "Artiste"})
        self.client.post("/reglages/?section=agence", {"section": "carrousel", "carrousel_sources": ["liens"]})
        self.client.post("/reglages/?section=motdepasse", {"section": "courriel", "courriel": "c@exemple.ca"})
        self.profile.refresh_from_db()
        self.user.refresh_from_db()
        self.assertEqual(self.profile.casquettes, "Artiste")
        self.assertEqual(self.profile.carrousel_sources, ["liens"])
        self.assertEqual(self.user.email, "c@exemple.ca")
