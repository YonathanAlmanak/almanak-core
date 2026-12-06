"""Les affiches du Micro ouvert : une couleur et un dessin par question.

Les questions circulent (Yonathan, 30/11/26) : trois par jour, les mêmes pour tout
le village, puis c'est fini. Aucune table : la date suffit à savoir lesquelles.
"""
import zlib

from .models import QUESTIONS_QDJ

EN_CIRCULATION = 3

# fond, encre (texte), a et b (les deux couleurs du dessin)
COULEURS = {
    "medaille":    ("#1f3d2b", "#f6efdc", "#e1a43b", "#c5522e"),
    "ici":         ("#b9472a", "#fff3dc", "#7a2a1a", "#f2b84b"),
    "matin":       ("#f2b84b", "#2a1b0b", "#c5522e", "#fff3dc"),
    "projet":      ("#2b4c7e", "#f3eedd", "#8fb8de", "#f2b84b"),
    "cherche":     ("#cfdcc2", "#1f3d2b", "#2e4a33", "#e1a43b"),
    "fierte":      ("#5b2e4f", "#fbe9d8", "#d98ba0", "#f2b84b"),
    "vision":      ("#8fc1c7", "#12333a", "#1f5560", "#f6e7b8"),
    "obstacle":    ("#2d2a3e", "#f0e9da", "#6f6a92", "#e07a4b"),
    "offre":       ("#e9a08b", "#3a1414", "#a8362b", "#ffe9c9"),
    "renaissance": ("#4f6b2a", "#fbf7e3", "#2e4a1c", "#f2c94c"),
}


_PALETTES = tuple(COULEURS.values())


def affiche(question_id):
    """Les variables CSS de l'affiche ; une question citoyenne reçoit une palette stable."""
    if question_id in COULEURS:
        fond, encre, a, b = COULEURS[question_id]
    else:
        idx = zlib.crc32(str(question_id).encode("utf-8")) % len(_PALETTES)
        fond, encre, a, b = _PALETTES[idx]
    return f"--fond:{fond};--encre:{encre};--a:{a};--b:{b}"


def en_circulation(jour, n=EN_CIRCULATION):
    """Les n questions du jour `jour`, dans l'ordre ; le tour recommence sans trou."""
    total = len(QUESTIONS_QDJ)
    debut = jour.toordinal() * n
    return [QUESTIONS_QDJ[(debut + i) % total] for i in range(min(n, total))]
