"""Questions « en vogue » du Micro Ouvert : l'élan récent, pas le total accumulé.

Chaque voix pèse 1, puis perd la moitié de son poids chaque semaine (demi-vie de 7 jours).
Les résonances ajoutent un bonus plafonné, pour qu'une seule capsule virale n'emporte pas tout.
Une personne ne répond qu'une fois par question : le score compte donc des voix différentes.
"""

from __future__ import annotations

from datetime import datetime

from django.utils import timezone

DEMI_VIE_JOURS = 7
BONUS_RESONANCE = 0.25
MAX_RESONANCES_COMPTEES = 8


def poids_voix(cree_le: datetime, nb_resonances: int = 0, maintenant: datetime | None = None) -> float:
    maintenant = maintenant or timezone.now()
    age_jours = max(0.0, (maintenant - cree_le).total_seconds() / 86400)
    bonus = 1 + BONUS_RESONANCE * min(max(nb_resonances, 0), MAX_RESONANCES_COMPTEES)
    return (0.5 ** (age_jours / DEMI_VIE_JOURS)) * bonus


def scores_par_question(voix, maintenant: datetime | None = None) -> dict:
    """voix : itérable de (question_id, cree_le, nb_resonances). Rend {question_id: score}."""
    scores = {}
    for qid, cree_le, nb_res in voix:
        if not qid or cree_le is None:
            continue
        scores[qid] = scores.get(qid, 0.0) + poids_voix(cree_le, nb_res or 0, maintenant)
    return scores


def en_vogue(scores: dict, exclure=(), seuil: float = 0.5, n: int = 5) -> list:
    """Les questions qui bougent le plus, au-dessus d'un seuil (environ une voix de la semaine)."""
    return [qid for qid, s in sorted(scores.items(), key=lambda x: -x[1])
            if s >= seuil and qid not in set(exclure)][:n]
