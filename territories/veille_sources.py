"""Moteur de collecte souverain multi-sources (YouTube Atom, Substack, podcasts et RSS/Atom).

Zéro dépendance externe (stdlib Python uniquement), protégé contre SSRF :
- Vérifie que chaque URL et chaque redirection pointe vers une IP publique.
- Lit au plus 4 Mo par flux avec délai maximal de 15 s (jamais bloquant pour Gunicorn).
- Centralise la logique de normalisation, détection de plateforme, synchronisation et seed.
"""

from __future__ import annotations

import html
import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

from django.utils import timezone

from .models import ContenuVeille, SourceVeille

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) NeovillageCollecteur/2.1"}
MAX_FEED_BYTES = 4 * 1024 * 1024  # 4 Mo
HTTP_TIMEOUT = 15

THEMES_VALIDES = frozenset(code for code, _ in SourceVeille.THEMES_CHOIX)
STATUTS_VALIDES = frozenset(code for code, _ in SourceVeille.STATUTS)
PLATEFORMES_VALIDES = frozenset(code for code, _ in SourceVeille.PLATEFORMES)
TYPES_VALIDES = frozenset(code for code, _ in SourceVeille.TYPES_CONTENU)

SOURCES_DEFAUT = [
    {
        "url": "https://www.youtube.com/@nouveauvillage/videos",
        "nom": "Yonathan @ Ste-Émélie-de-l'Énergie",
        "plateforme": SourceVeille.YOUTUBE,
        "statut": SourceVeille.ORIGINAL,
        "type_force": "",
        "themes": ["villages", "culture"],
        "auto_publier": False,
        "max_elements": 10,
        "note": "Chaîne YouTube officielle Néovillage (Entrevues, Vox Pop, chansons…).",
    },
    {
        "url": "https://neovillage.substack.com/feed",
        "nom": "Néovillage · Substack",
        "plateforme": SourceVeille.SUBSTACK,
        "statut": SourceVeille.ORIGINAL,
        "type_force": "",
        "themes": ["villages", "culture"],
        "auto_publier": False,
        "max_elements": 10,
        "note": "Substack officiel de Néovillage (articles, essais, balados).",
    },
    {
        "url": "https://www.youtube.com/@EliottMeunier/videos",
        "nom": "Eliott Meunier · Audeon",
        "plateforme": SourceVeille.YOUTUBE,
        "statut": SourceVeille.RESEAU,
        "type_force": "reseau",
        "themes": ["ia"],
        "auto_publier": True,
        "max_elements": 6,
        "note": "Réseau élargi — actu IA & souveraineté numérique.",
    },
    {
        "url": "https://www.youtube.com/@ReTribalize/videos",
        "nom": "ReTribalize Project",
        "plateforme": SourceVeille.YOUTUBE,
        "statut": SourceVeille.RESEAU,
        "type_force": "reseau",
        "themes": ["villages"],
        "auto_publier": True,
        "max_elements": 6,
        "note": "Réseau élargi — villages et communautés intentionnelles.",
    },
    {
        "url": "https://www.youtube.com/@JonathanPageau-fran%C3%A7ais/videos",
        "nom": "Jonathan Pageau",
        "plateforme": SourceVeille.YOUTUBE,
        "statut": SourceVeille.RESEAU,
        "type_force": "reseau",
        "themes": ["culture"],
        "auto_publier": True,
        "max_elements": 6,
        "note": "Réseau élargi — culture, symbolisme et sens.",
    },
    {
        "url": "https://www.youtube.com/@thesolarireport/videos",
        "nom": "Catherine Austin Fitts · The Solari Report",
        "plateforme": SourceVeille.YOUTUBE,
        "statut": SourceVeille.RESEAU,
        "type_force": "reseau",
        "themes": ["economie", "ia"],
        "auto_publier": True,
        "max_elements": 6,
        "note": "Réseau élargi — souveraineté économique.",
    },
    {
        "url": "https://www.youtube.com/@RegenereThierryCasasnovas/videos",
        "nom": "Thierry Casasnovas · Régénère",
        "plateforme": SourceVeille.YOUTUBE,
        "statut": SourceVeille.RESEAU,
        "type_force": "reseau",
        "themes": ["autonomie"],
        "auto_publier": True,
        "max_elements": 6,
        "note": "Réseau élargi — santé et autonomie.",
    },
    {
        "url": "https://www.youtube.com/@offgridcurtisstone/videos",
        "nom": "Curtis Stone · Off-Grid",
        "plateforme": SourceVeille.YOUTUBE,
        "statut": SourceVeille.RESEAU,
        "type_force": "reseau",
        "themes": ["autonomie"],
        "auto_publier": True,
        "max_elements": 6,
        "note": "Réseau élargi — agriculture et autonomie territoriale.",
    },
    {
        "url": "https://www.youtube.com/@IdrissJAberkane/videos",
        "nom": "Idriss Aberkane",
        "plateforme": SourceVeille.YOUTUBE,
        "statut": SourceVeille.RESEAU,
        "type_force": "reseau",
        "themes": ["ia"],
        "auto_publier": True,
        "max_elements": 6,
        "note": "Réseau élargi — souveraineté, science et IA.",
    },
    {
        "url": "https://www.youtube.com/@jessica_friday/videos",
        "nom": "Jessica Friday",
        "plateforme": SourceVeille.YOUTUBE,
        "statut": SourceVeille.RESEAU,
        "type_force": "reseau",
        "themes": ["villages", "economie"],
        "auto_publier": True,
        "max_elements": 6,
        "note": "Réseau élargi — WEconomy et mouvements régénératifs.",
    },
]


class ErreurUrlInterdite(ValueError):
    """Levée lorsqu'une URL cible un hôte privé/local ou un schéma non autorisé."""


def detecter_plateforme(url: str) -> str:
    u = (url or "").strip().lower()
    if "youtube.com" in u or "youtu.be" in u or u.startswith("@"):
        return SourceVeille.YOUTUBE
    if "substack.com" in u:
        return SourceVeille.SUBSTACK
    return SourceVeille.RSS


def normaliser_url(url: str, plateforme: str | None = None) -> str:
    url = (url or "").strip().rstrip("/")
    if not url:
        raise ErreurUrlInterdite("Adresse URL vide.")
    plat = plateforme or detecter_plateforme(url)
    if plat == SourceVeille.YOUTUBE:
        if "feeds/videos.xml" in url:
            return url
        if not url.startswith(("http://", "https://")):
            url = "https://www.youtube.com/" + url.lstrip("/")
        url = re.sub(r"/(featured|videos|shorts|streams|about|playlists)$", "", url)
        return url + "/videos"
    if not url.startswith(("http://", "https://")):
        url = "https://" + url.lstrip("/")
    if plat == SourceVeille.SUBSTACK and not url.lower().endswith("/feed"):
        url = re.sub(r"/(archive|about|podcast)$", "", url, flags=re.I)
        return url + "/feed"
    return url


def verifier_url_publique(url: str) -> str:
    """Empêche toute requête SSRF vers un hôte local ou réseau privé."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ErreurUrlInterdite("Seuls les liens http:// et https:// sont autorisés.")
    hote = (parsed.hostname or "").strip().lower()
    if not hote or hote in ("localhost", "localhost.localdomain") or hote.endswith((".local", ".internal")):
        raise ErreurUrlInterdite("Hôte local ou interne interdit.")

    # Si l'hôte est directement une IP littérale
    try:
        ip_direct = ipaddress.ip_address(hote)
    except ValueError:
        ip_direct = None

    if ip_direct is not None:
        if not ip_direct.is_global:
            raise ErreurUrlInterdite("Adresse IP non publique interdite.")
        return url

    try:
        infos = socket.getaddrinfo(hote, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ErreurUrlInterdite(f"Hôte introuvable : {hote}") from exc

    if not infos:
        raise ErreurUrlInterdite(f"Aucune adresse résolue pour {hote}.")
    for fam, _, _, _, sockaddr in infos:
        if fam not in (socket.AF_INET, socket.AF_INET6):
            continue
        ip = ipaddress.ip_address(sockaddr[0])
        if not ip.is_global:
            raise ErreurUrlInterdite("Adresse IP privée ou réservée interdite.")
    return url


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        cible = urllib.parse.urljoin(req.full_url, newurl)
        verifier_url_publique(cible)
        return super().redirect_request(req, fp, code, msg, headers, cible)


def lire_url_publique(url: str) -> bytes:
    """Télécharge une URL publique vérifiée (max 4 Mo, timeout 15 s)."""
    verifier_url_publique(url)
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    req = urllib.request.Request(url, headers=UA)
    with opener.open(req, timeout=HTTP_TIMEOUT) as resp:
        data = resp.read(MAX_FEED_BYTES + 1)
        if len(data) > MAX_FEED_BYTES:
            raise ValueError("Flux distant trop volumineux (> 4 Mo).")
        return data


def nettoyer_texte(s: str, n: int = 240) -> str:
    s = re.sub(r"<[^>]+>", " ", html.unescape(s or ""))
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[:n].rsplit(" ", 1)[0] + "…"


def deduire_genre(titre: str) -> str | None:
    t = (titre or "").lower()
    if "balado" in t or "podcast" in t:
        return "balado"
    if any(m in t for m in ("chanson", "song", "poème", "poeme", "version originale")):
        return "chanson"
    if "vox pop" in t:
        return "voxpop"
    if any(m in t for m in (" avec ", "dans mon village", "sur la route", "autrement", "entrevue")):
        return "entrevue"
    return None


def _date_iso(valeur: str | None) -> str:
    if not valeur:
        return ""
    brut = valeur.strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", brut):
        return brut[:10]
    try:
        return parsedate_to_datetime(brut).date().isoformat()
    except Exception:
        return ""


def _youtube_channel_id(url: str) -> str | None:
    m = re.search(r"channel_id=(UC[\w-]+)", url) or re.search(r"/channel/(UC[\w-]+)", url)
    if m:
        return m.group(1)
    page = lire_url_publique(url).decode("utf-8", errors="ignore")
    m2 = re.search(r'"externalId":"(UC[\w-]+)"|"channelId":"(UC[\w-]+)"', page)
    return (m2.group(1) or m2.group(2)) if m2 else None


def inspecter_source(url_brut: str, plateforme_forcee: str | None = None) -> dict:
    """Valide une URL publique, la normalise et tente de détecter son nom & sa plateforme."""
    plat = plateforme_forcee if plateforme_forcee in PLATEFORMES_VALIDES else detecter_plateforme(url_brut)
    url = normaliser_url(url_brut, plat)
    verifier_url_publique(url)

    nom = ""
    if plat == SourceVeille.YOUTUBE:
        cid = _youtube_channel_id(url)
        if not cid:
            raise ValueError("Impossible d'identifier cette chaîne YouTube (vérifie le lien @nom ou /channel/UC…).")
        root = ET.fromstring(lire_url_publique(f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"))
        ns = {"a": "http://www.w3.org/2005/Atom"}
        nom = html.unescape(root.findtext("a:title", "", ns) or "").strip()
    else:
        root = ET.fromstring(lire_url_publique(url))
        chan = root.find("channel")
        if chan is not None:
            nom = html.unescape(chan.findtext("title") or "").strip()
            a_audio = any(
                (enc.get("type") or "").lower().startswith("audio")
                for enc in chan.findall("item/enclosure")[:5]
            )
            if a_audio and plat == SourceVeille.RSS:
                plat = SourceVeille.PODCAST
        else:
            ns = {"a": "http://www.w3.org/2005/Atom"}
            nom = html.unescape(root.findtext("a:title", "", ns) or "").strip()

    if not nom:
        hote = urllib.parse.urlparse(url).hostname or "Source"
        nom = hote.replace("www.", "")
    return {"url": url, "nom": nom[:160], "plateforme": plat}


def _collecter_youtube(src: SourceVeille) -> list[dict]:
    cid = _youtube_channel_id(src.url)
    if not cid:
        raise ValueError("Identifiant de chaîne YouTube introuvable.")
    root = ET.fromstring(lire_url_publique(f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"))
    ns = {
        "a": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
        "m": "http://search.yahoo.com/mrss/",
    }
    limite = max(1, min(int(src.max_elements or 8), 25))
    items: list[dict] = []
    for ent in root.findall("a:entry", ns)[:limite]:
        vid = (ent.findtext("yt:videoId", "", ns) or "").strip()
        titre = html.unescape(ent.findtext("a:title", "", ns) or "").strip()
        pub_s = (ent.findtext("a:published", "", ns) or "")[:10]
        desc = ent.findtext("m:group/m:description", "", ns) or ""
        if not vid or not titre:
            continue
        if src.statut == SourceVeille.RESEAU and re.match(r"^\s*(annonce|announcement)\b", titre, re.I):
            continue
        type_item = src.type_force or (
            "reseau" if src.statut == SourceVeille.RESEAU else (deduire_genre(titre) or "video")
        )
        resume = nettoyer_texte(
            " ".join(
                l for l in desc.splitlines()
                if "http" not in l and not re.match(r"\s*\d{1,2}:\d{2}", l)
            )
        )
        items.append({
            "lien": f"https://www.youtube.com/watch?v={vid}",
            "plateforme": SourceVeille.YOUTUBE,
            "type": type_item,
            "titre": titre[:240],
            "date_publication": pub_s,
            "resume": resume,
            "image": f"https://img.youtube.com/vi/{vid}/hqdefault.jpg",
            "youtube_id": vid,
            "audio_url": "",
        })
    return items


def _collecter_rss(src: SourceVeille) -> list[dict]:
    root = ET.fromstring(lire_url_publique(src.url))
    limite = max(1, min(int(src.max_elements or 8), 25))
    ns_content = "{http://purl.org/rss/1.0/modules/content/}encoded"
    ns_itunes_img = "{http://www.itunes.com/dtds/podcast-1.0.dtd}image"
    ns_media_thumb = "{http://search.yahoo.com/mrss/}thumbnail"
    ns_media_content = "{http://search.yahoo.com/mrss/}content"

    channel_img = ""
    chan = root.find("channel")
    if chan is not None:
        it_img = chan.find(ns_itunes_img)
        if it_img is not None and it_img.get("href"):
            channel_img = it_img.get("href") or ""
        elif chan.findtext("image/url"):
            channel_img = chan.findtext("image/url") or ""

    items_rss = list(root.iter("item"))
    out: list[dict] = []

    if items_rss:
        for it in items_rss[:limite]:
            titre = html.unescape(it.findtext("title") or "").strip()
            lien = (it.findtext("link") or "").strip()
            if not titre or not lien:
                continue
            desc = it.findtext("description") or ""
            corps = it.findtext(ns_content) or ""
            yt = re.search(r"(?:youtube\.com/(?:embed/|watch\?v=)|youtu\.be/)([\w-]{11})", corps or desc)

            image = ""
            audio = ""
            for enc in it.findall("enclosure"):
                etype = (enc.get("type") or "").lower()
                eurl = (enc.get("url") or "").strip()
                if not eurl:
                    continue
                if etype.startswith("image") and not image:
                    image = eurl
                elif etype.startswith("audio") and not audio:
                    audio = eurl

            if not image:
                it_img = it.find(ns_itunes_img)
                if it_img is not None and it_img.get("href"):
                    image = it_img.get("href") or ""
            if not image:
                m_th = it.find(ns_media_thumb)
                if m_th is not None and m_th.get("url"):
                    image = m_th.get("url") or ""
            if not image:
                m_ct = it.find(ns_media_content)
                if m_ct is not None and (m_ct.get("medium") == "image" or (m_ct.get("type") or "").startswith("image")):
                    image = m_ct.get("url") or ""
            if not image:
                image = channel_img

            plat_eff = SourceVeille.PODCAST if (src.plateforme == SourceVeille.PODCAST or audio) else src.plateforme
            type_item = src.type_force or (
                "reseau" if src.statut == SourceVeille.RESEAU and not audio
                else ("balado" if audio else (deduire_genre(titre) or "texte"))
            )
            out.append({
                "lien": lien[:500],
                "plateforme": plat_eff,
                "type": type_item,
                "titre": titre[:240],
                "date_publication": _date_iso(it.findtext("pubDate")),
                "resume": nettoyer_texte(desc) or nettoyer_texte(corps),
                "image": image[:500],
                "youtube_id": yt.group(1) if yt else "",
                "audio_url": audio[:500],
            })
        return out

    # Fallback Atom générique
    ns = {"a": "http://www.w3.org/2005/Atom"}
    for ent in root.findall("a:entry", ns)[:limite]:
        titre = html.unescape(ent.findtext("a:title", "", ns) or "").strip()
        lien = ""
        for l in ent.findall("a:link", ns):
            if l.get("rel") in (None, "alternate") and l.get("href"):
                lien = (l.get("href") or "").strip()
                break
        if not titre or not lien:
            continue
        desc = ent.findtext("a:summary", "", ns) or ent.findtext("a:content", "", ns) or ""
        type_item = src.type_force or (
            "reseau" if src.statut == SourceVeille.RESEAU else (deduire_genre(titre) or "texte")
        )
        out.append({
            "lien": lien[:500],
            "plateforme": src.plateforme,
            "type": type_item,
            "titre": titre[:240],
            "date_publication": _date_iso(ent.findtext("a:published", "", ns) or ent.findtext("a:updated", "", ns)),
            "resume": nettoyer_texte(desc),
            "image": channel_img[:500],
            "youtube_id": "",
            "audio_url": "",
        })
    return out


def nettoyer_themes(themes) -> list[str]:
    if not isinstance(themes, (list, tuple)):
        return []
    out: list[str] = []
    for t in themes:
        code = str(t or "").strip().lower()
        if code in THEMES_VALIDES and code not in out:
            out.append(code)
    return out


def synchroniser_source(src: SourceVeille) -> dict:
    """Collecte les derniers contenus d'une SourceVeille et les enregistre sans écraser les choix manuels."""
    try:
        items = _collecter_youtube(src) if src.plateforme == SourceVeille.YOUTUBE else _collecter_rss(src)
    except Exception as exc:
        err = str(exc).strip()[:280] or "Erreur de collecte"
        src.derniere_sync = timezone.now()
        src.derniere_erreur = err
        src.save(update_fields=["derniere_sync", "derniere_erreur", "modifie_le"])
        return {"ok": False, "nouveaux": 0, "total": 0, "erreur": err}

    nouveaux = 0
    themes_propres = nettoyer_themes(src.themes)
    etat_initial = ContenuVeille.PUBLIE if src.auto_publier else ContenuVeille.EN_ATTENTE

    for it in items:
        existant = ContenuVeille.objects.filter(lien=it["lien"]).first()
        if existant:
            # Met à jour les métadonnées de la source sans jamais écraser l'état éditorial choisi
            existant.themes = themes_propres
            existant.statut_source = src.statut
            existant.signature = src.nom
            existant.type = it["type"]
            if it["image"] and not existant.image:
                existant.image = it["image"]
            if it["resume"] and not existant.resume:
                existant.resume = it["resume"]
            existant.save(update_fields=["themes", "statut_source", "signature", "type", "image", "resume", "modifie_le"])
        else:
            ContenuVeille.objects.create(
                source=src,
                lien=it["lien"],
                plateforme=it["plateforme"],
                type=it["type"],
                statut_source=src.statut,
                titre=it["titre"],
                date_publication=it["date_publication"],
                resume=it["resume"],
                image=it["image"],
                youtube_id=it["youtube_id"],
                audio_url=it["audio_url"],
                signature=src.nom,
                themes=themes_propres,
                etat=etat_initial,
            )
            nouveaux += 1

    src.derniere_sync = timezone.now()
    src.derniere_erreur = ""
    src.save(update_fields=["derniere_sync", "derniere_erreur", "modifie_le"])
    return {"ok": True, "nouveaux": nouveaux, "total": len(items), "erreur": ""}


def importer_sources_defaut() -> int:
    """Importe de façon idempotente les 10 sources historiques Néovillage si absentes."""
    ajoutees = 0
    for cfg in SOURCES_DEFAUT:
        _, cree = SourceVeille.objects.get_or_create(
            url=cfg["url"],
            defaults={
                "nom": cfg["nom"],
                "plateforme": cfg["plateforme"],
                "statut": cfg["statut"],
                "type_force": cfg["type_force"],
                "themes": list(cfg["themes"]),
                "auto_publier": cfg["auto_publier"],
                "actif": True,
                "max_elements": cfg["max_elements"],
                "note": cfg["note"],
            },
        )
        if cree:
            ajoutees += 1
    return ajoutees
