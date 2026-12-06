"""
Chantier collaborateur (30/11/26) — invités sans Bidoo.

Un collaborateur entre par un lien d'invitation d'un pionnier (son parrain),
bâtit son Portrait, participe aux Questions / Micro ouvert et au Parvis,
n'écrit en privé qu'à son parrain et aux admins, et devient pionnier
(même compte) quand il reçoit son Bidoo.
"""
import json
import tempfile
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from profiles.models import (
    UserProfile, Invitation, Salon, MessageSalon, OffreCulturelle, Notification,
)

MEDIA_TMP = tempfile.mkdtemp()

# Aucun appel réseau (Nextcloud, Twenty) pendant les tests.
NC_OK = mock.patch("config.urls._nc_creer_utilisateur", return_value=(True, ""))
VOUTE_COLLAB = mock.patch("config.nextcloud.VouteAdapter.creer_structure_collaborateur", return_value=True)
VOUTE_COMPLETE = mock.patch("config.nextcloud.VouteAdapter.creer_structure", return_value=True)
TWENTY = mock.patch("config.twenty.synchroniser_pionnier")


def _membre(nom, role=UserProfile.MEMBER):
    u = User.objects.create_user(nom, f"{nom}@exemple.org", "motdepasse-123", first_name=nom.capitalize())
    p, _ = UserProfile.objects.get_or_create(user=u)
    p.role = role
    p.save()
    return u


def _collaborateur(nom, parrain):
    u = _membre(nom, UserProfile.COLLABORATEUR)
    u.profile.parrain = parrain
    u.profile.save()
    return u


# ── Rôle ─────────────────────────────────────────────────────────────────────

class RoleCollaborateurTest(TestCase):
    def test_role_existe_et_se_reconnait(self):
        u = _collaborateur("eliott", _membre("steve"))
        self.assertTrue(u.profile.is_collaborateur())
        self.assertFalse(u.profile.is_admin())
        self.assertEqual(u.profile.parrain.username, "steve")

    def test_role_required_member_refuse_un_collaborateur(self):
        from django.http import HttpResponse
        from django.test import RequestFactory
        from profiles.decorators import role_required
        vue = role_required(UserProfile.MEMBER)(lambda r: HttpResponse("ok"))
        req = RequestFactory().get("/x/")
        req.user = _collaborateur("eliott", _membre("steve"))
        self.assertEqual(vue(req).status_code, 302)
        req.user = User.objects.get(username="steve")
        self.assertEqual(vue(req).status_code, 200)


# ── Invitation et inscription ────────────────────────────────────────────────

@override_settings(MEDIA_ROOT=MEDIA_TMP)
class InvitationTest(TestCase):
    def setUp(self):
        self.steve = _membre("steve")

    def test_un_pionnier_genere_un_lien(self):
        self.client.login(username="steve", password="motdepasse-123")
        r = self.client.post("/inviter/", {"prenom": "Eliott", "courriel": "eliott@exemple.org"})
        self.assertEqual(r.status_code, 302)
        inv = Invitation.objects.get(parrain=self.steve)
        self.assertEqual(inv.prenom, "Eliott")
        self.assertTrue(len(inv.jeton) >= 20)
        self.assertIn(f"/rejoindre/collaborateur/{inv.jeton}/", inv.lien())

    def test_un_collaborateur_peut_aussi_inviter(self):
        """Décision produit NeoVillage : chaque membre inscrit peut inviter à son tour."""
        _collaborateur("eliott", self.steve)
        self.client.login(username="eliott", password="motdepasse-123")
        r = self.client.post("/inviter/", {"prenom": "Pierre", "village": "Sainte-Émélie"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Invitation.objects.filter(parrain__username="eliott", prenom="Pierre").exists())

    def test_page_inscription_affiche_le_parrain(self):
        inv = Invitation.objects.create(parrain=self.steve, prenom="Eliott")
        r = self.client.get(f"/rejoindre/collaborateur/{inv.jeton}/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Eliott")
        self.assertContains(r, "Steve")

    def test_jeton_inconnu(self):
        r = self.client.get("/rejoindre/collaborateur/inexistant/")
        self.assertEqual(r.status_code, 404)

    def _inscrire(self, inv, **extra):
        donnees = {"username": "eliott", "password": "un-long-mot-de-passe",
                   "email": "eliott@exemple.org", "entente": "on"}
        donnees.update(extra)
        return self.client.post(f"/rejoindre/collaborateur/{inv.jeton}/", donnees)

    @TWENTY
    @VOUTE_COLLAB
    @NC_OK
    def test_inscription_cree_un_collaborateur(self, nc, voute, twenty):
        inv = Invitation.objects.create(parrain=self.steve, prenom="Eliott")
        r = self._inscrire(inv)
        self.assertRedirects(r, "/bienvenue-collaborateur/", fetch_redirect_response=False)
        u = User.objects.get(username="eliott")
        self.assertEqual(u.profile.role, UserProfile.COLLABORATEUR)
        self.assertEqual(u.profile.parrain, self.steve)
        self.assertIsNotNone(u.profile.entente_acceptee_le)
        self.assertEqual(u.profile.nc_username, "eliott")
        self.assertTrue(u.profile.voute_initialisee)
        inv.refresh_from_db()
        self.assertEqual(inv.utilisee_par, u)
        nc.assert_called_once()
        voute.assert_called_once()
        twenty.assert_called_once()
        self.assertTrue(Notification.objects.filter(user=self.steve, lien="/p/eliott/").exists())

    @TWENTY
    @VOUTE_COLLAB
    @NC_OK
    def test_entente_obligatoire(self, nc, voute, twenty):
        inv = Invitation.objects.create(parrain=self.steve, prenom="Eliott")
        r = self._inscrire(inv, entente="")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(User.objects.filter(username="eliott").exists())
        nc.assert_not_called()

    @TWENTY
    @VOUTE_COLLAB
    @NC_OK
    def test_lien_deja_utilise_refuse(self, nc, voute, twenty):
        inv = Invitation.objects.create(parrain=self.steve, prenom="Eliott")
        self._inscrire(inv)
        self.client.logout()
        r = self._inscrire(inv, username="autre", email="autre@exemple.org")
        self.assertEqual(r.status_code, 410)
        self.assertFalse(User.objects.filter(username="autre").exists())


# ── Cloisonnement ────────────────────────────────────────────────────────────

@override_settings(MEDIA_ROOT=MEDIA_TMP)
class CloisonnementTest(TestCase):
    def setUp(self):
        self.steve = _membre("steve")
        self.eliott = _collaborateur("eliott", self.steve)
        self.client.login(username="eliott", password="motdepasse-123")

    def test_pages_permises(self):
        for chemin in ("/profil/", "/questions/", "/messages/", "/parvis/", "/offre/",
                       "/inviter/", "/p/steve/", "/bienvenue-collaborateur/",
                       "/reglages/?section=agence"):
            r = self.client.get(chemin)
            self.assertEqual(r.status_code, 200, chemin)

    def test_pages_fermees_redirigent(self):
        for chemin in ("/pionniers/", "/mixer/", "/voutes/", "/revue/"):
            r = self.client.get(chemin)
            self.assertRedirects(r, "/profil/", fetch_redirect_response=False, msg_prefix=chemin)

    def test_api_fermees_repondent_403(self):
        for chemin in ("/api/voute/toutdoux/", "/api/voute/escalier/", "/api/calendrier/"):
            r = self.client.get(chemin)
            self.assertEqual(r.status_code, 403, chemin)

    def test_reglages_reserves_aux_pionniers(self):
        r = self.client.get("/reglages/?section=widgets")
        self.assertRedirects(r, "/reglages/?section=agence", fetch_redirect_response=False)

    def test_tableau_de_bord_restreint(self):
        r = self.client.get("/profil/")
        self.assertContains(r, 'id="depot"')
        self.assertContains(r, 'href="/parvis/"')      # l'onglet reste
        self.assertContains(r, 'href="/questions/"')
        for absent in ('id="widget-qdj"', 'id="widget-offre"', 'id="widget-parvis"',
                       'id="voute-details"', 'id="micro-widget"'):
            self.assertNotContains(r, absent)
        self.assertNotContains(r, 'id="widget-toutdoux"')
        self.assertNotContains(r, "<h2>Salon Talk</h2>")
        self.assertNotContains(r, "<h2>Score Orenda</h2>")
        self.assertNotContains(r, 'class="hero-orenda"')

    def test_un_pionnier_garde_tout(self):
        self.client.login(username="steve", password="motdepasse-123")
        self.assertEqual(self.client.get("/pionniers/").status_code, 200)


# ── Le Parvis ────────────────────────────────────────────────────────────────

class PorteInviterTest(TestCase):
    """Test du 30/11/26 : la page d'invitation était introuvable pour le superadmin."""
    LIEN = 'href="/inviter/"   class="nav-tab'

    def test_le_menu_mene_a_inviter_pour_tous_les_membres(self):
        steve = _membre("steve")
        _membre("yonathan", UserProfile.SUPERADMIN)
        _collaborateur("eliott", steve)
        for nom in ("steve", "yonathan", "eliott"):
            self.client.login(username=nom, password="motdepasse-123")
            html = self.client.get("/messages/").content.decode()
            self.assertIn(self.LIEN, html, nom)


class PromesseVouteTest(TestCase):
    def test_l_accueil_dit_la_phrase_de_yonathan(self):
        """Q735 : ne plus promettre un espace « qui n'appartient qu'à toi »."""
        _collaborateur("eliott", _membre("steve"))
        self.client.login(username="eliott", password="motdepasse-123")
        r = self.client.get("/bienvenue-collaborateur/")
        self.assertContains(r, "un espace à ton nom")
        self.assertNotContains(r, "appartient")


class ParvisTest(TestCase):
    def setUp(self):
        self.steve = _membre("steve")
        self.eliott = _collaborateur("eliott", self.steve)

    def test_le_parvis_existe(self):
        parvis = Salon.objects.get(slug="parvis")
        self.assertEqual(parvis.nom, "Le Parvis")
        self.assertEqual(parvis.acces, Salon.TOUS)

    def test_collaborateur_ecrit_au_parvis(self):
        self.client.login(username="eliott", password="motdepasse-123")
        r = self.client.post("/parvis/", {"corps": "Bonjour le village !"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(MessageSalon.objects.filter(auteur=self.eliott, salon__slug="parvis").exists())
        self.client.login(username="steve", password="motdepasse-123")
        self.assertContains(self.client.get("/parvis/"), "Bonjour le village !")

    def test_salon_des_pionniers_ferme_au_collaborateur(self):
        Salon.objects.create(nom="Pionniers", slug="pionniers", acces=Salon.PIONNIERS)
        self.client.login(username="eliott", password="motdepasse-123")
        self.assertEqual(self.client.get("/parvis/pionniers/").status_code, 403)
        self.client.post("/parvis/pionniers/", {"corps": "intrus"})
        self.assertFalse(MessageSalon.objects.filter(corps="intrus").exists())
        self.client.login(username="steve", password="motdepasse-123")
        self.assertEqual(self.client.get("/parvis/pionniers/").status_code, 200)


# ── Messages privés ──────────────────────────────────────────────────────────

class MessagesPrivesTest(TestCase):
    def setUp(self):
        self.steve = _membre("steve")
        self.yonathan = _membre("yonathan", UserProfile.SUPERADMIN)
        self.marie = _membre("marie")
        self.eliott = _collaborateur("eliott", self.steve)
        self.client.login(username="eliott", password="motdepasse-123")

    def _envoyer(self, a):
        return self.client.post(f"/api/messages/{a}/envoyer/", json.dumps({"corps": "allo"}),
                                content_type="application/json")

    def test_au_parrain_permis(self):
        self.assertEqual(self._envoyer("steve").status_code, 200)

    def test_aux_admins_permis(self):
        self.assertEqual(self._envoyer("yonathan").status_code, 200)

    def test_a_un_tiers_refuse(self):
        self.assertEqual(self._envoyer("marie").status_code, 403)
        r = self.client.post("/messages/marie/", {"corps": "allo"})
        self.assertRedirects(r, "/messages/", fetch_redirect_response=False)
        from profiles.models import MessageDirect
        self.assertFalse(MessageDirect.objects.filter(auteur=self.eliott).exists())

    def test_un_pionnier_peut_lui_ecrire(self):
        self.client.login(username="marie", password="motdepasse-123")
        self.assertEqual(self._envoyer("eliott").status_code, 200)


# ── Offre culturelle ─────────────────────────────────────────────────────────

@override_settings(MEDIA_ROOT=MEDIA_TMP)
class OffreTest(TestCase):
    def setUp(self):
        self.eliott = _collaborateur("eliott", _membre("steve"))
        self.client.login(username="eliott", password="motdepasse-123")

    def test_creer_une_offre_visible_sur_le_portrait(self):
        from profiles.models import Vouch
        Vouch.objects.create(source=User.objects.get(username="steve"), cible=self.eliott)
        r = self.client.post("/offre/", {
            "titre": "Atelier d’écriture en forêt", "type": "atelier",
            "description": "Trois heures pour écrire dehors.", "lieu": "Sainte-Émélie",
            "date": "2026-12-12", "prix": "25 $", "publie": "on",
        })
        self.assertEqual(r.status_code, 302)
        offre = OffreCulturelle.objects.get(user=self.eliott)
        self.assertEqual(offre.type, "atelier")
        self.assertContains(self.client.get("/p/eliott/"), "Atelier d’écriture en forêt")

    def test_le_prix_n_est_plus_demande_et_rien_n_est_efface(self):
        o = OffreCulturelle.objects.create(user=self.eliott, titre="Ancienne", prix="25 $")
        self.assertNotContains(self.client.get(f"/offre/?id={o.pk}"), 'name="prix"')
        self.client.post("/offre/", {"id": o.pk, "titre": "Ancienne", "type": "autre"})
        o.refresh_from_db()
        self.assertEqual(o.prix, "25 $")

    def test_offre_non_publiee_cachee(self):
        OffreCulturelle.objects.create(user=self.eliott, titre="Brouillon secret", type="service")
        self.client.logout()
        self.assertNotContains(self.client.get("/p/eliott/"), "Brouillon secret")


# ── Portrait public et API ───────────────────────────────────────────────────

@override_settings(MEDIA_ROOT=MEDIA_TMP)
class PortraitCollaborateurTest(TestCase):
    def setUp(self):
        from profiles.tests import _image_jpeg
        self.steve = _membre("steve")
        self.eliott = _collaborateur("eliott", self.steve)
        for u in (self.steve, self.eliott):
            p = u.profile
            p.onboarding_etape = 4
            p.village = "Joliette"
            p.bio_courte = "Bio"
            p.photo = _image_jpeg()
            p.save()

    def test_api_portraits_donne_le_statut(self):
        d = self.client.get("/api/portraits/").json()
        statuts = {p["id"]: p["statut"] for p in d["portraits"]}
        self.assertEqual(statuts, {"steve": "pionnier", "eliott": "collaborateur"})

    def test_badge_sur_le_portrait(self):
        r = self.client.get("/p/eliott/")
        self.assertContains(r, "Collaborateur")
        self.assertContains(r, "invité par")


# ── Widget « Mes collaborateurs » ────────────────────────────────────────────

class MesCollaborateursTest(TestCase):
    def test_le_parrain_voit_ses_collaborateurs(self):
        steve = _membre("steve")
        _collaborateur("eliott", steve)
        Invitation.objects.create(parrain=steve, prenom="Rachel")
        self.client.login(username="steve", password="motdepasse-123")
        r = self.client.get("/profil/")
        self.assertContains(r, "Mes collaborateurs")
        self.assertContains(r, "Eliott")
        self.assertContains(r, "Rachel")


# ── Twenty ───────────────────────────────────────────────────────────────────

class TwentyCollaborateurTest(TestCase):
    def test_etiquette_et_parrain(self):
        from config import twenty
        eliott = _collaborateur("eliott", _membre("steve"))
        with mock.patch.object(twenty, "TWENTY_API_KEY", "x"), \
             mock.patch.object(twenty, "_chercher_par_courriel", return_value=None), \
             mock.patch.object(twenty, "_envoyer") as envoyer:
            twenty.synchroniser_maintenant(eliott)
        perso = envoyer.call_args[0][3]
        self.assertEqual(perso["etiquettes"], ["COLLABORATEUR"])
        self.assertEqual(perso["parrainAlmanak"], "Steve (steve)")

    def test_promotion_retire_l_etiquette_collaborateur(self):
        from config import twenty
        steve = _membre("steve")
        with mock.patch.object(twenty, "TWENTY_API_KEY", "x"), \
             mock.patch.object(twenty, "_chercher_par_courriel",
                               return_value={"id": "1", "etiquettes": ["COLLABORATEUR", "AUTRE"]}), \
             mock.patch.object(twenty, "_envoyer") as envoyer:
            twenty.synchroniser_maintenant(steve)
        self.assertEqual(sorted(envoyer.call_args[0][3]["etiquettes"]), ["AUTRE", "PIONNIER"])


# ── Passage à pionnier ───────────────────────────────────────────────────────

class PromotionTest(TestCase):
    def setUp(self):
        self.steve = _membre("steve")
        self.eliott = _collaborateur("eliott", self.steve)
        self.eliott.profile.nc_username = "eliott"
        self.eliott.profile.save()
        self.reg = Path(tempfile.mkdtemp()) / "registre_bidoo.json"
        self.reg.write_text(json.dumps({"emis": [
            {"virga": 42, "prenom": "Eliott", "temp_pass": "K7QM-P2XD", "utilise": False}
        ]}), encoding="utf-8")

    @TWENTY
    @VOUTE_COMPLETE
    def test_le_meme_compte_devient_pionnier(self, voute, twenty):
        id_avant = self.eliott.id
        self.client.login(username="eliott", password="motdepasse-123")
        with mock.patch("config.urls.REGISTRE_BIDOO", self.reg), NC_OK as nc:
            r = self.client.post("/rejoindre/", {"etape": "2", "bidoo_num": "42", "temp_pass": "k7qm p2xd"})
            nc.assert_not_called()
        self.assertRedirects(r, "/profil/", fetch_redirect_response=False)
        u = User.objects.get(username="eliott")
        self.assertEqual(u.id, id_avant)
        self.assertEqual(u.profile.role, UserProfile.MEMBER)
        self.assertEqual(User.objects.count(), 2)
        voute.assert_called_once()
        twenty.assert_called_once()
        registre = json.loads(self.reg.read_text(encoding="utf-8"))
        self.assertTrue(registre["emis"][0]["utilise"])
        self.assertEqual(registre["emis"][0]["nc_username"], "eliott")

    @TWENTY
    @VOUTE_COMPLETE
    def test_mauvais_mot_de_passe_temporaire(self, voute, twenty):
        self.client.login(username="eliott", password="motdepasse-123")
        with mock.patch("config.urls.REGISTRE_BIDOO", self.reg):
            r = self.client.post("/rejoindre/", {"etape": "2", "bidoo_num": "42", "temp_pass": "FAUX"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(User.objects.get(username="eliott").profile.role, UserProfile.COLLABORATEUR)


# ── Relecture jusqu'au vouch (Q727) ──────────────────────────────────────────

def _offre_publiee(client, titre="Atelier de chant"):
    return client.post("/offre/", {"titre": titre, "type": "atelier", "publie": "on"})


@override_settings(MEDIA_ROOT=MEDIA_TMP)
class RelectureTest(TestCase):
    def setUp(self):
        self.steve = _membre("steve")
        self.eliott = _collaborateur("eliott", self.steve)

    def test_sans_vouch_l_offre_attend_la_relecture(self):
        self.client.login(username="eliott", password="motdepasse-123")
        _offre_publiee(self.client)
        offre = OffreCulturelle.objects.get(user=self.eliott)
        self.assertFalse(offre.relue)
        self.assertFalse(offre.visible_sur_portrait())
        self.client.logout()
        self.assertNotContains(self.client.get("/p/eliott/"), "Atelier de chant")
        self.assertTrue(Notification.objects.filter(user=self.steve, lien=f"/depot/{offre.pk}/").exists())

    def test_le_parrain_approuve(self):
        self.client.login(username="eliott", password="motdepasse-123")
        _offre_publiee(self.client)
        offre = OffreCulturelle.objects.get(user=self.eliott)
        self.client.login(username="steve", password="motdepasse-123")
        self.assertNotContains(self.client.get("/profil/"), "Atelier de chant")  # plus dans le widget
        self.assertContains(self.client.get(f"/depot/{offre.pk}/"), "Publier sur son Portrait")
        r = self.client.post(f"/offre/{offre.pk}/approuver/")
        self.assertEqual(r.status_code, 302)
        offre.refresh_from_db()
        self.assertTrue(offre.relue)
        self.assertContains(self.client.get("/p/eliott/"), "Atelier de chant")

    def test_un_tiers_ne_peut_pas_approuver(self):
        _membre("marie")
        offre = OffreCulturelle.objects.create(user=self.eliott, titre="X", publie=True)
        self.client.login(username="marie", password="motdepasse-123")
        self.client.post(f"/offre/{offre.pk}/approuver/")
        offre.refresh_from_db()
        self.assertFalse(offre.relue)

    def test_le_vouch_rend_autonome(self):
        from profiles.models import Vouch
        Vouch.objects.create(source=self.steve, cible=self.eliott)
        self.client.login(username="eliott", password="motdepasse-123")
        _offre_publiee(self.client)
        self.assertTrue(OffreCulturelle.objects.get(user=self.eliott).visible_sur_portrait())

    def test_un_pionnier_est_autonome(self):
        self.client.login(username="steve", password="motdepasse-123")
        _offre_publiee(self.client)
        self.assertTrue(OffreCulturelle.objects.get(user=self.steve).visible_sur_portrait())


# ── Pile « Contributions » de la Revue (Q728) ────────────────────────────────

@override_settings(MEDIA_ROOT=MEDIA_TMP)
class PileContributionsTest(TestCase):
    def setUp(self):
        self.yonathan = _membre("yonathan", UserProfile.SUPERADMIN)
        self.yonathan.profile.badge_editeur = True
        self.yonathan.profile.save()
        self.steve = _membre("steve")
        self.offre = OffreCulturelle.objects.create(
            user=self.steve, titre="Spectacle de contes", type="spectacle", publie=True)
        self.brouillon = OffreCulturelle.objects.create(user=self.steve, titre="Brouillon caché")
        self.client.login(username="yonathan", password="motdepasse-123")

    def test_la_pile_montre_les_offres_publiees(self):
        r = self.client.get("/revue/contributions/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Spectacle de contes")
        self.assertNotContains(r, "Brouillon caché")

    def test_reservee_aux_editeurs(self):
        self.client.login(username="steve", password="motdepasse-123")
        r = self.client.get("/revue/contributions/")
        self.assertRedirects(r, "/profil/", fetch_redirect_response=False)

    def test_garder_avec_un_titre_suggere(self):
        self.client.post(f"/revue/contributions/{self.offre.pk}/decider/",
                         {"action": "garder", "titre_suggere": "Contes d'hiver au village"})
        self.offre.refresh_from_db()
        self.assertEqual(self.offre.statut_curation, OffreCulturelle.GARDEE)
        self.assertEqual(self.offre.titre_suggere, "Contes d'hiver au village")
        self.assertEqual(self.offre.curee_par, self.yonathan)

    def test_ecarter_et_vedette(self):
        self.client.post(f"/revue/contributions/{self.offre.pk}/decider/", {"action": "ecarter"})
        self.offre.refresh_from_db()
        self.assertEqual(self.offre.statut_curation, OffreCulturelle.ECARTEE)
        self.client.post(f"/revue/contributions/{self.offre.pk}/decider/", {"action": "vedette"})
        self.offre.refresh_from_db()
        self.assertEqual(self.offre.statut_curation, OffreCulturelle.VEDETTE)

    def test_l_editeur_peut_approuver_une_relecture(self):
        eliott = _collaborateur("eliott", self.steve)
        o = OffreCulturelle.objects.create(user=eliott, titre="Atelier à relire", publie=True)
        self.assertContains(self.client.get("/revue/contributions/"), "Atelier à relire")
        self.client.post(f"/offre/{o.pk}/approuver/")
        o.refresh_from_db()
        self.assertTrue(o.relue)

    def test_api_publique_ne_donne_que_les_gardees(self):
        ecartee = OffreCulturelle.objects.create(user=self.steve, titre="Écartée", publie=True,
                                                 statut_curation=OffreCulturelle.ECARTEE)
        self.client.post(f"/revue/contributions/{self.offre.pk}/decider/",
                         {"action": "garder", "titre_suggere": "Contes d'hiver"})
        self.client.logout()
        d = self.client.get("/api/contributions/").json()
        titres = [c["titre"] for c in d["contributions"]]
        self.assertEqual(titres, ["Contes d'hiver"])
        self.assertEqual(d["contributions"][0]["auteur"]["id"], "steve")
        self.assertNotIn(ecartee.titre, titres)

    def test_api_retire_une_offre_depubliee(self):
        self.offre.statut_curation = OffreCulturelle.GARDEE
        self.offre.publie = False
        self.offre.save()
        self.assertEqual(self.client.get("/api/contributions/").json()["contributions"], [])



# ── Le village atterrit sur la carte ─────────────────────────────────────────

class GeocodageTest(TestCase):
    def test_le_village_donne_des_coordonnees_a_l_api(self):
        eliott = _collaborateur("eliott", _membre("steve"))
        self.client.login(username="eliott", password="motdepasse-123")
        with mock.patch("config.geocodage.geolocaliser", return_value=(46.3175, -73.6458)) as geo:
            self.client.post("/onboarding/", {"etape": "2", "village": "Sainte-Émélie-de-l'Énergie"})
            geo.assert_called_once_with("Sainte-Émélie-de-l'Énergie")
        eliott.profile.refresh_from_db()
        self.assertEqual((eliott.profile.lat, eliott.profile.lon), (46.3175, -73.6458))

    def test_geocodage_inactif_en_test(self):
        from config.geocodage import geolocaliser
        self.assertIsNone(geolocaliser("Joliette"))



# ── Défauts trouvés au test du 30/11/26 ──────────────────────────────────────

class TestDu30NovembreTest(TestCase):
    def setUp(self):
        self.steve = _membre("steve")
        self.inv = Invitation.objects.create(parrain=self.steve, prenom="Eliott")
        self.url = f"/rejoindre/collaborateur/{self.inv.jeton}/"
        self.donnees = {"username": "eliott", "password": "un-long-mot-de-passe",
                        "email": "eliott@exemple.org", "entente": "on"}

    @TWENTY
    @VOUTE_COLLAB
    @NC_OK
    def test_double_envoi_mene_a_l_accueil(self, nc, voute, twenty):
        self.client.post(self.url, self.donnees)
        r = self.client.post(self.url, self.donnees)
        self.assertRedirects(r, "/bienvenue-collaborateur/", fetch_redirect_response=False)

    @NC_OK
    def test_deja_connecte_ne_remplace_pas_la_session(self, nc):
        self.client.login(username="steve", password="motdepasse-123")
        r = self.client.post(self.url, self.donnees)
        self.assertEqual(r.status_code, 409)
        self.assertContains(r, "fenêtre privée", status_code=409)
        self.assertFalse(User.objects.filter(username="eliott").exists())
        nc.assert_not_called()

    def test_la_connexion_se_souvient_de_la_page(self):
        r = self.client.get("/inviter/")
        self.assertRedirects(r, "/connexion/?next=/inviter/", fetch_redirect_response=False)


# ── Dépôt en un geste (30/11/26) ─────────────────────────────────────────────

from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402

DEPOTS_TMP = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=MEDIA_TMP, DEPOTS_ROOT=DEPOTS_TMP)
class DepotTest(TestCase):
    def setUp(self):
        self.steve = _membre("steve")
        self.eliott = _collaborateur("eliott", self.steve)
        self.client.login(username="eliott", password="motdepasse-123")

    def _fichier(self, nom="poeme.txt", octets=b"un poeme"):
        return SimpleUploadedFile(nom, octets)

    def test_texte_seul_avec_titre_tire_de_la_premiere_ligne(self):
        r = self.client.post("/depot/", {"texte": "Chant du soir\nDeuxième ligne"})
        self.assertRedirects(r, "/profil/#depot", fetch_redirect_response=False)
        o = OffreCulturelle.objects.get(user=self.eliott)
        self.assertEqual(o.titre, "Chant du soir")
        self.assertFalse(o.visible_sur_portrait())
        self.assertTrue(Notification.objects.filter(user=self.steve).exists())
        self.assertContains(self.client.get("/profil/"), "Chant du soir")

    def test_titre_fourni_respecte(self):
        self.client.post("/depot/", {"titre": "Mon titre", "texte": "x"})
        self.assertEqual(OffreCulturelle.objects.get().titre, "Mon titre")

    def test_plusieurs_fichiers_sans_texte(self):
        self.client.post("/depot/", {"fichiers": [self._fichier(), self._fichier("affiche.pdf", b"%PDF-1")]})
        o = OffreCulturelle.objects.get()
        self.assertEqual(o.titre, "poeme")
        self.assertEqual(o.fichiers.count(), 2)

    def test_depot_vide_refuse(self):
        self.client.post("/depot/", {"texte": "  "})
        self.assertFalse(OffreCulturelle.objects.exists())

    def test_format_refuse_sans_perdre_le_texte(self):
        for nom in ("page.html", "image.svg", "prog.exe"):
            self.client.post("/depot/", {"texte": "Mon long texte", "fichiers": self._fichier(nom)})
        self.assertFalse(OffreCulturelle.objects.exists())
        self.assertContains(self.client.get("/profil/"), "Mon long texte")

    def test_trop_lourd_refuse(self):
        with mock.patch("profiles.collaborateurs.MAX_DEPOT", 4):
            self.client.post("/depot/", {"fichiers": self._fichier()})
        self.assertFalse(OffreCulturelle.objects.exists())

    def _voir(self, qui, pk):
        self.client.logout()
        if qui:
            self.client.login(username=qui, password="motdepasse-123")
        return self.client.get(f"/depot/fichier/{pk}/").status_code

    def test_fichier_prive_avant_la_relecture(self):
        _membre("marie")
        self.client.post("/depot/", {"fichiers": self._fichier()})
        o = OffreCulturelle.objects.get()
        pk = o.fichiers.get().pk
        self.assertEqual(self._voir(None, pk), 404)
        self.assertEqual(self._voir("marie", pk), 404)
        self.assertEqual(self._voir("steve", pk), 200)   # le parrain relit
        self.assertEqual(self._voir("eliott", pk), 200)
        o.relue = True
        o.save()
        self.assertEqual(self._voir(None, pk), 200)

    def test_retirer_rend_le_depot_invisible(self):
        self.client.post("/depot/", {"fichiers": self._fichier()})
        o = OffreCulturelle.objects.get()
        OffreCulturelle.objects.update(relue=True)
        pk = o.fichiers.get().pk
        self.client.post(f"/depot/{o.pk}/retirer/")
        self.assertEqual(self._voir(None, pk), 404)
        self.assertEqual(self._voir("steve", pk), 404)
        self.assertEqual(self._voir("eliott", pk), 200)

    def test_on_ne_retire_pas_le_depot_d_un_autre(self):
        o = OffreCulturelle.objects.create(user=self.steve, titre="X", publie=True)
        self.assertEqual(self.client.post(f"/depot/{o.pk}/retirer/").status_code, 404)

    def test_le_vouch_publie_tout_de_suite(self):
        from profiles.models import Vouch
        Vouch.objects.create(source=self.steve, cible=self.eliott)
        self.client.post("/depot/", {"texte": "Chant libre"})
        self.client.logout()
        self.assertContains(self.client.get("/p/eliott/"), "Chant libre")

    def test_la_barre_du_portrait_atteint_100(self):
        from profiles.tests import _image_jpeg
        p = self.eliott.profile
        p.nom_artiste, p.village, p.bio_courte, p.offre_culturelle = "E", "Joliette", "Bio", "Contes"
        p.photo = _image_jpeg()
        p.save()
        self.assertEqual(p.pourcentage_profil(), 100)


# ── Photos (4 au plus) et voûte (30/11/26) ───────────────────────────────────

from io import StringIO  # noqa: E402
from django.core.management import call_command  # noqa: E402


class FauxNextcloud:
    """Se comporte comme le vrai serveur : le bot n'a accès qu'à son propre espace."""

    def __init__(self):
        self.dossiers, self.fichiers, self.partages = {"/remote.php/dav/files/bot"}, {}, []

    def _chemin(self, url):
        from urllib.parse import unquote, urlparse
        return unquote(urlparse(url).path).rstrip("/")

    def _r(self, code, texte="", donnees=None):
        r = mock.Mock(status_code=code, text=texte)
        r.json.return_value = {"ocs": {"data": donnees or []}}
        return r

    def request(self, methode, url, **k):
        c = self._chemin(url)
        if methode == "PROPFIND":
            from urllib.parse import quote
            return self._r(207, '<d:multistatus xmlns:d="DAV:">' + "".join(
                f"<d:response><d:href>{quote(f)}</d:href></d:response>"
                for f in self.fichiers if f.startswith(c + "/")) + "</d:multistatus>")
        if not c.startswith("/remote.php/dav/files/bot/"):
            return self._r(403)
        if c in self.dossiers:
            return self._r(405)
        if c.rsplit("/", 1)[0] not in self.dossiers:
            return self._r(409)
        self.dossiers.add(c)
        return self._r(201)

    def put(self, url, data=None, **k):
        c = self._chemin(url)
        if c.rsplit("/", 1)[0] not in self.dossiers:
            return self._r(404)
        self.fichiers[c] = data
        return self._r(201)

    def get(self, url, **k):
        if "files_sharing" in url:
            return self._r(200, donnees=self.partages)
        c = self._chemin(url)
        return self._r(200, self.fichiers[c].decode()) if c in self.fichiers else self._r(404)

    def post(self, url, data=None, **k):
        self.partages.append({"share_with": data["shareWith"], "path": data["path"]})
        return self._r(200)


@override_settings(MEDIA_ROOT=MEDIA_TMP, DEPOTS_ROOT=DEPOTS_TMP)
class VouteDepotTest(TestCase):
    RACINE = "/remote.php/dav/files/bot/Voutes/eliott/Almanak"

    def setUp(self):
        self.nc = FauxNextcloud()
        for cible, valeur in (("requests", self.nc), ("NC_URL", "https://nc.test"),
                              ("VOUTE_USER", "bot"), ("_VOUTE_AUTH", ("bot", "x")),
                              ("NC_USER", "admin"), ("_AUTH", ("admin", "y"))):
            m = mock.patch(f"config.nextcloud.{cible}", valeur)
            m.start()
            self.addCleanup(m.stop)
        self.steve = _membre("steve")
        self.eliott = _collaborateur("eliott", self.steve)
        self.eliott.profile.nc_username = "eliott"
        self.eliott.profile.save()
        self.client.login(username="eliott", password="motdepasse-123")

    def _deposer(self, **k):
        self.client.post("/depot/", {"titre": "Chant: du/soir", "texte": "Un texte", **k})
        return OffreCulturelle.objects.get()

    def test_le_depot_arrive_etiquete_dans_la_voute(self):
        from profiles.voute_depots import copier_depot
        o = self._deposer(fichiers=[SimpleUploadedFile("a.jpg", b"img"), SimpleUploadedFile("b.pdf", b"pdf")])
        self.assertTrue(copier_depot(o))
        o.refresh_from_db()
        self.assertIsNotNone(o.voute_le)
        base = f"/remote.php/dav/files/bot/Voutes/eliott/{o.voute_chemin}"
        md = self.nc.fichiers[f"{base}/dépôt.md"].decode()
        for attendu in ('natures: ["texte", "photo", "document"]', 'parution: "en relecture"', "status: à trier", "Un texte", "type: depot"):
            self.assertIn(attendu, md)
        self.assertEqual(self.nc.fichiers[f"{base}/01 a.jpg"], b"img")
        self.assertNotIn(":", o.voute_chemin)
        self.assertEqual(self.nc.partages, [{"share_with": "eliott", "path": "/Voutes/eliott/Almanak"}])
        self.assertIn(f"{self.RACINE}/Bienvenue.md", self.nc.fichiers)
        for d in ("1-Inbox", "2-Projects", "3-Casquettes", "4-Resources", "5-Archives"):
            self.assertIn(f"{self.RACINE}/{d}/_Contexte.md", self.nc.fichiers)
        self.assertTrue(o.voute_chemin.startswith("Almanak/1-Inbox/"))
        self.assertIn(f"{self.RACINE}/_Contexte.md", self.nc.fichiers)
        index = self.nc.fichiers[f"{self.RACINE}/INDEX.md"].decode()
        self.assertIn(f"- [[{o.voute_chemin.removeprefix('Almanak/')}/dépôt]]", index)
        self.assertNotIn("_Contexte", index)

    def test_le_modele_de_base_est_seme_une_seule_fois(self):
        from config.nextcloud import VouteAdapter
        a = VouteAdapter(self.eliott.profile)
        self.assertTrue(a.creer_structure_collaborateur(prenom="Eliott"))
        for nom in ("_Hub.md", "CLAUDE.md", "SKILLS.md"):
            self.assertIn("Eliott" if nom != "SKILLS.md" else "Traiter l'inbox",
                          self.nc.fichiers[f"{self.RACINE}/{nom}"].decode())
        self.assertNotIn("Yonathan", self.nc.fichiers[f"{self.RACINE}/CLAUDE.md"].decode())
        self.nc.fichiers[f"{self.RACINE}/CLAUDE.md"] = b"mes regles"
        a.creer_structure(prenom="Eliott")
        self.assertEqual(self.nc.fichiers[f"{self.RACINE}/CLAUDE.md"], b"mes regles")

    def test_approuver_met_l_etiquette_a_jour(self):
        from profiles.voute_depots import copier_depot
        o = self._deposer()
        copier_depot(o)
        OffreCulturelle.objects.update(relue=True)
        o = OffreCulturelle.objects.get()
        copier_depot(o)
        fiches = [v.decode() for c, v in self.nc.fichiers.items() if c.endswith("dépôt.md")]
        self.assertEqual(len(fiches), 1)
        self.assertIn('parution: "publié"', fiches[0])

    def test_un_refus_n_est_jamais_affiche_comme_un_succes(self):
        from profiles.voute_depots import copier_depot
        o = self._deposer()
        with mock.patch.object(self.nc, "request", return_value=self.nc._r(403)):
            self.assertFalse(copier_depot(o))
        o.refresh_from_db()
        self.assertIsNone(o.voute_le)
        self.assertFalse(UserProfile.objects.get(user=self.eliott).voute_initialisee)

    def test_reparer_reessaie(self):
        self._deposer()
        call_command("reparer_voutes", stdout=StringIO())
        self.assertIsNotNone(OffreCulturelle.objects.get().voute_le)
        self.assertContains(self.client.get("/profil/"), "dans ta voûte ✓")

    def test_changer_son_nom_nextcloud_n_ouvre_pas_la_voute_d_un_autre(self):
        from config.nextcloud import VouteAdapter
        p = self.steve.profile
        p.nc_username = "eliott"
        self.assertIn("/Voutes/steve/", VouteAdapter(p)._url("Almanak/x.md"))

    def test_la_voute_ne_passe_jamais_par_le_compte_de_yonathan(self):
        from config.nextcloud import VouteAdapter
        a = VouteAdapter(self.eliott.profile)
        self.assertEqual(a._auth, ("bot", "x"))
        with mock.patch.object(self.nc, "post", wraps=self.nc.post) as post:
            self.assertTrue(a.creer_structure(prenom="Eliott"))
        self.assertEqual(post.call_args.kwargs["auth"], ("bot", "x"))
        self.assertTrue(all(c.startswith("/remote.php/dav/files/bot/") for c in self.nc.fichiers))

    def test_sans_acces_du_bot_rien_ne_retombe_dans_admin(self):
        from config.nextcloud import VouteAdapter
        with mock.patch("config.nextcloud.VOUTE_USER", None), mock.patch("config.nextcloud._VOUTE_AUTH", None):
            a = VouteAdapter(self.eliott.profile)
            self.assertFalse(a.creer_structure(prenom="Eliott"))
            self.assertFalse(a.partager())
        self.assertEqual((self.nc.fichiers, self.nc.partages), ({}, []))

    def test_lire_les_acces_du_bot(self):
        from pathlib import Path
        from config.nextcloud import lire_acces_bot
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "acces"
            self.assertEqual(lire_acces_bot(f), (None, None))
            f.write_text("bot:a:b\n", encoding="utf-8")
            self.assertEqual(lire_acces_bot(f), ("bot", "a:b"))
            f.write_text("sans-secret", encoding="utf-8")
            self.assertEqual(lire_acces_bot(f), (None, None))

    def test_quatre_photos_oui_cinq_non(self):
        photos = lambda n: [SimpleUploadedFile(f"{i}.jpg", b"x") for i in range(n)]
        self.client.post("/depot/", {"texte": "Cinq", "fichiers": photos(5)})
        self.assertFalse(OffreCulturelle.objects.exists())
        self.client.post("/depot/", {"texte": "Quatre", "fichiers": photos(4)})
        self.assertEqual(OffreCulturelle.objects.get().fichiers.count(), 4)


# ── Le dépôt comme page (30/11/26) ───────────────────────────────────────────

@override_settings(MEDIA_ROOT=MEDIA_TMP, DEPOTS_ROOT=DEPOTS_TMP)
class PageDepotTest(TestCase):
    def setUp(self):
        self.steve = _membre("steve")
        self.yonathan = _membre("yonathan", UserProfile.SUPERADMIN)
        self.yonathan.profile.badge_editeur = True
        self.yonathan.profile.save()
        _membre("marie")
        self.eliott = _collaborateur("eliott", self.steve)
        self.o = OffreCulturelle.objects.create(user=self.eliott, titre="Chant du soir", publie=True,
                                                description="Chant du soir\nUn vrai texte <script>x</script>")
        self.page = f"/depot/{self.o.pk}/"

    def _comme(self, qui):
        self.client.logout()
        if qui:
            self.client.login(username=qui, password="motdepasse-123")

    def _decider(self, action, **k):
        donnees = {"action": action, "empreinte": OffreCulturelle.objects.get().empreinte(), **k}
        r = self.client.post(f"{self.page}decider/", donnees)
        self.o.refresh_from_db()
        return r

    def test_privee_puis_publique(self):
        for qui, code in ((None, 404), ("marie", 404), ("eliott", 200), ("steve", 200), ("yonathan", 200)):
            self._comme(qui)
            r = self.client.get(self.page)
            self.assertEqual(r.status_code, code, qui)
        self.assertContains(r, "noindex")
        self._decider("portrait")
        self._comme(None)
        r = self.client.get(self.page)
        self.assertContains(r, "index,follow")
        self.assertNotContains(r, 'class="barre"')
        self.assertNotContains(r, "<script>x")

    def test_le_portrait_et_le_site_sont_deux_decisions(self):
        self._comme("yonathan")
        self._decider("portrait")
        self.assertTrue(self.o.relue)
        self.assertEqual(self.o.statut_curation, OffreCulturelle.A_TRIER)
        self.assertEqual(self.client.get("/api/contributions/").json()["contributions"], [])
        self._decider("site")
        self.assertEqual(self.client.get("/api/contributions/").json()["contributions"][0]["id"], self.o.pk)

    def test_un_parrain_ne_decide_pas_pour_le_site(self):
        self._comme("steve")
        self.assertNotContains(self.client.get(self.page), "neovillage.org</button>")
        self.assertEqual(self._decider("site").status_code, 403)
        self.assertFalse(self.o.relue)

    def test_l_auteur_et_un_tiers_ne_decident_pas(self):
        for qui in ("eliott", "marie"):
            self._comme(qui)
            self.assertEqual(self._decider("portrait").status_code, 404)
        self.assertFalse(self.o.relue)

    def test_on_n_approuve_que_ce_qu_on_a_lu(self):
        self._comme("yonathan")
        self._decider("portrait", empreinte="ancienne")
        self.assertFalse(self.o.relue)

    def test_un_depot_retire_ne_s_approuve_pas(self):
        OffreCulturelle.objects.update(publie=False)
        self._comme("yonathan")
        self.assertEqual(self._decider("portrait").status_code, 404)
        self.client.post(f"/offre/{self.o.pk}/approuver/")
        self.o.refresh_from_db()
        self.assertFalse(self.o.relue)

    def test_modifier_remet_le_site_a_decider(self):
        self._comme("yonathan")
        self._decider("site")
        self._comme("eliott")
        self.client.post("/offre/", {"id": self.o.pk, "titre": "Autre", "type": "autre", "publie": "on"})
        self.o.refresh_from_db()
        self.assertEqual(self.o.statut_curation, OffreCulturelle.A_TRIER)
        self.assertFalse(self.o.visible_sur_portrait())

    def test_retirer_du_portrait(self):
        self._comme("yonathan")
        self._decider("site")
        self._decider("retirer")
        self.assertFalse(self.o.visible_sur_portrait())
        self._comme(None)
        self.assertEqual(self.client.get(self.page).status_code, 404)

    def test_le_titre_n_est_pas_repete(self):
        self.assertTrue(self.o.corps().startswith("Un vrai texte"))
