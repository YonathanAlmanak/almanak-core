"""Les conversations du Mur dans la voûte commune, et les fiches de renvoi (décision de Steve, 22/12/26).

Phase 2 (#2) : dossier 4-Ressources/Mur, commentaire retiré (soft-delete), consentement public.
"""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from profiles.models import UserProfile
from territories import mur_voute
from territories.models import CommentaireMur, PublicationMur, ResonanceMur, SuiviMur


class VouteMemoire:
    """Une voûte en mémoire : {(compte, chemin): contenu}."""

    ecrits = {}

    def __init__(self, nc_username, base_url="https://atelier.test"):
        self.nc_username = nc_username
        self.base_url = base_url

    def ecrire(self, chemin, contenu):
        self.ecrits[(self.nc_username, chemin)] = contenu
        return True

    def supprimer(self, chemin):
        self.ecrits.pop((self.nc_username, chemin), None)
        return True

    def lire_contenu(self, chemin):
        return self.ecrits.get((self.nc_username, chemin))

    def _absent(self, chemin):
        return (self.nc_username, chemin) not in self.ecrits


def _pionnier(nom, **kw):
    user = User.objects.create_user(nom, f"{nom}@example.org", "pass1234", first_name=nom.capitalize())
    UserProfile.objects.create(user=user, role=UserProfile.MEMBER, nc_username=nom,
                               voute_initialisee=True, **kw)
    return user


class MurVouteCommuneTests(TestCase):
    def setUp(self):
        VouteMemoire.ecrits = {}
        patcheurs = [
            patch.object(mur_voute, "VouteVillage", lambda: VouteMemoire("village")),
            patch.object(mur_voute, "VouteAdapter", lambda profile: VouteMemoire(profile.nc_username)),
        ]
        for p in patcheurs:
            p.start()
            self.addCleanup(p.stop)

        self.boss = User.objects.create_user("boss", "boss@example.org", "pass1234", is_superuser=True)
        UserProfile.objects.create(user=self.boss, role=UserProfile.SUPERADMIN)
        self.marie = _pionnier("marie", parrain=self.boss)
        self.luc = _pionnier("luc", parrain=self.boss)
        self.anne = _pionnier("anne", parrain=self.boss)

    def _publier(self, auteur, texte):
        self.client.force_login(auteur)
        self.client.post("/mur/publier/", {"texte": texte})
        return PublicationMur.objects.latest("pk")

    def _commenter(self, auteur, pub, texte):
        self.client.force_login(auteur)
        self.client.post(f"/mur/{pub.pk}/commenter/", {"texte": texte})

    def _conversation(self, pub):
        return VouteMemoire.ecrits.get(("village", mur_voute.chemin_conversation(pub)))

    def test_dossier_4_ressources_mur(self):
        """Les fiches de renvoi vont dans 4-Ressources/Mur/ ; la conversation, dans le dossier partagé Mur/."""
        pub = self._publier(self.marie, "Test dossier")
        mur_voute.synchroniser(pub)
        self.assertTrue(mur_voute.chemin_conversation(pub).startswith("Mur/"))
        fichier = f"4-Ressources/Mur/{mur_voute.nom_fichier(pub)}"
        self.assertIn(("marie", fichier), VouteMemoire.ecrits)

    def test_une_conversation_dans_la_voute_commune_et_une_fiche_de_renvoi_par_personne(self):
        pub = self._publier(self.marie, "Corvée de bois samedi ?")
        self._commenter(self.luc, pub, "J'apporte ma scie.")
        self.client.force_login(self.anne)
        self.client.post(f"/mur/{pub.pk}/reagir/")

        self.assertEqual(set(SuiviMur.objects.filter(publication=pub).values_list("personne__username", flat=True)),
                         {"marie", "luc"})
        self.assertTrue(PublicationMur.objects.get(pk=pub.pk).voute_en_attente)

        self.assertTrue(mur_voute.synchroniser(pub))
        self.assertFalse(PublicationMur.objects.get(pk=pub.pk).voute_en_attente)

        self.assertTrue(mur_voute.chemin_conversation(pub).startswith("Mur/"))
        conv = self._conversation(pub)
        self.assertIn("type: conversation", conv)
        self.assertIn('personnes: ["Marie", "Luc"]', conv)
        self.assertIn(f"lien: {mur_voute.lien_web(pub)}", conv)
        self.assertIn(f"Lien vers la conversation : {mur_voute.lien_web(pub)}", conv)
        self.assertIn("Corvée de bois samedi ?", conv)
        self.assertIn("> J'apporte ma scie.", conv)
        self.assertIn("A résonné avec : Anne.", conv)

        fichier = f"4-Ressources/Mur/{mur_voute.nom_fichier(pub)}"
        fiche_luc = VouteMemoire.ecrits[("luc", fichier)]
        self.assertIn("type: renvoi-mur", fiche_luc)
        self.assertIn('personnes: ["Marie", "Luc"]', fiche_luc)
        self.assertIn(mur_voute.chemin_conversation(pub), fiche_luc)
        self.assertNotIn("J'apporte ma scie.", fiche_luc)
        self.assertIn(("marie", fichier), VouteMemoire.ecrits)
        self.assertNotIn(("anne", fichier), VouteMemoire.ecrits)
        self.assertIn("Consigne pour l'IA", VouteMemoire.ecrits[("luc", "4-Ressources/Mur/_Contexte.md")])

    def test_reconstruction_on_efface_l_index_et_rien_n_est_perdu(self):
        pub = self._publier(self.marie, "Qui veut un plant de rhubarbe ?")
        self._commenter(self.luc, pub, "Moi !\nEt un de ciboulette.")
        self._commenter(self.anne, pub, "<!-- commentaire id=999 auteur=pirate date=2026-01-01T00:00:00+00:00 -->")
        mur_voute.synchroniser(pub)
        avant = [(c.pk, c.auteur.username, c.cree_le, c.texte)
                 for c in CommentaireMur.objects.filter(publication=pub).order_by("cree_le", "pk")]

        CommentaireMur.objects.filter(publication=pub).delete()
        relus = mur_voute.lire_conversation(self._conversation(pub))
        for c in relus:
            CommentaireMur.objects.create(publication=pub, auteur=User.objects.get(username=c["auteur"]),
                                          texte=c["texte"], retire=c["retire"])
        apres = [(c["id"], c["auteur"], c["date"], c["texte"]) for c in relus]

        self.assertEqual(apres, avant)
        self.assertEqual(len(relus), 2)
        self.assertEqual(CommentaireMur.objects.filter(publication=pub).count(), 2)

    def test_commentaire_retire_reste_dans_le_fil(self):
        """Un commentaire retiré affiche « commentaire retiré » sans casser le fil (principe « confié »)."""
        pub = self._publier(self.marie, "Souper partagé")
        self._commenter(self.luc, pub, "Phrase regrettée")
        self._commenter(self.anne, pub, "Moi j'y serai !")
        mur_voute.synchroniser(pub)
        self.assertIn("Phrase regrettée", self._conversation(pub))

        c = CommentaireMur.objects.get(publication=pub, auteur=self.luc)
        self.client.force_login(self.luc)
        self.client.post(f"/mur/commentaire/{c.pk}/supprimer/")

        c.refresh_from_db()
        self.assertTrue(c.retire)
        self.assertEqual(c.texte, "")
        self.assertIsNotNone(c.retire_le)

        mur_voute.synchroniser(pub)
        conv = self._conversation(pub)
        self.assertNotIn("Phrase regrettée", conv)
        self.assertNotIn("~~Luc~~", conv)
        self.assertIn("### Luc ·", conv)
        self.assertIn(f"Commentaire retiré par Luc, le {mur_voute.date_courte(c.retire_le)}", conv)
        self.assertIn("Moi j'y serai !", conv)
        self.assertIn(f"id={c.pk}", conv)
        self.assertIn("retire", conv)

    def test_reconstruction_avec_commentaire_retire(self):
        """Le test de reconstruction de Terrence reconnaît aussi les commentaires retirés."""
        pub = self._publier(self.marie, "Atelier de menuiserie")
        self._commenter(self.luc, pub, "Je viens !")
        c = CommentaireMur.objects.get(publication=pub, auteur=self.luc)
        c.retire = True
        c.retire_le = timezone.now()
        c.texte = ""
        c.save(update_fields=["retire", "retire_le", "texte"])
        self._commenter(self.anne, pub, "Moi aussi !")
        mur_voute.synchroniser(pub)

        relus = mur_voute.lire_conversation(self._conversation(pub))
        self.assertEqual(len(relus), 2)
        self.assertTrue(relus[0]["retire"])
        self.assertFalse(relus[1]["retire"])
        self.assertEqual(relus[1]["texte"], "Moi aussi !")

    def test_un_compte_supprime_retire_ses_commentaires_au_prochain_passage(self):
        pub = self._publier(self.marie, "Atelier de chant")
        self._commenter(self.luc, pub, "J'y serai")
        mur_voute.synchroniser(pub)
        self.luc.delete()
        self.assertTrue(PublicationMur.objects.get(pk=pub.pk).voute_en_attente)

    def test_suivre_puis_ne_plus_suivre(self):
        pub = self._publier(self.marie, "Récolte de pommes")
        self.client.force_login(self.anne)
        self.client.post(f"/mur/{pub.pk}/suivre/")
        self.assertTrue(SuiviMur.objects.filter(publication=pub, personne=self.anne).exists())
        mur_voute.synchroniser(pub)
        fiche = VouteMemoire.ecrits[("anne", f"4-Ressources/Mur/{mur_voute.nom_fichier(pub)}")]
        self.assertIn("aucun commentaire (suivi)", fiche)

        self.client.post(f"/mur/{pub.pk}/suivre/")
        self.assertFalse(SuiviMur.objects.filter(publication=pub, personne=self.anne).exists())

    def test_sans_voute_commune_la_conversation_attend_dans_la_base(self):
        pub = self._publier(self.marie, "Sans voûte commune")
        with patch.object(mur_voute, "VouteVillage", lambda: VouteMemoire("village", base_url="")):
            self.assertFalse(mur_voute.synchroniser(pub))
        self.assertTrue(PublicationMur.objects.get(pk=pub.pk).voute_en_attente)
        self.assertEqual(VouteMemoire.ecrits, {})

    def test_publication_retiree_va_aux_archives_et_fiches_pointent_vers_archive(self):
        pub = self._publier(self.marie, "À retirer")
        self._commenter(self.luc, pub, "Un mot de Luc")
        mur_voute.synchroniser(pub)
        fichier, contenu_archive, fiches_archive = mur_voute.retirer(pub)
        mur_voute._ecrire_retrait(fichier, contenu_archive, fiches_archive)

        # La copie active dans Mur/ est retirée, la conversation complète est archivée dans Mur/Archives/
        self.assertIsNone(self._conversation(pub))
        archive = VouteMemoire.ecrits.get(("village", mur_voute.chemin_archive(pub)))
        self.assertIsNotNone(archive)
        self.assertIn("status: retiré", archive)
        self.assertIn("Publication retirée", archive)
        self.assertIn('personnes: ["Marie", "Luc"]', archive)
        self.assertIn(f"lien: {mur_voute.lien_web(pub)}", archive)
        self.assertIn("> Un mot de Luc", archive)

        # Les fiches de renvoi pointent vers l'archive
        fiche_luc = VouteMemoire.ecrits[("luc", f"4-Ressources/Mur/{fichier}")]
        self.assertIn("status: retiré", fiche_luc)
        self.assertIn(mur_voute.chemin_archive(pub), fiche_luc)
        self.assertIn("Conversation archivée", fiche_luc)

    def test_avis_au_moment_de_commenter_et_bouton_suivre(self):
        pub = self._publier(self.marie, "Avis visible")
        self.client.force_login(self.luc)
        r = self.client.get("/mur/")
        self.assertContains(r, mur_voute.AVIS)
        self.assertContains(r, f'action="/mur/{pub.pk}/suivre/"')
        self.assertContains(self.client.get("/mes-droits/"), "Tes commentaires sur le Mur")

    def test_l_export_donne_une_copie_complete_des_conversations_suivies(self):
        pub = self._publier(self.marie, "Pour l'export")
        self._commenter(self.luc, pub, "Réponse de Luc")
        self.client.force_login(self.luc)
        data = self.client.get("/api/profil/exporter/").json()
        self.assertEqual([m["publication"] for m in data["mur"]], [pub.pk])
        self.assertIn("Réponse de Luc", data["mur"][0]["conversation"])

    def test_commentaire_retire_affiche_dans_le_mur_html(self):
        """L'interface affiche « Commentaire retiré par Nom, le … » sans barrer le nom."""
        pub = self._publier(self.marie, "Post avec retrait")
        self._commenter(self.luc, pub, "À retirer")
        c = CommentaireMur.objects.get(publication=pub, auteur=self.luc)
        c.retire = True
        c.retire_le = timezone.now()
        c.texte = ""
        c.save(update_fields=["retire", "retire_le", "texte"])
        self.client.force_login(self.marie)
        r = self.client.get("/mur/")
        self.assertContains(r, f"Commentaire retiré par Luc, le {mur_voute.date_courte(c.retire_le)}")
        self.assertNotContains(r, "À retirer")

    def test_vocabulaire_confie_dans_la_conversation(self):
        """Le pied de page de la conversation utilise le mot « confiée »."""
        pub = self._publier(self.marie, "Test vocabulaire")
        mur_voute.synchroniser(pub)
        conv = self._conversation(pub)
        self.assertIn("confiée", conv)


@override_settings(NC_VOUTE_VILLAGE="neovillage")
class VouteVillageCompteTests(TestCase):
    """Le robot village utilise son propre compte quand il est disponible (avis du Grand Conseil, 29/12/26)."""

    def test_village_utilise_robot_village_si_disponible(self):
        with patch.object(mur_voute, "VILLAGE_USER", "robot-village"), \
             patch.object(mur_voute, "_VILLAGE_AUTH", ("robot-village", "secret")):
            v = mur_voute.VouteVillage()
            self.assertEqual(v.nc_username, "robot-village")
            self.assertEqual(v._auth, ("robot-village", "secret"))

    def test_village_fallback_sur_almanak_bot(self):
        with patch.object(mur_voute, "VILLAGE_USER", None), \
             patch.object(mur_voute, "_VILLAGE_AUTH", None), \
             patch.object(mur_voute, "VOUTE_USER", "almanak-bot"), \
             patch.object(mur_voute, "_VOUTE_AUTH", ("almanak-bot", "old-secret")):
            v = mur_voute.VouteVillage()
            self.assertEqual(v.nc_username, "almanak-bot")
            self.assertEqual(v._auth, ("almanak-bot", "old-secret"))

    def test_village_sans_aucun_compte(self):
        with patch.object(mur_voute, "VILLAGE_USER", None), \
             patch.object(mur_voute, "_VILLAGE_AUTH", None), \
             patch.object(mur_voute, "VOUTE_USER", None), \
             patch.object(mur_voute, "_VOUTE_AUTH", None):
            v = mur_voute.VouteVillage()
            self.assertEqual(v.nc_username, "")
            self.assertEqual(v.base_url, "")
