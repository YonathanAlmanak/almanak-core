"""Template tags du Mur (Mur des pionniers + Mur personnel sur /p/<username>/)."""

from django import template

from territories import mur_voute
from territories.models import PublicationMur
from territories.mur_views import _nom_affiche, _texte_resonances, est_pionnier_parraine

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


@register.simple_tag
def est_pionnier_membre(user):
    """True si `user` est un pionnier parrainé (accès Mur interne & voûte partagée)."""
    return est_pionnier_parraine(user)


@register.simple_tag
def publications_mur_personnel(pionnier, viewer=None, limite=20):
    """Retourne les publications du mur personnel sur /p/<username>/ avec résonances & commentaires.

    - Propriétaire (`viewer == pionnier`) : voit ses publications publiques ET privées.
    - Visiteurs / autres membres : voient uniquement `visible_page_publique=True`.
    """
    if not pionnier or not getattr(pionnier, "pk", None):
        return []

    est_auth = bool(viewer and getattr(viewer, "is_authenticated", False))
    est_moi = est_auth and viewer.pk == pionnier.pk
    viewer_id = viewer.pk if est_auth else 0

    qs = (
        PublicationMur.objects.filter(auteur=pionnier)
        .select_related("auteur", "auteur__profile", "reponse_qdj")
        .prefetch_related("commentaires__auteur__profile", "resonances__auteur__profile")
        .order_by("-cree_le")
    )
    if not est_moi:
        qs = qs.filter(visible_page_publique=True)

    auteur_nom = _nom_affiche(pionnier)
    auteur_prof = getattr(pionnier, "profile", None)
    auteur_photo = auteur_prof.photo.url if (auteur_prof and auteur_prof.photo) else ""
    auteur_initiale = (auteur_nom or "?")[0].upper()

    entrees = []
    for p in qs[: int(limite)]:
        moi_res, txt_res = _texte_resonances(list(p.resonances.all()), viewer_id)
        entrees.append({
            "pub": p,
            "auteur_nom": auteur_nom,
            "auteur_photo": auteur_photo,
            "auteur_initiale": auteur_initiale,
            "moi_resonne": moi_res,
            "texte_resonance": txt_res,
            "commentaires": [
                {
                    "id": c.pk,
                    "auteur_nom": _nom_affiche(c.auteur),
                    "auteur_username": c.auteur.username,
                    "texte": c.texte if not c.retire else "",
                    "retire": c.retire,
                    "mention_retire": mur_voute.mention_commentaire_retire(_nom_affiche(c.auteur), c.retire_le or c.cree_le),
                    "cree_le": c.cree_le,
                    "peut_supprimer": not c.retire and est_auth and c.auteur_id == viewer_id,
                }
                for c in p.commentaires.all()
            ],
        })
    return entrees
