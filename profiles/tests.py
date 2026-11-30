import io
import tempfile
from PIL import Image
from django.test import TestCase, override_settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile


def _image_jpeg():
    buf = io.BytesIO()
    Image.new('RGB', (200, 200), color='#3b5d42').save(buf, format='JPEG')
    buf.seek(0)
    return SimpleUploadedFile('photo.jpg', buf.read(), content_type='image/jpeg')


MEDIA_TMP = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=MEDIA_TMP)
class PhotoUploadTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('testpionnier', password='testpass123')
        self.client.login(username='testpionnier', password='testpass123')

    def test_profil_accessible_connecte(self):
        r = self.client.get('/profil/')
        self.assertEqual(r.status_code, 200)

    def test_profil_redirige_non_connecte(self):
        self.client.logout()
        r = self.client.get('/profil/')
        self.assertRedirects(r, '/connexion/?next=/profil/')

    def test_upload_photo_valide(self):
        r = self.client.post('/api/profil/photo/', {'photo': _image_jpeg()})
        self.assertEqual(r.status_code, 200)
        from profiles.models import UserProfile
        profile = UserProfile.objects.get(user=self.user)
        self.assertTrue(bool(profile.photo))

    def test_upload_format_invalide(self):
        f = SimpleUploadedFile('script.exe', b'MZmalware', content_type='application/octet-stream')
        r = self.client.post('/api/profil/photo/', {'photo': f})
        self.assertEqual(r.status_code, 400)

    def test_upload_sans_fichier(self):
        r = self.client.post('/api/profil/photo/', {})
        self.assertEqual(r.status_code, 400)

    def test_upload_trop_lourd(self):
        gros = SimpleUploadedFile('gros.jpg', b'\xff\xd8\xff' + b'0' * (6 * 1024 * 1024), content_type='image/jpeg')
        r = self.client.post('/api/profil/photo/', {'photo': gros})
        self.assertEqual(r.status_code, 400)

    def test_upload_non_connecte_interdit(self):
        self.client.logout()
        r = self.client.post('/api/profil/photo/', {'photo': _image_jpeg()})
        self.assertEqual(r.status_code, 302)


@override_settings(MEDIA_ROOT=MEDIA_TMP)
class OnboardingTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('newpionnier', password='testpass123', first_name='Alice')
        self.client.login(username='newpionnier', password='testpass123')

    def test_onboarding_accessible(self):
        r = self.client.get('/onboarding/')
        self.assertEqual(r.status_code, 200)

    def test_premiere_question_sur_profil_vide(self):
        r = self.client.get('/onboarding/')
        self.assertContains(r, 'nom')

    def test_repondre_avance_la_progression(self):
        from profiles.models import UserProfile
        self.client.post('/onboarding/', {'etape': '1', 'nom_artiste': 'Alice la musicienne'})
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        self.assertEqual(profile.nom_artiste, 'Alice la musicienne')
        self.assertGreaterEqual(profile.onboarding_etape, 1)

    def test_profil_completion_calcule_correctement(self):
        # Dénominateur actuel = 13 (11 champs texte + photo + photo_action)
        # 2 champs remplis → int(2/13 * 100) = 15
        from profiles.models import UserProfile
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        self.assertEqual(profile.pourcentage_profil(), 0)
        profile.nom_artiste = 'Alice'
        profile.village = 'Sainte-Émélie'
        profile.save()
        self.assertEqual(profile.pourcentage_profil(), 15)

    def test_completion_100_avec_tous_les_champs(self):
        from profiles.models import UserProfile
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        profile.nom_artiste = 'Alice'
        profile.village = 'Montréal'
        profile.bio_courte = 'Musicienne'
        profile.passions = 'Musique et forêt'
        profile.experience = '10 ans de scène'
        profile.relations_cherchees = 'Collaborateurs'
        profile.offre_culturelle = 'Concerts et ateliers'
        profile.casquettes = 'Artiste, Entrepreneur'
        profile.specialites = 'Guitare, Menuiserie'
        profile.peut_enseigner = 'Guitare, Comptabilité créative'
        profile.je_cherche = 'Collaborateurs créatifs'
        profile.photo = _image_jpeg()
        profile.photo_action = _image_jpeg()
        profile.save()
        self.assertEqual(profile.pourcentage_profil(), 100)

    def test_onboarding_non_connecte_interdit(self):
        self.client.logout()
        r = self.client.get('/onboarding/')
        self.assertEqual(r.status_code, 302)


@override_settings(MEDIA_ROOT=MEDIA_TMP)
class ProfilPublicTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('yonathan', password='testpass123', first_name='Yonathan')
        from profiles.models import UserProfile
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        profile.nom_artiste = 'Yonathan'
        profile.village = "Sainte-Émélie-de-l'Énergie"
        profile.offre_culturelle = 'Musicien, animateur et bâtisseur de communauté'
        profile.bio_courte = 'Artiste et entrepreneur néovillageois'
        profile.onboarding_etape = 8
        profile.save()

    def test_page_publique_accessible_sans_connexion(self):
        self.client.logout()
        r = self.client.get('/p/yonathan/')
        self.assertEqual(r.status_code, 200)

    def test_page_affiche_nom_artiste(self):
        self.client.logout()
        r = self.client.get('/p/yonathan/')
        self.assertContains(r, 'Yonathan')

    def test_page_affiche_village(self):
        self.client.logout()
        r = self.client.get('/p/yonathan/')
        self.assertContains(r, 'Sainte-Émélie')

    def test_page_affiche_offre_culturelle(self):
        self.client.logout()
        r = self.client.get('/p/yonathan/')
        self.assertContains(r, 'Musicien')

    def test_username_inexistant_retourne_404(self):
        r = self.client.get('/p/utilisateur-qui-nexiste-pas/')
        self.assertEqual(r.status_code, 404)

    def test_page_ne_montre_pas_email(self):
        self.user.email = 'yonathan@secret.com'
        self.user.save()
        self.client.logout()
        r = self.client.get('/p/yonathan/')
        self.assertNotContains(r, 'yonathan@secret.com')


class VouteExterneTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('steve', password='testpass123')
        self.client.login(username='steve', password='testpass123')

    def test_profil_a_champ_nc_externe_url(self):
        from profiles.models import UserProfile
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        profile.nc_externe_url = 'https://cloud.entretablees.ca'
        profile.save()
        profile.refresh_from_db()
        self.assertEqual(profile.nc_externe_url, 'https://cloud.entretablees.ca')

    def test_profil_a_champ_nc_externe_token(self):
        from profiles.models import UserProfile
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        profile.nc_externe_token = 'mon-token-secret'
        profile.save()
        profile.refresh_from_db()
        self.assertEqual(profile.nc_externe_token, 'mon-token-secret')

    def test_profil_a_champ_saboteur(self):
        from profiles.models import UserProfile
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        profile.saboteur = 'Je procrastine quand...'
        profile.save()
        profile.refresh_from_db()
        self.assertEqual(profile.saboteur, 'Je procrastine quand...')

    def test_reglages_ma_voute_enregistre_token(self):
        r = self.client.post('/reglages/?section=ma_voute', {
            'section': 'ma_voute',
            'nc_externe_url': 'https://cloud.entretablees.ca',
            'nc_externe_token': 'mon-token-test',
        })
        self.assertRedirects(r, '/reglages/?section=ma_voute')
        from profiles.models import UserProfile
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(profile.nc_externe_url, 'https://cloud.entretablees.ca')
        self.assertEqual(profile.nc_externe_token, 'mon-token-test')

    def test_reglages_ma_voute_accessible(self):
        r = self.client.get('/reglages/?section=ma_voute')
        self.assertEqual(r.status_code, 200)

    def test_saboteur_non_visible_sur_profil_public(self):
        from profiles.models import UserProfile
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        profile.saboteur = 'Mon saboteur secret intime'
        profile.save()
        self.client.logout()
        r = self.client.get('/p/steve/')
        self.assertNotContains(r, 'Mon saboteur secret intime')


class VouteAdapterTest(TestCase):
    def test_adapter_local_pas_externe(self):
        from config.nextcloud import VouteAdapter
        user = User.objects.create_user('pionnier_local', password='test')
        from profiles.models import UserProfile
        profile, _ = UserProfile.objects.get_or_create(user=user)
        profile.nc_username = 'pionnier_local'
        profile.nc_externe_url = ''
        profile.nc_externe_token = ''
        profile.save()
        adapter = VouteAdapter(profile)
        self.assertFalse(adapter.est_externe)
        self.assertEqual(adapter.nc_username, 'pionnier_local')

    def test_adapter_externe_detecte_token(self):
        from config.nextcloud import VouteAdapter
        user = User.objects.create_user('steve_ext', password='test')
        from profiles.models import UserProfile
        profile, _ = UserProfile.objects.get_or_create(user=user)
        profile.nc_username = 'steve'
        profile.nc_externe_url = 'https://cloud.entretablees.ca'
        profile.nc_externe_token = 'token-steve'
        profile.save()
        adapter = VouteAdapter(profile)
        self.assertTrue(adapter.est_externe)
        self.assertEqual(adapter.base_url, 'https://cloud.entretablees.ca')


from unittest import mock
import requests as _requests


def _reponse(code=200, donnees=None):
    r = mock.Mock(status_code=code)
    r.json.return_value = donnees or {}
    if code >= 400:
        r.raise_for_status.side_effect = _requests.HTTPError(response=r)
    else:
        r.raise_for_status.return_value = None
    return r


@mock.patch("config.twenty.TWENTY_API_KEY", "jeton-de-test")
class TwentyPontTest(TestCase):
    def setUp(self):
        from profiles.models import UserProfile
        self.user = User.objects.create_user("lea", "lea@exemple.org", "x", first_name="Léa")
        self.profile, _ = UserProfile.objects.get_or_create(user=self.user)

    def _brancher(self, req, personnes, *reponses):
        req.RequestException = _requests.RequestException
        req.get.return_value = _reponse(200, {"data": {"people": personnes}})
        req.request.side_effect = list(reponses)

    @mock.patch("config.twenty.requests")
    def test_cree_person_si_courriel_inconnu(self, req):
        from config.twenty import synchroniser_maintenant, EN_COURS
        self._brancher(req, [], _reponse(201))
        synchroniser_maintenant(self.user, EN_COURS)
        methode, url = req.request.call_args.args[:2]
        corps = req.request.call_args.kwargs["json"]
        self.assertEqual(methode, "POST")
        self.assertTrue(url.endswith("/rest/people"))
        self.assertEqual(corps["emails"]["primaryEmail"], "lea@exemple.org")
        self.assertEqual(corps["name"]["firstName"], "Léa")
        self.assertEqual(corps["statutOnboarding"], "EN_COURS")
        self.assertEqual(corps["etiquettes"], ["PIONNIER"])
        self.assertEqual(corps["profilAlmanak"]["primaryLinkUrl"], "https://almanak.neovillage.org/p/lea/")

    @mock.patch("config.twenty.requests")
    def test_nom_d_artiste_prioritaire_a_la_creation(self, req):
        from config.twenty import synchroniser_maintenant
        self.profile.nom_artiste = "Léa la luthière"
        self.profile.save()
        self._brancher(req, [], _reponse(201))
        synchroniser_maintenant(self.user)
        self.assertEqual(req.request.call_args.kwargs["json"]["name"]["firstName"], "Léa la luthière")

    @mock.patch("config.twenty.requests")
    def test_met_a_jour_sans_doublon_ni_toucher_nom_ni_notes_equipe(self, req):
        from config.twenty import synchroniser_maintenant, COMPLETE, CHAMPS_EQUIPE
        self.profile.village = "Saint-Adrien"
        self.profile.save()
        self._brancher(req, [{"id": "abc", "etiquettes": ["AMI"], "commentLaider": "Un local"}], _reponse(200))
        synchroniser_maintenant(self.user, COMPLETE)
        methode, url = req.request.call_args.args[:2]
        corps = req.request.call_args.kwargs["json"]
        self.assertEqual(methode, "PATCH")
        self.assertTrue(url.endswith("/rest/people/abc"))
        self.assertNotIn("name", corps)
        for champ in CHAMPS_EQUIPE:
            self.assertNotIn(champ, corps)
        self.assertEqual(corps["ville"], "Saint-Adrien")
        self.assertEqual(corps["statutOnboarding"], "COMPLETE")
        self.assertEqual(corps["etiquettes"], ["AMI", "PIONNIER"])

    @mock.patch("config.twenty.requests")
    def test_resume_public_seulement_jamais_le_prive(self, req):
        from config.twenty import synchroniser_maintenant
        self.profile.bio_courte = "Luthière des Laurentides"
        self.profile.offre_culturelle = "Ateliers de lutherie"
        self.profile.casquettes = "Artiste, Mère"
        self.profile.saboteur = "SECRET-SABOTEUR"
        self.profile.passions = "PASSIONS-PRIVEES"
        self.profile.save()
        self._brancher(req, [], _reponse(201))
        synchroniser_maintenant(self.user)
        corps = req.request.call_args.kwargs["json"]
        self.assertIn("Bio : Luthière des Laurentides", corps["resumeAlmanak"])
        self.assertIn("Offre : Ateliers de lutherie", corps["resumeAlmanak"])
        self.assertIn("Casquettes : Artiste, Mère", corps["resumeAlmanak"])
        texte = str(corps)
        self.assertNotIn("SECRET-SABOTEUR", texte)
        self.assertNotIn("PASSIONS-PRIVEES", texte)
        self.assertNotIn("statutOnboarding", corps)  # statut=None : on ne change pas l'étape
        self.assertNotIn("portraitAlmanak", corps)    # pas de photo : pas de Portrait

    def test_portrait_selon_les_conditions_de_api_portraits(self):
        from config.twenty import _a_un_portrait
        self.profile.onboarding_etape = 8
        self.profile.village = "Saint-Adrien"
        self.profile.bio_courte = "Bio"
        self.assertFalse(_a_un_portrait(self.profile))
        self.profile.photo = "photos/lea.jpg"
        self.assertTrue(_a_un_portrait(self.profile))

    @mock.patch("config.twenty.requests")
    def test_repli_sur_nom_et_courriel_si_champs_perso_refuses(self, req):
        from config.twenty import synchroniser_maintenant, EN_COURS
        self._brancher(req, [], _reponse(400), _reponse(201))
        synchroniser_maintenant(self.user, EN_COURS)
        self.assertEqual(req.request.call_count, 2)
        corps = req.request.call_args.kwargs["json"]
        self.assertEqual(set(corps), {"name", "emails"})

    @mock.patch("config.twenty.requests")
    def test_crm_injoignable_ne_leve_rien(self, req):
        from config.twenty import synchroniser_maintenant, EN_COURS
        req.RequestException = _requests.RequestException
        req.get.side_effect = _requests.ConnectionError("hors ligne")
        synchroniser_maintenant(self.user, EN_COURS)  # ne doit pas lever

    @mock.patch("config.twenty.requests")
    def test_sans_jeton_rien_n_est_envoye(self, req):
        from config.twenty import synchroniser_maintenant, EN_COURS
        with mock.patch("config.twenty.TWENTY_API_KEY", ""):
            synchroniser_maintenant(self.user, EN_COURS)
        req.get.assert_not_called()
        req.request.assert_not_called()

    def test_fin_onboarding_declenche_statut_complete(self):
        self.client.force_login(self.user)
        self.profile.onboarding_etape = 7
        self.profile.save()
        with mock.patch("config.twenty.synchroniser_pionnier") as s:
            self.client.post("/onboarding/", {"etape": "8"})
        s.assert_called_once()
        self.assertEqual(s.call_args.args[1], "COMPLETE")

    def test_reglages_agence_rafraichit_le_contexte(self):
        self.client.force_login(self.user)
        with mock.patch("config.twenty.synchroniser_pionnier") as s,              mock.patch("profiles.views._ecrire_alma_contexte"):
            self.client.post("/reglages/", {"section": "agence", "casquettes": "Artiste"})
        s.assert_called_once()
        self.assertEqual(len(s.call_args.args), 1)  # pas de statut : contexte seulement
