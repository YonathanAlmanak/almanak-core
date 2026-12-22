"""Micro Ouvert : répondre d'abord, créer son compte après (Q808).

Un visiteur sans compte enregistre sa minute, puis laisse son prénom et son courriel :
- courriel nouveau : le compte est créé comme à l'inscription libre, et la réponse est publiée ;
- courriel déjà lié à un compte : la personne n'est jamais connectée d'office. La réponse reste
  cachée (en attente) jusqu'à ce que le code reçu par courriel prouve que c'est bien elle.
"""

from __future__ import annotations

import logging

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

log = logging.getLogger(__name__)

MAX_ENVOIS_ANONYMES = 5
FENETRE_S = 60 * 60
CHAMP_PIEGE = "site_web"


def lire_identite(post):
    """Rend (identite, erreur). L'identité : prénom, courriel, village."""
    identite = {
        "prenom": (post.get("prenom") or "").strip()[:60],
        "courriel": (post.get("courriel") or "").strip()[:254],
        "village": (post.get("village") or "").strip()[:100],
    }
    if not identite["prenom"]:
        return identite, "Dis-nous ton prénom pour signer ta réponse."
    if not identite["courriel"]:
        return identite, "Laisse ton courriel : il sert à retrouver ta voix et à la retirer quand tu veux."
    try:
        validate_email(identite["courriel"])
    except ValidationError:
        return identite, "Cette adresse courriel ne semble pas valide."
    return identite, ""


def est_un_robot(post):
    return bool((post.get(CHAMP_PIEGE) or "").strip())


def limite_depassee(request):
    from accounts.auth import _ip

    cle = f"micro-ouvert:anonyme:{_ip(request)}"
    n = cache.get(cle, 0)
    if n >= MAX_ENVOIS_ANONYMES:
        return True
    cache.set(cle, n + 1, FENETRE_S)
    return False


def compte_existant(courriel):
    return User.objects.filter(email__iexact=courriel).order_by("pk").first()


def confirmer_reponses_en_attente(user):
    """Publie les réponses déposées sans connexion, une fois l'identité prouvée par le code."""
    from .consentements import a_consentement_publication, enregistrer_consentement_publication
    from .models import ConsentementPublication, ReponseQDJ

    attente = list(ReponseQDJ.objects.filter(user=user, en_attente_confirmation=True))
    if not attente:
        return 0
    ReponseQDJ.objects.filter(pk__in=[r.pk for r in attente]).update(
        en_attente_confirmation=False, publie=True
    )
    if any(r.consent_profil or r.consent_accueil for r in attente) and not a_consentement_publication(user):
        enregistrer_consentement_publication(
            user, accorde=True, source=ConsentementPublication.SOURCE_CONTRIBUTION
        )
    try:
        from . import medias
        from .views import _copier_reponse_dans_voute

        for r in attente:
            medias.en_arriere_plan(_copier_reponse_dans_voute, r.pk)
    except Exception:
        log.exception("Copie dans la voûte impossible après confirmation pour %s", user.username)
    return len(attente)


def nom_usager_relais(brut):
    """Le nom d'usager de qui a passé le micro (paramètre ?par=), nettoyé ; vide s'il est douteux."""
    import re
    nom = (brut or "").strip()[:150]
    return nom if re.fullmatch(r"[\w.@+-]+", nom) else ""
