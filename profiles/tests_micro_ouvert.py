"""Micro ouvert : les questions circulent, les voix se regardent, rien ne fuit (30/11/26)."""
import json
from datetime import date, timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from .affiches import COULEURS, en_circulation
from .models import QUESTIONS_QDJ, ReponseQDJ, ResonanceMicroOuvert, UserProfile


class CirculationTest(SimpleTestCase):
    def test_trois_questions_distinctes_et_stables(self):
        jour = date(2026, 11, 30)
        ids = [q["id"] for q in en_circulation(jour)]
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(ids, [q["id"] for q in en_circulation(jour)])

    def test_le_lendemain_continue_et_le_tour_est_complet(self):
        jour = date(2026, 11, 30)
        vues = []
        for i in range(10):
            vues += [q["id"] for q in en_circulation(jour + timedelta(days=i))]
        for q in QUESTIONS_QDJ:
            self.assertEqual(vues.count(q["id"]), 3)
        self.assertEqual(len(set(vues[:6])), 6)

    def test_chaque_question_a_son_affiche(self):
        self.assertEqual(set(COULEURS), {q["id"] for q in QUESTIONS_QDJ})


class Base(TestCase):
    def setUp(self):
        self.moi = User.objects.create_user("moi", password="motdepasse-123")
        UserProfile.objects.create(user=self.moi, nom_artiste="Moi-Même")
        self.joey = User.objects.create_user("joey", password="motdepasse-123")
        UserProfile.objects.create(user=self.joey, nom_artiste="Joey Essai")

    def rep(self, user, i=0, **kw):
        q = QUESTIONS_QDJ[i]
        kw.setdefault("corps", "Une réponse")
        return ReponseQDJ.objects.create(user=user, question_id=q["id"],
                                         question_texte=q["texte"], **kw)


class PageTest(Base):
    def test_page_vide_visiteur_et_membre(self):
        self.assertContains(self.client.get("/questions/"), "pas encore pris le micro")
        self.client.force_login(self.moi)
        self.assertContains(self.client.get("/questions/"), "pas encore pris le micro")

    def test_les_trois_affiches_du_jour(self):
        r = self.client.get("/questions/")
        self.assertEqual([q["id"] for q in r.context["circulation"]],
                         [q["id"] for q in en_circulation(timezone.localdate())])
        self.assertContains(r, "data-affiche", count=3)

    def test_tetes_sans_les_refus_ni_moi(self):
        self.rep(self.joey, 0)
        self.rep(self.moi, 0)
        cachee = User.objects.create_user("cachee", password="motdepasse-123")
        UserProfile.objects.create(user=cachee, nom_artiste="Cachée")
        self.rep(cachee, 0, consent_profil=False)
        self.client.force_login(self.moi)
        r = self.client.get("/questions/")
        self.assertEqual([t["nom"] for t in r.context["tetes"]], ["Joey Essai"])

    def test_anneau_jusqua_ce_quon_ait_reagi(self):
        rep = self.rep(self.joey, 0)
        self.client.force_login(self.moi)
        self.assertTrue(self.client.get("/questions/").context["tetes"][0]["nouveau"])
        ResonanceMicroOuvert.objects.create(user=self.moi, reponse=rep)
        self.assertFalse(self.client.get("/questions/").context["tetes"][0]["nouveau"])

    def test_filtres(self):
        self.rep(self.joey, 0, corps="VOIX-DE-JOEY")
        self.rep(self.moi, 1, corps="VOIX-A-MOI")
        self.assertNotContains(self.client.get("/questions/?user=joey"), "VOIX-A-MOI")
        q = QUESTIONS_QDJ[1]["id"]
        self.assertNotContains(self.client.get(f"/questions/?q={q}"), "VOIX-DE-JOEY")

    def test_filtre_inconnu_ne_casse_pas(self):
        for chemin in ("/questions/?q=inconnue", "/questions/?user=personne"):
            self.assertEqual(self.client.get(chemin).status_code, 200)

    def test_texte_malveillant_echappe(self):
        self.rep(self.joey, 0, corps="<img src=x onerror=alert(1)>", citation="<script>x</script>")
        r = self.client.get("/questions/")
        self.assertNotContains(r, "<img src=x")
        self.assertNotContains(r, "<script>x")

    def test_reponse_sans_profil(self):
        sans = User.objects.create_user("sansprofil", password="motdepasse-123")
        self.rep(sans, 0)
        self.assertContains(self.client.get("/questions/"), "sansprofil")

    def test_visiteur_ne_peut_pas_resonner(self):
        self.rep(self.joey, 0)
        self.assertNotContains(self.client.get("/questions/"), "data-resonner=")

    def test_membre_peut_resonner_avec_les_autres_seulement(self):
        self.rep(self.moi, 0)
        self.client.force_login(self.moi)
        self.assertNotContains(self.client.get("/questions/"), "data-resonner=")
        self.rep(self.joey, 0)
        self.assertContains(self.client.get("/questions/"), "data-resonner=", count=1)

    def test_citation_jamais_repetee(self):
        self.rep(self.joey, 0, corps="Le début puis la suite", citation="Le début")
        self.rep(self.moi, 0, corps="Tout le texte", citation="Ma phrase")
        par_auteur = {r.user.username: r for r in self.client.get("/questions/").context["reponses"]}
        self.assertEqual((par_auteur["joey"].phrase, par_auteur["joey"].suite),
                         ("Le début puis la suite", ""))
        self.assertEqual((par_auteur["moi"].phrase, par_auteur["moi"].suite),
                         ("Ma phrase", "Tout le texte"))


class ResonanceTest(Base):
    def setUp(self):
        super().setUp()
        self.r = self.rep(self.joey, 0)
        self.client.force_login(self.moi)

    def reagir(self, action):
        return self.client.post("/api/micro-ouvert/reagir/", json.dumps(
            {"reponse_id": self.r.id, "action": action}), content_type="application/json")

    def test_resonner_apres_avoir_passe(self):
        self.reagir("passe")
        self.reagir("resonance")
        self.assertEqual(ResonanceMicroOuvert.objects.get().type, "resonance")

    def test_retirer(self):
        self.reagir("resonance")
        self.reagir("retirer")
        self.assertEqual(ResonanceMicroOuvert.objects.count(), 0)

    def test_action_inconnue_refusee(self):
        self.assertEqual(self.reagir("autre").status_code, 400)
        self.assertEqual(ResonanceMicroOuvert.objects.count(), 0)

    def test_passe_ne_compte_pas_comme_resonance(self):
        autre = User.objects.create_user("autre", password="motdepasse-123")
        ResonanceMicroOuvert.objects.create(user=autre, reponse=self.r, type="passe")
        d = self.client.get("/api/micro-ouvert/cartes/").json()
        self.assertEqual(d["cartes"][0]["nb_resonances"], 0)


class PaquetDuProfilTest(SimpleTestCase):
    """Le paquet du tableau de bord : textes échappés, carte du dessus = carte réagie."""
    def test_script(self):
        js = (Path(settings.BASE_DIR) / "templates/profil.html").read_text(encoding="utf-8")
        for champ in ("carte.question", "carte.auteur", "carte.village"):
            self.assertNotIn("${" + champ + "}", js)
        self.assertNotIn("for (let i = Math.min(idx + 2, cartes.length - 1); i >= idx; i--)", js)
