"""Tests sécurité XSS, CSRF, URLs et auth — Phase 2.4 (PROD-01, XSS-01..05, DEF-01, CONS-06)."""
import json
import re
import shutil
import tempfile
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

from django.conf import settings
from django.contrib.auth.models import User
from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.views.static import serve as static_serve

from territories.models import NouvelleMunicipale as N

from .models import QUESTIONS_QDJ, ReponseQDJ, UserProfile


class QuestionDuJourAuthEtCsrfTest(TestCase):
    """XSS-01 + CONS-06 : /api/question-du-jour/ et /api/question-du-jour/repondre/."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.qdj_file = Path(self.tmpdir) / "question_du_jour.json"
        self.qdj_file.write_text(
            json.dumps({"question": "Quelle couleur aujourd'hui ?", "date": "2099-01-01", "reponses": []}),
            encoding="utf-8",
        )
        p = mock.patch("config.urls.QDJ_FILE", self.qdj_file)
        p.start()
        self.addCleanup(p.stop)
        self.user = User.objects.create_user("alice", password="motdepasse-123", first_name="Alice")
        UserProfile.objects.create(user=self.user, nom_artiste="Alice")

    def test_api_question_du_jour_requiert_connexion(self):
        r = self.client.get("/api/question-du-jour/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/connexion/", r["Location"])

    def test_api_question_du_jour_ok_pour_membre_connecte(self):
        self.client.force_login(self.user)
        r = self.client.get("/api/question-du-jour/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("question", r.json())

    def test_api_question_repondre_refuse_sans_csrf(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        r = csrf_client.post(
            "/api/question-du-jour/repondre/",
            json.dumps({"texte": "Ma réponse"}),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 403)

    def test_api_question_repondre_accepte_avec_csrf_valide(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        # Récupère le cookie csrftoken via une page authentifiée
        csrf_client.get("/profil/")
        token = csrf_client.cookies["csrftoken"].value
        r = csrf_client.post(
            "/api/question-du-jour/repondre/",
            json.dumps({"texte": "<img src=x onerror=alert(1)>"}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])


class TemplatesXssEtDef01Test(SimpleTestCase):
    """Vérifications statiques ciblées sur profil.html, questions.html et revue_tri.html."""

    def _lire(self, rel):
        return (Path(settings.BASE_DIR) / rel).read_text(encoding="utf-8")

    def test_profil_html_qdj_micro_deck_toutdoux_brief_sans_innerhtml_utilisateur(self):
        src = self._lire("templates/profil.html")
        # XSS-01 : plus d'injection innerHTML sur le widget Question du jour
        self.assertNotIn("rDiv.innerHTML", src)
        self.assertNotIn("${rep.texte}", src)
        # XSS-03 : plus d'injection innerHTML sur Brief / Debrief
        self.assertNotIn("d.contenu.replace", src)
        self.assertIn("_rendreTexteVoute", src)
        # PROD-01 + DEF-01 : deck Micro Ouvert en DOM API + validation URL photo_url
        self.assertNotIn("el.innerHTML", src)
        self.assertNotIn("background-image:url('${carte.photo_url}')", src)
        self.assertIn("function _urlSure", src)
        # DEF-01 : MOI passé via json_script, _esc complet et Tout-doux en DOM API
        self.assertIn('json_script:"moi-username"', src)
        self.assertNotIn('const MOI = "{{ user.username }}"', src)
        self.assertIn("&quot;", src)
        self.assertIn("&#x27;", src)
        self.assertNotIn("liste.innerHTML = taches.map", src)

    def test_questions_html_sans_innerhtml_ni_safe(self):
        src = self._lire("templates/questions.html")
        self.assertNotIn("innerHTML", src)
        self.assertNotIn("|safe", src)

    def test_revue_tri_html_sans_innerhtml_ni_esc_incomplet(self):
        src = self._lire("templates/revue_tri.html")
        self.assertNotIn("innerHTML", src)
        self.assertNotIn("function esc(s)", src)
        self.assertIn("function urlSure(", src)


class ProfilPublicEtAdminBidooXssTest(TestCase):
    """XSS-04 (admin_bidoo.html) + DEF-01 (profil_public.html)."""

    def test_admin_bidoo_prenom_avec_apostrophe_et_payload_sans_onclick(self):
        rendu = render_to_string("admin_bidoo.html", {
            "auteur": True,
            "nb_total": 1,
            "nb_libres": 1,
            "nb_utilises": 0,
            "libres": [{
                "virga": 7,
                "code": "ABC-123",
                "prenom": "L'Ange');alert(1);//",
                "temp_pass": "temp'pass",
            }],
            "utilises": [],
            "erreur": "",
            "flash": "",
        })
        self.assertNotIn("onclick=\"copier(", rendu)
        self.assertIn("data-copier-invitation", rendu)
        self.assertNotIn("');alert(1);//", rendu)
        self.assertIn("&#x27;", rendu)

    def test_profil_public_media_sans_onclick_interpole_et_banniere_echappee(self):
        u = User.objects.create_user("marc", password="motdepasse-123")
        UserProfile.objects.create(
            user=u,
            nom_artiste="Marc",
            photo_banniere="bannieres/test'quote.jpg",
        )
        ReponseQDJ.objects.create(
            user=u,
            question_id=QUESTIONS_QDJ[0]["id"],
            question_texte="Q ?",
            corps="Bonjour",
            video="qdj/videos/v.mp4",
            audio="qdj/audios/a.m4a",
            consent_profil=True,
        )
        r = self.client.get("/p/marc/")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode("utf-8")
        self.assertNotIn("onclick=\"ouvrirMedia(", html)
        self.assertNotIn("onclick=\"toggleAudio(", html)
        self.assertIn("data-ouvrir-media=", html)
        self.assertIn("function _urlMediaSure(", html)
        self.assertIn("test%27quote.jpg", html)
        self.assertNotIn("url('/media/bannieres/test'quote.jpg')", html)

    def test_profil_public_banniere_sans_double_encodage_ni_404(self):
        """REG-01 : les bannières existantes avec espaces, accents ou %20/%C3%A9 restent accessibles."""
        media_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media_dir, ignore_errors=True)
        nom_fichier = "ma banniere ete_é.jpg"
        dossier = Path(media_dir) / "bannieres"
        dossier.mkdir(parents=True, exist_ok=True)
        contenu_img = b"\xff\xd8\xff\xe0banniere-test"
        (dossier / nom_fichier).write_bytes(contenu_img)

        with override_settings(MEDIA_ROOT=media_dir):
            u = User.objects.create_user("claire", password="motdepasse-123")
            profil = UserProfile.objects.create(
                user=u,
                nom_artiste="Claire",
                photo_banniere=f"bannieres/{nom_fichier}",
            )
            r = self.client.get("/p/claire/")
            self.assertEqual(r.status_code, 200)
            html = r.content.decode("utf-8")
            m = re.search(r"background-image:\s*url\('([^']+)'\)", html)
            self.assertIsNotNone(m)
            url_rendue = m.group(1)

            # Pas de double encodage (%2520 / %25C3%25A9) : URL identique à FileSystemStorage.url()
            self.assertEqual(url_rendue, profil.photo_banniere.url)
            self.assertIn("%20", url_rendue)
            self.assertIn("%C3%A9", url_rendue)
            self.assertNotIn("%25", url_rendue)

            # L'ancienne bannière reste effectivement accessible sur disque via l'URL rendue
            chemin_relatif = unquote(url_rendue.removeprefix("/media/"))
            req = RequestFactory().get(url_rendue)
            rep_media = static_serve(req, chemin_relatif, document_root=media_dir)
            self.assertEqual(rep_media.status_code, 200)
            corps = b"".join(rep_media.streaming_content)
            rep_media.close()
            self.assertEqual(corps, contenu_img)

        # Cas explicite d'une URL déjà encodée (%20, %C3%A9) + apostrophe à protéger
        tpl = Template('{{ u|urlencode:"/:%" }}')
        deja_encodee = tpl.render(Context({"u": "/media/bannieres/ma%20banniere%20%C3%A9t%C3%A9.jpg"}))
        self.assertEqual(deja_encodee, "/media/bannieres/ma%20banniere%20%C3%A9t%C3%A9.jpg")
        self.assertNotIn("%25", deja_encodee)
        avec_apostrophe = tpl.render(Context({"u": "/media/bannieres/l'hiver%20%C3%A9.jpg"}))
        self.assertEqual(avec_apostrophe, "/media/bannieres/l%27hiver%20%C3%A9.jpg")


class RevueUrlsXss05Test(TestCase):
    """XSS-05 : rejet des URLs javascript: à l'import et neutralisation à l'affichage."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.token_file = Path(self.tmpdir) / ".admin_token"
        self.token_file.write_text("jeton-sec", encoding="utf-8")
        ov = override_settings(ALMANAK_ADMIN_TOKEN_FILE=str(self.token_file))
        ov.enable()
        self.addCleanup(ov.disable)

        self.editeur = User.objects.create_user("editeur", password="motdepasse-123")
        p, _ = UserProfile.objects.get_or_create(user=self.editeur)
        p.role = UserProfile.ADMIN
        p.badge_editeur = True
        p.save()

    def test_api_importer_rejette_urls_javascript_et_accepte_https(self):
        mauvaises = [
            "javascript:alert(1)",
            " JavaScript:alert(1)",
            "java\tscript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "vbscript:msgbox(1)",
            "//evil.example/x",
            "https://",
        ]
        items = [{"url": u, "titre": "Piège", "emetteur": "Test"} for u in mauvaises]
        items.append({"url": "https://sutton.ca/article-ok", "titre": "Article sain", "emetteur": "Sutton"})

        r = self.client.post(
            "/api/revue/importer/",
            data=json.dumps({"nouvelles": items}),
            content_type="application/json",
            HTTP_X_ADMIN_TOKEN="jeton-sec",
        )
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["creees"], 1)
        self.assertEqual(data["rejetees"], len(mauvaises))
        self.assertEqual(list(N.objects.values_list("url", flat=True)), ["https://sutton.ca/article-ok"])

    def test_revue_et_revue_tri_neutralisent_url_javascript_deja_en_base(self):
        N.objects.create(
            url='javascript:alert("xss")',
            titre='Titre "dangereux" <script>alert(1)</script>',
            emetteur="Source",
            mrc="Matawinie",
        )
        self.client.force_login(self.editeur)

        r_liste = self.client.get("/revue/")
        self.assertEqual(r_liste.status_code, 200)
        self.assertNotContains(r_liste, 'href="javascript:')
        self.assertNotContains(r_liste, "<script>alert(1)</script>")

        r_tri = self.client.get("/revue/tri/")
        self.assertEqual(r_tri.status_code, 200)
        self.assertEqual(r_tri.context["cartes"][0]["url"], "")
        self.assertNotContains(r_tri, "javascript:alert")
