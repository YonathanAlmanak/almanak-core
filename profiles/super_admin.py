"""Super Admin — Gestion centralisée des comptes Micro Ouvert / NeoVillage.

Principes directeurs :
- Accès strictement réservé aux Super Administrateurs autorisés (`user.is_superuser` ou
  `profile.is_superadmin()`).
- Distinction visuelle et technique explicite des trois environnements :
  1. Production (`neovillage.org` / `almanak.neovillage.org`)
  2. Staging (`test.neovillage.org`)
  3. Développement local (`localhost` / `127.0.0.1` / SQLite)
- Isolation stricte : aucune opération sur la production depuis le staging, aucune
  synchronisation automatique inter-environnements, vérification de cohérence hôte/base.
- Souveraineté des membres : aucune exposition de mot de passe ou de `jeton_hash`, aucun
  consentement fabriqué, aucune publication automatique d'un profil ou d'une vidéo.
- Traçabilité complète : toute opération sensible est enregistrée dans `JournalActionAdmin`.
"""
from functools import wraps
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages as flash
from django.contrib.auth.forms import PasswordResetForm
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.storage import default_storage
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from accounts.auth import lien_reinitialisation

from .activation_c1 import emettre_jeton_activation
from .collaborateurs import construire_chaine_parrainage
from .consentements import dernier_consentement_carte, dernier_consentement_publication
from .inscription import identite_village, nom_public_utilisateur
from .models import (
    CONSENTEMENT_CARTE_VERSION,
    CONSENTEMENT_PUBLICATION_VERSION,
    ConsentementPublication,
    FichierDepot,
    Invitation,
    JetonActivationProfil,
    JournalActionAdmin,
    OffreCulturelle,
    ReponseQDJ,
    UserProfile,
    stockage_depots,
)

CLE_SESSION_LIEN_UNIQUE = "_super_admin_lien_unique"
CLES_INTERDITES_AUDIT = frozenset({
    "password",
    "mot_de_passe",
    "token",
    "jeton",
    "jeton_brut",
    "jeton_hash",
    "lien",
    "url_secrete",
    "nc_externe_token",
})


def _extraire_hote(request):
    if request is None:
        return ""
    try:
        brut = request.get_host() or ""
    except Exception:
        brut = request.META.get("HTTP_HOST", "") or ""
    return brut.split(":")[0].strip().lower()


def detecter_environnement(request=None):
    """Identifie de façon déterministe l'environnement actif et vérifie son isolation."""
    hote = _extraire_hote(request)
    db_cfg = settings.DATABASES.get("default", {})
    db_nom = str(db_cfg.get("NAME", "") or "")
    db_moteur = str(db_cfg.get("ENGINE", "") or "")
    micro_root = str(getattr(settings, "MICRO_OUVERT_ROOT", "") or "").replace("\\", "/")

    hotes_prod = {"neovillage.org", "www.neovillage.org", "almanak.neovillage.org"}
    hotes_staging = {"test.neovillage.org"}

    # Garde-fou d'isolation : bloquer immédiatement tout croisement staging <-> production.
    if hote in hotes_staging and (
        "production" in db_nom.lower() or micro_root.startswith("/opt/almanak/data")
    ):
        raise PermissionDenied(
            "Blocage de sécurité : l'environnement staging tente d'accéder à une ressource de production."
        )
    if hote in hotes_prod and "staging" in db_nom.lower():
        raise PermissionDenied(
            "Blocage de sécurité : l'hôte de production pointe vers une base de données de staging."
        )

    if db_nom == "almanak_production" or hote in hotes_prod:
        return {
            "code": JournalActionAdmin.ENV_PRODUCTION,
            "nom": "Production",
            "etiquette": "PRODUCTION — neovillage.org",
            "domaine": "neovillage.org",
            "hote": hote or "almanak.neovillage.org",
            "base": db_nom,
            "classe_css": "sa-env--prod",
            "message_isolation": (
                "Environnement de PRODUCTION actif (neovillage.org). Toute opération affecte "
                "les comptes réels. Confirmation renforcée obligatoire."
            ),
        }

    if db_nom == "almanak_staging" or hote in hotes_staging:
        return {
            "code": JournalActionAdmin.ENV_STAGING,
            "nom": "Staging",
            "etiquette": "STAGING — test.neovillage.org",
            "domaine": "test.neovillage.org",
            "hote": hote or "test.neovillage.org",
            "base": db_nom,
            "classe_css": "sa-env--staging",
            "message_isolation": (
                "Environnement STAGING isolé (test.neovillage.org). Aucune opération sur la "
                "production et aucune synchronisation automatique des comptes."
            ),
        }

    return {
        "code": JournalActionAdmin.ENV_LOCAL,
        "nom": "Développement local",
        "etiquette": "DÉVELOPPEMENT LOCAL",
        "domaine": hote or "localhost",
        "hote": hote or "localhost",
        "base": "SQLite locale" if "sqlite" in db_moteur else (db_nom or "locale"),
        "classe_css": "sa-env--local",
        "message_isolation": (
            "Environnement de DÉVELOPPEMENT LOCAL isolé. Aucune connexion ni synchronisation "
            "avec test.neovillage.org ou neovillage.org."
        ),
    }


def est_superadmin_autorise(user):
    """Vérifie que l'utilisateur connecté possède les droits Super Admin.

    Distinction stricte des privilèges :
    - `user.is_staff` seul (accès technique `/admin/`) ne donne JAMAIS accès à `/super-admin/`.
    - Les rôles métier `collaborateur`, `member` et `admin` sont refusés (403).
    - Seuls un compte actif portant le rôle métier `UserProfile.SUPERADMIN` ou un `is_superuser`
      Django explicite (non rétrogradé en `collaborateur`) sont autorisés.
    """
    if not user or not user.is_authenticated or not user.is_active:
        return False
    profile = UserProfile.objects.filter(user=user).only("role").first()
    if profile and profile.is_superadmin():
        return True
    if user.is_superuser and (profile is None or not profile.is_collaborateur()):
        return True
    return False


def superadmin_requis(view_func):
    """Restreint strictement l'accès aux Super Administrateurs avec en-têtes non cachables."""
    @wraps(view_func)
    @never_cache
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect("/connexion/?next=" + quote(request.get_full_path(), safe="/"))
        env = detecter_environnement(request)
        if not est_superadmin_autorise(request.user):
            prof = UserProfile.objects.filter(user=request.user).only("role").first()
            role_actuel = prof.get_role_display() if prof else "Membre"
            resp = render(
                request,
                "super_admin/acces_refuse.html",
                {
                    "env_actif": env,
                    "role_actuel": role_actuel,
                    "chemin_demande": request.get_full_path(),
                },
                status=403,
            )
            resp["Cache-Control"] = "no-store"
            return resp
        request.env_super_admin = env
        resp = view_func(request, *args, **kwargs)
        if hasattr(resp, "__setitem__"):
            resp["Cache-Control"] = "no-store"
        return resp

    return _wrapped


def _assainir_details(details):
    propre = {}
    for cle, val in (details or {}).items():
        cle_str = str(cle)
        if cle_str.lower() in CLES_INTERDITES_AUDIT:
            continue
        if isinstance(val, (str, int, float, bool)) or val is None:
            propre[cle_str] = val
        elif isinstance(val, (list, tuple)):
            propre[cle_str] = [str(x)[:160] for x in val[:25]]
    return propre


def journaliser_action_admin(request, *, action, resume, cible_user=None, cible_username="", details=None):
    """Enregistre une entrée immuable dans `JournalActionAdmin` sans jamais stocker de secret."""
    env = getattr(request, "env_super_admin", None) or detecter_environnement(request)
    uname_cible = (cible_username or (cible_user.username if cible_user else "")).strip()[:150]
    return JournalActionAdmin.objects.create(
        acteur=request.user if request.user.is_authenticated else None,
        acteur_username=request.user.username if request.user.is_authenticated else "inconnu",
        cible_user=cible_user,
        cible_username=uname_cible,
        action=action,
        environnement=env["code"],
        hote=env["hote"][:120],
        resume=resume[:300],
        details=_assainir_details(details),
    )


def revoquer_sessions_utilisateur(user):
    """Invalide immédiatement toutes les sessions Django actives appartenant à `user`."""
    cible_id = str(user.pk)
    cles_a_supprimer = []
    for sess in Session.objects.all().iterator(chunk_size=200):
        try:
            donnees = sess.get_decoded()
        except Exception:
            continue
        if str(donnees.get("_auth_user_id", "")) == cible_id:
            cles_a_supprimer.append(sess.session_key)
    if not cles_a_supprimer:
        return 0
    Session.objects.filter(session_key__in=cles_a_supprimer).delete()
    return len(cles_a_supprimer)


def _deposer_lien_unique_session(request, *, titre, url, avertissement, cible_username):
    request.session[CLE_SESSION_LIEN_UNIQUE] = {
        "titre": titre,
        "url": url,
        "avertissement": avertissement,
        "cible_username": cible_username,
    }


def _consommer_lien_unique_session(request):
    return request.session.pop(CLE_SESSION_LIEN_UNIQUE, None)


def _compter_autres_superadmins_actifs(exclure_user_id):
    ids_super = set(
        User.objects.filter(is_active=True, is_superuser=True)
        .exclude(pk=exclure_user_id)
        .values_list("pk", flat=True)
    )
    ids_profil = set(
        UserProfile.objects.filter(role=UserProfile.SUPERADMIN, user__is_active=True)
        .exclude(user_id=exclure_user_id)
        .values_list("user_id", flat=True)
    )
    return len(ids_super | ids_profil)


def _purger_contenus_et_medias_membre(user):
    """Dépublie et supprime proprement les médias privés et publics d'un compte retiré/supprimé."""
    profile = UserProfile.objects.filter(user=user).first()

    # 1. Contributions Micro Ouvert (le signal post_delete nettoie MICRO_OUVERT_ROOT après commit)
    reponses = list(ReponseQDJ.objects.filter(user=user))
    nb_reponses = len(reponses)
    for rep in reponses:
        rep.delete()

    # 2. Fichiers déposés dans DEPOTS_ROOT
    chemins_depots = []
    offres = list(OffreCulturelle.objects.filter(user=user).prefetch_related("fichiers"))
    for offre in offres:
        for fdepot in offre.fichiers.all():
            if fdepot.fichier and fdepot.fichier.name:
                chemins_depots.append(fdepot.fichier.name)
        if offre.image and offre.image.name:
            chemins_media_offre = offre.image.name
        else:
            chemins_media_offre = ""
        offre.delete()
        if chemins_media_offre:
            transaction.on_commit(lambda ch=chemins_media_offre: _supprimer_media_public(ch))

    for ch_dep in chemins_depots:
        transaction.on_commit(lambda ch=ch_dep: _supprimer_fichier_depot(ch))

    # 3. Photos publiques du profil dans MEDIA_ROOT
    chemins_profil = []
    if profile is not None:
        for attr in ("photo", "photo_banniere", "photo_action"):
            champ = getattr(profile, attr, None)
            if champ and champ.name:
                chemins_profil.append(champ.name)
                setattr(profile, attr, "")
        for item in list(profile.photos_carrousel or []):
            url = item.get("url", "") if isinstance(item, dict) else ""
            if isinstance(url, str) and url.startswith("/media/"):
                chemins_profil.append(url.removeprefix("/media/"))
        profile.photos_carrousel = []

    for ch_prof in chemins_profil:
        transaction.on_commit(lambda ch=ch_prof: _supprimer_media_public(ch))

    return {
        "nb_reponses_supprimees": nb_reponses,
        "nb_offres_supprimees": len(offres),
        "nb_fichiers_profil_purges": len(chemins_profil),
    }


def _supprimer_media_public(chemin_relatif):
    try:
        if chemin_relatif and default_storage.exists(chemin_relatif):
            default_storage.delete(chemin_relatif)
    except Exception:
        pass


def _supprimer_fichier_depot(chemin_relatif):
    try:
        st = stockage_depots()
        if chemin_relatif and st.exists(chemin_relatif):
            st.delete(chemin_relatif)
    except Exception:
        pass


def _statut_membre(user, jeton_c1):
    if not user.is_active:
        return ("suspendu", "Suspendu")
    if jeton_c1 is not None and not jeton_c1.est_utilise():
        if jeton_c1.est_expire():
            return ("attente_expire", "En attente C1 (jeton expiré)")
        return ("attente_c1", "En attente d'activation C1")
    if not user.has_usable_password():
        return ("sans_mdp", "Accès non initialisé")
    return ("actif", "Actif")


def _contexte_commun(request, onglet_actif):
    env = request.env_super_admin
    nb_total = User.objects.count()
    ids_attente_c1 = set(
        JetonActivationProfil.objects.filter(utilise_le__isnull=True).values_list("user_id", flat=True)
    )
    nb_suspendus = User.objects.filter(is_active=False).count()
    nb_attente_c1 = User.objects.filter(is_active=True, pk__in=ids_attente_c1).count()
    nb_actifs = max(0, nb_total - nb_suspendus - nb_attente_c1)
    nb_invitations_ouvertes = Invitation.objects.filter(utilisee_par__isnull=True).count()
    nb_carte = UserProfile.objects.filter(
        consent_carte=True, user__is_active=True
    ).exclude(user_id__in=ids_attente_c1).count()
    return {
        "env_actif": env,
        "onglet_sa": onglet_actif,
        "kpis": {
            "total": nb_total,
            "actifs": nb_actifs,
            "attente_c1": nb_attente_c1,
            "suspendus": nb_suspendus,
            "invitations_ouvertes": nb_invitations_ouvertes,
            "carte_active": nb_carte,
        },
        "lien_unique": _consommer_lien_unique_session(request),
    }


@superadmin_requis
def tableau_comptes(request):
    """Vue principale Super Admin : consultation et recherche de tous les comptes."""
    q = request.GET.get("q", "").strip()[:120]
    filtre_statut = request.GET.get("statut", "tous").strip()

    qs = (
        User.objects.select_related("profile", "profile__parrain", "jeton_activation")
        .exclude(username__startswith="compte-retire-")
        .annotate(
            nb_contributions=Count("reponses_qdj", distinct=True),
            nb_videos_publiques=Count(
                "reponses_qdj",
                filter=Q(reponses_qdj__publie=True, reponses_qdj__consent_profil=True)
                & ~Q(reponses_qdj__video=""),
                distinct=True,
            ),
        )
        .order_by("-date_joined", "-id")
    )

    if q:
        qs = qs.filter(
            Q(username__icontains=q)
            | Q(email__icontains=q)
            | Q(first_name__icontains=q)
            | Q(last_name__icontains=q)
            | Q(profile__nom_artiste__icontains=q)
            | Q(profile__village__icontains=q)
        )

    ids_attente_c1 = set(
        JetonActivationProfil.objects.filter(utilise_le__isnull=True).values_list("user_id", flat=True)
    )
    if filtre_statut == "actifs":
        qs = qs.filter(is_active=True).exclude(pk__in=ids_attente_c1)
    elif filtre_statut == "attente_c1":
        qs = qs.filter(is_active=True, pk__in=ids_attente_c1)
    elif filtre_statut == "suspendus":
        qs = qs.filter(is_active=False)
    elif filtre_statut == "carte":
        qs = qs.filter(is_active=True, profile__consent_carte=True).exclude(pk__in=ids_attente_c1)

    utilisateurs = list(qs[:250])
    user_ids = [u.pk for u in utilisateurs]

    # Précharger le dernier consentement `neovillage-pub-v1` par utilisateur en une seule requête
    derniers_pub = {}
    for c in (
        ConsentementPublication.objects.filter(
            user_id__in=user_ids, version=CONSENTEMENT_PUBLICATION_VERSION
        )
        .order_by("user_id", "-created", "-id")
    ):
        if c.user_id not in derniers_pub:
            derniers_pub[c.user_id] = c

    lignes = []
    for u in utilisateurs:
        prof = getattr(u, "profile", None)
        jeton_c1 = getattr(u, "jeton_activation", None)
        code_statut, libelle_statut = _statut_membre(u, jeton_c1)
        dernier_c = derniers_pub.get(u.pk)
        lignes.append({
            "user": u,
            "profile": prof,
            "identite": identite_village(u),
            "nom_affiche": nom_public_utilisateur(u),
            "village": (prof.village if prof else "") or "",
            "role": prof.get_role_display() if prof else "Membre",
            "code_statut": code_statut,
            "libelle_statut": libelle_statut,
            "consent_pub_actif": bool(dernier_c and dernier_c.accorde),
            "consent_carte_actif": bool(prof and prof.consent_carte),
            "nb_contributions": u.nb_contributions,
            "nb_videos_publiques": u.nb_videos_publiques,
        })

    ctx = {
        **_contexte_commun(request, "comptes"),
        "q": q,
        "filtre_statut": filtre_statut,
        "lignes": lignes,
        "nb_resultats": len(lignes),
    }
    return render(request, "super_admin/tableau.html", ctx)


@superadmin_requis
def detail_membre(request, user_id):
    """Fiche détaillée d'un membre : profil, consentements, vidéos, parrainage et actions."""
    cible = get_object_or_404(
        User.objects.select_related("profile", "profile__parrain"),
        pk=user_id,
    )
    profile, _ = UserProfile.objects.get_or_create(user=cible)
    jeton_c1 = JetonActivationProfil.objects.filter(user=cible).first()
    code_statut, libelle_statut = _statut_membre(cible, jeton_c1)

    dernier_pub = dernier_consentement_publication(cible)
    dernier_carte = dernier_consentement_carte(cible)
    historique_consentements = list(
        ConsentementPublication.objects.filter(user=cible).order_by("-created", "-id")[:30]
    )
    contributions = list(ReponseQDJ.objects.filter(user=cible).order_by("-created", "-id"))
    invitations_emises = list(
        Invitation.objects.filter(parrain=cible).select_related("utilisee_par").order_by("-created")[:30]
    )
    invitation_recue = Invitation.objects.filter(utilisee_par=cible).select_related("parrain").first()
    arbre_parrainage = construire_chaine_parrainage(cible, request=None, viewer=None, profondeur_max=2)
    historique_admin = list(
        JournalActionAdmin.objects.filter(Q(cible_user=cible) | Q(cible_username=cible.username))
        .order_by("-created", "-id")[:20]
    )

    profil_public_accessible = bool(
        cible.is_active and (jeton_c1 is None or jeton_c1.est_utilise())
    )

    ctx = {
        **_contexte_commun(request, "comptes"),
        "cible": cible,
        "profile_cible": profile,
        "identite_cible": identite_village(cible),
        "code_statut": code_statut,
        "libelle_statut": libelle_statut,
        "jeton_c1": jeton_c1,
        "dernier_pub": dernier_pub,
        "consent_pub_actif": bool(dernier_pub and dernier_pub.accorde),
        "dernier_carte": dernier_carte,
        "historique_consentements": historique_consentements,
        "contributions": contributions,
        "invitations_emises": invitations_emises,
        "invitation_recue": invitation_recue,
        "arbre_parrainage": arbre_parrainage,
        "historique_admin": historique_admin,
        "profil_public_accessible": profil_public_accessible,
        "est_soi_meme": cible.pk == request.user.pk,
        "version_pub": CONSENTEMENT_PUBLICATION_VERSION,
        "version_carte": CONSENTEMENT_CARTE_VERSION,
    }
    return render(request, "super_admin/membre_detail.html", ctx)


@superadmin_requis
@require_POST
def action_membre(request, user_id):
    """Exécute une opération administrative contrôlée et journalisée sur un compte."""
    cible = get_object_or_404(User.objects.select_related("profile"), pk=user_id)
    profile, _ = UserProfile.objects.get_or_create(user=cible)
    env = request.env_super_admin
    action = request.POST.get("action", "").strip()
    url_retour = f"/super-admin/membres/{cible.pk}/"

    # 1. Émettre / régénérer un lien individuel d'activation C1 (sans jamais publier d'office)
    if action == "emettre_lien_activation":
        cle_src = f"admin-{cible.username}-{cible.pk}"
        existant = JetonActivationProfil.objects.filter(user=cible).first()
        if existant and existant.est_utilise():
            flash.error(
                request,
                "Ce compte a déjà été activé par son membre ; utilise plutôt la réinitialisation sécurisée d'accès.",
            )
            return redirect(url_retour)
        if existant:
            cle_src = existant.source_participant_cle
        jeton_obj, jeton_brut, _ = emettre_jeton_activation(
            cible,
            source_participant_cle=cle_src,
            statut_correspondance=(
                existant.statut_correspondance if existant else JetonActivationProfil.STATUT_FIABLE
            ),
            notes_validation=existant.notes_validation if existant else "Lien émis depuis Super Admin",
            regenerer_si_existant=True,
        )
        url_activation = request.build_absolute_uri(f"/activer-profil/{jeton_brut}/")
        _deposer_lien_unique_session(
            request,
            titre=f"Lien d'activation individuel pour @{cible.username}",
            url=url_activation,
            avertissement=(
                "Affiché une seule fois (seule son empreinte SHA-256 est enregistrée). "
                "Le membre choisira lui-même son mot de passe et ses consentements."
            ),
            cible_username=cible.username,
        )
        journaliser_action_admin(
            request,
            action=JournalActionAdmin.ACTION_LIEN_ACTIVATION,
            cible_user=cible,
            resume=f"Émission d'un nouveau lien d'activation individuel C1 (expire le {jeton_obj.expire_le:%Y-%m-%d}).",
            details={"expire_le": jeton_obj.expire_le.isoformat()},
        )
        flash.success(request, f"Nouveau lien d'activation généré pour @{cible.username}.")
        return redirect(url_retour)

    # 2. Activer un compte (sans fabriquer aucun consentement ni publier aucune vidéo)
    if action == "activer_compte":
        if request.POST.get("confirmer_action") != "1":
            flash.error(request, "Confirmation explicite requise pour activer manuellement un compte.")
            return redirect(url_retour)
        with transaction.atomic():
            cible.is_active = True
            cible.save(update_fields=["is_active"])
            jeton_c1 = JetonActivationProfil.objects.select_for_update().filter(
                user=cible, utilise_le__isnull=True
            ).first()
            jeton_cloture = False
            if jeton_c1 is not None:
                jeton_c1.utilise_le = timezone.now()
                jeton_c1.notes_validation = (
                    (jeton_c1.notes_validation + "\n" if jeton_c1.notes_validation else "")
                    + f"Compte activé administrativement par @{request.user.username} (zéro publication automatique)."
                )
                jeton_c1.save(update_fields=["utilise_le", "notes_validation"])
                jeton_cloture = True

            lien_acces = ""
            if not cible.has_usable_password():
                lien_acces = lien_reinitialisation(request, cible)

            journaliser_action_admin(
                request,
                action=JournalActionAdmin.ACTION_ACTIVER_COMPTE,
                cible_user=cible,
                resume=(
                    f"Activation du compte @{cible.username} (consentements et vidéos laissés inchangés)."
                ),
                details={
                    "jeton_attente_cloture": jeton_cloture,
                    "publication_automatique": False,
                },
            )

        if lien_acces:
            _deposer_lien_unique_session(
                request,
                titre=f"Lien d'initialisation du mot de passe pour @{cible.username}",
                url=lien_acces,
                avertissement=(
                    "Ce compte n'avait pas encore de mot de passe actif. Transmets ce lien à usage unique "
                    "au membre pour qu'il choisisse son mot de passe. Aucune vidéo n'a été publiée automatiquement."
                ),
                cible_username=cible.username,
            )
        flash.success(
            request,
            f"Le compte @{cible.username} est maintenant actif (ses consentements et vidéos privées n'ont pas été modifiés).",
        )
        return redirect(url_retour)

    # 3. Suspendre un compte
    if action == "suspendre_compte":
        if cible.pk == request.user.pk:
            flash.error(request, "Impossible de suspendre ton propre compte Super Admin.")
            return redirect(url_retour)
        if request.POST.get("confirmer_action") != "1":
            flash.error(request, "Confirmation explicite requise avant de suspendre un compte.")
            return redirect(url_retour)
        if est_superadmin_autorise(cible) and _compter_autres_superadmins_actifs(cible.pk) == 0:
            flash.error(request, "Impossible de suspendre le dernier Super Admin actif de cet environnement.")
            return redirect(url_retour)
        motif = request.POST.get("motif", "").strip()[:200]
        with transaction.atomic():
            cible.is_active = False
            cible.save(update_fields=["is_active"])
            nb_sessions = revoquer_sessions_utilisateur(cible)
            journaliser_action_admin(
                request,
                action=JournalActionAdmin.ACTION_SUSPENDRE_COMPTE,
                cible_user=cible,
                resume=f"Suspension du compte @{cible.username}" + (f" — {motif}" if motif else "."),
                details={"motif": motif, "sessions_revoquees": nb_sessions},
            )
        flash.success(
            request,
            f"Le compte @{cible.username} est suspendu ({nb_sessions} session(s) active(s) révoquée(s)).",
        )
        return redirect(url_retour)

    # 4. Rétablir un compte suspendu
    if action == "retablir_compte":
        with transaction.atomic():
            cible.is_active = True
            cible.save(update_fields=["is_active"])
            journaliser_action_admin(
                request,
                action=JournalActionAdmin.ACTION_RETABLIR_COMPTE,
                cible_user=cible,
                resume=f"Rétablissement du compte @{cible.username} (consentements antérieurs préservés).",
                details={"publication_automatique": False},
            )
        flash.success(request, f"Le compte @{cible.username} a été rétabli.")
        return redirect(url_retour)

    # 5. Procédure sécurisée de réinitialisation d'accès
    if action == "reinitialiser_acces":
        if not cible.is_active:
            flash.error(request, "Rétablis ou active d'abord le compte avant d'émettre un lien de réinitialisation.")
            return redirect(url_retour)
        courriel_envoye = False
        if cible.email and cible.has_usable_password():
            form_reset = PasswordResetForm({"email": cible.email})
            if form_reset.is_valid():
                form_reset.save(
                    request=request,
                    use_https=request.is_secure(),
                    email_template_name="auth/courriel_reinitialisation.txt",
                    subject_template_name="auth/courriel_reinitialisation_sujet.txt",
                )
                courriel_envoye = True
        url_reset = lien_reinitialisation(request, cible)
        _deposer_lien_unique_session(
            request,
            titre=f"Lien de réinitialisation sécurisée pour @{cible.username}",
            url=url_reset,
            avertissement=(
                "Lien cryptographique à usage unique et durée limitée (aucun mot de passe n'est stocké ni affiché)."
                + (" Un courriel de réinitialisation a aussi été déclenché." if courriel_envoye else "")
            ),
            cible_username=cible.username,
        )
        journaliser_action_admin(
            request,
            action=JournalActionAdmin.ACTION_REINITIALISER_ACCES,
            cible_user=cible,
            resume=f"Déclenchement d'une réinitialisation sécurisée d'accès pour @{cible.username}.",
            details={"courriel_declenche": courriel_envoye},
        )
        flash.success(request, f"Procédure de réinitialisation déclenchée pour @{cible.username}.")
        return redirect(url_retour)

    # 6. Suppression / anonymisation contrôlée (irréversible -> triple garde-fou)
    if action in ("anonymiser_compte", "supprimer_compte"):
        if cible.pk == request.user.pk:
            flash.error(request, "Impossible de supprimer ou d'anonymiser ton propre compte Super Admin.")
            return redirect(url_retour)
        if est_superadmin_autorise(cible) and _compter_autres_superadmins_actifs(cible.pk) == 0:
            flash.error(request, "Impossible de supprimer le dernier Super Admin actif de cet environnement.")
            return redirect(url_retour)
        confirmer = request.POST.get("confirmer_action") == "1"
        identifiant_saisi = request.POST.get("confirmation_identifiant", "").strip()
        env_confirme = request.POST.get("environnement_confirme", "").strip()
        if not confirmer or identifiant_saisi != cible.username or env_confirme != env["code"]:
            flash.error(
                request,
                "Opération irréversible refusée : coche la confirmation et saisis exactement l'identifiant du compte.",
            )
            return redirect(url_retour)

        motif = request.POST.get("motif", "").strip()[:200]
        ancien_username = cible.username

        if action == "anonymiser_compte":
            with transaction.atomic():
                nb_sessions = revoquer_sessions_utilisateur(cible)
                bilan_medias = _purger_contenus_et_medias_membre(cible)
                nb_inv_suppr, _ = Invitation.objects.filter(
                    parrain=cible, utilisee_par__isnull=True
                ).delete()
                JetonActivationProfil.objects.filter(user=cible).delete()

                nouvel_uname = f"compte-retire-{cible.pk}"
                cible.username = nouvel_uname
                cible.first_name = ""
                cible.last_name = ""
                cible.email = ""
                cible.is_active = False
                cible.is_staff = False
                cible.is_superuser = False
                cible.set_unusable_password()
                cible.save()

                profile.refresh_from_db()
                profile.role = UserProfile.COLLABORATEUR
                profile.badge_editeur = False
                profile.nom_artiste = "Compte retiré"
                profile.village = ""
                profile.lat = None
                profile.lon = None
                profile.consent_carte = False
                profile.consent_carte_le = timezone.now()
                profile.bio_courte = ""
                profile.passions = ""
                profile.experience = ""
                profile.relations_cherchees = ""
                profile.offre_culturelle = ""
                profile.casquettes = ""
                profile.specialites = ""
                profile.peut_enseigner = ""
                profile.je_cherche = ""
                profile.saboteur = ""
                profile.ical_url = ""
                profile.nc_username = ""
                profile.nc_externe_url = ""
                profile.nc_externe_token = ""
                profile.engagements = []
                profile.liens = []
                profile.est_en_vedette = False
                profile.save()

                ConsentementPublication.objects.filter(user=cible).delete()

                journaliser_action_admin(
                    request,
                    action=JournalActionAdmin.ACTION_ANONYMISER_COMPTE,
                    cible_user=cible,
                    cible_username=ancien_username,
                    resume=(
                        f"Retrait et anonymisation contrôlée de @{ancien_username} → @{nouvel_uname}"
                        + (f" ({motif})" if motif else ".")
                    ),
                    details={
                        "ancien_username": ancien_username,
                        "nouvel_username": nouvel_uname,
                        "motif": motif,
                        "sessions_revoquees": nb_sessions,
                        "invitations_ouvertes_revoquees": nb_inv_suppr,
                        **bilan_medias,
                    },
                )
            flash.success(
                request,
                f"Le compte @{ancien_username} a été retiré, anonymisé et ses médias ont été purgés.",
            )
            return redirect("/super-admin/")

        # action == "supprimer_compte" (suppression définitive complète)
        with transaction.atomic():
            nb_sessions = revoquer_sessions_utilisateur(cible)
            bilan_medias = _purger_contenus_et_medias_membre(cible)
            nb_inv_suppr, _ = Invitation.objects.filter(
                parrain=cible, utilisee_par__isnull=True
            ).delete()
            journaliser_action_admin(
                request,
                action=JournalActionAdmin.ACTION_SUPPRIMER_COMPTE,
                cible_user=None,
                cible_username=ancien_username,
                resume=(
                    f"Suppression définitive contrôlée du compte @{ancien_username}"
                    + (f" ({motif})" if motif else ".")
                ),
                details={
                    "motif": motif,
                    "sessions_revoquees": nb_sessions,
                    "invitations_ouvertes_revoquees": nb_inv_suppr,
                    **bilan_medias,
                },
            )
            cible.delete()

        flash.success(
            request,
            f"Le compte @{ancien_username} et ses médias associés ont été supprimés définitivement.",
        )
        return redirect("/super-admin/")

    flash.error(request, "Action administrative inconnue.")
    return redirect(url_retour)


@superadmin_requis
def gestion_invitations(request):
    """Création, suivi et révocation contrôlée des invitations NeoVillage."""
    if request.method == "POST":
        action = request.POST.get("action", "").strip()
        if action == "creer_invitation":
            prenom = request.POST.get("prenom", "").strip()[:60]
            nom_complet = request.POST.get("nom_complet", "").strip()[:120]
            village = request.POST.get("village", "").strip()[:100]
            courriel = request.POST.get("courriel", "").strip()[:254]
            parrain_username = request.POST.get("parrain_username", "").strip()

            if not prenom:
                flash.error(request, "Le prénom de la personne invitée est obligatoire.")
                return redirect("/super-admin/invitations/")
            if courriel:
                try:
                    validate_email(courriel)
                except ValidationError:
                    flash.error(request, "Cette adresse courriel ne semble pas valide.")
                    return redirect("/super-admin/invitations/")

            parrain = request.user
            if parrain_username:
                parrain_trouve = User.objects.filter(username__iexact=parrain_username, is_active=True).first()
                if parrain_trouve is None:
                    flash.error(request, f"Aucun compte parrain actif trouvé pour « {parrain_username} ».")
                    return redirect("/super-admin/invitations/")
                parrain = parrain_trouve

            inv = Invitation.objects.create(
                parrain=parrain,
                prenom=prenom,
                nom_complet=nom_complet,
                village=village,
                courriel=courriel,
            )
            url_inv = inv.lien_inscription(request)
            _deposer_lien_unique_session(
                request,
                titre=f"Invitation créée pour {prenom}",
                url=url_inv,
                avertissement=(
                    f"Invitation rattachée à @{parrain.username}. Partage ce lien directement avec {prenom}."
                ),
                cible_username=parrain.username,
            )
            journaliser_action_admin(
                request,
                action=JournalActionAdmin.ACTION_CREER_INVITATION,
                cible_user=parrain,
                resume=f"Création d'une invitation pour {prenom}" + (f" ({village})" if village else "") + f" rattachée à @{parrain.username}.",
                details={"invitation_id": inv.pk, "prenom_invite": prenom, "village": village},
            )
            flash.success(request, f"Invitation créée pour {prenom}.")
            return redirect("/super-admin/invitations/")

        if action == "revoquer_invitation":
            inv_id = request.POST.get("invitation_id", "").strip()
            if request.POST.get("confirmer_action") != "1" or not inv_id.isdigit():
                flash.error(request, "Confirmation explicite requise pour révoquer une invitation.")
                return redirect("/super-admin/invitations/")
            inv = get_object_or_404(Invitation.objects.select_related("parrain"), pk=int(inv_id))
            if inv.utilisee_par_id is not None:
                flash.error(
                    request,
                    "Cette invitation a déjà été utilisée ; elle est conservée pour préserver l'historique de parrainage.",
                )
                return redirect("/super-admin/invitations/")
            parrain = inv.parrain
            prenom_inv = inv.prenom
            inv_pk = inv.pk
            inv.delete()
            journaliser_action_admin(
                request,
                action=JournalActionAdmin.ACTION_REVOQUER_INVITATION,
                cible_user=parrain,
                resume=f"Révocation de l'invitation #{inv_pk} destinée à {prenom_inv} (parrain @{parrain.username}).",
                details={"invitation_id": inv_pk, "prenom_invite": prenom_inv},
            )
            flash.success(request, f"L'invitation destinée à {prenom_inv} a été révoquée.")
            return redirect("/super-admin/invitations/")

    filtre = request.GET.get("etat", "toutes").strip()
    qs = Invitation.objects.select_related("parrain", "parrain__profile", "utilisee_par").order_by("-created")
    if filtre == "ouvertes":
        qs = qs.filter(utilisee_par__isnull=True)
    elif filtre == "utilisees":
        qs = qs.filter(utilisee_par__isnull=False)

    invitations = []
    for inv in qs[:200]:
        invitations.append({
            "obj": inv,
            "lien_inscription": inv.lien_inscription(request) if inv.utilisee_par_id is None else "",
        })

    ctx = {
        **_contexte_commun(request, "invitations"),
        "filtre_etat": filtre,
        "invitations": invitations,
    }
    return render(request, "super_admin/invitations.html", ctx)


@superadmin_requis
def journal_audit(request):
    """Consultation en lecture seule de l'historique des actions administratives."""
    q = request.GET.get("q", "").strip()[:120]
    filtre_action = request.GET.get("action", "").strip()
    filtre_env = request.GET.get("env", "").strip()

    qs = JournalActionAdmin.objects.select_related("acteur", "cible_user").order_by("-created", "-id")
    if q:
        qs = qs.filter(
            Q(acteur_username__icontains=q)
            | Q(cible_username__icontains=q)
            | Q(resume__icontains=q)
        )
    if filtre_action:
        qs = qs.filter(action=filtre_action)
    if filtre_env:
        qs = qs.filter(environnement=filtre_env)

    ctx = {
        **_contexte_commun(request, "journal"),
        "q": q,
        "filtre_action": filtre_action,
        "filtre_env": filtre_env,
        "entrees": list(qs[:250]),
        "choix_actions": JournalActionAdmin.ACTIONS,
        "choix_envs": JournalActionAdmin.ENVIRONNEMENTS,
    }
    return render(request, "super_admin/journal.html", ctx)
