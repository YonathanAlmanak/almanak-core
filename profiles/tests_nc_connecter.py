"""Tests pour le relais Login Flow v2 (clé dans l'appareil)."""
import json
from unittest.mock import patch, MagicMock

from django.contrib.auth.models import User
from django.test import TestCase, Client


class LoginFlowInitTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("testeur", password="motdepasse10")
        self.client = Client()
        self.client.login(username="testeur", password="motdepasse10")

    def test_non_authentifie_redirige(self):
        c = Client()
        r = c.post("/api/nc/connecter/init/",
                    json.dumps({"nc_url": "https://atelier.neovillage.org"}),
                    content_type="application/json")
        self.assertEqual(r.status_code, 302)

    def test_instance_non_autorisee(self):
        r = self.client.post("/api/nc/connecter/init/",
                             json.dumps({"nc_url": "https://evil.example.com"}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 403)

    @patch("profiles.nc_connecter._http.post")
    def test_init_reussi(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {
            "login": "https://atelier.neovillage.org/login/v2/flow/xxx",
            "poll": {"token": "abc", "endpoint": "https://atelier.neovillage.org/login/v2/poll"},
        }
        mock_post.return_value = mock_resp

        r = self.client.post("/api/nc/connecter/init/",
                             json.dumps({"nc_url": "https://atelier.neovillage.org"}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertIn("login", data)
        self.assertIn("poll", data)


class LoginFlowPollTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("testeur", password="motdepasse10")
        self.client = Client()
        self.client.login(username="testeur", password="motdepasse10")

    def test_endpoint_non_autorise(self):
        r = self.client.post("/api/nc/connecter/poll/",
                             json.dumps({"endpoint": "https://evil.com/poll", "token": "x"}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 403)

    @patch("profiles.nc_connecter._http.post")
    def test_poll_en_attente(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_post.return_value = mock_resp

        r = self.client.post("/api/nc/connecter/poll/",
                             json.dumps({
                                 "endpoint": "https://atelier.neovillage.org/login/v2/poll",
                                 "token": "abc",
                             }),
                             content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["en_attente"])

    @patch("profiles.nc_connecter._http.post")
    def test_poll_reussi(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "server": "https://atelier.neovillage.org",
            "loginName": "yonathan",
            "appPassword": "secret-app-pass",
        }
        mock_post.return_value = mock_resp

        r = self.client.post("/api/nc/connecter/poll/",
                             json.dumps({
                                 "endpoint": "https://atelier.neovillage.org/login/v2/poll",
                                 "token": "abc",
                             }),
                             content_type="application/json")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["loginName"], "yonathan")
        self.assertEqual(data["appPassword"], "secret-app-pass")


class ProxyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("testeur", password="motdepasse10")
        self.client = Client()
        self.client.login(username="testeur", password="motdepasse10")

    def test_chemin_non_autorise(self):
        r = self.client.post("/api/nc/proxy/",
                             json.dumps({
                                 "nc_url": "https://atelier.neovillage.org",
                                 "path": "ocs/v1.php/cloud/users",
                                 "loginName": "x",
                                 "appPassword": "y",
                             }),
                             content_type="application/json")
        self.assertEqual(r.status_code, 403)
        self.assertIn("non autorisé", r.json()["erreur"].lower())

    @patch("profiles.nc_connecter._http.get")
    def test_proxy_deck_boards(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = [{"id": 1, "title": "Almanak"}]
        mock_get.return_value = mock_resp

        r = self.client.post("/api/nc/proxy/",
                             json.dumps({
                                 "nc_url": "https://atelier.neovillage.org",
                                 "path": "apps/deck/api/v1/boards",
                                 "loginName": "yonathan",
                                 "appPassword": "secret",
                             }),
                             content_type="application/json")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["status"], 200)
        self.assertEqual(len(data["data"]), 1)

    @patch("profiles.nc_connecter._http.get")
    def test_proxy_cle_expiree(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 401
        mock_get.return_value = mock_resp

        r = self.client.post("/api/nc/proxy/",
                             json.dumps({
                                 "nc_url": "https://atelier.neovillage.org",
                                 "path": "apps/deck/api/v1/boards",
                                 "loginName": "yonathan",
                                 "appPassword": "expired",
                             }),
                             content_type="application/json")
        self.assertEqual(r.status_code, 401)
