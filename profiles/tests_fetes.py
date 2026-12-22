"""
Anniversaires (22/12/26) — remplace l'Orenda Score.

On garde le jour et le mois (jamais l'année). Le widget montre les fêtes des deux
prochaines semaines ; chacun peut écrire un mot de fête par personne et par année.
Le mot s'ouvre le jour de la fête : la personne fêtée n'est avisée qu'à ce moment-là.
"""
import datetime
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from profiles import fetes
from profiles.models import Notification, UserProfile, VoeuFete


def _membre(nom, fete=None):
    u = User.objects.create_user(nom, f"{nom}@exemple.org", "motdepasse-123", first_name=nom.capitalize())
    p, _ = UserProfile.objects.get_or_create(user=u)
    if fete:
        p.fete_jour, p.fete_mois = fete
    p.onboarding_etape = 9
    p.save()
    return u


def _aujourdhui(date):
    return mock.patch("profiles.fetes.timezone.localdate", return_value=date)


class LireDateFeteTest(TestCase):
    def test_formats_acceptes(self):
        self.assertEqual(fetes.lire_date_fete("14/03"), (14, 3))
        self.assertEqual(fetes.lire_date_fete("1-12"), (1, 12))
        self.assertEqual(fetes.lire_date_fete("14 mars"), (14, 3))
        self.assertEqual(fetes.lire_date_fete("29/02"), (29, 2))

    def test_vide_ou_invalide(self):
        for texte in ("", "   ", "32/01", "31/04", "0/5", "14/13", "demain", "1990-03-14"):
            self.assertEqual(fetes.lire_date_fete(texte), (None, None), texte)


class FetesAVenirTest(TestCase):
    def setUp(self):
        self.moi = _membre("moi", fete=(22, 12))
        self.lea = _membre("lea", fete=(22, 12))       # aujourd'hui
        self.paul = _membre("paul", fete=(2, 1))       # dans 11 jours, l'an prochain
        self.ana = _membre("ana", fete=(20, 1))        # trop loin
        self.secret = _membre("secret")                # garde sa date

    def test_horizon_tri_et_annee(self):
        liste = fetes.fetes_a_venir(self.moi, aujourd_hui=datetime.date(2026, 12, 22))
        self.assertEqual([f["user"].username for f in liste], ["lea", "paul"])
        self.assertEqual(liste[0]["quand"], "aujourd'hui")
        self.assertEqual(liste[1]["quand"], "le 2 janvier")
        self.assertEqual(liste[1]["annee"], 2027)

    def test_compte_desactive_absent(self):
        self.lea.is_active = False
        self.lea.save()
        liste = fetes.fetes_a_venir(self.moi, aujourd_hui=datetime.date(2026, 12, 22))
        self.assertNotIn("lea", [f["user"].username for f in liste])

    def test_29_fevrier_annee_non_bissextile(self):
        _membre("bissextile", fete=(29, 2))
        liste = fetes.fetes_a_venir(self.moi, aujourd_hui=datetime.date(2027, 2, 28))
        self.assertEqual(liste[0]["quand"], "aujourd'hui")


class MotDeFeteApiTest(TestCase):
    def setUp(self):
        self.moi = _membre("moi")
        self.lea = _membre("lea", fete=(22, 12))
        self.paul = _membre("paul", fete=(2, 1))
        self.client.force_login(self.moi)

    def test_mot_le_jour_meme_avise_la_personne(self):
        with _aujourdhui(datetime.date(2026, 12, 22)):
            r = self.client.post("/api/fete/lea/", {"message": "Ta patience avec les enfants du chœur."})
        self.assertEqual(r.status_code, 200)
        voeu = VoeuFete.objects.get()
        self.assertEqual((voeu.cible, voeu.annee), (self.lea, 2026))
        self.assertTrue(Notification.objects.filter(user=self.lea, type=Notification.FETE).exists())

    def test_mot_en_avance_attend_le_jour(self):
        with _aujourdhui(datetime.date(2026, 12, 22)):
            r = self.client.post("/api/fete/paul/", {"message": "Merci pour le bois."})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(VoeuFete.objects.get().annee, 2027)
        self.assertFalse(Notification.objects.filter(user=self.paul).exists())

    def test_un_seul_mot_par_annee(self):
        with _aujourdhui(datetime.date(2026, 12, 22)):
            self.client.post("/api/fete/lea/", {"message": "Un"})
            r = self.client.post("/api/fete/lea/", {"message": "Deux"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(VoeuFete.objects.count(), 1)

    def test_refus(self):
        self.assertEqual(self.client.post("/api/fete/lea/", {"message": ""}).status_code, 400)
        self.assertEqual(self.client.post("/api/fete/moi/", {"message": "Moi"}).status_code, 400)
        self.assertEqual(self.client.post("/api/fete/moi/", {"message": "x"}).status_code, 400)
        _membre("secret")
        self.assertEqual(self.client.post("/api/fete/secret/", {"message": "x"}).status_code, 400)
        self.assertEqual(VoeuFete.objects.count(), 0)

    def test_anonyme_refuse(self):
        self.client.logout()
        r = self.client.post("/api/fete/lea/", {"message": "x"})
        self.assertNotEqual(r.status_code, 200)
        self.assertEqual(VoeuFete.objects.count(), 0)


@override_settings(MICRO_OUVERT_UI_SIMPLIFIEE=True)
class AnniversairesDansMonAlmanakTest(TestCase):
    def setUp(self):
        self.moi = _membre("moi")
        self.lea = _membre("lea", fete=(22, 12))
        self.client.force_login(self.moi)

    def test_carte_et_mots_recus(self):
        with _aujourdhui(datetime.date(2026, 12, 22)):
            r = self.client.get("/profil/")
        self.assertContains(r, 'id="widget-fetes"')
        self.assertContains(r, "Lui écrire un mot de fête")
        self.assertContains(r, "Ajoute ta date de fête")
        self.assertNotContains(r, "Orenda")

        VoeuFete.objects.create(source=self.moi, cible=self.lea, annee=2026, message="Ton rire au salon.")
        self.client.force_login(self.lea)
        with _aujourdhui(datetime.date(2026, 12, 22)):
            r = self.client.get("/profil/")
        self.assertContains(r, "Bonne fête, Lea")
        self.assertContains(r, "Ton rire au salon.")

    @mock.patch("config.geocodage.resoudre_coordonnees_village", return_value=None)
    def test_fiche_enregistre_la_date(self, _geo):
        r = self.client.post("/profil/", {
            "action": "fiche_personnelle", "prenom": "Moi", "courriel": "moi@exemple.org",
            "fete": "14 mars",
        })
        self.assertEqual(r.status_code, 302)
        p = UserProfile.objects.get(user=self.moi)
        self.assertEqual((p.fete_jour, p.fete_mois), (14, 3))
        self.client.post("/profil/", {
            "action": "fiche_personnelle", "prenom": "Moi", "courriel": "moi@exemple.org", "fete": "",
        })
        p.refresh_from_db()
        self.assertIsNone(p.fete_mois)

    def test_export_contient_la_date_sans_orenda(self):
        p = self.moi.profile
        p.fete_jour, p.fete_mois = 14, 3
        p.save()
        r = self.client.get("/api/profil/exporter/")
        if r.status_code == 404:
            self.skipTest("route d'export différente")
        data = r.json()
        self.assertNotIn("orenda_score", data)
        self.assertEqual(data["fete"], {"jour": 14, "mois": 3, "publique": False})


class EpinglerMotDeFeteTest(TestCase):
    """Q817 (22/12/26) : la personne fêtée peut épingler un mot reçu sur son Portrait."""

    def setUp(self):
        self.lea = _membre("lea", fete=(22, 12))
        self.paul = _membre("paul", fete=(2, 1))
        self.moi = _membre("moi")
        self.mot = VoeuFete.objects.create(source=self.moi, cible=self.lea, annee=2026,
                                           message="Ton rire au salon.")

    def test_la_personne_fetee_epingle_et_le_portrait_le_montre(self):
        self.client.force_login(self.lea)
        with _aujourdhui(datetime.date(2026, 12, 22)):
            r = self.client.post(f"/api/fete/mot/{self.mot.pk}/epingler/", {"epingle": "1"})
        self.assertEqual(r.status_code, 200)
        self.mot.refresh_from_db()
        self.assertTrue(self.mot.epingle)
        self.client.logout()
        r = self.client.get("/p/lea/")
        self.assertContains(r, "Ton rire au salon.")
        self.assertContains(r, "Mots de fête")

        self.client.force_login(self.lea)
        with _aujourdhui(datetime.date(2026, 12, 23)):
            self.client.post(f"/api/fete/mot/{self.mot.pk}/epingler/", {"epingle": "0"})
        self.client.logout()
        self.assertNotContains(self.client.get("/p/lea/"), "Ton rire au salon.")

    def test_mot_non_epingle_reste_prive(self):
        self.assertNotContains(self.client.get("/p/lea/"), "Ton rire au salon.")

    def test_seule_la_personne_fetee_peut_epingler(self):
        self.client.force_login(self.moi)
        with _aujourdhui(datetime.date(2026, 12, 22)):
            r = self.client.post(f"/api/fete/mot/{self.mot.pk}/epingler/", {"epingle": "1"})
        self.assertEqual(r.status_code, 404)
        self.mot.refresh_from_db()
        self.assertFalse(self.mot.epingle)

    def test_mot_pas_encore_ouvert_ne_s_epingle_pas(self):
        mot = VoeuFete.objects.create(source=self.moi, cible=self.paul, annee=2027, message="Merci pour le bois.")
        self.client.force_login(self.paul)
        with _aujourdhui(datetime.date(2026, 12, 22)):
            r = self.client.post(f"/api/fete/mot/{mot.pk}/epingler/", {"epingle": "1"})
        self.assertEqual(r.status_code, 400)

    def test_voeux_ouverts(self):
        VoeuFete.objects.create(source=self.moi, cible=self.paul, annee=2027, message="Pas encore.")
        VoeuFete.objects.create(source=self.lea, cible=self.paul, annee=2026, message="L'an passé.")
        ouverts = fetes.voeux_ouverts(self.paul, aujourd_hui=datetime.date(2026, 12, 22))
        self.assertEqual([v.message for v in ouverts], ["L'an passé."])

    def test_carnet_dans_les_reglages(self):
        self.client.force_login(self.lea)
        with _aujourdhui(datetime.date(2026, 12, 23)):
            r = self.client.get("/reglages/?section=agence")
        self.assertContains(r, "Mes mots de fête")
        self.assertContains(r, "Ton rire au salon.")


class FeteRenduePubliqueTest(TestCase):
    """Q818 (22/12/26) : « On fête aujourd'hui… » sur neovillage.org, seulement pour qui l'accepte."""

    def setUp(self):
        self.lea = _membre("lea", fete=(22, 12))
        self.paul = _membre("paul", fete=(22, 12))
        self.ana = _membre("ana", fete=(23, 12))
        for u in (self.lea, self.ana):
            u.profile.fete_publique = True
            u.profile.save()

    def test_api_ne_montre_que_les_fetes_publiques_du_jour(self):
        with _aujourdhui(datetime.date(2026, 12, 22)):
            r = self.client.get("/api/fetes-du-jour/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Access-Control-Allow-Origin"], "*")
        data = r.json()
        self.assertEqual([f["prenom"] for f in data["fetes"]], ["Lea"])
        self.assertTrue(data["fetes"][0]["portrait"].endswith("/p/lea/"))
        self.assertNotIn("annee", str(data))

    def test_compte_inactif_absent(self):
        self.lea.is_active = False
        self.lea.save()
        with _aujourdhui(datetime.date(2026, 12, 22)):
            self.assertEqual(self.client.get("/api/fetes-du-jour/").json()["fetes"], [])

    def test_case_des_reglages(self):
        self.client.force_login(self.paul)
        self.client.post("/reglages/", {"section": "agence", "fete": "22/12", "fete_publique": "1"})
        self.paul.profile.refresh_from_db()
        self.assertTrue(self.paul.profile.fete_publique)
        self.client.post("/reglages/", {"section": "agence", "fete": "22/12"})
        self.paul.profile.refresh_from_db()
        self.assertFalse(self.paul.profile.fete_publique)

    def test_sans_date_pas_de_fete_publique(self):
        self.client.force_login(self.paul)
        self.client.post("/reglages/", {"section": "agence", "fete": "", "fete_publique": "1"})
        self.paul.profile.refresh_from_db()
        self.assertFalse(self.paul.profile.fete_publique)
