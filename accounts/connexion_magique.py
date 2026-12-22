"""Connexion sans mot de passe par courriel : lien magique + code à 6 chiffres.

Sécurité & confidentialité :
- 100 % souverain (envoi via le serveur courriel configuré dans Django, aucun tiers SMS).
- Anti-énumération : réponse identique que l'adresse existe ou non.
- Rate-limiting IP + identifiant (max 5 demandes / 15 min) + 5 essais max par code.
- Protection contre les pré-scanners de liens courriel : le lien magique vérifie en GET et
  connecte sur soumission POST (1 tap humain, jamais consommé par un robot antivirus).
- Empreintes SHA-256 salées uniquement en base de données (jamais de code/jeton en clair).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import login as auth_login
from django.core.cache import cache
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from .auth import _ip, trouver_comptes
from .models import JetonConnexionCourriel

log = logging.getLogger(__name__)

DUREE_VALIDITE_MIN = 10
MAX_DEMANDES_FENETRE = 5
FENETRE_DEMANDES_S = 15 * 60
MAX_ESSAIS_CODE = 5
HOTES_REDIRECTION = {"neovillage.org", "www.neovillage.org"}
CLE_SESSION_IDENT = "_connexion_magique_ident"
CLE_SESSION_NEXT = "_connexion_magique_next"
CLE_SESSION_GARDER = "_connexion_magique_garder"


def _hash_secret(valeur: str, contexte: str) -> str:
    cle = (settings.SECRET_KEY or "neovillage").encode("utf-8")
    msg = f"{contexte}:{valeur}".encode("utf-8")
    return hmac.new(cle, msg, hashlib.sha256).hexdigest()


def _normaliser_code(brut: str) -> str:
    return "".join(ch for ch in (brut or "") if ch.isdigit())


def _valider_next(request, cible: str) -> str:
    cible = (cible or "").strip()
    if not cible:
        return ""
    hotes = {request.get_host()} | HOTES_REDIRECTION
    if url_has_allowed_host_and_scheme(
        url=cible,
        allowed_hosts=hotes,
        require_https=request.is_secure(),
    ):
        return cible[:300]
    return ""


def _url_apres_connexion(request, user, next_url: str = "") -> str:
    cible = _valider_next(request, next_url)
    if cible:
        return cible
    if getattr(settings, "MICRO_OUVERT_UI_SIMPLIFIEE", False):
        from profiles.super_admin import est_superadmin_autorise
        if est_superadmin_autorise(user):
            return "/super-admin/"
    from territories.mur_views import est_pionnier_parraine
    if est_pionnier_parraine(user):
        return "/mur/"
    return settings.LOGIN_REDIRECT_URL or "/profil/"


def _connecter_et_rediriger(request, jeton: JetonConnexionCourriel):
    """Consomme le jeton atomiquement et ouvre la session Django."""
    maintenant = timezone.now()
    with transaction.atomic():
        maj = (
            JetonConnexionCourriel.objects.filter(
                pk=jeton.pk,
                utilise_le__isnull=True,
                expire_le__gt=maintenant,
                essais__lt=MAX_ESSAIS_CODE,
            ).update(utilise_le=maintenant)
        )
        if maj != 1:
            return None

    user = jeton.user
    auth_login(request, user, backend="accounts.auth.NomOuCourrielBackend")
    if not jeton.garder_session:
        request.session.set_expiry(0)
    else:
        request.session.set_expiry(getattr(settings, "SESSION_COOKIE_AGE", 60 * 60 * 24 * 30))

    # Nettoie la mémoire temporaire de demande
    for k in (CLE_SESSION_IDENT, CLE_SESSION_NEXT, CLE_SESSION_GARDER):
        request.session.pop(k, None)

    # Une réponse au Micro Ouvert déposée avant la connexion n'est publiée qu'ici, code prouvé.
    try:
        from profiles.repondre_d_abord import confirmer_reponses_en_attente
        if confirmer_reponses_en_attente(user):
            from django.contrib import messages
            messages.success(request, "C'est bien toi : ta voix est publiée ✦")
    except Exception:
        log.exception("Confirmation des réponses en attente impossible pour %s", user.username)

    return redirect(_url_apres_connexion(request, user, jeton.next_url))


def _limite_depassee(request, identifiant: str) -> bool:
    ip = _ip(request)
    cle_ip = f"magique:demandes:ip:{ip}"
    cle_id = f"magique:demandes:id:{identifiant.lower()}"
    if cache.get(cle_ip, 0) >= MAX_DEMANDES_FENETRE * 2:
        return True
    if cache.get(cle_id, 0) >= MAX_DEMANDES_FENETRE:
        return True
    cache.set(cle_ip, cache.get(cle_ip, 0) + 1, FENETRE_DEMANDES_S)
    cache.set(cle_id, cache.get(cle_id, 0) + 1, FENETRE_DEMANDES_S)
    return False


def creer_et_envoyer_jeton(request, user, *, next_url: str = "", garder_session: bool = True) -> dict | None:
    """Invalide les anciens jetons non utilisés de `user`, crée un nouveau code+lien et envoie le courriel."""
    if not user or not user.is_active or not (user.email or "").strip():
        return None

    # Invalide les anciens jetons encore ouverts pour ce compte
    JetonConnexionCourriel.objects.filter(user=user, utilise_le__isnull=True).update(
        utilise_le=timezone.now()
    )

    code_brut = f"{secrets.randbelow(1_000_000):06d}"
    jeton_brut = secrets.token_urlsafe(32)
    expire_le = timezone.now() + timedelta(minutes=DUREE_VALIDITE_MIN)

    JetonConnexionCourriel.objects.create(
        user=user,
        email_envoye=user.email.strip(),
        code_hash=_hash_secret(code_brut, f"code:{user.pk}"),
        jeton_hash=_hash_secret(jeton_brut, "jeton"),
        next_url=_valider_next(request, next_url),
        garder_session=bool(garder_session),
        expire_le=expire_le,
    )

    chemin_magique = reverse("connexion_magique_lien", kwargs={"jeton": jeton_brut})
    lien_magique = request.build_absolute_uri(chemin_magique)
    code_lisible = f"{code_brut[:3]} {code_brut[3:]}"
    prenom = (user.first_name or "").strip() or user.username

    ctx = {
        "prenom": prenom,
        "code_lisible": code_lisible,
        "lien_magique": lien_magique,
        "duree_min": DUREE_VALIDITE_MIN,
    }
    sujet = f"Ton code Néovillage : {code_lisible}"
    corps_txt = render_to_string("auth/courriel_connexion_magique.txt", ctx)
    corps_html = render_to_string("auth/courriel_connexion_magique.html", ctx)

    try:
        msg = EmailMultiAlternatives(
            subject=sujet,
            body=corps_txt,
            from_email=getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@neovillage.org"),
            to=[user.email.strip()],
        )
        msg.attach_alternative(corps_html, "text/html")
        msg.send(fail_silently=False)
    except Exception:
        log.exception("Envoi du courriel de connexion magique impossible pour %s", user.username)

    return {"code": code_brut, "jeton": jeton_brut, "lien": lien_magique}


@never_cache
@require_POST
def demander_connexion_magique(request):
    """Reçoit un courriel ou nom d'utilisateur, envoie code + lien magique (anti-énumération strict)."""
    if request.user.is_authenticated:
        return redirect(_url_apres_connexion(request, request.user, request.POST.get("next", "")))

    identifiant = (request.POST.get("identifiant") or "").strip()[:254]
    next_url = _valider_next(request, request.POST.get("next", ""))
    garder_session = request.POST.get("garder_session") in ("on", "1", "true", "True")

    if not identifiant:
        return render(
            request,
            "connexion.html",
            {
                "next": next_url,
                "magique_erreur": "Entre ton adresse courriel ou ton nom d'utilisateur.",
            },
        )

    if _limite_depassee(request, identifiant):
        return render(
            request,
            "connexion.html",
            {
                "next": next_url,
                "magique_identifiant": identifiant,
                "magique_erreur": "Trop de demandes rapprochées. Attends quelques minutes avant de réessayer.",
            },
            status=429,
        )

    comptes = [u for u in trouver_comptes(identifiant) if (u.email or "").strip()]
    if comptes:
        creer_et_envoyer_jeton(
            request,
            comptes[0],
            next_url=next_url,
            garder_session=garder_session,
        )

    # Stocke en session l'identifiant demandé (jamais de fuite sur l'existence du compte)
    request.session[CLE_SESSION_IDENT] = identifiant
    request.session[CLE_SESSION_NEXT] = next_url
    request.session[CLE_SESSION_GARDER] = garder_session
    return redirect("connexion_code")


@never_cache
@require_http_methods(["GET", "POST"])
def verifier_code_connexion(request):
    """Écran de saisie du code à 6 chiffres (après demande de lien magique)."""
    if request.user.is_authenticated:
        return redirect(_url_apres_connexion(request, request.user, request.GET.get("next", "")))

    identifiant = (request.POST.get("identifiant") or request.session.get(CLE_SESSION_IDENT) or "").strip()
    next_url = _valider_next(request, request.POST.get("next") or request.session.get(CLE_SESSION_NEXT) or "")

    if request.method == "GET":
        return render(
            request,
            "auth/connexion_code.html",
            {
                "identifiant": identifiant,
                "next": next_url,
                "duree_min": DUREE_VALIDITE_MIN,
            },
        )

    code_propre = _normaliser_code(request.POST.get("code", ""))
    erreur = None

    if not identifiant:
        erreur = "Entre ton adresse courriel ou ton nom d'utilisateur."
    elif len(code_propre) != 6:
        erreur = "Le code contient exactement 6 chiffres."
    else:
        comptes = [u for u in trouver_comptes(identifiant) if (u.email or "").strip()]
        jeton_valide = None
        maintenant = timezone.now()
        for user in comptes[:1]:
            jeton = (
                JetonConnexionCourriel.objects.filter(
                    user=user,
                    utilise_le__isnull=True,
                    expire_le__gt=maintenant,
                )
                .order_by("-cree_le")
                .first()
            )
            if not jeton:
                break
            if jeton.essais >= MAX_ESSAIS_CODE:
                jeton.utilise_le = maintenant
                jeton.save(update_fields=["utilise_le"])
                break
            attendu = _hash_secret(code_propre, f"code:{user.pk}")
            if hmac.compare_digest(jeton.code_hash, attendu):
                jeton_valide = jeton
                break
            jeton.essais += 1
            champs = ["essais"]
            if jeton.essais >= MAX_ESSAIS_CODE:
                jeton.utilise_le = maintenant
                champs.append("utilise_le")
            jeton.save(update_fields=champs)

        if jeton_valide:
            resp = _connecter_et_rediriger(request, jeton_valide)
            if resp:
                return resp

        erreur = "Code invalide ou expiré. Vérifie les 6 chiffres ou demande un nouveau code."

    return render(
        request,
        "auth/connexion_code.html",
        {
            "identifiant": identifiant,
            "next": next_url,
            "duree_min": DUREE_VALIDITE_MIN,
            "erreur": erreur,
        },
        status=400,
    )


@never_cache
@require_http_methods(["GET", "POST"])
def connexion_magique_lien(request, jeton: str):
    """Lien magique reçu par courriel : vérifie en GET (anti-scanner), connecte en POST (1 clic)."""
    if request.user.is_authenticated:
        return redirect(_url_apres_connexion(request, request.user))

    j_hash = _hash_secret((jeton or "").strip(), "jeton")
    obj = (
        JetonConnexionCourriel.objects.select_related("user")
        .filter(jeton_hash=j_hash)
        .first()
    )
    if not obj or not obj.est_valide():
        return render(
            request,
            "auth/connexion_magique_confirmer.html",
            {"valide": False},
            status=400,
        )

    if request.method == "POST":
        resp = _connecter_et_rediriger(request, obj)
        if resp:
            return resp
        return render(
            request,
            "auth/connexion_magique_confirmer.html",
            {"valide": False},
            status=400,
        )

    prenom = (obj.user.first_name or "").strip() or obj.user.username
    return render(
        request,
        "auth/connexion_magique_confirmer.html",
        {"valide": True, "prenom": prenom},
    )
