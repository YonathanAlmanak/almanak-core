"""Tests automatisés PR #20 — Portraits vivants, Vouching pionnier, Initiation 6 garants & La Toile."""
import io
import json
import struct
import tempfile
import wave

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from .accueil_alma import _trouver_affinites_publiques
from .consentements import enregistrer_consentement_carte
from .models import Notification, UserProfile, Vouch

MEDIA_TMP = tempfile.mkdtemp(prefix="almanak_pr20_media_")
MICRO_TMP = tempfile.mkdtemp(prefix="almanak_pr20_micro_")


def _creer_utilisateur(username, prenom, *, role=UserProfile.MEMBER, village="Sainte-Émélie", passions="", bio=""):
    u = User.objects.create_user(
        username=username,
        email=f"{username}@village.test",
        password="MotDePasseValide123!",
        first_name=prenom,
    )
    prof, _ = UserProfile.objects.get_or_create(user=u)
    prof.role = role
    prof.nom_artiste = prenom
    prof.village = village
    prof.passions = passions
    prof.bio_courte = bio
    prof.save()
    return u


def _image_jpeg_test(nom="photo.jpg"):
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (110, 145, 95)).save(buf, format="JPEG")
    return SimpleUploadedFile(nom, buf.getvalue(), content_type="image/jpeg")


def _audio_wav_test(nom="voix.wav"):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        # 0.5 seconde de silence/ton doux
        wf.writeframes(struct.pack("<4000h", *([0] * 4000)))
    return SimpleUploadedFile(nom, buf.getvalue(), content_type="audio/wav")


@override_settings(
    MEDIA_ROOT=MEDIA_TMP,
    MICRO_OUVERT_ROOT=MICRO_TMP,
    MICRO_OUVERT_ACCEL_PREFIX="",
    MICRO_OUVERT_UI_SIMPLIFIEE=True,
    GEOCODAGE_ACTIF=False,
)
class PortraitsVouchingEtToileTest(TestCase):
    def test_vouching_reserve_aux_pionniers_et_temoignage_vivant_avec_audio_et_masquage(self):
        pionnier = _creer_utilisateur("steve_p", "Steve", role=UserProfile.MEMBER, passions="Permaculture")
        nouveau = _creer_utilisateur("rachel_n", "Rachel", role=UserProfile.COLLABORATEUR, passions="Chant, Jardins")
        autre_collab = _creer_utilisateur("luc_c", "Luc", role=UserProfile.COLLABORATEUR)

        # 1. Un collaborateur ne peut PAS voucher (403 strict côté backend)
        self.client.force_login(autre_collab)
        r_refus = self.client.post(f"/api/vouch/{nouveau.username}/", {"message": "Coucou"})
        self.assertEqual(r_refus.status_code, 403)
        self.assertEqual(Vouch.objects.filter(cible=nouveau).count(), 0)

        # 2. Un pionnier peut voucher avec lien, message, mots-clés et audio protégé
        self.client.force_login(pionnier)
        r_ok = self.client.post(
            f"/api/vouch/{nouveau.username}/",
            {
                "lien": "Voisine de village",
                "message": "Rachel apporte une joie et une sagesse incroyable autour du feu.",
                "mots_cles": json.dumps(["Sagesse", "humour", "Sagesse", "Menuiserie"]),
                "audio": _audio_wav_test(),
            },
        )
        self.assertEqual(r_ok.status_code, 200)
        data = r_ok.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["cree"])
        self.assertEqual(data["nb_vouches"], 1)
        self.assertEqual(data["seuil_vouches"], 6)
        self.assertEqual(data["mots_cles"], ["Sagesse", "Humour", "Menuiserie"])
        self.assertTrue(data["audio_url"].startswith("/api/vouch/"))

        vouch = Vouch.objects.get(source=pionnier, cible=nouveau)
        self.assertEqual(vouch.lien, "Voisine de village")
        self.assertTrue(bool(vouch.audio))

        # Notification chaleureuse envoyée à Rachel
        notif = Notification.objects.filter(user=nouveau).first()
        self.assertIsNotNone(notif)
        self.assertIn("témoignage vocal", notif.texte)

        # Visible sur le portrait public de Rachel + média accessible
        self.client.logout()
        r_pub = self.client.get(f"/p/{nouveau.username}/")
        self.assertEqual(r_pub.status_code, 200)
        self.assertContains(r_pub, "Ce qu'on dit de Rachel")
        self.assertContains(r_pub, "Voisine de village")
        self.assertContains(r_pub, "sagesse incroyable")
        self.assertContains(r_pub, vouch.audio_url)

        r_audio = self.client.get(vouch.audio_url)
        self.assertEqual(r_audio.status_code, 200)

        # 3. Un tiers ne peut PAS masquer le témoignage de Rachel (403)
        self.client.force_login(pionnier)
        r_tiers = self.client.post(f"/api/vouch/{vouch.pk}/masquer/", {"masque": "1"})
        self.assertEqual(r_tiers.status_code, 403)

        # 4. Rachel masque son témoignage en 1 clic → disparait du portrait public + média 404 pour les tiers
        self.client.force_login(nouveau)
        r_masq = self.client.post(f"/api/vouch/{vouch.pk}/masquer/", {"masque": "1"})
        self.assertEqual(r_masq.status_code, 200)
        self.assertTrue(r_masq.json()["masque"])

        # Rachel peut toujours écouter son propre média
        self.assertEqual(self.client.get(vouch.audio_url).status_code, 200)

        # Mais un visiteur anonyme ne voit plus ni le texte ni l'audio
        self.client.logout()
        r_pub2 = self.client.get(f"/p/{nouveau.username}/")
        self.assertNotContains(r_pub2, "sagesse incroyable")
        self.assertEqual(self.client.get(vouch.audio_url).status_code, 404)

    def test_initiation_six_vouches_membre_en_regle(self):
        nouveau = _creer_utilisateur("claire_init", "Claire", role=UserProfile.COLLABORATEUR)
        for i in range(1, 7):
            p = _creer_utilisateur(f"pionnier_{i}", f"Pionnier{i}", role=UserProfile.MEMBER)
            self.client.force_login(p)
            r = self.client.post(f"/api/vouch/{nouveau.username}/", {"message": f"Bravo {i}"})
            self.assertEqual(r.status_code, 200)
            if i < 6:
                self.assertFalse(r.json()["en_regle"])
            else:
                self.assertTrue(r.json()["en_regle"])
                self.assertEqual(r.json()["nb_vouches"], 6)

        self.assertTrue(
            Notification.objects.filter(user=nouveau, type=Notification.INITIATION).exists()
        )
        self.client.logout()
        r_pub = self.client.get(f"/p/{nouveau.username}/")
        self.assertContains(r_pub, "Membre en règle")

    def test_portraits_photo_significative_recherche_et_onglet_nouveaux(self):
        avec_action = _creer_utilisateur("marc_bois", "Marc", village="Sainte-Émélie", passions="Menuiserie, Guitare", bio="Artisan bois")
        avec_action.profile.photo_action = _image_jpeg_test("marc_action.jpg")
        avec_action.profile.save(update_fields=["photo_action"])
        enregistrer_consentement_carte(avec_action, accorde=True)

        sans_photo = _creer_utilisateur("julie_nouv", "Julie", role=UserProfile.COLLABORATEUR, village="Rawdon", passions="Jardinage")
        enregistrer_consentement_carte(sans_photo, accorde=True)

        # API /api/portraits/ distingue clairement vrai visage vs sans photo
        d_api = self.client.get("/api/portraits/").json()
        par_id = {p["id"]: p for p in d_api["portraits"]}
        self.assertTrue(par_id["marc_bois"]["a_vrai_visage"])
        self.assertIn("marc_action", par_id["marc_bois"]["photo"])
        self.assertFalse(par_id["julie_nouv"]["a_vrai_visage"])
        self.assertTrue(par_id["julie_nouv"]["est_nouveau"])
        self.assertIn("Menuiserie", par_id["marc_bois"]["passions"])

        # Page /pionniers/ : recherche par nom, onglet nouveaux, bandeau Tisseur pour pionnier
        self.client.force_login(avec_action)
        r_tous = self.client.get("/pionniers/")
        self.assertEqual(r_tous.status_code, 200)
        self.assertContains(r_tous, "Marc")
        self.assertContains(r_tous, "Julie")
        self.assertContains(r_tous, "Premier fil à tisser")

        r_q = self.client.get("/pionniers/?q=Julie")
        self.assertContains(r_q, "Julie")
        self.assertNotContains(r_q, "Artisan bois")

        r_nouv = self.client.get("/pionniers/?onglet=nouveaux")
        self.assertContains(r_nouv, "Julie")

    def test_moi_aussi_toile_intelligence_collective_et_alma(self):
        alice = _creer_utilisateur("alice_t", "Alice", role=UserProfile.MEMBER, passions="Permaculture, Lutherie", bio="Factrice d'instruments")
        bob = _creer_utilisateur("bob_t", "Bob", role=UserProfile.COLLABORATEUR, passions="Menuiserie", bio="Nouveau au village")
        inactif = _creer_utilisateur("fantome", "Fantome", passions="Permaculture")
        inactif.is_active = False
        inactif.save(update_fields=["is_active"])

        # Alice reconnaît Bob avec un mot-clé « Apiculture »
        Vouch.objects.create(source=alice, cible=bob, message="Un vrai sage", mots_cles=["Apiculture", "Humour"])

        # Bob clique « ✦ Moi aussi ! » sur « Lutherie » d'Alice
        self.client.force_login(bob)
        r_ma = self.client.post(
            "/api/passion/moi-aussi/",
            data=json.dumps({"passion": "Lutherie", "cible": alice.username}),
            content_type="application/json",
        )
        self.assertEqual(r_ma.status_code, 200)
        self.assertTrue(r_ma.json()["ajoutee"])
        self.assertEqual(r_ma.json()["nb_voisins"], 2)
        bob.profile.refresh_from_db()
        self.assertIn("Lutherie", bob.profile.passions)
        self.assertTrue(
            Notification.objects.filter(user=alice, type=Notification.PASSION_COMMUNE).exists()
        )

        # /toile/ & /api/toile/ filtrent par mot-clé et excluent les comptes inactifs
        r_toile = self.client.get("/toile/?mot=Apiculture")
        self.assertEqual(r_toile.status_code, 200)
        self.assertContains(r_toile, "Bob")
        self.assertNotContains(r_toile, "Fantome")

        d_toile = self.client.get("/api/toile/?mot=Lutherie").json()
        noms = {m["username"] for m in d_toile["membres"]}
        self.assertEqual(noms, {"alice_t", "bob_t"})
        self.assertTrue(any(l["type"] == "vouch" for l in d_toile["graphe"]["liens"]))

        # Alma détecte Bob grâce au mot-clé « Apiculture » issu du Vouch d'Alice
        charlie = _creer_utilisateur("charlie_a", "Charlie", passions="Apiculture naturelle")
        affinites = _trouver_affinites_publiques(charlie, charlie.profile, max_affinites=2)
        self.assertTrue(any(a["username"] == "bob_t" for a in affinites))
