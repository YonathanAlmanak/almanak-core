"""Relais du portrait par entrevue différée — hébergé souverainement dans almanak-core (OVH).

Portage fidèle de `portrait-relais/netlify/functions/portrait.mjs` :
- État privé (entretiens, suivi des réponses reçues, messages audio/vidéo/images de Yonathan)
  stocké durablement dans `settings.PORTRAITS_ROOT` (`/opt/almanak/data/portraits/` sur OVH,
  hors `/media/` et hors des releases).
- Dépôt des réponses de la personne (vidéo, vocal, écrit, photos, village + fiches `.json`)
  directement sur `atelier.neovillage.org` (`Pionnier Néovillage/Portraits/`) via un lien
  de dépôt public en écriture seule (`PORTRAIT_DEPOT`, méthode d'Alain et Steve).
  Sans `PORTRAIT_DEPOT` (essai local ou tests), les dépôts restent dans `PORTRAITS_ROOT/essais/`.
- Administration par `almanak-tools/portrait.py` via l'en-tête `X-Portrait-Cle` (`PORTRAIT_CLE`).
- Compatibilité complète avec Safari iOS (`Range: bytes=...` / HTTP 206 sur `/api/portrait/media`).
"""

from __future__ import annotations

import base64
import hmac
import json
import logging
import os
import re
import secrets
import unicodedata
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

logger = logging.getLogger(__name__)

QUEBEC_TZ = ZoneInfo("America/Toronto")

MAX_OCTETS = 25 * 1024 * 1024  # 25 Mo sur OVH (Nginx autorise 125 Mo)
MAX_TEXTE = 24 * 1024

EXT = {
    "video/mp4": "mp4",
    "video/webm": "webm",
    "video/quicktime": "mov",
    "audio/webm": "weba",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/aac": "aac",
    "audio/ogg": "ogg",
    "audio/mpeg": "mp3",
    "text/plain": "txt",
    "image/jpeg": "jpg",
}

JETON_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
CIBLE_RE = re.compile(r"^(q\d{1,2}(-s\d{1,2})?|reciprocite|perche)$")
ID_MEDIA_RE = re.compile(r"^(intro|fin|perche|q\d{1,2}(-s\d{1,2})?|sceau-q\d{1,2}|image-\d)$")
IMAGE_ID_RE = re.compile(r"^image-\d$")
MEDIA_UPLOAD_RE = re.compile(r"^(audio|video)/|^image/(jpeg|png|webp)$")
NON_PRET_RE = re.compile(r"^(À ENREGISTRER|À CHOISIR)")
BROUILLON_RE = re.compile(r"^BROUILLON[^:]*:\s*")
NOM_INTERDIT_RE = re.compile(r'[\\/:*?"<>|#%]')
CTRL_RE = re.compile(r"[\u0000-\u001f\u007f]")
CTRL_PARA_RE = re.compile(r"[\u0000-\u0009\u000b-\u001f\u007f]")
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")

CIBLES_FIN = {
    "reciprocite": "Un mot en retour",
    "perche": "Ta perche à toi",
}

TEMPLATE_PATH = Path(settings.BASE_DIR) / "templates" / "portrait_relais.html"


# ── Configuration & stockage local protégé ────────────────────────────────────

def _racine() -> Path:
    racine = Path(getattr(settings, "PORTRAITS_ROOT", Path(settings.BASE_DIR) / "portraits_data"))
    racine.mkdir(parents=True, exist_ok=True)
    return racine


def _lire_secret(nom_env: str, nom_fichier: str) -> str:
    val = (os.environ.get(nom_env) or "").strip()
    if val:
        return val
    chemin = _racine() / nom_fichier
    if chemin.is_file():
        try:
            return chemin.read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    return ""


def _nextcloud_url() -> str:
    return (
        os.environ.get("PORTRAIT_NEXTCLOUD_URL")
        or os.environ.get("NC_MEMBRES_URL")
        or "https://atelier.neovillage.org"
    ).rstrip("/")


def _depot_token() -> str:
    return _lire_secret("PORTRAIT_DEPOT", ".portrait_depot")


def _portrait_cle() -> str:
    return _lire_secret("PORTRAIT_CLE", ".portrait_cle")


def _json_resp(data: dict, status: int = 200) -> JsonResponse:
    resp = JsonResponse(data, status=status, json_dumps_params={"ensure_ascii": False})
    resp["Cache-Control"] = "no-store"
    resp["X-Robots-Tag"] = "noindex, nofollow"
    return resp


def _propre(s, n: int) -> str:
    if s is None:
        return ""
    txt = unicodedata.normalize("NFC", str(s))
    txt = CTRL_RE.sub(" ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:n]


def _paragraphes(s, n: int) -> str:
    if s is None:
        return ""
    txt = unicodedata.normalize("NFC", str(s))
    txt = txt.replace("\r\n", "\n").replace("\r", "\n")
    txt = CTRL_PARA_RE.sub(" ", txt)
    lignes = [re.sub(r"\s+", " ", l).strip() for l in txt.split("\n")]
    txt = "\n".join(lignes)
    txt = re.sub(r"\n{3,}", "\n\n", txt).strip()
    return txt[:n]


def _nom_fichier(s, n: int) -> str:
    return NOM_INTERDIT_RE.sub("", _propre(s, n))


def _forme_de(content_type: str) -> str:
    if content_type.startswith("video/"):
        return "video"
    if content_type.startswith("audio/"):
        return "vocal"
    if content_type == "text/plain":
        return "ecrit"
    return ""


def _horodatage() -> str:
    maintenant = datetime.now(QUEBEC_TZ)
    return maintenant.strftime("%Y-%m-%d %Hh%Mm%S")


def _iso_maintenant() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _cle_valide(request) -> bool:
    cle = _portrait_cle()
    donnee = request.headers.get("X-Portrait-Cle", "")
    if not cle or len(cle) < 24 or len(donnee) != len(cle):
        return False
    return hmac.compare_digest(donnee.encode("utf-8"), cle.encode("utf-8"))


def _ecrire_json_atomique(chemin: Path, data: dict) -> None:
    chemin.parent.mkdir(parents=True, exist_ok=True)
    tmp = chemin.with_suffix(chemin.suffix + f".tmp.{secrets.token_hex(4)}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(chemin)


def _chemin_entretien(jeton: str) -> Path:
    return _racine() / "entretiens" / f"{jeton}.json"


def _dossier_recus(jeton: str) -> Path:
    return _racine() / "recus" / jeton


def _chemin_recu(jeton: str, cible: str) -> Path:
    return _dossier_recus(jeton) / f"{cible}.json"


def _chemin_media(jeton: str, media_id: str) -> tuple[Path, Path]:
    dossier = _racine() / "medias" / jeton
    return dossier / f"{media_id}.bin", dossier / f"{media_id}.meta.json"


def _lire_entretien(jeton: str | None) -> dict | None:
    if not jeton or not JETON_RE.match(jeton):
        return None
    chemin = _chemin_entretien(jeton)
    if not chemin.is_file():
        return None
    try:
        return json.loads(chemin.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _lire_recu(jeton: str, cible: str) -> dict | None:
    chemin = _chemin_recu(jeton, cible)
    if not chemin.is_file():
        return None
    try:
        return json.loads(chemin.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _noter_recu(jeton: str, cible: str, entree: dict) -> dict:
    v = _lire_recu(jeton, cible) or {"versions": []}
    v["versions"].append(entree)
    _ecrire_json_atomique(_chemin_recu(jeton, cible), v)
    return v


def _sceau_ouvert(recus: dict, qid: str) -> bool:
    return bool(recus.get(qid) or recus.get("fin"))


def _etat_public(jeton: str, fiche: dict) -> dict:
    recus: dict = {}
    dossier = _dossier_recus(jeton)
    if dossier.is_dir():
        for p in sorted(dossier.glob("*.json")):
            try:
                recus[p.stem] = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue

    e = fiche["entretien"]
    questions = []
    for q in e.get("questions") or []:
        if not q.get("sceau"):
            questions.append(q)
        else:
            ouvert = _sceau_ouvert(recus, q["id"])
            sceau_pub = (
                {**q["sceau"], "ouvert": True}
                if ouvert
                else {"de": q["sceau"]["de"], "ouvert": False}
            )
            questions.append({**q, "sceau": sceau_pub})

    repondu = any(recus.get(q["id"]) for q in (e.get("questions") or []))
    perche = e.get("perche")
    lien = (
        {"de": perche["de"], "etat": "poignée de main" if repondu else "main tendue"}
        if perche
        else None
    )
    return {
        "entretien": {**e, "questions": questions},
        "ferme": bool(fiche.get("ferme")),
        "recus": recus,
        "lien": lien,
    }


def _trouver_cible(entretien: dict, cible: str) -> dict | None:
    if cible in CIBLES_FIN:
        mt = entretien.get("main_tendue")
        if not mt:
            return None
        return {"texte": mt.get(cible) or CIBLES_FIN[cible], "titre": CIBLES_FIN[cible]}
    parties = cible.split("-", 1)
    qid = parties[0]
    sid = parties[1] if len(parties) > 1 else None
    q = next((x for x in (entretien.get("questions") or []) if x.get("id") == qid), None)
    if not q:
        return None
    if not sid:
        return {"q": q, "texte": q["texte"], "titre": q["titre"]}
    sq = next((x for x in (q.get("sous") or []) if x.get("id") == cible), None)
    return {"q": q, "texte": sq["texte"], "titre": q["titre"] + " (sous-question)"} if sq else None


def _deposer(nom: str, corps: bytes, content_type: str) -> int:
    """Dépose un fichier réponse sur atelier.neovillage.org via lien public (écriture seule).

    Sans PORTRAIT_DEPOT (essai local ou tests), écrit dans PORTRAITS_ROOT/essais/.
    Retourne 201 si réussi, ou le code HTTP d'erreur.
    """
    depot = _depot_token()
    if not depot:
        dossier_essai = _racine() / "essais"
        dossier_essai.mkdir(parents=True, exist_ok=True)
        nom_sur = Path(nom).name
        (dossier_essai / nom_sur).write_bytes(corps)
        return 201

    nc_base = _nextcloud_url()
    nom_enc = urllib.parse.quote(nom, safe="")
    auth_basic = "Basic " + base64.b64encode(f"{depot}:".encode("utf-8")).decode("ascii")
    essais = [
        (f"{nc_base}/public.php/dav/files/{depot}/{nom_enc}", {}),
        (f"{nc_base}/public.php/webdav/{nom_enc}", {"Authorization": auth_basic}),
    ]
    dernier = 0
    for url, entetes in essais:
        try:
            resp = requests.put(
                url,
                data=corps,
                headers={
                    "Content-Type": content_type,
                    "X-Requested-With": "XMLHttpRequest",
                    **entetes,
                },
                timeout=60,
            )
            if resp.ok:
                return 201
            dernier = resp.status_code
        except requests.RequestException as exc:
            logger.warning("Dépôt Nextcloud portrait échoué (%s) : %s", nom, type(exc).__name__)
            dernier = 0
    return dernier or 502


def _lire_meta_entete(request) -> dict:
    brut = request.headers.get("X-Portrait", "%7B%7D")
    try:
        data = json.loads(urllib.parse.unquote(brut))
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def _genre(m) -> str | None:
    if m == "video":
        return "video"
    return "audio" if m else None


def _pret(s) -> bool:
    return bool(s and not NON_PRET_RE.match(str(s).strip()))


def _sans_brouillon(s) -> str:
    return BROUILLON_RE.sub("", "" if s is None else str(s))


def _url_almanak_sure(u) -> str:
    val = _propre(u, 300)
    if not val:
        return ""
    if val.startswith("/") and not val.startswith("//"):
        return val
    if val.startswith("https://almanak.neovillage.org/") or val.startswith("https://neovillage.org/"):
        return val
    return ""


def nettoyer_entretien(e: dict) -> dict:
    temoins = {t.get("slot"): t for t in (e.get("temoignages") or []) if isinstance(t, dict) and t.get("slot")}
    questions = []
    for i, x in enumerate((e.get("questions") or [])[:20]):
        if not isinstance(x, dict):
            continue
        t = temoins.get(x.get("temoignage_cache"))
        sceau = None
        if t and _pret(t.get("de")) and (_pret(t.get("texte")) or t.get("media")):
            sceau = {
                "de": _propre(t.get("de"), 60),
                "texte": _paragraphes(_sans_brouillon(t.get("texte") or ""), 2000),
                "media": _genre(t.get("media")),
            }
        sous = []
        for j, s in enumerate((x.get("sous") or [])[:5]):
            if not isinstance(s, dict):
                continue
            sous.append({
                "id": f"q{i + 1}-s{j + 1}",
                "texte": _propre(s.get("texte"), 900),
                "ajoutee": _propre(s.get("ajoutee"), 20),
                "media": _genre(s.get("media")),
            })
        item = {
            "id": f"q{i + 1}",
            "titre": _propre(x.get("titre"), 120),
            "texte": _propre(x.get("texte"), 900),
            "media": _genre(x.get("media")),
            "sous": sous,
        }
        if sceau:
            item["sceau"] = sceau
        questions.append(item)

    res: dict = {}
    p = e.get("perche")
    if isinstance(p, dict) and _pret(p.get("de")):
        res["perche"] = {
            "de": _propre(p.get("de"), 60),
            "contexte": _paragraphes(_sans_brouillon(p.get("contexte")), 1500),
            "temoignage": _paragraphes(_sans_brouillon(p.get("temoignage")), 2500) if _pret(p.get("temoignage")) else "",
            "media": p.get("media") if p.get("media") in ("audio", "video") else None,
        }

    images_brutes = e.get("images")
    if isinstance(images_brutes, list) and images_brutes:
        images = [
            {"id": im["id"], "legende": _propre(im.get("legende"), 140)}
            for im in images_brutes
            if isinstance(im, dict) and IMAGE_ID_RE.match(im.get("id") or "")
        ][:4]
        if images:
            res["images"] = images

    if isinstance(e.get("lieu"), dict):
        res["lieu"] = {"village": _propre(e["lieu"].get("village") or e.get("village"), 120)}

    mt = e.get("main_tendue")
    if isinstance(mt, dict):
        res["main_tendue"] = {
            "reciprocite": _propre(mt.get("reciprocite"), 600),
            "perche": _propre(mt.get("perche"), 600),
        }

    alm = e.get("almanak")
    if isinstance(alm, dict) and _pret(alm.get("texte")):
        res["almanak"] = {
            "titre": _propre(alm.get("titre"), 120) or "Ton profil sur l'Almanak",
            "texte": _paragraphes(_sans_brouillon(alm.get("texte")), 1200),
            "bouton": _propre(alm.get("bouton"), 80),
            "url": _url_almanak_sure(alm.get("url")),
        }

    accueil = e.get("accueil") if isinstance(e.get("accueil"), dict) else {}
    photos = e.get("photos") if isinstance(e.get("photos"), dict) else {}
    fin = e.get("fin") if isinstance(e.get("fin"), dict) else {}
    try:
        photos_max = int(photos.get("max", 5))
    except (TypeError, ValueError):
        photos_max = 5
    photos_max = min(8, max(0, photos_max))

    res.update({
        "personne": _propre(e.get("personne"), 80),
        "prenom": _propre(e.get("prenom"), 40),
        "village": _propre(e.get("village"), 80),
        "accueil": {
            "texte": _paragraphes(_sans_brouillon(accueil.get("texte")), 1500),
            "media": _genre(accueil.get("media")),
        },
        "questions": questions,
        "photos": {
            "max": photos_max,
            "aide": _propre(photos.get("aide"), 400),
        },
        "fin": {
            "texte": _paragraphes(_sans_brouillon(fin.get("texte")), 1500),
            "media": _genre(fin.get("media")),
        },
        "signature": _propre(e.get("signature"), 80) or "Yonathan",
    })
    return res


# ── Vues publiques (page privée ?k=...) ───────────────────────────────────────

@require_http_methods(["GET", "HEAD"])
def portrait_page(request):
    html = TEMPLATE_PATH.read_text(encoding="utf-8")
    resp = HttpResponse(html, content_type="text/html; charset=utf-8")
    resp["Cache-Control"] = "no-store"
    resp["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@require_http_methods(["GET"])
def api_portrait_entretien(request):
    jeton = request.GET.get("k")
    fiche = _lire_entretien(jeton)
    if not fiche:
        return _json_resp({"ok": False, "erreur": "lien inconnu"}, status=404)
    return _json_resp({"ok": True, **_etat_public(jeton, fiche)})


@require_http_methods(["GET", "HEAD"])
def api_portrait_media(request):
    jeton = request.GET.get("k") or ""
    media_id = request.GET.get("id") or ""
    fiche = _lire_entretien(jeton)
    if not fiche or not ID_MEDIA_RE.match(media_id):
        return HttpResponse("Introuvable", status=404, content_type="text/plain; charset=utf-8")

    # La voix d'un témoignage scellé reste fermée tant que le sceau n'est pas brisé.
    if media_id.startswith("sceau-"):
        recus = _etat_public(jeton, fiche)["recus"]
        if not _sceau_ouvert(recus, media_id[6:]):
            return HttpResponse("Scellé", status=403, content_type="text/plain; charset=utf-8")

    bin_path, meta_path = _chemin_media(jeton, media_id)
    if not bin_path.is_file():
        return HttpResponse("Introuvable", status=404, content_type="text/plain; charset=utf-8")

    ctype = "application/octet-stream"
    if meta_path.is_file():
        try:
            ctype = json.loads(meta_path.read_text(encoding="utf-8")).get("type") or ctype
        except (OSError, json.JSONDecodeError):
            pass

    tout = bin_path.read_bytes()
    taille = len(tout)
    entetes = {
        "Content-Type": ctype,
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=600",
        "X-Robots-Tag": "noindex, nofollow",
    }

    plage = RANGE_RE.match((request.headers.get("Range") or "").strip())
    if plage:
        g1, g2 = plage.group(1), plage.group(2)
        if g1 == "" and g2 == "":
            debut, fin = 0, taille - 1
        elif g1 == "":
            suffixe = int(g2)
            debut = max(0, taille - suffixe)
            fin = taille - 1
        elif g2 == "":
            debut = int(g1)
            fin = taille - 1
        else:
            debut = int(g1)
            fin = min(int(g2), taille - 1)
        if debut >= taille or debut > fin or taille == 0:
            resp = HttpResponse(status=416)
            resp["Content-Range"] = f"bytes */{taille}"
            return resp
        morceau = b"" if request.method == "HEAD" else tout[debut : fin + 1]
        resp = HttpResponse(morceau, status=206)
        for k, v in entetes.items():
            resp[k] = v
        resp["Content-Range"] = f"bytes {debut}-{fin}/{taille}"
        resp["Content-Length"] = str(fin - debut + 1)
        return resp

    corps = b"" if request.method == "HEAD" else tout
    resp = HttpResponse(corps, status=200)
    for k, v in entetes.items():
        resp[k] = v
    resp["Content-Length"] = str(taille)
    return resp


@csrf_exempt
@require_http_methods(["POST"])
def api_portrait_reponse(request):
    jeton = request.GET.get("k") or ""
    cible = request.GET.get("cible") or ""
    fiche = _lire_entretien(jeton)
    if not fiche:
        return _json_resp({"ok": False, "erreur": "lien inconnu"}, status=404)
    if fiche.get("ferme"):
        return _json_resp({"ok": False, "erreur": "fermé"}, status=423)
    if not CIBLE_RE.match(cible):
        return _json_resp({"ok": False, "erreur": "question inconnue"}, status=400)
    c = _trouver_cible(fiche["entretien"], cible)
    if not c:
        return _json_resp({"ok": False, "erreur": "question inconnue"}, status=400)

    ctype = (request.META.get("CONTENT_TYPE") or "").split(";")[0].strip().lower()
    ext = EXT.get(ctype)
    forme = _forme_de(ctype)
    if not ext or not forme:
        return _json_resp({"ok": False, "erreur": "format"}, status=415)

    meta = _lire_meta_entete(request)
    corps = request.body
    if not corps:
        return _json_resp({"ok": False, "erreur": "vide"}, status=400)
    if len(corps) > MAX_OCTETS or (forme == "ecrit" and len(corps) > MAX_TEXTE):
        return _json_resp({"ok": False, "erreur": "trop lourd"}, status=413)

    prec = _lire_recu(jeton, cible) or {"versions": []}
    version = len(prec["versions"]) + 1
    quand = _horodatage()
    qui = _nom_fichier(fiche["entretien"].get("personne"), 80) or "Portrait"
    suffixe_v = f" v{version}" if version > 1 else ""
    base = f"{qui} — {cible}{suffixe_v} — {quand}"

    etat = _deposer(
        f"{base}.{ext}",
        corps,
        "text/plain; charset=utf-8" if forme == "ecrit" else ctype,
    )
    if etat != 201:
        return _json_resp({"ok": False, "erreur": "dépôt refusé", "nextcloud": etat}, status=502)

    texte = unicodedata.normalize("NFC", corps.decode("utf-8", errors="replace")) if forme == "ecrit" else None
    try:
        duree_val = float(meta.get("duree")) if meta.get("duree") else None
        duree_s = int(round(duree_val)) if duree_val else None
    except (TypeError, ValueError):
        duree_s = None

    fiche_json = {
        "personne": fiche["entretien"].get("personne"),
        "village": fiche["entretien"].get("village"),
        "dossier": fiche.get("slug"),
        "cible": cible,
        "titre": c["titre"],
        "question": c["texte"],
        "forme": forme,
        "version": version,
        "duree_s": duree_s,
        "recu_le": _iso_maintenant(),
        "quand": quand,
        "fichier": f"{base}.{ext}",
        "octets": len(corps),
    }
    if texte is not None:
        fiche_json["texte"] = texte

    _deposer(
        f"{base}.json",
        json.dumps(fiche_json, ensure_ascii=False, indent=2).encode("utf-8"),
        "application/json",
    )

    entree = {"forme": forme, "version": version, "quand": quand, "duree_s": duree_s}
    if texte is not None:
        entree["apercu"] = texte[:600]
    v = _noter_recu(jeton, cible, entree)
    return _json_resp({"ok": True, "version": version, "recu": v}, status=201)


@csrf_exempt
@require_http_methods(["POST"])
def api_portrait_photo(request):
    jeton = request.GET.get("k") or ""
    place = request.GET.get("place") or ""
    fiche = _lire_entretien(jeton)
    if not fiche:
        return _json_resp({"ok": False, "erreur": "lien inconnu"}, status=404)
    if fiche.get("ferme"):
        return _json_resp({"ok": False, "erreur": "fermé"}, status=423)

    max_p = min(8, int((fiche["entretien"].get("photos") or {}).get("max", 5)))
    place_ok = place == "profil" or (re.match(r"^\d$", place) and 1 <= int(place) <= max_p)
    if not place_ok:
        return _json_resp({"ok": False, "erreur": "place"}, status=400)

    ctype = (request.META.get("CONTENT_TYPE") or "").split(";")[0].strip().lower()
    if ctype != "image/jpeg":
        return _json_resp({"ok": False, "erreur": "format"}, status=415)

    meta = _lire_meta_entete(request)
    corps = request.body
    if not corps or len(corps) > MAX_OCTETS:
        return _json_resp({"ok": False, "erreur": "taille"}, status=413)

    cible = f"photo-{place}"
    prec = _lire_recu(jeton, cible) or {"versions": []}
    version = len(prec["versions"]) + 1
    quand = _horodatage()
    legende = _propre(meta.get("legende"), 400)
    qui = _nom_fichier(fiche["entretien"].get("personne"), 80) or "Portrait"
    libelle = "photo de profil" if place == "profil" else f"photo {place}"
    suffixe_v = f" v{version}" if version > 1 else ""
    base = f"{qui} — {libelle}{suffixe_v} — {quand}"

    etat = _deposer(f"{base}.jpg", corps, ctype)
    if etat != 201:
        return _json_resp({"ok": False, "erreur": "dépôt refusé", "nextcloud": etat}, status=502)

    fiche_photo = {
        "personne": fiche["entretien"].get("personne"),
        "dossier": fiche.get("slug"),
        "place": place,
        "version": version,
        "legende": legende,
        "recu_le": _iso_maintenant(),
        "quand": quand,
        "fichier": f"{base}.jpg",
        "octets": len(corps),
    }
    _deposer(
        f"{base}.json",
        json.dumps(fiche_photo, ensure_ascii=False, indent=2).encode("utf-8"),
        "application/json",
    )
    v = _noter_recu(jeton, cible, {"forme": "photo", "version": version, "quand": quand, "legende": legende})
    return _json_resp({"ok": True, "version": version, "recu": v}, status=201)


@csrf_exempt
@require_http_methods(["POST"])
def api_portrait_lieu(request):
    jeton = request.GET.get("k") or ""
    fiche = _lire_entretien(jeton)
    if not fiche:
        return _json_resp({"ok": False, "erreur": "lien inconnu"}, status=404)
    if fiche.get("ferme"):
        return _json_resp({"ok": False, "erreur": "fermé"}, status=423)

    try:
        body = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return _json_resp({"ok": False, "erreur": "illisible"}, status=400)

    village = _propre(body.get("village"), 120)
    if not village:
        return _json_resp({"ok": False, "erreur": "village"}, status=400)

    quand = _horodatage()
    carte = body.get("carte") is True
    qui = _nom_fichier(fiche["entretien"].get("personne"), 80) or "Portrait"
    fiche_lieu = {
        "personne": fiche["entretien"].get("personne"),
        "dossier": fiche.get("slug"),
        "village": village,
        "consentement_carte": carte,
        "recu_le": _iso_maintenant(),
        "quand": quand,
    }
    etat = _deposer(
        f"{qui} — village — {quand}.json",
        json.dumps(fiche_lieu, ensure_ascii=False, indent=2).encode("utf-8"),
        "application/json",
    )
    if etat != 201:
        return _json_resp({"ok": False, "erreur": "dépôt refusé", "nextcloud": etat}, status=502)

    v = _noter_recu(jeton, "lieu", {"forme": "lieu", "version": 0, "quand": quand, "village": village, "carte": carte})
    return _json_resp({"ok": True, "recu": v}, status=201)


@csrf_exempt
@require_http_methods(["POST"])
def api_portrait_terminer(request):
    jeton = request.GET.get("k") or ""
    fiche = _lire_entretien(jeton)
    if not fiche:
        return _json_resp({"ok": False, "erreur": "lien inconnu"}, status=404)
    if not _lire_recu(jeton, "fin"):
        _noter_recu(jeton, "fin", {"forme": "fin", "version": 1, "quand": _horodatage()})
    return _json_resp({"ok": True, **_etat_public(jeton, fiche)})


# ── Vues admin (almanak-tools/portrait.py via X-Portrait-Cle) ─────────────────

@csrf_exempt
@require_http_methods(["POST"])
def api_portrait_admin_media(request):
    if not _cle_valide(request):
        return _json_resp({"ok": False, "erreur": "clé"}, status=403)
    jeton = request.GET.get("jeton") or ""
    media_id = request.GET.get("id") or ""
    if not _lire_entretien(jeton) or not ID_MEDIA_RE.match(media_id):
        return _json_resp({"ok": False, "erreur": "cible"}, status=400)

    ctype = (request.META.get("CONTENT_TYPE") or "").split(";")[0].strip().lower()
    if not MEDIA_UPLOAD_RE.match(ctype):
        return _json_resp({"ok": False, "erreur": "format"}, status=415)

    corps = request.body
    if not corps or len(corps) > MAX_OCTETS:
        return _json_resp({"ok": False, "erreur": "taille"}, status=413)

    bin_path, meta_path = _chemin_media(jeton, media_id)
    bin_path.parent.mkdir(parents=True, exist_ok=True)
    bin_path.write_bytes(corps)
    _ecrire_json_atomique(meta_path, {"type": ctype, "octets": len(corps), "maj": _iso_maintenant()})
    return _json_resp({"ok": True, "id": media_id, "octets": len(corps)})


@csrf_exempt
@require_http_methods(["POST"])
def api_portrait_admin(request):
    if not _cle_valide(request):
        return _json_resp({"ok": False, "erreur": "clé"}, status=403)
    try:
        body = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return _json_resp({"ok": False, "erreur": "illisible"}, status=400)

    action = body.get("action")
    if action == "pousser":
        jeton = body.get("jeton") or ""
        avant = _lire_entretien(jeton) if jeton else None
        if jeton and not avant:
            return _json_resp({"ok": False, "erreur": "jeton inconnu"}, status=404)
        if not jeton:
            jeton = secrets.token_urlsafe(18)
        ent = nettoyer_entretien(body.get("entretien") or {})
        if not ent["personne"] or not ent["questions"]:
            return _json_resp({"ok": False, "erreur": "entretien incomplet"}, status=400)
        fiche = {
            "slug": _propre(body.get("slug"), 160),
            "entretien": ent,
            "ferme": bool(avant.get("ferme")) if avant else False,
            "cree": (avant.get("cree") if avant else None) or _iso_maintenant(),
            "maj": _iso_maintenant(),
        }
        _ecrire_json_atomique(_chemin_entretien(jeton), fiche)
        return _json_resp({"ok": True, "jeton": jeton, "questions": len(ent["questions"])})

    jeton = body.get("jeton") or ""
    fiche = _lire_entretien(jeton)
    if not fiche:
        return _json_resp({"ok": False, "erreur": "jeton inconnu"}, status=404)

    if action == "etat":
        return _json_resp({
            "ok": True,
            "slug": fiche.get("slug", ""),
            "maj": fiche.get("maj", ""),
            **_etat_public(jeton, fiche),
        })

    if action in ("fermer", "ouvrir"):
        fiche["ferme"] = action == "fermer"
        fiche["maj"] = _iso_maintenant()
        _ecrire_json_atomique(_chemin_entretien(jeton), fiche)
        return _json_resp({"ok": True, "ferme": fiche["ferme"]})

    return _json_resp({"ok": False, "erreur": "action inconnue"}, status=400)
