"""Agent d'accueil Alma pour neovillage.org — conversation bornée + capture de leads (Loi 25).

Endpoints publics (CORS ouvert pour neovillage.org) :
  - GET  /api/alma/accueil/statut/  : état du petit modèle Ollama local
  - POST /api/alma/accueil/         : dialogue court sur Néovillage & Almanak (repli gracieux si Ollama dort)
  - POST /api/alma/lead/            : enregistrement validé d'un visiteur (nom, village, contact, consentement Loi 25)
"""

import json
import os
import re
import urllib.error
import urllib.request

from django.core.cache import cache
from django.http import HttpResponse, JsonResponse, StreamingHttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from .alma_savoir import FICHE_VISION_ALMA, construire_prompt_systeme
from .models import AlmaLead, UserProfile

OLLAMA_URL = os.environ.get("ALMA_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
ALMA_MODEL = os.environ.get("ALMA_ACCUEIL_MODEL", "alfred-haiku:latest")
ALMA_TIMEOUT = int(os.environ.get("ALMA_ACCUEIL_TIMEOUT", "45"))
ALMA_NUM_THREAD = int(os.environ.get("ALMA_ACCUEIL_THREADS", "6"))
ALMA_NUM_CTX = int(os.environ.get("ALMA_ACCUEIL_NUM_CTX", "2048"))
ALMA_NUM_PREDICT = int(os.environ.get("ALMA_ACCUEIL_NUM_PREDICT", "115"))
ALMA_TEMPERATURE = float(os.environ.get("ALMA_ACCUEIL_TEMPERATURE", "0.15"))
ALMA_MAX_FICHES = int(os.environ.get("ALMA_ACCUEIL_MAX_FICHES", "1"))
RATE_LIMIT_CHAT = int(os.environ.get("ALMA_ACCUEIL_RATE_LIMIT", "25"))
RATE_LIMIT_LEAD = int(os.environ.get("ALMA_LEAD_RATE_LIMIT", "6"))
RATE_WINDOW = 3600  # 1 heure

TEXTE_CONSENTEMENT_LOI25 = (
    "J'accepte que Néovillage conserve mon nom, mon village et mon contact (si fourni) "
    "uniquement pour me recontacter au sujet du projet. Aucune revente ni partage tiers."
)

RE_INTENTION_LEAD = re.compile(
    r"\b(rejoindre|inscri|participer|impliquer|pionnier|village|habite|viens de|je m'appelle|mon nom|contact|courriel|email|newsletter|infolettre|rester en lien|intéress)\b",
    re.IGNORECASE,
)


def _cors(response: HttpResponse) -> HttpResponse:
    response["Access-Control-Allow-Origin"] = "*"
    response["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response["Access-Control-Allow-Headers"] = "Content-Type"
    response["Access-Control-Max-Age"] = "600"
    return response


def _client_ip(request) -> str:
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()[:64]
    return (request.META.get("REMOTE_ADDR") or "unknown")[:64]


def _verifier_rate_limit(prefixe: str, ip: str, limite: int) -> bool:
    cle = f"alma:{prefixe}:{ip}"
    actuel = cache.get(cle, 0)
    if actuel >= limite:
        return False
    cache.set(cle, actuel + 1, timeout=RATE_WINDOW)
    return True


def _terminer_proprement(texte: str) -> str:
    """Évite une coupure en plein milieu de phrase si `num_predict` tronque la fin."""
    propre = (texte or "").strip()
    if not propre or propre[-1] in ".!?»":
        return propre
    # Cherche la dernière fin de phrase complète (. ! ? ») en gardant au moins 40 % du texte
    dernier_idx = -1
    for sep in (".", "!", "?", "»"):
        idx = propre.rfind(sep)
        if idx > dernier_idx:
            dernier_idx = idx
    if dernier_idx >= max(20, int(len(propre) * 0.4)):
        return propre[: dernier_idx + 1].rstrip()
    return propre


def _appel_ollama(messages: list[dict]) -> str:
    payload = {
        "model": os.environ.get("ALMA_ACCUEIL_MODEL", ALMA_MODEL),
        "messages": messages,
        "stream": False,
        "options": {
            "temperature": ALMA_TEMPERATURE,
            "num_predict": ALMA_NUM_PREDICT,
            "num_ctx": ALMA_NUM_CTX,
            "num_thread": ALMA_NUM_THREAD,
        },
    }
    url = os.environ.get("ALMA_OLLAMA_URL", OLLAMA_URL).rstrip("/") + "/api/chat"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=ALMA_TIMEOUT) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    return _terminer_proprement((data.get("message") or {}).get("content", ""))


def _appel_ollama_stream(messages: list[dict]):
    """Itère sur les fragments de texte retournés en streaming NDJSON par Ollama."""
    payload = {
        "model": os.environ.get("ALMA_ACCUEIL_MODEL", ALMA_MODEL),
        "messages": messages,
        "stream": True,
        "options": {
            "temperature": ALMA_TEMPERATURE,
            "num_predict": ALMA_NUM_PREDICT,
            "num_ctx": ALMA_NUM_CTX,
            "num_thread": ALMA_NUM_THREAD,
        },
    }
    url = os.environ.get("ALMA_OLLAMA_URL", OLLAMA_URL).rstrip("/") + "/api/chat"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=ALMA_TIMEOUT) as resp:
        for ligne_brute in resp:
            ligne = ligne_brute.decode("utf-8", errors="replace").strip()
            if not ligne:
                continue
            paquet = json.loads(ligne)
            morceau = (paquet.get("message") or {}).get("content") or ""
            if morceau:
                yield morceau
            if paquet.get("done"):
                break


def _sse_event(data: dict, event: str = "") -> bytes:
    prefixe = f"event: {event}\n" if event else ""
    corps = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"{prefixe}data: {corps}\n\n".encode("utf-8")


def _prenom_utilisateur_connecte(request) -> str:
    user = getattr(request, "user", None)
    if not user or not getattr(user, "is_authenticated", False):
        return ""
    prenom = (getattr(user, "first_name", "") or "").strip()
    if not prenom:
        profil = UserProfile.objects.filter(user=user).only("nom_artiste").first()
        if profil and profil.nom_artiste:
            prenom = profil.nom_artiste.strip()
    if not prenom:
        prenom = (getattr(user, "username", "") or "").strip()
    return prenom


def _parse_json(request):
    try:
        raw = request.body[:16384]
        return json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


@csrf_exempt
@require_http_methods(["GET", "OPTIONS"])
def api_alma_statut(request):
    if request.method == "OPTIONS":
        return _cors(HttpResponse(status=204))
    url = os.environ.get("ALMA_OLLAMA_URL", OLLAMA_URL).rstrip("/") + "/api/tags"
    en_ligne = False
    try:
        with urllib.request.urlopen(url, timeout=3) as resp:
            en_ligne = resp.status == 200
    except Exception:
        en_ligne = False
    return _cors(JsonResponse({
        "ok": True,
        "ollama_en_ligne": en_ligne,
        "modele": os.environ.get("ALMA_ACCUEIL_MODEL", ALMA_MODEL),
    }))


@csrf_exempt
@require_http_methods(["POST", "OPTIONS"])
def api_alma_accueil(request):
    if request.method == "OPTIONS":
        return _cors(HttpResponse(status=204))

    ip = _client_ip(request)
    if not _verifier_rate_limit("chat", ip, RATE_LIMIT_CHAT):
        return _cors(JsonResponse(
            {
                "ok": False,
                "erreur": "Beaucoup de messages en peu de temps. Tu peux laisser ton nom et ton village dans le formulaire ou réessayer tout à l'heure.",
                "proposer_formulaire": True,
            },
            status=429,
        ))

    data = _parse_json(request)
    if data is None or not isinstance(data, dict):
        return _cors(JsonResponse({"ok": False, "erreur": "Requête JSON invalide."}, status=400))

    message = str(data.get("message") or "").strip()
    if not message:
        return _cors(JsonResponse({"ok": False, "erreur": "Message vide."}, status=400))
    if len(message) > 600:
        message = message[:600]

    historique_brut = data.get("historique")
    historique_propre: list[dict] = []
    if isinstance(historique_brut, list):
        for item in historique_brut[-8:]:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            contenu = str(item.get("content") or "").strip()[:500]
            if role in ("user", "assistant") and contenu:
                historique_propre.append({"role": role, "content": contenu})

    est_connecte = bool(getattr(getattr(request, "user", None), "is_authenticated", False))
    prenom_membre = _prenom_utilisateur_connecte(request) if est_connecte else ""
    page_origine = str(data.get("page_origine") or request.META.get("HTTP_REFERER") or "").strip()[:300]

    prompt_systeme, sujets = construire_prompt_systeme(
        message,
        historique=historique_propre,
        prenom_membre=prenom_membre,
        page_origine=page_origine,
        max_fiches=ALMA_MAX_FICHES,
    )

    messages_llm = [{"role": "system", "content": prompt_systeme}]
    messages_llm.extend(historique_propre)
    messages_llm.append({"role": "user", "content": message})

    proposer_formulaire = (
        not est_connecte
        and (
            len(historique_propre) >= 2
            or bool(RE_INTENTION_LEAD.search(message))
        )
    )

    msg_repli = (
        "Bonjour ! Je suis Alma, l'accueil de Néovillage. "
        "Mon moteur de conversation fait une courte pause, mais tu peux déjà laisser ton nom et ton village "
        "juste ici pour rester en lien avec le réseau."
        if not est_connecte
        else "Bonjour ! Mon moteur de conversation fait une courte pause. Réessaie dans un instant ou écris à info@neovillage.org."
    )

    if bool(data.get("stream")) or "text/event-stream" in (request.META.get("HTTP_ACCEPT") or ""):
        def _generer():
            yield _sse_event(
                {"ok": True, "sujets": sujets, "proposer_formulaire": proposer_formulaire},
                event="meta",
            )
            morceaux: list[str] = []
            try:
                for morceau in _appel_ollama_stream(messages_llm):
                    morceaux.append(morceau)
                    yield _sse_event({"delta": morceau})
                texte_final = _terminer_proprement("".join(morceaux))
                if not texte_final:
                    raise ValueError("Réponse vide du modèle")
                yield _sse_event(
                    {
                        "ok": True,
                        "repli": False,
                        "reponse": texte_final,
                        "proposer_formulaire": proposer_formulaire,
                        "sujets": sujets,
                    },
                    event="done",
                )
            except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
                partiel = _terminer_proprement("".join(morceaux))
                if len(partiel) >= 20:
                    yield _sse_event(
                        {
                            "ok": True,
                            "repli": False,
                            "reponse": partiel,
                            "proposer_formulaire": proposer_formulaire,
                            "sujets": sujets,
                        },
                        event="done",
                    )
                else:
                    yield _sse_event(
                        {
                            "ok": True,
                            "repli": True,
                            "reponse": msg_repli,
                            "proposer_formulaire": not est_connecte,
                            "sujets": sujets,
                        },
                        event="done",
                    )

        resp_sse = StreamingHttpResponse(_generer(), content_type="text/event-stream; charset=utf-8")
        resp_sse["Cache-Control"] = "no-cache, no-transform"
        resp_sse["X-Accel-Buffering"] = "no"
        return _cors(resp_sse)

    try:
        reponse = _appel_ollama(messages_llm)
        if not reponse:
            raise ValueError("Réponse vide du modèle")
        return _cors(JsonResponse({
            "ok": True,
            "repli": False,
            "reponse": reponse,
            "proposer_formulaire": proposer_formulaire,
            "sujets": sujets,
        }))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return _cors(JsonResponse({
            "ok": True,
            "repli": True,
            "reponse": msg_repli,
            "proposer_formulaire": not est_connecte,
            "sujets": sujets,
        }))


@csrf_exempt
@require_http_methods(["POST", "OPTIONS"])
def api_alma_lead(request):
    if request.method == "OPTIONS":
        return _cors(HttpResponse(status=204))

    ip = _client_ip(request)
    if not _verifier_rate_limit("lead", ip, RATE_LIMIT_LEAD):
        return _cors(JsonResponse(
            {"ok": False, "erreur": "Trop d'inscriptions envoyées depuis cette connexion. Réessaie plus tard."},
            status=429,
        ))

    data = _parse_json(request)
    if data is None or not isinstance(data, dict):
        return _cors(JsonResponse({"ok": False, "erreur": "Requête JSON invalide."}, status=400))

    # Honeypot anti-bot silencieux : un humain ne remplit jamais ce champ caché.
    if str(data.get("site_web") or "").strip():
        return _cors(JsonResponse({"ok": True, "message": "Merci, c'est bien noté."}))

    nom = str(data.get("nom") or "").strip()[:150]
    village = str(data.get("village") or "").strip()[:150]
    contact = str(data.get("contact") or "").strip()[:200]
    message = str(data.get("message") or "").strip()[:1000]
    page_origine = str(data.get("page_origine") or "").strip()[:300]
    consentement = bool(data.get("consentement_loi25", False))

    if len(nom) < 2:
        return _cors(JsonResponse({"ok": False, "erreur": "Merci d'indiquer ton prénom ou ton nom."}, status=400))
    if len(village) < 2:
        return _cors(JsonResponse({"ok": False, "erreur": "Merci d'indiquer ton village ou ta ville."}, status=400))
    if not consentement:
        return _cors(JsonResponse(
            {"ok": False, "erreur": "Merci de cocher le consentement avant d'envoyer tes coordonnées."},
            status=400,
        ))

    lead = AlmaLead.objects.create(
        nom=nom,
        village=village,
        contact=contact,
        message=message,
        consentement_loi25=True,
        texte_consentement=TEXTE_CONSENTEMENT_LOI25,
        page_origine=page_origine,
        source="neovillage-alma",
    )

    prenom = nom.split()[0]
    return _cors(JsonResponse({
        "ok": True,
        "id": lead.id,
        "message": f"Merci {prenom} ! Ton nom et ton village ({village}) sont bien notés. Bienvenue au café du village.",
    }, status=201))
