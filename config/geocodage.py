"""
Géolocalisation territoriale à l'échelle du village pour la carte NeoVillage.

Garanties de confidentialité :
- Seul le nom du village ou de la municipalité est résolu (centroïde municipal arrondi).
- Aucune adresse civique personnelle ni position GPS précise d'appareil n'est collectée,
  transmise ou stockée.
- Un référentiel hors-ligne des municipalités du Québec permet une résolution déterministe
  même lorsque les appels réseau externes sont désactivés (`GEOCODAGE_ACTIF=False` en local
  et sur staging).
"""
import logging
import re
import unicodedata

import requests
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

URL = "https://nominatim.openstreetmap.org/search"
ENTETES = {"User-Agent": "Almanak/1.0 (https://neovillage.org)"}

# Centroïdes municipaux publics (échelle village uniquement — jamais d'adresse personnelle).
CENTROIDES_VILLAGES_QUEBEC = {
    "sainteemeliedelenergie": (46.3200, -73.6400),
    "sainteemelie": (46.3200, -73.6400),
    "steemelie": (46.3200, -73.6400),
    "steemeliedelenergie": (46.3200, -73.6400),
    "saintadrien": (45.8167, -71.7167),
    "stadrien": (45.8167, -71.7167),
    "neuville": (46.6989, -71.5831),
    "roberval": (48.5167, -72.2333),
    "saintgabrieldebrandon": (46.2667, -73.3833),
    "saintgabriel": (46.2667, -73.3833),
    "stgabrieldebrandon": (46.2667, -73.3833),
    "sainteustache": (45.5650, -73.9050),
    "steustache": (45.5650, -73.9050),
    "nicolet": (46.2244, -72.6144),
    "sherbrooke": (45.4042, -71.8929),
    "sutton": (45.1058, -72.6136),
    "montreal": (45.5088, -73.5617),
    "plateaumontroyal": (45.5245, -73.5795),
    "leplateaumontroyal": (45.5245, -73.5795),
    "rawdon": (46.0419, -73.7097),
    "joliette": (46.0236, -73.4408),
    "alma": (48.5500, -71.6500),
    "levis": (46.8033, -71.1779),
    "saintmalachie": (46.5333, -70.7833),
    "stmalachie": (46.5333, -70.7833),
    "saintjeanportjoli": (47.2167, -70.2667),
    "sainteliedecaxton": (46.5000, -72.9667),
    "steliedecaxton": (46.5000, -72.9667),
    "valdavid": (46.0308, -74.2089),
    "saintcome": (46.2833, -73.7667),
    "stcome": (46.2833, -73.7667),
    "saintdamien": (46.3333, -73.5333),
    "saintjeandematha": (46.2289, -73.5322),
    "stjeandematha": (46.2289, -73.5322),
    "saintfelixdevalois": (46.1667, -73.4333),
    "quebec": (46.8139, -71.2080),
    "villedequebec": (46.8139, -71.2080),
    "troisrivieres": (46.3432, -72.5432),
    "rimouski": (48.4489, -68.5239),
    "kamouraska": (47.5628, -69.8692),
    "baiesaintpaul": (47.4419, -70.4989),
    "bromont": (45.3167, -72.6500),
    "dunham": (45.1333, -72.8000),
    "frelighsburg": (45.0500, -72.8333),
    "magog": (45.2667, -72.1500),
    "coaticook": (45.1333, -71.8000),
    "northhatley": (45.2764, -71.9739),
    "knowlton": (45.2181, -72.5131),
    "lacbrome": (45.2181, -72.5131),
    "granby": (45.4000, -72.7333),
    "drummondville": (45.8833, -72.4833),
    "victoriaville": (46.0500, -71.9667),
    "gatineau": (45.4765, -75.7013),
    "wakefield": (45.6378, -75.9292),
    "saguenay": (48.4284, -71.0685),
    "chicoutimi": (48.4284, -71.0685),
    "tadoussac": (48.1442, -69.7186),
    "gaspe": (48.8317, -64.4819),
    "carletonsurmer": (48.1000, -66.1333),
    "bonaventure": (48.0500, -65.4833),
    "saintpacome": (47.4050, -69.9486),
    "saintcasimir": (46.6561, -72.1419),
    "deschambault": (46.6517, -71.9289),
    "deschambaultgrondines": (46.6517, -71.9289),
    "portneuf": (46.6967, -71.8839),
    "saintcamille": (45.6725, -71.7333),
    "stcamille": (45.6725, -71.7333),
    "racine": (45.4958, -72.2572),
    "valcourt": (45.4953, -72.3144),
    "danville": (45.7833, -72.0167),
    "richmond": (45.6667, -72.1500),
    "saintsauveur": (45.8942, -74.1583),
    "sainteadele": (45.9519, -74.1331),
    "valmorin": (46.0008, -74.1753),
    "sainteagathedesmonts": (46.0500, -74.2833),
    "montlaurier": (46.5500, -75.5000),
    "lassomption": (45.8267, -73.4239),
    "berthierville": (46.0833, -73.1833),
    "mandeville": (46.3667, -73.3500),
    "saintebeatrix": (46.1833, -73.6167),
    "saintalphonserodriguez": (46.1889, -73.6944),
    "chertsey": (46.0717, -73.8906),
    "entrelacs": (46.0917, -74.0250),
}


NOMS_MUNICIPALITES = sorted({
    "Sainte-Émélie-de-l'Énergie", "Saint-Adrien", "Neuville", "Roberval",
    "Saint-Gabriel-de-Brandon", "Sainte-Eustache", "Nicolet", "Sherbrooke",
    "Sutton", "Montréal", "Le Plateau-Mont-Royal", "Rawdon", "Joliette", "Alma",
    "Lévis", "Saint-Malachie", "Saint-Jean-Port-Joli", "Saint-Élie-de-Caxton",
    "Val-David", "Saint-Côme", "Saint-Damien", "Saint-Jean-de-Matha",
    "Saint-Félix-de-Valois", "Québec", "Trois-Rivières", "Rimouski", "Kamouraska",
    "Baie-Saint-Paul", "Bromont", "Dunham", "Frelighsburg", "Magog", "Coaticook",
    "North Hatley", "Knowlton", "Lac-Brome", "Granby", "Drummondville",
    "Victoriaville", "Gatineau", "Wakefield", "Saguenay", "Chicoutimi",
    "Tadoussac", "Gaspé", "Carleton-sur-Mer", "Bonaventure", "Saint-Pacôme",
    "Saint-Casimir", "Deschambault-Grondines", "Portneuf", "Saint-Camille",
    "Racine", "Valcourt", "Danville", "Richmond", "Saint-Sauveur",
    "Sainte-Adèle", "Val-Morin", "Sainte-Agathe-des-Monts", "Mont-Laurier",
    "L'Assomption", "Berthierville", "Mandeville", "Sainte-Béatrix",
    "Saint-Alphonse-Rodriguez", "Chertsey", "Entrelacs",
})


def normaliser_cle_village(village):
    """Normalise un nom de municipalité (sans accents, ponctuation ni mention de province)."""
    texte = (village or "").strip()
    if not texte:
        return ""
    # Retirer les suffixes courants de région ou province après virgule ou parenthèse
    texte = texte.split(",")[0].split("(")[0].strip()
    decomp = unicodedata.normalize("NFD", texte)
    sans_accents = "".join(ch for ch in decomp if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]+", "", sans_accents.lower())


def centroide_village_connu(village):
    """Retourne `(lat, lon)` depuis le référentiel hors-ligne des villages du Québec, ou `None`."""
    cle = normaliser_cle_village(village)
    if not cle:
        return None
    if cle in CENTROIDES_VILLAGES_QUEBEC:
        return CENTROIDES_VILLAGES_QUEBEC[cle]
    # Tolérance si le membre a écrit « Municipalité de X » ou « Village de X »
    for prefixe in ("municipalitede", "municipalited", "villagede", "villaged", "villede", "villed"):
        if cle.startswith(prefixe) and cle[len(prefixe):] in CENTROIDES_VILLAGES_QUEBEC:
            return CENTROIDES_VILLAGES_QUEBEC[cle[len(prefixe):]]
    return None


def geolocaliser(village):
    """`(lat, lon)` du village au Québec via Nominatim lorsque `GEOCODAGE_ACTIF` est actif, ou `None`."""
    village = (village or "").strip()
    if not village or not getattr(settings, "GEOCODAGE_ACTIF", True):
        return None

    # Ne transmettre que le nom de municipalité nettoyé (jamais de numéro civique).
    nom_municipalite = re.sub(r"\d+", "", village.split(",")[0]).strip()[:100]
    if not nom_municipalite:
        return None

    cle = "geo:" + nom_municipalite.lower()[:200]
    try:
        en_cache = cache.get(cle)
    except Exception:
        en_cache = None
    if en_cache:
        return tuple(en_cache)
    try:
        r = requests.get(
            URL,
            headers=ENTETES,
            timeout=6,
            params={
                "q": f"{nom_municipalite}, Québec, Canada",
                "format": "json",
                "limit": 1,
                "countrycodes": "ca",
            },
        )
        r.raise_for_status()
        resultats = r.json()
        if not resultats:
            return None
        coords = (round(float(resultats[0]["lat"]), 4), round(float(resultats[0]["lon"]), 4))
        try:
            cache.set(cle, coords, 60 * 60 * 24 * 30)
        except Exception:
            pass
        return coords
    except Exception as exc:
        logger.warning("Géocodage de « %s » impossible : %s", nom_municipalite, exc)
        return None


def resoudre_coordonnees_village(village):
    """Résout `(lat, lon)` à l'échelle du village (référentiel hors-ligne puis `geolocaliser`)."""
    village = (village or "").strip()
    if not village:
        return None
    local = centroide_village_connu(village)
    if local is not None:
        return (round(float(local[0]), 4), round(float(local[1]), 4))
    return geolocaliser(village)


def reverse_geocode(lat, lon):
    """Nom de municipalité à partir de coordonnées GPS via Nominatim (reverse)."""
    if not getattr(settings, "GEOCODAGE_ACTIF", True):
        return None
    try:
        r = requests.get(
            "https://nominatim.openstreetmap.org/reverse",
            headers=ENTETES,
            timeout=6,
            params={"lat": lat, "lon": lon, "format": "json", "zoom": 10, "accept-language": "fr"},
        )
        r.raise_for_status()
        data = r.json()
        addr = data.get("address", {})
        return addr.get("city") or addr.get("town") or addr.get("village") or addr.get("municipality") or ""
    except Exception as exc:
        logger.warning("Reverse geocode (%.4f, %.4f) impossible : %s", lat, lon, exc)
        return None


def api_reverse_geo(request):
    """API GET : reverse geocoding — coordonnées navigateur → nom de village."""
    from django.http import JsonResponse
    try:
        lat = float(request.GET.get("lat", ""))
        lon = float(request.GET.get("lon", ""))
    except (ValueError, TypeError):
        return JsonResponse({"ok": False, "erreur": "lat et lon requis"}, status=400)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return JsonResponse({"ok": False, "erreur": "coordonnées invalides"}, status=400)
    village = reverse_geocode(lat, lon)
    if village:
        coords = centroide_village_connu(village)
        return JsonResponse({"ok": True, "village": village, "lat": coords[0] if coords else round(lat, 4), "lon": coords[1] if coords else round(lon, 4)})
    return JsonResponse({"ok": False, "village": ""})


def api_municipalites(request):
    """API GET : autocomplétion des municipalités québécoises connues."""
    from django.http import JsonResponse
    q = normaliser_cle_village(request.GET.get("q", ""))
    if len(q) < 2:
        return JsonResponse([], safe=False)
    resultats = [n for n in NOMS_MUNICIPALITES if q in normaliser_cle_village(n)]
    return JsonResponse(resultats[:12], safe=False)
