"""Tests de l'agent d'accueil Alma (neovillage.org → almanak-core)."""

import json
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase

from profiles.models import AlmaLead


class AlmaAccueilTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_statut_options_et_get(self):
        r_opt = self.client.options("/api/alma/accueil/statut/")
        self.assertEqual(r_opt.status_code, 204)
        self.assertEqual(r_opt["Access-Control-Allow-Origin"], "*")

        with patch("profiles.alma_accueil.urllib.request.urlopen", side_effect=OSError("down")):
            r = self.client.get("/api/alma/accueil/statut/")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["ok"])
        self.assertFalse(data["ollama_en_ligne"])

    def test_accueil_message_vide_refuse(self):
        r = self.client.post(
            "/api/alma/accueil/",
            data=json.dumps({"message": "   "}),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 400)
        self.assertFalse(r.json()["ok"])

    @patch("profiles.alma_accueil._appel_ollama", return_value="Bonjour ! Néovillage relie nos villages. Comment t'appelles-tu et de quel village viens-tu ?")
    def test_accueil_reponse_normale_et_detection_formulaire(self, mock_ollama):
        r = self.client.post(
            "/api/alma/accueil/",
            data=json.dumps({"message": "Bonjour, je veux en savoir plus pour rejoindre le projet."}),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["ok"])
        self.assertFalse(data["repli"])
        self.assertTrue(data["proposer_formulaire"])
        self.assertIn("Néovillage", data["reponse"])
        mock_ollama.assert_called_once()

    @patch("profiles.alma_accueil._appel_ollama", side_effect=TimeoutError("slow"))
    def test_accueil_repli_gracieux_si_ollama_lent(self, _mock):
        r = self.client.post(
            "/api/alma/accueil/",
            data=json.dumps({"message": "C'est quoi Néovillage ?"}),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["repli"])
        self.assertTrue(data["proposer_formulaire"])

    def test_lead_validation_et_creation(self):
        # Sans consentement Loi 25 → refus
        r_bad = self.client.post(
            "/api/alma/lead/",
            data=json.dumps({"nom": "Marie Tremblay", "village": "Sainte-Émélie", "consentement_loi25": False}),
            content_type="application/json",
        )
        self.assertEqual(r_bad.status_code, 400)
        self.assertEqual(AlmaLead.objects.count(), 0)

        # Avec consentement → créé
        r_ok = self.client.post(
            "/api/alma/lead/",
            data=json.dumps({
                "nom": "Marie Tremblay",
                "village": "Sainte-Émélie-de-l'Énergie",
                "contact": "marie@exemple.qc.ca",
                "message": "Artiste locale intéressée.",
                "consentement_loi25": True,
                "page_origine": "https://neovillage.org/accueil/",
            }),
            content_type="application/json",
        )
        self.assertEqual(r_ok.status_code, 201)
        data = r_ok.json()
        self.assertTrue(data["ok"])
        self.assertIn("Marie", data["message"])
        lead = AlmaLead.objects.get(pk=data["id"])
        self.assertEqual(lead.nom, "Marie Tremblay")
        self.assertEqual(lead.village, "Sainte-Émélie-de-l'Énergie")
        self.assertTrue(lead.consentement_loi25)
        self.assertTrue(bool(lead.texte_consentement))

    def test_lead_honeypot_bloque_bot(self):
        r = self.client.post(
            "/api/alma/lead/",
            data=json.dumps({
                "nom": "Bot Spam",
                "village": "Nowhere",
                "site_web": "https://spam.example",
                "consentement_loi25": True,
            }),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(AlmaLead.objects.count(), 0)
