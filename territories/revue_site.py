"""API de revue et d'annotations en temps réel sur neovillage.org et almanak.neovillage.org.

Sécurité :
- Strictement réservée aux éditeurs et superadmins connectés (401/403 sinon).
- CORS strictement limité aux origines autorisées (jamais '*' avec credentials).
- Pour toute écriture (POST/PATCH/DELETE), exige l'en-tête non-simple `X-Requested-With: AlmanakRevue`
  et une origine autorisée (protège contre toute requête CSRF cross-origin).
- Aucune donnée personnelle sensible exposée ; `Cache-Control: no-store, private`.
"""

from __future__ import annotations

import json

from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from accounts.session_api import _origin_autorise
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


def _appliquer_cors(request, response: HttpResponse) -> HttpResponse:
    origin = _origin_autorise((request.META.get("HTTP_ORIGIN") or "").strip())
    if origin:
        response["Access-Control-Allow-Origin"] = origin
        response["Access-Control-Allow-Credentials"] = "true"
        response["Access-Control-Allow-Methods"] = "GET, POST, PATCH, DELETE, OPTIONS"
        response["Access-Control-Allow-Headers"] = "Content-Type, X-Requested-With"
        response["Access-Control-Max-Age"] = "600"
    response["Vary"] = "Origin, Cookie"
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    return response


def _est_autorise(user) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    profile = UserProfile.objects.filter(user=user).first()
    if not profile:
        return False
    return bool(profile.is_superadmin() or profile.is_editeur())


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
        raw = request.body[:16384]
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


def _serialiser(c: CommentaireSite) -> dict:
    auteur = (c.auteur.first_name or "").strip() or c.auteur.username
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
        "statut": c.statut,
        "cree_le": timezone.localtime(c.cree_le).strftime("%Y-%m-%d %H:%M"),
        "resolu_le": timezone.localtime(c.resolu_le).strftime("%Y-%m-%d %H:%M") if c.resolu_le else None,
    }


def _exporter_markdown(items: list[CommentaireSite]) -> str:
    if not items:
        return "# Revue en direct — aucun commentaire ouvert\n"
    lignes = ["# Commentaires de revue en direct (#siteneovillage)", ""]
    for c in items:
        case = "x" if c.statut == CommentaireSite.RESOLU else " "
        dt = timezone.localtime(c.cree_le).strftime("%Y-%m-%d %H:%M")
        cible = f"`{c.domaine}{c.chemin}`"
        if c.selecteur:
            cible += f" · `{c.selecteur}`"
        if c.viewport:
            cible += f" ({c.viewport})"
        extrait = f" — « {c.extrait} »" if c.extrait else ""
        lignes.append(
            f"- [{case}] **#{c.id} [{c.get_categorie_display()}]** {cible}{extrait} ({dt})\n"
            f"  > {c.texte}"
        )
    return "\n".join(lignes) + "\n"


@csrf_exempt
@never_cache
@require_http_methods(["GET", "POST", "OPTIONS"])
def api_revue_commentaires(request):
    if request.method == "OPTIONS":
        return _appliquer_cors(request, HttpResponse(status=204))

    if not request.user.is_authenticated:
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Connexion requise."}, status=401))
    if not _est_autorise(request.user):
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Accès réservé aux éditeurs."}, status=403))

    if request.method == "GET":
        qs = CommentaireSite.objects.select_related("auteur").all()
        statut = (request.GET.get("statut") or "ouvert").strip().lower()
        if statut in STATUTS_VALIDES:
            qs = qs.filter(statut=statut)
        domaine = (request.GET.get("domaine") or "").strip().lower()
        if domaine:
            qs = qs.filter(domaine=domaine)
        chemin = (request.GET.get("chemin") or "").strip()
        if chemin:
            qs = qs.filter(chemin=_nettoyer_chemin(chemin))
        items = list(qs[:100])
        if (request.GET.get("format") or "").strip().lower() == "md":
            resp = HttpResponse(_exporter_markdown(items), content_type="text/markdown; charset=utf-8")
            return _appliquer_cors(request, resp)
        nb_ouverts_total = CommentaireSite.objects.filter(statut=CommentaireSite.OUVERT).count()
        return _appliquer_cors(request, JsonResponse({
            "ok": True,
            "nb_ouverts_total": nb_ouverts_total,
            "commentaires": [_serialiser(c) for c in items],
        }))

    # POST : créer un commentaire en direct
    err_secu = _verifier_ecriture_sure(request)
    if err_secu:
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": err_secu}, status=403))

    data = _parse_json(request)
    if data is None or not isinstance(data, dict):
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "JSON invalide."}, status=400))

    texte = str(data.get("texte") or "").strip()
    if len(texte) < 2:
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Le commentaire est vide."}, status=400))

    categorie = str(data.get("categorie") or CommentaireSite.IDEE).strip().lower()
    if categorie not in CATEGORIES_VALIDES:
        categorie = CommentaireSite.IDEE

    commentaire = CommentaireSite.objects.create(
        auteur=request.user,
        domaine=_nettoyer_domaine(str(data.get("domaine") or "neovillage.org")),
        chemin=_nettoyer_chemin(str(data.get("chemin") or "/")),
        selecteur=str(data.get("selecteur") or "").strip()[:300],
        extrait=str(data.get("extrait") or "").strip()[:240],
        viewport=str(data.get("viewport") or "").strip()[:64],
        categorie=categorie,
        texte=texte[:2000],
    )
    return _appliquer_cors(request, JsonResponse({
        "ok": True,
        "commentaire": _serialiser(commentaire),
    }, status=201))


@csrf_exempt
@never_cache
@require_http_methods(["PATCH", "DELETE", "OPTIONS"])
def api_revue_commentaire_detail(request, pk: int):
    if request.method == "OPTIONS":
        return _appliquer_cors(request, HttpResponse(status=204))

    if not request.user.is_authenticated:
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Connexion requise."}, status=401))
    if not _est_autorise(request.user):
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Accès réservé aux éditeurs."}, status=403))

    err_secu = _verifier_ecriture_sure(request)
    if err_secu:
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": err_secu}, status=403))

    commentaire = CommentaireSite.objects.select_related("auteur").filter(pk=pk).first()
    if not commentaire:
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Commentaire introuvable."}, status=404))

    if request.method == "DELETE":
        commentaire.delete()
        return _appliquer_cors(request, JsonResponse({"ok": True, "supprime": pk}))

    data = _parse_json(request)
    if data is None or not isinstance(data, dict):
        return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "JSON invalide."}, status=400))

    champs = []
    if "statut" in data:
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
        if len(nouveau_texte) < 2:
            return _appliquer_cors(request, JsonResponse({"ok": False, "erreur": "Texte trop court."}, status=400))
        commentaire.texte = nouveau_texte[:2000]
        champs.append("texte")

    if "categorie" in data:
        cat = str(data.get("categorie") or "").strip().lower()
        if cat in CATEGORIES_VALIDES:
            commentaire.categorie = cat
            champs.append("categorie")

    if champs:
        champs.append("modifie_le")
        commentaire.save(update_fields=list(dict.fromkeys(champs)))

    return _appliquer_cors(request, JsonResponse({
        "ok": True,
        "commentaire": _serialiser(commentaire),
    }))
