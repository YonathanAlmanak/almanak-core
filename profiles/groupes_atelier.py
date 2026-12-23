"""
Les groupes de l'atelier suivent les rôles d'Almanak (Q829, 22/12/26).

    membres         toute personne inscrite (sauf les collaborateurs)
    pionniers       les membres parrainés : parrain, garant (Vouch) ou invitation
    collaborateurs  les invités d'un pionnier
    ambassadeurs    les pionniers dont au moins 3 personnes se portent garantes (Q830 :
                    on triangule la confiance) ; la personne vers qui on se tourne au village

Les groupes disent qui peut voir (le partage des dossiers, comme `Mur` du compte du
village) ; ce qu'on montre, et dans quel ordre, reste dans Almanak. La base est la source :
Almanak ajoute et retire lui-même, et ne touche jamais aux autres groupes (admin, batisseurs…).
Un refus de Nextcloud ne bloque rien : reparer_voutes resynchronise à chaque déploiement.
"""
import logging
import threading
import urllib.parse

import requests
from django.conf import settings
from django.db import connection, transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from config.nextcloud import NC_MEMBRES_URL, VOUTE_USER, _OCS, _VOUTE_AUTH

from .models import Invitation, UserProfile, Vouch

logger = logging.getLogger(__name__)

MEMBRES, PIONNIERS, COLLABORATEURS, AMBASSADEURS = "membres", "pionniers", "collaborateurs", "ambassadeurs"
GROUPES = (MEMBRES, PIONNIERS, COLLABORATEURS, AMBASSADEURS)
GARANTS_AMBASSADEUR = 3


def groupes_voulus(profile):
    if profile.is_collaborateur():
        return {COLLABORATEURS}
    from territories.mur_views import est_pionnier_parraine
    if not est_pionnier_parraine(profile.user):
        return {MEMBRES}
    if Vouch.objects.filter(cible_id=profile.user_id).count() >= GARANTS_AMBASSADEUR:
        return {MEMBRES, PIONNIERS, AMBASSADEURS}
    return {MEMBRES, PIONNIERS}


def _ocs(methode, chemin, data=None):
    """(vrai si réussi, données). OCS répond 200 même en cas d'échec : on lit son code à lui."""
    resp = requests.request(methode, f"{NC_MEMBRES_URL}/ocs/v1.php/cloud/{chemin}",
                            params={"format": "json"}, data=data, auth=_VOUTE_AUTH,
                            headers=_OCS, timeout=10)
    if resp.status_code != 200:
        return False, resp.status_code
    ocs = resp.json().get("ocs", {})
    return ocs.get("meta", {}).get("statuscode") == 100, ocs.get("data")


def creer_groupes():
    """Crée les groupes qui manquent. 102 = existe déjà."""
    if not VOUTE_USER:
        return False
    ok = True
    for groupe in GROUPES:
        reussi, _ = _ocs("POST", "groups", {"groupid": groupe})
        if not reussi:
            _, liste = _ocs("GET", "groups", {"search": groupe})
            reussi = groupe in ((liste or {}).get("groups") or [])
        ok = ok and reussi
    return ok


def synchroniser(profile):
    """Met la personne dans ses groupes et la retire des autres groupes gérés. True si tout a passé."""
    if not (VOUTE_USER and profile.nc_username):
        return False
    compte = urllib.parse.quote(profile.nc_username, safe="")
    lu, donnees = _ocs("GET", f"users/{compte}/groups")
    if not lu:
        logger.warning("Groupes de %s illisibles sur l'atelier (%s)", profile.nc_username, donnees)
        return False
    actuels = set((donnees or {}).get("groups") or []) & set(GROUPES)
    voulus = groupes_voulus(profile)
    ok = True
    for groupe in voulus - actuels:
        ok = _ocs("POST", f"users/{compte}/groups", {"groupid": groupe})[0] and ok
    for groupe in actuels - voulus:
        ok = _ocs("DELETE", f"users/{compte}/groups", {"groupid": groupe})[0] and ok
    return ok


def _tache(user_id):
    try:
        profile = UserProfile.objects.select_related("user").filter(user_id=user_id).first()
        if profile and not synchroniser(profile):
            logger.warning("Groupes de l'atelier : %s à reprendre au prochain déploiement.", user_id)
    except Exception:
        logger.exception("Groupes de l'atelier : synchronisation impossible pour %s", user_id)
    finally:
        connection.close()


def a_jour(user_id):
    if settings.VOUTES_ACTIVES and user_id:
        transaction.on_commit(lambda: threading.Thread(target=_tache, args=(user_id,), daemon=True).start())


_CHAMPS_UTILES = {"role", "parrain", "nc_username"}


@receiver(post_save, sender=UserProfile)
def _profil_change(sender, instance, update_fields=None, **kwargs):
    if update_fields is None or _CHAMPS_UTILES & set(update_fields):
        a_jour(instance.user_id)


@receiver(post_save, sender=Vouch)
@receiver(post_delete, sender=Vouch)
def _garant_change(sender, instance, **kwargs):
    a_jour(instance.cible_id)


@receiver(post_save, sender=Invitation)
def _invitation_utilisee(sender, instance, **kwargs):
    a_jour(instance.utilisee_par_id)
