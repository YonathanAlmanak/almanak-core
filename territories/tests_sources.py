"""Tests de la console Super Admin /super-admin/sources/, du collecteur SSRF-safe et de /api/catalogue/."""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase

from profiles.models import UserProfile
from territories.models import ContenuVeille, SourceVeille
from territories.veille_sources import (
    ErreurUrlInterdite,
    importer_sources_defaut,
    synchroniser_source,
    verifier_url_publique,
)

YOUTUBE_ATOM_SAMPLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">
  <title>Gabe Masson - J'essaye d'arreter!</title>
  <entry>
    <yt:videoId>RDIUggZ6hSY</yt:videoId>
    <title>Batir les nouveaux villages du Quebec</title>
    <published>2026-12-09T14:00:00+00:00</published>
    <media:group>
      <media:description>Discussion sur Neovillage et la souverainete locale.
https://example.org/promo
00:00 Intro</media:description>
    </media:group>
  </entry>
  <entry>
    <yt:videoId>ANNONCE1234</yt:videoId>
    <title>Annonce live demain soir</title>
    <published>2026-12-08T14:00:00+00:00</published>
    <media:group><media:description>Live</media:description></media:group>
  </entry>
</feed>"""

PODCAST_RSS_SAMPLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel>
    <title>Balado des Villages</title>
    <itunes:image href="https://exemple.org/cover.jpg"/>
    <item>
      <title>Episode 12 - Souverainete alimentaire</title>
      <link>https://exemple.org/balado/ep12</link>
      <pubDate>Tue, 15 Dec 2026 12:00:00 +0000</pubDate>
      <description>&lt;p&gt;Entretien avec des maraichers locaux.&lt;/p&gt;</description>
      <enclosure url="https://exemple.org/audio/ep12.mp3" type="audio/mpeg"/>
    </item>
  </channel>
</rss>"""

SUBSTACK_RSS_SAMPLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>Carnet Neovillage</title>
    <item>
      <title>Lettre d'hiver sur les villages</title>
      <link>https://carnet.substack.com/p/lettre-hiver</link>
      <pubDate>Wed, 16 Dec 2026 09:00:00 +0000</pubDate>
      <description>Resume court de la lettre.</description>
      <content:encoded>&lt;p&gt;Voir https://www.youtube.com/watch?v=RDIUggZ6hSY&lt;/p&gt;</content:encoded>
      <enclosure url="https://exemple.org/lettre.jpg" type="image/jpeg"/>
    </item>
  </channel>
</rss>"""


class SourcesVeilleTests(TestCase):
    def setUp(self):
        self.superadmin = User.objects.create_user("boss", "boss@example.org", "pass1234", is_superuser=True)
        UserProfile.objects.create(user=self.superadmin, role=UserProfile.SUPERADMIN)
        self.membre = User.objects.create_user("alice", "alice@example.org", "pass1234")
        UserProfile.objects.create(user=self.membre, role=UserProfile.MEMBER)

    def test_permissions_super_admin_sources(self):
        r_anon = self.client.get("/super-admin/sources/")
        self.assertEqual(r_anon.status_code, 302)
        self.assertIn("/connexion/", r_anon["Location"])

        self.client.force_login(self.membre)
        r_mem = self.client.get("/super-admin/sources/")
        self.assertEqual(r_mem.status_code, 403)

        self.client.force_login(self.superadmin)
        r_sa = self.client.get("/super-admin/sources/")
        self.assertEqual(r_sa.status_code, 200)
        self.assertContains(r_sa, "Ajouter une chaîne")

    def test_garde_fou_ssrf_bloque_hotes_locaux_et_prives(self):
        for bad in (
            "http://127.0.0.1:8000/feed",
            "http://localhost/rss",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/internal.xml",
            "file:///etc/passwd",
            "ftp://example.org/feed.xml",
        ):
            with self.assertRaises(ErreurUrlInterdite, msg=f"Aurait dû bloquer {bad}"):
                verifier_url_publique(bad)

    @patch("territories.veille_sources.verifier_url_publique", side_effect=lambda u: u)
    @patch("territories.veille_sources.lire_url_publique")
    def test_ajout_podcast_auto_detection_et_api_catalogue(self, mock_lire, _mock_ssrf):
        mock_lire.return_value = PODCAST_RSS_SAMPLE
        self.client.force_login(self.superadmin)

        r = self.client.post(
            "/super-admin/sources/ajouter/",
            {
                "url": "https://exemple.org/podcast.xml",
                "statut": SourceVeille.CHAINE_NEOVILLAGE,
                "themes": ["autonomie", "villages"],
                "auto_publier": "1",
                "max_elements": "5",
            },
            follow=True,
        )
        self.assertEqual(r.status_code, 200)
        src = SourceVeille.objects.get(url="https://exemple.org/podcast.xml")
        self.assertEqual(src.nom, "Balado des Villages")
        self.assertEqual(src.plateforme, SourceVeille.PODCAST)
        self.assertEqual(src.statut, SourceVeille.CHAINE_NEOVILLAGE)
        self.assertEqual(src.themes, ["autonomie", "villages"])
        self.assertEqual(src.contenus.count(), 1)

        # Vérifie l'API publique /api/catalogue/
        self.client.logout()
        r_api = self.client.get("/api/catalogue/")
        self.assertEqual(r_api.status_code, 200)
        self.assertEqual(r_api["Access-Control-Allow-Origin"], "*")
        data = r_api.json()
        self.assertEqual(data["nb"], 1)
        it = data["contenus"][0]
        self.assertEqual(it["source"], "podcast")
        self.assertEqual(it["statut"], "chaine_neovillage")
        self.assertEqual(it["audio"], "https://exemple.org/audio/ep12.mp3")
        self.assertEqual(it["image"], "https://exemple.org/cover.jpg")
        self.assertEqual(it["themes"], ["autonomie", "villages"])

    @patch("territories.veille_sources.verifier_url_publique", side_effect=lambda u: u)
    @patch("territories.veille_sources.lire_url_publique")
    def test_validation_manuelle_moderation_pause_et_deduplication_youtube(self, mock_lire, _mock_ssrf):
        self.client.force_login(self.superadmin)
        src_yt = SourceVeille.objects.create(
            url="https://www.youtube.com/channel/UC1234567890abcdef",
            nom="Gabe Masson",
            plateforme=SourceVeille.YOUTUBE,
            statut=SourceVeille.RESEAU,
            type_force="reseau",
            themes=["villages"],
            auto_publier=False,
        )
        mock_lire.return_value = YOUTUBE_ATOM_SAMPLE
        res = synchroniser_source(src_yt)
        self.assertTrue(res["ok"])
        # L'annonce est filtrée sur reseau, 1 vidéo reste en attente
        self.assertEqual(res["nouveaux"], 1)
        item = ContenuVeille.objects.get(source=src_yt)
        self.assertEqual(item.etat, ContenuVeille.EN_ATTENTE)
        self.assertEqual(self.client.get("/api/catalogue/").json()["nb"], 0)

        # Approbation 1 clic en Entrevue
        self.client.post(f"/super-admin/sources/contenu/{item.pk}/action/", {"action": "publier", "type": "entrevue"})
        item.refresh_from_db()
        self.assertEqual(item.etat, ContenuVeille.PUBLIE)
        self.assertEqual(item.type, "entrevue")
        self.assertEqual(self.client.get("/api/catalogue/").json()["nb"], 1)

        # Nouvelle sync ne doit PAS écraser l'état publié ni récréer de doublon
        res2 = synchroniser_source(src_yt)
        self.assertEqual(res2["nouveaux"], 0)
        item.refresh_from_db()
        self.assertEqual(item.etat, ContenuVeille.PUBLIE)

        # Si un Substack publié embarque la même vidéo YouTube, /api/catalogue/ déduplique
        src_sub = SourceVeille.objects.create(
            url="https://carnet.substack.com/feed",
            nom="Carnet Neovillage",
            plateforme=SourceVeille.SUBSTACK,
            statut=SourceVeille.ORIGINAL,
            themes=["culture"],
            auto_publier=True,
        )
        mock_lire.return_value = SUBSTACK_RSS_SAMPLE
        synchroniser_source(src_sub)
        cat = self.client.get("/api/catalogue/").json()
        self.assertEqual(cat["nb"], 1)
        self.assertEqual(cat["contenus"][0]["source"], "substack")

        # Modifier thèmes et pause
        self.client.post(
            f"/super-admin/sources/{src_sub.pk}/action/",
            {"action": "modifier", "nom": "Carnet Officiel", "statut": "original", "themes": ["ia", "villages"], "auto_publier": "1"},
        )
        cat2 = self.client.get("/api/catalogue/").json()
        self.assertEqual(cat2["contenus"][0]["signature"], "Carnet Officiel")
        self.assertEqual(cat2["contenus"][0]["themes"], ["ia", "villages"])

        # Pause masque immédiatement dans /api/catalogue/
        self.client.post(f"/super-admin/sources/{src_sub.pk}/action/", {"action": "basculer"})
        self.assertEqual(self.client.get("/api/catalogue/").json()["contenus"][0]["source"], "youtube")

    def test_importer_sources_defaut_idempotent(self):
        n1 = importer_sources_defaut()
        n2 = importer_sources_defaut()
        self.assertEqual(n1, 10)
        self.assertEqual(n2, 0)
        self.assertEqual(SourceVeille.objects.count(), 10)
