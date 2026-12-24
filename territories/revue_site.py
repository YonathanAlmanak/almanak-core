"""API & Boîte de réception Bêta — retours temps réel (vocal, texte, capture) sur neovillage.org & almanak.

Sécurité & confidentialité (Loi 25) :
- Pendant la phase bêta (`ALMANAK_REVUE_BETA_OUVERTE=1`, défaut actif), tout membre connecté
  peut déposer un retour (texte, vocal MediaRecorder et/ou capture d'écran) et consulter/modifier
  UNIQUEMENT ses propres retours.
- Les éditeurs et superadmins voient TOUS les retours (widget + Boîte de réception `/revue-site/`),
  peuvent les marquer résolus, ajouter des transcriptions et exporter en `#siteneovillage`.
- Les visiteurs non connectés reçoivent 401 et ne voient rien sur le site.
- Les médias privés (audios et captures nettoyées sans EXIF) sont stockés hors `/media/`
  (`/opt/almanak/data/revue_site` en production) et servis uniquement via Django authentifié
  avec prise en charge HTTP `Range` (Safari/iPhone).
- CORS strict sur liste blanche + en-tête non-simple `X-Requested-With: AlmanakRevue` sur toute mutation.
"""

from __future__ import annotations

import io
import json
import os
import uuid
from collections import OrderedDict
from pathlib import Path

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from PIL import Image, ImageOps, UnidentifiedImageError

from accounts.session_api import _origin_autorise
from profiles.medias_prives import _iterer_plage, _parser_range, resoudre_chemin_sur
from profiles.models import UserProfile
from .models import CommentaireSite

CATEGORIES_VALIDES = frozenset(code for code, _ in CommentaireSite.CATEGORIES)
STATUTS_VALIDES = frozenset(code for code, _ in CommentaireSite.STATUTS)
DOMAINES_AUTORISES = frozenset({
    "neovillage.org",
    "www.neovillage.org",
    "almanak.neovillage.org",
    "test.neovillage.org",
    "localhost",
    "127.0.0.1",
})

MAX_AUDIO_OCTETS = 15 * 1024 * 1024   # 15 Mo
MAX_IMAGE_OCTETS = 8 * 1024 * 1024    # 8 Mo
MAX_IMAGE_DIM = 1920

AUDIO_MIMES_AUTORISES = {
    "audio/webm": ".webm",
    "video/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
}


def revue_beta_ouverte() -> bool:
    """True pendant la phase bêta (tout membre connecté peut déposer ses retours)."""
    brut = os.environ.get("ALMANAK_REVUE_BETA_OUVERTE", "1").strip().lower()
    return brut not in ("0", "false", "non", "no", "off")


def racine_medias_revue() -> Path:
    """Dossier privé hors webroot pour les vocaux et captures bêta."""
    custom = getattr(settings, "REVUE_SITE_MEDIA_ROOT", None) or os.environ.get("REVUE_SITE_MEDIA_ROOT")
    if custom:
        racine = Path(custom)
    else:
        opt_data = Path("/opt/almanak/data/revue_site")
        # En production OVH, /opt/almanak/data appartient à root:root (755) mais le sous-dossier
        # revue_site appartient à almanak:almanak (750) : vérifier d'abord le sous-dossier lui-même !
        if (opt_data.exists() and os.access(opt_data, os.W_OK)) or (
            opt_data.parent.exists() and os.access(opt_data.parent, os.W_OK)
        ):
            racine = opt_data
        else:
            racine = Path(settings.BASE_DIR) / "data" / "revue_site"
    racine.mkdir(parents=True, exist_ok=True)
    return racine


def _appliquer_cors(request, response: HttpResponse) -> HttpResponse:
    origin = _origin_autorise((request.META.get("HTTP_ORIGIN") or "").strip())
    if origin:
        response["Access-Control-Allow-Origin"] = origin
        response["Access-Control-Allow-Credentials"] = "true"
        response["Access-Control-Allow-Methods"] = "GET, POST, PATCH, DELETE, OPTIONS"
        response["Access-Control-Allow-Headers"] = "Content-Type, X-Requested-With, Range"
        response["Access-Control-Max-Age"] = "600"
    response["Vary"] = "Origin, Cookie"
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    return response


def _est_editeur_ou_superadmin(user) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    profile = UserProfile.objects.filter(user=user).first()
    if not profile:
        return False
    return bool(profile.is_superadmin() or profile.is_editeur())


def _peut_participer_revue(user) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False
    return _est_editeur_ou_superadmin(user) or revue_beta_ouverte()


def _verifier_ecriture_sure(request) -> str | None:
    """Vérifie origine autorisée + en-tête anti-CSRF pour les mutations cross-origin."""
    origin = (request.META.get("HTTP_ORIGIN") or "").strip()
    if origin and not _origin_autorise(origin):
        return "Origine non autorisée."
    if (request.META.get("HTTP_X_REQUESTED_WITH") or "").strip() != "AlmanakRevue":
        return "En-tête de sécurité manquant."
    return None


def _parse_json(request):
    try:
        raw = request.body[:32768]
        return json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _nettoyer_chemin(chemin: str) -> str:
    c = (chemin or "/").strip().split("?", 1)[0].split("#", 1)[0]
    if not c.startswith("/"):
        c = "/" + c
    return c[:300]


def _nettoyer_domaine(domaine: str) -> str:
    d = (domaine or "neovillage.org").strip().lower().split(":", 1)[0][:120]
    return d if d in DOMAINES_AUTORISES else "neovillage.org"


def _normaliser_mime(mime: str) -> str:
    return (mime or "").split(";", 1)[0].strip().lower()


def _sauver_audio(fichier) -> tuple[str, str]:
    """Valide et enregistre un vocal MediaRecorder dans le stockage privé."""
    if fichier.size > MAX_AUDIO_OCTETS:
        raise ValueError("Le vocal dépasse la limite de 15 Mo.")
    mime = _normaliser_mime(getattr(fichier, "content_type", ""))
    ext = AUDIO_MIMES_AUTORISES.get(mime)
    if not ext:
        nom_orig = (getattr(fichier, "name", "") or "").lower()
        for candidate_ext, candidate_mime in (
            (".webm", "audio/webm"), (".m4a", "audio/mp4"), (".mp4", "audio/mp4"),
            (".ogg", "audio/ogg"), (".mp3", "audio/mpeg"), (".wav", "audio/wav"),
        ):
            if nom_orig.endswith(candidate_ext):
                ext = candidate_ext
                mime = candidate_mime
                break
    if not ext:
        raise ValueError("Format audio non supporté (WebM, M4A, OGG, MP3 ou WAV attendu).")
    if mime == "video/webm":
        mime = "audio/webm"
    nom_relatif = f"audio_{timezone.now():%Y%m%d}_{uuid.uuid4().hex[:12]}{ext}"
    cible = racine_medias_revue() / nom_relatif
    with open(cible, "wb") as out:
        for bloc in fichier.chunks():
            out.write(bloc)
    return nom_relatif, mime


def _sauver_capture(fichier) -> tuple[str, str]:
    """Valide, redimensionne (max 1920 px) et ré-encode une capture image sans EXIF."""
    if fichier.size > MAX_IMAGE_OCTETS:
        raise ValueError("La capture dépasse la limite de 8 Mo.")
    brut = fichier.read()
    try:
        img = Image.open(io.BytesIO(brut))
        img.verify()
        img = Image.open(io.BytesIO(brut))
        img = ImageOps.exif_transpose(img)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValueError("Fichier image invalide ou corrompu.") from exc

    if img.width > MAX_IMAGE_DIM or img.height > MAX_IMAGE_DIM:
        img.thumbnail((MAX_IMAGE_DIM, MAX_IMAGE_DIM), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    if img.mode in ("RGBA", "LA", "P"):
        img.convert("RGBA").save(buf, format="PNG", optimize=True)
        ext, mime = ".png", "image/png"
    else:
        img.convert("RGB").save(buf, format="JPEG", quality=84, optimize=True)
        ext, mime = ".jpg", "image/jpeg"

    nom_relatif = f"capture_{timezone.now():%Y%m%d}_{uuid.uuid4().hex[:12]}{ext}"
    cible = racine_medias_revue() / nom_relatif
    cible.write_bytes(buf.getvalue())
    return nom_relatif, mime


def _supprimer_fichier_prive(nom_relatif: str) -> None:
    if not nom_relatif:
        return
    try:
        chemin, _ = resoudre_chemin_sur(racine_medias_revue(), nom_relatif)
        if chemin and chemin.is_file():
            chemin.unlink(missing_ok=True)
    except Exception:
        pass


def _formater_duree(secondes: int | None) -> str:
    if secondes is None or secondes < 0:
        return ""
    m, s = divmod(int(secondes), 60)
    return f"{m:02d}:{s:02d}"


def _serialiser(c: CommentaireSite, base_url: str = "") -> dict:
    auteur = (c.auteur.first_name or "").strip() or c.auteur.username
    prefixe = base_url.rstrip("/") if base_url else ""
    audio_url = f"{prefixe}/api/revue-site/media/{c.id}/audio/" if c.audio_relatif else ""
    capture_url = f"{prefixe}/api/revue-site/media/{c.id}/capture/" if c.capture_relatif else ""
    return {
        "id": c.id,
        "auteur": auteur,
        "domaine": c.domaine,
        "chemin": c.chemin,
        "selecteur": c.selecteur,
        "extrait": c.extrait,
        "viewport": c.viewport,
        "categorie": c.categorie,
        "categorie_label": c.get_categorie_display(),
        "texte": c.texte,
        "transcription": c.transcription,
        "audio_url": audio_url,
        "audio_duree_s": c.audio_duree_s,
        "audio_duree_label": _formater_duree(c.audio_duree_s),
        "capture_url": capture_url,
        "statut": c.statut,
        "cree_le": timezone.localtime(c.cree_le).strftime("%Y-%m-%d %H:%M"),
        "resolu_le": timezone.localtime(c.resolu_le).strftime("%Y-%m-%d %H:%M") if c.resolu_le else None,
    }


def exporter_markdown(items: list[CommentaireSite]) -> str:
    if not items:
        return "# Retours bêta en direct — aucun commentaire ouvert\n"
    lignes = ["# Commentaires de revue & retours bêta (#siteneovillage)", ""]
    for c in items:
        case = "x" if c.statut == CommentaireSite.RESOLU else " "
        dt = timezone.localtime(c.cree_le).strftime("%Y-%m-%d %H:%M")
        auteur = (c.auteur.first_name or "").strip() or c.auteur.username
        cible = f"`{c.domaine}{c.chemin}`"
        if c.selecteur:
            cible += f" · `{c.selecteur}`"
        if c.viewport:
            cible += f" ({c.viewport})"
        badges = []
        if c.audio_relatif:
            badges.append(f"🎙 vocal {_formater_duree(c.audio_duree_s)}".strip())
        if c.capture_relatif:
            badges.append("📷 capture")
        meta_medias = f" · {' · '.join(badges)}" if badges else ""
        extrait = f" — « {c.extrait} »" if c.extrait else ""
        lignes.append(
            f"- [{case}] **#{c.id} [{c.get_categorie_display()}]** {cible}{extrait} — *{auteur}, {dt}*{meta_medias}"
        )
        if c.texte:
            lignes.append(f"  > {c.texte}")
        if c.transcription:
            lignes.append(f"  > _Transcription vocale :_ {c.transcription}")
        elif c.audio_relatif and not c.texte:
            lignes.append("  > _Vocal en attente de transcription locale (`revue_site_sync.py`)._")
    return "\n".join(lignes) + "\n"


@csrf_exempt
@never_cache
@require_http_methods(["GET", "POST", "OPTIONS"])
def api_revue_commentaires(request):
    if request.method == "OPTIONS":
        return _appliquer_cors(request, HttpResponse(status=204))

    if not request.user.is_authenticated:
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Connexion requise."}, status=401))
    est_editeur = _est_editeur_ou_superadmin(request.user)
    if not est_editeur and not revue_beta_ouverte():
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Accès réservé aux éditeurs."}, status=403))

    base_url = request.build_absolute_uri("/").rstrip("/")

    if request.method == "GET":
        qs = CommentaireSite.objects.select_related("auteur").all()
        if not est_editeur:
            qs = qs.filter(auteur=request.user)
        statut = (request.GET.get("statut") or "ouvert").strip().lower()
        if statut in STATUTS_VALIDES:
            qs = qs.filter(statut=statut)
        domaine = (request.GET.get("domaine") or "").strip().lower()
        if domaine:
            qs = qs.filter(domaine=domaine)
        chemin = (request.GET.get("chemin") or "").strip()
        if chemin:
            qs = qs.filter(chemin=_nettoyer_chemin(chemin))
        if (request.GET.get("avec_audio") or "").strip() in ("1", "true", "oui"):
            qs = qs.exclude(audio_relatif="")
        items = list(qs[:150])
        if (request.GET.get("format") or "").strip().lower() == "md":
            resp = HttpResponse(exporter_markdown(items), content_type="text/markdown; charset=utf-8")
            return _appliquer_cors(request, resp)
        qs_ouverts = CommentaireSite.objects.filter(statut=CommentaireSite.OUVERT)
        if not est_editeur:
            qs_ouverts = qs_ouverts.filter(auteur=request.user)
        return _appliquer_cors(request, JsonResponse({
            "ok": True,
            "est_editeur": est_editeur,
            "nb_ouverts_total": qs_ouverts.count(),
            "commentaires": [_serialiser(c, base_url=base_url) for c in items],
        }))

    # POST : créer un retour bêta (JSON ou multipart avec audio/capture)
    err_secu = _verifier_ecriture_sure(request)
    if err_secu:
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": err_secu}, status=403))

    ct = (request.META.get("CONTENT_TYPE") or "").lower()
    if ct.startswith("multipart/form-data"):
        data = request.POST
        fichier_audio = request.FILES.get("audio")
        fichier_capture = request.FILES.get("capture")
    else:
        data = _parse_json(request)
        if data is None or not isinstance(data, dict):
            return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "JSON invalide."}, status=400))
        fichier_audio = None
        fichier_capture = None

    texte = str(data.get("texte") or "").strip()
    if len(texte) < 2 and not fichier_audio and not fichier_capture:
        return _appliquer_cors(
            request,
            JsonResponse({"ok": False, "erreur": "Ajoute un texte, un vocal ou une capture."}, status=400),
        )

    categorie = str(data.get("categorie") or CommentaireSite.IDEE).strip().lower()
    if categorie not in CATEGORIES_VALIDES:
        categorie = CommentaireSite.IDEE

    audio_relatif, audio_mime, audio_duree_s = "", "", None
    capture_relatif, capture_mime = "", ""
    try:
        if fichier_audio:
            audio_relatif, audio_mime = _sauver_audio(fichier_audio)
            duree_brute = str(data.get("audio_duree_s") or "").strip()
            if duree_brute.isdigit():
                audio_duree_s = min(int(duree_brute), 3600)
        if fichier_capture:
            capture_relatif, capture_mime = _sauver_capture(fichier_capture)
    except ValueError as err:
        _supprimer_fichier_prive(audio_relatif)
        _supprimer_fichier_prive(capture_relatif)
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": str(err)}, status=400))

    commentaire = CommentaireSite.objects.create(
        auteur=request.user,
        domaine=_nettoyer_domaine(str(data.get("domaine") or "neovillage.org")),
        chemin=_nettoyer_chemin(str(data.get("chemin") or "/")),
        selecteur=str(data.get("selecteur") or "").strip()[:300],
        extrait=str(data.get("extrait") or "").strip()[:240],
        viewport=str(data.get("viewport") or "").strip()[:64],
        categorie=categorie,
        texte=texte[:2000],
        audio_relatif=audio_relatif,
        audio_mime=audio_mime,
        audio_duree_s=audio_duree_s,
        capture_relatif=capture_relatif,
        capture_mime=capture_mime,
        consentement_loi25=True,
    )
    return _appliquer_cors(request, JsonResponse({
        "ok": True,
        "commentaire": _serialiser(commentaire, base_url=base_url),
    }, status=201))


@csrf_exempt
@never_cache
@require_http_methods(["PATCH", "DELETE", "OPTIONS"])
def api_revue_commentaire_detail(request, pk: int):
    if request.method == "OPTIONS":
        return _appliquer_cors(request, HttpResponse(status=204))

    if not request.user.is_authenticated:
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Connexion requise."}, status=401))
    est_editeur = _est_editeur_ou_superadmin(request.user)
    if not est_editeur and not revue_beta_ouverte():
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Accès réservé aux éditeurs."}, status=403))

    err_secu = _verifier_ecriture_sure(request)
    if err_secu:
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": err_secu}, status=403))

    commentaire = CommentaireSite.objects.select_related("auteur").filter(pk=pk).first()
    if not commentaire:
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Commentaire introuvable."}, status=404))

    if not est_editeur and commentaire.auteur_id != request.user.id:
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Tu ne peux modifier que tes propres retours."}, status=403))

    if request.method == "DELETE":
        _supprimer_fichier_prive(commentaire.audio_relatif)
        _supprimer_fichier_prive(commentaire.capture_relatif)
        commentaire.delete()
        return _appliquer_cors(request, JsonResponse({"ok": True, "supprime": pk}))

    data = _parse_json(request)
    if data is None or not isinstance(data, dict):
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "JSON invalide."}, status=400))

    champs = []
    if "statut" in data:
        if not est_editeur:
            return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Seuls les éditeurs changent le statut."}, status=403))
        nouveau = str(data.get("statut") or "").strip().lower()
        if nouveau not in STATUTS_VALIDES:
            return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Statut invalide."}, status=400))
        commentaire.statut = nouveau
        champs.append("statut")
        if nouveau == CommentaireSite.RESOLU:
            commentaire.resolu_par = request.user
            commentaire.resolu_le = timezone.now()
            champs.extend(["resolu_par", "resolu_le"])
        elif nouveau == CommentaireSite.OUVERT:
            commentaire.resolu_par = None
            commentaire.resolu_le = None
            champs.extend(["resolu_par", "resolu_le"])

    if "texte" in data:
        nouveau_texte = str(data.get("texte") or "").strip()
        if len(nouveau_texte) < 2 and not commentaire.audio_relatif and not commentaire.capture_relatif:
            return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Texte trop court."}, status=400))
        commentaire.texte = nouveau_texte[:2000]
        champs.append("texte")

    if "transcription" in data and est_editeur:
        commentaire.transcription = str(data.get("transcription") or "").strip()[:5000]
        champs.append("transcription")

    if "categorie" in data:
        cat = str(data.get("categorie") or "").strip().lower()
        if cat in CATEGORIES_VALIDES:
            commentaire.categorie = cat
            champs.append("categorie")

    if champs:
        champs.append("modifie_le")
        commentaire.save(update_fields=list(dict.fromkeys(champs)))

    base_url = request.build_absolute_uri("/").rstrip("/")
    return _appliquer_cors(request, JsonResponse({
        "ok": True,
        "commentaire": _serialiser(commentaire, base_url=base_url),
    }))


@never_cache
@require_http_methods(["GET", "OPTIONS"])
def api_revue_media(request, pk: int, kind: str):
    """Sert un fichier audio ou une capture privée uniquement à son auteur ou à un éditeur."""
    if request.method == "OPTIONS":
        return _appliquer_cors(request, HttpResponse(status=204))
    if not request.user.is_authenticated:
        return _appliquer_cors(request, HttpResponse("Connexion requise.", status=401))
    if kind not in ("audio", "capture"):
        raise Http404

    commentaire = CommentaireSite.objects.filter(pk=pk).first()
    if not commentaire:
        raise Http404

    est_editeur = _est_editeur_ou_superadmin(request.user)
    if not est_editeur and commentaire.auteur_id != request.user.id:
        return _appliquer_cors(request, HttpResponse("Accès refusé.", status=403))

    nom_relatif = commentaire.audio_relatif if kind == "audio" else commentaire.capture_relatif
    mime = commentaire.audio_mime if kind == "audio" else commentaire.capture_mime
    if not nom_relatif:
        raise Http404

    chemin, _ = resoudre_chemin_sur(racine_medias_revue(), nom_relatif)
    if not chemin or not chemin.is_file():
        raise Http404

    taille = chemin.stat().st_size
    content_type = mime or ("audio/webm" if kind == "audio" else "image/jpeg")

    entete_range = request.META.get("HTTP_RANGE", "")
    etat_range, debut, fin = _parser_range(entete_range, taille)
    if etat_range == "invalid":
        resp = HttpResponse(status=416)
        resp["Content-Range"] = f"bytes */{taille}"
        return _appliquer_cors(request, resp)
    if etat_range == "ok":
        longueur = fin - debut + 1
        resp = StreamingHttpResponse(_iterer_plage(chemin, debut, longueur), status=206, content_type=content_type)
        resp["Content-Length"] = str(longueur)
        resp["Content-Range"] = f"bytes {debut}-{fin}/{taille}"
    else:
        resp = FileResponse(open(chemin, "rb"), content_type=content_type)
        resp["Content-Length"] = str(taille)

    resp["Accept-Ranges"] = "bytes"
    resp["X-Content-Type-Options"] = "nosniff"
    return _appliquer_cors(request, resp)


@login_required
def boite_revue_site(request):
    """Boîte de réception Bêta dans Almanak (/revue-site/) — réservée aux éditeurs et superadmins."""
    if not _est_editeur_ou_superadmin(request.user):
        return HttpResponse("Accès réservé aux éditeurs et superadmins.", status=403)

    statut = (request.GET.get("statut") or "ouvert").strip().lower()
    categorie = (request.GET.get("categorie") or "").strip().lower()
    domaine = (request.GET.get("domaine") or "").strip().lower()

    qs = CommentaireSite.objects.select_related("auteur").all()
    if statut in STATUTS_VALIDES:
        qs = qs.filter(statut=statut)
    if categorie in CATEGORIES_VALIDES:
        qs = qs.filter(categorie=categorie)
    if domaine:
        qs = qs.filter(domaine=domaine)

    base_url = request.build_absolute_uri("/").rstrip("/")
    items = list(qs[:200])

    # Regroupement par page (domaine + chemin), ordre chronologique décroissant
    groupes: OrderedDict[str, list[dict]] = OrderedDict()
    for c in items:
        cle = f"{c.domaine}{c.chemin}"
        groupes.setdefault(cle, []).append(_serialiser(c, base_url=base_url))

    nb_ouverts = CommentaireSite.objects.filter(statut=CommentaireSite.OUVERT).count()
    nb_resolus = CommentaireSite.objects.filter(statut=CommentaireSite.RESOLU).count()
    nb_vocaux = CommentaireSite.objects.filter(statut=CommentaireSite.OUVERT).exclude(audio_relatif="").count()
    nb_a_transcrire = CommentaireSite.objects.filter(
        statut=CommentaireSite.OUVERT,
        transcription="",
    ).exclude(audio_relatif="").count()

    return render(request, "revue_site.html", {
        "groupes": list(groupes.items()),
        "nb_affiches": len(items),
        "nb_ouverts": nb_ouverts,
        "nb_resolus": nb_resolus,
        "nb_vocaux": nb_vocaux,
        "nb_a_transcrire": nb_a_transcrire,
        "statut_actif": statut,
        "categorie_active": categorie,
        "domaine_actif": domaine,
        "categories": CommentaireSite.CATEGORIES,
        "beta_ouverte": revue_beta_ouverte(),
    })
