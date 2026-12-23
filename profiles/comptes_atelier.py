"""
Un compte sur l'atelier pour tout le monde (Q831, accord de Yonathan le 22/12/26).

L'inscription crée déjà le compte, mais un refus de l'atelier ne la bloque pas : ces membres
sont restés sans compte. Ici, le compte est créé sans mot de passe : Nextcloud envoie un
courriel de bienvenue avec un lien pour choisir le sien. Sans courriel, une fenêtre le demande
à la prochaine connexion (`demande_courriel`), puis le compte suit.

Un compte qui existe déjà sur l'atelier n'est relié que si son courriel est le même :
sinon, c'est peut-être quelqu'un d'autre, et on ne touche à rien.
"""
import logging
import threading

from django.conf import settings
from django.contrib import messages as _flash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import connection, transaction
from django.shortcuts import redirect
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from config.nextcloud import courriel_du_compte, creer_utilisateur_bienvenue

from .models import UserProfile
from .voute_depots import assurer_voute

logger = logging.getLogger(__name__)

CREE, RELIE, SANS_COURRIEL, CONFLIT, REFUSE, DEJA, INACTIF = (
    "créé", "relié", "sans courriel", "conflit", "refusé", "déjà relié", "désactivé")


def a_creer(profile):
    """Ce qui arriverait, sans rien toucher (pour l'essai à blanc)."""
    if profile.nc_username:
        return DEJA
    return CREE if profile.user.email else SANS_COURRIEL


def provisionner(profile):
    """Crée ou relie le compte de l'atelier. Retourne l'un des états ci-dessus."""
    user = profile.user
    if profile.nc_username:
        return DEJA
    if not user.is_active:
        return INACTIF  # un compte retiré ou désactivé ne reçoit jamais de courriel
    if not user.email:
        return SANS_COURRIEL
    nom = profile.nom_artiste or user.first_name or user.username
    ok, msg = creer_utilisateur_bienvenue(user.username, nom, user.email)
    etat = CREE
    if not ok:
        courriel = courriel_du_compte(user.username)
        if courriel is None:
            logger.warning("Compte atelier refusé pour %s : %s", user.username, msg)
            return REFUSE
        if courriel.lower() != user.email.lower():
            logger.warning("Compte atelier %s : déjà pris par un autre courriel, rien n'est relié.", user.username)
            return CONFLIT
        etat = RELIE
    profile.nc_username = user.username
    profile.nc_server = "atelier.neovillage.org"
    profile.save(update_fields=["nc_username", "nc_server"])  # les groupes suivent (groupes_atelier)
    assurer_voute(profile)  # peut attendre : reparer_voutes réessaie (voir Q828)
    return etat


def _tache(user_id):
    try:
        profile = UserProfile.objects.select_related("user").filter(user_id=user_id).first()
        if profile:
            logger.info("Compte atelier de %s : %s", profile.user.username, provisionner(profile))
    except Exception:
        logger.exception("Compte atelier impossible pour %s", user_id)
    finally:
        connection.close()


def en_arriere_plan(user_id):
    if settings.VOUTES_ACTIVES:
        transaction.on_commit(lambda: threading.Thread(target=_tache, args=(user_id,), daemon=True).start())


def demande_courriel(request):
    """Vrai si la fenêtre doit demander le courriel : connecté, sans courriel ni compte, pas remis à plus tard."""
    user = request.user
    if not user.is_authenticated or user.email or request.session.get("courriel_plus_tard"):
        return False
    return not UserProfile.objects.filter(user=user).exclude(nc_username="").exists()


# ── La fenêtre : /mon-courriel/ ──────────────────────────────────────────────


def _retour(request):
    suivant = request.META.get("HTTP_REFERER") or "/"
    return suivant if url_has_allowed_host_and_scheme(suivant, {request.get_host()}, request.is_secure()) else "/"


@login_required
@require_POST
def mon_courriel(request):
    if request.POST.get("action") == "plus_tard":
        request.session["courriel_plus_tard"] = True
        return redirect(_retour(request))
    if request.user.email:
        return redirect(_retour(request))
    courriel = (request.POST.get("courriel") or "").strip()
    try:
        validate_email(courriel)
    except ValidationError:
        _flash.error(request, "Ce courriel ne semble pas valide.")
        return redirect(_retour(request))
    if User.objects.filter(email__iexact=courriel).exclude(pk=request.user.pk).exists():
        _flash.error(request, "Ce courriel est déjà utilisé par un autre compte.")
        return redirect(_retour(request))
    request.user.email = courriel
    request.user.save(update_fields=["email"])
    en_arriere_plan(request.user.pk)
    _flash.success(request, "Merci ! Un courriel de bienvenue arrive pour choisir ton mot de passe sur l'atelier.")
    return redirect(_retour(request))
