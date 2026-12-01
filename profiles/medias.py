"""Médias du Micro ouvert : formats et tailles acceptés, vignettes, copie vers la voûte."""
import io
import logging
import os
import threading
import uuid

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import close_old_connections
from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

MO = 1024 * 1024
# Si une limite change, revoir aussi infrastructure/nginx/almanak-media.conf (la somme des trois).
VIDEO_MAX_MO = 100
AUDIO_MAX_MO = 20
VIGNETTE_MAX_MO = 2
VIGNETTE_MAX_PIXELS = 4_000_000
VIGNETTE_COTE = 720

# L'extension décide de ce que nginx sert : rien d'autre que ces formats n'entre dans /media/.
EXT_VIDEO = {'.mp4', '.m4v', '.webm', '.mov'}
EXT_AUDIO = {'.mp3', '.m4a', '.mp4', '.webm', '.ogg', '.wav'}


def _extension(fichier):
    return os.path.splitext(fichier.name)[1].lower()


def erreur_video(fichier):
    """Message à montrer si la vidéo est refusée, sinon chaîne vide."""
    if _extension(fichier) not in EXT_VIDEO:
        return 'Format de vidéo non accepté (MP4, WebM ou MOV).'
    if not fichier.size:
        return 'Ta vidéo est vide. Choisis-la de nouveau.'
    if fichier.size > VIDEO_MAX_MO * MO:
        return f'Vidéo trop lourde ({VIDEO_MAX_MO} Mo max). Essaie une vidéo plus courte.'
    return ''


def erreur_audio(fichier):
    if _extension(fichier) not in EXT_AUDIO:
        return 'Format non accepté (MP3, M4A, WebM, OGG, WAV).'
    if not fichier.size:
        return 'Ton vocal est vide. Enregistre-le de nouveau.'
    if fichier.size > AUDIO_MAX_MO * MO:
        return f'Fichier trop lourd ({AUDIO_MAX_MO} Mo max).'
    return ''


def nom_discret(fichier):
    """/media/ est public : l'adresse d'un vocal privé ne doit pas se deviner."""
    fichier.name = uuid.uuid4().hex + _extension(fichier)
    return fichier


def vignette_propre(fichier):
    """Vignette JPEG réécrite et réduite, ou None. Une vignette douteuse ne bloque jamais la réponse."""
    if not fichier or fichier.size > VIGNETTE_MAX_MO * MO:
        return None
    try:
        with Image.open(fichier, formats=('JPEG', 'PNG', 'WEBP')) as img:
            if img.width * img.height > VIGNETTE_MAX_PIXELS:
                return None
            img = ImageOps.exif_transpose(img).convert('RGB')
            img.thumbnail((VIGNETTE_COTE, VIGNETTE_COTE))
            sortie = io.BytesIO()
            img.save(sortie, 'JPEG', quality=78, optimize=True)
    except Exception as exc:
        logger.info('vignette ignorée : %s', exc)
        return None
    return ContentFile(sortie.getvalue(), name=uuid.uuid4().hex + '.jpg')


def en_arriere_plan(fonction, *args):
    """La copie vers la voûte peut être longue (vidéo) : elle ne retient pas la requête."""
    if not getattr(settings, 'VOUTE_EN_ARRIERE_PLAN', True):
        fonction(*args)
        return

    def travail():
        close_old_connections()
        try:
            fonction(*args)
        except Exception:
            logger.exception('copie vers la voûte échouée')
        finally:
            close_old_connections()

    threading.Thread(target=travail, daemon=True).start()
