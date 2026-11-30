"""
Pont Almanak → Twenty CRM (crm.neovillage.org).

Chaque pionnier inscrit devient une Person dans Twenty (upsert par courriel) :
  - à la création du compte : statut d'onboarding « en cours », étiquette Pionnier ;
  - à la fin de l'onboarding : statut « complété » ;
  - à chaque fois : contexte public tiré du profil (lien du profil, Portrait, village,
    résumé de ce que le pionnier a rendu public — Q701). Rien de privé.
Les champs ceQueLonSait, ceQuElleSaitDeNous et commentLaider sont remplis par l'équipe
dans Twenty : le pont ne les envoie jamais.

Le jeton vient de la variable d'environnement TWENTY_API_KEY (/etc/almanak/almanak.env).
Sans jeton, le pont ne fait rien. L'appel part dans un fil d'arrière-plan :
un CRM lent ou en panne ne bloque jamais l'inscription d'un pionnier.

Champs personnalisés à créer dans Twenty (objet People) :
  - statutOnboarding : Select, options EN_COURS et COMPLETE
  - etiquettes       : Multi-select, options PIONNIER et COLLABORATEUR (30/11/26)
  - parrainAlmanak   : Texte — qui a invité le collaborateur (30/11/26)
  - ville            : Texte (ce Twenty n'a pas de champ city sur People)
  - profilAlmanak, portraitAlmanak : Liens ; resumeAlmanak : Texte
  - ceQueLonSait, ceQuElleSaitDeNous, commentLaider : Texte (équipe)
Créés le 29/11/26. Si Twenty refuse un champ personnalisé, on renvoie
les champs de base seulement (nom, courriel) et on le note au journal.
"""

import logging
import os
import threading

import requests

logger = logging.getLogger(__name__)

TWENTY_URL = os.environ.get("TWENTY_URL", "https://crm.neovillage.org").rstrip("/")
TWENTY_API_KEY = os.environ.get("TWENTY_API_KEY", "")
TIMEOUT = 15

EN_COURS = "EN_COURS"
COMPLETE = "COMPLETE"
ETIQUETTE = "PIONNIER"
ETIQUETTE_COLLABORATEUR = "COLLABORATEUR"  # chantier collaborateur, 30/11/26


def _entetes():
    return {
        "Authorization": f"Bearer {TWENTY_API_KEY}",
        "Content-Type": "application/json; charset=utf-8",
    }


def _url(chemin):
    return f"{TWENTY_URL}/rest/{chemin.lstrip('/')}"


def _chercher_par_courriel(courriel):
    r = requests.get(
        _url("people"),
        headers=_entetes(),
        params={"filter": f"emails.primaryEmail[eq]:{courriel}", "limit": 1},
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    personnes = r.json().get("data", {}).get("people", [])
    return personnes[0] if personnes else None


def _envoyer(methode, chemin, base, perso):
    """POST/PATCH avec les champs personnalisés ; repli sur les champs de base si Twenty refuse."""
    r = requests.request(methode, _url(chemin), headers=_entetes(), json={**base, **perso}, timeout=TIMEOUT)
    if r.status_code == 400 and perso:
        logger.warning("Twenty refuse les champs personnalisés (%s) : à créer dans Twenty. Repli sur les champs de base.",
                       ", ".join(perso))
        if not base:
            return None
        r = requests.request(methode, _url(chemin), headers=_entetes(), json=base, timeout=TIMEOUT)
    r.raise_for_status()
    return r


ALMANAK_URL = "https://almanak.neovillage.org"
PORTRAITS_URL = "https://neovillage.org/portraits/"

# Champs que l'équipe remplit à la main dans Twenty : le pont ne les envoie jamais.
CHAMPS_EQUIPE = ("ceQueLonSait", "ceQuElleSaitDeNous", "commentLaider")


def _lien(url, label):
    return {"primaryLinkUrl": url, "primaryLinkLabel": label}


def _resume_public(profile):
    """Ce que le pionnier a rendu public sur sa page (Q701) — jamais ses champs privés."""
    lignes = []
    for libelle, valeur in (
        ("Bio", profile.bio_courte),
        ("Offre", profile.offre_culturelle),
        ("Casquettes", profile.casquettes),
        ("Spécialités", profile.specialites),
        ("Peut enseigner", profile.peut_enseigner),
    ):
        valeur = (valeur or "").strip()
        if valeur:
            lignes.append(f"{libelle} : {valeur}")
    offres = [o for o in profile.user.offres.filter(publie=True) if o.visible_sur_portrait()][:5]
    for offre in offres:
        lignes.append(f"Offre culturelle : {offre.titre} ({offre.get_type_display()})")
    return "\n".join(lignes)


def _etiquette(profile):
    """L'étiquette suit le rôle : Collaborateur tant qu'il n'a pas de Bidoo, Pionnier ensuite."""
    if profile is not None and profile.is_collaborateur():
        return ETIQUETTE_COLLABORATEUR
    return ETIQUETTE


def _a_un_portrait(profile):
    """Mêmes conditions que l'API /api/portraits/ qui alimente neovillage.org/portraits."""
    return bool(profile.onboarding_etape >= 2 and profile.village and profile.bio_courte and profile.photo)


def contexte_public(user):
    """Champs Twenty tirés du profil Almanak (Almanak reste la source unique)."""
    profile = getattr(user, "profile", None)
    if profile is None:
        return {}
    ctx = {"profilAlmanak": _lien(f"{ALMANAK_URL}/p/{user.username}/", "Profil Almanak")}
    if profile.village:
        ctx["ville"] = profile.village
    ctx["resumeAlmanak"] = _resume_public(profile)
    if _a_un_portrait(profile):
        ctx["portraitAlmanak"] = _lien(PORTRAITS_URL, "Portrait sur neovillage.org")
    if profile.parrain_id:
        parrain = profile.parrain
        ctx["parrainAlmanak"] = f"{parrain.first_name or parrain.username} ({parrain.username})"
    return ctx


def synchroniser_maintenant(user, statut=None):
    """Upsert synchrone de la Person liée à `user`. Ne lève jamais d'exception.

    statut : EN_COURS, COMPLETE, ou None pour ne mettre à jour que le contexte public.
    """
    if not TWENTY_API_KEY or not user.email:
        return
    try:
        existante = _chercher_par_courriel(user.email)
        perso = contexte_public(user)
        if statut:
            perso["statutOnboarding"] = statut
        if existante is None:
            profile = getattr(user, "profile", None)
            nom = (profile.nom_artiste if profile and profile.nom_artiste else "") or user.first_name or user.username
            base = {
                "name": {"firstName": nom, "lastName": user.last_name or ""},
                "emails": {"primaryEmail": user.email},
            }
            perso["etiquettes"] = [_etiquette(getattr(user, "profile", None))]
            _envoyer("POST", "people", base, perso)
        else:
            # Personne déjà connue du CRM : on ne touche ni à son nom ni aux notes de l'équipe ;
            # on ajoute l'étiquette et on rafraîchit ce qui vient d'Almanak.
            etiquette = _etiquette(getattr(user, "profile", None))
            # Au passage pionnier, l'étiquette Collaborateur cède la place à Pionnier.
            etiquettes = [e for e in (existante.get("etiquettes") or [])
                          if e not in (ETIQUETTE, ETIQUETTE_COLLABORATEUR) or e == etiquette]
            if etiquette not in etiquettes:
                etiquettes.append(etiquette)
            perso["etiquettes"] = etiquettes
            _envoyer("PATCH", f"people/{existante['id']}", {}, perso)
    except requests.RequestException as exc:
        if getattr(exc, "response", None) is not None and exc.response.status_code == 401:
            logger.error("Twenty : jeton refusé (401). Le pont reste inactif tant qu'il n'est pas remplacé.")
        else:
            logger.warning("Twenty : synchronisation de %s impossible : %s", user.username, exc)


def synchroniser_pionnier(user, statut=None):
    """Lance l'upsert en arrière-plan : la page du pionnier n'attend jamais le CRM."""
    if not TWENTY_API_KEY or not user.email:
        return
    threading.Thread(target=synchroniser_maintenant, args=(user, statut), daemon=True).start()
