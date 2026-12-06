"""Validation et nettoyage réels des images téléversées (JPEG, PNG, WebP).

Module indépendant de profiles/medias.py afin d'éviter tout conflit lors du
remaillage. Chaque fichier image est décodé via Pillow (formats strictement
restreints à JPEG/PNG/WEBP), protégé contre les bombes de décompression,
réorienté selon son EXIF puis ré-encodé sans métadonnées (EXIF, GPS, XMP,
commentaires) avec un nom UUID et une extension forcée correspondant au format
réel détecté.
"""
import io
import logging
import uuid

from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError

logger = logging.getLogger(__name__)

MO = 1024 * 1024
MAX_PIXELS_DEFAUT = 25_000_000
FORMATS_AUTORISES = {
    "JPEG": ".jpg",
    "PNG": ".png",
    "WEBP": ".webp",
}


def preparer_image(fichier, max_mo=5, max_pixels=MAX_PIXELS_DEFAUT):
    """Valide et ré-encode une image téléversée.

    Retourne ``(ContentFile, "")`` si l'image est valide, ou ``(None, message)``
    sinon. Un fichier refusé n'est jamais écrit sur le disque.
    """
    if not fichier or not getattr(fichier, "size", 0):
        return None, "Image vide."
    if fichier.size > max_mo * MO:
        return None, f"Image trop lourde ({max_mo} Mo max)."

    try:
        if hasattr(fichier, "seek"):
            fichier.seek(0)
        with Image.open(fichier, formats=tuple(FORMATS_AUTORISES)) as img:
            fmt = (img.format or "").upper()
            if fmt not in FORMATS_AUTORISES:
                return None, "Format non accepté (JPEG, PNG ou WebP)."
            largeur, hauteur = img.size
            if largeur <= 0 or hauteur <= 0 or largeur * hauteur > max_pixels:
                return None, "Dimensions de l'image non acceptées."

            # Force le décodage complet des pixels (rejette fichiers tronqués/corrompus).
            img.load()
            img = ImageOps.exif_transpose(img)

            # Reconstruit une image vierge à partir des pixels bruts : supprime 100 %
            # des métadonnées (EXIF, GPS, XMP, profils, commentaires, chunks texte PNG).
            a_alpha = "A" in img.getbands() or "transparency" in img.info
            if fmt == "JPEG":
                cible = img.convert("RGB")
                propre = Image.frombytes(cible.mode, cible.size, cible.tobytes())
                sortie = io.BytesIO()
                propre.save(sortie, format="JPEG", quality=85, optimize=True)
            elif fmt == "PNG":
                cible = img.convert("RGBA" if a_alpha else "RGB")
                propre = Image.frombytes(cible.mode, cible.size, cible.tobytes())
                sortie = io.BytesIO()
                propre.save(sortie, format="PNG", optimize=True)
            else:  # WEBP
                cible = img.convert("RGBA" if a_alpha else "RGB")
                propre = Image.frombytes(cible.mode, cible.size, cible.tobytes())
                sortie = io.BytesIO()
                propre.save(sortie, format="WEBP", quality=85)
    except Image.DecompressionBombError:
        return None, "Dimensions de l'image non acceptées."
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        logger.info("Image refusée : %s", exc)
        return None, "Format non accepté (JPEG, PNG ou WebP)."

    ext = FORMATS_AUTORISES[fmt]
    return ContentFile(sortie.getvalue(), name=f"{uuid.uuid4().hex}{ext}"), ""


def remplacer_image_champ(instance, nom_champ, image_propre, update_fields=None):
    """Remplace un champ image sans perte de l'ancien fichier ni fichier orphelin.

    1. Écrit le nouveau fichier dans le stockage du champ sans supprimer l'ancien.
    2. Enregistre la référence en base.
    3. En cas d'échec (stockage ou base), conserve l'ancienne image intacte et
       supprime le nouveau fichier éventuellement créé.
    4. Supprime l'ancienne image uniquement après succès de l'enregistrement.
    """
    champ = instance._meta.get_field(nom_champ)
    storage = champ.storage
    ancien_fichier = getattr(instance, nom_champ)
    ancien_nom = ancien_fichier.name if ancien_fichier else ""

    chemin_cible = champ.generate_filename(instance, image_propre.name)
    nouveau_nom = storage.save(chemin_cible, image_propre)

    setattr(instance, nom_champ, nouveau_nom)
    try:
        if update_fields is not None:
            instance.save(update_fields=update_fields)
        else:
            instance.save()
    except Exception:
        setattr(instance, nom_champ, ancien_nom)
        if nouveau_nom and nouveau_nom != ancien_nom:
            try:
                storage.delete(nouveau_nom)
            except Exception:
                logger.exception("Nettoyage impossible du fichier orphelin %s", nouveau_nom)
        raise

    if ancien_nom and ancien_nom != nouveau_nom:
        try:
            storage.delete(ancien_nom)
        except Exception:
            logger.exception("Suppression impossible de l'ancienne image %s", ancien_nom)
