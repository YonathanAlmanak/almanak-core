import json
import tempfile
from datetime import timedelta
from pathlib import Path

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from profiles.models import UserProfile

from .models import NouvelleMunicipale as N, semaine_iso

JETON = "jeton-de-test"
_dossier = tempfile.mkdtemp()
_fichier_jeton = Path(_dossier) / ".admin_token"
_fichier_jeton.write_text(JETON)


def _usager(nom, role, editeur=True):
    u = User.objects.create_user(nom, password="x")
    profil, _ = UserProfile.objects.get_or_create(user=u)
    profil.role = role
    profil.badge_editeur = editeur
    profil.save()
    return u


def _nouvelle(**kw):
    valeurs = {"url": "https://mrcmatawinie.org/a", "titre": "Budget 2027", "emetteur": "MRC de Matawinie", "mrc": "Matawinie"}
    valeurs.update(kw)
    return N.objects.create(**valeurs)


@override_settings(ALMANAK_ADMIN_TOKEN_FILE=str(_fichier_jeton))
class ImportTest(TestCase):
    def _importer(self, nouvelles, jeton=JETON):
        return self.client.post("/api/revue/importer/", data=json.dumps({"nouvelles": nouvelles}),
                                content_type="application/json", HTTP_X_ADMIN_TOKEN=jeton)

    def test_refuse_sans_jeton(self):
        self.assertEqual(self._importer([], jeton="mauvais").status_code, 403)

    def test_import_puis_doublon_ignore(self):
        item = {"url": "https://sutton.ca/x", "titre": "Collecte", "emetteur": "Ville de Sutton", "date_publication": "2026-11-28"}
        r = self._importer([item]).json()
        self.assertEqual((r["creees"], r["ignorees"]), (1, 0))
        r = self._importer([item, {"url": "", "titre": "sans url"}]).json()
        self.assertEqual((r["creees"], r["ignorees"], r["rejetees"]), (0, 1, 1))
        self.assertEqual(N.objects.get().date_publication.isoformat(), "2026-11-28")

    def test_doublon_ne_touche_pas_au_tri(self):
        _nouvelle(url="https://sutton.ca/x", statut=N.ECARTEE)
        self._importer([{"url": "https://sutton.ca/x", "titre": "Nouveau titre", "emetteur": "Sutton"}])
        n = N.objects.get()
        self.assertEqual((n.statut, n.titre), (N.ECARTEE, "Budget 2027"))


@override_settings(ALMANAK_ADMIN_TOKEN_FILE=str(_fichier_jeton))
class PageRevueTest(TestCase):
    def setUp(self):
        self.membre = _usager("membre", UserProfile.MEMBER)
        self.admin = _usager("admin", UserProfile.ADMIN)
        self.super = _usager("super", UserProfile.SUPERADMIN)
        self.n = _nouvelle()

    def test_membre_refuse(self):
        self.client.force_login(self.membre)
        r = self.client.get("/revue/")
        self.assertRedirects(r, "/profil/", fetch_redirect_response=False)

    def test_admin_sans_badge_refuse(self):
        self.client.force_login(_usager("admin2", UserProfile.ADMIN, editeur=False))
        self.assertRedirects(self.client.get("/revue/"), "/profil/", fetch_redirect_response=False)
        self.assertNotContains(self.client.get("/profil/"), 'href="/revue/"')

    def test_membre_avec_badge_refuse(self):
        self.client.force_login(_usager("membre2", UserProfile.MEMBER, editeur=True))
        self.assertRedirects(self.client.get("/revue/"), "/profil/", fetch_redirect_response=False)

    def test_onglet_revue_pour_editeur(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get("/revue/"), 'href="/revue/"')

    def test_anonyme_vers_connexion(self):
        self.assertRedirects(self.client.get("/revue/"), "/connexion/?next=/revue/", fetch_redirect_response=False)

    def test_admin_voit_et_garde(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get("/revue/"), "Budget 2027")
        self.client.post(f"/revue/{self.n.pk}/decider/", {"action": "garder", "resume_village": "Hausse de 2 %.", "semaine": "2026-W49"})
        self.n.refresh_from_db()
        self.assertEqual((self.n.statut, self.n.semaine, self.n.cure_par), (N.RETENUE, "2026-W49", self.admin))
        self.assertEqual(self.n.resume_village, "Hausse de 2 %.")

    def test_admin_ne_peut_pas_valider(self):
        self.client.force_login(self.admin)
        self.client.post(f"/revue/{self.n.pk}/decider/", {"action": "garder", "semaine": "2026-W49"})
        self.client.post("/revue/valider/", {"semaine": "2026-W49"})
        self.n.refresh_from_db()
        self.assertFalse(self.n.validee)

    def test_superadmin_valide(self):
        self.client.force_login(self.super)
        self.client.post(f"/revue/{self.n.pk}/decider/", {"action": "garder", "semaine": "2026-W49"})
        self.client.post("/revue/valider/", {"semaine": "2026-W49"})
        self.n.refresh_from_db()
        self.assertTrue(self.n.validee)

    def test_remettre_annule_validation(self):
        self.n.statut, self.n.semaine, self.n.validee = N.RETENUE, "2026-W49", True
        self.n.save()
        self.client.force_login(self.admin)
        self.client.post(f"/revue/{self.n.pk}/decider/", {"action": "remettre", "semaine": "2026-W49"})
        self.n.refresh_from_db()
        self.assertEqual((self.n.statut, self.n.semaine, self.n.validee), (N.A_TRIER, "", False))


@override_settings(ALMANAK_ADMIN_TOKEN_FILE=str(_fichier_jeton))
class ExportSemaineTest(TestCase):
    def _get(self, semaine="2026-W49"):
        return self.client.get(f"/api/revue/semaine/{semaine}/", HTTP_X_ADMIN_TOKEN=JETON).json()

    def test_seulement_validees(self):
        _nouvelle(url="https://a.ca/1", statut=N.RETENUE, semaine="2026-W49", validee=False)
        self.assertEqual(self._get()["nouvelles"], [])
        N.objects.update(validee=True)
        self.assertEqual(len(self._get()["nouvelles"]), 1)

    def test_ecartee_et_autre_semaine_exclues(self):
        _nouvelle(url="https://a.ca/1", statut=N.ECARTEE, semaine="2026-W49", validee=True)
        _nouvelle(url="https://a.ca/2", statut=N.RETENUE, semaine="2026-W48", validee=True)
        self.assertEqual(self._get()["nouvelles"], [])

    def test_embargo_futur_retenu(self):
        _nouvelle(url="https://a.ca/1", statut=N.RETENUE, semaine="2026-W49", validee=True,
                  embargo=timezone.now() + timedelta(days=2))
        r = self._get()
        self.assertEqual((r["nouvelles"], r["sous_embargo"]), ([], 1))

    def test_refuse_sans_jeton(self):
        self.assertEqual(self.client.get("/api/revue/semaine/2026-W49/").status_code, 403)

    def test_compte_a_trier(self):
        _nouvelle(url="https://a.ca/1")
        r = self.client.get("/api/revue/a-trier/", HTTP_X_ADMIN_TOKEN=JETON).json()
        self.assertEqual(r["a_trier"], 1)
        self.assertEqual(r["semaine"], semaine_iso())


@override_settings(ALMANAK_ADMIN_TOKEN_FILE=str(_fichier_jeton))
class RubriqueTest(TestCase):
    def test_import_rubrique_et_onglets_separes(self):
        self.client.post("/api/revue/importer/", content_type="application/json", HTTP_X_ADMIN_TOKEN=JETON,
                         data=json.dumps({"nouvelles": [
                             {"url": "https://trocl.org/1", "titre": "Front commun", "emetteur": "TROCL", "rubrique": "mouvements"},
                             {"url": "https://sutton.ca/1", "titre": "Budget de Sutton", "emetteur": "Sutton"}]}))
        self.assertEqual(N.objects.get(url="https://trocl.org/1").rubrique, N.MOUVEMENTS)
        self.assertEqual(N.objects.get(url="https://sutton.ca/1").rubrique, N.MUNICIPALE)
        self.client.force_login(_usager("admin", UserProfile.ADMIN))
        r = self.client.get("/revue/?rubrique=mouvements")
        self.assertContains(r, "Front commun")
        self.assertNotContains(r, "Budget de Sutton")

    def test_export_par_rubrique(self):
        _nouvelle(url="https://a.ca/1", statut=N.RETENUE, semaine="2026-W49", validee=True, rubrique=N.MOUVEMENTS)
        r = self.client.get("/api/revue/semaine/2026-W49/?rubrique=mouvements", HTTP_X_ADMIN_TOKEN=JETON).json()
        self.assertEqual(len(r["nouvelles"]), 1)
        r = self.client.get("/api/revue/semaine/2026-W49/", HTTP_X_ADMIN_TOKEN=JETON).json()
        self.assertEqual(r["nouvelles"], [])


@override_settings(ALMANAK_ADMIN_TOKEN_FILE=str(_fichier_jeton))
class TriCartesTest(TestCase):
    def setUp(self):
        self.ed = _usager("ed", UserProfile.ADMIN)
        self.n = _nouvelle()

    def test_page_tri_et_decision_fetch(self):
        self.client.force_login(self.ed)
        self.assertContains(self.client.get("/revue/tri/"), "Budget 2027")
        r = self.client.post(f"/revue/{self.n.pk}/decider/", {"action": "ecarter"}, HTTP_X_REQUESTED_WITH="fetch")
        self.assertEqual(r.json()["statut"], N.ECARTEE)
        self.assertEqual(r.json()["reste"], 0)

    def test_tri_refuse_sans_badge(self):
        self.client.force_login(_usager("x", UserProfile.ADMIN, editeur=False))
        self.assertEqual(self.client.get("/revue/tri/").status_code, 302)

    def test_garder_sans_resume_garde_l_ancien_et_resumer(self):
        self.n.resume_village = "Déjà écrit."
        self.n.save()
        self.client.force_login(self.ed)
        self.client.post(f"/revue/{self.n.pk}/decider/", {"action": "garder"}, HTTP_X_REQUESTED_WITH="fetch")
        self.n.refresh_from_db()
        self.assertEqual(self.n.resume_village, "Déjà écrit.")
        self.client.post(f"/revue/{self.n.pk}/decider/", {"action": "resumer", "resume_village": "Nouveau."})
        self.n.refresh_from_db()
        self.assertEqual((self.n.resume_village, self.n.statut), ("Nouveau.", N.RETENUE))

    def test_retour_externe_refuse(self):
        self.client.force_login(self.ed)
        r = self.client.post(f"/revue/{self.n.pk}/decider/", {"action": "ecarter", "retour": "https://ailleurs.com/"})
        self.assertEqual(r["Location"], "/revue/")

    def test_api_decisions(self):
        self.client.force_login(self.ed)
        self.client.post(f"/revue/{self.n.pk}/decider/", {"action": "garder"})
        _nouvelle(url="https://a.ca/2")  # à trier : pas une décision
        d = self.client.get("/api/revue/decisions/", HTTP_X_ADMIN_TOKEN=JETON).json()["decisions"]
        self.assertEqual([(x["decision"], x["cure_par"]) for x in d], [("gardee", "ed")])
        self.assertEqual(self.client.get("/api/revue/decisions/").status_code, 403)
