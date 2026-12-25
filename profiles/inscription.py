"""Inscription gratuite et autonome dans NeoVillage / Micro Ouvert.

Fonctionne :
- sans invitation (inscription libre gratuite : /inscription/) ;
- avec un lien d'invitation (/inscription/<jeton>/ ou /inscription/?invitation=<jeton>) ;
- sans code Bidoo et sans dépendance bloquante à Nextcloud.
"""
import logging
import os
import re
import secrets
import unicodedata

from django.conf import settings
from django.contrib import messages as flash
from django.contrib.auth import login as auth_login
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from config.geocodage import centroide_village_connu, resoudre_coordonnees_village

from .consentements import enregistrer_consentement_publication
from .models import (
    CONSENTEMENT_PUBLICATION_TEXTE,
    CONSENTEMENT_PUBLICATION_VERSION,
    ConsentementPublication,
    Invitation,
    JetonActivationProfil,
    Notification,
    UserProfile,
)

logger = logging.getLogger(__name__)


def _visages_accueil_inscription(max_visages=6):
    """Retourne jusqu'à 6 visages publics consentis (photo + prénom + village) pour humaniser /inscription/."""
    ids_attente = set(
        JetonActivationProfil.objects.filter(utilise_le__isnull=True).values_list("user_id", flat=True)
    )
    qs = (
        UserProfile.objects.filter(user__is_active=True)
        .exclude(photo="")
        .exclude(user_id__in=ids_attente)
        .select_related("user")
        .order_by("-est_en_vedette", "-derniere_activite", "-id")
    )
    visages = []
    villages_vus = set()
    secondaires = []
    citation = ""
    citation_auteur = ""
    for p in qs[:40]:
        u = p.user
        nom = nom_public_utilisateur(u)
        if not nom or nom.lower().startswith("profiltest") or u.username.lower().startswith("profiltest"):
            continue
        entree = {
            "nom": nom,
            "village": (p.village or "").strip(),
            "photo_url": p.photo.url,
            "bio": (p.bio_courte or "").strip()[:110],
        }
        if not citation and 20 <= len(entree["bio"]) <= 110:
            citation = entree["bio"]
            citation_auteur = f"{nom} · {entree['village']}" if entree["village"] else nom
        cle_v = entree["village"].lower()
        if cle_v and cle_v not in villages_vus and len(visages) < max_visages:
            villages_vus.add(cle_v)
            visages.append(entree)
        else:
            secondaires.append(entree)
    for entree in secondaires:
        if len(visages) >= max_visages:
            break
        visages.append(entree)
    nb_villages = (
        UserProfile.objects.filter(user__is_active=True)
        .exclude(village="")
        .exclude(user_id__in=ids_attente)
        .values("village")
        .distinct()
        .count()
    )
    return visages, nb_villages, citation, citation_auteur


def nom_public_utilisateur(user):
    """Prénom / nom public affiché (jamais le nom de famille complet privé)."""
    if user is None:
        return ""
    profile = getattr(user, "profile", None)
    if profile is None:
        profile = UserProfile.objects.filter(user=user).only("nom_artiste").first()
    if profile and profile.nom_artiste:
        return profile.nom_artiste.strip()
    return (user.first_name or user.username).strip()


def identite_village(user):
    """Formate « Prénom de Village » ou « Prénom » si le village n'est pas renseigné."""
    nom = nom_public_utilisateur(user)
    profile = getattr(user, "profile", None)
    if profile is None:
        profile = UserProfile.objects.filter(user=user).only("village").first()
    village = (profile.village or "").strip() if profile else ""
    if not village:
        return nom
    if village.lower().startswith(("d'", "de ", "du ", "des ")):
        return f"{nom} {village}"
    liaison = "d'" if village[0].lower() in "aeiouyhàâéèêëîïôùûüœæ" else "de "
    return f"{nom} {liaison}{village}"


def _generer_username_unique(prenom):
    """Construit un identifiant unique URL-safe à partir du prénom (3 à 30 caractères)."""
    base_ascii = unicodedata.normalize("NFKD", prenom or "").encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", base_ascii.lower()).strip("-")[:22]
    if len(slug) < 3:
        slug = (slug + "membre")[:10]
    candidat = slug
    suffixe = 2
    while User.objects.filter(username__iexact=candidat).exists():
        fin = f"-{suffixe}"
        candidat = f"{slug[: 30 - len(fin)]}{fin}"
        suffixe += 1
    return candidat


def creer_membre(prenom, courriel, *, nom_complet="", village="", password="", coords=None,
                 invitation=None, consentement_pub=False,
                 source_consentement=ConsentementPublication.SOURCE_INSCRIPTION):
    """Crée le compte et le profil d'une nouvelle personne (à appeler dans une transaction)."""
    username = _generer_username_unique(prenom)
    user = User.objects.create_user(
        username=username,
        email=courriel,
        password=password or None,
        first_name=prenom,
        last_name=nom_complet,
    )
    if not password:
        user.set_unusable_password()
        user.save(update_fields=["password"])
    profile, _ = UserProfile.objects.get_or_create(user=user)
    # Une personne invitée par un pionnier entre directement comme pionnier parrainé (accès Mur V1).
    # Une inscription autonome sans invitation reste en statut collaborateur jusqu'à son premier vouch.
    profile.role = UserProfile.MEMBER if invitation is not None else UserProfile.COLLABORATEUR
    profile.nom_artiste = prenom
    profile.village = village
    if coords:
        profile.lat, profile.lon = coords
    profile.onboarding_etape = 0
    if invitation is not None:
        profile.parrain = invitation.parrain
        profile.entente_acceptee_le = timezone.now()
    profile.save()

    # L'inscription seule n'est jamais une autorisation de publication :
    # seule la case explicitement cochée par la personne crée la preuve de consentement.
    if consentement_pub:
        enregistrer_consentement_publication(user, accorde=True, source=source_consentement)
    return user, profile


def coordonnees_village(village):
    """Géolocalisation douce à l'échelle du village (référentiel hors-ligne d'abord, zéro blocage)."""
    if not village:
        return None
    try:
        return centroide_village_connu(village) or resoudre_coordonnees_village(village)
    except Exception:
        return None


def _provisionner_nextcloud(user, profile, prenom, courriel, parrain_nom="",
                            nc_externe_url="", nc_externe_token=""):
    """Crée le compte Nextcloud + la voûte. Ne bloque jamais l'inscription.

    Deux chemins (audit Steve, 21/12/26) :
    - Sans nc_externe_url : crée un compte sur l'atelier (défaut).
    - Avec nc_externe_url + nc_externe_token : branche le serveur existant du pionnier.
    """
    from config.nextcloud import creer_utilisateur, VouteAdapter

    if nc_externe_url and nc_externe_token:
        profile.nc_username = user.username
        profile.nc_externe_url = nc_externe_url
        profile.nc_externe_token_clair = nc_externe_token
        profile.nc_server = nc_externe_url.split("//")[-1].split("/")[0]
        profile.save(update_fields=["nc_username", "nc_externe_url", "nc_externe_token", "nc_server"])
    else:
        nc_password = secrets.token_urlsafe(32)
        ok, msg = creer_utilisateur(
            username=user.username, password=nc_password,
            display_name=prenom or user.username, email=courriel,
        )
        if not ok:
            deja = "already" in msg.lower() or "exist" in msg.lower()
            if not deja:
                logger.warning("Provisionnement NC échoué pour %s : %s", user.username, msg)
                return
        profile.nc_username = user.username
        profile.nc_server = "atelier.neovillage.org"
        profile.save(update_fields=["nc_username", "nc_server"])

    adapter = VouteAdapter(profile)
    if profile.is_collaborateur():
        voute_ok = adapter.creer_structure_collaborateur(
            prenom=prenom or user.username, parrain=parrain_nom)
    else:
        voute_ok = adapter.creer_structure(prenom=prenom or user.username)

    if voute_ok:
        profile.voute_initialisee = True
        profile.save(update_fields=["voute_initialisee"])


def inscription(request, jeton=None):
    """Crée un compte gratuit dans NeoVillage (autonome ou via lien d'invitation)."""
    jeton_brut = (jeton or request.GET.get("invitation") or request.POST.get("invitation") or "").strip()
    inv = None
    parrain_nom = ""
    parrain_village = ""
    parrain_photo_url = ""
    parrain_mot = ""

    if jeton_brut:
        inv = get_object_or_404(
            Invitation.objects.select_related("parrain", "parrain__profile"),
            jeton=jeton_brut,
        )
        parrain_nom = nom_public_utilisateur(inv.parrain)
        parrain_profil = getattr(inv.parrain, "profile", None)
        parrain_village = (parrain_profil.village or "").strip() if parrain_profil else ""
        parrain_photo_url = parrain_profil.photo.url if (parrain_profil and parrain_profil.photo) else ""
        parrain_mot = (inv.mot_accueil or "").strip()

        if inv.utilisee_par_id:
            if request.user.is_authenticated and request.user.pk == inv.utilisee_par_id:
                return redirect("/profil/")
            return render(
                request,
                "inscription.html",
                {
                    "invitation": inv,
                    "parrain_nom": parrain_nom,
                    "parrain_village": parrain_village,
                    "deja_utilisee": True,
                },
                status=410,
            )
        if request.user.is_authenticated:
            return render(
                request,
                "inscription.html",
                {
                    "invitation": inv,
                    "parrain_nom": parrain_nom,
                    "parrain_village": parrain_village,
                    "deja_connecte": nom_public_utilisateur(request.user),
                },
                status=409,
            )
    elif request.user.is_authenticated:
        return redirect("/profil/")

    valeurs = {
        "prenom": inv.prenom if inv else "",
        "nom_complet": inv.nom_complet if inv else "",
        "village": inv.village if inv else "",
        "courriel": inv.courriel if inv else "",
        "consentement_publication": False,
    }
    visages_village, nb_villages, citation_accueil, citation_auteur = _visages_accueil_inscription()
    mots_cercle = (
        list(inv.mots_accueil.select_related("auteur", "auteur__profile").order_by("created"))
        if inv is not None else []
    )
    ctx = {
        "invitation": inv,
        "parrain_nom": parrain_nom,
        "parrain_village": parrain_village,
        "parrain_photo_url": parrain_photo_url,
        "parrain_mot": parrain_mot,
        "mots_cercle": mots_cercle,
        "visages_village": visages_village,
        "nb_villages": nb_villages,
        "citation_accueil": citation_accueil,
        "citation_auteur": citation_auteur,
        "valeurs": valeurs,
        "consentement_texte": CONSENTEMENT_PUBLICATION_TEXTE,
        "consentement_version": CONSENTEMENT_PUBLICATION_VERSION,
    }

    if request.method != "POST":
        return render(request, "inscription.html", ctx)

    prenom = request.POST.get("prenom", "").strip()[:60]
    nom_complet = request.POST.get("nom_complet", "").strip()[:120]
    village = request.POST.get("village", "").strip()[:100]
    courriel = request.POST.get("courriel", "").strip()[:254]
    password = request.POST.get("password", "")
    consentement_pub = request.POST.get("consentement_publication") == "1"
    serveur_propre = request.POST.get("serveur_propre") == "1"
    nc_externe_url = request.POST.get("nc_externe_url", "").strip().rstrip("/")[:255] if serveur_propre else ""
    nc_externe_token = request.POST.get("nc_externe_token", "").strip()[:500] if serveur_propre else ""
    valeurs.update(
        prenom=prenom,
        nom_complet=nom_complet,
        village=village,
        courriel=courriel,
        consentement_publication=consentement_pub,
        serveur_propre=serveur_propre,
        nc_externe_url=nc_externe_url,
    )

    def err(msg, status=200):
        return render(request, "inscription.html", {**ctx, "erreur": msg}, status=status)

    if not prenom:
        return err("Ton prénom est obligatoire.")
    if not courriel:
        return err("Ton adresse courriel est obligatoire.")
    try:
        validate_email(courriel)
    except ValidationError:
        return err("Cette adresse courriel ne semble pas valide.")
    if password and len(password) < 10:
        return err("Choisis un mot de passe d'au moins 10 caractères (ou laisse vide pour te connecter par courriel).")
    if User.objects.filter(email__iexact=courriel).exists():
        return err("Ce courriel est déjà lié à un compte. Connecte-toi par courriel ou avec ton mot de passe.")

    coords = coordonnees_village(village)

    with transaction.atomic():
        inv_verrou = None
        if inv is not None:
            inv_verrou = (
                Invitation.objects.select_for_update()
                .select_related("parrain")
                .filter(pk=inv.pk)
                .first()
            )
            if inv_verrou is None or inv_verrou.utilisee_par_id:
                return render(
                    request,
                    "inscription.html",
                    {**ctx, "deja_utilisee": True},
                    status=410,
                )

        user, profile = creer_membre(
            prenom, courriel, nom_complet=nom_complet, village=village, password=password,
            coords=coords, invitation=inv_verrou, consentement_pub=consentement_pub,
        )
        username = user.username

        if inv_verrou is not None:
            from django.core.files.base import ContentFile
            from .models import Vouch

            inv_verrou.utilisee_par = user
            inv_verrou.utilisee_le = timezone.now()
            inv_verrou.save(update_fields=["utilisee_par", "utilisee_le"])
            Notification.objects.create(
                user=inv_verrou.parrain,
                type=Notification.NOUVEAU_PIONNIER,
                texte=f"{prenom} a rejoint NeoVillage grâce à ton invitation !",
                lien=f"/p/{username}/",
            )

            # Convertir les signatures du Cercle d'accueil (« Ils t'attendaient ») en Vouch vivants
            mots_a_convertir = list(inv_verrou.mots_accueil.select_related("auteur", "auteur__profile"))
            auteurs_convertis = set()
            for mot in mots_a_convertir:
                if mot.auteur_id == user.pk:
                    continue
                auteurs_convertis.add(mot.auteur_id)
                vouch, _ = Vouch.objects.get_or_create(
                    source=mot.auteur,
                    cible=user,
                    defaults={
                        "lien": mot.lien,
                        "message": mot.message,
                        "mots_cles": list(mot.mots_cles or []),
                    },
                )
                for champ_media in ("audio", "video", "thumbnail"):
                    f_src = getattr(mot, champ_media, None)
                    if f_src and getattr(f_src, "name", ""):
                        try:
                            with f_src.open("rb") as fp:
                                getattr(vouch, champ_media).save(
                                    os.path.basename(f_src.name),
                                    ContentFile(fp.read()),
                                    save=False,
                                )
                        except Exception:
                            logger.warning("Copie média cercle -> vouch impossible (%s)", champ_media)
                vouch.save()
                if mot.auteur_id != inv_verrou.parrain_id:
                    Notification.objects.create(
                        user=mot.auteur,
                        type=Notification.CERCLE_ACCUEIL,
                        texte=f"{prenom} vient d'entrer au Néovillage ! Va lui dire bonjour sur son portrait.",
                        lien=f"/p/{username}/",
                    )

            # Si le parrain a laissé un mot d'accueil sans signer séparément le cercle, le convertir aussi
            if inv_verrou.mot_accueil and inv_verrou.parrain_id not in auteurs_convertis:
                Vouch.objects.get_or_create(
                    source=inv_verrou.parrain,
                    cible=user,
                    defaults={
                        "lien": "Parrain / marraine",
                        "message": inv_verrou.mot_accueil,
                    },
                )

    _provisionner_nextcloud(user, profile, prenom, courriel,
                            parrain_nom=parrain_nom if inv else "",
                            nc_externe_url=nc_externe_url,
                            nc_externe_token=nc_externe_token)

    auth_login(request, user, backend="accounts.auth.NomOuCourrielBackend")
    flash.success(request, f"Bienvenue au Néovillage, {prenom} ✦ Ajoute ta photo et Alma t'accompagne pour bâtir ton profil.")
    return redirect("/accueil-alma/")
