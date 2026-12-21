"""Tests unitaires et API du Rituel quotidien (Phase 1 — Clarté).

Couvre :
- Lot 1.1 : modèle RituelJour, contraintes d'unicité, règles métier (The One Thing,
  limite à 3 engagements secondaires, statuts non culpabilisants, capture d'idées
  isolée du plan du jour, continuité J → J+1, séparation source='personne').
- Lot 1.2 : API /api/rituel/ (auth, CSRF, cloisonnement utilisateurs, refus 403
  collaborateur, lecture sans création vide) et lecture seule de la voûte
  (/api/voute/brief/, /api/voute/debrief/) avec extraction YAML fiable.
"""

import json
from datetime import date, datetime, timezone as dt_timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth.models import User
from django.db import IntegrityError
from django.test import Client, RequestFactory, TestCase, override_settings

from profiles import rituel as svc
from profiles.models import RituelJour, UserProfile
from profiles.views import api_voute_brief, api_voute_debrief


class RituelJourModeleEtServiceTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("yonathan", password="motdepasse-123", first_name="Yonathan")
        UserProfile.objects.get_or_create(user=self.user)
        self.autre = User.objects.create_user("steve", password="motdepasse-123", first_name="Steve")
        UserProfile.objects.get_or_create(user=self.autre)
        self.jour = date(2026, 12, 11)

    def test_unicite_utilisateur_et_date(self):
        RituelJour.objects.create(user=self.user, date=self.jour, priorite_principale="Première")
        # Un autre utilisateur peut avoir son propre rituel à la même date
        RituelJour.objects.create(user=self.autre, date=self.jour, priorite_principale="Autre")
        with self.assertRaises(IntegrityError):
            RituelJour.objects.create(user=self.user, date=self.jour, priorite_principale="Doublon")

    def test_lire_rituel_ne_cree_pas_de_ligne_vide(self):
        self.assertIsNone(svc.lire_rituel(self.user, self.jour))
        self.assertEqual(RituelJour.objects.count(), 0)

    def test_enregistrer_brief_priorite_resultat_et_secondaires(self):
        r = svc.enregistrer_brief(
            self.user,
            {
                "priorite_principale": "Finaliser la fiche de lancement bêta",
                "resultat_concret": "Page relue et prête à partager aux 5 premiers testeurs",
                "engagements_secondaires": [
                    {"texte": "Répondre à Steve"},
                    {"texte": "Préparer la démo courte"},
                    "   ",  # ligne vide ignorée
                ],
                "en_attente": ["Retour de Marie sur la vidéo"],
                "distractions_a_eviter": "Refonte du design de la carte",
                "posture_du_jour": "Terminer avant d'ouvrir une nouvelle piste",
            },
            jour=self.jour,
        )
        self.assertEqual(r.priorite_principale, "Finaliser la fiche de lancement bêta")
        self.assertEqual(r.resultat_concret, "Page relue et prête à partager aux 5 premiers testeurs")
        self.assertEqual(len(r.engagements_secondaires), 2)
        self.assertTrue(all(e["id"] and e["statut"] == RituelJour.STATUT_A_FAIRE for e in r.engagements_secondaires))
        self.assertEqual(len(r.en_attente), 1)
        self.assertEqual(r.distractions_a_eviter, "Refonte du design de la carte")
        self.assertEqual(r.posture_du_jour, "Terminer avant d'ouvrir une nouvelle piste")
        self.assertIsNotNone(r.brief_valide_le)
        self.assertIsNone(r.debrief_valide_le)

    def test_limite_stricte_trois_engagements_secondaires(self):
        with self.assertRaises(svc.ValidationRituelError):
            svc.enregistrer_brief(
                self.user,
                {
                    "priorite_principale": "Cap du jour",
                    "engagements_secondaires": ["Un", "Deux", "Trois", "Quatre"],
                },
                jour=self.jour,
            )
        self.assertEqual(RituelJour.objects.count(), 0)

    def test_brief_preserve_statuts_existants_et_debrief_et_idees(self):
        r = svc.enregistrer_brief(
            self.user,
            {
                "priorite_principale": "Cap initial",
                "engagements_secondaires": [{"id": "eng1", "texte": "Appeler partenaire"}],
            },
            jour=self.jour,
        )
        svc.ajouter_idee_parking(self.user, "Idée pour un atelier printemps", jour=self.jour)
        svc.enregistrer_debrief(
            self.user,
            {
                "statut_priorite": RituelJour.STATUT_EN_COURS,
                "statuts_secondaires": {"eng1": RituelJour.STATUT_TERMINE},
                "progres_fierte": "Belle avancée sur le fond.",
            },
            jour=self.jour,
        )
        # Mise à jour du brief sans écraser le debrief, les statuts existants ni les idées parquées
        r2 = svc.enregistrer_brief(
            self.user,
            {
                "priorite_principale": "Cap clarifié",
                "engagements_secondaires": [{"id": "eng1", "texte": "Appeler partenaire (confirmé)"}],
            },
            jour=self.jour,
        )
        self.assertEqual(r2.priorite_principale, "Cap clarifié")
        self.assertEqual(r2.engagements_secondaires[0]["statut"], RituelJour.STATUT_TERMINE)
        self.assertEqual(r2.progres_fierte, "Belle avancée sur le fond.")
        self.assertEqual(len(r2.idees_capturees), 1)
        self.assertEqual(r2.idees_capturees[0]["texte"], "Idée pour un atelier printemps")
        self.assertEqual(r2.pk, r.pk)

    def test_debrief_statuts_observations_et_preservation_brief(self):
        r_matin = svc.enregistrer_brief(
            self.user,
            {
                "priorite_principale": "Livrer le lot 1.1",
                "resultat_concret": "Tests verts et migration propre",
                "engagements_secondaires": [{"id": "s1", "texte": "Valider la doc"}],
            },
            jour=self.jour,
        )
        r_soir = svc.enregistrer_debrief(
            self.user,
            {
                "statut_priorite": RituelJour.STATUT_TERMINE,
                "statuts_secondaires": {"s1": RituelJour.STATUT_REPORTE},
                "progres_fierte": "Focus tenu pendant 2 h d'affilée.",
                "apprentissage_pattern": "Couper les onglets le matin évite la dispersion.",
                "type_observation": RituelJour.OBS_POSITIF,
                "decisions_prises": "Rester sur un modèle minimal en Phase 1.",
                "decisions_ouvertes": "Format d'export voûte en Phase 2.",
                "premiere_action_demain": "Ouvrir le lot 1.2 sur les APIs.",
            },
            jour=self.jour,
        )
        self.assertEqual(r_soir.pk, r_matin.pk)
        self.assertEqual(r_soir.priorite_principale, "Livrer le lot 1.1")
        self.assertEqual(r_soir.resultat_concret, "Tests verts et migration propre")
        self.assertEqual(r_soir.statut_priorite, RituelJour.STATUT_TERMINE)
        self.assertEqual(r_soir.engagements_secondaires[0]["statut"], RituelJour.STATUT_REPORTE)
        self.assertEqual(r_soir.type_observation, RituelJour.OBS_POSITIF)
        self.assertEqual(r_soir.premiere_action_demain, "Ouvrir le lot 1.2 sur les APIs.")
        self.assertIsNotNone(r_soir.debrief_valide_le)

    def test_debrief_refuse_statut_ou_observation_invalide(self):
        with self.assertRaises(svc.ValidationRituelError):
            svc.enregistrer_debrief(self.user, {"statut_priorite": "echec_total"}, jour=self.jour)
        with self.assertRaises(svc.ValidationRituelError):
            svc.enregistrer_debrief(self.user, {"type_observation": "diagnostic_medical"}, jour=self.jour)

    def test_basculer_statut_priorite_et_secondaire(self):
        svc.enregistrer_brief(
            self.user,
            {
                "priorite_principale": "Écrire l'annonce",
                "engagements_secondaires": [{"id": "e1", "texte": "Envoyer lien"}],
            },
            jour=self.jour,
        )
        r = svc.basculer_statut_engagement(self.user, "priorite", RituelJour.STATUT_BLOQUE, jour=self.jour)
        self.assertEqual(r.statut_priorite, RituelJour.STATUT_BLOQUE)

        r = svc.basculer_statut_engagement(self.user, "e1", RituelJour.STATUT_TERMINE, jour=self.jour)
        self.assertEqual(r.engagements_secondaires[0]["statut"], RituelJour.STATUT_TERMINE)

        with self.assertRaises(svc.ValidationRituelError):
            svc.basculer_statut_engagement(self.user, "inexistant", RituelJour.STATUT_TERMINE, jour=self.jour)

    def test_parking_idees_isole_du_cap_du_jour(self):
        r, idee = svc.ajouter_idee_parking(self.user, "Créer un carnet audio pour les villages", jour=self.jour)
        self.assertEqual(idee["texte"], "Créer un carnet audio pour les villages")
        self.assertEqual(r.priorite_principale, "")
        self.assertEqual(r.engagements_secondaires, [])
        self.assertIsNone(r.brief_valide_le)

        # Suppression propre
        r_apres, supprimee = svc.supprimer_idee_parking(self.user, idee["id"], jour=self.jour)
        self.assertTrue(supprimee)
        self.assertEqual(r_apres.idees_capturees, [])

        # Idée vide refusée
        with self.assertRaises(svc.ValidationRituelError):
            svc.ajouter_idee_parking(self.user, "   ", jour=self.jour)

    def test_continuite_premiere_action_demain_vers_jour_suivant(self):
        veille = date(2026, 12, 10)
        trop_vieux = date(2026, 11, 1)
        svc.enregistrer_debrief(
            self.user,
            {"premiere_action_demain": "Vieille piste oubliée"},
            jour=trop_vieux,
        )
        # Hors fenêtre de 14 jours : ignorée
        self.assertIsNone(svc.dernier_debrief_avec_suite(self.user, avant_jour=self.jour))

        # Debrief d'un autre utilisateur : strictement isolé
        svc.enregistrer_debrief(
            self.autre,
            {"premiere_action_demain": "Action privée de Steve"},
            jour=veille,
        )
        self.assertIsNone(svc.dernier_debrief_avec_suite(self.user, avant_jour=self.jour))

        # Debrief de la veille de l'utilisateur : remonte automatiquement
        svc.enregistrer_debrief(
            self.user,
            {"premiere_action_demain": "Relire les 3 engagements avec l'équipe"},
            jour=veille,
        )
        suite = svc.dernier_debrief_avec_suite(self.user, avant_jour=self.jour)
        self.assertEqual(suite, {
            "date": "2026-12-10",
            "premiere_action_demain": "Relire les 3 engagements avec l'équipe",
        })

    def test_moment_suggere_et_serialisation_source_personne(self):
        tz_mtl = ZoneInfo("America/Toronto")
        matin = datetime(2026, 12, 11, 9, 30, tzinfo=tz_mtl).astimezone(dt_timezone.utc)
        soir = datetime(2026, 12, 11, 17, 15, tzinfo=tz_mtl).astimezone(dt_timezone.utc)
        self.assertEqual(svc.moment_suggere(matin), "matin")
        self.assertEqual(svc.moment_suggere(soir), "soir")

        vide = svc.serialiser_rituel(None, self.jour, moment="matin")
        self.assertEqual(vide["source"], "personne")
        self.assertFalse(vide["existe"])
        self.assertFalse(vide["brief_valide"])
        self.assertEqual(vide["limites"]["max_engagements_secondaires"], 3)


class ApiRituelSecuriteEtFluxTest(TestCase):
    """Tests Lot 1.2 : /api/rituel/ (auth, CSRF, cloisonnement, collaborateur 403, flux complet)."""

    def setUp(self):
        self.yonathan = User.objects.create_user("yonathan", password="motdepasse-123", first_name="Yonathan")
        self.prof_y, _ = UserProfile.objects.get_or_create(user=self.yonathan)
        self.prof_y.role = UserProfile.MEMBER
        self.prof_y.nc_username = "yonathan"
        self.prof_y.save()

        self.steve = User.objects.create_user("steve", password="motdepasse-123", first_name="Steve")
        self.prof_s, _ = UserProfile.objects.get_or_create(user=self.steve)
        self.prof_s.role = UserProfile.MEMBER
        self.prof_s.save()

        self.collab = User.objects.create_user("eliott", password="motdepasse-123", first_name="Eliott")
        self.prof_c, _ = UserProfile.objects.get_or_create(user=self.collab)
        self.prof_c.role = UserProfile.COLLABORATEUR
        self.prof_c.parrain = self.yonathan
        self.prof_c.save()

    def test_acces_non_authentifie_redirige_vers_connexion(self):
        r_get = self.client.get("/api/rituel/")
        self.assertEqual(r_get.status_code, 302)
        self.assertIn("/connexion/", r_get["Location"])

        r_post = self.client.post(
            "/api/rituel/",
            json.dumps({"action": "brief", "priorite_principale": "Test"}),
            content_type="application/json",
        )
        self.assertEqual(r_post.status_code, 302)
        self.assertIn("/connexion/", r_post["Location"])
        self.assertEqual(RituelJour.objects.count(), 0)

    def test_csrf_requis_sur_post(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.yonathan)

        # Sans jeton CSRF → 403
        r_refus = csrf_client.post(
            "/api/rituel/",
            json.dumps({"action": "brief", "priorite_principale": "Sans CSRF"}),
            content_type="application/json",
        )
        self.assertEqual(r_refus.status_code, 403)
        self.assertEqual(RituelJour.objects.count(), 0)

        # Avec jeton CSRF valide → 200
        csrf_client.get("/profil/")
        token = csrf_client.cookies["csrftoken"].value
        r_ok = csrf_client.post(
            "/api/rituel/",
            json.dumps({
                "action": "brief",
                "date": "2026-12-11",
                "priorite_principale": "Livrer le lot 1.2",
                "resultat_concret": "Tests API verts",
            }),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(r_ok.status_code, 200)
        self.assertTrue(r_ok.json()["ok"])
        self.assertEqual(r_ok.json()["rituel"]["brief"]["priorite_principale"], "Livrer le lot 1.2")

    def test_collaborateur_refuse_403_middleware_et_defense_en_profondeur(self):
        self.client.force_login(self.collab)
        for method, url in (
            ("get", "/api/rituel/"),
            ("post", "/api/rituel/"),
            ("get", "/api/voute/brief/"),
            ("get", "/api/voute/debrief/"),
        ):
            if method == "get":
                r = self.client.get(url)
            else:
                r = self.client.post(url, json.dumps({"action": "brief"}), content_type="application/json")
            self.assertEqual(r.status_code, 403, f"{method.upper()} {url}")

        # Défense en profondeur : même sans middleware (RequestFactory direct) → 403
        rf = RequestFactory()
        for vue, url in (
            (svc.api_rituel, "/api/rituel/"),
            (api_voute_brief, "/api/voute/brief/"),
            (api_voute_debrief, "/api/voute/debrief/"),
        ):
            req = rf.get(url)
            req.user = self.collab
            resp = vue(req)
            self.assertEqual(resp.status_code, 403, f"direct {url}")

    def test_get_ne_cree_pas_de_seance_vide(self):
        self.client.force_login(self.yonathan)
        r = self.client.get("/api/rituel/?date=2026-12-11")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["ok"])
        self.assertFalse(body["rituel"]["existe"])
        self.assertEqual(body["rituel"]["source"], "personne")
        self.assertEqual(body["rituel"]["date"], "2026-12-11")
        self.assertTrue(body["contexte"]["voute_liee"])
        self.assertEqual(RituelJour.objects.count(), 0)

    def test_cloisonnement_strict_entre_deux_utilisateurs(self):
        # Yonathan crée un debrief la veille et un brief + idée aujourd'hui
        svc.enregistrer_debrief(
            self.yonathan,
            {"premiere_action_demain": "Action confidentielle de Yonathan"},
            jour=date(2026, 12, 10),
        )
        r_y = svc.enregistrer_brief(
            self.yonathan,
            {
                "priorite_principale": "Priorité privée de Yonathan",
                "engagements_secondaires": [{"id": "engy1", "texte": "Appel stratégique"}],
            },
            jour=date(2026, 12, 11),
        )
        _, idee_y = svc.ajouter_idee_parking(self.yonathan, "Idée secrète de Yonathan", jour=date(2026, 12, 11))

        # Steve tente de lire avec paramètres forgés (user_id / username)
        self.client.force_login(self.steve)
        r_get = self.client.get(f"/api/rituel/?date=2026-12-11&user_id={self.yonathan.pk}&username=yonathan")
        self.assertEqual(r_get.status_code, 200)
        d = r_get.json()
        self.assertFalse(d["rituel"]["existe"])
        self.assertIsNone(d["rituel"]["suite_veille"])
        self.assertEqual(d["rituel"]["brief"]["priorite_principale"], "")
        self.assertEqual(d["rituel"]["idees_capturees"], [])

        # Steve tente de modifier le rituel de Yonathan en injectant user_id dans le JSON
        r_post = self.client.post(
            "/api/rituel/",
            json.dumps({
                "action": "brief",
                "date": "2026-12-11",
                "user_id": self.yonathan.pk,
                "user": self.yonathan.username,
                "priorite_principale": "Priorité de Steve",
            }),
            content_type="application/json",
        )
        self.assertEqual(r_post.status_code, 200)

        # Steve tente de supprimer l'idée de Yonathan ou de basculer son engagement
        r_del = self.client.post(
            "/api/rituel/",
            json.dumps({"action": "supprimer_idee", "date": "2026-12-11", "idee_id": idee_y["id"]}),
            content_type="application/json",
        )
        self.assertEqual(r_del.status_code, 404)

        r_statut = self.client.post(
            "/api/rituel/",
            json.dumps({"action": "statut", "date": "2026-12-11", "cible": "engy1", "statut": "termine"}),
            content_type="application/json",
        )
        self.assertEqual(r_statut.status_code, 400)

        # Les données de Yonathan sont 100 % intactes
        r_y.refresh_from_db()
        self.assertEqual(r_y.priorite_principale, "Priorité privée de Yonathan")
        self.assertEqual(r_y.engagements_secondaires[0]["statut"], RituelJour.STATUT_A_FAIRE)
        self.assertEqual(len(r_y.idees_capturees), 1)

    def test_flux_complet_api_et_validations(self):
        self.client.force_login(self.yonathan)

        # Date invalide → 400
        r_bad_date = self.client.get("/api/rituel/?date=11-12-2026")
        self.assertEqual(r_bad_date.status_code, 400)

        # Action inconnue / JSON invalide → 400
        self.assertEqual(
            self.client.post("/api/rituel/", "{pas-du-json", content_type="application/json").status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/api/rituel/", json.dumps({"action": "inconnue"}), content_type="application/json").status_code,
            400,
        )

        # Brief avec 4 secondaires → 400
        r_trop = self.client.post(
            "/api/rituel/",
            json.dumps({
                "action": "brief",
                "date": "2026-12-11",
                "priorite_principale": "Cap",
                "engagements_secondaires": ["A", "B", "C", "D"],
            }),
            content_type="application/json",
        )
        self.assertEqual(r_trop.status_code, 400)

        # Brief valide + ajout idée + bascule statut + debrief
        r_b = self.client.post(
            "/api/rituel/",
            json.dumps({
                "action": "brief",
                "date": "2026-12-11",
                "priorite_principale": "Finaliser l'API rituel",
                "resultat_concret": "Tests Lot 1.2 verts",
                "engagements_secondaires": [{"id": "e1", "texte": "Documenter le bilan"}],
            }),
            content_type="application/json",
        )
        self.assertEqual(r_b.status_code, 200)
        self.assertTrue(r_b.json()["rituel"]["brief_valide"])

        r_id = self.client.post(
            "/api/rituel/",
            json.dumps({"action": "ajouter_idee", "date": "2026-12-11", "texte": "Tester un rappel doux"}),
            content_type="application/json",
        )
        self.assertEqual(r_id.status_code, 200)
        idee_id = r_id.json()["idee"]["id"]

        r_st = self.client.post(
            "/api/rituel/",
            json.dumps({"action": "statut", "date": "2026-12-11", "cible": "e1", "statut": "en_cours"}),
            content_type="application/json",
        )
        self.assertEqual(r_st.status_code, 200)
        self.assertEqual(r_st.json()["rituel"]["brief"]["engagements_secondaires"][0]["statut"], "en_cours")

        r_d = self.client.post(
            "/api/rituel/",
            json.dumps({
                "action": "debrief",
                "date": "2026-12-11",
                "statut_priorite": "termine",
                "progres_fierte": "API propre et bien isolée.",
                "type_observation": "positif",
                "premiere_action_demain": "Commencer la maquette /rituel/",
            }),
            content_type="application/json",
        )
        self.assertEqual(r_d.status_code, 200)
        self.assertTrue(r_d.json()["rituel"]["debrief_valide"])

        # Suppression de l'idée
        r_sup = self.client.post(
            "/api/rituel/",
            json.dumps({"action": "supprimer_idee", "date": "2026-12-11", "idee_id": idee_id}),
            content_type="application/json",
        )
        self.assertEqual(r_sup.status_code, 200)
        self.assertEqual(r_sup.json()["rituel"]["idees_capturees"], [])

        # Vérification lendemain : continuité de premiere_action_demain
        r_demain = self.client.get("/api/rituel/?date=2026-12-12")
        self.assertEqual(r_demain.status_code, 200)
        self.assertEqual(
            r_demain.json()["rituel"]["suite_veille"],
            {"date": "2026-12-11", "premiere_action_demain": "Commencer la maquette /rituel/"},
        )


class LectureVouteBriefDebriefYamlTest(TestCase):
    """Tests Lot 1.2 : extraction YAML fidèle, lecture seule stricte et résilience voûte."""

    def setUp(self):
        self.user = User.objects.create_user("yonathan", password="motdepasse-123", first_name="Yonathan")
        self.profile, _ = UserProfile.objects.get_or_create(user=self.user)
        self.profile.role = UserProfile.MEMBER
        self.profile.nc_username = "yonathan"
        self.profile.save()
        self.client.force_login(self.user)
        self.aujourdhui = date(2026, 12, 11)

    def test_yaml_date_valide_prioritaire_sur_created_et_distincte_du_jour(self):
        md = (
            "---\n"
            "type: brief\n"
            "date: 2026-12-08\n"
            "created: 2026-12-07\n"
            "mis_a_jour: 2026-12-10\n"
            "---\n\n"
            "# Brief du 8 décembre\n\n"
            "---\n"
            "Ligne après séparateur horizontal.\n"
        )
        res = svc.analyser_document_voute(md, aujourdhui=self.aujourdhui)
        self.assertEqual(res["date"], "2026-12-08")
        self.assertEqual(res["date_fichier"], "2026-12-08")
        self.assertEqual(res["date_source"], "yaml:date")
        self.assertEqual(res["date_etat"], "valide")
        self.assertEqual(res["date_jour"], "2026-12-11")
        self.assertFalse(res["est_du_jour"])
        self.assertIsNone(res["date_modification"])
        self.assertEqual(res["frontmatter_mis_a_jour"], "2026-12-10")
        self.assertIn("Ligne après séparateur horizontal.", res["corps"])
        self.assertTrue(res["corps"].startswith("# Brief du 8 décembre"))

    def test_yaml_created_guillemets_horodatage_bom_et_crlf(self):
        md = '\ufeff---\r\ntype: debrief\r\ncreated: "2026-12-11T19:45:00-05:00" # soir\r\n---\r\n\r\nBilan du soir.'
        res = svc.analyser_document_voute(md, aujourdhui=self.aujourdhui)
        self.assertEqual(res["date_fichier"], "2026-12-11")
        self.assertEqual(res["date_source"], "yaml:created")
        self.assertEqual(res["date_etat"], "valide")
        self.assertTrue(res["est_du_jour"])
        self.assertEqual(res["corps"], "Bilan du soir.")

    def test_yaml_date_absente_ou_seulement_mis_a_jour_jamais_confondue_avec_aujourdhui(self):
        # Aucun frontmatter
        res1 = svc.analyser_document_voute("# Brief sans YAML\nContenu.", aujourdhui=self.aujourdhui)
        self.assertIsNone(res1["date"])
        self.assertIsNone(res1["date_fichier"])
        self.assertEqual(res1["date_etat"], "absente")
        self.assertFalse(res1["est_du_jour"])
        self.assertEqual(res1["corps"], "# Brief sans YAML\nContenu.")

        # Frontmatter avec uniquement `mis_a_jour` (date de modification != date du fichier)
        md2 = "---\ntype: brief\nmis_a_jour: 2026-12-11\n---\n\nTexte."
        res2 = svc.analyser_document_voute(md2, aujourdhui=self.aujourdhui)
        self.assertIsNone(res2["date_fichier"])
        self.assertEqual(res2["date_etat"], "absente")
        self.assertFalse(res2["est_du_jour"])
        self.assertEqual(res2["frontmatter_mis_a_jour"], "2026-12-11")

    def test_yaml_dates_malformees_et_frontmatter_non_ferme(self):
        for mauvais in (
            "---\ndate: 2026-02-31\n---\n\nCorps",
            "---\ndate: 11/12/2026\n---\n\nCorps",
            "---\ncreated: demain\n---\n\nCorps",
            "---\ndate:\n---\n\nCorps",
            "---\ndate: 2026-12-11\nContenu sans fermeture",
        ):
            res = svc.analyser_document_voute(mauvais, aujourdhui=self.aujourdhui)
            self.assertIsNone(res["date_fichier"], mauvais)
            self.assertEqual(res["date_etat"], "malformee", mauvais)
            self.assertFalse(res["est_du_jour"], mauvais)
            self.assertTrue(bool(res["corps"]), mauvais)

    def test_api_voute_brief_et_debrief_lecture_seule_et_cas_absents(self):
        # Méthodes d'écriture interdites au niveau HTTP (405)
        self.assertEqual(self.client.post("/api/voute/brief/").status_code, 405)
        self.assertEqual(self.client.post("/api/voute/debrief/").status_code, 405)

        # Non connecté → 302
        self.client.logout()
        self.assertEqual(self.client.get("/api/voute/brief/").status_code, 302)
        self.assertEqual(self.client.get("/api/voute/debrief/").status_code, 302)
        self.client.force_login(self.user)

        # Voûte non liée
        self.profile.nc_username = ""
        self.profile.save()
        self.assertEqual(self.client.get("/api/voute/brief/").json()["etat"], "non_liee")
        self.assertEqual(self.client.get("/api/voute/debrief/").json()["etat"], "non_liee")

        # Voûte liée mais fichiers absents
        self.profile.nc_username = "yonathan"
        self.profile.save()
        with mock.patch("profiles.views.VouteAdapter") as mock_cls:
            inst = mock_cls.return_value
            inst.lire_contenu.return_value = None
            r_b = self.client.get("/api/voute/brief/")
            r_d = self.client.get("/api/voute/debrief/")
            self.assertEqual(r_b.status_code, 200)
            self.assertEqual(r_b.json()["etat"], "absent")
            self.assertEqual(r_d.json()["etat"], "absent")
            inst.ecrire.assert_not_called()
            inst.deposer.assert_not_called()
            inst.creer_structure.assert_not_called()

    def test_api_voute_brief_et_debrief_yaml_reel_et_resilience_sans_impact_rituel(self):
        # Un rituel existe en base
        rituel_existant = svc.enregistrer_brief(
            self.user,
            {"priorite_principale": "Mon cap souverain", "resultat_concret": "Livrable validé"},
            jour=self.aujourdhui,
        )

        # 1. Lecture nominale d'un brief historique (date YAML ancienne préservée)
        with mock.patch("profiles.views.VouteAdapter") as mock_cls:
            inst = mock_cls.return_value
            inst.lire_contenu.return_value = "---\ntype: brief\ndate: 2026-12-03\n---\n\nAncien brief."
            r = self.client.get("/api/voute/brief/")
            self.assertEqual(r.status_code, 200)
            d = r.json()
            self.assertTrue(d["ok"])
            self.assertEqual(d["date"], "2026-12-03")
            self.assertEqual(d["date_fichier"], "2026-12-03")
            self.assertEqual(d["date_source"], "yaml:date")
            self.assertEqual(d["date_etat"], "valide")
            self.assertFalse(d["est_du_jour"])
            self.assertEqual(d["contenu"], "Ancien brief.")
            inst.ecrire.assert_not_called()

        # 2. Panne brutale lors de la lecture voûte → erreur propre, zéro impact sur RituelJour
        with mock.patch("profiles.views.VouteAdapter") as mock_cls:
            inst = mock_cls.return_value
            inst.lire_contenu.side_effect = RuntimeError("WebDAV timeout")
            r_err_b = self.client.get("/api/voute/brief/")
            r_err_d = self.client.get("/api/voute/debrief/")
            self.assertEqual(r_err_b.status_code, 200)
            self.assertFalse(r_err_b.json()["ok"])
            self.assertEqual(r_err_b.json()["etat"], "erreur_lecture")
            self.assertEqual(r_err_d.json()["etat"], "erreur_lecture")

        # L'API /api/rituel/ et les données en base demeurent totalement intactes
        r_rit = self.client.get("/api/rituel/?date=2026-12-11")
        self.assertEqual(r_rit.status_code, 200)
        self.assertEqual(r_rit.json()["rituel"]["brief"]["priorite_principale"], "Mon cap souverain")
        rituel_existant.refresh_from_db()
        self.assertEqual(rituel_existant.priorite_principale, "Mon cap souverain")


class PageRituelEtNavigationTest(TestCase):
    """Tests Lot 1.3 : page dédiée /rituel/, lien tiroir (modes complet & simplifié), sécurité XSS."""

    def setUp(self):
        self.pionnier = User.objects.create_user("yonathan", password="motdepasse-123", first_name="Yonathan")
        self.prof_p, _ = UserProfile.objects.get_or_create(user=self.pionnier)
        self.prof_p.role = UserProfile.MEMBER
        self.prof_p.nom_artiste = "Yonathan"
        self.prof_p.save()

        self.collab = User.objects.create_user("eliott", password="motdepasse-123", first_name="Eliott")
        self.prof_c, _ = UserProfile.objects.get_or_create(user=self.collab)
        self.prof_c.role = UserProfile.COLLABORATEUR
        self.prof_c.parrain = self.pionnier
        self.prof_c.save()

    def test_rituel_page_non_authentifie_redirige(self):
        r = self.client.get("/rituel/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/connexion/", r["Location"])

    def test_rituel_page_refuse_collaborateur_et_masque_lien_tiroir(self):
        self.client.force_login(self.collab)
        r = self.client.get("/rituel/")
        self.assertRedirects(r, "/profil/", fetch_redirect_response=False)

        # Défense en profondeur directe
        rf = RequestFactory()
        req = rf.get("/rituel/")
        req.user = self.collab
        resp = svc.rituel_page(req)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "/profil/")

        # Lien absent du menu tiroir pour un collaborateur
        r_prof = self.client.get("/profil/")
        self.assertEqual(r_prof.status_code, 200)
        self.assertNotContains(r_prof, 'href="/rituel/"')

    def test_rituel_page_pionnier_sans_creation_vide_et_volets(self):
        self.client.force_login(self.pionnier)
        r = self.client.get("/rituel/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(RituelJour.objects.count(), 0)
        self.assertContains(r, 'id="volet-matin"')
        self.assertContains(r, 'id="volet-soir"')
        self.assertContains(r, 'id="parking-input"')
        self.assertContains(r, 'name="csrfmiddlewaretoken"')
        self.assertContains(r, "Briefing du matin")
        self.assertContains(r, "Debrief du soir")

        # Forçage de volet par paramètre URL
        r_soir = self.client.get("/rituel/?volet=soir")
        self.assertEqual(r_soir.status_code, 200)
        self.assertEqual(r_soir.context["moment_initial"], "soir")
        r_matin = self.client.get("/rituel/?volet=matin")
        self.assertEqual(r_matin.context["moment_initial"], "matin")

    @override_settings(MICRO_OUVERT_UI_SIMPLIFIEE=True)
    def test_rituel_accessible_en_mode_simplifie_via_tiroir_discret(self):
        self.client.force_login(self.pionnier)
        # Sur /profil/ en mode simplifié, le lien discret est dans le tiroir, pas dans la barre d'onglets
        r_prof = self.client.get("/profil/")
        self.assertEqual(r_prof.status_code, 200)
        self.assertContains(r_prof, 'href="/rituel/" class="nv-drawer-link"')
        self.assertContains(r_prof, "Mon rituel du jour")
        self.assertNotContains(r_prof, 'href="/rituel/" class="nav-tab')

        # La page /rituel/ fonctionne directement en mode simplifié
        r_rit = self.client.get("/rituel/")
        self.assertEqual(r_rit.status_code, 200)
        self.assertContains(r_rit, 'id="rituel-app"')

    def test_template_rituel_sans_innerhtml_ni_safe(self):
        src = (Path(settings.BASE_DIR) / "templates" / "rituel.html").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", src)
        self.assertNotIn("|safe", src)
        self.assertIn("rendreMarkdownSur", src)
        self.assertIn("/api/rituel/", src)


