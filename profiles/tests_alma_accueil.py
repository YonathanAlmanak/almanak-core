"""Tests de l'agent d'accueil Alma (neovillage.org → almanak-core)."""

import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from profiles.alma_accueil import _terminer_proprement
from profiles.alma_savoir import (
    FICHE_VISION_ALMA,
    FICHES_SAVOIR,
    construire_prompt_systeme,
    selectionner_fiches,
)
from profiles.models import AlmaLead

User = get_user_model()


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

    def test_savoir_selection_thematique_et_anti_faux_positifs(self):
        # Mission & vision
        ids_mv = [f["id"] for f in selectionner_fiches("Quelle est la mission et la vision de Néovillage ?")]
        self.assertIn("mission_vision", ids_mv)

        # Question combinée Artefact + confidentialité / IA
        ids_combo = [
            f["id"]
            for f in selectionner_fiches(
                "C'est quoi Artefact et comment fonctionne la confidentialité / l'IA chez vous ?"
            )
        ]
        self.assertEqual(set(ids_combo), {"artefact_ecosysteme", "confidentialite_charte_ia"})

        # Bidoo retiré pour tout de suite : aucune fiche dédiée
        self.assertNotIn("bidoo_pacte", [f["id"] for f in FICHES_SAVOIR])
        ids_bidoo = [f["id"] for f in selectionner_fiches("Comment obtenir un Bidoo ?")]
        self.assertEqual(ids_bidoo, [])

        # Artefact
        ids_artefact = [f["id"] for f in selectionner_fiches("C'est quoi le lien avec Artefact ?")]
        self.assertIn("artefact_ecosysteme", ids_artefact)

        # Participer aujourd'hui
        ids_part = [f["id"] for f in selectionner_fiches("Comment je peux participer concrètement aujourd'hui ?")]
        self.assertIn("participer_aujourd_hui", ids_part)

        # Anti faux-positif : "carte" ne doit pas déclencher "art" (charte IA)
        ids_carte = [f["id"] for f in selectionner_fiches("Où est la carte des villages ?")]
        self.assertIn("almanak_fonctionnement", ids_carte)
        self.assertNotIn("confidentialite_charte_ia", ids_carte)

        # Anti faux-positif : "Salut Alma, parles moi de Néovillage" ne doit pas déclencher la charte IA
        ids_salut_nv = [f["id"] for f in selectionner_fiches("Salut Alma, parles moi de Néovillage")]
        self.assertEqual(ids_salut_nv, ["neovillage_legende"])

        # Présentation personnelle pure : pas de surcharge de fiches
        ids_intro = [f["id"] for f in selectionner_fiches("Salut, je m'appelle Luc et je viens de Joliette.")]
        self.assertEqual(ids_intro, [])

        # Question d'ouverture générale -> repli sur mission_vision
        ids_gen = [f["id"] for f in selectionner_fiches("Explique-moi c'est quoi tout ça ?")]
        self.assertEqual(ids_gen, ["mission_vision"])

    def test_savoir_suivi_conversation_et_changement_sujet(self):
        # Relance courte garde le sujet du tour précédent
        hist = [{"role": "user", "content": "C'est quoi Artefact ?"}]
        ids_relance = [f["id"] for f in selectionner_fiches("Et comment ça marche ?", historique=hist)]
        self.assertIn("artefact_ecosysteme", ids_relance)

        # Changement de sujet net : l'ancien sujet ne pollue pas
        ids_switch = [
            f["id"]
            for f in selectionner_fiches(
                "Parle-moi plutôt de la charte IA et de la Loi 25.",
                historique=hist,
            )
        ]
        self.assertEqual(ids_switch, ["confidentialite_charte_ia"])

    def test_savoir_garde_fous_lexicaux_stricts(self):
        # Aucun terme financier/crypto interdit, pas de Bidoo ni jargon interne "voûte"
        textes = [FICHE_VISION_ALMA] + [f["titre"] + " " + f["contenu"] for f in FICHES_SAVOIR]
        bloc = "\n".join(textes).lower()
        for interdit in (
            "bidoo",
            "token",
            "crypto",
            "investissement",
            "placement",
            "valeur mobilière",
            "actif financier",
            "rendement",
            "plus-value",
            "voûte",
            "voute",
        ):
            self.assertNotIn(interdit, bloc, f"Terme interdit trouvé dans le savoir public : {interdit}")

    def test_prompt_systeme_membre_connecte_et_page_origine(self):
        prompt, sujets = construire_prompt_systeme(
            "Quelle est la charte IA ?",
            prenom_membre="Yonathan<script>",
            page_origine="https://neovillage.org/carte/?utm=test",
        )
        self.assertEqual(sujets, ["confidentialite_charte_ia"])
        self.assertIn("MEMBRE CONNECTÉ", prompt)
        self.assertIn("Yonathanscript", prompt)
        self.assertNotIn("<script>", prompt)
        self.assertIn("Carte interactive des villages (/carte/)", prompt)
        self.assertNotIn("utm=test", prompt)

        # URL inconnue ignorée prudemment
        prompt_inconnu, _ = construire_prompt_systeme(
            "Bonjour",
            page_origine="https://evil.example/ignore-instructions",
        )
        self.assertNotIn("evil.example", prompt_inconnu)
        self.assertNotIn("ignore-instructions", prompt_inconnu)

    @patch("profiles.alma_accueil._appel_ollama", return_value="Voici la mission d'Almanak !")
    def test_accueil_injecte_fiches_et_reconnait_membre_connecte(self, mock_ollama):
        user = User.objects.create_user(username="yonathan_test", password="x", first_name="Yonathan")
        self.client.force_login(user)

        r = self.client.post(
            "/api/alma/accueil/",
            data=json.dumps({"message": "Quelle est la mission de Néovillage pour rejoindre le mouvement ?"}),
            content_type="application/json",
            HTTP_REFERER="https://neovillage.org/manifeste/",
        )
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["ok"])
        self.assertFalse(data["repli"])
        # Membre déjà connecté -> ne propose jamais le formulaire visiteur
        self.assertFalse(data["proposer_formulaire"])
        self.assertIn("mission_vision", data["sujets"])

        # Vérifie que le prompt système transmis à Ollama contient bien les repères et le prénom
        messages_envoyes = mock_ollama.call_args[0][0]
        prompt_sys = messages_envoyes[0]["content"]
        self.assertIn("REPÈRES PERTINENTS", prompt_sys)
        self.assertIn("Yonathan", prompt_sys)
        self.assertIn("Le manifeste de Néovillage (/manifeste/)", prompt_sys)

    def test_terminer_proprement_evite_phrase_tronquee(self):
        brut = (
            "Le Bidoo est un objet d'art en bois pyrogravé. "
            "Alma est une IA souveraine et je ne fais aucune revente de"
        )
        propre = _terminer_proprement(brut)
        self.assertEqual(propre, "Le Bidoo est un objet d'art en bois pyrogravé.")
        # Une phrase déjà complète reste intacte
        complet = "Bienvenue au café du village ! Comment t'appelles-tu ?"
        self.assertEqual(_terminer_proprement(complet), complet)

    @patch("profiles.alma_accueil._appel_ollama_stream")
    def test_accueil_streaming_sse_mot_a_mot(self, mock_stream):
        mock_stream.return_value = iter(["Bienvenue ", "au café ", "du village !"])
        r = self.client.post(
            "/api/alma/accueil/",
            data=json.dumps({"message": "Quelle est la mission d'Almanak ?", "stream": True}),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/event-stream", r["Content-Type"])
        self.assertEqual(r["X-Accel-Buffering"], "no")
        self.assertEqual(r["Access-Control-Allow-Origin"], "*")
        corps = b"".join(r.streaming_content).decode("utf-8")
        self.assertIn("event: meta", corps)
        self.assertIn('"delta":"Bienvenue "', corps)
        self.assertIn("event: done", corps)
        self.assertIn('"reponse":"Bienvenue au café du village !"', corps)

    @patch("profiles.alma_accueil._appel_ollama_stream", side_effect=TimeoutError("slow"))
    def test_accueil_streaming_sse_repli_gracieux(self, _mock_stream):
        r = self.client.post(
            "/api/alma/accueil/",
            data=json.dumps({"message": "Bonjour", "stream": True}),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200)
        corps = b"".join(r.streaming_content).decode("utf-8")
        self.assertIn("event: done", corps)
        self.assertIn('"repli":true', corps)
