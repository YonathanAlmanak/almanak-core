"""Tests de la simplification NeoVillage / Micro Ouvert, du parrainage récursif et de la portabilité bêta.

Couvre les critères d'acceptation et micro-ajustements bêta :
1. Inscription autonome gratuite sans invitation ni Nextcloud.
2. Inscription sur lien d'invitation (/inscription/<jeton>/ et ?invitation=<jeton>).
3. Lien parrain correctement rattaché + jeton à usage unique.
4. Parrainage récursif sans limite numérique + notice de responsabilité affichée.
5. Chaîne de parrainage jusqu'à 3 niveaux, sans fuite de données privées ni boucle infinie.
6. Mon Almanak : prénom public, nom complet privé, village, courriel, photo, « Qui suis-je? » 600 car.
7. Identité NeoVillage (un seul mot), slogan « Le village prend la parole. » et « S'entraîner à l'intelligence collective. ».
8. Fonctionnalités backend existantes et mode complet Almanak préservés.
9. Médias privés Micro Ouvert toujours protégés.
10. Portabilité reproductible et idempotente des données du bêta (export, validation, import sans doublon, confidentialité préservée).
"""
import io
import tempfile
from pathlib import Path

from PIL import Image
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from .collaborateurs import construire_chaine_parrainage
from .inscription import identite_village
from .models import Invitation, Notification, ReponseQDJ, UserProfile

MEDIA_TMP = tempfile.mkdtemp(prefix="nv_test_media_")
MICRO_TMP = Path(tempfile.mkdtemp(prefix="nv_test_micro_"))


def _creer_membre(username, prenom="Jonathan", village="Sainte-Émélie",
                  nom_complet="Tremblay Privé", email=None, role=UserProfile.MEMBER,
                  parrain=None):
    email = email or f"{username}@exemple.org"
    u = User.objects.create_user(
        username=username,
        password="motdepasse-long-123",
        first_name=prenom,
        last_name=nom_complet,
        email=email,
    )
    UserProfile.objects.update_or_create(
        user=u,
        defaults={
            "nom_artiste": prenom,
            "village": village,
            "role": role,
            "parrain": parrain,
            "onboarding_etape": 1,
        },
    )
    return u


def _image_png_bytes(couleur=(45, 90, 55)):
    buf = io.BytesIO()
    Image.new("RGB", (240, 240), couleur).save(buf, format="PNG")
    return buf.getvalue()


@override_settings(MEDIA_ROOT=MEDIA_TMP, MICRO_OUVERT_UI_SIMPLIFIEE=True)
class InscriptionAutonomeTest(TestCase):
    def test_get_inscription_affiche_formulaire(self):
        r = self.client.get("/inscription/")
        self.assertEqual(r.status_code, 200)
        for champ in ('name="prenom"', 'name="nom_complet"', 'name="village"',
                      'name="courriel"', 'name="password"'):
            self.assertContains(r, champ)

    def test_inscription_autonome_sans_invitation_ni_nextcloud(self):
        r = self.client.post("/inscription/", {
            "prenom": "Jonathan",
            "nom_complet": "Jonathan Gagnon",
            "village": "Sainte-Émélie",
            "courriel": "jonathan@exemple.org",
            "password": "un-mot-de-passe-solide",
        })
        self.assertRedirects(r, "/accueil-alma/", fetch_redirect_response=False)

        u = User.objects.get(email="jonathan@exemple.org")
        self.assertEqual(u.first_name, "Jonathan")
        self.assertEqual(u.last_name, "Jonathan Gagnon")
        self.assertEqual(u.profile.nom_artiste, "Jonathan")
        self.assertEqual(u.profile.village, "Sainte-Émélie")
        self.assertIsNone(u.profile.parrain)
        self.assertEqual(u.profile.nc_username, "")
        self.assertEqual(identite_village(u), "Jonathan de Sainte-Émélie")
        # Déjà connecté sur /profil/
        r_profil = self.client.get("/profil/")
        self.assertEqual(r_profil.status_code, 200)
        self.assertContains(r_profil, "Jonathan de Sainte-Émélie")

        # Et /reglages/ ouvre directement Mot de passe (jamais Profil d'artiste)
        r_reg = self.client.get("/reglages/")
        self.assertEqual(r_reg.status_code, 200)
        self.assertContains(r_reg, "Changer mon mot de passe")
        self.assertNotContains(r_reg, ">Profil d'artiste<")

    def test_inscriptions_homonymes_generent_usernames_uniques(self):
        for idx, courriel in enumerate(("a@exemple.org", "b@exemple.org"), start=1):
            self.client.logout()
            r = self.client.post("/inscription/", {
                "prenom": "Émilie",
                "village": "Alma",
                "courriel": courriel,
                "password": f"mot-de-passe-long-{idx}",
            })
            self.assertRedirects(r, "/accueil-alma/", fetch_redirect_response=False)
        usernames = list(User.objects.order_by("id").values_list("username", flat=True))
        self.assertEqual(len(set(usernames)), 2)
        self.assertEqual(usernames[0], "emilie")
        self.assertEqual(usernames[1], "emilie-2")

    def test_validations_formulaire_inscription(self):
        _creer_membre("deja", email="deja@exemple.org")
        cas = [
            ({"prenom": "", "courriel": "x@exemple.org", "password": "mot-de-passe-long"}, "prénom"),
            ({"prenom": "Luc", "courriel": "pas-un-email", "password": "mot-de-passe-long"}, "courriel"),
            ({"prenom": "Luc", "courriel": "luc@exemple.org", "password": "court"}, "10 caractères"),
            ({"prenom": "Luc", "courriel": "DEJA@exemple.org", "password": "mot-de-passe-long"}, "déjà lié"),
        ]
        for payload, attendu in cas:
            r = self.client.post("/inscription/", payload)
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, attendu)
        self.assertEqual(User.objects.count(), 1)


@override_settings(MEDIA_ROOT=MEDIA_TMP, MICRO_OUVERT_UI_SIMPLIFIEE=True)
class InscriptionSurInvitationTest(TestCase):
    def setUp(self):
        self.jonathan = _creer_membre(
            "jonathan",
            prenom="Jonathan",
            village="Sainte-Émélie",
            nom_complet="SecretNomDeFamille",
            email="jonathan.prive@exemple.org",
        )
        self.inv = Invitation.objects.create(
            parrain=self.jonathan,
            prenom="Marie",
            nom_complet="Marie Privée",
            village="Rawdon",
            courriel="marie@exemple.org",
        )

    def test_get_lien_direct_et_query_string_prefill_sans_fuite(self):
        for url in (
            f"/inscription/{self.inv.jeton}/",
            f"/inscription/?invitation={self.inv.jeton}",
        ):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertContains(r, "Jonathan")
            self.assertContains(r, "Sainte-Émélie")
            self.assertContains(r, 'value="Marie"')
            self.assertContains(r, 'value="Rawdon"')
            self.assertNotContains(r, "SecretNomDeFamille")
            self.assertNotContains(r, "jonathan.prive@exemple.org")

    def test_post_inscription_sur_invitation_rattache_parrain_et_consomme_jeton(self):
        r = self.client.post(f"/inscription/{self.inv.jeton}/", {
            "prenom": "Marie",
            "nom_complet": "Marie Privée",
            "village": "Rawdon",
            "courriel": "marie@exemple.org",
            "password": "mot-de-passe-marie-123",
        })
        self.assertRedirects(r, "/accueil-alma/", fetch_redirect_response=False)

        marie = User.objects.get(email="marie@exemple.org")
        self.assertEqual(marie.profile.parrain, self.jonathan)
        self.assertEqual(marie.profile.village, "Rawdon")
        self.inv.refresh_from_db()
        self.assertEqual(self.inv.utilisee_par, marie)
        self.assertIsNotNone(self.inv.utilisee_le)
        self.assertTrue(
            Notification.objects.filter(user=self.jonathan, lien=f"/p/{marie.username}/").exists()
        )

        # Réutilisation par un visiteur anonyme → 410
        self.client.logout()
        r_reuse = self.client.get(f"/inscription/{self.inv.jeton}/")
        self.assertEqual(r_reuse.status_code, 410)
        r_post_reuse = self.client.post(f"/inscription/{self.inv.jeton}/", {
            "prenom": "Intrus",
            "courriel": "intrus@exemple.org",
            "password": "mot-de-passe-intrus",
        })
        self.assertEqual(r_post_reuse.status_code, 410)
        self.assertFalse(User.objects.filter(email="intrus@exemple.org").exists())

    def test_jeton_inconnu_retourne_404(self):
        r = self.client.get("/inscription/jeton-qui-nexiste-pas/")
        self.assertEqual(r.status_code, 404)


@override_settings(
    MEDIA_ROOT=MEDIA_TMP,
    MICRO_OUVERT_UI_SIMPLIFIEE=True,
    ALLOWED_HOSTS=["testserver", "test.neovillage.org"],
)
class ParrainageRecursifTest(TestCase):
    def _creer_invitation_et_inscrire(self, parrain, prenom, village, courriel, nom_complet=""):
        self.client.logout()
        self.client.force_login(parrain)
        r = self.client.post(
            "/inviter/",
            {
                "prenom": prenom,
                "nom_complet": nom_complet,
                "village": village,
                "courriel": courriel,
            },
            HTTP_HOST="test.neovillage.org",
            secure=True,
        )
        self.assertEqual(r.status_code, 302)
        inv = Invitation.objects.filter(parrain=parrain, prenom=prenom).latest("id")
        # La page de confirmation utilise bien l'hôte courant (jamais hardcodé en prod)
        r_conf = self.client.get(
            r["Location"],
            HTTP_HOST="test.neovillage.org",
            secure=True,
        )
        self.assertEqual(r_conf.status_code, 200)
        self.assertContains(r_conf, f"https://test.neovillage.org/inscription/{inv.jeton}/")

        self.client.logout()
        r_inscr = self.client.post(f"/inscription/{inv.jeton}/", {
            "prenom": prenom,
            "nom_complet": nom_complet or f"{prenom} SecretNom",
            "village": village,
            "courriel": courriel,
            "password": f"mot-de-passe-{prenom.lower()}-123",
        })
        self.assertRedirects(r_inscr, "/accueil-alma/", fetch_redirect_response=False)
        return User.objects.get(email=courriel)

    def test_chaine_parrainage_recursif_3_niveaux_et_confidentialite(self):
        jonathan = _creer_membre("jonathan", "Jonathan", "Sainte-Émélie", "JonathanSecret")
        marie = self._creer_invitation_et_inscrire(
            jonathan, "Marie", "Rawdon", "marie@exemple.org", "MarieSecret"
        )
        pierre = self._creer_invitation_et_inscrire(
            marie, "Pierre", "Joliette", "pierre@exemple.org", "PierreSecret"
        )
        paul = self._creer_invitation_et_inscrire(
            pierre, "Paul", "Alma", "paul@exemple.org", "PaulSecret"
        )
        lucie = self._creer_invitation_et_inscrire(
            paul, "Lucie", "Québec", "lucie@exemple.org", "LucieSecret"
        )

        # Marie crée en plus une invitation en attente (son lien ne doit pas fuiter chez Jonathan)
        self.client.force_login(marie)
        self.client.post("/inviter/", {"prenom": "Claire", "village": "Laval"})
        inv_claire = Invitation.objects.get(parrain=marie, prenom="Claire")

        # Vérification des rattachements
        self.assertEqual(marie.profile.parrain, jonathan)
        self.assertEqual(pierre.profile.parrain, marie)
        self.assertEqual(paul.profile.parrain, pierre)
        self.assertEqual(lucie.profile.parrain, paul)

        # Vue /inviter/ de Jonathan : niveaux 1, 2 et 3 visibles ; niveau 4 non affiché
        self.client.logout()
        self.client.force_login(jonathan)
        r = self.client.get("/inviter/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Marie")
        self.assertContains(r, "Rawdon")
        self.assertContains(r, "Pierre")
        self.assertContains(r, "Joliette")
        self.assertContains(r, "Paul")
        self.assertContains(r, "Alma")
        self.assertNotContains(r, "/p/lucie/")
        self.assertNotContains(r, ">Lucie<")
        # Données privées et lien d'invitation d'un tiers non exposés
        for secret in ("MarieSecret", "PierreSecret", "PaulSecret",
                       "marie@exemple.org", "pierre@exemple.org", inv_claire.jeton):
            self.assertNotContains(r, secret)

        # Vue /inviter/ de Marie : affiche son parrain et son propre lien en attente
        self.client.logout()
        self.client.force_login(marie)
        r_marie = self.client.get("/inviter/")
        self.assertEqual(r_marie.status_code, 200)
        self.assertContains(r_marie, "Tu as été invité(e) par")
        self.assertContains(r_marie, '<a href="/p/jonathan/">Jonathan</a>')
        self.assertContains(r_marie, "Sainte-Émélie")
        self.assertContains(r_marie, inv_claire.jeton)

    def test_protection_contre_cycles_dans_la_chaine(self):
        a = _creer_membre("alice", "Alice", "Rimouski")
        b = _creer_membre("bob", "Bob", "Gaspé", parrain=a)
        # Crée artificiellement un cycle A -> B -> A
        a.profile.parrain = b
        a.profile.save(update_fields=["parrain"])

        racine = construire_chaine_parrainage(a, profondeur_max=3)
        self.assertEqual(racine["nom"], "Alice")
        self.assertEqual(len(racine["enfants"]), 1)
        self.assertEqual(racine["enfants"][0]["nom"], "Bob")
        self.assertEqual(racine["enfants"][0]["enfants"], [])


@override_settings(MEDIA_ROOT=MEDIA_TMP, MICRO_OUVERT_UI_SIMPLIFIEE=True)
class MonAlmanakFicheTest(TestCase):
    def setUp(self):
        self.user = _creer_membre("jonathan", "Jonathan", "", "", "jonathan@exemple.org")
        self.client.force_login(self.user)

    def test_modification_fiche_personnelle_600_caracteres_et_photo(self):
        bio_600 = "A" * 595 + "12345"
        self.assertEqual(len(bio_600), 600)
        photo = SimpleUploadedFile("avatar.png", _image_png_bytes(), content_type="image/png")

        r = self.client.post("/profil/", {
            "action": "fiche_personnelle",
            "prenom": "Jonathan",
            "nom_complet": "Jonathan SecretFamille",
            "village": "Sainte-Émélie",
            "courriel": "jonathan.nouveau@exemple.org",
            "qui_suis_je": bio_600,
            "photo": photo,
        })
        self.assertRedirects(r, "/profil/", fetch_redirect_response=False)

        self.user.refresh_from_db()
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.first_name, "Jonathan")
        self.assertEqual(self.user.last_name, "Jonathan SecretFamille")
        self.assertEqual(self.user.email, "jonathan.nouveau@exemple.org")
        self.assertEqual(self.user.profile.nom_artiste, "Jonathan")
        self.assertEqual(self.user.profile.village, "Sainte-Émélie")
        self.assertEqual(len(self.user.profile.bio_courte), 600)
        self.assertEqual(self.user.profile.bio_courte, bio_600)
        self.assertTrue(bool(self.user.profile.photo))

        # Affichage public sur /p/<username>/ : bio 600 car. visible, nom complet privé absent
        self.client.logout()
        r_pub = self.client.get(f"/p/{self.user.username}/")
        self.assertEqual(r_pub.status_code, 200)
        self.assertContains(r_pub, "Jonathan")
        self.assertContains(r_pub, "Sainte-Émélie")
        self.assertContains(r_pub, bio_600)
        self.assertNotContains(r_pub, "Jonathan SecretFamille")
        self.assertNotContains(r_pub, "jonathan.nouveau@exemple.org")

    def test_qui_suis_je_tronque_proprement_a_600_caracteres(self):
        bio_trop_longue = "B" * 750
        r = self.client.post("/profil/", {
            "action": "fiche_personnelle",
            "prenom": "Jonathan",
            "village": "Sainte-Émélie",
            "courriel": "jonathan@exemple.org",
            "qui_suis_je": bio_trop_longue,
        })
        self.assertRedirects(r, "/profil/", fetch_redirect_response=False)
        self.user.profile.refresh_from_db()
        self.assertEqual(len(self.user.profile.bio_courte), 600)


@override_settings(MEDIA_ROOT=MEDIA_TMP)
class InterfaceSimplifieeEtIsolationTest(TestCase):
    def setUp(self):
        self.user = _creer_membre("jonathan", "Jonathan", "Sainte-Émélie", "NomPrive")
        self.client.force_login(self.user)

    @override_settings(MICRO_OUVERT_UI_SIMPLIFIEE=True)
    def test_mode_simplifie_entete_navigation_mon_almanak_et_reglages(self):
        # Mon Almanak
        r_profil = self.client.get("/profil/")
        self.assertEqual(r_profil.status_code, 200)
        # En-tête NeoVillage sans logo SVG Almanak
        self.assertContains(r_profil, '<a href="https://neovillage.org" class="nav-logo nav-logo--nv">Néovillage</a>')
        self.assertNotContains(r_profil, "Neo Village")
        self.assertNotContains(r_profil, 'class="lg-trait"')
        # Navigation unifiée (Mur V1 du 17/12 + calendrier du 21/12) : 5 onglets
        for onglet in (">Le Mur</a>", ">Micro Ouvert</a>", ">Salons</a>", ">Calendrier</a>", ">Mon Profil</a>"):
            self.assertContains(r_profil, onglet)
        for retire_nav in (">Pionniers</a>", ">Le Parvis</a>", ">Messages</a>", 'class="badge-pionnier'):
            self.assertNotContains(r_profil, retire_nav)
        # Contenu Mon Almanak simplifié présent et éléments retirés absents
        self.assertContains(r_profil, "Jonathan de Sainte-Émélie")
        self.assertContains(r_profil, "Qui suis-je?")
        self.assertContains(r_profil, "Mes contributions")
        for retire_profil in (
            "Mon offre", "Score Orenda", "hero-orenda", "Mes collaborateurs",
            "Tout-doux", "Sur la Table", "Brief du matin", 'id="widget-qdj"',
            'id="voute-details"',
        ):
            self.assertNotContains(r_profil, retire_profil)

        # Réglages simplifiés
        r_reg = self.client.get("/reglages/")
        self.assertEqual(r_reg.status_code, 200)
        self.assertContains(r_reg, "Mot de passe")
        self.assertContains(r_reg, "Mes droits &amp; données")
        for retire_reg in (">Ma voûte</a>", ">Profil d'artiste</a>", ">Mes widgets</a>"):
            self.assertNotContains(r_reg, retire_reg)

        # Micro Ouvert : slogan principal + intelligence collective + zéro « Neo Village » en deux mots
        r_q = self.client.get("/questions/")
        self.assertEqual(r_q.status_code, 200)
        self.assertContains(r_q, "Le village prend la parole.")
        self.assertContains(r_q, "S'entraîner à l'intelligence collective.")
        self.assertNotContains(r_q, "Neo Village")

        # Invités : formulations uniformisées, notice de responsabilité, aucune limite numérique
        r_inv = self.client.get("/inviter/")
        self.assertEqual(r_inv.status_code, 200)
        self.assertContains(r_inv, "Inviter quelqu'un dans le néovillage")
        self.assertContains(r_inv, "Qui a invité qui?")
        self.assertContains(r_inv, "Chaque invitation est associée à la personne qui l'a créée.")
        self.assertContains(r_inv, "nous sommes tous responsables des personnes que nous accueillons dans notre communauté.")
        self.assertNotContains(r_inv, "Neo Village")

        for idx in range(12):
            r_post_inv = self.client.post("/inviter/", {"prenom": f"Voisin{idx}"})
            self.assertEqual(r_post_inv.status_code, 302)
        self.assertEqual(Invitation.objects.filter(parrain=self.user).count(), 12)

        # Accueil, connexion, inscription, portrait public et manifeste PWA : zéro « Neo Village » en deux mots
        self.client.logout()
        for url_pub in ("/", "/connexion/", "/inscription/", f"/p/{self.user.username}/", "/manifest.webmanifest"):
            r_p = self.client.get(url_pub)
            self.assertEqual(r_p.status_code, 200, url_pub)
            self.assertNotContains(r_p, "Neo Village", msg_prefix=url_pub)

        self.client.force_login(self.user)
        self.assertEqual(self.client.get("/api/portraits/").status_code, 200)
        self.assertEqual(self.client.get("/api/micro-ouvert/accueil/").status_code, 200)

    @override_settings(MICRO_OUVERT_UI_SIMPLIFIEE=False)
    def test_mode_complet_almanak_intact_par_defaut(self):
        r_profil = self.client.get("/profil/")
        self.assertEqual(r_profil.status_code, 200)
        self.assertContains(r_profil, 'class="lg-trait"')
        # La navigation est la même dans les deux modes depuis le Mur V1 (17/12/26)
        for onglet in (">Le Mur</a>", ">Micro Ouvert</a>", ">Salons</a>", ">Calendrier</a>", ">Mon Profil</a>"):
            self.assertContains(r_profil, onglet)
        self.assertContains(r_profil, 'class="hero-orenda"')


@override_settings(
    MEDIA_ROOT=MEDIA_TMP,
    MICRO_OUVERT_ROOT=MICRO_TMP,
    MICRO_OUVERT_ACCEL_PREFIX="",
    MICRO_OUVERT_UI_SIMPLIFIEE=True,
)
class MediasPrivesIntactsTest(TestCase):
    def test_media_prive_reste_protege_en_mode_simplifie(self):
        proprio = _creer_membre("proprio", "Claire", "Rawdon")
        autre = _creer_membre("autre", "Marc", "Alma")
        rep = ReponseQDJ.objects.create(
            user=proprio,
            question_id="ici",
            question_texte="Qu'est-ce qui te garde ici ?",
            consent_profil=False,
            consent_accueil=False,
            publie=True,
            audio=SimpleUploadedFile("voix.mp3", b"ID3" + b"\x00" * 64, content_type="audio/mpeg"),
        )
        url = rep.audio.url
        self.assertTrue(url.startswith("/micro-ouvert/media/"))

        # Anonyme → 404
        self.assertEqual(self.client.get(url).status_code, 404)
        # Autre membre → 404
        self.client.force_login(autre)
        self.assertEqual(self.client.get(url).status_code, 404)
        # Propriétaire → 200
        self.client.force_login(proprio)
        r_ok = self.client.get(url)
        self.assertEqual(r_ok.status_code, 200)
        r_ok.close()


class PortabiliteBetaTest(TestCase):
    def test_export_validation_import_idempotent_et_confidentialite_preservee(self):
        import json
        import tarfile
        from django.core.management import call_command
        from .models import ResonanceMicroOuvert
        from .portabilite_beta import ErreurPortabiliteBeta, importer_donnees_beta

        with tempfile.TemporaryDirectory() as tmp_src, tempfile.TemporaryDirectory() as tmp_dst:
            src_media = Path(tmp_src) / "media"
            src_micro = Path(tmp_src) / "micro_ouvert"
            dst_media = Path(tmp_dst) / "media"
            dst_micro = Path(tmp_dst) / "micro_ouvert"
            archive_path = Path(tmp_src) / "export_beta.tar.gz"

            with override_settings(
                MEDIA_ROOT=src_media,
                MICRO_OUVERT_ROOT=src_micro,
                MICRO_OUVERT_ACCEL_PREFIX="",
                MICRO_OUVERT_UI_SIMPLIFIEE=True,
            ):
                # Compte fictif à exclure + chaîne réelle Jonathan → Marie → Pierre
                _creer_membre("demo_village", "Démo", "Fictif")
                jonathan = _creer_membre("jonathan", "Jonathan", "Sainte-Émélie", "JonathanPrivé", "jonathan@exemple.org")
                bio_580 = "V" * 580
                jonathan.profile.bio_courte = bio_580
                jonathan.profile.photo.save(
                    "jonathan.png",
                    SimpleUploadedFile("jonathan.png", _image_png_bytes(), content_type="image/png"),
                    save=True,
                )

                marie = _creer_membre("marie", "Marie", "Rawdon", "MariePrivée", "marie@exemple.org", parrain=jonathan)
                pierre = _creer_membre("pierre", "Pierre", "Joliette", "PierrePrivé", "pierre@exemple.org", parrain=marie)

                inv_m = Invitation.objects.create(
                    parrain=jonathan, prenom="Marie", nom_complet="MariePrivée",
                    village="Rawdon", courriel="marie@exemple.org", utilisee_par=marie,
                )
                inv_attente = Invitation.objects.create(
                    parrain=marie, prenom="Paul", village="Alma",
                )

                # Contribution publique + contribution PRIVÉE (ne doit jamais devenir publique)
                rep_pub = ReponseQDJ.objects.create(
                    user=jonathan,
                    question_id="renaissance",
                    question_texte="Si tu pouvais rebâtir une chose ?",
                    corps="Une place publique vivante.",
                    publie=True,
                    consent_profil=True,
                    consent_accueil=True,
                    video=SimpleUploadedFile("pub.mp4", b"\x00\x00\x00\x18ftypmp42" + b"A" * 64, content_type="video/mp4"),
                )
                rep_privee = ReponseQDJ.objects.create(
                    user=marie,
                    question_id="ici",
                    question_texte="Qu'est-ce qui te garde ici ?",
                    corps="Note personnelle gardée pour moi.",
                    publie=True,
                    consent_profil=False,
                    consent_accueil=False,
                    audio=SimpleUploadedFile("prive.mp3", b"ID3" + b"B" * 64, content_type="audio/mpeg"),
                )
                ResonanceMicroOuvert.objects.create(user=pierre, reponse=rep_pub, type="resonance")

                call_command(
                    "exporter_beta_neovillage",
                    sortie=str(archive_path),
                    exclure_comptes="demo_village",
                    stdout=io.StringIO(),
                )
                self.assertTrue(archive_path.is_file())

            # Purge totale de la base pour simuler un environnement officiel distinct
            ResonanceMicroOuvert.objects.all().delete()
            ReponseQDJ.objects.all().delete()
            Invitation.objects.all().delete()
            User.objects.all().delete()
            self.assertEqual(User.objects.count(), 0)

            with override_settings(
                MEDIA_ROOT=dst_media,
                MICRO_OUVERT_ROOT=dst_micro,
                MICRO_OUVERT_ACCEL_PREFIX="",
                MICRO_OUVERT_UI_SIMPLIFIEE=True,
            ):
                # 1. Validation à blanc : aucune écriture en base ni sur disque
                res_val = importer_donnees_beta(archive_path, valider_seulement=True)
                self.assertEqual(res_val["mode"], "validation_seule")
                self.assertEqual(User.objects.count(), 0)

                # 2. Première importation réelle
                res_imp1 = importer_donnees_beta(archive_path)
                self.assertEqual(res_imp1["compteurs"]["membres_crees"], 3)
                self.assertEqual(res_imp1["compteurs"]["invitations_creees"], 2)
                self.assertEqual(res_imp1["compteurs"]["reponses_creees"], 2)
                self.assertEqual(res_imp1["compteurs"]["resonances_creees"], 1)

                # 3. Seconde importation répétée : idempotence stricte (zéro doublon)
                res_imp2 = importer_donnees_beta(archive_path)
                self.assertEqual(res_imp2["compteurs"]["membres_crees"], 0)
                self.assertEqual(res_imp2["compteurs"]["membres_mis_a_jour"], 3)
                self.assertEqual(User.objects.count(), 3)
                self.assertFalse(User.objects.filter(username="demo_village").exists())
                self.assertEqual(Invitation.objects.count(), 2)
                self.assertEqual(ReponseQDJ.objects.count(), 2)
                self.assertEqual(ResonanceMicroOuvert.objects.count(), 1)

                # 4. Relations, mot de passe, bio 580 car. et isolement des médias vérifiés
                j_dst = User.objects.get(email="jonathan@exemple.org")
                m_dst = User.objects.get(email="marie@exemple.org")
                p_dst = User.objects.get(email="pierre@exemple.org")
                self.assertEqual(m_dst.profile.parrain, j_dst)
                self.assertEqual(p_dst.profile.parrain, m_dst)
                self.assertEqual(j_dst.profile.bio_courte, bio_580)
                self.assertEqual(j_dst.last_name, "JonathanPrivé")
                self.assertTrue(self.client.login(username="jonathan", password="motdepasse-long-123"))
                self.client.logout()
                self.assertTrue(Invitation.objects.filter(jeton=inv_m.jeton, utilisee_par=m_dst).exists())
                self.assertTrue(Invitation.objects.filter(jeton=inv_attente.jeton, utilisee_par__isnull=True).exists())

                # Photo publique dans MEDIA_ROOT ; médias QDJ uniquement dans MICRO_OUVERT_ROOT
                self.assertTrue((dst_media / j_dst.profile.photo.name).is_file())
                rep_priv_dst = ReponseQDJ.objects.get(user=m_dst, question_id="ici")
                self.assertFalse(rep_priv_dst.consent_profil)
                self.assertFalse(rep_priv_dst.consent_accueil)
                self.assertTrue((dst_micro / rep_priv_dst.audio.name).is_file())
                self.assertFalse((dst_media / rep_priv_dst.audio.name).exists())

                # Le média privé reste inaccessible aux tiers après importation (404)
                self.assertEqual(self.client.get(rep_priv_dst.audio.url).status_code, 404)
                self.client.force_login(j_dst)
                self.assertEqual(self.client.get(rep_priv_dst.audio.url).status_code, 404)
                self.client.force_login(m_dst)
                r_priv_ok = self.client.get(rep_priv_dst.audio.url)
                self.assertEqual(r_priv_ok.status_code, 200)
                r_priv_ok.close()

                # 5. Une archive dont un consentement est manquant est rejetée avant écriture
                archive_alt = Path(tmp_dst) / "alt.tar.gz"
                with tarfile.open(archive_path, "r:gz") as tf_in:
                    man = json.loads(tf_in.extractfile("manifest.json").read().decode("utf-8"))
                man["reponses_qdj"][1]["consent_profil"] = None
                raw_bad = json.dumps(man).encode("utf-8")
                with tarfile.open(archive_alt, "w:gz") as tf_out:
                    ti = tarfile.TarInfo("manifest.json")
                    ti.size = len(raw_bad)
                    tf_out.addfile(ti, io.BytesIO(raw_bad))
                with self.assertRaises(ErreurPortabiliteBeta):
                    importer_donnees_beta(archive_alt)


@override_settings(
    MEDIA_ROOT=MEDIA_TMP,
    MICRO_OUVERT_ROOT=MICRO_TMP,
    MICRO_OUVERT_ACCEL_PREFIX="",
    MICRO_OUVERT_UI_SIMPLIFIEE=True,
)
class ConsentementInscriptionEtTracabiliteTest(TestCase):
    def test_case_consentement_non_precochee_a_l_inscription(self):
        import re as _re
        r = self.client.get("/inscription/")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode("utf-8")
        m = _re.search(r'<input[^>]*name="consentement_publication"[^>]*>', html)
        self.assertIsNotNone(m, "Case consentement_publication absente sur /inscription/")
        self.assertNotIn("checked", m.group(0), "La case de consentement ne doit jamais être précochée.")

    def test_inscription_seule_sans_case_ne_vaut_jamais_autorisation(self):
        from .consentements import a_consentement_publication
        from .models import ConsentementPublication

        r = self.client.post("/inscription/", {
            "prenom": "Nadia",
            "village": "Joliette",
            "courriel": "nadia@exemple.org",
            "password": "mot-de-passe-nadia-123",
            # consentement_publication volontairement absent
        })
        self.assertRedirects(r, "/accueil-alma/", fetch_redirect_response=False)
        nadia = User.objects.get(email="nadia@exemple.org")
        self.assertFalse(a_consentement_publication(nadia))
        self.assertEqual(ConsentementPublication.objects.filter(user=nadia).count(), 0)

        # Sur /questions/repondre/, la case « Visible sur mon profil public » n'est pas précochée
        import re as _re
        r_rep = self.client.get("/questions/repondre/")
        self.assertEqual(r_rep.status_code, 200)
        m = _re.search(r'<input[^>]*id="consent-profil"[^>]*>', r_rep.content.decode("utf-8"))
        self.assertIsNotNone(m)
        self.assertNotIn("checked", m.group(0))

    def test_consentement_explicite_enregistre_consultable_exportable_et_revocable(self):
        from .consentements import a_consentement_publication
        from .models import CONSENTEMENT_PUBLICATION_VERSION, ConsentementPublication

        r = self.client.post("/inscription/", {
            "prenom": "Hugo",
            "village": "Rawdon",
            "courriel": "hugo@exemple.org",
            "password": "mot-de-passe-hugo-123",
            "consentement_publication": "1",
        })
        self.assertRedirects(r, "/accueil-alma/", fetch_redirect_response=False)
        hugo = User.objects.get(email="hugo@exemple.org")
        self.assertTrue(a_consentement_publication(hugo))

        preuve = ConsentementPublication.objects.get(user=hugo)
        self.assertTrue(preuve.accorde)
        self.assertEqual(preuve.version, CONSENTEMENT_PUBLICATION_VERSION)
        self.assertEqual(preuve.source, ConsentementPublication.SOURCE_INSCRIPTION)
        self.assertIn("hugo@exemple.org", preuve.identite_membre)
        self.assertIn("publier et republier", preuve.texte_consentement)
        self.assertIsNotNone(preuve.created)

        # Preuve consultable par le membre sur /mes-droits/ et dans l'export JSON
        r_droits = self.client.get("/mes-droits/")
        self.assertEqual(r_droits.status_code, 200)
        self.assertContains(r_droits, "Autorisation active")
        self.assertContains(r_droits, CONSENTEMENT_PUBLICATION_VERSION)
        self.assertContains(r_droits, "hugo@exemple.org")

        export_json = self.client.get("/api/profil/exporter/").json()
        self.assertEqual(len(export_json["consentements_publication"]), 1)
        self.assertTrue(export_json["consentements_publication"][0]["accorde"])

        # Création d'une contribution publique puis retrait du consentement sur /mes-droits/
        rep = ReponseQDJ.objects.create(
            user=hugo,
            question_id="ici",
            question_texte="Qu'est-ce qui te garde ici ?",
            consent_profil=True,
            consent_accueil=True,
            publie=True,
        )
        r_retrait = self.client.post("/mes-droits/", {"action": "retirer_consentement"})
        self.assertRedirects(r_retrait, "/mes-droits/", fetch_redirect_response=False)
        self.assertFalse(a_consentement_publication(hugo))
        self.assertEqual(ConsentementPublication.objects.filter(user=hugo).count(), 2)
        rep.refresh_from_db()
        self.assertFalse(rep.consent_profil)
        self.assertFalse(rep.consent_accueil)


@override_settings(
    MEDIA_ROOT=MEDIA_TMP,
    MICRO_OUVERT_ROOT=MICRO_TMP,
    MICRO_OUVERT_ACCEL_PREFIX="",
    MICRO_OUVERT_UI_SIMPLIFIEE=True,
)
class PoserQuestionVillageTest(TestCase):
    def setUp(self):
        self.membre = _creer_membre("sophie", "Sophie", "Sainte-Émélie")
        self.client.force_login(self.membre)

    def test_poser_question_avec_phrase_cle_et_extension_ia(self):
        from unittest.mock import patch
        from .models import QuestionVillage
        from .questions_village import creer_question_village

        # Le bouton est visible sur /questions/ et les 3 affiches du jour restent intactes
        r_liste = self.client.get("/questions/")
        self.assertContains(r_liste, "Poser une question au village")
        self.assertContains(r_liste, "data-affiche", count=3)

        r_get = self.client.get("/questions/poser/")
        self.assertEqual(r_get.status_code, 200)
        self.assertContains(r_get, 'name="texte"')
        self.assertContains(r_get, 'name="phrase_cle"')

        r_post = self.client.post("/questions/poser/", {
            "texte": "Quelle entraide concrète aimerais-tu bâtir dans notre village cet hiver ?",
            "phrase_cle": "Entraide d'hiver au village",
        })
        qv = QuestionVillage.objects.get(auteur=self.membre)
        self.assertEqual(qv.phrase_cle, "Entraide d'hiver au village")
        self.assertEqual(qv.source_phrase_cle, QuestionVillage.SOURCE_MEMBRE)
        self.assertRedirects(r_post, f"/questions/?q={qv.slug}", fetch_redirect_response=False)

        # Visible sur /questions/, /questions/?q=<slug> et /questions/repondre/?q=<slug>
        r_apres = self.client.get("/questions/")
        self.assertContains(r_apres, "Questions posées au village")
        self.assertContains(r_apres, "Entraide d&#x27;hiver au village")
        self.assertContains(r_apres, "Proposée par Sophie")

        r_rep = self.client.get(f"/questions/repondre/?q={qv.slug}")
        self.assertEqual(r_rep.status_code, 200)
        self.assertContains(r_rep, qv.texte)
        self.assertContains(r_rep, "Entraide d&#x27;hiver au village")

        # Sans phrase-clé : source_phrase_cle == 'aucune' en v1, et point d'extension IA prêt
        qv_sans = creer_question_village(self.membre, "Quel lieu de rencontre nous manque ici ?")
        self.assertEqual(qv_sans.phrase_cle, "")
        self.assertEqual(qv_sans.source_phrase_cle, QuestionVillage.SOURCE_AUCUNE)

        with patch("profiles.questions_village.generer_phrase_cle_ia", return_value="Lieu de rencontre"):
            qv_ia = creer_question_village(self.membre, "Où aimerais-tu retrouver tes voisins le dimanche ?")
        self.assertEqual(qv_ia.phrase_cle, "Lieu de rencontre")
        self.assertEqual(qv_ia.source_phrase_cle, QuestionVillage.SOURCE_IA)


@override_settings(
    MEDIA_ROOT=MEDIA_TMP,
    MICRO_OUVERT_ROOT=MICRO_TMP,
    MICRO_OUVERT_ACCEL_PREFIX="",
    MICRO_OUVERT_UI_SIMPLIFIEE=True,
)
class ExperienceVideoExclusiveTest(TestCase):
    def setUp(self):
        self.membre = _creer_membre("lucas", "Lucas", "Rawdon")
        self.client.force_login(self.membre)

    def test_interface_video_exclusive_publication_lecture_et_preservation_anciens_contenus(self):
        from .fixtures_medias_test import octets_mp4

        # Anciennes contributions audio et texte déjà en base : préservées et consultables
        autre = _creer_membre("ancien", "Camille", "Alma")
        rep_texte = ReponseQDJ.objects.create(
            user=autre,
            question_id="matin",
            question_texte="Qu'est-ce qui te fait sortir du lit ?",
            corps="Le café partagé au marché.",
            publie=True,
            consent_profil=True,
        )
        rep_audio = ReponseQDJ.objects.create(
            user=autre,
            question_id="ici",
            question_texte="Qu'est-ce qui te garde ici ?",
            corps="Les rivières.",
            audio=SimpleUploadedFile("ancien.mp3", b"ID3" + b"\x00" * 64, content_type="audio/mpeg"),
            publie=True,
            consent_profil=True,
        )

        r_mur = self.client.get("/questions/")
        self.assertContains(r_mur, "Le café partagé au marché.")
        self.assertContains(r_mur, "Les rivières.")

        # Sur /questions/repondre/ : les trois formats sont ouverts (Vidéo, Vocal, Texte)
        r_form = self.client.get("/questions/repondre/?q=medaille")
        self.assertEqual(r_form.status_code, 200)
        self.assertContains(r_form, "Me filmer (environ 1 min)")
        self.assertContains(r_form, 'capture="user"')
        self.assertContains(r_form, 'data-panneau="vocal"')
        self.assertContains(r_form, 'data-panneau="texte"')
        self.assertContains(r_form, 'name="corps"')

        # Envoi complètement vide (ni vidéo, ni vocal, ni texte) : refusé proprement
        r_vide = self.client.post("/questions/repondre/", {
            "question_id": "medaille",
            "corps": "   ",
            "consent_profil": "1",
        })
        self.assertEqual(r_vide.status_code, 200)
        self.assertContains(r_vide, "Écris ta réponse, filme une vidéo ou enregistre un message vocal")
        self.assertFalse(ReponseQDJ.objects.filter(user=self.membre, question_id="medaille").exists())

        # Publication d'une vraie vidéo MP4 et lecture Range 206
        vid = SimpleUploadedFile("reponse.mp4", octets_mp4(), content_type="video/mp4")
        r_ok = self.client.post("/questions/repondre/", {
            "question_id": "medaille",
            "citation": "Merci à notre brigadier du village",
            "consent_profil": "1",
            "video": vid,
        })
        self.assertRedirects(r_ok, "/questions/merci/?q=medaille", fetch_redirect_response=False)
        rep_vid = ReponseQDJ.objects.get(user=self.membre, question_id="medaille")
        self.assertTrue(bool(rep_vid.video))
        self.assertEqual(rep_vid.type_reponse(), "video")

        # Lecture HTTP 200 + HTTP Range 206 fonctionnelle
        r_media = self.client.get(rep_vid.video.url, HTTP_RANGE="bytes=0-127")
        self.assertEqual(r_media.status_code, 206)
        r_media.close()

        # Les anciennes réponses audio et texte sont toujours intactes
        self.assertTrue(ReponseQDJ.objects.filter(pk=rep_texte.pk).exists())
        self.assertTrue(ReponseQDJ.objects.filter(pk=rep_audio.pk).exists())

    def test_enregistrement_camera_direct_safari_pwa_fmp4_et_hevc_iphone(self):
        import json
        import subprocess
        from . import medias

        r_form = self.client.get("/questions/repondre/?q=ici")
        self.assertEqual(r_form.status_code, 200)
        self.assertEqual(r_form["Permissions-Policy"], "camera=(self), microphone=(self)")
        html = r_form.content.decode("utf-8")

        # Studio caméra direct présent et jamais masqué par @media (hover: hover) and (pointer: fine)
        for attendu in (
            'id="btn-camera-direct"',
            'id="studio-direct"',
            'id="camera-direct"',
            'id="btn-enregistrer-video"',
            'id="btn-tourner-camera"',
            "navigator.mediaDevices.getUserMedia",
            "new MediaRecorder",
            "Ou importer une vidéo déjà filmée",
        ):
            self.assertIn(attendu, html)
        self.assertNotIn("@media (hover: hover) and (pointer: fine)", html)

        ffprobe, ffmpeg = medias.outils_ffmpeg()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # 1. MP4 fragmenté produit par MediaRecorder sous Safari iPhone / PWA iOS
            fmp4_path = tmp_dir / "safari_mediarecorder.mp4"
            subprocess.run(
                [
                    ffmpeg, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "color=c=0x2e4a33:s=480x640:d=1.2:r=24",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                    "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-movflags", "frag_keyframe+empty_moov+default_base_moof",
                    str(fmp4_path),
                ],
                check=True,
            )
            r_fmp4 = self.client.post("/questions/repondre/", {
                "question_id": "ici",
                "citation": "Filmé en direct depuis Safari iPhone",
                "consent_profil": "1",
                "video": SimpleUploadedFile("micro-ouvert.mp4", fmp4_path.read_bytes(), content_type="video/mp4"),
            })
            self.assertRedirects(r_fmp4, "/questions/merci/?q=ici", fetch_redirect_response=False)
            rep_fmp4 = ReponseQDJ.objects.get(user=self.membre, question_id="ici")
            r_play1 = self.client.get(rep_fmp4.video.url, HTTP_RANGE="bytes=0-255")
            self.assertEqual(r_play1.status_code, 206)
            r_play1.close()

            # 2. MOV HEVC (H.265) natif d'appareil photo iPhone (repli système) -> converti en H.264 .mp4 universel
            enc_check = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True)
            if "libx265" in (enc_check.stdout or ""):
                hevc_mov = tmp_dir / "iphone_hevc.mov"
                subprocess.run(
                    [
                        ffmpeg, "-y", "-v", "error",
                        "-f", "lavfi", "-i", "color=c=0x884422:s=480x640:d=1.2:r=24",
                        "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                        "-shortest", "-c:v", "libx265", "-tag:v", "hvc1", "-c:a", "aac",
                        str(hevc_mov),
                    ],
                    check=True,
                )
                r_hevc = self.client.post("/questions/repondre/", {
                    "question_id": "projet",
                    "citation": "Repli appareil photo iPhone HEVC",
                    "consent_profil": "1",
                    "video": SimpleUploadedFile("trim.MOV", hevc_mov.read_bytes(), content_type="video/quicktime"),
                })
                self.assertRedirects(r_hevc, "/questions/merci/?q=projet", fetch_redirect_response=False)
                rep_hevc = ReponseQDJ.objects.get(user=self.membre, question_id="projet")
                self.assertTrue(rep_hevc.video.name.endswith(".mp4"))
                chemin_out = Path(MICRO_TMP) / rep_hevc.video.name
                sonde = json.loads(
                    subprocess.check_output(
                        [ffprobe, "-v", "error", "-print_format", "json", "-show_streams", str(chemin_out)],
                        text=True,
                    )
                )
                codecs = {s.get("codec_name") for s in sonde["streams"]}
                self.assertIn("h264", codecs)
                self.assertNotIn("hevc", codecs)


@override_settings(MICRO_OUVERT_UI_SIMPLIFIEE=True)
class AccueilSimplifieDeuxLignesTest(TestCase):
    """Validation du Livrable 1 : page d'accueil réduite strictement à deux lignes."""

    def test_accueil_anonyme_affiche_exactement_deux_lignes_et_conserve_navigation(self):
        from datetime import date, timedelta
        from .models import Evenement

        vedette = _creer_membre("vedette_test", "Léon", "Sutton")
        vedette.profile.est_en_vedette = True
        vedette.profile.bio_courte = "Bio vedette qui ne doit pas apparaître sur l'accueil simplifié."
        vedette.profile.save()
        Evenement.objects.create(
            titre="Rassemblement non affiché sur accueil simplifié",
            date_debut=date.today() + timedelta(days=5),
            lieu="Sutton",
        )

        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        # Les deux seules phrases d'accroche demandées, une par ligne
        self.assertContains(r, 'class="nv-accueil-ligne-1">Le village prend la parole.</h1>')
        self.assertContains(r, 'class="nv-accueil-ligne-2">2 minutes avec nous.</p>')
        # Textes explicatifs superflus et blocs éditoriaux secondaires supprimés sur l'accueil
        for texte_retire in (
            "Micro Ouvert est une porte d'entrée simple",
            "S'entraîner à l'intelligence collective.",
            "Pionnier en vedette",
            "Bio vedette qui ne doit pas apparaître",
            "Prochains rassemblements",
            "Rassemblement non affiché sur accueil simplifié",
        ):
            self.assertNotContains(r, texte_retire)
        # Fonctionnalités d'inscription, de connexion et de navigation conservées
        self.assertContains(r, 'href="/questions/"')
        self.assertContains(r, 'href="/inscription/"')
        self.assertContains(r, 'href="/connexion/"')

    def test_accueil_connecte_redirige_vers_profil_sauf_apercu_explicite(self):
        membre = _creer_membre("visiteur_connecte", "Aline", "Rawdon")
        self.client.force_login(membre)
        self.assertRedirects(self.client.get("/"), "/profil/", fetch_redirect_response=False)
        r_apercu = self.client.get("/?accueil=1")
        self.assertEqual(r_apercu.status_code, 200)
        self.assertContains(r_apercu, "Le village prend la parole.")
        self.assertContains(r_apercu, "2 minutes avec nous.")
        self.assertContains(r_apercu, 'href="/profil/"')

    @override_settings(MICRO_OUVERT_UI_SIMPLIFIEE=False)
    def test_accueil_almanak_principal_intact_hors_mode_simplifie(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Bienvenue sur Almanak")
        self.assertNotContains(r, "2 minutes avec nous.")


