"""Médias du Micro ouvert : validation réelle, purge des métadonnées, vignettes et copie voûte.

Pipeline de durcissement (Vague 3.3 / MED-04 & MED-05) :
1. Vérification rapide (extension, taille > 0 et <= limite, octets magiques du conteneur).
2. Écriture en flux (par blocs, sans chargement intégral en RAM) dans un répertoire
   temporaire dédié, toujours nettoyé dans un bloc ``finally``.
3. Contrôle d'intégrité structurelle du conteneur (tailles de boîtes ISO BMFF MP4/MOV/M4A,
   taille RIFF WAV, en-tête ID3v2 / Xing-Info MP3) pour rejeter les fichiers tronqués.
4. Sonde ``ffprobe`` (``shell=False``, timeout borné) : format réellement compatible, présence
   d'un flux vidéo (hors pochette/image fixe) ou audio valide, dimensions et durée bornées.
5. Remux sans ré-encodage ``ffmpeg -c copy`` avec suppression des métadonnées globales,
   de flux et chapitres (GPS, appareil, commentaires, titres personnels) et exclusion des
   flux de données (``-dn -sn``), ``-movflags +faststart`` pour MP4/MOV/M4A, tout en
   préservant la qualité et l'orientation (Display Matrix) des vidéos mobiles.
6. Vérification ``ffprobe`` du fichier produit (y compris durée réelle des WebM issus de
   ``MediaRecorder``). En cas d'absence de ``ffmpeg``/``ffprobe``, échec fermé : aucun
   fichier n'est jamais déclaré validé sans contrôle réel.
"""
import io
import json
import logging
import math
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile, File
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

# Limites explicites de ressources pour la validation vidéo/audio (MED-04 / MED-05)
VIDEO_MAX_DUREE_S = 600      # 10 min max (UI : « Une minute, c'est déjà beaucoup »)
AUDIO_MAX_DUREE_S = 900      # 15 min max (UI : « Cinq minutes au plus »)
VIDEO_MAX_LARGEUR = 4096
VIDEO_MAX_HAUTEUR = 4096
VIDEO_MAX_PIXELS = 16_000_000  # 4K max
FFPROBE_TIMEOUT_S = 15
FFMPEG_TIMEOUT_S = 60
_TAILLE_BLOC_COPIE = 64 * 1024
_MAX_BOITES_ISOBMFF = 4096

# Extensions acceptées (couplées à une validation binaire + ffprobe réelle).
EXT_VIDEO = {'.mp4', '.m4v', '.webm', '.mov'}
EXT_AUDIO = {'.mp3', '.m4a', '.mp4', '.webm', '.ogg', '.wav'}

_ISOBMFF_EXTS = {'.mp4', '.m4v', '.mov', '.m4a'}
_FORMATS_FFPROBE_PAR_EXT = {
    '.mp4': {'mp4', 'mov', 'm4a', '3gp', '3g2', 'mj2'},
    '.m4v': {'mp4', 'mov', 'm4a', '3gp', '3g2', 'mj2'},
    '.mov': {'mov', 'mp4', 'm4a', '3gp', '3g2', 'mj2'},
    '.m4a': {'m4a', 'mp4', 'mov', '3gp', '3g2', 'mj2'},
    '.webm': {'webm', 'matroska'},
    '.mp3': {'mp3'},
    '.ogg': {'ogg'},
    '.wav': {'wav'},
}
_CODECS_IMAGES_FIXES = {'mjpeg', 'png', 'bmp', 'gif', 'webp', 'tiff', 'ppm', 'pgm', 'pbm'}


class FichierMediaPrepare(File):
    """Fichier média nettoyé sur disque temporaire, diffusé en flux sans pic RAM.

    Appeler ``nettoyer()`` (ou utiliser ``with``) dans un bloc ``finally`` pour fermer
    le descripteur de fichier et supprimer immédiatement le dossier temporaire associé.
    """

    def __init__(self, chemin_fichier, nom_public, dossier_tmp):
        self._chemin_fichier = Path(chemin_fichier)
        self._dossier_tmp = Path(dossier_tmp)
        self._nettoye = False
        f = self._chemin_fichier.open('rb')
        super().__init__(f, name=nom_public)

    def nettoyer(self):
        if self._nettoye:
            return
        self._nettoye = True
        try:
            self.close()
        except Exception:
            pass
        shutil.rmtree(self._dossier_tmp, ignore_errors=True)

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.nettoyer()
        return False

    def __del__(self):
        self.nettoyer()


def _extension(fichier):
    return os.path.splitext(getattr(fichier, 'name', '') or '')[1].lower()


def outils_ffmpeg():
    """Retourne ``(chemin_ffprobe, chemin_ffmpeg)`` réellement disponibles, ou ``None``."""
    ffprobe = (getattr(settings, 'MICRO_OUVERT_FFPROBE_PATH', '') or '').strip() or shutil.which('ffprobe')
    ffmpeg = (getattr(settings, 'MICRO_OUVERT_FFMPEG_PATH', '') or '').strip() or shutil.which('ffmpeg')
    return ffprobe, ffmpeg


def _lire_entete(fichier, n=32):
    pos = None
    try:
        if hasattr(fichier, 'tell'):
            pos = fichier.tell()
        if hasattr(fichier, 'seek'):
            fichier.seek(0)
        return fichier.read(n) or b''
    finally:
        if pos is not None and hasattr(fichier, 'seek'):
            try:
                fichier.seek(pos)
            except Exception:
                pass


def _verifier_entete_magique(entete, ext):
    """Vérification rapide des octets magiques avant tout appel à un sous-processus."""
    if len(entete) < 4:
        return False
    if ext in _ISOBMFF_EXTS:
        if len(entete) < 8:
            return False
        fourcc = entete[4:8]
        return fourcc in (b'ftyp', b'styp', b'moov', b'moof', b'mdat', b'wide', b'free', b'skip', b'pnot')
    if ext == '.webm':
        return entete.startswith(b'\x1a\x45\xdf\xa3')
    if ext == '.ogg':
        return entete.startswith(b'OggS')
    if ext == '.wav':
        return len(entete) >= 12 and entete[:4] == b'RIFF' and entete[8:12] == b'WAVE'
    if ext == '.mp3':
        if entete.startswith(b'ID3'):
            return len(entete) >= 10
        # Trame audio MPEG : 11 bits de synchro à 1, version != 01, layer != 00
        b0, b1 = entete[0], entete[1]
        if b0 == 0xFF and (b1 & 0xE0) == 0xE0:
            version = (b1 >> 3) & 0x03
            layer = (b1 >> 1) & 0x03
            return version != 0x01 and layer != 0x00
        return False
    return False


def _verifier_boites_isobmff(chemin):
    """Vérifie que toutes les boîtes ISO BMFF de niveau racine tiennent dans le fichier."""
    taille_fichier = chemin.stat().st_size
    if taille_fichier < 16:
        return False
    offset = 0
    vu_ftyp_ou_moov = False
    with chemin.open('rb') as f:
        for _ in range(_MAX_BOITES_ISOBMFF):
            if offset == taille_fichier:
                return vu_ftyp_ou_moov
            if taille_fichier - offset < 8:
                return False
            f.seek(offset)
            entete = f.read(8)
            if len(entete) < 8:
                return False
            taille32, fourcc = struct.unpack('>I4s', entete)
            if fourcc in (b'ftyp', b'styp', b'moov', b'moof'):
                vu_ftyp_ou_moov = True
            if taille32 == 0:
                # Boîte jusqu'à la fin du fichier
                offset = taille_fichier
                return vu_ftyp_ou_moov
            if taille32 == 1:
                if taille_fichier - offset < 16:
                    return False
                taille64 = struct.unpack('>Q', f.read(8))[0]
                if taille64 < 16 or offset + taille64 > taille_fichier:
                    return False
                offset += taille64
            else:
                if taille32 < 8 or offset + taille32 > taille_fichier:
                    return False
                offset += taille32
    return False


def _verifier_integrite_wav(chemin):
    taille_fichier = chemin.stat().st_size
    if taille_fichier < 44:
        return False
    with chemin.open('rb') as f:
        entete = f.read(12)
    if len(entete) < 12 or entete[:4] != b'RIFF' or entete[8:12] != b'WAVE':
        return False
    riff_size = struct.unpack('<I', entete[4:8])[0]
    if riff_size < 36:
        return False
    return (riff_size + 8) <= taille_fichier


def _verifier_integrite_mp3(chemin):
    taille_fichier = chemin.stat().st_size
    if taille_fichier < 32:
        return False
    offset = 0
    with chemin.open('rb') as f:
        entete = f.read(10)
        if entete.startswith(b'ID3'):
            if len(entete) < 10:
                return False
            # Taille syncsafe 28 bits (7 bits utiles par octet)
            if any(b & 0x80 for b in entete[6:10]):
                return False
            id3_size = (
                ((entete[6] & 0x7F) << 21)
                | ((entete[7] & 0x7F) << 14)
                | ((entete[8] & 0x7F) << 7)
                | (entete[9] & 0x7F)
            )
            offset = 10 + id3_size
            if offset >= taille_fichier:
                return False
        f.seek(offset)
        echantillon = f.read(4096)

    for marqueur in (b'Xing', b'Info'):
        idx = echantillon.find(marqueur)
        if idx != -1 and idx + 12 <= len(echantillon):
            flags = struct.unpack('>I', echantillon[idx + 4:idx + 8])[0]
            pos = idx + 8
            if flags & 0x01:  # frames
                pos += 4
            if flags & 0x02 and pos + 4 <= len(echantillon):  # bytes
                octets_declares = struct.unpack('>I', echantillon[pos:pos + 4])[0]
                octets_reels = taille_fichier - offset
                # Un écart supérieur à 5 % signale une troncature franche du flux MP3.
                if octets_declares > 0 and octets_reels < int(octets_declares * 0.95):
                    return False
            break
    return True


def _verifier_integrite_conteneur(chemin, ext):
    if ext in _ISOBMFF_EXTS:
        return _verifier_boites_isobmff(chemin)
    if ext == '.wav':
        return _verifier_integrite_wav(chemin)
    if ext == '.mp3':
        return _verifier_integrite_mp3(chemin)
    return True


def _ecrire_upload_vers_fichier(fichier, destination, max_octets):
    """Copie un UploadedFile vers un fichier temporaire par blocs en plafonnant la taille."""
    total = 0
    if hasattr(fichier, 'seek'):
        try:
            fichier.seek(0)
        except Exception:
            pass
    with destination.open('wb') as dst:
        if hasattr(fichier, 'chunks'):
            it = fichier.chunks(_TAILLE_BLOC_COPIE)
        else:
            def _lire_blocs():
                while True:
                    bloc = fichier.read(_TAILLE_BLOC_COPIE)
                    if not bloc:
                        break
                    yield bloc
            it = _lire_blocs()
        for bloc in it:
            total += len(bloc)
            if total > max_octets:
                return None
            dst.write(bloc)
    return total


def _duree_sondage(donnees):
    brut = (donnees.get('format') or {}).get('duration')
    if brut is None:
        for flux in donnees.get('streams') or []:
            if flux.get('duration') is not None:
                brut = flux['duration']
                break
    if brut is None or brut == 'N/A':
        return None
    try:
        val = float(brut)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return val


def _sonder_media(ffprobe, chemin):
    """Exécute ffprobe (shell=False, timeout borné) et retourne le JSON décodé ou None."""
    try:
        proc = subprocess.run(
            [
                ffprobe,
                '-v', 'error',
                '-print_format', 'json',
                '-show_format',
                '-show_streams',
                str(chemin),
            ],
            capture_output=True,
            text=True,
            timeout=FFPROBE_TIMEOUT_S,
            shell=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.warning('ffprobe impossible sur %s : %s', chemin.name, exc)
        return None

    if proc.returncode != 0 or (proc.stderr and proc.stderr.strip()):
        logger.info('ffprobe a refusé %s (rc=%s) : %s', chemin.name, proc.returncode, (proc.stderr or '').strip()[:200])
        return None

    try:
        donnees = json.loads(proc.stdout or '')
    except ValueError:
        return None

    if not isinstance(donnees, dict) or not isinstance(donnees.get('format'), dict):
        return None
    return donnees


def _format_compatible(donnees, ext):
    noms = {
        n.strip().lower()
        for n in ((donnees.get('format') or {}).get('format_name') or '').split(',')
        if n.strip()
    }
    attendus = _FORMATS_FFPROBE_PAR_EXT.get(ext, set())
    return bool(noms & attendus)


def _flux_video_valide(donnees):
    """Retourne le premier flux vidéo réel (hors pochette/image fixe) avec dimensions bornées."""
    for flux in donnees.get('streams') or []:
        if flux.get('codec_type') != 'video':
            continue
        disposition = flux.get('disposition') or {}
        if disposition.get('attached_pic'):
            continue
        codec = (flux.get('codec_name') or '').lower()
        if not codec or codec in _CODECS_IMAGES_FIXES:
            continue
        try:
            largeur = int(flux.get('width') or 0)
            hauteur = int(flux.get('height') or 0)
        except (TypeError, ValueError):
            continue
        if (
            largeur <= 0
            or hauteur <= 0
            or largeur > VIDEO_MAX_LARGEUR
            or hauteur > VIDEO_MAX_HAUTEUR
            or largeur * hauteur > VIDEO_MAX_PIXELS
        ):
            return None
        return flux
    return None


def _flux_audio_valide(donnees):
    """Retourne le premier flux audio réel doté d'un codec reconnu."""
    for flux in donnees.get('streams') or []:
        if flux.get('codec_type') != 'audio':
            continue
        codec = (flux.get('codec_name') or '').lower()
        if not codec:
            continue
        return flux
    return None


def _remuxer_sans_metadonnees(ffmpeg, entree, sortie, kind, ext, index_flux, *, transcoder_h264=False):
    """Remuxe sans ré-encodage (ou transcode HEVC -> H.264 universel) en purgeant GPS et métadonnées."""
    cmd = [
        ffmpeg,
        '-y',
        '-v', 'error',
        '-xerror',
        '-i', str(entree),
    ]
    if kind == 'video':
        cmd += ['-map', f'0:{index_flux}', '-map', '0:a:0?', '-dn', '-sn']
    else:
        cmd += ['-map', f'0:{index_flux}', '-vn', '-dn', '-sn']

    cmd += [
        '-map_metadata', '-1',
        '-map_metadata:s', '-1',
        '-map_chapters', '-1',
        '-fflags', '+bitexact',
    ]
    if kind == 'video' and transcoder_h264:
        cmd += [
            '-vf', "scale='min(1280,iw)':-2",
            '-c:v', 'libx264',
            '-preset', 'veryfast',
            '-crf', '23',
            '-pix_fmt', 'yuv420p',
            '-c:a', 'aac',
            '-b:a', '128k',
        ]
    else:
        cmd += ['-c', 'copy']
    if ext in _ISOBMFF_EXTS:
        cmd += ['-movflags', '+faststart']
    cmd.append(str(sortie))

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=FFMPEG_TIMEOUT_S,
            shell=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.warning('ffmpeg remux échoué (%s) : %s', kind, exc)
        return False

    if proc.returncode != 0 or (proc.stderr and proc.stderr.strip()):
        logger.info(
            'ffmpeg a refusé le média %s (rc=%s) : %s',
            kind,
            proc.returncode,
            (proc.stderr or '').strip()[:200],
        )
        return False

    return sortie.is_file() and sortie.stat().st_size > 0


def erreur_video(fichier):
    """Vérification rapide (extension, taille et signature binaire) d'une vidéo."""
    ext = _extension(fichier)
    if ext not in EXT_VIDEO:
        return 'Format de vidéo non accepté (MP4, WebM ou MOV).'
    if not getattr(fichier, 'size', 0):
        return 'Ta vidéo est vide. Choisis-la de nouveau.'
    if fichier.size > VIDEO_MAX_MO * MO:
        return f'Vidéo trop lourde ({VIDEO_MAX_MO} Mo max). Essaie une vidéo plus courte.'
    if not _verifier_entete_magique(_lire_entete(fichier), ext):
        return 'Format de vidéo non accepté (fichier invalide ou corrompu).'
    return ''


def erreur_audio(fichier):
    """Vérification rapide (extension, taille et signature binaire) d'un audio."""
    ext = _extension(fichier)
    if ext not in EXT_AUDIO:
        return 'Format non accepté (MP3, M4A, WebM, OGG, WAV).'
    if not getattr(fichier, 'size', 0):
        return 'Ton vocal est vide. Enregistre-le de nouveau.'
    if fichier.size > AUDIO_MAX_MO * MO:
        return f'Fichier trop lourd ({AUDIO_MAX_MO} Mo max).'
    if not _verifier_entete_magique(_lire_entete(fichier), ext):
        return 'Format non accepté (fichier audio invalide ou corrompu).'
    return ''


def _preparer_media(fichier, kind):
    """Valide réellement et purge les métadonnées d'une vidéo ou d'un audio.

    Retourne ``(FichierMediaPrepare, "")`` en cas de succès, ou ``(None, message)`` sinon.
    En cas d'erreur, aucun fichier temporaire n'est laissé sur disque et aucun média
    existant n'est touché.
    """
    est_video = kind == 'video'
    err = erreur_video(fichier) if est_video else erreur_audio(fichier)
    if err:
        return None, err

    ext = _extension(fichier)
    max_mo = VIDEO_MAX_MO if est_video else AUDIO_MAX_MO
    max_duree = VIDEO_MAX_DUREE_S if est_video else AUDIO_MAX_DUREE_S
    msg_invalide = (
        'Format de vidéo non accepté (fichier invalide, tronqué ou corrompu).'
        if est_video
        else 'Format non accepté (fichier audio invalide, tronqué ou corrompu).'
    )

    ffprobe, ffmpeg = outils_ffmpeg()
    if not ffprobe or not ffmpeg:
        logger.error(
            'Validation %s impossible : ffprobe/ffmpeg introuvable sur le serveur.', kind
        )
        return None, 'Traitement média indisponible sur le serveur. Réessaie plus tard.'

    dossier_tmp = Path(tempfile.mkdtemp(prefix=f'almanak_{kind}_'))
    conserver_tmp = False
    try:
        entree = dossier_tmp / f'entree{ext}'
        sortie = dossier_tmp / f'propre{ext}'

        taille = _ecrire_upload_vers_fichier(fichier, entree, max_mo * MO)
        if not taille:
            return None, (
                f'Vidéo trop lourde ({VIDEO_MAX_MO} Mo max). Essaie une vidéo plus courte.'
                if est_video
                else f'Fichier trop lourd ({AUDIO_MAX_MO} Mo max).'
            )

        if not _verifier_integrite_conteneur(entree, ext):
            return None, msg_invalide

        sonde_in = _sonder_media(ffprobe, entree)
        if sonde_in is None or not _format_compatible(sonde_in, ext):
            return None, msg_invalide

        flux = _flux_video_valide(sonde_in) if est_video else _flux_audio_valide(sonde_in)
        if flux is None:
            return None, msg_invalide

        duree_in = _duree_sondage(sonde_in)
        if duree_in is not None:
            if duree_in <= 0:
                return None, msg_invalide
            if duree_in > max_duree:
                return None, (
                    f'Vidéo trop longue ({VIDEO_MAX_DUREE_S // 60} min max).'
                    if est_video
                    else f'Vocal trop long ({AUDIO_MAX_DUREE_S // 60} min max).'
                )

        codec_entree = (flux.get('codec_name') or '').lower() if est_video else ''
        transcoder_h264 = est_video and codec_entree in {'hevc', 'h265'}
        ext_sortie = '.mp4' if transcoder_h264 else ext
        sortie = dossier_tmp / f'propre{ext_sortie}'

        index_flux = flux.get('index', 0)
        if not _remuxer_sans_metadonnees(
            ffmpeg, entree, sortie, kind, ext_sortie, index_flux, transcoder_h264=transcoder_h264
        ):
            return None, msg_invalide

        if sortie.stat().st_size > max_mo * MO:
            return None, (
                f'Vidéo trop lourde ({VIDEO_MAX_MO} Mo max). Essaie une vidéo plus courte.'
                if est_video
                else f'Fichier trop lourd ({AUDIO_MAX_MO} Mo max).'
            )

        # Contrôle final sur le média nettoyé (valide aussi la durée réelle des WebM MediaRecorder).
        sonde_out = _sonder_media(ffprobe, sortie)
        if sonde_out is None or not _format_compatible(sonde_out, ext_sortie):
            return None, msg_invalide
        flux_out = _flux_video_valide(sonde_out) if est_video else _flux_audio_valide(sonde_out)
        if flux_out is None:
            return None, msg_invalide

        duree_out = _duree_sondage(sonde_out)
        if duree_out is None or duree_out <= 0:
            return None, msg_invalide
        if duree_out > max_duree:
            return None, (
                f'Vidéo trop longue ({VIDEO_MAX_DUREE_S // 60} min max).'
                if est_video
                else f'Vocal trop long ({AUDIO_MAX_DUREE_S // 60} min max).'
            )

        # Supprimer le fichier d'entrée dès que le fichier propre est vérifié.
        entree.unlink(missing_ok=True)
        nom_public = uuid.uuid4().hex + ext_sortie
        resultat = FichierMediaPrepare(sortie, nom_public, dossier_tmp)
        conserver_tmp = True
        return resultat, ''
    finally:
        if not conserver_tmp:
            shutil.rmtree(dossier_tmp, ignore_errors=True)


def preparer_video(fichier):
    """Valide réellement une vidéo téléversée et purge ses métadonnées GPS/personnelles."""
    return _preparer_media(fichier, 'video')


def preparer_audio(fichier):
    """Valide réellement un audio téléversé et purge ses métadonnées personnelles."""
    return _preparer_media(fichier, 'audio')


def nom_discret(fichier):
    """Renomme un média avec un identifiant aléatoire UUID en conservant son extension."""
    fichier.name = uuid.uuid4().hex + _extension(fichier)
    return fichier


def vignette_propre(fichier):
    """Vignette JPEG décodée, réduite et ré-encodée sans aucune métadonnée EXIF/GPS, ou None."""
    if not fichier or getattr(fichier, 'size', 0) <= 0 or fichier.size > VIGNETTE_MAX_MO * MO:
        return None
    try:
        if hasattr(fichier, 'seek'):
            fichier.seek(0)
        with Image.open(fichier, formats=('JPEG', 'PNG', 'WEBP')) as img:
            if img.width <= 0 or img.height <= 0 or img.width * img.height > VIGNETTE_MAX_PIXELS:
                return None
            img.load()
            img = ImageOps.exif_transpose(img).convert('RGB')
            img.thumbnail((VIGNETTE_COTE, VIGNETTE_COTE))
            propre = Image.frombytes(img.mode, img.size, img.tobytes())
            sortie = io.BytesIO()
            propre.save(sortie, 'JPEG', quality=78, optimize=True)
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
