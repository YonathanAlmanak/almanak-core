"""
Client Nextcloud minimal pour les widgets de l'Almanak.
Variables d'env requises dans /etc/almanak/almanak.env :
  NC_URL          https://cloud.entretablees.ca
  NC_USER         nom d'utilisateur Nextcloud (compte admin/bot)
  NC_APP_PASSWORD mot de passe d'application Nextcloud
"""
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import requests

logger = logging.getLogger(__name__)

NC_URL = os.environ.get("NC_URL", "").rstrip("/")
NC_USER = os.environ.get("NC_USER", "")
NC_APP_PASSWORD = os.environ.get("NC_APP_PASSWORD", "")

_AUTH = (NC_USER, NC_APP_PASSWORD)

# Credentials du compte de service (almanak-bot) sur l'instance membres.
# Depuis l'audit de Steve (21/12/26), les voûtes vivent dans le compte de
# la personne, plus dans l'espace du robot. Le bot écrit en tant qu'admin
# dans l'espace DAV de chaque utilisateur.
NC_BOT_CREDS = Path("/opt/almanak/data/.nc_bot_creds")

# Robot « village » (le facteur) : compte séparé, droits limités.
# Lit les dossiers partagés, dépose dans Mur/ et Réseau/. Pas d'accès admin.
# Avis du Grand Conseil 26-27/12/26, adopté le 29/12/26.
NC_VILLAGE_CREDS = Path("/opt/almanak/data/.nc_village_creds")


def _lire_creds(chemin, label="compte"):
    """(compte, mot de passe) depuis un fichier « compte:secret », ou (None, None)."""
    try:
        compte, sep, secret = chemin.read_text(encoding="utf-8").strip().partition(":")
    except (OSError, UnicodeDecodeError) as exc:
        if not isinstance(exc, FileNotFoundError):
            logger.warning("Accès %s illisibles : %s", label, type(exc).__name__)
        return None, None
    return (compte, secret) if compte and sep and secret else (None, None)


def lire_acces_bot(chemin=None):
    """(compte, mot de passe) d'almanak-bot, ou (None, None)."""
    return _lire_creds(chemin or NC_BOT_CREDS, "almanak-bot")


def lire_acces_village(chemin=None):
    """(compte, mot de passe) du robot village, ou (None, None)."""
    return _lire_creds(chemin or NC_VILLAGE_CREDS, "robot-village")


VOUTE_USER, _voute_secret = lire_acces_bot()
_VOUTE_AUTH = (VOUTE_USER, _voute_secret) if VOUTE_USER else None

VILLAGE_USER, _village_secret = lire_acces_village()
_VILLAGE_AUTH = (VILLAGE_USER, _village_secret) if VILLAGE_USER else None

_OCS = {"OCS-APIRequest": "true", "Accept": "application/json"}


NC_MEMBRES_URL = os.environ.get("NC_MEMBRES_URL", "https://atelier.neovillage.org").rstrip("/")


def configured():
    return bool(NC_URL and NC_USER and NC_APP_PASSWORD)


def creer_utilisateur(username, password, display_name="", email=""):
    """Crée un compte sur l'instance Nextcloud membres (OCS Provisioning API).

    Retourne (True, "") si réussi, (False, message) sinon.
    Ne lève jamais d'exception.
    """
    import re as _re
    bot_user, bot_pass = lire_acces_bot()
    if not bot_user:
        return False, "Credentials du bot Nextcloud absents."
    try:
        resp = requests.post(
            f"{NC_MEMBRES_URL}/ocs/v1.php/cloud/users",
            data={"userid": username, "password": password,
                  "displayName": display_name or username, "email": email},
            auth=(bot_user, bot_pass),
            headers={"OCS-APIRequest": "true"},
            timeout=10,
        )
        body = resp.text
        if "<statuscode>100</statuscode>" in body:
            return True, ""
        m = _re.search(r"<message>(.*?)</message>", body)
        return False, m.group(1) if m else body[:200]
    except Exception as exc:
        logger.warning("creer_utilisateur %s : %s", username, exc)
        return False, str(exc)


def _ocs_json(methode, chemin, data=None):
    """(vrai si réussi, données, message) d'un appel OCS en JSON, avec almanak-bot."""
    bot_user, bot_pass = lire_acces_bot()
    if not bot_user:
        return False, None, "Credentials du bot Nextcloud absents."
    resp = requests.request(methode, f"{NC_MEMBRES_URL}/ocs/v1.php/cloud/{chemin}",
                            params={"format": "json"}, data=data, auth=(bot_user, bot_pass),
                            headers={"OCS-APIRequest": "true", "Accept": "application/json"}, timeout=15)
    if resp.status_code != 200:
        return False, None, f"HTTP {resp.status_code}"
    ocs = resp.json().get("ocs", {})
    meta = ocs.get("meta", {})
    return meta.get("statuscode") == 100, ocs.get("data"), meta.get("message") or ""


def creer_utilisateur_bienvenue(username, display_name, email):
    """Crée un compte sans mot de passe : Nextcloud envoie un courriel de bienvenue
    avec un lien pour choisir son mot de passe (Q831, 22/12/26). (ok, message)"""
    try:
        ok, _, msg = _ocs_json("POST", "users", {"userid": username, "email": email,
                                                 "displayName": display_name or username})
        return ok, msg
    except Exception as exc:
        logger.warning("creer_utilisateur_bienvenue %s : %s", username, exc)
        return False, str(exc)


def courriel_du_compte(username):
    """Le courriel d'un compte de l'atelier, '' s'il n'en a pas, None s'il n'existe pas ou reste illisible."""
    import urllib.parse
    try:
        ok, data, _ = _ocs_json("GET", f"users/{urllib.parse.quote(username, safe='')}")
    except Exception:
        return None
    return ((data or {}).get("email") or "") if ok else None


def ecrire_dans_voute(nc_username: str, chemin_relatif: str, contenu: str) -> bool:
    """
    Écrit (ou écrase) un fichier texte dans la voûte Nextcloud d'un pionnier.

    Utilise les credentials admin/bot (NC_USER, NC_APP_PASSWORD). Fonctionne
    quand NC_USER est un compte admin sur l'instance Nextcloud cible.

    chemin_relatif : ex. "2-Projets/Mon profil Almanak.md" (sans slash initial)
    Retourne True si réussi, False sinon (ne lève jamais d'exception).
    """
    if not configured():
        return False
    try:
        import urllib.parse
        url = (
            f"{NC_URL}/remote.php/dav/files/"
            f"{urllib.parse.quote(nc_username, safe='')}/"
            f"{urllib.parse.quote(chemin_relatif, safe='/')}"
        )
        resp = requests.put(
            url,
            data=contenu.encode("utf-8"),
            auth=_AUTH,
            headers={"Content-Type": "text/markdown; charset=utf-8"},
            timeout=10,
        )
        if resp.status_code not in (200, 201, 204):
            logger.warning("ecrire_dans_voute %s/%s → HTTP %s", nc_username, chemin_relatif, resp.status_code)
            return False
        return True
    except Exception as exc:
        logger.warning("ecrire_dans_voute erreur : %s", exc)
        return False


def creer_dossier_dans_voute(nc_username: str, dossier: str) -> bool:
    """Crée un dossier dans la voûte d'un pionnier (MKCOL). 405 = existe déjà, OK."""
    if not configured():
        return False
    try:
        import urllib.parse
        url = (
            f"{NC_URL}/remote.php/dav/files/"
            f"{urllib.parse.quote(nc_username, safe='')}/"
            f"{urllib.parse.quote(dossier, safe='/')}"
        )
        resp = requests.request("MKCOL", url, auth=_AUTH, timeout=10)
        return resp.status_code in (201, 405)
    except Exception as exc:
        logger.warning("creer_dossier_dans_voute %s/%s : %s", nc_username, dossier, exc)
        return False


def deposer_dans_voute(nc_username: str, chemin_relatif: str, contenu: bytes, content_type: str = "application/octet-stream") -> bool:
    """Dépose un fichier binaire dans la voûte d'un pionnier."""
    if not configured():
        return False
    try:
        import urllib.parse
        url = (
            f"{NC_URL}/remote.php/dav/files/"
            f"{urllib.parse.quote(nc_username, safe='')}/"
            f"{urllib.parse.quote(chemin_relatif, safe='/')}"
        )
        resp = requests.put(
            url, data=contenu, auth=_AUTH,
            headers={"Content-Type": content_type},
            timeout=60,
        )
        if resp.status_code not in (200, 201, 204):
            logger.warning("deposer_dans_voute %s/%s → HTTP %s", nc_username, chemin_relatif, resp.status_code)
            return False
        return True
    except Exception as exc:
        logger.warning("deposer_dans_voute erreur : %s", exc)
        return False


def creer_voute_pioneer(nc_username: str) -> bool:
    """
    Crée la structure standard Almanak dans la voûte Nextcloud d'un pionnier.

    Dossiers créés :
      Almanak/
        1-Inbox/
        2-Projets/
        3-Rôles/
        4-Ressources/
        5-Archives/
    + Almanak/Bienvenue.md

    Retourne True si réussi (ou déjà existant), False sinon.
    """
    if not configured():
        return False
    try:
        import urllib.parse
        base = f"{NC_URL}/remote.php/dav/files/{urllib.parse.quote(nc_username, safe='')}"

        dossiers = [
            "Almanak",
            "Almanak/1-Inbox",
            "Almanak/2-Projets",
            "Almanak/3-Rôles",
            "Almanak/4-Ressources",
            "Almanak/5-Archives",
        ]

        for dossier in dossiers:
            url = f"{base}/{urllib.parse.quote(dossier, safe='/')}"
            resp = requests.request("MKCOL", url, auth=_AUTH, timeout=10)
            # 201 = créé, 405 = existe déjà — les deux sont acceptables
            if resp.status_code not in (201, 405):
                logger.warning("creer_voute_pioneer MKCOL %s/%s → HTTP %s", nc_username, dossier, resp.status_code)

        bienvenue = f"""---
type: bienvenue
created: {datetime.now(timezone.utc).strftime('%Y-%m-%d')}
---

# Bienvenue dans ta voûte, {nc_username} !

Ta voûte Almanak est maintenant prête.

- **1-Inbox/** — tes captures rapides, idées brutes, notes à trier
- **2-Projets/** — tes projets actifs (un sous-dossier par projet)
- **3-Rôles/** — tes rôles récurrents (Artiste, Entrepreneur, Parent…)
- **4-Ressources/** — tes références externes, lectures, inspirations
- **5-Archives/** — tes projets terminés ou en pause

Une idée par note. Une note = un concept.
"""
        ecrire_dans_voute(nc_username, "Almanak/Bienvenue.md", bienvenue)
        return True
    except Exception as exc:
        logger.warning("creer_voute_pioneer erreur : %s", exc)
        return False


class VouteAdapter:
    """
    Route les appels WebDAV vers la voûte locale (atelier.neovillage.org via
    compte de service) ou vers une instance Nextcloud externe du pionnier
    (nc_externe_url + nc_externe_token).

    Lot 1 — voûte locale  : nc_externe_url vide → espace d'almanak-bot (VOUTE_USER)
    Lot 2 — voûte externe : nc_externe_url défini → token personnel du pionnier
    """

    def __init__(self, profile):
        self.nc_username = profile.nc_username or profile.user.username
        if profile.nc_externe_url and profile.nc_externe_token:
            self.est_externe = True
            self.base_url = profile.nc_externe_url.rstrip("/")
            self._auth = (self.nc_username, profile.nc_externe_token_clair)
        else:
            self.est_externe = False
            self.base_url = NC_MEMBRES_URL if VOUTE_USER else ""
            self._auth = _VOUTE_AUTH

    def _racine_dav(self):
        import urllib.parse
        return f"/remote.php/dav/files/{urllib.parse.quote(self.nc_username, safe='')}/"

    def _url(self, chemin_relatif):
        import urllib.parse
        return f"{self.base_url}{self._racine_dav()}{urllib.parse.quote(chemin_relatif, safe='/')}"

    def _assurer_parents(self, chemin_relatif):
        """Crée les dossiers qui mènent à ce chemin (405 = existe déjà)."""
        import urllib.parse
        base = self._racine_dav()
        parent = ""
        for morceau in chemin_relatif.split("/")[:-1]:
            parent = f"{parent}/{morceau}" if parent else morceau
            r = requests.request("MKCOL", f"{self.base_url}{base}{urllib.parse.quote(parent, safe='/')}",
                                 auth=self._auth, timeout=10)
            if r.status_code not in (201, 405):
                logger.warning("Voûte %s : dossier %s → HTTP %s", self.nc_username, parent, r.status_code)
                return False
        return True

    def _put(self, chemin_relatif, contenu, mime, timeout):
        def envoyer():
            if hasattr(contenu, "seek"):
                contenu.seek(0)
            return requests.put(self._url(chemin_relatif), data=contenu, auth=self._auth,
                                headers={"Content-Type": mime}, timeout=timeout)
        resp = envoyer()
        if resp.status_code in (404, 409) and self._assurer_parents(chemin_relatif):
            resp = envoyer()
        return resp

    def partager(self):
        """Noop depuis l'audit de Steve (21/12/26) : la voûte est dans le compte de la personne."""
        return True

    def ecrire_index(self):
        """INDEX.md : la table des matières de la voûte, refaite à partir de ce qui s'y trouve."""
        notes = [n for n in self.lire_liste("Almanak")
                 if not n["chemin"].endswith(("/INDEX.md", "/_Contexte.md"))]
        if not notes:
            return False  # liste illisible : on ne remplace pas un bon index par un vide
        par_dossier = {}
        for n in notes:
            reste = n["chemin"].split("Almanak/", 1)[-1]
            dossier = reste.split("/", 1)[0] if "/" in reste else "Racine"
            par_dossier.setdefault(dossier, []).append(reste[:-3])
        jour = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        lignes = ["---", "type: index", "tags: [index, almanak]", f"created: {jour}", "status: actif",
                  "---", "", "# Index de la voûte", ""]
        for d in ("Racine", "1-Inbox", "2-Projets", "3-Rôles", "4-Ressources", "5-Archives"):
            lignes += [f"## {d}", ""] + [f"- [[{c}]]" for c in sorted(par_dossier.pop(d, []))] + [""]
        for d, chemins in sorted(par_dossier.items()):
            lignes += [f"## {d}", ""] + [f"- [[{c}]]" for c in sorted(chemins)] + [""]
        return self.ecrire("Almanak/INDEX.md", "\n".join(lignes))

    def semer_modele(self, nom):
        """_Hub.md, CLAUDE.md et SKILLS.md : semés une fois, jamais par-dessus l'existant."""
        from .modele_voute import fichiers
        for fichier, contenu in fichiers(nom, datetime.now(timezone.utc).strftime("%Y-%m-%d")).items():
            if self._absent(f"Almanak/{fichier}"):
                self.ecrire(f"Almanak/{fichier}", contenu)

    def _absent(self, chemin_relatif):
        """Vrai seulement sur un 404 franc : en cas de doute, on n'écrase pas."""
        try:
            return requests.get(self._url(chemin_relatif), auth=self._auth, timeout=10).status_code == 404
        except Exception:
            return False

    def ecrire_contexte_racine(self, nom):
        jour = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return self.ecrire("Almanak/_Contexte.md", f"""---
type: contexte
tags: [voûte, almanak]
created: {jour}
status: actif
---

# La voûte de {nom}

Cinq dossiers, le même classement pour tout le village : 1-Inbox (ce qui arrive), 2-Projets,
3-Rôles, 4-Ressources, 5-Archives. Chacun a son `_Contexte.md` ; lire celui du dossier avant d'y écrire.
`INDEX.md` est la table des matières, tenue à jour par Almanak.
`Mur/` garde une fiche de renvoi par conversation du Mur que tu suis : suivre son lien pour lire la discussion.

Une note = une idée. Chaque note a ses étiquettes en tête : type, tags, created, status.
""")

    def _verifier(self):
        """La structure est vraiment là (relue)."""
        return self.lire_contenu("Almanak/Bienvenue.md") is not None

    def ecrire(self, chemin_relatif, contenu):
        if not self.base_url:
            return False
        try:
            resp = self._put(chemin_relatif, contenu.encode("utf-8"), "text/markdown; charset=utf-8", 10)
            if resp.status_code not in (200, 201, 204):
                logger.warning("VouteAdapter.ecrire %s/%s → HTTP %s",
                               self.nc_username, chemin_relatif, resp.status_code)
                return False
            return True
        except Exception as exc:
            logger.warning("VouteAdapter.ecrire erreur : %s", exc)
            return False

    def supprimer(self, chemin_relatif):
        """Retire un fichier via WebDAV DELETE (404 = déjà absent, considéré réussi)."""
        if not self.base_url:
            return False
        try:
            resp = requests.delete(self._url(chemin_relatif), auth=self._auth, timeout=10)
            if resp.status_code not in (200, 204, 404):
                logger.warning("VouteAdapter.supprimer %s/%s → HTTP %s",
                               self.nc_username, chemin_relatif, resp.status_code)
                return False
            return True
        except Exception as exc:
            logger.warning("VouteAdapter.supprimer erreur : %s", exc)
            return False

    def creer_dossier(self, dossier):
        if not self.base_url:
            return False
        try:
            resp = requests.request("MKCOL", self._url(dossier), auth=self._auth, timeout=10)
            if resp.status_code == 409 and self._assurer_parents(dossier):
                resp = requests.request("MKCOL", self._url(dossier), auth=self._auth, timeout=10)
            return resp.status_code in (201, 405)
        except Exception as exc:
            logger.warning("VouteAdapter.creer_dossier %s/%s : %s", self.nc_username, dossier, exc)
            return False

    def deposer(self, chemin_relatif, contenu, content_type: str = "application/octet-stream") -> bool:
        """Dépose un fichier binaire (bytes ou flux binaire streamé) dans la voûte du pionnier."""
        if not self.base_url:
            return False
        try:
            resp = self._put(chemin_relatif, contenu, content_type, (10, 120))
            if resp.status_code not in (200, 201, 204):
                logger.warning("VouteAdapter.deposer %s/%s → HTTP %s",
                               self.nc_username, chemin_relatif, resp.status_code)
                return False
            return True
        except Exception as exc:
            logger.warning("VouteAdapter.deposer erreur : %s", exc)
            return False

    def lire_contenu(self, chemin_relatif: str) -> str | None:
        """Lit le contenu d'un fichier texte dans la voûte du pionnier via WebDAV GET."""
        if not self.base_url:
            return None
        try:
            resp = requests.get(
                self._url(chemin_relatif),
                auth=self._auth,
                timeout=10,
            )
            if resp.status_code == 200:
                return resp.text
            logger.warning("VouteAdapter.lire_contenu %s/%s → HTTP %s",
                           self.nc_username, chemin_relatif, resp.status_code)
            return None
        except Exception as exc:
            logger.warning("VouteAdapter.lire_contenu erreur : %s", exc)
            return None

    def lire_liste(self, dossier="Almanak", depth="infinity") -> list:
        """
        Liste les fichiers .md dans la voûte via PROPFIND WebDAV.
        Retourne une liste de dicts {nom, chemin, modifie} triée par date desc.
        Retourne [] si erreur ou PROPFIND non supporté.
        """
        if not self.base_url:
            return []
        try:
            import xml.etree.ElementTree as ET
            import urllib.parse as _up
            from email.utils import parsedate_to_datetime
            DAV = "DAV:"
            url = self._url(dossier) + "/"
            body = (
                '<?xml version="1.0"?>'
                '<d:propfind xmlns:d="DAV:">'
                '<d:prop><d:displayname/><d:getlastmodified/><d:resourcetype/></d:prop>'
                '</d:propfind>'
            )
            resp = requests.request(
                "PROPFIND", url,
                data=body.encode("utf-8"),
                auth=self._auth,
                headers={"Content-Type": "application/xml; charset=utf-8", "Depth": depth},
                timeout=10,
            )
            if resp.status_code != 207:
                logger.warning("VouteAdapter.lire_liste PROPFIND %s → HTTP %s", dossier, resp.status_code)
                return []
            root_xml = ET.fromstring(resp.text)
            prefix = self._racine_dav()
            raw = []
            for response in root_xml.findall(f"{{{DAV}}}response"):
                is_collection = response.find(f".//{{{DAV}}}resourcetype/{{{DAV}}}collection") is not None
                if is_collection:
                    continue
                href = response.findtext(f"{{{DAV}}}href", "")
                displayname = response.findtext(f".//{{{DAV}}}displayname", "")
                modifie_raw = response.findtext(f".//{{{DAV}}}getlastmodified", "")
                chemin, racine = _up.unquote(href), _up.unquote(prefix)
                chemin_relatif = chemin[len(racine):] if chemin.startswith(racine) else chemin
                nom = displayname or chemin_relatif.rsplit("/", 1)[-1]
                if not nom.endswith(".md"):
                    continue
                nom_propre = nom[:-3]
                dt_sort = None
                date_str = ""
                if modifie_raw:
                    try:
                        dt_sort = parsedate_to_datetime(modifie_raw)
                        date_str = dt_sort.strftime("%d %b %Y").lstrip("0")
                    except Exception:
                        date_str = modifie_raw[:10]
                raw.append((dt_sort, {"nom": nom_propre, "chemin": chemin_relatif, "modifie": date_str}))
            raw.sort(
                key=lambda x: x[0] if x[0] is not None else datetime(1970, 1, 1, tzinfo=timezone.utc),
                reverse=True,
            )
            return [item for _, item in raw]
        except Exception as exc:
            logger.warning("VouteAdapter.lire_liste %s : %s", dossier, exc)
            return []

    def creer_structure_collaborateur(self, prenom: str = "", parrain: str = "") -> bool:
        """
        Voûte d'un collaborateur (30/11/26) : le même classement que les pionniers,
        avec son Bienvenue.md et « Ce qu'Alma sait de moi.md ». Ses réponses au Portrait
        et au Micro ouvert s'y déposent comme chez les pionniers. Le passage
        pionnier ne change que l'accueil.
        """
        from datetime import datetime, timezone as tz
        aujourd_hui = datetime.now(tz.utc).strftime('%Y-%m-%d')
        nom = prenom or self.nc_username
        # Même classement pour toutes les voûtes (Yonathan, 30/11/26)
        if not self.creer_structure(prenom=nom):
            return False

        self.ecrire("Almanak/Bienvenue.md", f"""---
type: bienvenue
created: {aujourd_hui}
status: actif
---

# Bienvenue, {nom} !

Tu entres dans Almanak comme **collaborateur**{f", invité par {parrain}" if parrain else ""}.
On est en mode prototype : certaines portes ne sont pas encore ouvertes, et c'est normal.

Cette voûte est un espace à ton nom, d'où tu peux collaborer avec le Néovillage. Alma y garde ce qu'elle apprend de toi, pour mieux t'accompagner :
ton Portrait, tes réponses au Micro ouvert, ton offre culturelle.

- **1-Inbox/** : ce que tu déposes y arrive, étiqueté, avant d'être rangé.
- **2-Projets/**, **3-Rôles/**, **4-Ressources/**, **5-Archives/** : le rangement.
- **Ce qu'Alma sait de moi.md** : ce qu'elle retient de toi. Tu peux le lire et le corriger.

Le même classement sert à tout le village.
""")
        self.ecrire("Almanak/Ce qu'Alma sait de moi.md", f"""---
type: alma-memoire
created: {aujourd_hui}
status: actif
---

# Ce qu'Alma sait de {nom}

_Alma complète cette page au fil de ton Portrait et de tes réponses au Micro ouvert._
""")
        return self._verifier()

    def creer_structure(self, prenom: str = "") -> bool:
        """
        Crée la structure standard Almanak/ dans la voûte du pionnier.
        Sème les _Contexte.md dans chaque dossier pour que Alma comprenne
        la voûte dès la première interaction.
        """
        from datetime import datetime, timezone as tz
        aujourd_hui = datetime.now(tz.utc).strftime('%Y-%m-%d')
        nom = prenom or self.nc_username

        for dossier in [
            "Almanak", "Almanak/1-Inbox", "Almanak/2-Projets",
            "Almanak/3-Rôles", "Almanak/4-Ressources", "Almanak/5-Archives",
        ]:
            self.creer_dossier(dossier)

        # ── Bienvenue ────────────────────────────────────────────────────────
        self.ecrire("Almanak/Bienvenue.md", f"""---
type: bienvenue
created: {aujourd_hui}
status: actif
---

# Bienvenue dans ta voûte, {nom} !

Ta voûte Almanak est un second cerveau personnel — un espace où tes idées, projets et rôles prennent forme.

## Structure

| Dossier | Rôle |
|---|---|
| **1-Inbox/** | Captures rapides, non triées — idées brutes, notes vocales, liens |
| **2-Projets/** | Projets actifs — un sous-dossier par projet |
| **3-Rôles/** | Tes rôles récurrents — Artiste, Entrepreneur, Parent… |
| **4-Ressources/** | Références externes — lectures, inspirations, ressources |
| **5-Archives/** | Projets terminés ou en pause |

## Règle fondamentale

**Une note = une idée.** Si une note contient plusieurs concepts reliés par « et », la scinder.

Chaque dossier contient un `_Contexte.md` qui explique comment l'utiliser.
""")

        # ── 1-Inbox ───────────────────────────────────────────────────────────
        self.ecrire("Almanak/1-Inbox/_Contexte.md", f"""---
type: contexte
tags: [inbox, almanak]
created: {aujourd_hui}
status: actif
---

# Boîte de réception

Toutes les captures rapides arrivent ici : idées brutes, pensées en transit, notes à trier.

**Principe GTD** : ne pas trier ici — capturer, puis traiter.

## Convention de nommage
- Date + concept : `2026-11-28 Idée pour le salon.md`
- Ou titre libre si l'idée est claire

## Frontmatter attendu
```yaml
type: capture
tags: []
created: YYYY-MM-DD
status: à trier
```

## Traitement
Chaque semaine : lire chaque note, décider → Projets, Rôles, Ressources ou Archives.
""")

        # ── 2-Projets ────────────────────────────────────────────────────────
        self.ecrire("Almanak/2-Projets/_Contexte.md", f"""---
type: contexte
tags: [projets, almanak]
created: {aujourd_hui}
status: actif
---

# Projets actifs

Un sous-dossier par projet. Chaque projet contient :

- `_Hub.md` — vue d'ensemble et liens vers les notes atomiques
- `CONTEXT.md` — état d'esprit, enjeux, parties prenantes *(à remplir par {nom})*
- Notes atomiques — une idée par note, reliée au hub

## Frontmatter attendu
```yaml
type: note-projet | hub-projet | contexte-projet
tags: []
created: YYYY-MM-DD
status: actif | hypothèse | à trier | archivé
```

## Règle
Ne jamais mettre le détail dans `_Hub.md` — seulement la vue d'ensemble et les liens.
""")

        # ── 3-Rôles ──────────────────────────────────────────────────────
        self.ecrire("Almanak/3-Rôles/_Contexte.md", f"""---
type: contexte
tags: [casquettes, roles, almanak]
created: {aujourd_hui}
status: actif
---

# Rôles récurrents de {nom}

Même structure que `2-Projets/` : un sous-dossier par rôle, avec `_Hub.md` + `CONTEXT.md`.

## Rôles à créer (suggestions)
- Artiste et créateur
- Entrepreneur
- Parent
- Partenaire de vie
- Citoyen et néovillageois

Chaque casquette est un rôle qui revient régulièrement. Les projets ponctuels vont dans `2-Projets/`.

## Frontmatter attendu
```yaml
type: hub-casquette | note-casquette
tags: []
created: YYYY-MM-DD
status: actif
```
""")

        # ── 4-Ressources ───────────────────────────────────────────────────────
        self.ecrire("Almanak/4-Ressources/_Contexte.md", f"""---
type: contexte
tags: [ressources, references, almanak]
created: {aujourd_hui}
status: actif
---

# Ressources — références externes

Lectures, inspirations, outils, personnes-ressources. Structure plate (pas de sous-dossiers nécessaires).

## Convention
- Titre = nom de la ressource ou de la personne
- Tags pour retrouver facilement

## Frontmatter attendu
```yaml
type: ressource | reference | personne
tags: []
created: YYYY-MM-DD
source: url ou titre du livre
```
""")

        # ── 5-Archives ────────────────────────────────────────────────────────
        self.ecrire("Almanak/5-Archives/_Contexte.md", f"""---
type: contexte
tags: [archives, almanak]
created: {aujourd_hui}
status: actif
---

# Archives

Projets terminés ou en pause. Même structure que `2-Projets/` — les sous-dossiers sont déplacés ici.

## Quand archiver
- Projet livré ou abandonné
- Casquette temporairement inactive

Les notes archivées restent lisibles et consultables. Rien n'est effacé.
""")

        self.ecrire_contexte_racine(nom)
        self.semer_modele(nom)
        return self._verifier()


def sur_la_table(limit=8):
    """
    Cartes de la colonne « Sur la table » dans le Deck Nextcloud.
    Retourne None si non configuré, [] si aucune carte trouvée.
    """
    if not configured():
        return None
    try:
        r = requests.get(
            f"{NC_URL}/apps/deck/api/v1/boards",
            auth=_AUTH, headers=_OCS, timeout=10,
        )
        r.raise_for_status()
        boards = r.json()

        board = None
        for b in boards:
            t = b.get("title", "").lower()
            if any(kw in t for kw in ("manac", "almanak", "neovillage")):
                board = b
                break
        if board is None and boards:
            board = boards[0]
        if board is None:
            return []

        r = requests.get(
            f"{NC_URL}/apps/deck/api/v1/boards/{board['id']}/stacks",
            auth=_AUTH, headers=_OCS, timeout=10,
        )
        r.raise_for_status()
        stacks = r.json()

        stack = None
        for s in stacks:
            if "table" in s.get("title", "").lower():
                stack = s
                break
        if stack is None:
            return []

        cards = stack.get("cards") or []
        return [
            {
                "title": c.get("title", ""),
                "description": (c.get("description") or "").strip()[:120],
            }
            for c in cards[:limit]
        ]
    except Exception:
        return []


def creer_conversation_talk(nom, room_type=2, invite=""):
    """Crée une conversation Nextcloud Talk.

    room_type : 1 = one-to-one, 2 = groupe, 3 = publique
    invite    : nc_username du destinataire (obligatoire pour one-to-one)

    Retourne (token, None) si réussi, (None, message) sinon.
    """
    if not configured():
        return None, "Nextcloud non configuré."
    try:
        data = {"roomType": room_type, "roomName": nom}
        if invite:
            data["invite"] = invite
            data["source"] = "users"
        r = requests.post(
            f"{NC_MEMBRES_URL}/ocs/v2.php/apps/spreed/api/v4/room",
            json=data, auth=_AUTH, headers=_OCS, timeout=10,
        )
        payload = r.json().get("ocs", {})
        token = payload.get("data", {}).get("token")
        if token:
            return token, None
        msg = payload.get("meta", {}).get("message", r.text[:200])
        return None, msg
    except Exception as exc:
        logger.warning("creer_conversation_talk %s : %s", nom, exc)
        return None, str(exc)


def ajouter_participant_talk(room_token, nc_username):
    """Ajoute un membre à une conversation Talk. Retourne True/False."""
    if not configured():
        return False
    try:
        r = requests.post(
            f"{NC_MEMBRES_URL}/ocs/v2.php/apps/spreed/api/v4/room/{room_token}/participants",
            json={"newParticipant": nc_username, "source": "users"},
            auth=_AUTH, headers=_OCS, timeout=10,
        )
        return r.status_code in (200, 201)
    except Exception as exc:
        logger.warning("ajouter_participant_talk %s/%s : %s", room_token, nc_username, exc)
        return False


def envoyer_message_talk(room_token, message):
    """Envoie un message dans une conversation Talk. Retourne True/False."""
    if not configured():
        return False
    try:
        r = requests.post(
            f"{NC_MEMBRES_URL}/ocs/v2.php/apps/spreed/api/v1/chat/{room_token}",
            json={"message": message},
            auth=_AUTH, headers=_OCS, timeout=10,
        )
        return r.status_code in (200, 201)
    except Exception as exc:
        logger.warning("envoyer_message_talk %s : %s", room_token, exc)
        return False


def conversation_one_to_one(nc_username):
    """Crée ou retrouve une conversation Talk 1-à-1 avec un membre.

    Talk retourne la conversation existante si elle existe déjà.
    Retourne (token, None) ou (None, message).
    """
    return creer_conversation_talk("", room_type=1, invite=nc_username)


def nouvelles_groupe(salon_token, limit=10):
    """
    Derniers messages texte du salon Talk désigné.
    Retourne None si non configuré, [] si erreur.
    """
    if not configured():
        return None
    try:
        r = requests.get(
            f"{NC_URL}/ocs/v2.php/apps/spreed/api/v1/chat/{salon_token}",
            params={"format": "json", "lookIntoFuture": 0, "limit": limit},
            auth=_AUTH, headers=_OCS, timeout=10,
        )
        r.raise_for_status()
        messages = r.json().get("ocs", {}).get("data", [])
        result = []
        for m in reversed(messages):
            if m.get("messageType") == "system":
                continue
            if not (m.get("message") or "").strip():
                continue
            ts = m.get("timestamp", 0)
            dt = datetime.fromtimestamp(ts).strftime("%-d %b %H:%M") if ts else ""
            result.append(
                {
                    "actor": m.get("actorDisplayName") or m.get("actorId", ""),
                    "message": m.get("message", ""),
                    "timestamp": dt,
                }
            )
        return result
    except Exception:
        return []
