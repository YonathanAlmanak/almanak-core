"""
Login Flow v2 — clé dans l'appareil.

Trois endpoints relais pour que le navigateur obtienne un mot de passe
d'application Nextcloud sans que le serveur le stocke.

Le serveur sert de pont CORS : il transmet les requêtes et les réponses
sans garder le mot de passe. Le navigateur le range dans localStorage.
"""
import json
import logging

import requests as _http
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods

logger = logging.getLogger(__name__)

INSTANCES_AUTORISEES = {
    "https://atelier.neovillage.org",
    "https://cloud.entretablees.ca",
}

USER_AGENT = "Almanak/1.0 (Login Flow v2)"


def _nc_autorisee(url: str) -> bool:
    return url.rstrip("/") in INSTANCES_AUTORISEES


@login_required
@require_http_methods(["POST"])
def api_nc_connecter_init(request):
    """Étape 1 : demander une URL de connexion et un jeton de sondage."""
    try:
        body = json.loads(request.body)
        nc_url = body.get("nc_url", "").rstrip("/")
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({"erreur": "JSON invalide."}, status=400)

    if not nc_url or not _nc_autorisee(nc_url):
        return JsonResponse(
            {"erreur": "Instance Nextcloud non autorisée."},
            status=403,
        )

    try:
        resp = _http.post(
            f"{nc_url}/index.php/login/v2",
            headers={"User-Agent": USER_AGENT},
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
    except _http.RequestException as exc:
        logger.warning("Login Flow init %s : %s", nc_url, exc)
        return JsonResponse(
            {"erreur": "Impossible de joindre le Nextcloud."},
            status=502,
        )

    return JsonResponse({
        "login": data.get("login", ""),
        "poll": data.get("poll", {}),
    })


@login_required
@require_http_methods(["POST"])
def api_nc_connecter_poll(request):
    """Étape 2 : sonder jusqu'à ce que la personne ait accordé l'accès."""
    try:
        body = json.loads(request.body)
        endpoint = body.get("endpoint", "")
        token = body.get("token", "")
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({"erreur": "JSON invalide."}, status=400)

    if not endpoint or not token:
        return JsonResponse({"erreur": "Paramètres manquants."}, status=400)

    autorisee = any(endpoint.startswith(inst) for inst in INSTANCES_AUTORISEES)
    if not autorisee:
        return JsonResponse(
            {"erreur": "Instance Nextcloud non autorisée."},
            status=403,
        )

    try:
        resp = _http.post(
            endpoint,
            data={"token": token},
            headers={"User-Agent": USER_AGENT},
            timeout=10,
        )
    except _http.RequestException as exc:
        logger.warning("Login Flow poll : %s", exc)
        return JsonResponse(
            {"erreur": "Impossible de joindre le Nextcloud."},
            status=502,
        )

    if resp.status_code == 404:
        return JsonResponse({"en_attente": True})

    if resp.status_code != 200:
        return JsonResponse(
            {"erreur": f"Nextcloud a répondu {resp.status_code}."},
            status=502,
        )

    data = resp.json()
    return JsonResponse({
        "server": data.get("server", ""),
        "loginName": data.get("loginName", ""),
        "appPassword": data.get("appPassword", ""),
    })


@login_required
@require_http_methods(["POST"])
def api_nc_proxy(request):
    """Relais CORS transparent pour les API Nextcloud non couvertes par WebAppPassword.

    Le navigateur envoie sa clé ; le serveur la transmet sans la stocker.
    Limité aux instances autorisées et aux chemins lecture seule (GET/PROPFIND).
    """
    try:
        body = json.loads(request.body)
        nc_url = body.get("nc_url", "").rstrip("/")
        path = body.get("path", "").lstrip("/")
        login_name = body.get("loginName", "")
        app_password = body.get("appPassword", "")
    except (json.JSONDecodeError, AttributeError):
        return JsonResponse({"erreur": "JSON invalide."}, status=400)

    if not nc_url or not _nc_autorisee(nc_url):
        return JsonResponse({"erreur": "Instance non autorisée."}, status=403)

    if not login_name or not app_password:
        return JsonResponse({"erreur": "Identifiants manquants."}, status=400)

    CHEMINS_AUTORISES = (
        "apps/deck/api/v1/boards",
        "remote.php/dav/files/",
        "ocs/v2.php/apps/spreed/api/",
    )
    if not any(path.startswith(p) for p in CHEMINS_AUTORISES):
        return JsonResponse({"erreur": "Chemin non autorisé."}, status=403)

    url = f"{nc_url}/{path}"
    try:
        resp = _http.get(
            url,
            auth=(login_name, app_password),
            headers={
                "OCS-APIRequest": "true",
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            },
            timeout=15,
        )
    except _http.RequestException as exc:
        logger.warning("NC proxy %s : %s", path, exc)
        return JsonResponse({"erreur": "Nextcloud injoignable."}, status=502)

    if resp.status_code == 401:
        return JsonResponse(
            {"erreur": "Clé refusée — reconnecte ta voûte."},
            status=401,
        )

    try:
        data = resp.json()
    except ValueError:
        data = {"brut": resp.text[:2000]}

    return JsonResponse({"status": resp.status_code, "data": data})
