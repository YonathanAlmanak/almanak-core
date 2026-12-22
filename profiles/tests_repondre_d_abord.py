"""Micro Ouvert : répondre d'abord, créer son compte après (Q808) + passer le micro (Q809)."""

import re
import shutil
import tempfile
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings

from .models import ReponseQDJ, UserProfile

MEDIA_TMP = tempfile.mkdtemp(prefix="almanak-rda-")


@override_settings(MEDIA_ROOT=MEDIA_TMP, MICRO_OUVERT_UI_SIMPLIFIEE=True,
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@mock.patch("profiles.inscription._provisionner_nextcloud")
class RepondreDAbordTest(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA_TMP, ignore_errors=True)

    def setUp(self):
        cache.clear()

    def envoi(self, **extra):
        donnees = {"question_id": "ici", "corps": "Les rivières et mes voisins.", "consent_profil": "1",
                   "prenom": "Gab", "courriel": "gab@example.org", "village": "Rawdon"}
        donnees.update(extra)
        return self.client.post("/questions/repondre/", donnees)

    def test_formulaire_ouvert_sans_compte(self, _nc):
        r = self.client.get("/questions/repondre/?q=ici")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Signe ta réponse")
        self.assertContains(r, 'name="courriel"')
        self.assertContains(r, 'name="site_web"')

    def test_membre_connecte_ne_voit_pas_le_bloc_identite(self, _nc):
        u = User.objects.create_user("lea", "lea@example.org", "un-mot-de-passe-solide")
        UserProfile.objects.get_or_create(user=u)
        self.client.force_login(u)
        r = self.client.get("/questions/repondre/?q=ici")
        self.assertNotContains(r, "Signe ta réponse")

    def test_nouveau_courriel_cree_le_compte_et_publie(self, nc):
        r = self.envoi()
        self.assertRedirects(r, "/questions/merci/?q=ici", fetch_redirect_response=False)
        u = User.objects.get(email="gab@example.org")
        self.assertEqual(u.first_name, "Gab")
        self.assertFalse(u.has_usable_password())
        self.assertEqual(u.profile.role, UserProfile.COLLABORATEUR)
        self.assertEqual(u.profile.village, "Rawdon")
        rep = ReponseQDJ.objects.get(user=u, question_id="ici")
        self.assertTrue(rep.publie)
        self.assertFalse(rep.en_attente_confirmation)
        self.assertTrue(rep.consent_profil)
        self.assertEqual(int(self.client.session["_auth_user_id"]), u.pk)
        nc.assert_called_once()

        merci = self.client.get("/questions/merci/?q=ici")
        self.assertEqual(merci.status_code, 200)
        self.assertContains(merci, "Passe le micro")
        self.assertContains(merci, "relais=1")
        self.assertContains(merci, "de=Gab")

    def test_courriel_connu_reste_en_attente_jusqu_au_code(self, _nc):
        proprio = User.objects.create_user("sophie", "sophie@example.org", "un-mot-de-passe-solide",
                                           first_name="Sophie")
        UserProfile.objects.get_or_create(user=proprio)
        r = self.envoi(prenom="Quelqu'un", courriel="SOPHIE@example.org")
        self.assertRedirects(r, "/connexion/code/", fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)
        rep = ReponseQDJ.objects.get(user=proprio, question_id="ici")
        self.assertFalse(rep.publie)
        self.assertTrue(rep.en_attente_confirmation)
        self.assertEqual(User.objects.filter(email__iexact="sophie@example.org").count(), 1)

        # Invisible au public tant que le code n'est pas entré
        self.assertNotContains(self.client.get("/questions/"), "Les rivières et mes voisins.")

        # Le code reçu par courriel publie la réponse
        self.assertEqual(len(mail.outbox), 1)
        code = re.search(r"\b(\d{3}) (\d{3})\b", mail.outbox[0].subject)
        r_code = self.client.post("/connexion/code/", {"code": code.group(1) + code.group(2)})
        self.assertRedirects(r_code, "/questions/merci/?q=ici", fetch_redirect_response=False)
        rep.refresh_from_db()
        self.assertTrue(rep.publie)
        self.assertFalse(rep.en_attente_confirmation)

    def test_courriel_connu_n_ecrase_jamais_une_reponse_existante(self, _nc):
        proprio = User.objects.create_user("max", "max@example.org", "un-mot-de-passe-solide")
        UserProfile.objects.get_or_create(user=proprio)
        ReponseQDJ.objects.create(user=proprio, question_id="ici", question_texte="?", corps="Ma vraie réponse.")
        r = self.envoi(courriel="max@example.org", corps="Une usurpation.")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Ce courriel a déjà répondu à cette question")
        self.assertEqual(ReponseQDJ.objects.get(user=proprio, question_id="ici").corps, "Ma vraie réponse.")
        self.assertEqual(len(mail.outbox), 0)

    def test_identite_obligatoire_et_saisie_gardee(self, _nc):
        r = self.envoi(courriel="")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Laisse ton courriel")
        self.assertContains(r, "Les rivières et mes voisins.")
        self.assertFalse(User.objects.filter(first_name="Gab").exists())
        r = self.envoi(courriel="pas-un-courriel")
        self.assertContains(r, "ne semble pas valide")

    def test_robot_ignore(self, _nc):
        r = self.envoi(site_web="http://spam.example")
        self.assertRedirects(r, "/questions/", fetch_redirect_response=False)
        self.assertFalse(User.objects.filter(email="gab@example.org").exists())

    def test_limite_par_appareil(self, _nc):
        for i in range(5):
            self.client.logout()
            self.envoi(courriel=f"p{i}@example.org")
        self.client.logout()
        r = self.envoi(courriel="p6@example.org")
        self.assertContains(r, "Trop d’envois rapprochés")
        self.assertFalse(User.objects.filter(email="p6@example.org").exists())

    def test_merci_demande_une_connexion(self, _nc):
        r = self.client.get("/questions/merci/?q=ici")
        self.assertEqual(r.status_code, 302)


class TendancesTest(TestCase):
    def test_une_voix_recente_pese_plus_qu_une_ancienne(self):
        from datetime import timedelta
        from django.utils import timezone
        from .tendances import en_vogue, poids_voix, scores_par_question
        now = timezone.now()
        self.assertAlmostEqual(poids_voix(now, 0, now), 1.0)
        self.assertAlmostEqual(poids_voix(now - timedelta(days=7), 0, now), 0.5)
        # Bonus de résonance plafonné : 100 résonances comptent comme 8
        self.assertAlmostEqual(poids_voix(now, 100, now), poids_voix(now, 8, now))
        voix = [("ancienne", now - timedelta(days=60), 0)] * 10 + [("neuve", now, 0), ("neuve", now - timedelta(days=1), 2)]
        scores = scores_par_question(voix, now)
        self.assertEqual(en_vogue(scores), ["neuve"])
        self.assertEqual(en_vogue(scores, exclure=["neuve"]), [])

    def test_api_expose_les_tendances(self):
        r = self.client.get("/api/micro-ouvert/accueil/")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertIn("tendances", d)
        self.assertIn("question_vedette_id", d)
        self.assertTrue(all("tendance" in q for q in d["questions"]))


@override_settings(MEDIA_ROOT=MEDIA_TMP, MICRO_OUVERT_UI_SIMPLIFIEE=True,
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
@mock.patch("profiles.inscription._provisionner_nextcloud")
class CompteurRelaisTest(TestCase):
    def setUp(self):
        cache.clear()
        self.yonathan = User.objects.create_user("yonathan", "y@example.org", "un-mot-de-passe-solide",
                                                 first_name="Yonathan")
        UserProfile.objects.get_or_create(user=self.yonathan)

    def test_le_relais_suit_jusqu_a_la_reponse_et_se_compte(self, _nc):
        self.client.force_login(self.yonathan)
        merci = self.client.get("/questions/merci/?q=ici")
        self.assertContains(merci, "par=yonathan")
        self.assertNotContains(merci, "grâce à toi")
        self.client.logout()

        form = self.client.get("/questions/repondre/?q=ici&par=yonathan")
        self.assertContains(form, 'name="relais_par" value="yonathan"')
        self.client.post("/questions/repondre/", {
            "question_id": "ici", "corps": "Le lac.", "consent_profil": "1",
            "prenom": "Gab", "courriel": "gab@example.org", "relais_par": "yonathan"})
        rep = ReponseQDJ.objects.get(user__email="gab@example.org", question_id="ici")
        self.assertEqual(rep.relais_par, self.yonathan)

        self.client.force_login(self.yonathan)
        self.assertContains(self.client.get("/questions/merci/?q=ici"), "voix a pris le micro grâce à toi")

    def test_relais_douteux_ou_soi_meme_ignore(self, _nc):
        self.client.force_login(self.yonathan)
        self.client.post("/questions/repondre/", {
            "question_id": "ici", "corps": "Moi-même.", "consent_profil": "1", "relais_par": "yonathan"})
        self.assertIsNone(ReponseQDJ.objects.get(user=self.yonathan, question_id="ici").relais_par)
        r = self.client.get("/questions/repondre/?q=projet&par=<script>")
        self.assertNotContains(r, 'name="relais_par"')


class VouteInboxTest(TestCase):
    """Q811 : la réponse arrive « à trier » dans 1-Inbox/ ; le tri d'Alma n'est jamais défait."""

    def setUp(self):
        self.u = User.objects.create_user("lea", "lea@example.org", "un-mot-de-passe-solide")
        p, _ = UserProfile.objects.get_or_create(user=self.u)
        p.nc_username, p.voute_initialisee = "lea", True
        p.save()
        self.fichiers = {}
        fichiers = self.fichiers

        class FausseVoute:
            def __init__(self, profil):
                pass

            def creer_dossier(self, chemin):
                return True

            def deposer(self, chemin, flux, mime):
                fichiers[chemin] = flux.read()
                return True

            def ecrire(self, chemin, md):
                fichiers[chemin] = md
                return True

            def lire_contenu(self, chemin):
                return fichiers.get(chemin)

        self.patch = mock.patch("profiles.views.VouteAdapter", FausseVoute)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_note_a_trier_dans_inbox(self):
        from .views import _ecrire_qdj_dans_voute
        rep = ReponseQDJ.objects.create(user=self.u, question_id="ici", corps="Le lac.",
                                        question_texte="Qu'est-ce qui te garde ici, dans ton village ?")
        _ecrire_qdj_dans_voute(self.u, rep)
        chemins = list(self.fichiers)
        self.assertEqual(len(chemins), 1)
        self.assertTrue(chemins[0].startswith("Almanak/1-Inbox/Micro Ouvert — "))
        self.assertNotIn("?", chemins[0])
        md = self.fichiers[chemins[0]]
        for cle in ("type: micro-ouvert", "tags: [micro-ouvert]", "created:", "status: à trier", "question_id: ici"):
            self.assertIn(cle, md)

    def test_consentement_ne_recree_pas_une_note_triee(self):
        from .views import _ecrire_qdj_dans_voute
        rep = ReponseQDJ.objects.create(user=self.u, question_id="ici", corps="Le lac.", question_texte="Ici ?")
        _ecrire_qdj_dans_voute(self.u, rep, inclure_media=False)
        self.assertEqual(self.fichiers, {})
        _ecrire_qdj_dans_voute(self.u, rep)
        self.fichiers.clear()  # Alma l'a triée hors de l'Inbox
        _ecrire_qdj_dans_voute(self.u, rep, inclure_media=False)
        self.assertEqual(self.fichiers, {})
