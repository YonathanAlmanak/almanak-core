"""
Chantier collaborateur (30/11/26) — invités sans Bidoo.

- /inviter/                              : un pionnier génère un lien (il devient le parrain)
- /rejoindre/collaborateur/<jeton>/      : le collaborateur crée son compte
- /bienvenue-collaborateur/              : l'accueil d'Alma, les trois portes
- /parvis/ et /parvis/<slug>/            : salons de groupe (Le Parvis ouvert à tous)
- /offre/                                : son offre culturelle structurée
- /offre/<pk>/approuver/                 : relecture par le parrain ou un éditeur, jusqu'au vouch (Q727)
- /revue/contributions/                  : la pile de l'éditeur, vers neovillage.org (Q728)
- /api/contributions/                    : les contributions gardées, pour neovillage.org
"""
import logging
import os
import re
import secrets
from datetime import date, timedelta

from django.contrib import messages as flash
from django.contrib.auth import login as auth_login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import transaction
from django.db.models import F
from django.http import FileResponse, Http404, HttpResponseForbidden, JsonResponse
from django.views.decorators.http import require_POST
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from . import images, medias, medias_prives
from .decorators import role_required
from .voute_depots import copier_en_arriere_plan
from .models import (FichierDepot, Invitation, MessageSalon, MotAccueilInvitation,
                     Notification, OffreCulturelle, Salon, UserProfile)

logger = logging.getLogger(__name__)


def _nom(user):
    profile = UserProfile.objects.filter(user=user).first()
    return (profile.nom_artiste if profile and profile.nom_artiste else "") or user.first_name or user.username


# ── Invitation & chaîne de parrainage ─────────────────────────────────────────


def _noeud_utilisateur(user):
    profile = getattr(user, "profile", None)
    if profile is None:
        profile = UserProfile.objects.filter(user=user).only("nom_artiste", "village").first()
    nom = (profile.nom_artiste.strip() if profile and profile.nom_artiste else "") or (
        user.first_name.strip() if user.first_name else user.username
    )
    village = (profile.village or "").strip() if profile else ""
    return {"nom": nom, "village": village, "username": user.username, "inscrit": True}


def construire_chaine_parrainage(racine_user, *, request=None, viewer=None, profondeur_max=3):
    """Construit l'arbre de parrainage depuis ``racine_user`` (profondeur max 3, sans cycle).

    Expose uniquement les informations publiques (prénom, village, statut, lien profil).
    Les liens d'invitation en attente ne sont exposés qu'au créateur de l'invitation.
    """
    visites = {racine_user.pk}
    est_viewer = viewer is not None and viewer.pk == racine_user.pk

    def _enfants(user, niveau):
        if niveau > profondeur_max:
            return []
        resultats = []
        inscrits_vus = set()

        # 1) Membres inscrits parrainés par `user` (source de vérité : UserProfile.parrain)
        filleuls = (
            UserProfile.objects.filter(parrain=user)
            .select_related("user")
            .order_by("user__date_joined", "pk")
        )
        for prof in filleuls:
            uid = prof.user_id
            if uid in visites or uid in inscrits_vus:
                continue
            inscrits_vus.add(uid)
            visites.add(uid)
            noeud = _noeud_utilisateur(prof.user)
            noeud["niveau"] = niveau
            noeud["enfants"] = _enfants(prof.user, niveau + 1)
            resultats.append(noeud)

        # 2) Invitations en attente (aucun doublon avec un utilisateur déjà inscrit)
        en_attente = (
            Invitation.objects.filter(parrain=user, utilisee_par__isnull=True)
            .prefetch_related("mots_accueil")
            .order_by("-created")
        )
        peut_voir_lien = viewer is not None and viewer.pk == user.pk
        for inv in en_attente:
            entree = {
                "nom": inv.prenom,
                "village": (inv.village or "").strip(),
                "username": "",
                "inscrit": False,
                "niveau": niveau,
                "inv_pk": inv.pk,
                "created": inv.created,
                "lien": inv.lien_inscription(request) if peut_voir_lien else "",
                "lien_cercle": inv.lien_cercle(request) if peut_voir_lien else "",
                "nb_mots_cercle": inv.mots_accueil.count(),
                "enfants": [],
            }
            resultats.append(entree)
        return resultats

    racine = _noeud_utilisateur(racine_user)
    racine["niveau"] = 0
    racine["est_moi"] = est_viewer
    racine["enfants"] = _enfants(racine_user, 1)
    return racine


@login_required
def inviter(request):
    from django.core.exceptions import ValidationError as _ValidationError
    from django.core.validators import validate_email as _validate_email

    if request.method == "POST":
        prenom = request.POST.get("prenom", "").strip()[:60]
        nom_complet = request.POST.get("nom_complet", "").strip()[:120]
        village = request.POST.get("village", "").strip()[:100]
        courriel = request.POST.get("courriel", "").strip()[:254]
        mot_accueil = " ".join(request.POST.get("mot_accueil", "").split())[:240]
        if not prenom:
            flash.error(request, "Le prénom de la personne invitée est requis.")
        else:
            courriel_valide = True
            if courriel:
                try:
                    _validate_email(courriel)
                except _ValidationError:
                    courriel_valide = False
                    flash.error(request, "Cette adresse courriel ne semble pas valide.")
            if courriel_valide:
                inv = Invitation.objects.create(
                    parrain=request.user,
                    prenom=prenom,
                    nom_complet=nom_complet,
                    village=village,
                    courriel=courriel,
                    mot_accueil=mot_accueil,
                )
                flash.success(
                    request,
                    f"Invitation créée pour {prenom} ✦ Partage-lui son lien personnel.",
                )
                return redirect(f"/inviter/?nouveau={inv.pk}")

    invitations = list(
        Invitation.objects.filter(parrain=request.user)
        .select_related("utilisee_par", "utilisee_par__profile")
        .prefetch_related("mots_accueil")
    )
    for inv in invitations:
        inv.lien_courant = inv.lien_inscription(request)
        inv.lien_cercle_courant = inv.lien_cercle(request)
        inv.nb_mots_cercle = inv.mots_accueil.count()

    nouveau = request.GET.get("nouveau")
    nouveau_pk = int(nouveau) if nouveau and nouveau.isdigit() else None
    nouvelle_inv = next((i for i in invitations if i.pk == nouveau_pk), None)

    profil_courant = UserProfile.objects.filter(user=request.user).select_related("parrain", "parrain__profile").first()
    mon_parrain = (
        _noeud_utilisateur(profil_courant.parrain)
        if profil_courant and profil_courant.parrain and profil_courant.parrain_id != request.user.pk
        else None
    )
    chaine = construire_chaine_parrainage(request.user, request=request, viewer=request.user, profondeur_max=3)

    return render(request, "inviter.html", {
        "invitations": invitations,
        "nouveau": nouveau_pk,
        "nouvelle_inv": nouvelle_inv,
        "mon_parrain": mon_parrain,
        "chaine": chaine,
    })


@login_required
def cercle_accueil(request, jeton):
    """Cercle d'accueil pré-inscription (« Ils t'attendaient ») : des proches co-signent une invitation."""
    from .toile import LIENS_RECONNAISSANCE, QUALITES_RECONNAISSANCE, parser_mots_cles

    inv = get_object_or_404(
        Invitation.objects.select_related("parrain", "parrain__profile", "utilisee_par"),
        jeton=jeton,
    )
    if inv.utilisee_par_id:
        return render(request, "cercle_accueil.html", {
            "invitation": inv,
            "parrain_nom": _nom(inv.parrain),
            "deja_arrive": True,
            "lien_portrait": f"/p/{inv.utilisee_par.username}/#reconnaitre",
        })

    mon_mot = MotAccueilInvitation.objects.filter(invitation=inv, auteur=request.user).first()
    erreur = ""

    if request.method == "POST":
        lien = (request.POST.get("lien") or "").strip()[:80]
        message = (request.POST.get("message") or "").strip()[:360]
        mots_cles = parser_mots_cles(request.POST.get("mots_cles"), max_items=5)
        fichier_video = request.FILES.get("video")
        fichier_audio = request.FILES.get("audio")
        fichier_thumb = request.FILES.get("thumbnail")

        if not (message or fichier_video or fichier_audio or (mon_mot and (mon_mot.video or mon_mot.audio))):
            erreur = f"Laisse au moins un petit mot, un vocal ou une courte vidéo pour {inv.prenom}."
        else:
            video_propre = None
            audio_propre = None
            thumb_propre = None
            try:
                if fichier_video:
                    video_propre, erreur = medias.preparer_video(fichier_video)
                if not erreur and fichier_audio:
                    audio_propre, erreur = medias.preparer_audio(fichier_audio)
                if not erreur and fichier_thumb:
                    thumb_propre = medias.vignette_propre(fichier_thumb)

                if not erreur:
                    mot_obj, cree = MotAccueilInvitation.objects.get_or_create(
                        invitation=inv,
                        auteur=request.user,
                    )
                    mot_obj.lien = lien
                    mot_obj.message = message
                    mot_obj.mots_cles = mots_cles
                    if video_propre is not None:
                        mot_obj.video.save(video_propre.name, video_propre, save=False)
                        if mot_obj.audio:
                            mot_obj.audio = ""
                    elif audio_propre is not None:
                        mot_obj.audio.save(audio_propre.name, audio_propre, save=False)
                        if mot_obj.video:
                            mot_obj.video = ""
                    if thumb_propre is not None:
                        mot_obj.thumbnail.save(thumb_propre.name, thumb_propre, save=False)
                    mot_obj.save()

                    if cree and request.user.pk != inv.parrain_id:
                        Notification.objects.create(
                            user=inv.parrain,
                            type=Notification.CERCLE_ACCUEIL,
                            texte=f"{_nom(request.user)} a rejoint le cercle d'accueil pour {inv.prenom} !",
                            lien=f"/inviter/cercle/{inv.jeton}/",
                        )
                    flash.success(
                        request,
                        f"Merci ! Ton accueil attend {inv.prenom} sur son invitation ✦",
                    )
                    return redirect(f"/inviter/cercle/{inv.jeton}/")
            finally:
                if video_propre is not None:
                    video_propre.nettoyer()
                if audio_propre is not None:
                    audio_propre.nettoyer()

    mots_existants = list(
        inv.mots_accueil.select_related("auteur", "auteur__profile").order_by("created")
    )
    return render(request, "cercle_accueil.html", {
        "invitation": inv,
        "parrain_nom": _nom(inv.parrain),
        "mots_existants": mots_existants,
        "mon_mot": mon_mot,
        "erreur": erreur,
        "lien_cercle": inv.lien_cercle(request),
        "lien_inscription": inv.lien_inscription(request) if request.user.pk == inv.parrain_id else "",
        "qualites_reconnaissance": QUALITES_RECONNAISSANCE,
        "liens_reconnaissance": LIENS_RECONNAISSANCE,
    })


def cercle_accueil_media(request, jeton, pk, kind):
    """Diffuse de façon sûre un média (audio/vidéo/vignette) du Cercle d'accueil."""
    mot = get_object_or_404(
        MotAccueilInvitation.objects.select_related("invitation", "auteur"),
        pk=pk,
        invitation__jeton=jeton,
    )
    return medias_prives.servir_media_cercle_accueil(request, mot, kind)


def rejoindre_collaborateur(request, jeton):
    inv = get_object_or_404(Invitation.objects.select_related("parrain"), jeton=jeton)
    ctx = {"invitation": inv, "parrain_nom": _nom(inv.parrain), "email": inv.courriel}

    if inv.utilisee_par_id:
        # Double envoi du formulaire : la personne vient d'entrer, on la mène à son accueil (test du 30/11/26).
        if request.user.is_authenticated and request.user.pk == inv.utilisee_par_id:
            return redirect("/bienvenue-collaborateur/")
        return render(request, "rejoindre_collaborateur.html",
                      {**ctx, "deja_utilisee": True}, status=410)
    if request.user.is_authenticated:
        # Quelqu'un est déjà connecté dans ce navigateur (souvent le parrain qui teste) :
        # s'inscrire remplacerait sa session sans prévenir.
        return render(request, "rejoindre_collaborateur.html",
                      {**ctx, "deja_connecte": _nom(request.user)}, status=409)
    if request.method == "GET":
        return render(request, "rejoindre_collaborateur.html", ctx)

    username = request.POST.get("username", "").strip()
    password = request.POST.get("password", "").strip()
    email = request.POST.get("email", "").strip()
    ctx.update({"username": username, "email": email})

    def err(msg):
        return render(request, "rejoindre_collaborateur.html", {**ctx, "erreur": msg})

    if request.POST.get("entente") != "on":
        return err("Pour entrer, il faut accepter l'Entente de collaboration.")
    if not re.match(r"^[a-zA-Z0-9_\-]{3,30}$", username):
        return err("Nom d'utilisateur : 3 à 30 caractères, lettres, chiffres, tirets et underscores.")
    if len(password) < 10:
        return err("Le mot de passe doit avoir au moins 10 caractères.")
    if not email:
        return err("Le courriel est requis : c'est ce qui te permet de récupérer ton mot de passe.")
    if User.objects.filter(username__iexact=username).exists():
        return err("Ce nom d'utilisateur est déjà pris.")
    if User.objects.filter(email__iexact=email).exists():
        return err("Ce courriel est déjà lié à un compte. Connecte-toi, ou utilise « Mot de passe oublié ? ».")

    # Compte Nextcloud (pour sa voûte) — même séquence que /rejoindre/.
    from config.urls import _nc_creer_utilisateur
    ok, msg = _nc_creer_utilisateur(username=username, password=secrets.token_urlsafe(32),
                                    display_name=inv.prenom or username, email=email)
    if not ok:
        if "already" in msg.lower() or "exist" in msg.lower():
            return err("Ce nom d'utilisateur est déjà pris.")
        return err(f"Erreur lors de la création du compte : {msg}")

    user = User.objects.create_user(username=username, email=email, password=password,
                                    first_name=inv.prenom or username)
    profile, _ = UserProfile.objects.get_or_create(user=user)
    profile.role = UserProfile.COLLABORATEUR
    profile.parrain = inv.parrain
    profile.entente_acceptee_le = timezone.now()
    profile.nc_username = username
    profile.nc_server = "atelier.neovillage.org"
    profile.save()

    inv.utilisee_par = user
    inv.utilisee_le = timezone.now()
    inv.save(update_fields=["utilisee_par", "utilisee_le"])

    from config.nextcloud import VouteAdapter
    if VouteAdapter(profile).creer_structure_collaborateur(prenom=inv.prenom,
                                                           parrain=_nom(inv.parrain)):
        profile.voute_initialisee = True
        profile.save(update_fields=["voute_initialisee"])

    Notification.objects.create(
        user=inv.parrain, type=Notification.NOUVEAU_PIONNIER,
        texte=f"{inv.prenom} a accepté ton invitation : bienvenue à ton collaborateur !",
        lien=f"/p/{username}/",
    )
    from config.twenty import synchroniser_pionnier, EN_COURS
    synchroniser_pionnier(user, EN_COURS)

    auth_login(request, user, backend="accounts.auth.NomOuCourrielBackend")
    return redirect("/bienvenue-collaborateur/")


@login_required
def bienvenue_collaborateur(request):
    profile = UserProfile.objects.get_or_create(user=request.user)[0]
    return render(request, "bienvenue_collaborateur.html", {
        "profile": profile,
        "parrain_nom": _nom(profile.parrain) if profile.parrain else "",
    })


# ── Salons (Le Parvis) ───────────────────────────────────────────────────────

TALK_PIONNIER_ROOM = "b5zpbo3j"
TALK_NC_BASE = "https://atelier.neovillage.org"


@login_required
def salon(request, slug="parvis"):
    le_salon = get_object_or_404(Salon, slug=slug)
    if not le_salon.ouvert_a(request.user):
        return HttpResponseForbidden("Ce salon est réservé aux pionniers.")
    if request.method == "POST":
        corps = request.POST.get("corps", "").strip()
        if corps and len(corps) <= 2000:
            MessageSalon.objects.create(salon=le_salon, auteur=request.user, corps=corps)
        return redirect(request.path)
    fil = list(le_salon.messages_salon.select_related("auteur__profile").order_by("-created")[:100])
    fil.reverse()
    salons = [s for s in Salon.objects.order_by("id") if s.ouvert_a(request.user)]

    profil_moi = UserProfile.objects.filter(user=request.user).first()
    est_collaborateur = bool(profil_moi and profil_moi.is_collaborateur())

    # Présence des membres du village (selon le niveau d'accès du salon)
    membres_qs = UserProfile.objects.filter(user__is_active=True).select_related("user")
    if le_salon.acces == Salon.PIONNIERS:
        membres_qs = membres_qs.exclude(role=UserProfile.COLLABORATEUR)
    membres_qs = membres_qs.order_by(F("user__last_login").desc(nulls_last=True), "-user__date_joined")
    nb_membres = membres_qs.count()
    seuil_recent = timezone.now() - timedelta(days=7)
    membres_salon = []
    for p in membres_qs[:60]:
        u = p.user
        nom = (p.nom_artiste or "").strip() or (u.first_name or "").strip() or u.username
        membres_salon.append({
            "nom": nom,
            "username": u.username,
            "village": (p.village or "").strip(),
            "photo_url": p.photo.url if p.photo else "",
            "est_collab": p.role == UserProfile.COLLABORATEUR,
            "est_moi": u.pk == request.user.pk,
            "recent": bool(u.last_login and u.last_login >= seuil_recent),
        })

    # Pont Salon Talk Nextcloud (strictement réservé aux pionniers / admins, jamais aux collaborateurs)
    talk_room_lien = ""
    talk_messages = None
    talk_token = le_salon.talk_token or (TALK_PIONNIER_ROOM if le_salon.slug == "parvis" else "")
    if not est_collaborateur and talk_token:
        talk_room_lien = f"{TALK_NC_BASE}/call/{talk_token}"
        try:
            from config.nextcloud import configured as nc_configured, nouvelles_groupe
            if nc_configured():
                cle_cache = f"parvis_talk_{talk_token}"
                talk_messages = cache.get(cle_cache)
                if talk_messages is None:
                    talk_messages = nouvelles_groupe(talk_token, limit=6) or []
                    cache.set(cle_cache, talk_messages, 60)
        except Exception:
            talk_messages = []

    return render(
        request,
        "parvis.html",
        {
            "salon": le_salon,
            "fil": fil,
            "salons": salons,
            "membres_salon": membres_salon,
            "nb_membres": nb_membres,
            "talk_room_lien": talk_room_lien,
            "talk_messages": talk_messages,
            "est_collaborateur": est_collaborateur,
        },
    )


def derniers_messages_parvis(limite=4):
    parvis = Salon.objects.filter(slug="parvis").first()
    if not parvis:
        return []
    msgs = list(parvis.messages_salon.select_related("auteur__profile").order_by("-created")[:limite])
    msgs.reverse()
    return msgs


# ── Offre culturelle ─────────────────────────────────────────────────────────

@login_required
def offre(request):
    offres = OffreCulturelle.objects.filter(user=request.user)
    a_modifier = None
    pk = request.GET.get("id") or request.POST.get("id")
    if pk and str(pk).isdigit():
        a_modifier = offres.filter(pk=int(pk)).first()

    if request.method == "POST":
        titre = request.POST.get("titre", "").strip()[:150]
        if not titre:
            flash.error(request, "Donne un titre à ton offre.")
            return redirect("/offre/")
        o = a_modifier or OffreCulturelle(user=request.user)
        o.titre = titre
        type_ = request.POST.get("type", "autre")
        o.type = type_ if type_ in dict(OffreCulturelle.TYPES) else "autre"
        o.description = request.POST.get("description", "").strip()[:20000]
        o.lieu = request.POST.get("lieu", "").strip()[:150]
        try:
            o.date = date.fromisoformat(request.POST.get("date", "")) if request.POST.get("date") else None
        except ValueError:
            o.date = None
        o.publie = request.POST.get("publie") == "on"
        profile = UserProfile.objects.get_or_create(user=request.user)[0]
        autonome = profile.est_autonome()
        if not autonome:
            o.relue = False  # toute modification est relue tant qu'il n'a pas de vouch (Q727)
        # Rien ne paraît sur neovillage.org sans le oui de l'éditeur : un contenu modifié se redécide.
        o.statut_curation = OffreCulturelle.A_TRIER
        o.titre_suggere = ""
        image = request.FILES.get("image")
        image_propre = None
        if image:
            image_propre, erreur = images.preparer_image(image, max_mo=5)
            if erreur:
                flash.error(request, erreur)
                return redirect(f"/offre/?id={a_modifier.pk}" if a_modifier else "/offre/")
        try:
            if image_propre is not None:
                images.remplacer_image_champ(o, "image", image_propre)
            else:
                o.save()
        except Exception:
            logger.exception("Erreur lors de la sauvegarde de l'offre")
            flash.error(request, "Erreur lors de la sauvegarde de l'offre.")
            return redirect(f"/offre/?id={a_modifier.pk}" if a_modifier else "/offre/")
        copier_en_arriere_plan(o.pk)
        if o.publie and not autonome:
            _avertir_parrain(profile, o)
            flash.success(request, "Offre enregistrée. Ton parrain la relit avant qu'elle paraisse sur ton Portrait.")
        else:
            flash.success(request, "Offre enregistrée." + (" Elle paraît sur ton Portrait." if o.publie else ""))
        return redirect("/offre/")

    return render(request, "offre.html", {
        "offres": offres, "a_modifier": a_modifier, "types": OffreCulturelle.TYPES,
    })


# ── Dépôt en un geste (30/11/26) ─────────────────────────────────────────────

EXTENSIONS_DEPOT = (".jpg", ".jpeg", ".png", ".webp", ".pdf", ".docx", ".odt", ".txt", ".md",
                    ".mp3", ".m4a")
MAX_PHOTOS = 4  # Yonathan, 30/11/26 : 3 ou 4 au plus avec un texte
MAX_FICHIERS = 8
MAX_DEPOT = 9 * 1024 * 1024  # le serveur web refuse au-delà de 10 Mo par envoi


def _avertir_parrain(profile, offre):
    if profile.parrain_id:
        Notification.objects.create(
            user_id=profile.parrain_id, type=Notification.NOUVEAU_PIONNIER,
            texte=f"{_nom(profile.user)} a déposé « {offre.titre} ». À relire."[:255],
            lien=f"/depot/{offre.pk}/",
        )


@require_POST
@login_required
def deposer(request):
    """Texte, fichiers ou les deux. Aucun autre champ n'est obligatoire."""
    texte = request.POST.get("texte", "").strip()
    titre = request.POST.get("titre", "").strip()[:150]
    fichiers = request.FILES.getlist("fichiers")

    erreur = None
    if not texte and not fichiers:
        erreur = "Écris un texte ou choisis un fichier à déposer."
    elif len(texte) > 20000:
        erreur = "Ton texte est très long (20 000 caractères au plus) : dépose-le plutôt en fichier."
    elif sum(os.path.splitext(f.name)[1].lower() in (".jpg", ".jpeg", ".png", ".webp")
             for f in fichiers) > MAX_PHOTOS:
        erreur = f"{MAX_PHOTOS} photos au plus par dépôt. Garde tes meilleures !"
    elif len(fichiers) > MAX_FICHIERS:
        erreur = f"{MAX_FICHIERS} fichiers au plus par dépôt."
    elif sum(f.size for f in fichiers) > MAX_DEPOT:
        erreur = "C'est trop lourd pour un seul envoi (9 Mo au plus). Fais-le en deux dépôts."
    else:
        refuses = [f.name for f in fichiers
                   if os.path.splitext(f.name)[1].lower() not in EXTENSIONS_DEPOT]
        if refuses:
            erreur = f"Format non accepté : {', '.join(refuses)}."
    if erreur:
        # Le texte écrit n'est jamais perdu : on le remet dans la case.
        request.session["depot_brouillon"] = {"titre": titre, "texte": texte[:20000]}
        flash.error(request, erreur)
        return redirect("/profil/#depot")

    if not titre:
        source = texte.splitlines()[0] if texte else os.path.splitext(fichiers[0].name)[0]
        titre = source.strip()[:80] or "Sans titre"

    profile = UserProfile.objects.get_or_create(user=request.user)[0]
    with transaction.atomic():
        o = OffreCulturelle.objects.create(user=request.user, titre=titre, description=texte, publie=True)
        for f in fichiers:
            FichierDepot.objects.create(offre=o, fichier=f, nom=os.path.basename(f.name)[:200])
    copier_en_arriere_plan(o.pk)
    request.session.pop("depot_brouillon", None)

    if profile.est_autonome():
        flash.success(request, f"C'est déposé : « {titre} » paraît sur ton Portrait.")
    else:
        _avertir_parrain(profile, o)
        relecteur = _nom(profile.parrain) if profile.parrain else "l'équipe"
        flash.success(request, f"C'est bien reçu : « {titre} ». {relecteur} le relit avant qu'il paraisse.")
    return redirect("/profil/#depot")


@require_POST
@login_required
def retirer_depot(request, pk):
    """La personne retire son dépôt de la vue publique ; rien n'est effacé."""
    o = get_object_or_404(OffreCulturelle, pk=pk, user=request.user)
    o.publie = False
    o.relue = False
    o.save(update_fields=["publie", "relue"])
    copier_en_arriere_plan(o.pk)
    flash.success(request, f"« {o.titre} » est retiré : personne d'autre que toi ne le voit.")
    return redirect("/profil/#depot")


def fichier_depot(request, pk):
    f = get_object_or_404(FichierDepot.objects.select_related("offre__user"), pk=pk)
    o, u = f.offre, request.user
    permis = o.visible_sur_portrait() or (u.is_authenticated and (
        u.pk == o.user_id or (o.publie and _peut_relire(u, o))))
    if not permis:
        raise Http404
    r = FileResponse(f.fichier.open("rb"), as_attachment=not f.est_image(), filename=f.nom)
    r["X-Content-Type-Options"] = "nosniff"
    r["Cache-Control"] = "private, no-store"
    return r


# ── Widget « Mes collaborateurs » ────────────────────────────────────────────

def mes_collaborateurs(user):
    """Pour le parrain : ses collaborateurs (actifs) et ses invitations en attente."""
    filleuls = []
    for p in UserProfile.objects.filter(parrain=user, role=UserProfile.COLLABORATEUR).select_related("user"):
        filleuls.append({
            "profile": p,
            "nom": p.nom_artiste or p.user.first_name or p.user.username,
            "portrait_rempli": bool(p.photo and p.bio_courte and p.village),
            "pret_bidoo": p.pourcentage_profil() == 100 and p.user.offres.exists(),
        })
    en_attente = Invitation.objects.filter(parrain=user, utilisee_par__isnull=True)
    return {"filleuls": filleuls, "en_attente": en_attente}


# ── Relecture jusqu'au vouch (Q727) ──────────────────────────────────────────

def _peut_relire(user, offre):
    profile = UserProfile.objects.filter(user=user).first()
    if profile and profile.is_editeur():
        return True
    auteur = UserProfile.objects.filter(user=offre.user).first()
    return bool(auteur and auteur.parrain_id == user.pk)


@require_POST
@login_required
def approuver_offre(request, pk):
    o = get_object_or_404(OffreCulturelle, pk=pk)
    if not o.publie or not _peut_relire(request.user, o):
        return redirect("/profil/")
    _publier_sur_portrait(o)
    retour = request.POST.get("retour", f"/depot/{o.pk}/")
    return redirect(retour if retour.startswith("/") and not retour.startswith("//") else "/profil/")


def _publier_sur_portrait(o):
    if o.relue:
        return
    o.relue = True
    o.save(update_fields=["relue"])
    copier_en_arriere_plan(o.pk)
    Notification.objects.create(
        user=o.user, type=Notification.NOUVEAU_PIONNIER,
        texte=f"« {o.titre} » a été relu : il paraît sur ton Portrait."[:255],
        lien=f"/depot/{o.pk}/",
    )


def depot_page(request, pk):
    """Le dépôt comme page autonome, prête à publier. Publique seulement une fois approuvée."""
    o = get_object_or_404(OffreCulturelle.objects.select_related("user"), pk=pk)
    u = request.user
    public = o.visible_sur_portrait()
    est_moi = u.is_authenticated and u.pk == o.user_id
    relecteur = u.is_authenticated and not est_moi and _peut_relire(u, o)
    if not (public or est_moi or (relecteur and o.publie)):
        raise Http404
    profil = UserProfile.objects.get_or_create(user=o.user)[0]
    moi = UserProfile.objects.filter(user=u).first() if u.is_authenticated else None
    fichiers = list(o.fichiers.all())
    photos = [f for f in fichiers if f.est_image()]
    r = render(request, "depot_page.html", {
        "o": o, "profil": profil, "auteur_nom": _nom(o.user), "corps": o.corps(), "public": public,
        "est_moi": est_moi, "relecteur": relecteur, "editeur": bool(moi and moi.is_editeur()),
        "photos": photos, "autres_photos": photos if o.image else photos[1:],
        "documents": [f for f in fichiers if not f.est_image()],
        "racine": request.build_absolute_uri("/").rstrip("/"),
    })
    r["Cache-Control"] = "private, no-store"
    return r


@require_POST
@login_required
def depot_decider(request, pk):
    """Deux décisions séparées : le Portrait (parrain ou éditeur) et neovillage.org (éditeur)."""
    o = get_object_or_404(OffreCulturelle, pk=pk)
    if request.user.pk == o.user_id or not o.publie or not _peut_relire(request.user, o):
        raise Http404
    page = f"/depot/{o.pk}/"
    action = request.POST.get("action")
    profile = UserProfile.objects.get(user=request.user)
    if action in ("site", "pas_site") and not profile.is_editeur():
        return HttpResponseForbidden("Réservé aux éditeurs.")
    if action in ("portrait", "site") and request.POST.get("empreinte") != o.empreinte():
        flash.warning(request, "Le texte a changé pendant ta lecture. Relis-le avant d'approuver.")
        return redirect(page)
    if action in ("portrait", "site"):
        _publier_sur_portrait(o)
    if action in ("site", "pas_site"):
        o.statut_curation = OffreCulturelle.GARDEE if action == "site" else OffreCulturelle.A_TRIER
        o.curee_par, o.curee_le = request.user, timezone.now()
        o.save(update_fields=["statut_curation", "curee_par", "curee_le"])
    elif action == "retirer":
        o.relue = False
        o.statut_curation = OffreCulturelle.A_TRIER
        o.save(update_fields=["relue", "statut_curation"])
        copier_en_arriere_plan(o.pk)
    flash.success(request, {"portrait": "C'est sur son Portrait.",
                            "site": "C'est sur son Portrait et retenu pour neovillage.org.",
                            "pas_site": "N'est plus retenu pour neovillage.org.",
                            "retirer": "Retiré du Portrait."}.get(action, "Rien n'a changé."))
    return redirect(page)


def offres_a_relire(qs=None):
    """Offres publiées d'auteurs sans vouch, pas encore relues."""
    qs = qs if qs is not None else OffreCulturelle.objects.all()
    qs = qs.filter(publie=True, relue=False).select_related("user__profile")
    return [o for o in qs if not o.auteur_autonome()]


# ── Pile « Contributions » de la Revue (Q728) ────────────────────────────────

def _editeur_requis(vue):
    from territories.views import editeur_requis
    return editeur_requis(vue)


@_editeur_requis
def contributions(request):
    publiees = OffreCulturelle.objects.filter(publie=True).select_related("user__profile")
    a_trier = [o for o in publiees.filter(statut_curation=OffreCulturelle.A_TRIER)
               if o.visible_sur_portrait()]
    decidees = publiees.exclude(statut_curation=OffreCulturelle.A_TRIER).order_by("-curee_le")[:30]
    return render(request, "revue_contributions.html", {
        "a_relire": offres_a_relire(),
        "a_trier": a_trier,
        "decidees": decidees,
    })


@require_POST
@_editeur_requis
def contributions_decider(request, pk):
    o = get_object_or_404(OffreCulturelle, pk=pk)
    action = request.POST.get("action")
    statuts = {"garder": OffreCulturelle.GARDEE, "ecarter": OffreCulturelle.ECARTEE,
               "vedette": OffreCulturelle.VEDETTE, "remettre": OffreCulturelle.A_TRIER}
    if action in statuts:
        o.statut_curation = statuts[action]
        titre = request.POST.get("titre_suggere")
        if titre is not None:
            titre = titre.strip()[:150]
            o.titre_suggere = "" if titre == o.titre else titre
        o.curee_par = request.user
        o.curee_le = timezone.now()
        o.save()
    return redirect("/revue/contributions/")


def api_contributions(request):
    """Contributions gardées par l'éditeur, pour neovillage.org — CORS ouvert, cache 5 min."""
    qs = (OffreCulturelle.objects
          .filter(publie=True, statut_curation__in=[OffreCulturelle.GARDEE, OffreCulturelle.VEDETTE])
          .select_related("user__profile").order_by("date", "-curee_le"))
    sortie = []
    for o in qs:
        if not o.visible_sur_portrait():
            continue
        p = o.user.profile
        sortie.append({
            "id": o.pk,
            "page": f"https://almanak.neovillage.org/depot/{o.pk}/",
            "titre": o.titre_public(),
            "type": o.type,
            "type_libelle": o.get_type_display(),
            "description": o.description,
            "date": o.date.isoformat() if o.date else None,
            "lieu": o.lieu,
            "prix": o.prix,
            "image": request.build_absolute_uri(o.image.url) if o.image else None,
            "vedette": o.statut_curation == OffreCulturelle.VEDETTE,
            "auteur": {
                "id": o.user.username,
                "nom": p.nom_artiste or o.user.first_name or o.user.username,
                "village": p.village,
                "statut": "collaborateur" if p.is_collaborateur() else "pionnier",
                "lien": f"https://almanak.neovillage.org/p/{o.user.username}/",
            },
        })
    resp = JsonResponse({"contributions": sortie}, json_dumps_params={"ensure_ascii": False})
    resp["Access-Control-Allow-Origin"] = "*"
    resp["Cache-Control"] = "public, max-age=300"
    return resp
