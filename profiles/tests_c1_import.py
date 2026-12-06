"""Tests automatisés de l'importation bêta Micro Ouvert (Scénario minimal C1) et de l'activation individuelle."""
import io
import json
import re
import tempfile
from datetime import timedelta
from pathlib import Path

from PIL import Image
from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from .activation_c1 import emettre_jeton_activation, hacher_jeton_activation
from .consentements import a_consentement_publication
from .fixtures_medias_test import octets_mp4
from .import_historique_c1 import (
    ErreurSecuriteImportC1,
    extraire_donnees_visages_js,
    verifier_isolation_staging,
)
from .models import (
    CONSENTEMENT_PUBLICATION_VERSION,
    ConsentementPublication,
    JetonActivationProfil,
    ReponseQDJ,
    UserProfile,
)

MEDIA_TMP_C1 = Path(tempfile.mkdtemp(prefix="nv_c1_media_"))
MICRO_TMP_C1 = Path(tempfile.mkdtemp(prefix="nv_c1_micro_"))


def _jpeg_bytes(couleur=(36, 72, 48)):
    buf = io.BytesIO()
    Image.new("RGB", (320, 400), couleur).save(buf, format="JPEG", quality=80)
    return buf.getvalue()


VISAGES_JS_ECHANTILLON = """/* Extrait représentatif de visages.js */
window.VISAGES = {
  questions: [
    {"id": "medaille", "texte": "Quel voisin mérite une médaille, et pourquoi ?", "court": "Le voisin médaillé"},
    {"id": "ici", "texte": "Qu'est-ce qui te garde ici, dans ton village ?", "court": "Ce qui te garde ici"}
  ],
  reponses: [
    {"id": "yonathan-11", "nom": "Yonathan", "village": "Sainte-Émélie-de-l'Énergie", "signature": "Yonathan, de Sainte-Émélie-de-l'Énergie", "duree": "0:51", "lat": 46.3175, "lon": -73.6458, "citation": "Je remets une médaille à Louise Miller", "texte": "Transcription intégrale médaille.", "q": "medaille"},
    {"id": "yonathan", "q": "ici", "nom": "Yonathan", "village": "Sainte-Émélie-de-l'Énergie", "signature": "Yonathan, de Sainte-Émélie-de-l'Énergie", "duree": "0:15", "lat": 46.32, "lon": -73.64, "citation": "On évolue, ensemble.", "texte": "Transcription intégrale ici."},
    {"id": "pierre-8", "q": "ici", "nom": "Pierre", "village": "Saint-Adrien", "signature": "Pierre, de Saint-Adrien", "duree": "1:00", "lat": 45.783, "lon": -71.967, "citation": "On a moins d'espace pour la fuite", "texte": "Transcription Pierre de Saint-Adrien."},
    {"id": "caroline-9", "q": "ici", "nom": "Caroline", "village": "Neuville", "signature": "Caroline, de Neuville", "duree": "0:46", "lat": 46.698, "lon": -71.582, "citation": "Je ne me sens pas incognito", "texte": "Transcription Caroline Neuville."},
    {"id": "caroline-10", "q": "ici", "nom": "Caroline", "village": "Roberval", "signature": "Caroline, de Roberval", "duree": "0:39", "lat": 48.519, "lon": -72.223, "citation": "Ce beau grand lac", "texte": "Transcription Caroline Roberval."},
    {"id": "grac-7", "q": "ici", "nom": "Grac", "village": "St-Gabriel de Brandon", "signature": "Grac, de Saint-Gabriel-de-Brandon", "duree": "0:56", "lat": 46.3, "lon": -73.3833, "citation": "Enracinée depuis huit ans", "texte": "Transcription Grac."},
    {id:"josef", q:"ici", nom:"Josef", village:"Saint-Eustache", signature:"Josef, de Saint-Eustache", duree:"0:57", lat:45.565, lon:-73.905, citation:"On est eustachois par choix.", texte:"Transcription Josef."},
    {id:"yt-externe", q:"ici", nom:"Externe", village:"Ailleurs", youtube:"abc123", citation:"Ignoré", texte:"Hors périmètre"},
    {id:"archive-seule", q:"ici", nom:"Secret", village:"Ailleurs", archives_seulement:true, citation:"Archive", texte:"Ne jamais importer"}
  ]
};
window.VISAGES.auteurs = [
  {id:"colin", nom:"Colin", village:"St-Malachie", citation:"Billet écrit", lien:"/nouvelles/test/"}
];
window.VISAGES.portraits = [
  {id:"joey", voix:"josef", nom:"Joey", village:"Saint-Eustache", citation:"Du 911 au silence intérieur."}
];
"""


def _construire_dossier_visages(dossier):
    racine = Path(dossier)
    vis = racine / "visages"
    vis.mkdir(parents=True, exist_ok=True)
    (racine / "visages.js").write_text(VISAGES_JS_ECHANTILLON, encoding="utf-8")
    mp4 = octets_mp4()
    jpg = _jpeg_bytes()
    for vid_id in ("yonathan-11", "yonathan", "pierre-8", "caroline-9", "caroline-10", "grac-7", "josef"):
        (vis / f"{vid_id}.mp4").write_bytes(mp4)
        (vis / f"{vid_id}.jpg").write_bytes(jpg)
    return racine


class GardeFouIsolationProductionTest(TestCase):
    def test_refus_absolu_si_base_ou_chemin_ressemble_a_la_production(self):
        with self.settings(
            DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": "almanak_production"}},
            MEDIA_ROOT=MEDIA_TMP_C1,
            MICRO_OUVERT_ROOT=MICRO_TMP_C1,
            MICRO_OUVERT_UI_SIMPLIFIEE=True,
        ):
            with self.assertRaises(ErreurSecuriteImportC1):
                verifier_isolation_staging()

        with self.settings(
            MEDIA_ROOT=MEDIA_TMP_C1,
            MICRO_OUVERT_ROOT=MEDIA_TMP_C1,
            MICRO_OUVERT_UI_SIMPLIFIEE=True,
        ):
            with self.assertRaises(ErreurSecuriteImportC1):
                verifier_isolation_staging()

        with self.settings(
            MEDIA_ROOT=MEDIA_TMP_C1,
            MICRO_OUVERT_ROOT=MICRO_TMP_C1,
            MICRO_OUVERT_UI_SIMPLIFIEE=False,
        ):
            with self.assertRaises(ErreurSecuriteImportC1):
                verifier_isolation_staging()


@override_settings(
    MEDIA_ROOT=MEDIA_TMP_C1,
    MICRO_OUVERT_ROOT=MICRO_TMP_C1,
    MICRO_OUVERT_ACCEL_PREFIX="",
    MICRO_OUVERT_UI_SIMPLIFIEE=True,
)
class ImportHistoriqueC1EtActivationTest(TestCase):
    def setUp(self):
        # Simule le compte synthétique @pierre déjà présent sur le staging :
        # l'import ne doit JAMAIS fusionner Pierre de Saint-Adrien avec ce compte !
        self.pierre_test_existant = User.objects.create_user(
            username="pierre",
            password="mot-de-passe-existant-123",
            first_name="PierreTest",
            email="pierre.test@exemple.org",
        )
        UserProfile.objects.update_or_create(
            user=self.pierre_test_existant,
            defaults={"nom_artiste": "PierreTest", "village": "Joliette", "onboarding_etape": 1},
        )
        self.lecteur = User.objects.create_user(
            username="lecteur_beta",
            password="mot-de-passe-lecteur-123",
            first_name="Lecteur",
            email="lecteur@exemple.org",
        )
        UserProfile.objects.update_or_create(
            user=self.lecteur,
            defaults={"nom_artiste": "Lecteur", "village": "Rawdon", "onboarding_etape": 1},
        )

    def test_simulation_puis_import_idempotent_confidentialite_c1_et_activation_complete(self):
        with tempfile.TemporaryDirectory() as tmp_src, tempfile.TemporaryDirectory() as tmp_liens:
            racine_src = _construire_dossier_visages(tmp_src)
            fichier_liens = Path(tmp_liens) / "liens_c1.json"

            # 1. Simulation à blanc (`--simuler`) : 0 écriture DB, 0 fichier créé
            out_sim = io.StringIO()
            call_command(
                "importer_historique_c1",
                simuler=True,
                dossier_local=str(racine_src),
                stdout=out_sim,
            )
            sim = json.loads(out_sim.getvalue())
            self.assertEqual(sim["mode"], "simulation")
            self.assertEqual(sim["resume"]["videos_detectees"], 7)
            self.assertEqual(sim["resume"]["profils_prepares"], 6)
            self.assertEqual(User.objects.count(), 2)
            self.assertEqual(ReponseQDJ.objects.count(), 0)
            self.assertEqual(JetonActivationProfil.objects.count(), 0)

            # Vérifie que les homonymes (Caroline), l'alias (Josef/Joey) et la collision (@pierre) sont signalés
            motifs = {c["motif"] for c in sim["correspondances_a_valider"]}
            self.assertIn(JetonActivationProfil.STATUT_HOMONYME, motifs)
            self.assertIn(JetonActivationProfil.STATUT_ALIAS, motifs)
            self.assertIn(JetonActivationProfil.STATUT_COLLISION, motifs)
            # Et que YouTube + archives + auteurs écrits sont exclus
            self.assertEqual(sim["resume"]["contenus_exclus"], 3)

            # 2. Exécution réelle (`--executer`)
            out_exec = io.StringIO()
            call_command(
                "importer_historique_c1",
                executer=True,
                dossier_local=str(racine_src),
                sortie_liens=str(fichier_liens),
                stdout=out_exec,
            )
            res = json.loads(out_exec.getvalue())
            self.assertEqual(res["compteurs"]["profils_crees"], 6)
            self.assertEqual(res["compteurs"]["videos_importees"], 7)
            # Aucun jeton secret ne fuite sur stdout
            self.assertNotIn("/activer-profil/", out_exec.getvalue())
            liens_data = json.loads(fichier_liens.read_text(encoding="utf-8"))
            liens_par_user = {x["username"]: x["chemin_activation"] for x in liens_data["liens"]}
            self.assertEqual(len(liens_par_user), 6)

            # 3. Vérification stricte de la règle C1 après importation
            self.assertEqual(ConsentementPublication.objects.count(), 0)
            reponses_importees = list(ReponseQDJ.objects.all())
            self.assertEqual(len(reponses_importees), 7)
            for rep in reponses_importees:
                self.assertFalse(rep.consent_profil)
                self.assertFalse(rep.consent_accueil)
                self.assertTrue(bool(rep.video.name))
                self.assertTrue(bool(rep.thumbnail.name))
                self.assertTrue((MICRO_TMP_C1 / rep.video.name).is_file())
                self.assertFalse((MEDIA_TMP_C1 / rep.video.name).exists())
                self.assertTrue(rep.source_id.startswith("neovillage-visages:"))
                self.assertTrue(bool(rep.duree_texte))
                self.assertTrue(bool(rep.signature_source))
                self.assertTrue(bool(rep.corps))
                self.assertTrue(bool(rep.citation))
                # Anonyme -> 404 sur vidéo et vignette
                self.assertEqual(self.client.get(rep.video.url).status_code, 404)
                self.assertEqual(self.client.get(rep.thumbnail.url).status_code, 404)

            # Un autre membre connecté ne voit AUCUNE des vidéos importées ni les profils en attente
            self.client.force_login(self.lecteur)
            for rep in reponses_importees:
                self.assertEqual(self.client.get(rep.video.url).status_code, 404)
                self.assertEqual(self.client.get(rep.thumbnail.url).status_code, 404)
            r_questions = self.client.get("/questions/")
            self.assertNotContains(r_questions, "Louise Miller")
            self.assertNotContains(r_questions, "incognito")
            self.assertEqual(len(self.client.get("/api/micro-ouvert/accueil/").json()["reponses"]), 0)
            self.assertEqual(len(self.client.get("/api/micro-ouvert/cartes/").json()["cartes"]), 0)

            # Tous les profils préparés n'ont ni mot de passe utilisable ni courriel inventé, et /p/<u/> = 404
            for uname in liens_par_user:
                u_att = User.objects.get(username=uname)
                self.assertFalse(u_att.has_usable_password())
                self.assertEqual(u_att.email, "")
                self.assertEqual(self.client.get(f"/p/{uname}/").status_code, 404)

            # Le compte préexistant @pierre est resté 100 % intact (0 vidéo attachée par erreur)
            self.assertEqual(ReponseQDJ.objects.filter(user=self.pierre_test_existant).count(), 0)
            self.assertIn("pierre-saint-adrien", liens_par_user)
            self.assertIn("caroline-neuville", liens_par_user)
            self.assertIn("caroline-roberval", liens_par_user)

            # Yonathan a bien ses 2 vidéos (`medaille` + `ici`) sous un seul profil en attente
            u_yonathan = User.objects.get(username="yonathan")
            self.assertEqual(ReponseQDJ.objects.filter(user=u_yonathan).count(), 2)

            # 4. Idempotence stricte d'une seconde exécution
            out_exec2 = io.StringIO()
            call_command(
                "importer_historique_c1",
                executer=True,
                dossier_local=str(racine_src),
                stdout=out_exec2,
            )
            res2 = json.loads(out_exec2.getvalue())
            self.assertEqual(res2["compteurs"]["profils_crees"], 0)
            self.assertEqual(res2["compteurs"]["videos_importees"], 0)
            self.assertEqual(ReponseQDJ.objects.count(), 7)

            # 5. Cas A : Activation SANS cocher le consentement -> vidéos restent strictement privées !
            self.client.logout()
            lien_grac = liens_par_user["grac"]
            r_get_grac = self.client.get(lien_grac)
            self.assertEqual(r_get_grac.status_code, 200)
            html_grac = r_get_grac.content.decode("utf-8")
            for nom_case in ("consentement_publication", "publier_videos_importees"):
                m_case = re.search(rf'<input[^>]*name="{nom_case}"[^>]*>', html_grac)
                self.assertIsNotNone(m_case)
                self.assertNotIn("checked", m_case.group(0))

            # Tenter de cocher `publier_videos_importees` SANS `consentement_publication` est refusé
            r_err = self.client.post(lien_grac, {
                "prenom": "Grac",
                "village": "Saint-Gabriel-de-Brandon",
                "password": "mot-de-passe-grac-solide",
                "password_confirm": "mot-de-passe-grac-solide",
                "publier_videos_importees": "1",
            })
            self.assertEqual(r_err.status_code, 200)
            self.assertContains(r_err, CONSENTEMENT_PUBLICATION_VERSION)
            rep_grac = ReponseQDJ.objects.get(user__username="grac")
            self.assertFalse(rep_grac.consent_profil)

            # Activation valide sans consentement : compte activé, vidéo toujours privée (404 aux tiers)
            r_act_privee = self.client.post(lien_grac, {
                "prenom": "Grac",
                "village": "Saint-Gabriel-de-Brandon",
                "password": "mot-de-passe-grac-solide",
                "password_confirm": "mot-de-passe-grac-solide",
            })
            self.assertRedirects(r_act_privee, "/profil/", fetch_redirect_response=False)
            u_grac = User.objects.get(username="grac")
            self.assertTrue(u_grac.has_usable_password())
            self.assertFalse(a_consentement_publication(u_grac))
            rep_grac.refresh_from_db()
            self.assertFalse(rep_grac.consent_profil)

            # Grac connectée peut voir sa propre vidéo (200) et modifier sa fiche même sans courriel
            r_own = self.client.get(rep_grac.video.url)
            self.assertEqual(r_own.status_code, 200)
            r_own.close()
            r_fiche = self.client.post("/profil/", {
                "action": "fiche_personnelle",
                "prenom": "Grac",
                "village": "Saint-Gabriel-de-Brandon",
                "courriel": "",
                "qui_suis_je": "Heureuse de vivre entre lac et montagnes.",
            })
            self.assertRedirects(r_fiche, "/profil/", fetch_redirect_response=False)
            u_grac.profile.refresh_from_db()
            self.assertEqual(u_grac.profile.bio_courte, "Heureuse de vivre entre lac et montagnes.")

            # Et l'endpoint JSON `/api/micro-ouvert/consent/` bloque toute publication sans `neovillage-pub-v1`
            r_api_bloque = self.client.post(
                "/api/micro-ouvert/consent/ici/",
                data=json.dumps({"consent_profil": True}),
                content_type="application/json",
            )
            self.assertEqual(r_api_bloque.status_code, 403)
            rep_grac.refresh_from_db()
            self.assertFalse(rep_grac.consent_profil)

            # Déconnecté : la vidéo de Grac reste 404 et son jeton d'activation à usage unique renvoie 410
            self.client.logout()
            self.assertEqual(self.client.get(rep_grac.video.url).status_code, 404)
            self.assertEqual(self.client.get(lien_grac).status_code, 410)

            # 6. Cas B : Activation AVEC consentement explicite `neovillage-pub-v1` + publication choisie
            lien_yonathan = liens_par_user["yonathan"]
            r_act_pub = self.client.post(lien_yonathan, {
                "prenom": "Yonathan",
                "village": "Sainte-Émélie-de-l'Énergie",
                "courriel": "yonathan.c1@exemple.org",
                "qui_suis_je": "Citoyen engagé au village.",
                "password": "mot-de-passe-yonathan-123",
                "password_confirm": "mot-de-passe-yonathan-123",
                "consentement_publication": "1",
                "publier_videos_importees": "1",
            })
            self.assertRedirects(r_act_pub, "/profil/", fetch_redirect_response=False)
            u_yonathan.refresh_from_db()
            self.assertTrue(a_consentement_publication(u_yonathan))
            preuve = ConsentementPublication.objects.get(user=u_yonathan)
            self.assertEqual(preuve.version, CONSENTEMENT_PUBLICATION_VERSION)
            self.assertEqual(preuve.source, ConsentementPublication.SOURCE_ACTIVATION)
            self.assertTrue(preuve.accorde)

            # Preuve consultable sur /mes-droits/
            self.assertContains(self.client.get("/mes-droits/"), CONSENTEMENT_PUBLICATION_VERSION)

            # Ses 2 vidéos sont désormais publiques, lisibles en HTTP Range 206 et visibles dans Micro Ouvert
            self.client.logout()
            reps_y = list(ReponseQDJ.objects.filter(user=u_yonathan))
            self.assertEqual(len(reps_y), 2)
            for ry in reps_y:
                self.assertTrue(ry.consent_profil)
                self.assertFalse(ry.consent_accueil)
                r_thumb = self.client.get(ry.thumbnail.url)
                self.assertEqual(r_thumb.status_code, 200)
                r_thumb.close()
                r_range = self.client.get(ry.video.url, HTTP_RANGE="bytes=0-255")
                self.assertEqual(r_range.status_code, 206)
                r_range.close()

            self.assertContains(self.client.get("/questions/"), "Je remets une médaille à Louise Miller")
            self.assertContains(self.client.get("/p/yonathan/"), "Yonathan")
            # Réutilisation du lien consommé -> 410
            self.assertEqual(self.client.get(lien_yonathan).status_code, 410)

            # 7. Lien expiré -> 410 Gone
            u_exp = User.objects.get(username="caroline-neuville")
            j_exp = u_exp.jeton_activation
            j_exp.expire_le = timezone.now() - timedelta(minutes=5)
            j_exp.save(update_fields=["expire_le"])
            self.assertEqual(self.client.get(liens_par_user["caroline-neuville"]).status_code, 410)

    def test_parseur_visages_js_complet_sans_eval(self):
        donnees = extraire_donnees_visages_js(VISAGES_JS_ECHANTILLON)
        self.assertEqual(len(donnees["questions"]), 2)
        self.assertEqual(len(donnees["reponses"]), 9)
        self.assertEqual(len(donnees["auteurs"]), 1)
        self.assertEqual(len(donnees["portraits"]), 1)
        self.assertEqual(donnees["portraits"][0]["voix"], "josef")

    def test_jeton_stocke_uniquement_sous_forme_hachee(self):
        u = User.objects.create_user(username="attente_hash", email="")
        u.set_unusable_password()
        u.save()
        j_obj, brut, cree = emettre_jeton_activation(u, source_participant_cle="test:hash")
        self.assertTrue(cree)
        self.assertNotEqual(j_obj.jeton_hash, brut)
        self.assertEqual(j_obj.jeton_hash, hacher_jeton_activation(brut))
