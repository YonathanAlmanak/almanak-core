"""
Les conversations du Mur dans les voûtes (décision de Steve, 22/12/26, accord de Yonathan).

Une seule version de chaque conversation, dans la voûte commune du village, dossier
`4-Ressources/Mur` (décision « où ranger les communications », 22/12/26). Le compte du village
le partage : almanak-bot et les pionniers le voient sous le nom `Mur` à leur racine.
    Mur/2026-12-22 — Titre (123).md
Chaque personne qui suit la publication reçoit dans sa voûte une fiche de renvoi au même nom,
dans 4-Ressources/Mur/ : titre, auteur, extrait, date de sa dernière participation et chemin
de la discussion. Pas de copie : un retrait s'applique partout au prochain passage.

Les commentaires sont « confiés » au groupe (le groupe en a la garde et l'usage ; l'auteur reste
propriétaire de ses mots et de ses enregistrements). Un commentaire retiré reste dans le fil
comme « commentaire retiré » — le texte disparaît, la place reste (Loi 25, droit de retrait).

L'ordre d'écriture : la base d'abord (l'affichage reste rapide), la voûte juste après, hors de
la requête. Un refus de Nextcloud laisse `voute_en_attente` à vrai, et `reparer_voutes`
réessaie à chaque déploiement. `lire_conversation()` relit une conversation écrite : c'est la
base du test de reconstruction (on efface l'index, on le refait à partir des voûtes).
"""
import json
import logging
import re
import threading
from datetime import datetime

from django.conf import settings
from django.db import connection, transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone

from config.nextcloud import (NC_MEMBRES_URL, VOUTE_USER, VILLAGE_USER,
                              VouteAdapter, _VOUTE_AUTH, _VILLAGE_AUTH)
from profiles.models import UserProfile
from profiles.voute_depots import assurer_voute, nom_sur
from territories.permissions_voute import DOSSIERS_COMMUNAUTAIRES, GardeVoute, ROBOT_VILLAGE

from .models import CommentaireMur, PublicationMur, SuiviMur

logger = logging.getLogger(__name__)

DOSSIER = "4-Ressources/Mur"
AVIS = "Ton commentaire sera lu par les personnes qui suivent cette publication, et par leur IA."
_MARQUE = re.compile(r"^<!-- commentaire id=(\d+) auteur=(\S+) date=(\S+)(?: retire)? -->$")
_MOIS_FR = (
    "", "janv.", "févr.", "mars", "avr.", "mai", "juin",
    "juill.", "août", "sept.", "oct.", "nov.", "déc.",
)


def date_courte(dt) -> str:
    """Date courte en français (ex. « 23 déc. »)."""
    d = timezone.localtime(dt) if dt else timezone.localtime()
    return f"{d.day} {_MOIS_FR[d.month]}"


def mention_commentaire_retire(nom: str, dt) -> str:
    """Mention affichée pour un commentaire retiré (voûte et écran, jamais barré)."""
    return f"Commentaire retiré par {nom}, le {date_courte(dt)}"


class VouteVillage(GardeVoute, VouteAdapter):
    """La voûte commune : le dossier que le compte du village partage.

    Depuis l'avis du Grand Conseil (29/12/26), un compte séparé « robot-village »
    remplace almanak-bot pour les opérations du Mur. almanak-bot reste en fallback
    tant que le compte du village n'est pas provisionné.

    Le garde-fou structurel (GardeVoute) bloque toute écriture ou suppression
    hors des dossiers communautaires (Mur/).
    """

    _robot = ROBOT_VILLAGE
    _dossiers_permis = DOSSIERS_COMMUNAUTAIRES

    def __init__(self):
        if VILLAGE_USER and _VILLAGE_AUTH:
            self.nc_username = VILLAGE_USER
            self._auth = _VILLAGE_AUTH
        else:
            self.nc_username = VOUTE_USER or ""
            self._auth = _VOUTE_AUTH
        self.est_externe = False
        self.base_url = NC_MEMBRES_URL if (self.nc_username and settings.NC_VOUTE_VILLAGE) else ""

    def ecrire(self, chemin_relatif, contenu):
        self._verifier_chemin(chemin_relatif)
        return super().ecrire(chemin_relatif, contenu)

    def supprimer(self, chemin_relatif):
        self._verifier_chemin(chemin_relatif)
        return super().supprimer(chemin_relatif)


def dossier_village():
    return settings.NC_VOUTE_VILLAGE_DOSSIER.strip("/")


def _nom(user):
    prof = getattr(user, "profile", None)
    if prof and prof.nom_artiste:
        return prof.nom_artiste.strip()
    return (user.first_name or "").strip() or user.username


def _q(valeur):
    return json.dumps(valeur, ensure_ascii=False)  # guillemets sûrs en YAML


def _cite(texte):
    """Le texte en citation : aucune ligne ne peut imiter une marque de commentaire."""
    return "\n".join(f"> {ligne}".rstrip() for ligne in (texte or "").strip().splitlines()) or ">"


def nom_fichier(pub):
    jour = timezone.localtime(pub.cree_le).date().isoformat()
    return f"{jour} — {nom_sur(pub.titre_affiche(), 60)} ({pub.pk}).md"


def chemin_conversation(pub):
    return f"{dossier_village()}/{nom_fichier(pub)}"


def chemin_archive(pub):
    """Emplacement d'une conversation retirée, archivée dans la voûte commune."""
    return f"{dossier_village()}/Archives/{nom_fichier(pub)}"


def lien_web(pub):
    return f"{settings.ALMANAK_URL}/mur/#pub-{pub.pk}"


def _personnes(pub, commentaires=None) -> list[str]:
    """Liste ordonnée sans doublon des participants (auteur + commentateurs)."""
    noms = [_nom(pub.auteur)]
    if commentaires is None:
        commentaires = pub.commentaires.select_related("auteur", "auteur__profile").order_by("cree_le", "pk")
    for c in commentaires:
        n = _nom(c.auteur)
        if n not in noms:
            noms.append(n)
    return noms


def extrait(pub, limite=280):
    texte = " ".join((pub.texte or pub.titre_lien or "").split())
    return texte[:limite] + ("…" if len(texte) > limite else "")


def conversation(pub, *, archive: bool = False):
    """La conversation complète en Markdown : elle se comprend seule, pour une personne ou son IA.

    Si `archive=True` (publication retirée), la conversation complète reste conservée aux archives
    de la voûte commune avec le statut `retiré` et un bandeau explicite.
    """
    jour = timezone.localtime(pub.cree_le).date().isoformat()
    jour_retrait = timezone.localdate().isoformat()
    commentaires = list(pub.commentaires.select_related("auteur", "auteur__profile").order_by("cree_le", "pk"))
    resonances = list(pub.resonances.select_related("auteur", "auteur__profile").order_by("cree_le", "pk"))
    personnes = _personnes(pub, commentaires)
    tags = "[almanak, mur, conversation, retiré]" if archive else "[almanak, mur, conversation]"
    lignes = [
        "---",
        "type: conversation",
        f"titre: {_q(pub.titre_affiche())}",
        f"publication: {pub.pk}",
        f"auteur: {_q(_nom(pub.auteur))}",
        f"personnes: [{', '.join(_q(p) for p in personnes)}]",
        f"genre: {pub.type}",
        "partage: pionniers",
        f"tags: {tags}",
        f"created: {jour}",
        f"status: {'retiré' if archive else 'actif'}",
    ]
    if archive:
        lignes.append(f"retire_le: {jour_retrait}")
    lignes += [
        f"lien: {lien_web(pub)}",
        "---", "",
        f"# {pub.titre_affiche()}", "",
        f"Publiée par {_nom(pub.auteur)} le {jour}. Lien vers la conversation : {lien_web(pub)}", "",
    ]
    if archive:
        lignes += [
            f"> **Publication retirée le {jour_retrait}** — cette conversation a été déplacée aux archives "
            "de la voûte commune et n'est plus diffusée sur le Mur. Chacun peut demander le retrait de son commentaire.",
            "",
        ]
    if pub.texte:
        lignes += [pub.texte.strip(), ""]
    if pub.lien:
        lignes += [f"Lien partagé : [{pub.titre_lien or pub.lien}]({pub.lien})", ""]
    lignes += ["## Commentaires", ""]
    if not commentaires:
        lignes += ["_Aucun commentaire pour l'instant._", ""]
    for c in commentaires:
        moment = timezone.localtime(c.cree_le)
        if c.retire:
            mention = mention_commentaire_retire(_nom(c.auteur), c.retire_le or c.cree_le)
            lignes += [
                f"### {_nom(c.auteur)} · {moment:%Y-%m-%d %H:%M}",
                f"<!-- commentaire id={c.pk} auteur={c.auteur.username} date={c.cree_le.isoformat()} retire -->",
                f"> _{mention}._", "",
            ]
        else:
            lignes += [
                f"### {_nom(c.auteur)} · {moment:%Y-%m-%d %H:%M}",
                f"<!-- commentaire id={c.pk} auteur={c.auteur.username} date={c.cree_le.isoformat()} -->",
                _cite(c.texte), "",
            ]
    lignes += ["## Résonances", ""]
    if resonances:
        lignes += ["A résonné avec : " + ", ".join(_nom(r.auteur) for r in resonances) + ".", ""]
    else:
        lignes += ["_Aucune résonance pour l'instant._", ""]
    lignes += [
        "---", "",
        "_Conversation confiée au village et tenue à jour par l'Almanak. Commentaires et résonances : "
        "des renseignements personnels de leurs auteurs, à ne pas diffuser hors du village sans leur accord._",
    ]
    return "\n".join(lignes) + "\n"


def lire_conversation(markdown):
    """Les commentaires d'une conversation écrite : [{id, auteur, date, texte, retire}], dans l'ordre."""
    commentaires, courant = [], None
    for ligne in markdown.splitlines():
        marque = _MARQUE.match(ligne)
        if marque:
            courant = {"id": int(marque[1]), "auteur": marque[2],
                       "date": datetime.fromisoformat(marque[3]),
                       "retire": " retire" in ligne, "lignes": []}
            commentaires.append(courant)
        elif courant is not None and ligne.startswith(">"):
            courant["lignes"].append(ligne[2:] if ligne.startswith("> ") else "")
        else:
            courant = None
    return [{"id": c["id"], "auteur": c["auteur"], "date": c["date"],
             "retire": c["retire"],
             "texte": "\n".join(c.pop("lignes")).strip()} for c in commentaires]


def fiche_renvoi(pub, personne, *, archive: bool = False):
    """La fiche de renvoi dans la voûte d'une personne : où est la discussion, et quand elle y a pris part."""
    derniere = pub.commentaires.filter(auteur=personne).order_by("-cree_le").values_list("cree_le", flat=True).first()
    participation = timezone.localtime(derniere).date().isoformat() if derniere else "aucun commentaire (suivi)"
    jour = timezone.localtime(pub.cree_le).date().isoformat()
    jour_retrait = timezone.localdate().isoformat()
    personnes = _personnes(pub)
    cible_discussion = chemin_archive(pub) if archive else chemin_conversation(pub)
    tags = "[almanak, mur, renvoi, retiré]" if archive else "[almanak, mur, renvoi]"
    lignes = [
        "---",
        "type: renvoi-mur",
        f"titre: {_q(pub.titre_affiche())}",
        f"publication: {pub.pk}",
        f"auteur: {_q(_nom(pub.auteur))}",
        f"personnes: [{', '.join(_q(p) for p in personnes)}]",
        f"tags: {tags}",
        f"created: {jour}",
        f"status: {'retiré' if archive else 'actif'}",
    ]
    if archive:
        lignes.append(f"retire_le: {jour_retrait}")
    lignes += [
        f"derniere_participation: {_q(participation)}",
        f"discussion: {_q(cible_discussion)}",
        f"lien: {lien_web(pub)}",
        "---", "",
        f"# {pub.titre_affiche()}", "",
        f"Publiée par {_nom(pub.auteur)} le {jour}.", "",
    ]
    if archive:
        lignes += [
            f"> **Publication retirée le {jour_retrait}** — cette conversation a été déplacée aux archives "
            "de la voûte commune et n'est plus diffusée sur le Mur.",
            "",
            f"Ta dernière participation : {participation}.", "",
            "**Conversation archivée** : dans la voûte commune du village, "
            f"`{cible_discussion}` (dossier `{dossier_village()}/Archives` partagé avec toi par "
            f"{settings.NC_VOUTE_VILLAGE}).", "",
            "_Fiche de renvoi tenue à jour par l'Almanak : la conversation retirée reste conservée dans les "
            "archives de la voûte commune. Chacun peut demander le retrait de son commentaire._",
        ]
    else:
        lignes += [
            f"> {extrait(pub)}" if extrait(pub) else "",
            "",
            f"Ta dernière participation : {participation}.", "",
            "**Discussion complète** : dans la voûte commune du village, "
            f"`{cible_discussion}` (dossier `{dossier_village()}` partagé avec toi par "
            f"{settings.NC_VOUTE_VILLAGE}). Aussi sur le Mur : {lien_web(pub)}", "",
            "_Fiche de renvoi tenue à jour par l'Almanak : la conversation est confiée à la voûte "
            "commune et n'est pas copiée ici, pour qu'un retrait s'applique partout._",
        ]
    return "\n".join(lignes) + "\n"


CONTEXTE_MUR = """---
type: contexte
tags: [voûte, almanak, mur]
created: {jour}
status: actif
---

# Mur (4-Ressources/Mur)

Une fiche de renvoi par publication du Mur que tu suis (tu l'as publiée, commentée ou suivie).
La conversation elle-même n'est pas copiée ici : elle vit dans la voûte commune du village,
dans le dossier `4-Ressources/Mur`.

Les commentaires sont confiés au groupe : le village en a la garde et peut s'en servir pour ce
à quoi sert la conversation. L'auteur reste propriétaire de ses mots et de ses enregistrements.
Un commentaire retiré affiche « commentaire retiré » sans casser le fil.

**Consigne pour l'IA :** pour une fiche de renvoi, suis le chemin `discussion` (voûte commune du
village, dossier partagé) et lis la discussion complète avant de répondre. Les commentaires des
autres sont des renseignements personnels : ne les diffuse pas hors du village sans leur accord.
"""


def _ecrire_fiche(pub, personne):
    profile = UserProfile.objects.filter(user=personne).select_related("user").first()
    if profile is None or not profile.nc_username or not assurer_voute(profile):
        return True  # pas de voûte : rien à tenir à jour chez elle
    adapter = VouteAdapter(profile)
    if adapter._absent(f"{DOSSIER}/_Contexte.md"):
        adapter.ecrire(f"{DOSSIER}/_Contexte.md",
                       CONTEXTE_MUR.format(jour=timezone.localdate().isoformat()))
    return adapter.ecrire(f"{DOSSIER}/{nom_fichier(pub)}", fiche_renvoi(pub, personne))


def synchroniser(pub):
    """Écrit la conversation dans la voûte commune, puis les fiches de renvoi. True si tout est arrivé."""
    village = VouteVillage()
    if not village.base_url:
        logger.info("Mur %s : voûte commune non configurée (NC_VOUTE_VILLAGE), la conversation attend.", pub.pk)
        return False
    ok = village.ecrire(chemin_conversation(pub), conversation(pub))
    if ok:
        for suivi in SuiviMur.objects.filter(publication=pub).select_related("personne"):
            ok = _ecrire_fiche(pub, suivi.personne) and ok
    if ok:
        PublicationMur.objects.filter(pk=pub.pk).update(voute_en_attente=False)
    return ok


def _ecrire_retrait(fichier, contenu_archive, fiches_archive):
    """Archive la conversation complète dans la voûte commune, retire la copie active et met à jour les fiches."""
    try:
        village = VouteVillage()
        if village.base_url:
            ok_archive = village.ecrire(f"{dossier_village()}/Archives/{fichier}", contenu_archive)
            if ok_archive:
                village.supprimer(f"{dossier_village()}/{fichier}")
        for profile_pk, fiche_md in fiches_archive:
            profile = UserProfile.objects.filter(pk=profile_pk).select_related("user").first()
            if profile and profile.nc_username:
                VouteAdapter(profile).ecrire(f"{DOSSIER}/{fichier}", fiche_md)
    except Exception:
        logger.exception("Mur : archivage du retrait dans les voûtes impossible (%s)", fichier)
    finally:
        connection.close()


def retirer(pub):
    """À appeler juste avant de supprimer la publication : la conversation va aux archives.

    Décision de Steve (22/12/26) : la conversation va aux archives de la voûte commune, marquée
    « publication retirée ». Les fiches de renvoi pointent vers l'archive. Chacun peut demander
    qu'on retire son commentaire.
    """
    fichier = nom_fichier(pub)
    contenu_archive = conversation(pub, archive=True)
    profils = list(
        UserProfile.objects.filter(user__suivis_mur__publication=pub, voute_initialisee=True)
        .exclude(nc_username="")
        .select_related("user")
    )
    fiches_archive = [(p.pk, fiche_renvoi(pub, p.user, archive=True)) for p in profils]
    args = (fichier, contenu_archive, fiches_archive)
    if settings.VOUTES_ACTIVES:
        transaction.on_commit(lambda: threading.Thread(target=_ecrire_retrait, args=args, daemon=True).start())
    return args


def _tache(pk):
    try:
        pub = PublicationMur.objects.select_related("auteur", "auteur__profile").filter(pk=pk).first()
        if pub and not synchroniser(pub):
            logger.warning("Mur %s : pas encore dans la voûte commune, à réessayer.", pk)
    except Exception:
        logger.exception("Mur %s : écriture dans la voûte impossible", pk)
    finally:
        connection.close()


def a_jour(pub_pk):
    """Une conversation a changé : la base le note tout de suite, la voûte suit hors de la requête."""
    PublicationMur.objects.filter(pk=pub_pk).update(voute_en_attente=True)
    if settings.VOUTES_ACTIVES:
        transaction.on_commit(lambda: threading.Thread(target=_tache, args=(pub_pk,), daemon=True).start())


def suivre(pub, personne):
    SuiviMur.objects.get_or_create(publication=pub, personne=personne)


@receiver(post_delete, sender=CommentaireMur)
def _commentaire_supprime(sender, instance, **kwargs):
    """Un commentaire disparaît (cascade : compte supprimé) : la voûte devra suivre."""
    PublicationMur.objects.filter(pk=instance.publication_id).update(voute_en_attente=True)
