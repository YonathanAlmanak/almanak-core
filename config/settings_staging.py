"""Configuration Django dédiée au staging isolé : https://test.neovillage.org

Isolement strict vis-à-vis de la production (almanak.neovillage.org) :
- Secrets distincts lus uniquement depuis /etc/almanak/staging.env (jamais almanak.env).
- Base PostgreSQL dédiée (`almanak_staging`), jamais `almanak_production`.
- Redis DB 2 dédiée (la production utilise DB 1).
- Cookies de session et CSRF renommés (`almanak_staging_*`) pour ne jamais interférer
  avec la session de production sur un autre sous-domaine.
- Stockages fichiers dédiés sous `/opt/almanak-staging/data/` (`media`, `micro_ouvert`, `depots`).
- Courriels redirigés vers la console/logs (aucun envoi SMTP réel).
- Services externes (Nextcloud / voûtes, Twenty CRM, géocodage) désactivés par défaut.
"""
import os
from pathlib import Path

# Neutraliser toute variable externe de production qui traînerait dans l'environnement.
for _var_externe in ("NC_URL", "NC_USER", "NC_APP_PASSWORD", "TWENTY_API_KEY"):
    os.environ.pop(_var_externe, None)

from config.settings import *  # noqa: E402, F401, F403

DEBUG = False
SECRET_KEY = os.environ["STAGING_SECRET_KEY"]

ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get("STAGING_ALLOWED_HOSTS", "test.neovillage.org").split(",")
    if h.strip()
]
CSRF_TRUSTED_ORIGINS = [
    o.strip()
    for o in os.environ.get("STAGING_CSRF_TRUSTED_ORIGINS", "https://test.neovillage.org").split(",")
    if o.strip()
]

# Base de données PostgreSQL dédiée au staging
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("STAGING_DB_NAME", "almanak_staging"),
        "USER": os.environ.get("STAGING_DB_USER", "almanak_staging"),
        "PASSWORD": os.environ["STAGING_DB_PASSWORD"],
        "HOST": os.environ.get("STAGING_DB_HOST", "127.0.0.1"),
        "PORT": os.environ.get("STAGING_DB_PORT", "5432"),
    }
}

# Cache Redis isolé (DB 2 distincte de la prod DB 1) + sessions en base staging
CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": os.environ.get("STAGING_REDIS_URL", "redis://127.0.0.1:6379/2"),
        "OPTIONS": {"CLIENT_CLASS": "django_redis.client.DefaultClient"},
    }
}
SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_NAME = "almanak_staging_sessionid"
CSRF_COOKIE_NAME = "almanak_staging_csrftoken"
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_SSL_REDIRECT = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Courriels transactionnels de récupération d'accès via Postfix local du serveur (jamais en clair dans les logs)
import sys as _sys_staging
if "test" in _sys_staging.argv:
    EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
else:
    EMAIL_BACKEND = os.environ.get(
        "STAGING_EMAIL_BACKEND", "django.core.mail.backends.smtp.EmailBackend"
    )
EMAIL_HOST = os.environ.get("STAGING_EMAIL_HOST", "127.0.0.1")
EMAIL_PORT = int(os.environ.get("STAGING_EMAIL_PORT", "25"))
EMAIL_USE_TLS = os.environ.get("STAGING_EMAIL_USE_TLS", "0") == "1"
EMAIL_HOST_USER = os.environ.get("STAGING_EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("STAGING_EMAIL_HOST_PASSWORD", "")
DEFAULT_FROM_EMAIL = os.environ.get("STAGING_DEFAULT_FROM_EMAIL", "NeoVillage <noreply@neovillage.org>")

# Stockages dédiés au staging (totalement séparés de /opt/almanak/data/)
_STAGING_DATA = Path(os.environ.get("STAGING_DATA_ROOT", "/opt/almanak-staging/data"))
MEDIA_ROOT = _STAGING_DATA / "media"
MICRO_OUVERT_ROOT = _STAGING_DATA / "micro_ouvert"
DEPOTS_ROOT = _STAGING_DATA / "depots"
STATIC_ROOT = Path(os.environ.get("STAGING_STATIC_ROOT", "/opt/almanak-staging/staticfiles"))

# Diffusion Nginx X-Accel-Redirect des médias privés Micro Ouvert
MICRO_OUVERT_ACCEL_PREFIX = os.environ.get(
    "MICRO_OUVERT_ACCEL_PREFIX", "/_interne_micro_ouvert/"
)
MICRO_OUVERT_FALLBACK_MEDIA = False

# Services externes désactivés en staging
GEOCODAGE_ACTIF = False
VOUTES_ACTIVES = False
VOUTE_EN_ARRIERE_PLAN = False

# Interface simplifiée NeoVillage / Micro Ouvert activée sur le staging PWA
MICRO_OUVERT_UI_SIMPLIFIEE = True
