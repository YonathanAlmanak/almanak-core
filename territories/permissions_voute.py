"""
Table de permissions des robots — avis du Grand Conseil, 29 décembre 2026.

Chaque robot a un périmètre strict. Les dossiers privés (1-Inbox, 2-Projets,
3-Rôles) sont interdits à tout robot. Les dossiers partageables (4-Ressources,
5-Archives) requièrent un consentement individuel dossier par dossier, geste
par geste, pour les robots bibliothécaire et Alma.

Le robot village n'accède qu'aux dossiers communautaires partagés (Mur/, Réseau/).
"""
import logging

logger = logging.getLogger(__name__)

# ── Robots ────────────────────────────────────────────────────────────────────

ROBOT_VILLAGE = "village"
ROBOT_BIBLIOTHECAIRE = "bibliothecaire"
ROBOT_ALMA = "alma"

# ── Actions ───────────────────────────────────────────────────────────────────

ACTION_LIRE = "lire"
ACTION_ECRIRE = "ecrire"
ACTION_ANALYSER = "analyser"
ACTION_RESUMER = "resumer"
ACTION_PARTAGER = "partager"
ACTION_PUBLIER = "publier"

# ── Dossiers ──────────────────────────────────────────────────────────────────

DOSSIERS_PRIVES = frozenset({"1-Inbox", "2-Projets", "3-Rôles"})
DOSSIERS_PARTAGEABLES = frozenset({"4-Ressources", "5-Archives"})
DOSSIERS_COMMUNAUTAIRES = frozenset({"Mur"})

# ── Périmètres par robot ──────────────────────────────────────────────────────

PERIMETRE = {
    ROBOT_VILLAGE: {
        "dossiers": DOSSIERS_COMMUNAUTAIRES,
        "actions": frozenset({ACTION_LIRE, ACTION_ECRIRE}),
        "consent_individuel": False,
    },
    ROBOT_BIBLIOTHECAIRE: {
        "dossiers": DOSSIERS_PARTAGEABLES,
        "actions": frozenset({ACTION_LIRE}),
        "consent_individuel": True,
    },
    ROBOT_ALMA: {
        "dossiers": DOSSIERS_PARTAGEABLES,
        "actions": frozenset({ACTION_LIRE, ACTION_ANALYSER, ACTION_RESUMER}),
        "consent_individuel": True,
    },
}


def _dossier_racine(chemin: str) -> str:
    """Le premier segment d'un chemin relatif (ex. 'Mur/2026-12-30 …' → 'Mur')."""
    return chemin.split("/")[0] if chemin else ""


def verifier_acces(robot: str, chemin: str, action: str = ACTION_ECRIRE) -> bool:
    """True si le robot a le droit structurel d'agir sur ce chemin.

    Pour les robots qui requièrent un consentement individuel (bibliothécaire,
    Alma), cette fonction vérifie seulement le périmètre structurel — le
    consentement de la personne se vérifie en plus, en base.
    """
    perimetre = PERIMETRE.get(robot)
    if perimetre is None:
        return False
    racine = _dossier_racine(chemin)
    if racine not in perimetre["dossiers"]:
        return False
    return action in perimetre["actions"]


class GardeVoute:
    """Mixin pour les adaptateurs de voûte qui applique le garde-fou structurel."""

    _robot: str = ""
    _dossiers_permis: frozenset = frozenset()

    def _verifier_chemin(self, chemin_relatif: str):
        racine = _dossier_racine(chemin_relatif)
        if racine not in self._dossiers_permis:
            logger.error(
                "Robot %s : accès bloqué à « %s » (permis : %s)",
                self._robot, racine, ", ".join(sorted(self._dossiers_permis)),
            )
            raise PermissionError(
                f"Robot {self._robot} : accès interdit à « {racine}/ »"
            )
