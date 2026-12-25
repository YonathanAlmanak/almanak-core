"""Stockage et diffusion protégés des médias Micro Ouvert (Vague 3.1).

Architecture :
- Les nouveaux médias (vidéos, audios, vignettes) de ReponseQDJ sont stockés dans
  ``settings.MICRO_OUVERT_ROOT``, hors du dossier public ``/media/``.
- Toute consultation passe par la vue Django ``micro_ouvert_media`` qui :
  1. valide strictement l'identifiant (entier) et le type (video | audio | thumbnail) ;
  2. applique la politique de permissions ``peut_voir_media(user, rep)`` ;
  3. résout le fichier canoniquement dans ``MICRO_OUVERT_ROOT`` en bloquant toute
     traversée de répertoire et tout lien symbolique ;
  4. délègue la diffusion à Nginx via ``X-Accel-Redirect`` lorsque
     ``settings.MICRO_OUVERT_ACCEL_PREFIX`` est configuré, ou diffuse en flux
     depuis Django avec prise en charge RFC 7233 des requêtes HTTP ``Range``.
"""
import logging
import os
import re
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.db import DEFAULT_DB_ALIAS, models, transaction
from django.db.models import Q
from django.db.models.fields.files import FieldFile, ImageFieldFile
from django.db.models.signals import post_delete
from django.http import FileResponse, Http404, HttpResponse, StreamingHttpResponse
from django.urls import reverse

logger = logging.getLogger(__name__)

TYPES_MEDIAS = ("video", "audio", "thumbnail")

_MIME_PAR_EXT = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
_TAILLE_BLOC = 64 * 1024  # 64 Ko par bloc pour le streaming Range

_CSP_MEDIA = (
    "default-src 'none'; img-src 'self'; media-src 'self'; "
    "style-src 'unsafe-inline'; script-src 'none'; object-src 'none'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'self';"
)


class StockageMicroOuvert(FileSystemStorage):
    """Stockage privé hors /media/, lié dynamiquement à settings.MICRO_OUVERT_ROOT."""

    def __init__(self):
        super().__init__(base_url=None, file_permissions_mode=0o640)

    @property
    def base_location(self):
        return os.fspath(settings.MICRO_OUVERT_ROOT)

    @property
    def location(self):
        return os.path.abspath(self.base_location)

    def url(self, name):
        raise ValueError("Les médias Micro Ouvert doivent passer par la vue protégée.")


def stockage_micro_ouvert():
    """Fabrique sérialisable par les migrations Django (même motif que stockage_depots)."""
    return StockageMicroOuvert()


class _UrlProtegeeMixin:
    @property
    def url(self):
        self._require_file()
        if not self.instance or self.instance.pk is None:
            raise ValueError("Impossible de construire l'URL d'un média sans identifiant.")
        return reverse("micro_ouvert_media", kwargs={
            "rep_id": self.instance.pk,
            "kind": self.field.name,
        })


class MediaPriveFieldFile(_UrlProtegeeMixin, FieldFile):
    pass


class MediaPriveImageFieldFile(_UrlProtegeeMixin, ImageFieldFile):
    pass


class ChampMediaPrive(models.FileField):
    """FileField stocké dans MICRO_OUVERT_ROOT dont .url pointe vers la vue protégée."""
    attr_class = MediaPriveFieldFile


class ChampImagePrivee(models.ImageField):
    """ImageField stocké dans MICRO_OUVERT_ROOT dont .url pointe vers la vue protégée."""
    attr_class = MediaPriveImageFieldFile


def peut_voir_media(user, rep):
    """Politique d'autorisation alignée strictement sur les règles actuelles du projet.

    Ne modifie ni les valeurs par défaut ni la sémantique existante des consentements :
    - Propriétaire connecté : toujours autorisé (même si non publié ou sans consentement).
    - Autre utilisateur connecté ou visiteur anonyme : autorisé uniquement si la réponse
      est publiée et porte un consentement de diffusion publique (consent_profil ou
      consent_accueil — voir CONS-02 en attente d'arbitrage produit).
    """
    if user is not None and getattr(user, "is_authenticated", False) and user.pk == rep.user_id:
        return True
    if not rep.user.is_active:
        return False
    return bool(rep.publie and (rep.consent_profil or rep.consent_accueil))


def _est_public_revocable(rep):
    return bool(rep.publie and (rep.consent_profil or rep.consent_accueil))


def resoudre_chemin_sur(racine, nom_relatif):
    """Résout ``nom_relatif`` strictement à l'intérieur de ``racine``.

    Bloque toute traversée de répertoire, chemin absolu, octet nul, antislash,
    lecteur Windows et tout lien symbolique (intermédiaire ou terminal).
    Retourne ``(chemin_absolu_Path, chemin_relatif_posix)`` ou ``(None, None)``.
    """
    if not isinstance(nom_relatif, str) or not nom_relatif:
        return None, None
    if "\x00" in nom_relatif or "\\" in nom_relatif:
        return None, None

    rel = PurePosixPath(nom_relatif)
    if rel.is_absolute() or not rel.parts:
        return None, None
    if ":" in rel.parts[0] or Path(nom_relatif).is_absolute():
        return None, None
    if any(part in ("", ".", "..") for part in rel.parts):
        return None, None

    racine_path = Path(racine)
    if not racine_path.exists():
        return None, None
    try:
        racine_reelle = racine_path.resolve(strict=True)
    except OSError:
        return None, None

    # Refuser tout lien symbolique sur un segment du chemin ou sur le fichier cible.
    courant = racine_reelle
    for part in rel.parts:
        courant = courant / part
        if courant.is_symlink():
            logger.warning("Accès média refusé : lien symbolique détecté (%s)", part)
            return None, None

    try:
        cible_reelle = courant.resolve(strict=True)
    except OSError:
        return None, None

    try:
        relatif_final = cible_reelle.relative_to(racine_reelle)
    except ValueError:
        return None, None

    if not cible_reelle.is_file():
        return None, None

    return cible_reelle, relatif_final.as_posix()


def _resoudre_media(nom_relatif):
    """Résout un média dans MICRO_OUVERT_ROOT (et éventuellement le fallback transitoire si activé)."""
    chemin, relatif = resoudre_chemin_sur(settings.MICRO_OUVERT_ROOT, nom_relatif)
    if chemin is not None:
        return chemin, relatif, "prive"

    # Compatibilité transitoire DÉSACTIVÉE par défaut : si activée explicitement pendant une
    # fenêtre de migration, ne lit jamais hors de MEDIA_ROOT/qdj/ et conserve les contrôles.
    if getattr(settings, "MICRO_OUVERT_FALLBACK_MEDIA", False):
        if isinstance(nom_relatif, str) and nom_relatif.startswith("qdj/"):
            chemin_leg, relatif_leg = resoudre_chemin_sur(settings.MEDIA_ROOT, nom_relatif)
            if chemin_leg is not None:
                return chemin_leg, relatif_leg, "media_legacy"

    return None, None, None


def _type_mime_sur(chemin, kind):
    ext = chemin.suffix.lower()
    if ext == ".webm" and kind == "audio":
        return "audio/webm"
    return _MIME_PAR_EXT.get(ext, "application/octet-stream")


def _appliquer_entetes_securite(response, est_public):
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = _CSP_MEDIA
    response["Vary"] = "Cookie"
    if est_public:
        # Média consenti publiquement mais révocable : jamais public/immutable longue durée.
        response["Cache-Control"] = "private, no-cache, must-revalidate"
    else:
        response["Cache-Control"] = "private, no-store"


def _parser_range(entete, taille):
    """Parse une plage unique RFC 7233 ``bytes=start-end``.

    Retourne :
    - ``("none", None, None)`` si aucune plage ou unité non gérée / multi-plages ;
    - ``("ok", debut, fin)`` si la plage est satisfaisable ;
    - ``("invalid", None, None)`` si une plage ``bytes=`` est syntaxiquement invalide ou hors bornes.
    """
    if not entete:
        return "none", None, None
    entete = entete.strip()
    if not entete.lower().startswith("bytes="):
        return "none", None, None
    # Multi-plages (ex. bytes=0-1, 4-5) : repli RFC 7233 vers 200 complet.
    if "," in entete:
        return "none", None, None

    m = _RANGE_RE.match(entete)
    if not m:
        return "invalid", None, None
    brut_debut, brut_fin = m.group(1), m.group(2)
    if not brut_debut and not brut_fin:
        return "invalid", None, None
    if taille <= 0:
        return "invalid", None, None

    if brut_debut:
        debut = int(brut_debut)
        if debut >= taille:
            return "invalid", None, None
        fin = min(int(brut_fin), taille - 1) if brut_fin else taille - 1
        if fin < debut:
            return "invalid", None, None
        return "ok", debut, fin

    # Suffixe : bytes=-N (les N derniers octets)
    suffixe = int(brut_fin)
    if suffixe <= 0:
        return "invalid", None, None
    debut = max(0, taille - suffixe)
    return "ok", debut, taille - 1


def _iterer_plage(chemin, debut, longueur):
    with chemin.open("rb") as f:
        f.seek(debut)
        restant = longueur
        while restant > 0:
            bloc = f.read(min(_TAILLE_BLOC, restant))
            if not bloc:
                break
            restant -= len(bloc)
            yield bloc


def servir_fichier_prive(request, nom_relatif, kind, *, est_public=True, autoriser_fallback_legacy=False):
    """Résout et diffuse de façon sûre un média stocké sous MICRO_OUVERT_ROOT (X-Accel ou Range)."""
    if kind not in TYPES_MEDIAS or not nom_relatif:
        raise Http404

    if autoriser_fallback_legacy:
        chemin_absolu, relatif_posix, source = _resoudre_media(nom_relatif)
    else:
        chemin_absolu, relatif_posix = resoudre_chemin_sur(settings.MICRO_OUVERT_ROOT, nom_relatif)
        source = "prive" if chemin_absolu is not None else None

    if chemin_absolu is None:
        raise Http404

    content_type = _type_mime_sur(chemin_absolu, kind)

    # Mode Nginx X-Accel-Redirect (production OVH) : Nginx gère sendfile et HTTP Range nativement.
    prefixe_accel = (getattr(settings, "MICRO_OUVERT_ACCEL_PREFIX", "") or "").strip()
    if prefixe_accel and source == "prive":
        if not prefixe_accel.endswith("/"):
            prefixe_accel += "/"
        cible_accel = prefixe_accel + "/".join(
            quote(seg, safe="") for seg in PurePosixPath(relatif_posix).parts
        )
        resp = HttpResponse(status=200, content_type=content_type)
        resp["X-Accel-Redirect"] = cible_accel
        resp["Accept-Ranges"] = "bytes"
        _appliquer_entetes_securite(resp, est_public)
        return resp

    # Mode diffusion directe Django (dev local, tests, ou avant activation X-Accel-Redirect)
    try:
        taille = chemin_absolu.stat().st_size
    except OSError:
        raise Http404

    statut_range, debut, fin = _parser_range(request.headers.get("Range", ""), taille)
    if statut_range == "invalid":
        resp = HttpResponse(status=416)
        resp["Content-Range"] = f"bytes */{taille}"
        resp["Accept-Ranges"] = "bytes"
        _appliquer_entetes_securite(resp, est_public)
        return resp

    if statut_range == "ok":
        longueur = fin - debut + 1
        if request.method == "HEAD":
            resp = HttpResponse(status=206, content_type=content_type)
        else:
            resp = StreamingHttpResponse(
                _iterer_plage(chemin_absolu, debut, longueur),
                status=206,
                content_type=content_type,
            )
        resp["Content-Range"] = f"bytes {debut}-{fin}/{taille}"
        resp["Content-Length"] = str(longueur)
        resp["Accept-Ranges"] = "bytes"
        _appliquer_entetes_securite(resp, est_public)
        return resp

    if request.method == "HEAD":
        resp = HttpResponse(status=200, content_type=content_type)
    else:
        resp = FileResponse(chemin_absolu.open("rb"), content_type=content_type)
    resp["Content-Length"] = str(taille)
    resp["Accept-Ranges"] = "bytes"
    _appliquer_entetes_securite(resp, est_public)
    return resp


def servir_media_micro_ouvert(request, rep, kind):
    """Contrôle les permissions et diffuse un média Micro Ouvert (Nginx X-Accel ou Django Range)."""
    if kind not in TYPES_MEDIAS:
        raise Http404

    if not peut_voir_media(request.user, rep):
        raise Http404

    champ = getattr(rep, kind, None)
    nom_relatif = getattr(champ, "name", "") if champ else ""
    if not nom_relatif:
        raise Http404

    return servir_fichier_prive(
        request,
        nom_relatif,
        kind,
        est_public=_est_public_revocable(rep),
        autoriser_fallback_legacy=True,
    )


def peut_voir_media_vouch(user, vouch):
    """Un témoignage audio/vidéo de vouch est visible sur le portrait public de la cible,
    sauf si la cible l'a masqué ou si l'un des comptes est inactif / en attente C1."""
    est_acteur = (
        user is not None
        and getattr(user, "is_authenticated", False)
        and (user.pk in (vouch.cible_id, vouch.source_id) or getattr(user, "is_staff", False))
    )
    if est_acteur:
        return True
    if not vouch.cible.is_active or not vouch.source.is_active:
        return False
    if vouch.masque_par_cible:
        return False
    from .models import JetonActivationProfil
    if JetonActivationProfil.objects.filter(user_id=vouch.cible_id, utilise_le__isnull=True).exists():
        return False
    return True


def servir_media_vouch(request, vouch, kind):
    """Contrôle les permissions et diffuse un média (vidéo/audio/vignette) d'un Vouch."""
    if kind not in TYPES_MEDIAS or not peut_voir_media_vouch(request.user, vouch):
        raise Http404
    champ = getattr(vouch, kind, None)
    nom_relatif = getattr(champ, "name", "") if champ else ""
    if not nom_relatif:
        raise Http404
    return servir_fichier_prive(
        request,
        nom_relatif,
        kind,
        est_public=not vouch.masque_par_cible,
        autoriser_fallback_legacy=False,
    )


def servir_media_cercle_accueil(request, mot, kind):
    """Diffuse un média du Cercle d'accueil uniquement si le jeton est actif ou pour un acteur légitime."""
    if kind not in TYPES_MEDIAS:
        raise Http404
    inv = mot.invitation
    user = request.user
    est_acteur = (
        user is not None
        and getattr(user, "is_authenticated", False)
        and (
            user.pk in (mot.auteur_id, inv.parrain_id, inv.utilisee_par_id)
            or getattr(user, "is_staff", False)
        )
    )
    if inv.utilisee_par_id and not est_acteur:
        raise Http404
    champ = getattr(mot, kind, None)
    nom_relatif = getattr(champ, "name", "") if champ else ""
    if not nom_relatif:
        raise Http404
    return servir_fichier_prive(
        request,
        nom_relatif,
        kind,
        est_public=False,
        autoriser_fallback_legacy=False,
    )


# ── Cycle de vie transactionnel des médias privés (Vague 3.2 / CONS-03) ──────


def fichier_encore_reference(nom_relatif, *, relatif_posix=None, exclure_pk=None, using=None):
    """Retourne True si au moins une ReponseQDJ référence encore ce chemin relatif."""
    if not isinstance(nom_relatif, str) or not nom_relatif:
        return False

    from .models import ReponseQDJ

    noms = {nom_relatif}
    if isinstance(relatif_posix, str) and relatif_posix:
        noms.add(relatif_posix)

    qs = ReponseQDJ.objects.using(using or DEFAULT_DB_ALIAS).filter(
        Q(video__in=noms) | Q(audio__in=noms) | Q(thumbnail__in=noms)
    )
    if exclure_pk is not None:
        qs = qs.exclude(pk=exclure_pk)
    return qs.exists()


def supprimer_fichier_prive_si_inutilise(nom_relatif, *, storage=None, using=None):
    """Supprime un fichier dans MICRO_OUVERT_ROOT s'il n'est plus référencé en base.

    Propriétés :
    - Ne touche jamais un fichier hors MICRO_OUVERT_ROOT (voûte, /media/, liens symboliques).
    - Ne supprime jamais un fichier encore référencé par une ReponseQDJ (échec sûr si DB KO).
    - Idempotent si le fichier est déjà absent du disque.
    - N'interrompt jamais un appelant ni un hook on_commit en cas d'erreur stockage.
    """
    if not isinstance(nom_relatif, str) or not nom_relatif:
        return False

    stockage = storage or stockage_micro_ouvert()
    racine = Path(stockage.location)
    chemin_absolu, relatif_posix = resoudre_chemin_sur(racine, nom_relatif)
    if chemin_absolu is None:
        # Fichier déjà absent, hors MICRO_OUVERT_ROOT, lien symbolique ou chemin invalide.
        return False

    try:
        if fichier_encore_reference(nom_relatif, relatif_posix=relatif_posix, using=using):
            logger.info(
                "Conservation du média privé %s : encore référencé par une réponse.",
                relatif_posix,
            )
            return False
    except Exception:
        logger.exception(
            "Vérification des références impossible pour %s : suppression annulée par précaution.",
            relatif_posix,
        )
        return False

    try:
        stockage.delete(relatif_posix)
        return True
    except Exception:
        logger.exception("Suppression impossible du média privé %s", relatif_posix)
        return False


def supprimer_fichiers_prives_si_inutilises(noms_relatifs, *, storage=None, using=None):
    """Supprime une collection de fichiers privés devenus inutilisés (idempotent)."""
    vus = set()
    supprimes = 0
    for nom in noms_relatifs:
        if not isinstance(nom, str) or not nom or nom in vus:
            continue
        vus.add(nom)
        if supprimer_fichier_prive_si_inutilise(nom, storage=storage, using=using):
            supprimes += 1
    return supprimes


class _GardeNouveauxFichiers:
    """Nettoie les fichiers nouvellement écrits si la transaction est annulée (rollback).

    Attaché à la fermeture d'un hook ``transaction.on_commit`` :
    - en cas de commit, ``valider()`` marque les fichiers comme définitifs ;
    - en cas de rollback (ou d'échec direct de ``save()``), ``nettoyer()`` supprime
      les fichiers orphelins strictement dans la racine où ils ont été écrits.
    """

    def __init__(self, entrees):
        self._entrees = list(entrees)
        self._valide = False
        self._nettoye = False

    def valider(self):
        self._valide = True

    def nettoyer(self):
        if self._valide or self._nettoye:
            return
        self._nettoye = True
        for stockage, racine, nom_relatif in self._entrees:
            chemin_absolu, relatif_posix = resoudre_chemin_sur(racine, nom_relatif)
            if chemin_absolu is None:
                continue
            try:
                racine_stockage = Path(stockage.location)
                if racine_stockage.exists() and racine_stockage.resolve() == racine.resolve():
                    stockage.delete(relatif_posix)
                else:
                    chemin_absolu.unlink(missing_ok=True)
            except Exception:
                logger.exception(
                    "Nettoyage impossible du média privé orphelin %s", nom_relatif
                )

    def __del__(self):
        self.nettoyer()


def remplacer_medias_reponse(rep, champs_medias, *, save_kwargs=None):
    """Remplace atomiquement les médias (video, audio, thumbnail) d'une ReponseQDJ.

    Garanties :
    1. Les anciens fichiers ne sont jamais supprimés avant validation de la transaction.
    2. Les nouveaux fichiers sont écrits en premier ; si une écriture ou l'enregistrement
       en base échoue, ou si la transaction englobante est annulée (rollback), tous les
       nouveaux fichiers écrits sont nettoyés et les anciens restent intacts.
    3. Après commit, les anciens fichiers remplacés ou vidés sont supprimés uniquement
       s'ils ne sont plus référencés par aucune ReponseQDJ dans MICRO_OUVERT_ROOT.
    """
    for nom_champ in champs_medias:
        if nom_champ not in TYPES_MEDIAS:
            raise ValueError(f"Champ média inconnu pour ReponseQDJ : {nom_champ}")

    if not champs_medias:
        rep.save(**(save_kwargs or {}))
        return {}

    using = rep._state.db or DEFAULT_DB_ALIAS
    anciens = {
        nom_champ: (getattr(rep, nom_champ).name or "")
        for nom_champ in champs_medias
    }

    nouveaux_assignes = {}
    nouveaux_ecrits = []

    try:
        for nom_champ, valeur in champs_medias.items():
            if valeur is None or valeur == "":
                nouveaux_assignes[nom_champ] = ""
                continue
            champ = rep._meta.get_field(nom_champ)
            stockage = champ.storage
            racine = Path(stockage.location)
            chemin_cible = champ.generate_filename(rep, valeur.name)
            nouveau_nom = stockage.save(chemin_cible, valeur)

            # Ne marquer comme orphelin nettoyable que si aucune autre ligne ne le référençait déjà.
            try:
                deja_reference = fichier_encore_reference(nouveau_nom, using=using)
            except Exception:
                deja_reference = True
            if not deja_reference:
                nouveaux_ecrits.append((stockage, racine, nouveau_nom))

            nouveaux_assignes[nom_champ] = nouveau_nom
    except Exception:
        _GardeNouveauxFichiers(nouveaux_ecrits).nettoyer()
        raise

    garde = _GardeNouveauxFichiers(nouveaux_ecrits)
    for nom_champ, nouvelle_valeur in nouveaux_assignes.items():
        setattr(rep, nom_champ, nouvelle_valeur)

    try:
        rep.save(**(save_kwargs or {}))
    except Exception:
        for nom_champ, ancien_nom in anciens.items():
            setattr(rep, nom_champ, ancien_nom)
        garde.nettoyer()
        raise

    valeurs_courantes = {
        getattr(rep, k).name for k in TYPES_MEDIAS if getattr(rep, k)
    }
    anciens_a_supprimer = []
    for ancien_nom in anciens.values():
        if (
            ancien_nom
            and ancien_nom not in valeurs_courantes
            and ancien_nom not in anciens_a_supprimer
        ):
            anciens_a_supprimer.append(ancien_nom)

    def _apres_commit():
        garde.valider()
        if anciens_a_supprimer:
            supprimer_fichiers_prives_si_inutilises(anciens_a_supprimer, using=using)

    transaction.on_commit(_apres_commit, using=using)
    return dict(nouveaux_assignes)


def _on_reponse_qdj_post_delete(sender, instance, using, **kwargs):
    """Planifie la suppression post-commit des médias privés d'une ReponseQDJ supprimée."""
    noms = []
    for nom_champ in TYPES_MEDIAS:
        champ = getattr(instance, nom_champ, None)
        nom = getattr(champ, "name", "") if champ else ""
        if nom and nom not in noms:
            noms.append(nom)
    if not noms:
        return

    db = using or DEFAULT_DB_ALIAS
    transaction.on_commit(
        lambda liste=noms, alias=db: supprimer_fichiers_prives_si_inutilises(
            liste, using=alias
        ),
        using=db,
    )


def connecter_signaux_cycle_vie():
    """Branche de manière idempotente le nettoyage post-commit à la suppression d'une ReponseQDJ."""
    from .models import ReponseQDJ

    post_delete.connect(
        _on_reponse_qdj_post_delete,
        sender=ReponseQDJ,
        dispatch_uid="profiles_reponse_qdj_post_delete_medias",
    )
