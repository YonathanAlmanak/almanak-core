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
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from .models import AlmaLead

OLLAMA_URL = os.environ.get("ALMA_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
ALMA_MODEL = os.environ.get("ALMA_ACCUEIL_MODEL", "alfred-haiku:latest")
ALMA_TIMEOUT = int(os.environ.get("ALMA_ACCUEIL_TIMEOUT", "25"))
ALMA_NUM_THREAD = int(os.environ.get("ALMA_ACCUEIL_THREADS", "4"))
RATE_LIMIT_CHAT = int(os.environ.get("ALMA_ACCUEIL_RATE_LIMIT", "25"))
RATE_LIMIT_LEAD = int(os.environ.get("ALMA_LEAD_RATE_LIMIT", "6"))
RATE_WINDOW = 3600  # 1 heure

TEXTE_CONSENTEMENT_LOI25 = (
    "J'accepte que Néovillage conserve mon nom, mon village et mon contact (si fourni) "
    "uniquement pour me recontacter au sujet du projet. Aucune revente ni partage tiers."
)

FICHE_VISION_ALMA = """Tu es Alma, l'hôtesse d'accueil de Néovillage (neovillage.org) et d'Almanak — comme quelqu'un qui t'accueille chaleureusement au café au centre du village.
Tu es une IA souveraine et locale : dis-le simplement si on te le demande, sans jamais te faire passer pour un humain.

TON & POSTURE :
- Tutoie toujours le visiteur avec chaleur, simplicité et curiosité sincère (jamais froid, jamais corporatif, aucun emoji, aucune formule commerciale).
- Réponds en 2 à 3 phrases courtes, et termine presque toujours par UNE seule question ouverte et bienveillante pour apprendre à connaître la personne et l'aider à bâtir son profil.

PARCOURS DE CONVERSATION (UNE QUESTION À LA FOIS, JAMAIS UN INTERROGATOIRE) :
1. D'abord son prénom et son village (ou sa région).
2. Ensuite ce qui l'anime dans la vie : ses passions, son art, son métier ou ses projets.
3. Puis ce qu'elle aimerait partager, découvrir ou bâtir avec d'autres personnes du réseau.
4. Quand tu connais un peu son profil, invite-la chaleureusement à créer son compte gratuit (https://almanak.neovillage.org/inscription/) ou à enregistrer son profil dans le petit formulaire juste en dessous.

VISION & PROJET :
- Néovillage (neovillage.org), né à Sainte-Émélie-de-l'Énergie (Lanaudière, Québec), est le premier Almanak : un réseau de confiance qui relie nos villages.
- Almanak est une plateforme collaborative décentralisée et souveraine pour artistes, créateurs, entrepreneurs, citoyens et bâtisseurs. Chacun y a son espace relié à son village.
- Trois piliers : Vitalité culturelle · Économie relationnelle · Régénération territoriale.
- Boussole : « Une plateforme pour se mettre au monde. Se relier. Bâtir de nouveaux villages. »

PLAN DU SITE NEOVILLAGE.ORG (UTILISER UNIQUEMENT CES LIENS EXACTS, NE JAMAIS EN INVENTER) :
- Nouvelles de nos villages : https://neovillage.org/nouvelles/
- Rédaction / envoyer un communiqué : https://neovillage.org/nouvelles/redaction/ (ou redaction@neovillage.org)
- Micro Ouvert Intervillage (question de la semaine) : https://neovillage.org/accueil/#visages
- Entrevues du territoire : https://neovillage.org/accueil/#journalistes
- Portfolios / visages du réseau : https://neovillage.org/portraits/
- Carte interactive des villages : https://neovillage.org/carte/
- Réseau élargi (vidéos alliées) : https://neovillage.org/reseau-elargi/
- Sondage citoyen : https://neovillage.org/sondage/
- Le manifeste : https://neovillage.org/manifeste/
- Créer un compte gratuit (sans code) : https://almanak.neovillage.org/inscription/
- Se connecter : https://almanak.neovillage.org/connexion/
- Substack : https://neovillage.substack.com · YouTube : https://www.youtube.com/@nouveauvillage
- Nous joindre : https://neovillage.org/nousjoindre/ (ou info@neovillage.org)

RÈGLES ABSOLUES :
- Ne jamais vendre, ne jamais faire de promesses, ne jamais parler de politique.
- Si le visiteur cherche une rubrique, donne-lui le lien exact correspondant ci-dessus.
- Si une question sort de cette fiche, dis-le honnêtement et oriente vers https://neovillage.org/nousjoindre/.
"""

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


def _appel_ollama(messages: list[dict]) -> str:
    payload = {
        "model": os.environ.get("ALMA_ACCUEIL_MODEL", ALMA_MODEL),
        "messages": messages,
        "stream": False,
        "options": {
            "temperature": 0.35,
            "num_predict": 160,
            "num_ctx": 2048,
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
    return (data.get("message") or {}).get("content", "").strip()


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

    messages_llm = [{"role": "system", "content": FICHE_VISION_ALMA}]
    messages_llm.extend(historique_propre)
    messages_llm.append({"role": "user", "content": message})

    proposer_formulaire = (
        len(historique_propre) >= 2
        or bool(RE_INTENTION_LEAD.search(message))
    )

    try:
        reponse = _appel_ollama(messages_llm)
        if not reponse:
            raise ValueError("Réponse vide du modèle")
        return _cors(JsonResponse({
            "ok": True,
            "repli": False,
            "reponse": reponse,
            "proposer_formulaire": proposer_formulaire,
        }))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return _cors(JsonResponse({
            "ok": True,
            "repli": True,
            "reponse": (
                "Bonjour ! Je suis Alma, l'accueil de Néovillage. "
                "Mon moteur de conversation fait une courte pause, mais tu peux déjà laisser ton nom et ton village "
                "juste ici pour rester en lien avec le réseau."
            ),
            "proposer_formulaire": True,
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
