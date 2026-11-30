"""
Géolocalisation du village (30/11/26) : pour que chaque Portrait atterrisse sur
la carte du réseau de neovillage.org.

Seul le nom du village part vers le service (Nominatim d'OpenStreetMap), jamais
le nom de la personne. Un échec ne bloque jamais l'enregistrement du profil.
"""
import logging

import requests
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

URL = "https://nominatim.openstreetmap.org/search"
ENTETES = {"User-Agent": "Almanak/1.0 (https://neovillage.org)"}


def geolocaliser(village):
    """(lat, lon) du village au Québec, ou None."""
    village = (village or "").strip()
    if not village or not getattr(settings, "GEOCODAGE_ACTIF", True):
        return None
    cle = "geo:" + village.lower()[:200]
    try:
        en_cache = cache.get(cle)
    except Exception:
        en_cache = None
    if en_cache:
        return tuple(en_cache)
    try:
        r = requests.get(URL, headers=ENTETES, timeout=6, params={
            "q": f"{village}, Québec, Canada", "format": "json", "limit": 1, "countrycodes": "ca",
        })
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
        logger.warning("Géocodage de « %s » impossible : %s", village, exc)
        return None
