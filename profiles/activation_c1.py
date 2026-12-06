"""Activation individuelle sécurisée des profils en attente et recueil du consentement C1.

Garanties (Règle C1) :
- Avant activation : compte créé avec `user.set_unusable_password()`, aucun consentement
  `neovillage-pub-v1` enregistré, et toutes les contributions vidéo importées restent
  strictement privées (`consent_profil=False, consent_accueil=False`).
- Seule l'empreinte SHA-256 (`jeton_hash`) du jeton cryptographique est stockée en base.
- Jeton à usage unique et à durée limitée (`expire_le`).
- Les cases de consentement ne sont jamais précochées.
- L'activation seule ne publie aucune vidéo : il faut à la fois que le participant coche
  explicitement `consentement_publication` (`neovillage-pub-v1`) et choisisse explicitement
  de publier ses contributions vidéo.
"""
import hashlib
import secrets
from datetime import timedelta

from django.contrib import messages as flash
from django.contrib.auth import login as auth_login
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters

from config.geocodage import resoudre_coordonnees_village

from .consentements import enregistrer_consentement_carte, enregistrer_consentement_publication
from .inscription import nom_public_utilisateur
from .models import (
    CONSENTEMENT_PUBLICATION_TEXTE,
    CONSENTEMENT_PUBLICATION_VERSION,
    ConsentementPublication,
    JetonActivationProfil,
    ReponseQDJ,
    UserProfile,
)

DUREE_DEFAUT_ACTIVATION_JOURS = 14


def hacher_jeton_activation(jeton_brut):
    """Empreinte SHA-256 hexadécimale d'un jeton d'activation brut."""
    if not isinstance(jeton_brut, str) or not jeton_brut.strip():
        return ""
    return hashlib.sha256(jeton_brut.strip().encode("utf-8")).hexdigest()


def emettre_jeton_activation(
    user,
    *,
    source_participant_cle,
    duree_jours=DUREE_DEFAUT_ACTIVATION_JOURS,
    statut_correspondance=JetonActivationProfil.STATUT_FIABLE,
    notes_validation="",
    regenerer_si_existant=False,
):
    """Crée ou met à jour un `JetonActivationProfil` pour un compte en attente.

    Retourne `(jeton_obj, jeton_brut_ou_none, cree)`.
    Si un jeton non utilisé existe déjà et `regenerer_si_existant=False`, conserve le jeton
    existant (sauf s'il est expiré) afin de rester strictement idempotent.
    Si le compte a déjà été activé (`utilise_le` renseigné), ne touche jamais au mot de passe
    ni au jeton consommé.
    """
    maintenant = timezone.now()
    existant = JetonActivationProfil.objects.filter(source_participant_cle=source_participant_cle).first()
    if existant is None:
        existant = JetonActivationProfil.objects.filter(user=user).first()

    if existant is not None:
        if existant.est_utilise():
            return existant, None, False
        modifs = []
        if existant.statut_correspondance != statut_correspondance:
            existant.statut_correspondance = statut_correspondance
            modifs.append("statut_correspondance")
        if existant.notes_validation != notes_validation:
            existant.notes_validation = notes_validation
            modifs.append("notes_validation")

        if regenerer_si_existant or existant.est_expire(maintenant=maintenant):
            jeton_brut = secrets.token_urlsafe(32)
            existant.jeton_hash = hacher_jeton_activation(jeton_brut)
            existant.expire_le = maintenant + timedelta(days=max(1, int(duree_jours)))
            modifs.extend(["jeton_hash", "expire_le"])
            existant.save(update_fields=modifs)
            return existant, jeton_brut, False

        if modifs:
            existant.save(update_fields=modifs)
        return existant, None, False

    jeton_brut = secrets.token_urlsafe(32)
    jeton_obj = JetonActivationProfil.objects.create(
        user=user,
        source_participant_cle=source_participant_cle,
        jeton_hash=hacher_jeton_activation(jeton_brut),
        statut_correspondance=statut_correspondance,
        notes_validation=notes_validation,
        created=maintenant,
        expire_le=maintenant + timedelta(days=max(1, int(duree_jours))),
    )
    return jeton_obj, jeton_brut, True


@sensitive_post_parameters("password", "password_confirm")
@never_cache
def activer_profil(request, jeton):
    """Active individuellement un profil préparé en attente et recueille le consentement C1."""
    empreinte = hacher_jeton_activation(jeton)
    if not empreinte:
        raise Http404

    jeton_obj = (
        JetonActivationProfil.objects.select_related("user", "user__profile")
        .filter(jeton_hash=empreinte)
        .first()
    )
    if jeton_obj is None:
        raise Http404

    cible = jeton_obj.user
    profile, _ = UserProfile.objects.get_or_create(user=cible)

    if jeton_obj.est_utilise():
        if request.user.is_authenticated and request.user.pk == cible.pk:
            return redirect("/profil/")
        return render(
            request,
            "activer_profil.html",
            {"deja_utilise": True, "prenom_cible": nom_public_utilisateur(cible)},
            status=410,
        )

    if jeton_obj.est_expire():
        return render(
            request,
            "activer_profil.html",
            {"expire": True, "prenom_cible": nom_public_utilisateur(cible)},
            status=410,
        )

    if request.user.is_authenticated and request.user.pk != cible.pk:
        return render(
            request,
            "activer_profil.html",
            {
                "deja_connecte": nom_public_utilisateur(request.user),
                "prenom_cible": nom_public_utilisateur(cible),
            },
            status=409,
        )

    contributions_privees = list(
        ReponseQDJ.objects.filter(user=cible).order_by("-created", "-id")
    )

    # IMPORTANT (Règle C1) : aucune case de consentement n'est jamais précochée.
    valeurs = {
        "prenom": (profile.nom_artiste or cible.first_name or "").strip(),
        "nom_complet": (cible.last_name or "").strip(),
        "village": (profile.village or "").strip(),
        "courriel": (cible.email or "").strip(),
        "qui_suis_je": (profile.bio_courte or "").strip(),
        "consentement_publication": False,
        "publier_videos_importees": False,
        "consent_carte": False,
    }
    ctx = {
        "jeton_obj": jeton_obj,
        "prenom_cible": valeurs["prenom"] or cible.username,
        "village_cible": valeurs["village"],
        "contributions_privees": contributions_privees,
        "valeurs": valeurs,
        "consentement_texte": CONSENTEMENT_PUBLICATION_TEXTE,
        "consentement_version": CONSENTEMENT_PUBLICATION_VERSION,
        "est_demo": jeton_obj.statut_correspondance == JetonActivationProfil.STATUT_DEMO,
    }

    if request.method != "POST":
        return render(request, "activer_profil.html", ctx)

    prenom = request.POST.get("prenom", "").strip()[:60]
    nom_complet = request.POST.get("nom_complet", "").strip()[:120]
    village = request.POST.get("village", "").strip()[:100]
    courriel = request.POST.get("courriel", "").strip()[:254]
    qui_suis_je = request.POST.get("qui_suis_je", "").strip()[:600]
    password = request.POST.get("password", "")
    password_confirm = request.POST.get("password_confirm", "")
    consentement_pub = request.POST.get("consentement_publication") == "1"
    publier_videos = request.POST.get("publier_videos_importees") == "1"
    consent_carte = request.POST.get("consent_carte") == "1"

    valeurs.update(
        prenom=prenom,
        nom_complet=nom_complet,
        village=village,
        courriel=courriel,
        qui_suis_je=qui_suis_je,
        consentement_publication=consentement_pub,
        publier_videos_importees=publier_videos,
        consent_carte=consent_carte,
    )

    def err(message, status=200):
        return render(request, "activer_profil.html", {**ctx, "erreur": message}, status=status)

    if not prenom:
        return err("Ton prénom est obligatoire.")
    if courriel:
        try:
            validate_email(courriel)
        except ValidationError:
            return err("Cette adresse courriel ne semble pas valide.")
        if User.objects.filter(email__iexact=courriel).exclude(pk=cible.pk).exists():
            return err("Ce courriel est déjà lié à un autre compte.")
    if len(password) < 10:
        return err("Choisis un mot de passe d'au moins 10 caractères.")
    if password != password_confirm:
        return err("Les deux mots de passe ne correspondent pas.")
    if publier_videos and not consentement_pub:
        return err(
            f"Pour rendre tes vidéos publiques, coche d'abord l'autorisation explicite de publication ({CONSENTEMENT_PUBLICATION_VERSION})."
        )

    nb_publiees = 0
    with transaction.atomic():
        verrou = (
            JetonActivationProfil.objects.select_for_update()
            .select_related("user")
            .filter(pk=jeton_obj.pk)
            .first()
        )
        if verrou is None:
            raise Http404
        if verrou.est_utilise():
            return render(request, "activer_profil.html", {"deja_utilise": True}, status=410)
        if verrou.est_expire():
            return render(request, "activer_profil.html", {"expire": True}, status=410)

        cible.first_name = prenom
        cible.last_name = nom_complet
        cible.email = courriel
        cible.is_active = True
        cible.set_password(password)
        cible.save()

        profile.nom_artiste = prenom
        profile.village = village
        profile.bio_courte = qui_suis_je
        if consent_carte and village:
            coords = resoudre_coordonnees_village(village)
            if coords:
                profile.lat, profile.lon = coords
        if profile.onboarding_etape < 1:
            profile.onboarding_etape = 1
        profile.derniere_activite = timezone.now()
        profile.save()

        if consent_carte:
            enregistrer_consentement_carte(
                cible,
                accorde=True,
                source=ConsentementPublication.SOURCE_ACTIVATION,
            )

        # Règle C1 stricte :
        # - Aucun ConsentementPublication n'est créé sans case explicitement cochée.
        # - Aucune vidéo importée ne passe en public sans ConsentementPublication ET choix explicite.
        if consentement_pub:
            enregistrer_consentement_publication(
                cible,
                accorde=True,
                source=ConsentementPublication.SOURCE_ACTIVATION,
            )
            if publier_videos:
                nb_publiees = ReponseQDJ.objects.filter(user=cible, publie=True).update(
                    consent_profil=True
                )

        verrou.utilise_le = timezone.now()
        verrou.save(update_fields=["utilise_le"])

    auth_login(request, cible, backend="accounts.auth.NomOuCourrielBackend")
    if consentement_pub and nb_publiees:
        flash.success(
            request,
            f"Ton profil est activé, {prenom} ✦ Tes {nb_publiees} contribution(s) vidéo sont maintenant visibles dans NeoVillage."
            if nb_publiees > 1
            else f"Ton profil est activé, {prenom} ✦ Ta vidéo est maintenant visible dans NeoVillage.",
        )
    elif consentement_pub:
        flash.success(
            request,
            f"Ton profil est activé, {prenom} ✦ Tu peux choisir quelles vidéos publier depuis ta fiche.",
        )
    else:
        flash.success(
            request,
            f"Ton profil est activé, {prenom} ✦ Tes vidéos restent privées (visibles par toi seulement).",
        )
    return redirect("/profil/")
