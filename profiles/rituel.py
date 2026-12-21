"""Logique métier du Rituel quotidien (Briefing du matin & Debrief du soir — Phase 1 Clarté).

Principes directeurs :
- Grammaire propre : enregistre uniquement les faits, engagements, statuts et réflexions
  confirmés par la personne (`source: "personne"`). Les futures observations d'Alma
  (Phase 3) resteront strictement séparées.
- Focus (The One Thing) : 1 priorité principale + 1 résultat concret attendu +
  au maximum 3 engagements secondaires indispensables.
- Anti-dispersion (GTD) : la capture rapide d'idées en zone parking ne modifie jamais
  la priorité ni les engagements du jour.
- Non culpabilisant : statuts factuels neutres, continuité douce d'une journée à l'autre.
- Zéro duplication de la voûte : aucune écriture ni copie de la mémoire voûte en Phase 1.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import date, datetime, timedelta
from typing import Any

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from .models import RituelJour, UserProfile

logger = logging.getLogger(__name__)

MAX_ENGAGEMENTS_SECONDAIRES = 3
MAX_EN_ATTENTE = 8
MAX_IDEES_JOUR = 30
MAX_BODY_OCTETS = 32768
FENETRE_SUITE_VEILLE_JOURS = 14
HEURE_BASCULE_SOIR = 16

_RE_DATE_ISO = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:$|T\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?$)")
_RE_LIGNE_YAML = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(.*)$")

STATUTS_VALIDES = frozenset(code for code, _ in RituelJour.STATUTS_ENGAGEMENT)
STATUTS_LABELS = dict(RituelJour.STATUTS_ENGAGEMENT)
TYPES_OBSERVATION_VALIDES = frozenset(code for code, _ in RituelJour.TYPES_OBSERVATION)
TYPES_OBSERVATION_LABELS = dict(RituelJour.TYPES_OBSERVATION)


class ValidationRituelError(ValueError):
    """Erreur de validation métier lisible directement par l'utilisateur."""


def _nettoyer_texte(valeur: Any, max_len: int) -> str:
    if valeur is None:
        return ""
    if not isinstance(valeur, str):
        raise ValidationRituelError("Format de texte invalide.")
    return valeur.strip()[:max_len]


def _nouvel_id() -> str:
    return uuid.uuid4().hex[:8]


def _nettoyer_id(valeur: Any) -> str:
    if isinstance(valeur, str):
        propre = "".join(c for c in valeur.strip() if c.isalnum() or c in ("-", "_"))[:24]
        if propre:
            return propre
    return _nouvel_id()


def jour_local(maintenant: datetime | None = None) -> date:
    """Date du jour dans le fuseau horaire configuré (America/Toronto)."""
    ref = maintenant or timezone.now()
    if timezone.is_naive(ref):
        return ref.date()
    return timezone.localtime(ref).date()


def moment_suggere(maintenant: datetime | None = None) -> str:
    """Retourne 'matin' avant 16 h (heure locale) et 'soir' à partir de 16 h."""
    ref = maintenant or timezone.now()
    heure = ref.hour if timezone.is_naive(ref) else timezone.localtime(ref).hour
    return "soir" if heure >= HEURE_BASCULE_SOIR else "matin"


def valider_statut(statut: Any) -> str:
    code = (statut or RituelJour.STATUT_A_FAIRE) if isinstance(statut, str) or statut is None else ""
    code = code.strip() if isinstance(code, str) else ""
    if not code:
        return RituelJour.STATUT_A_FAIRE
    if code not in STATUTS_VALIDES:
        raise ValidationRituelError(f"Statut non reconnu : {statut!r}.")
    return code


def valider_type_observation(type_obs: Any) -> str:
    if type_obs is None or type_obs == "":
        return RituelJour.OBS_AUCUNE
    if not isinstance(type_obs, str) or type_obs.strip() not in TYPES_OBSERVATION_VALIDES:
        raise ValidationRituelError(f"Type d'observation non reconnu : {type_obs!r}.")
    return type_obs.strip()


def normaliser_engagements_secondaires(
    items: Any,
    existants: list[dict] | None = None,
) -> list[dict]:
    """Normalise et borne les engagements secondaires indispensables (max 3)."""
    if items is None:
        return []
    if not isinstance(items, list):
        raise ValidationRituelError("Les engagements secondaires doivent être une liste.")

    statuts_existants = {
        str(e.get("id")): e.get("statut", RituelJour.STATUT_A_FAIRE)
        for e in (existants or [])
        if isinstance(e, dict) and e.get("id")
    }

    propres: list[dict] = []
    ids_vus: set[str] = set()
    for brut in items:
        if isinstance(brut, str):
            texte = brut.strip()[:200]
            if not texte:
                continue
            item_id = _nouvel_id()
            statut = RituelJour.STATUT_A_FAIRE
        elif isinstance(brut, dict):
            texte = _nettoyer_texte(brut.get("texte"), 200)
            if not texte:
                continue
            item_id = _nettoyer_id(brut.get("id"))
            if "statut" in brut and brut.get("statut") is not None:
                statut = valider_statut(brut.get("statut"))
            else:
                statut = valider_statut(statuts_existants.get(item_id, RituelJour.STATUT_A_FAIRE))
        else:
            raise ValidationRituelError("Format d'engagement secondaire invalide.")

        while item_id in ids_vus:
            item_id = _nouvel_id()
        ids_vus.add(item_id)
        propres.append({"id": item_id, "texte": texte, "statut": statut})

    if len(propres) > MAX_ENGAGEMENTS_SECONDAIRES:
        raise ValidationRituelError(
            f"Maximum {MAX_ENGAGEMENTS_SECONDAIRES} engagements secondaires indispensables "
            "pour protéger ton attention."
        )
    return propres


def normaliser_en_attente(items: Any) -> list[dict]:
    """Normalise la liste des éléments en attente / blocages (max 8)."""
    if items is None:
        return []
    if not isinstance(items, list):
        raise ValidationRituelError("Les éléments en attente doivent être une liste.")

    propres: list[dict] = []
    ids_vus: set[str] = set()
    for brut in items:
        if isinstance(brut, str):
            texte = brut.strip()[:200]
            if not texte:
                continue
            item_id = _nouvel_id()
        elif isinstance(brut, dict):
            texte = _nettoyer_texte(brut.get("texte"), 200)
            if not texte:
                continue
            item_id = _nettoyer_id(brut.get("id"))
        else:
            raise ValidationRituelError("Format d'élément en attente invalide.")

        while item_id in ids_vus:
            item_id = _nouvel_id()
        ids_vus.add(item_id)
        propres.append({"id": item_id, "texte": texte})

    if len(propres) > MAX_EN_ATTENTE:
        raise ValidationRituelError(
            f"Maximum {MAX_EN_ATTENTE} éléments en attente dans la séance du jour."
        )
    return propres


def lire_rituel(user, jour: date | None = None) -> RituelJour | None:
    """Retourne le rituel du jour sans créer de ligne vide en base."""
    cible = jour or jour_local()
    return RituelJour.objects.filter(user=user, date=cible).first()


def dernier_debrief_avec_suite(user, avant_jour: date | None = None) -> dict | None:
    """Récupère la « première action pour demain » du debrief précédent le plus récent."""
    cible = avant_jour or jour_local()
    plancher = cible - timedelta(days=FENETRE_SUITE_VEILLE_JOURS)
    precedent = (
        RituelJour.objects
        .filter(user=user, date__lt=cible, date__gte=plancher)
        .exclude(premiere_action_demain="")
        .order_by("-date", "-id")
        .first()
    )
    if not precedent:
        return None
    return {
        "date": precedent.date.isoformat(),
        "premiere_action_demain": precedent.premiere_action_demain,
    }


def _obtenir_ou_creer(user, jour: date | None = None) -> RituelJour:
    cible = jour or jour_local()
    rituel, _ = RituelJour.objects.get_or_create(user=user, date=cible)
    return rituel


@transaction.atomic
def enregistrer_brief(
    user,
    donnees: dict,
    jour: date | None = None,
    *,
    valider: bool = True,
) -> RituelJour:
    """Enregistre le volet Briefing du matin sans toucher au Debrief ni aux idées parquées."""
    if not isinstance(donnees, dict):
        raise ValidationRituelError("Données du briefing invalides.")

    rituel = _obtenir_ou_creer(user, jour)

    if "priorite_principale" in donnees:
        rituel.priorite_principale = _nettoyer_texte(donnees.get("priorite_principale"), 240)
    if "resultat_concret" in donnees:
        rituel.resultat_concret = _nettoyer_texte(donnees.get("resultat_concret"), 300)
    if "engagements_secondaires" in donnees:
        rituel.engagements_secondaires = normaliser_engagements_secondaires(
            donnees.get("engagements_secondaires"),
            existants=rituel.engagements_secondaires,
        )
    if "en_attente" in donnees:
        rituel.en_attente = normaliser_en_attente(donnees.get("en_attente"))
    if "distractions_a_eviter" in donnees:
        rituel.distractions_a_eviter = _nettoyer_texte(donnees.get("distractions_a_eviter"), 300)
    if "posture_du_jour" in donnees:
        rituel.posture_du_jour = _nettoyer_texte(donnees.get("posture_du_jour"), 200)

    if valider and (rituel.priorite_principale or rituel.engagements_secondaires):
        rituel.brief_valide_le = timezone.now()

    rituel.save()
    return rituel


@transaction.atomic
def enregistrer_debrief(
    user,
    donnees: dict,
    jour: date | None = None,
    *,
    valider: bool = True,
) -> RituelJour:
    """Enregistre le volet Debrief du soir sans écraser les intentions du matin ni le parking d'idées."""
    if not isinstance(donnees, dict):
        raise ValidationRituelError("Données du debrief invalides.")

    rituel = _obtenir_ou_creer(user, jour)

    if "statut_priorite" in donnees:
        rituel.statut_priorite = valider_statut(donnees.get("statut_priorite"))

    if "statuts_secondaires" in donnees:
        maj = donnees.get("statuts_secondaires")
        if not isinstance(maj, dict):
            raise ValidationRituelError("Les statuts secondaires doivent être un dictionnaire {id: statut}.")
        secondaires = list(rituel.engagements_secondaires or [])
        for item in secondaires:
            if isinstance(item, dict) and item.get("id") in maj:
                item["statut"] = valider_statut(maj[item["id"]])
        rituel.engagements_secondaires = secondaires

    if "progres_fierte" in donnees:
        rituel.progres_fierte = _nettoyer_texte(donnees.get("progres_fierte"), 1500)
    if "apprentissage_pattern" in donnees:
        rituel.apprentissage_pattern = _nettoyer_texte(donnees.get("apprentissage_pattern"), 1500)
    if "type_observation" in donnees:
        rituel.type_observation = valider_type_observation(donnees.get("type_observation"))
    if "decisions_prises" in donnees:
        rituel.decisions_prises = _nettoyer_texte(donnees.get("decisions_prises"), 1200)
    if "decisions_ouvertes" in donnees:
        rituel.decisions_ouvertes = _nettoyer_texte(donnees.get("decisions_ouvertes"), 1200)
    if "premiere_action_demain" in donnees:
        rituel.premiere_action_demain = _nettoyer_texte(donnees.get("premiere_action_demain"), 240)

    if valider:
        rituel.debrief_valide_le = timezone.now()

    rituel.save()
    return rituel


@transaction.atomic
def basculer_statut_engagement(
    user,
    cible: str,
    statut: str,
    jour: date | None = None,
) -> RituelJour:
    """Met à jour en 1 clic le statut de la priorité principale ('priorite') ou d'un engagement secondaire."""
    statut_propre = valider_statut(statut)
    rituel = _obtenir_ou_creer(user, jour)

    if cible == "priorite":
        rituel.statut_priorite = statut_propre
        rituel.save(update_fields=["statut_priorite", "modifie_le"])
        return rituel

    secondaires = list(rituel.engagements_secondaires or [])
    trouve = False
    for item in secondaires:
        if isinstance(item, dict) and item.get("id") == cible:
            item["statut"] = statut_propre
            trouve = True
            break
    if not trouve:
        raise ValidationRituelError("Engagement introuvable pour cette journée.")

    rituel.engagements_secondaires = secondaires
    rituel.save(update_fields=["engagements_secondaires", "modifie_le"])
    return rituel


@transaction.atomic
def ajouter_idee_parking(
    user,
    texte: str,
    jour: date | None = None,
) -> tuple[RituelJour, dict]:
    """Capture rapide d'une idée en 1 ligne. Ne modifie jamais la priorité ni les engagements du jour."""
    propre = _nettoyer_texte(texte, 280)
    if not propre:
        raise ValidationRituelError("L'idée ne peut pas être vide.")

    rituel = _obtenir_ou_creer(user, jour)
    idees = list(rituel.idees_capturees or [])
    if len(idees) >= MAX_IDEES_JOUR:
        raise ValidationRituelError(f"Maximum {MAX_IDEES_JOUR} idées capturées par journée atteint.")

    idee = {
        "id": _nouvel_id(),
        "texte": propre,
        "cree_le": timezone.now().isoformat(),
    }
    idees.append(idee)
    rituel.idees_capturees = idees
    rituel.save(update_fields=["idees_capturees", "modifie_le"])
    return rituel, idee


@transaction.atomic
def supprimer_idee_parking(
    user,
    idee_id: str,
    jour: date | None = None,
) -> tuple[RituelJour | None, bool]:
    """Retire une idée du parking du jour par son identifiant."""
    rituel = lire_rituel(user, jour)
    if not rituel:
        return None, False
    idees = list(rituel.idees_capturees or [])
    nouvelles = [i for i in idees if not (isinstance(i, dict) and i.get("id") == idee_id)]
    if len(nouvelles) == len(idees):
        return rituel, False
    rituel.idees_capturees = nouvelles
    rituel.save(update_fields=["idees_capturees", "modifie_le"])
    return rituel, True


def serialiser_rituel(
    rituel: RituelJour | None,
    jour: date | None = None,
    *,
    suite_veille: dict | None = None,
    moment: str | None = None,
) -> dict:
    """Sérialisation JSON stable pour /rituel/ et les synthèses /profil/."""
    cible = jour or (rituel.date if rituel else jour_local())
    secondaires = list(rituel.engagements_secondaires or []) if rituel else []
    en_attente = list(rituel.en_attente or []) if rituel else []
    idees = list(rituel.idees_capturees or []) if rituel else []

    statut_prio = rituel.statut_priorite if rituel else RituelJour.STATUT_A_FAIRE
    type_obs = rituel.type_observation if rituel else RituelJour.OBS_AUCUNE

    return {
        "source": "personne",
        "date": cible.isoformat(),
        "moment_suggere": moment or moment_suggere(),
        "existe": rituel is not None,
        "brief_valide": bool(rituel and rituel.brief_valide_le),
        "brief_valide_le": rituel.brief_valide_le.isoformat() if rituel and rituel.brief_valide_le else None,
        "debrief_valide": bool(rituel and rituel.debrief_valide_le),
        "debrief_valide_le": rituel.debrief_valide_le.isoformat() if rituel and rituel.debrief_valide_le else None,
        "suite_veille": suite_veille,
        "brief": {
            "priorite_principale": rituel.priorite_principale if rituel else "",
            "resultat_concret": rituel.resultat_concret if rituel else "",
            "engagements_secondaires": secondaires,
            "en_attente": en_attente,
            "distractions_a_eviter": rituel.distractions_a_eviter if rituel else "",
            "posture_du_jour": rituel.posture_du_jour if rituel else "",
        },
        "debrief": {
            "statut_priorite": statut_prio,
            "statut_priorite_label": STATUTS_LABELS.get(statut_prio, statut_prio),
            "progres_fierte": rituel.progres_fierte if rituel else "",
            "apprentissage_pattern": rituel.apprentissage_pattern if rituel else "",
            "type_observation": type_obs,
            "type_observation_label": TYPES_OBSERVATION_LABELS.get(type_obs, ""),
            "decisions_prises": rituel.decisions_prises if rituel else "",
            "decisions_ouvertes": rituel.decisions_ouvertes if rituel else "",
            "premiere_action_demain": rituel.premiere_action_demain if rituel else "",
        },
        "idees_capturees": idees,
        "limites": {
            "max_engagements_secondaires": MAX_ENGAGEMENTS_SECONDAIRES,
            "max_en_attente": MAX_EN_ATTENTE,
            "max_idees_jour": MAX_IDEES_JOUR,
        },
    }


# ── Lecture seule de la voûte (extraction YAML sûre, zéro écriture) ──────────

def _nettoyer_valeur_yaml(brute: str) -> str:
    """Nettoie une valeur scalaire YAML simple (commentaire de fin de ligne, guillemets)."""
    val = brute.strip()
    if not val:
        return ""
    if val[0] in ("'", '"'):
        quote = val[0]
        fin = val.find(quote, 1)
        if fin != -1:
            return val[1:fin].strip()
        return val[1:].strip()
    # Retirer un éventuel commentaire inline «  # ... »
    if " #" in val:
        val = val.split(" #", 1)[0].strip()
    elif "\t#" in val:
        val = val.split("\t#", 1)[0].strip()
    return val


def _parser_date_iso(valeur: str) -> tuple[str | None, bool]:
    """Valide une date ISO AAAA-MM-JJ (ou horodatage ISO commençant par AAAA-MM-JJ).

    Retourne (date_iso_ou_None, est_valide).
    """
    m = _RE_DATE_ISO.match(valeur.strip())
    if not m:
        return None, False
    candidat = m.group(1)
    try:
        date.fromisoformat(candidat)
    except ValueError:
        return None, False
    return candidat, True


def analyser_document_voute(
    contenu: str,
    *,
    aujourdhui: date | None = None,
) -> dict:
    """Analyse un document Markdown de la voûte en lecture seule.

    Extrait le frontmatter YAML (délimité par `---` en ligne 1 et une ligne `---`
    de fermeture) sans jamais confondre :
    - `date_fichier` : véritable date inscrite dans le YAML (`date`, sinon `created`),
      jamais substituée par la date du jour ;
    - `date_modification` : toujours distincte (None ici si non fournie par la source) ;
    - `date_jour` : date locale du jour (`America/Toronto`).
    """
    jour_ref = (aujourdhui or jour_local()).isoformat()
    texte = (contenu or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lignes = texte.split("\n")

    if not lignes or lignes[0].strip() != "---":
        return {
            "corps": texte,
            "date": None,
            "date_fichier": None,
            "date_source": None,
            "date_etat": "absente",
            "date_jour": jour_ref,
            "est_du_jour": False,
            "date_modification": None,
            "frontmatter_mis_a_jour": None,
        }

    # Chercher la première ligne de fermeture `---` seule sur sa ligne
    fin_idx = None
    for idx in range(1, len(lignes)):
        if lignes[idx].strip() == "---":
            fin_idx = idx
            break

    if fin_idx is None:
        # Frontmatter ouvert mais jamais fermé : on préserve le texte intégral sans inventer de date
        return {
            "corps": texte,
            "date": None,
            "date_fichier": None,
            "date_source": None,
            "date_etat": "malformee",
            "date_jour": jour_ref,
            "est_du_jour": False,
            "date_modification": None,
            "frontmatter_mis_a_jour": None,
        }

    entete_lignes = lignes[1:fin_idx]
    corps = "\n".join(lignes[fin_idx + 1:]).lstrip("\n")

    champs: dict[str, str] = {}
    yaml_malforme = False
    for ligne in entete_lignes:
        s = ligne.strip()
        if not s or s.startswith("#"):
            continue
        # Ignorer les continuations indentées (ex. listes YAML `- item`)
        if ligne[0] in (" ", "\t") or s.startswith("- "):
            continue
        m = _RE_LIGNE_YAML.match(ligne)
        if not m:
            yaml_malforme = True
            continue
        cle = m.group(1).lower()
        champs[cle] = _nettoyer_valeur_yaml(m.group(2))

    # Extraction distincte de `mis_a_jour` (ne se substitue jamais à la date métier du fichier)
    mis_a_jour_iso = None
    if champs.get("mis_a_jour"):
        mj, ok_mj = _parser_date_iso(champs["mis_a_jour"])
        if ok_mj:
            mis_a_jour_iso = mj

    # Priorité sémantique : `date` (date métier du brief/debrief), sinon `created` (convention voûte)
    date_fichier = None
    date_source = None
    date_etat = "absente"

    for cle in ("date", "created"):
        if cle not in champs:
            continue
        brute = champs[cle]
        if not brute:
            # Clé présente mais vide : on continue voir si l'autre clé porte une date, sinon malformée
            if date_etat == "absente":
                date_etat = "malformee"
            continue
        val_iso, ok = _parser_date_iso(brute)
        if ok:
            date_fichier = val_iso
            date_source = f"yaml:{cle}"
            date_etat = "valide"
            break
        # Une clé de date explicite contient une valeur invalide : ne jamais masquer par une autre date
        date_fichier = None
        date_source = f"yaml:{cle}"
        date_etat = "malformee"
        break

    if date_etat == "absente" and yaml_malforme:
        date_etat = "malformee"

    return {
        "corps": corps,
        "date": date_fichier,
        "date_fichier": date_fichier,
        "date_source": date_source,
        "date_etat": date_etat,
        "date_jour": jour_ref,
        "est_du_jour": bool(date_fichier and date_fichier == jour_ref),
        "date_modification": None,
        "frontmatter_mis_a_jour": mis_a_jour_iso,
    }


def lire_document_voute(
    profile: UserProfile,
    chemin_relatif: str,
    *,
    message_absent: str,
    adapter_cls=None,
) -> dict:
    """Lit un document de la voûte en lecture strictement seule sans jamais lever d'exception."""
    if not profile.nc_username:
        return {"ok": False, "etat": "non_liee"}

    if adapter_cls is None:
        from config.nextcloud import VouteAdapter
        adapter_cls = VouteAdapter

    try:
        adapter = adapter_cls(profile)
        contenu = adapter.lire_contenu(chemin_relatif)
    except Exception as exc:
        logger.warning("Lecture voûte impossible (%s / %s) : %s", profile.nc_username, chemin_relatif, exc)
        return {
            "ok": False,
            "etat": "erreur_lecture",
            "message": "Lecture de la voûte temporairement indisponible.",
        }

    if not contenu:
        return {"ok": False, "etat": "absent", "message": message_absent}

    analyse = analyser_document_voute(contenu)
    return {
        "ok": True,
        "etat": "ok",
        "contenu": analyse["corps"],
        "date": analyse["date"],
        "date_fichier": analyse["date_fichier"],
        "date_source": analyse["date_source"],
        "date_etat": analyse["date_etat"],
        "date_jour": analyse["date_jour"],
        "est_du_jour": analyse["est_du_jour"],
        "date_modification": analyse["date_modification"],
        "frontmatter_mis_a_jour": analyse["frontmatter_mis_a_jour"],
    }


# ── Vues API HTTP (/api/rituel/) ─────────────────────────────────────────────

def _exiger_pionnier_api(request) -> tuple[UserProfile | None, JsonResponse | None]:
    """Défense en profondeur : refuse explicitement les collaborateurs en 403."""
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    if profile.is_collaborateur():
        return None, JsonResponse({"ok": False, "erreur": "Réservé aux pionniers."}, status=403)
    return profile, None


def _resoudre_date_param(valeur: Any) -> tuple[date | None, JsonResponse | None]:
    if valeur is None or valeur == "":
        return jour_local(), None
    if not isinstance(valeur, str) or len(valeur.strip()) != 10:
        return None, JsonResponse(
            {"ok": False, "erreur": "Date invalide (format attendu : AAAA-MM-JJ)."},
            status=400,
        )
    try:
        return date.fromisoformat(valeur.strip()), None
    except ValueError:
        return None, JsonResponse(
            {"ok": False, "erreur": "Date invalide (format attendu : AAAA-MM-JJ)."},
            status=400,
        )


def _contexte_local_profil(profile: UserProfile) -> dict:
    """Métadonnées locales déjà présentes sur le profil (zéro appel réseau, zéro duplication voûte)."""
    saboteur = (profile.saboteur or "").strip()
    return {
        "voute_liee": bool(profile.nc_username),
        "calendrier_configure": bool(profile.ical_url),
        "saboteur_present": bool(saboteur),
        "saboteur": saboteur,
    }


@login_required
@require_http_methods(["GET", "POST"])
def api_rituel(request):
    """API souveraine du Rituel quotidien (/api/rituel/).

    GET  ?date=AAAA-MM-JJ (optionnel, défaut : aujourd'hui America/Toronto)
         → lit le rituel de `request.user` sans créer de séance vide en base.
    POST JSON {action: "brief"|"debrief"|"statut"|"ajouter_idee"|"supprimer_idee", ...}
         → enregistre les données de séance pour `request.user` uniquement (CSRF requis).
    """
    profile, refus = _exiger_pionnier_api(request)
    if refus is not None:
        return refus

    if request.method == "GET":
        jour, err = _resoudre_date_param(request.GET.get("date"))
        if err is not None:
            return err
        rituel = lire_rituel(request.user, jour)
        suite_veille = dernier_debrief_avec_suite(request.user, avant_jour=jour)
        return JsonResponse({
            "ok": True,
            "rituel": serialiser_rituel(rituel, jour, suite_veille=suite_veille),
            "contexte": _contexte_local_profil(profile),
        })

    # POST
    if len(request.body or b"") > MAX_BODY_OCTETS:
        return JsonResponse({"ok": False, "erreur": "Requête trop volumineuse."}, status=400)
    try:
        data = json.loads(request.body.decode("utf-8")) if request.body else {}
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return JsonResponse({"ok": False, "erreur": "JSON invalide."}, status=400)
    if not isinstance(data, dict):
        return JsonResponse({"ok": False, "erreur": "Objet JSON attendu."}, status=400)

    jour, err = _resoudre_date_param(data.get("date"))
    if err is not None:
        return err

    action = str(data.get("action") or "").strip()
    try:
        if action == "brief":
            donnees = data.get("donnees") if isinstance(data.get("donnees"), dict) else data
            valider = bool(data.get("valider", True))
            rituel = enregistrer_brief(request.user, donnees, jour=jour, valider=valider)
            suite_veille = dernier_debrief_avec_suite(request.user, avant_jour=jour)
            return JsonResponse({
                "ok": True,
                "rituel": serialiser_rituel(rituel, jour, suite_veille=suite_veille),
            })

        if action == "debrief":
            donnees = data.get("donnees") if isinstance(data.get("donnees"), dict) else data
            valider = bool(data.get("valider", True))
            rituel = enregistrer_debrief(request.user, donnees, jour=jour, valider=valider)
            suite_veille = dernier_debrief_avec_suite(request.user, avant_jour=jour)
            return JsonResponse({
                "ok": True,
                "rituel": serialiser_rituel(rituel, jour, suite_veille=suite_veille),
            })

        if action == "statut":
            cible = str(data.get("cible") or "").strip()
            if not cible:
                raise ValidationRituelError("Cible d'engagement manquante.")
            rituel = basculer_statut_engagement(
                request.user, cible, data.get("statut"), jour=jour
            )
            suite_veille = dernier_debrief_avec_suite(request.user, avant_jour=jour)
            return JsonResponse({
                "ok": True,
                "rituel": serialiser_rituel(rituel, jour, suite_veille=suite_veille),
            })

        if action == "ajouter_idee":
            rituel, idee = ajouter_idee_parking(request.user, data.get("texte"), jour=jour)
            suite_veille = dernier_debrief_avec_suite(request.user, avant_jour=jour)
            return JsonResponse({
                "ok": True,
                "idee": idee,
                "rituel": serialiser_rituel(rituel, jour, suite_veille=suite_veille),
            })

        if action == "supprimer_idee":
            idee_id = str(data.get("idee_id") or "").strip()
            if not idee_id:
                raise ValidationRituelError("Identifiant d'idée manquant.")
            rituel, supprimee = supprimer_idee_parking(request.user, idee_id, jour=jour)
            if not supprimee:
                return JsonResponse({"ok": False, "erreur": "Idée introuvable."}, status=404)
            suite_veille = dernier_debrief_avec_suite(request.user, avant_jour=jour)
            return JsonResponse({
                "ok": True,
                "rituel": serialiser_rituel(rituel, jour, suite_veille=suite_veille),
            })

        return JsonResponse({"ok": False, "erreur": "Action inconnue."}, status=400)
    except ValidationRituelError as exc:
        return JsonResponse({"ok": False, "erreur": str(exc)}, status=400)


@login_required
@require_http_methods(["GET"])
def rituel_page(request):
    """Page dédiée et apaisante du Rituel quotidien (/rituel/), réservée aux pionniers.

    Ne crée aucune séance vide en base et charge les données exclusivement via /api/rituel/.
    """
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    if profile.is_collaborateur():
        return redirect("/profil/")

    volet_force = request.GET.get("volet", "").strip().lower()
    if volet_force not in ("matin", "soir"):
        volet_force = ""

    return render(request, "rituel.html", {
        "profile": profile,
        "prenom_rituel": profile.nom_artiste or request.user.first_name or request.user.username,
        "volet_force": volet_force,
        "moment_initial": volet_force or moment_suggere(),
        "date_initiale": jour_local().isoformat(),
    })


