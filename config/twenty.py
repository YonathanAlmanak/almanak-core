"""
Pont Almanak → Twenty CRM (crm.neovillage.org).

Chaque pionnier inscrit devient une Person dans Twenty (upsert par courriel) :
  - à la création du compte : statut d'onboarding « en cours », étiquette Pionnier ;
  - à la fin de l'onboarding : statut « complété », ville = village.

Le jeton vient de la variable d'environnement TWENTY_API_KEY (/etc/almanak/almanak.env).
Sans jeton, le pont ne fait rien. L'appel part dans un fil d'arrière-plan :
un CRM lent ou en panne ne bloque jamais l'inscription d'un pionnier.

Champs personnalisés à créer dans Twenty (objet People) :
  - statutOnboarding : Select, options EN_COURS et COMPLETE
  - etiquettes       : Multi-select, option PIONNIER
  - ville            : Texte (ce Twenty n'a pas de champ city sur People)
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


def synchroniser_maintenant(user, statut, village=""):
    """Upsert synchrone de la Person liée à `user`. Ne lève jamais d'exception."""
    if not TWENTY_API_KEY or not user.email:
        return
    try:
        existante = _chercher_par_courriel(user.email)
        perso = {"statutOnboarding": statut}
        if existante is None:
            base = {
                "name": {"firstName": user.first_name or user.username, "lastName": user.last_name or ""},
                "emails": {"primaryEmail": user.email},
            }
            if village:
                perso["ville"] = village
            perso["etiquettes"] = [ETIQUETTE]
            _envoyer("POST", "people", base, perso)
        else:
            # Personne déjà connue du CRM : on ne touche ni à son nom ni à ses données,
            # on ajoute seulement l'étiquette, le statut, et la ville si elle manque.
            base = {}
            if village and not existante.get("ville"):
                perso["ville"] = village
            etiquettes = list(existante.get("etiquettes") or [])
            if ETIQUETTE not in etiquettes:
                etiquettes.append(ETIQUETTE)
            perso["etiquettes"] = etiquettes
            _envoyer("PATCH", f"people/{existante['id']}", base, perso)
    except requests.RequestException as exc:
        if getattr(exc, "response", None) is not None and exc.response.status_code == 401:
            logger.error("Twenty : jeton refusé (401). Le pont reste inactif tant qu'il n'est pas remplacé.")
        else:
            logger.warning("Twenty : synchronisation de %s impossible : %s", user.username, exc)


def synchroniser_pionnier(user, statut, village=""):
    """Lance l'upsert en arrière-plan : la page du pionnier n'attend jamais le CRM."""
    if not TWENTY_API_KEY or not user.email:
        return
    threading.Thread(target=synchroniser_maintenant, args=(user, statut, village), daemon=True).start()
