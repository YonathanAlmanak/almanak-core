"""Template tags du Mur des pionniers (affichage public sur /p/<username>/ sans toucher profiles/views.py)."""

from django import template

from territories.models import PublicationMur

register = template.Library()


@register.simple_tag
def publications_publiques_de(user, limite=12):
    """Retourne les publications du Mur rendues visibles sur la page publique de ce pionnier."""
    if not user or not getattr(user, "pk", None):
        return []
    return list(
        PublicationMur.objects.filter(auteur=user, visible_page_publique=True)
        .select_related("reponse_qdj")
        .order_by("-cree_le")[: int(limite)]
    )
