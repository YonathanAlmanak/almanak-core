"""Tests du relais d'entrevue différée (profiles/portrait_relais.py)."""

import json
import os
import tempfile
import urllib.parse
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings

CLE_TEST = "cle-secrète-de-test-pour-portrait-relais-2026"


def _entretien_exemple():
    return {
        "personne": "Rachel Fahlman",
        "prenom": "Rachel",
        "village": "Saint-Zéphirin-de-Courval",
        "signature": "Yonathan",
        "accueil": {"texte": "Bonjour Rachel.\n\nPrends ton temps.", "media": "audio"},
        "questions": [
            {
                "titre": "Un lieu",
                "texte": "Où nous amènerais-tu d'abord ?",
                "media": "audio",
                "temoignage_cache": "slot-q1",
                "sous": [{"texte": "Et en hiver ?", "ajoutee": "2026-12-23"}],
            },
            {
                "titre": "Le déclic",
                "texte": "Qu'est-ce qui t'a fait dire c'est ici ?",
            },
        ],
        "temoignages": [
            {
                "slot": "slot-q1",
                "de": "Marie",
                "texte": "Rachel illumine chaque conseil.",
                "media": "audio",
            }
        ],
        "perche": {
            "de": "Yonathan",
            "contexte": "On s'est rencontrés à Saint-Zéphirin.",
            "temoignage": "Tu fais vivre le village.",
        },
        "main_tendue": {
            "reciprocite": "Un mot en retour ?",
            "perche": "À qui tends-tu la perche ?",
        },
        "photos": {"max": 5, "aide": "Ta photo de profil et ton village."},
        "fin": {"texte": "Merci Rachel.", "media": "audio"},
        "almanak": {
            "titre": "Ton profil sur l'Almanak",
            "texte": "Ouvre ton profil en un clic.",
            "bouton": "Découvrir l'Almanak →",
            "url": "https://almanak.neovillage.org/inscription/",
        },
    }


class PortraitRelaisTests(SimpleTestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(prefix="test_portrait_relais_")
        self.racine = Path(self.tmpdir.name)
        self.env_patcher = patch.dict(
            os.environ,
            {
                "PORTRAIT_CLE": CLE_TEST,
                "PORTRAIT_DEPOT": "",
                "PORTRAIT_NEXTCLOUD_URL": "https://atelier.neovillage.org",
            },
        )
        self.env_patcher.start()
        self.settings_ctx = override_settings(PORTRAITS_ROOT=self.racine)
        self.settings_ctx.enable()

    def tearDown(self):
        self.settings_ctx.disable()
        self.env_patcher.stop()
        self.tmpdir.cleanup()

    def _pousser(self, entretien=None, jeton=None):
        payload = {
            "action": "pousser",
            "slug": "2026-11 — Portrait de Rachel Fahlman",
            "entretien": entretien or _entretien_exemple(),
        }
        if jeton:
            payload["jeton"] = jeton
        return self.client.post(
            "/api/portrait/admin",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_PORTRAIT_CLE=CLE_TEST,
        )

    def test_page_html_privee_et_entetes(self):
        resp = self.client.get("/portrait/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("noindex", resp["X-Robots-Tag"])
        self.assertIn("no-store", resp["Cache-Control"])
        self.assertIn("Ton portrait", resp.content.decode("utf-8"))

    def test_admin_refuse_sans_cle_ou_mauvaise_cle(self):
        r1 = self.client.post("/api/portrait/admin", data="{}", content_type="application/json")
        self.assertEqual(r1.status_code, 403)
        r2 = self.client.post(
            "/api/portrait/admin",
            data="{}",
            content_type="application/json",
            HTTP_X_PORTRAIT_CLE="mauvaise-cle-trop-courte",
        )
        self.assertEqual(r2.status_code, 403)

    def test_pousser_lire_sceau_et_reponse_ecrite_versionnee(self):
        r = self._pousser()
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["questions"], 2)
        jeton = body["jeton"]

        # Lecture publique : sceau fermé avant réponse, almanak présent
        r_pub = self.client.get(f"/api/portrait/entretien?k={jeton}")
        self.assertEqual(r_pub.status_code, 200)
        pub = r_pub.json()
        self.assertEqual(pub["lien"]["etat"], "main tendue")
        self.assertEqual(pub["entretien"]["questions"][0]["sceau"], {"de": "Marie", "ouvert": False})
        self.assertEqual(pub["entretien"]["almanak"]["url"], "https://almanak.neovillage.org/inscription/")

        # Média scellé refusé (403) avant réponse
        r_med_up = self.client.post(
            f"/api/portrait/admin/media?jeton={jeton}&id=sceau-q1",
            data=b"FAKE_AUDIO_BYTES_0123456789",
            content_type="audio/mp4",
            HTTP_X_PORTRAIT_CLE=CLE_TEST,
        )
        self.assertEqual(r_med_up.status_code, 200)
        self.assertEqual(self.client.get(f"/api/portrait/media?k={jeton}&id=sceau-q1").status_code, 403)

        # Réponse écrite v1 sur q1
        meta = urllib.parse.quote(json.dumps({"forme": "ecrit"}))
        r_rep1 = self.client.post(
            f"/api/portrait/reponse?k={jeton}&cible=q1",
            data="Au bord de la rivière Nicolet.".encode("utf-8"),
            content_type="text/plain; charset=utf-8",
            HTTP_X_PORTRAIT=meta,
        )
        self.assertEqual(r_rep1.status_code, 201)
        self.assertEqual(r_rep1.json()["version"], 1)

        # Réponse v2 ne remplace pas v1
        r_rep2 = self.client.post(
            f"/api/portrait/reponse?k={jeton}&cible=q1",
            data="Au bord de la rivière Nicolet, puis au P'tit St-Zéph.".encode("utf-8"),
            content_type="text/plain; charset=utf-8",
            HTTP_X_PORTRAIT=meta,
        )
        self.assertEqual(r_rep2.status_code, 201)
        self.assertEqual(r_rep2.json()["version"], 2)
        self.assertEqual(len(r_rep2.json()["recu"]["versions"]), 2)

        # Le sceau s'ouvre maintenant + poignée de main nouée + média scellé accessible avec Range (206)
        pub2 = self.client.get(f"/api/portrait/entretien?k={jeton}").json()
        self.assertEqual(pub2["lien"]["etat"], "poignée de main")
        self.assertTrue(pub2["entretien"]["questions"][0]["sceau"]["ouvert"])
        self.assertIn("illumine", pub2["entretien"]["questions"][0]["sceau"]["texte"])

        r_range = self.client.get(f"/api/portrait/media?k={jeton}&id=sceau-q1", HTTP_RANGE="bytes=0-9")
        self.assertEqual(r_range.status_code, 206)
        self.assertEqual(r_range.content, b"FAKE_AUDIO")
        self.assertEqual(r_range["Content-Range"], "bytes 0-9/27")
        self.assertEqual(r_range["Accept-Ranges"], "bytes")

        # Fichiers déposés localement en mode essai (txt + json)
        essais = list((self.racine / "essais").glob("Rachel Fahlman — q1*"))
        self.assertGreaterEqual(len(essais), 4)

    def test_photo_lieu_terminer_et_fermeture(self):
        jeton = self._pousser().json()["jeton"]

        # Photo de profil
        meta = urllib.parse.quote(json.dumps({"legende": "À Saint-Zéphirin"}))
        r_ph = self.client.post(
            f"/api/portrait/photo?k={jeton}&place=profil",
            data=b"\xff\xd8\xff\xe0FAKEJPEG",
            content_type="image/jpeg",
            HTTP_X_PORTRAIT=meta,
        )
        self.assertEqual(r_ph.status_code, 201)
        self.assertEqual(r_ph.json()["version"], 1)

        # Village
        r_lieu = self.client.post(
            f"/api/portrait/lieu?k={jeton}",
            data=json.dumps({"village": "Saint-Zéphirin-de-Courval", "carte": True}),
            content_type="application/json",
        )
        self.assertEqual(r_lieu.status_code, 201)

        # Terminer ouvre tous les sceaux même sans avoir répondu à q1
        r_fin = self.client.post(f"/api/portrait/terminer?k={jeton}")
        self.assertEqual(r_fin.status_code, 200)
        self.assertTrue(r_fin.json()["entretien"]["questions"][0]["sceau"]["ouvert"])

        # Fermer l'entretien bloque toute nouvelle réponse (423)
        r_ferme = self.client.post(
            "/api/portrait/admin",
            data=json.dumps({"action": "fermer", "jeton": jeton}),
            content_type="application/json",
            HTTP_X_PORTRAIT_CLE=CLE_TEST,
        )
        self.assertTrue(r_ferme.json()["ferme"])
        r_bloque = self.client.post(
            f"/api/portrait/reponse?k={jeton}&cible=q2",
            data=b"Essai apres fermeture",
            content_type="text/plain",
        )
        self.assertEqual(r_bloque.status_code, 423)

        # Rouvrir débloque
        r_ouv = self.client.post(
            "/api/portrait/admin",
            data=json.dumps({"action": "ouvrir", "jeton": jeton}),
            content_type="application/json",
            HTTP_X_PORTRAIT_CLE=CLE_TEST,
        )
        self.assertFalse(r_ouv.json()["ferme"])

    def test_url_almanak_non_autorisee_est_nettoyee(self):
        ent = _entretien_exemple()
        ent["almanak"]["url"] = "javascript:alert(1)"
        jeton = self._pousser(entretien=ent).json()["jeton"]
        pub = self.client.get(f"/api/portrait/entretien?k={jeton}").json()
        self.assertEqual(pub["entretien"]["almanak"]["url"], "")

    @patch("profiles.portrait_relais.requests.put")
    def test_depot_webdav_atelier_neovillage(self, mock_put):
        mock_resp = MagicMock(ok=True, status_code=201)
        mock_put.return_value = mock_resp
        with patch.dict(os.environ, {"PORTRAIT_DEPOT": "JetonDepotPublicTest"}):
            jeton = self._pousser().json()["jeton"]
            r = self.client.post(
                f"/api/portrait/reponse?k={jeton}&cible=q2",
                data="Le calme du village.".encode("utf-8"),
                content_type="text/plain; charset=utf-8",
            )
            self.assertEqual(r.status_code, 201)
            self.assertEqual(mock_put.call_count, 2)  # .txt + .json
            url_txt = mock_put.call_args_list[0].args[0]
            self.assertTrue(
                url_txt.startswith("https://atelier.neovillage.org/public.php/dav/files/JetonDepotPublicTest/")
            )
