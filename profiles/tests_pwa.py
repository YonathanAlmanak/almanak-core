"""Tests de la PWA iOS Micro Ouvert : manifeste, icônes, Service Worker sûr et balises Safari."""
import io
import json
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from PIL import Image

from .models import UserProfile


class PwaMicroOuvertTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("demo_pwa", password="motdepasse-123")
        UserProfile.objects.create(user=self.user, nom_artiste="Démo", role=UserProfile.COLLABORATEUR)

    def test_manifest_webmanifest_valide_pour_ios_et_pwa(self):
        r = self.client.get("/manifest.webmanifest")
        self.assertEqual(r.status_code, 200)
        self.assertIn("application/manifest+json", r["Content-Type"])
        self.assertEqual(r["X-Content-Type-Options"], "nosniff")

        data = json.loads(r.content.decode("utf-8"))
        self.assertEqual(data["name"], "Micro Ouvert")
        self.assertEqual(data["short_name"], "Micro Ouvert")
        self.assertEqual(data["display"], "standalone")
        self.assertEqual(data["start_url"], "/questions/")
        self.assertEqual(data["scope"], "/")
        self.assertEqual(data["theme_color"], "#2E4A33")
        tailles = {ic["sizes"] for ic in data["icons"]}
        self.assertIn("192x192", tailles)
        self.assertIn("512x512", tailles)

    def test_icones_png_existent_aux_dimensions_exactes(self):
        # Racine /apple-touch-icon.png (180x180 opaque PNG)
        r = self.client.get("/apple-touch-icon.png")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "image/png")
        octets = b"".join(r.streaming_content)
        with Image.open(io.BytesIO(octets)) as img:
            self.assertEqual(img.format, "PNG")
            self.assertEqual(img.size, (180, 180))
            self.assertEqual(img.mode, "RGB")

        dossier = Path(settings.BASE_DIR) / "profiles" / "static" / "pwa"
        for nom, taille in (
            ("apple-touch-icon.png", (180, 180)),
            ("icon-192.png", (192, 192)),
            ("icon-512.png", (512, 512)),
            ("icon-512-maskable.png", (512, 512)),
        ):
            chemin = dossier / nom
            self.assertTrue(chemin.is_file(), nom)
            with Image.open(chemin) as img:
                self.assertEqual(img.format, "PNG")
                self.assertEqual(img.size, taille, nom)

    def test_service_worker_securise_sans_cache_prive(self):
        r = self.client.get("/sw.js")
        self.assertEqual(r.status_code, 200)
        self.assertIn("application/javascript", r["Content-Type"])
        self.assertEqual(r["Service-Worker-Allowed"], "/")
        self.assertIn("no-store", r["Cache-Control"])
        self.assertIn("no-cache", r["Cache-Control"])

        js = r.content.decode("utf-8")
        # Interdictions explicites de cache sur les routes privées/API/médias protégés
        for interdit in (
            "'/api/'",
            "'/micro-ouvert/media/'",
            "'/media/'",
            "'/depots/'",
            "'/profil/'",
            "'/messages/'",
            "'/questions/'",
            "'/connexion/'",
            "Set-Cookie",
            "private",
            "no-store",
            "skipWaiting",
            "clients.claim",
        ):
            self.assertIn(interdit, js, f"Garde-fou SW manquant : {interdit}")

    def test_page_offline_publique_sans_donnees_privees_ni_csrf(self):
        self.client.force_login(self.user)
        r = self.client.get("/offline/")
        self.assertEqual(r.status_code, 200)
        corps = r.content.decode("utf-8")
        self.assertIn("hors connexion", corps.lower())
        self.assertNotIn("csrfmiddlewaretoken", corps)
        self.assertNotIn("demo_pwa", corps)

    def test_balises_pwa_ios_presentes_sur_questions_et_connexion(self):
        for url in ("/questions/", "/connexion/"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
            html = r.content.decode("utf-8")
            for marqueur in (
                'viewport-fit=cover',
                'name="theme-color" content="#2E4A33"',
                'name="apple-mobile-web-app-capable" content="yes"',
                'name="apple-mobile-web-app-title" content="Micro Ouvert"',
                'rel="manifest" href="/manifest.webmanifest"',
                'rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png"',
                "navigator.serviceWorker.register('/sw.js'",
            ):
                self.assertIn(marqueur, html, f"{url} : {marqueur}")

    def test_collaborateur_accede_aux_routes_pwa_sans_redirection(self):
        self.client.force_login(self.user)
        for url in ("/manifest.webmanifest", "/sw.js", "/apple-touch-icon.png", "/offline/"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
