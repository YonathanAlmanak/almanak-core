from pathlib import Path
import os
import sys

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get('SECRET_KEY', 'dev-insecure-change-in-prod')
DEBUG = os.environ.get('DEBUG', 'False') == 'True'
ALLOWED_HOSTS = os.environ.get('ALLOWED_HOSTS', 'almanak.neovillage.org,localhost').split(',')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django_htmx',
    'accounts',
    'profiles',
    'territories',
    'missions',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'profiles.middleware.CollaborateurMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'django_htmx.middleware.HtmxMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'profiles.context_processors.user_profile',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.environ.get('DB_NAME', 'almanak_production'),
        'USER': os.environ.get('DB_USER', 'almanak'),
        'PASSWORD': os.environ.get('DB_PASSWORD', ''),
        'HOST': os.environ.get('DB_HOST', '127.0.0.1'),
        'PORT': os.environ.get('DB_PORT', '5432'),
    }
}

CACHES = {
    'default': {
        'BACKEND': 'django_redis.cache.RedisCache',
        'LOCATION': os.environ.get('REDIS_URL', 'redis://127.0.0.1:6379/1'),
        'OPTIONS': {'CLIENT_CLASS': 'django_redis.client.DefaultClient'},
    }
}
# Tests sur la forge : pas de Redis sur le runner, cache en mémoire.
if os.environ.get('CACHE_LOCMEM') == '1':
    CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}

# cached_db : rapide (Redis) et durable — un redémarrage de Redis ne déconnecte plus personne
SESSION_ENGINE = 'django.contrib.sessions.backends.cached_db'
SESSION_COOKIE_AGE = 60 * 60 * 24 * 30  # « Garder ma session ouverte » : 30 jours
SESSION_CACHE_ALIAS = 'default'

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'fr-ca'
TIME_ZONE = 'America/Toronto'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'

MEDIA_URL = '/media/'
MEDIA_ROOT = Path(os.environ.get('MEDIA_ROOT', str(BASE_DIR / 'media')))

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

AUTHENTICATION_BACKENDS = ['accounts.auth.NomOuCourrielBackend']
PASSWORD_RESET_TIMEOUT = 60 * 60 * 48  # lien « mot de passe oublié » : 48 heures

LOGIN_REDIRECT_URL = '/profil/'
LOGOUT_REDIRECT_URL = '/deconnexion/'
CSRF_FAILURE_VIEW = 'accounts.auth.echec_csrf'
LOGIN_URL = '/connexion/'

EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST = os.environ.get('EMAIL_HOST', 'mail.neovillage.org')
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '587'))
# En prod : Postfix local (127.0.0.1:25, sans TLS) — réglé dans /etc/almanak/almanak.env
EMAIL_USE_TLS = os.environ.get('EMAIL_USE_TLS', 'True') == 'True'
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
DEFAULT_FROM_EMAIL = 'Almanak <noreply@neovillage.org>'

SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
SECURE_SSL_REDIRECT = not DEBUG
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
CSRF_TRUSTED_ORIGINS = os.environ.get(
    'CSRF_TRUSTED_ORIGINS',
    'https://almanak.neovillage.org'
).split(',')

if 'test' in sys.argv:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': ':memory:',
        }
    }
    CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
    SESSION_ENGINE = 'django.contrib.sessions.backends.db'
    SECURE_SSL_REDIRECT = False
    SESSION_COOKIE_SECURE = False
    CSRF_COOKIE_SECURE = False


# Géolocalisation des villages (config/geocodage.py) : coupée pendant les tests.
import sys as _sys
GEOCODAGE_ACTIF = os.environ.get('GEOCODAGE_ACTIF', '1') == '1' and 'test' not in _sys.argv

# Fichiers déposés : hors de /media/ (public) et hors des releases (durable).
_DONNEES = Path('/opt/almanak/data')
DEPOTS_ROOT = Path(os.environ.get('DEPOTS_ROOT', str(
    _DONNEES / 'depots' if _DONNEES.exists() else BASE_DIR / 'depots')))

# Médias Micro Ouvert : hors de /media/ (public) et hors des releases (durable).
MICRO_OUVERT_ROOT = Path(os.environ.get('MICRO_OUVERT_ROOT', str(
    _DONNEES / 'micro_ouvert' if _DONNEES.exists() else BASE_DIR / 'micro_ouvert')))
if 'test' in _sys.argv and 'MICRO_OUVERT_ROOT' not in os.environ:
    import tempfile as _tempfile
    MICRO_OUVERT_ROOT = Path(_tempfile.mkdtemp(prefix='almanak_test_micro_ouvert_'))

# Portraits par entrevue différée : hors de /media/ (public) et hors des releases (durable).
PORTRAITS_ROOT = Path(os.environ.get('PORTRAITS_ROOT', str(
    _DONNEES / 'portraits' if _DONNEES.exists() else BASE_DIR / 'portraits_data')))
if 'test' in _sys.argv and 'PORTRAITS_ROOT' not in os.environ:
    import tempfile as _tempfile_portraits
    PORTRAITS_ROOT = Path(_tempfile_portraits.mkdtemp(prefix='almanak_test_portraits_'))

# Permet l'envoi de réponses vidéo/audio de portrait (jusqu'à 25 Mo ; Nginx autorise 125 Mo).
DATA_UPLOAD_MAX_MEMORY_SIZE = 32 * 1024 * 1024
# Diffusion Nginx interne (ex. '/_interne_micro_ouvert/' sur OVH une fois le bloc internal activé).
MICRO_OUVERT_ACCEL_PREFIX = os.environ.get('MICRO_OUVERT_ACCEL_PREFIX', '')
# Repli transitoire vers MEDIA_ROOT/qdj/ (désactivé par défaut pour éviter toute dépendance à /media/).
MICRO_OUVERT_FALLBACK_MEDIA = os.environ.get('MICRO_OUVERT_FALLBACK_MEDIA', '0') == '1'

# Copies vers les voûtes (profiles/voute_depots.py) : coupées pendant les tests.
VOUTES_ACTIVES = 'test' not in _sys.argv

# Voûte commune du village : le compte Nextcloud (sur l'atelier) qui garde les conversations
# du Mur (décision de Steve, 22/12/26). Vide = les conversations attendent dans la base.
NC_VOUTE_VILLAGE = os.environ.get('NC_VOUTE_VILLAGE', '')
# Le dossier que ce compte partage avec almanak-bot (modification) et les pionniers (lecture),
# sous le nom où almanak-bot le voit : `Mur` à sa racine, même s'il est rangé dans
# 4-Ressources/Mur chez le compte du village (un partage suit le dossier qu'on déplace).
NC_VOUTE_VILLAGE_DOSSIER = os.environ.get('NC_VOUTE_VILLAGE_DOSSIER', 'Mur')
ALMANAK_URL = os.environ.get('ALMANAK_URL', 'https://almanak.neovillage.org').rstrip('/')

# Copie des réponses vers la voûte : hors de la requête, sauf pendant les tests.
VOUTE_EN_ARRIERE_PLAN = 'test' not in _sys.argv

# Interface simplifiée Micro Ouvert / NeoVillage (isolée du site principal par défaut).
MICRO_OUVERT_UI_SIMPLIFIEE = os.environ.get('MICRO_OUVERT_UI_SIMPLIFIEE', '0') == '1'
