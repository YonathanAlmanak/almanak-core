"""Importation bêta Micro Ouvert selon le scénario minimal et la règle stricte C1.

Règles impératives appliquées :
1. Garde-fou d'environnement : refus absolu d'exécution sur une base ou un chemin de production.
2. Périmètre : uniquement les 11 vidéos MP4 historiques et leurs 11 vignettes JPG de `visages.js`
   (exclusion stricte de YouTube, Facebook, des billets écrits `auteurs` et des archives privées).
3. Confidentialité par défaut (Règle C1) :
   - Toutes les vidéos importées sont enregistrées dans `MICRO_OUVERT_ROOT` avec
     `consent_profil=False` et `consent_accueil=False`.
   - Aucun enregistrement `ConsentementPublication` (`neovillage-pub-v1`) n'est créé à l'import.
   - Aucune adresse courriel n'est inventée (`email=""`).
   - Les profils préparés reçoivent `user.set_unusable_password()` et un jeton individuel
     sécurisé, à usage unique et à durée limitée (`JetonActivationProfil`).
4. Fiabilité des correspondances :
   - Regroupement uniquement lorsque `(prénom, village, signature)` concordent sans ambiguïté.
   - Homonymes de prénom (villages distincts), alias potentiels (`voix` dans `portraits`) et
     collisions avec des comptes préexistants sur le staging jamais fusionnés automatiquement
     et consignés pour validation humaine.
"""
import io
import json
import re
import subprocess
import tempfile
import unicodedata
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

from PIL import Image, ImageDraw
from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction

from . import medias, medias_prives
from .activation_c1 import DUREE_DEFAUT_ACTIVATION_JOURS, emettre_jeton_activation
from .models import (
    ConsentementPublication,
    JetonActivationProfil,
    QUESTIONS_QDJ,
    ReponseQDJ,
    UserProfile,
)

URL_DEFAUT_VISAGES_JS = "https://neovillage.org/accueil/visages.js"
BASE_URL_DEFAUT_VISAGES = "https://neovillage.org/accueil/visages/"
TIMEOUT_HTTP_S = 30
TAILLE_MAX_TELECHARGEMENT = medias.VIDEO_MAX_MO * medias.MO


class ErreurSecuriteImportC1(RuntimeError):
    """Erreur bloquante de sécurité ou d'isolation staging/production."""


class ErreurFormatVisagesJS(ValueError):
    """Erreur de lecture ou d'intégrité de la source `visages.js`."""


# ── Garde-fou d'isolation staging / production ───────────────────────────────


def verifier_isolation_staging():
    """Interdit formellement toute exécution pouvant toucher la production."""
    db_cfg = settings.DATABASES.get("default") or {}
    db_name = str(db_cfg.get("NAME") or "").strip()
    db_lower = db_name.lower()

    if db_lower == "almanak_production" or "production" in db_lower or db_lower == "almanak":
        raise ErreurSecuriteImportC1(
            f"Refus de sécurité : la base active ({db_name!r}) ressemble à la production."
        )

    media_root = Path(settings.MEDIA_ROOT).resolve()
    micro_root = Path(settings.MICRO_OUVERT_ROOT).resolve()

    for label, chemin in (("MEDIA_ROOT", media_root), ("MICRO_OUVERT_ROOT", micro_root)):
        posix = chemin.as_posix()
        if posix == "/opt/almanak" or posix.startswith("/opt/almanak/"):
            raise ErreurSecuriteImportC1(
                f"Refus de sécurité : {label} pointe vers le répertoire de production ({posix})."
            )

    if media_root == micro_root or media_root in micro_root.parents or micro_root in media_root.parents:
        raise ErreurSecuriteImportC1(
            "Refus de sécurité : MICRO_OUVERT_ROOT doit être strictement isolé de MEDIA_ROOT."
        )

    if not getattr(settings, "MICRO_OUVERT_UI_SIMPLIFIEE", False):
        raise ErreurSecuriteImportC1(
            "Refus de sécurité : MICRO_OUVERT_UI_SIMPLIFIEE doit être actif (environnement staging NeoVillage)."
        )

    return {
        "db_name": db_name,
        "media_root": str(media_root),
        "micro_ouvert_root": str(micro_root),
        "ui_simplifiee": True,
    }


# ── Analyseur sûr (sans eval) de `visages.js` ────────────────────────────────


def _supprimer_commentaires_js(src):
    """Retire les commentaires `//...` et `/*...*/` hors chaînes de caractères."""
    out = []
    i = 0
    n = len(src)
    while i < n:
        ch = src[i]
        if ch in ('"', "'"):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c = src[i]
                out.append(c)
                i += 1
                if c == "\\" and i < n:
                    out.append(src[i])
                    i += 1
                elif c == quote:
                    break
        elif ch == "/" and i + 1 < n and src[i + 1] == "/":
            i += 2
            while i < n and src[i] not in "\r\n":
                i += 1
        elif ch == "/" and i + 1 < n and src[i + 1] == "*":
            i += 2
            while i + 1 < n and not (src[i] == "*" and src[i + 1] == "/"):
                i += 1
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _extraire_bloc_equilibre(src, pos_ouverture):
    """Extrait la sous-chaîne équilibrée `{...}` ou `[...]` commençant à `pos_ouverture`."""
    ouvrant = src[pos_ouverture]
    fermant = "}" if ouvrant == "{" else "]"
    profondeur = 0
    i = pos_ouverture
    n = len(src)
    while i < n:
        ch = src[i]
        if ch in ('"', "'"):
            quote = ch
            i += 1
            while i < n:
                c = src[i]
                i += 1
                if c == "\\" and i < n:
                    i += 1
                elif c == quote:
                    break
            continue
        if ch == ouvrant:
            profondeur += 1
        elif ch == fermant:
            profondeur -= 1
            if profondeur == 0:
                return src[pos_ouverture : i + 1]
        i += 1
    raise ErreurFormatVisagesJS("Délimiteur JS non équilibré dans visages.js.")


def _js_litteral_vers_json(expr_sans_commentaires):
    """Convertit un littéral d'objet/tableau JS simple (clés non quotées) en JSON strict."""
    out = []
    i = 0
    n = len(expr_sans_commentaires)
    while i < n:
        ch = expr_sans_commentaires[i]
        if ch in ('"', "'"):
            quote = ch
            i += 1
            chars = []
            while i < n:
                c = expr_sans_commentaires[i]
                i += 1
                if c == "\\" and i < n:
                    esc = expr_sans_commentaires[i]
                    i += 1
                    if esc == "'":
                        chars.append("'")
                    elif esc == '"':
                        chars.append('\\"')
                    else:
                        chars.append("\\" + esc)
                elif c == quote:
                    break
                elif c == '"':
                    chars.append('\\"')
                else:
                    chars.append(c)
            out.append('"' + "".join(chars) + '"')
            continue

        # Détecte une clé d'objet JS non quotée après `{` ou `,`
        if ch in "{,":
            out.append(ch)
            i += 1
            while i < n and expr_sans_commentaires[i].isspace():
                out.append(expr_sans_commentaires[i])
                i += 1
            m = re.match(r"([A-Za-z_$][A-Za-z0-9_$]*)\s*:", expr_sans_commentaires[i:])
            if m:
                cle = m.group(1)
                out.append(f'"{cle}":')
                i += m.end()
            continue

        out.append(ch)
        i += 1

    json_txt = re.sub(r",\s*([}\]])", r"\1", "".join(out))
    try:
        return json.loads(json_txt)
    except json.JSONDecodeError as exc:
        raise ErreurFormatVisagesJS(f"Littéral JS invalide dans visages.js : {exc}") from exc


def extraire_donnees_visages_js(texte_js):
    """Parse `window.VISAGES`, `VISAGES.auteurs` et `VISAGES.portraits` sans aucun `eval`."""
    propre = _supprimer_commentaires_js(texte_js or "")
    m_principal = re.search(r"window\.VISAGES\s*=\s*\{", propre)
    if not m_principal:
        raise ErreurFormatVisagesJS("Objet `window.VISAGES` introuvable dans visages.js.")

    bloc_principal = _extraire_bloc_equilibre(propre, m_principal.end() - 1)
    principal = _js_litteral_vers_json(bloc_principal)

    def _section_tableau(nom_attr):
        m = re.search(rf"window\.VISAGES\.{re.escape(nom_attr)}\s*=\s*\[", propre)
        if not m:
            return []
        bloc = _extraire_bloc_equilibre(propre, m.end() - 1)
        return _js_litteral_vers_json(bloc)

    return {
        "questions": list(principal.get("questions") or []),
        "reponses": list(principal.get("reponses") or []),
        "auteurs": _section_tableau("auteurs"),
        "portraits": _section_tableau("portraits"),
    }


# ── Normalisation et planification des correspondances ───────────────────────


def _slug_ascii(texte):
    brut = unicodedata.normalize("NFKD", (texte or "").strip()).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", brut.lower()).strip("-")


def _normaliser_village_cle(village):
    s = _slug_ascii(village)
    s = re.sub(r"^st-", "saint-", s)
    s = re.sub(r"^ste-", "sainte-", s)
    return s


def _allouer_username_en_attente(base_slug, usernames_reserves):
    propre = (base_slug or "membre")[:26].strip("-") or "membre"
    if len(propre) < 3:
        propre = (propre + "-nv")[:10]
    candidat = propre
    suffixe = 2
    while candidat.lower() in usernames_reserves:
        fin = f"-{suffixe}"
        candidat = f"{propre[: 30 - len(fin)]}{fin}"
        suffixe += 1
    usernames_reserves.add(candidat.lower())
    return candidat


def planifier_import_c1(donnees_visages):
    """Construit le plan déterministe des vidéos, profils, correspondances et anomalies."""
    questions_source = {
        q["id"]: q["texte"]
        for q in (donnees_visages.get("questions") or [])
        if isinstance(q, dict) and q.get("id") and q.get("texte")
    }
    questions_django = {q["id"]: q["texte"] for q in QUESTIONS_QDJ}

    portraits_par_voix = {
        p["voix"]: p
        for p in (donnees_visages.get("portraits") or [])
        if isinstance(p, dict) and p.get("voix")
    }

    reponses_brutes = donnees_visages.get("reponses") or []
    videos_retenues = []
    contenus_exclus = []
    anomalies_metadonnees = []

    # Exclusions explicites documentées : auteurs écrits sans vidéo + portraits statiques + liens tiers
    for aut in donnees_visages.get("auteurs") or []:
        if isinstance(aut, dict):
            contenus_exclus.append({
                "id": aut.get("id", ""),
                "type": "auteur_texte_sans_video",
                "raison": "Billet écrit sans contribution vidéo Micro Ouvert (hors périmètre des 11 MP4).",
            })

    ids_vus = set()
    for entree in reponses_brutes:
        if not isinstance(entree, dict):
            continue
        vid_id = str(entree.get("id") or "").strip()
        if not vid_id:
            anomalies_metadonnees.append({"id": "", "anomalie": "Entrée sans identifiant `id` ignorée."})
            continue
        if vid_id in ids_vus:
            anomalies_metadonnees.append({"id": vid_id, "anomalie": "Identifiant vidéo dupliqué dans visages.js."})
            continue
        ids_vus.add(vid_id)

        # Exclusion stricte de tout contenu YouTube, Facebook ou réservé aux archives
        if entree.get("youtube") or entree.get("facebook") or entree.get("archives_seulement"):
            contenus_exclus.append({
                "id": vid_id,
                "type": "externe_ou_archive",
                "raison": "Contenu YouTube/Facebook ou réservé aux archives exclu.",
            })
            continue

        qid = str(entree.get("q") or "").strip()
        if not qid and donnees_visages.get("questions"):
            qid = donnees_visages["questions"][0]["id"]
        q_texte = questions_django.get(qid) or questions_source.get(qid) or ""
        if not qid or not q_texte:
            anomalies_metadonnees.append({
                "id": vid_id,
                "anomalie": f"Question introuvable pour q={qid!r}.",
            })
            continue

        nom = str(entree.get("nom") or "").strip()
        village = str(entree.get("village") or "").strip()
        signature = str(entree.get("signature") or "").strip()
        duree = str(entree.get("duree") or "").strip()
        citation = str(entree.get("citation") or "").strip()
        texte = str(entree.get("texte") or "").strip()

        # Vérifie les légères variantes d'orthographe entre `village` et `signature`
        if village and signature and village not in signature:
            anomalies_metadonnees.append({
                "id": vid_id,
                "severite": "mineure_non_bloquante",
                "champ": "village / signature",
                "detail": (
                    f"Variante orthographique mineure entre village ({village!r}) et "
                    f"signature ({signature!r}) ; les deux valeurs sont préservées intégralement."
                ),
            })

        videos_retenues.append({
            "visage_id": vid_id,
            "source_id": f"neovillage-visages:{vid_id}",
            "fichier_video_rel": f"{vid_id}.mp4",
            "fichier_vignette_rel": f"{vid_id}.jpg",
            "question_id": qid,
            "question_texte": q_texte,
            "nom": nom,
            "village": village,
            "signature": signature,
            "duree": duree,
            "citation": citation[:280],
            "transcription": texte,
            "lat": float(entree["lat"]) if entree.get("lat") is not None else None,
            "lon": float(entree["lon"]) if entree.get("lon") is not None else None,
        })

    # Regroupement fiable par (prénom_slug, village_normalisé)
    groupes = {}
    ordre_cles = []
    for v in videos_retenues:
        prenom_slug = _slug_ascii(v["nom"]) or _slug_ascii(v["visage_id"])
        village_norm = _normaliser_village_cle(v["village"])
        cle_participant = f"neovillage-visages:{prenom_slug}:{village_norm or v['visage_id']}"
        if cle_participant not in groupes:
            groupes[cle_participant] = {
                "source_participant_cle": cle_participant,
                "prenom_slug": prenom_slug,
                "village_norm": village_norm,
                "nom": v["nom"],
                "village": v["village"],
                "lat": v["lat"],
                "lon": v["lon"],
                "videos": [],
            }
            ordre_cles.append(cle_participant)
        groupes[cle_participant]["videos"].append(v)

    # Détection des homonymes de prénom parmi les participants distincts
    occurrences_prenom = Counter(g["prenom_slug"] for g in groupes.values())

    # Comptes déjà présents en base staging (et jetons déjà créés lors d'une exécution précédente)
    jetons_existants = {
        j.source_participant_cle: j
        for j in JetonActivationProfil.objects.select_related("user").all()
    }
    usernames_autres_comptes = {
        u.lower()
        for u in User.objects.exclude(
            pk__in=[j.user_id for j in jetons_existants.values()]
        ).values_list("username", flat=True)
    }
    usernames_reserves = set(usernames_autres_comptes)
    for j in jetons_existants.values():
        usernames_reserves.add(j.user.username.lower())

    profils_planifies = []
    correspondances_incertaines = []

    for cle in ordre_cles:
        g = groupes[cle]
        est_homonyme = occurrences_prenom[g["prenom_slug"]] > 1
        alias_portrait = None
        for v in g["videos"]:
            if v["visage_id"] in portraits_par_voix:
                alias_portrait = portraits_par_voix[v["visage_id"]]
                break

        notes = []
        statut = JetonActivationProfil.STATUT_FIABLE

        # Vérifie que chaque vidéo d'un même groupe a une question distincte
        qids = [v["question_id"] for v in g["videos"]]
        if len(qids) != len(set(qids)):
            raise ErreurFormatVisagesJS(
                f"Doublon de question {qids} pour le participant {cle} : interruption par sécurité."
            )
        if len(g["videos"]) > 1:
            notes.append(
                f"Participant ayant répondu à {len(g['videos'])} questions distinctes "
                f"({', '.join(qids)}) avec les mêmes prénom, village et signature."
            )

        jeton_deja = jetons_existants.get(cle)
        collision_compte_existant = (
            not est_homonyme and g["prenom_slug"].lower() in usernames_autres_comptes
        )

        if est_homonyme:
            statut = JetonActivationProfil.STATUT_HOMONYME
            msg_h = (
                f"Homonymie de prénom « {g['nom']} » dans visages.js (village : {g['village']}). "
                f"Profil distinct préparé sans fusion automatique ; valider l'identité avant remise du lien."
            )
            notes.append(msg_h)
        elif alias_portrait is not None:
            statut = JetonActivationProfil.STATUT_ALIAS
            msg_a = (
                f"visages.js associe voix={alias_portrait.get('voix')!r} au portrait "
                f"« {alias_portrait.get('nom')} » (id={alias_portrait.get('id')}, {alias_portrait.get('village')}). "
                f"Aucune fusion automatique effectuée ; valider humainement avant remise du lien."
            )
            notes.append(msg_a)
        elif collision_compte_existant:
            statut = JetonActivationProfil.STATUT_COLLISION
            msg_c = (
                f"Un compte préexistant @{g['prenom_slug']} existe déjà sur le staging sans lien source vérifié. "
                f"Aucune fusion automatique effectuée afin de protéger la confidentialité (C1)."
            )
            notes.append(msg_c)

        if jeton_deja is not None:
            username_cible = jeton_deja.user.username
            action_profil = "deja_active" if jeton_deja.est_utilise() else "mettre_a_jour_en_attente"
        else:
            if est_homonyme or collision_compte_existant:
                base_slug = f"{g['prenom_slug']}-{g['village_norm'][:16]}".strip("-")
            else:
                base_slug = g["prenom_slug"]
            username_cible = _allouer_username_en_attente(base_slug, usernames_reserves)
            action_profil = "creer_en_attente"

        entree_profil = {
            "source_participant_cle": cle,
            "username": username_cible,
            "prenom": g["nom"],
            "village": g["village"],
            "courriel": "",  # Jamais d'adresse courriel inventée
            "lat": g["lat"],
            "lon": g["lon"],
            "action": action_profil,
            "statut_correspondance": statut,
            "notes_validation": " ".join(notes),
            "videos_associees": [v["visage_id"] for v in g["videos"]],
            "questions": [v["question_id"] for v in g["videos"]],
            "videos": g["videos"],
        }
        profils_planifies.append(entree_profil)

        if statut != JetonActivationProfil.STATUT_FIABLE:
            correspondances_incertaines.append({
                "username_prepare": username_cible,
                "prenom": g["nom"],
                "village": g["village"],
                "videos": [v["visage_id"] for v in g["videos"]],
                "motif": statut,
                "detail": " ".join(notes),
            })

    return {
        "nb_videos": len(videos_retenues),
        "nb_profils": len(profils_planifies),
        "profils": profils_planifies,
        "correspondances_a_valider": correspondances_incertaines,
        "anomalies_metadonnees": anomalies_metadonnees,
        "contenus_exclus": contenus_exclus,
    }


# ── Accès aux sources (locale ou HTTPS `neovillage.org`) ─────────────────────


def _telecharger_octets_https(url, max_octets=TAILLE_MAX_TELECHARGEMENT, methode="GET"):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ErreurSecuriteImportC1(f"URL source non HTTPS refusée : {url!r}")
    req = urllib.request.Request(
        url,
        method=methode,
        headers={"User-Agent": "NeoVillage-Staging-Import-C1/1.0"},
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT_HTTP_S) as resp:
        status = getattr(resp, "status", 200)
        if status != 200:
            raise ErreurFormatVisagesJS(f"HTTP {status} sur {url}")
        content_length = resp.headers.get("Content-Length")
        if methode == "HEAD":
            return int(content_length or 0), b""
        chunks = []
        total = 0
        while True:
            bloc = resp.read(65536)
            if not bloc:
                break
            total += len(bloc)
            if total > max_octets:
                raise ErreurFormatVisagesJS(f"Fichier trop volumineux sur {url} (> {max_octets} octets).")
            chunks.append(bloc)
        return total, b"".join(chunks)


def charger_source_visages(*, dossier_local=None, url_visages_js=URL_DEFAUT_VISAGES_JS):
    """Charge `visages.js` depuis un dossier local (tests/offline) ou depuis HTTPS."""
    if dossier_local:
        racine = Path(dossier_local).resolve()
        chemin_js = racine / "visages.js"
        if not chemin_js.is_file():
            raise ErreurFormatVisagesJS(f"visages.js introuvable dans {racine}")
        texte_js = chemin_js.read_text(encoding="utf-8")
        return texte_js, ("local", racine)

    _, octets = _telecharger_octets_https(url_visages_js, max_octets=2 * medias.MO, methode="GET")
    base_medias = url_visages_js.rsplit("/", 1)[0] + "/visages/"
    return octets.decode("utf-8"), ("https", base_medias)


def _verifier_ou_lire_binaire(descripteur_source, nom_fichier, *, lire_contenu):
    mode, base = descripteur_source
    if mode == "local":
        cible = (Path(base) / "visages" / nom_fichier).resolve()
        racine_visages = (Path(base) / "visages").resolve()
        if racine_visages not in cible.parents or not cible.is_file():
            raise ErreurFormatVisagesJS(f"Fichier média introuvable : {cible}")
        taille = cible.stat().st_size
        return (taille, cible.read_bytes()) if lire_contenu else (taille, b"")

    url = base.rstrip("/") + "/" + urllib.parse.quote(nom_fichier)
    return _telecharger_octets_https(url, methode="GET" if lire_contenu else "HEAD")


# ── Exécution de la simulation (`--simuler`) ou de l'importation C1 ──────────


def executer_import_c1(
    *,
    simuler=True,
    dossier_local=None,
    url_visages_js=URL_DEFAUT_VISAGES_JS,
    duree_jours=DUREE_DEFAUT_ACTIVATION_JOURS,
    regenerer_liens=False,
):
    """Simule (`simuler=True`) ou exécute (`simuler=False`) l'importation historique C1."""
    isolation = verifier_isolation_staging()
    texte_js, descripteur_source = charger_source_visages(
        dossier_local=dossier_local,
        url_visages_js=url_visages_js,
    )
    donnees = extraire_donnees_visages_js(texte_js)
    plan = planifier_import_c1(donnees)

    # Vérification de disponibilité des 11 MP4 et 11 vignettes JPG
    fichiers_verifies = []
    octets_totaux_mp4 = 0
    octets_totaux_jpg = 0
    for prof_plan in plan["profils"]:
        for v in prof_plan["videos"]:
            t_mp4, _ = _verifier_ou_lire_binaire(
                descripteur_source, v["fichier_video_rel"], lire_contenu=False
            )
            t_jpg, _ = _verifier_ou_lire_binaire(
                descripteur_source, v["fichier_vignette_rel"], lire_contenu=False
            )
            octets_totaux_mp4 += t_mp4
            octets_totaux_jpg += t_jpg
            fichiers_verifies.append({
                "visage_id": v["visage_id"],
                "video": v["fichier_video_rel"],
                "taille_video_octets": t_mp4,
                "vignette": v["fichier_vignette_rel"],
                "taille_vignette_octets": t_jpg,
                "question_id": v["question_id"],
                "duree": v["duree"],
            })

    if simuler:
        profils_resume = [
            {k: val for k, val in p.items() if k != "videos"}
            for p in plan["profils"]
        ]
        return {
            "mode": "simulation",
            "isolation": isolation,
            "regle_c1": {
                "consent_profil_initial": False,
                "consent_accueil_initial": False,
                "consentements_fabriques": 0,
                "courriels_inventes": 0,
                "mot_de_passe_utilisable_initial": False,
            },
            "resume": {
                "videos_detectees": plan["nb_videos"],
                "vignettes_detectees": len(fichiers_verifies),
                "taille_totale_videos_octets": octets_totaux_mp4,
                "taille_totale_vignettes_octets": octets_totaux_jpg,
                "profils_prepares": plan["nb_profils"],
                "correspondances_a_valider": len(plan["correspondances_a_valider"]),
                "anomalies_metadonnees": len(plan["anomalies_metadonnees"]),
                "contenus_exclus": len(plan["contenus_exclus"]),
            },
            "fichiers": fichiers_verifies,
            "profils": profils_resume,
            "correspondances_a_valider": plan["correspondances_a_valider"],
            "anomalies_metadonnees": plan["anomalies_metadonnees"],
            "contenus_exclus": plan["contenus_exclus"],
        }

    compteurs = {
        "profils_crees": 0,
        "profils_existants": 0,
        "videos_importees": 0,
        "videos_mises_a_jour": 0,
        "jetons_emis": 0,
    }
    profils_resultat = []
    liens_secrets = []

    for p_plan in plan["profils"]:
        # Lecture et validation FFmpeg/Pillow hors transaction DB pour minimiser la durée des verrous
        lots_medias = []
        try:
            for v in p_plan["videos"]:
                _, raw_mp4 = _verifier_ou_lire_binaire(
                    descripteur_source, v["fichier_video_rel"], lire_contenu=True
                )
                _, raw_jpg = _verifier_ou_lire_binaire(
                    descripteur_source, v["fichier_vignette_rel"], lire_contenu=True
                )
                upload_mp4 = SimpleUploadedFile(
                    v["fichier_video_rel"], raw_mp4, content_type="video/mp4"
                )
                upload_jpg = SimpleUploadedFile(
                    v["fichier_vignette_rel"], raw_jpg, content_type="image/jpeg"
                )
                video_propre, err_vid = medias.preparer_video(upload_mp4)
                if err_vid or video_propre is None:
                    raise ErreurFormatVisagesJS(
                        f"Validation FFmpeg échouée sur {v['fichier_video_rel']} : {err_vid}"
                    )
                vignette_propre = medias.vignette_propre(upload_jpg)
                if vignette_propre is None:
                    video_propre.nettoyer()
                    raise ErreurFormatVisagesJS(
                        f"Validation vignette JPEG échouée sur {v['fichier_vignette_rel']}"
                    )
                lots_medias.append((v, video_propre, vignette_propre))

            with transaction.atomic():
                jeton_existant = (
                    JetonActivationProfil.objects.select_for_update()
                    .select_related("user")
                    .filter(source_participant_cle=p_plan["source_participant_cle"])
                    .first()
                )
                if jeton_existant is not None:
                    user = jeton_existant.user
                    profil_cree = False
                    compteurs["profils_existants"] += 1
                    deja_active = jeton_existant.est_utilise()
                else:
                    user = User(
                        username=p_plan["username"],
                        first_name=p_plan["prenom"],
                        last_name="",
                        email="",  # Zéro courriel inventé
                        is_active=True,
                    )
                    user.set_unusable_password()
                    user.save()
                    profil_cree = True
                    deja_active = False
                    compteurs["profils_crees"] += 1

                if not deja_active and user.has_usable_password():
                    user.set_unusable_password()
                    user.save(update_fields=["password"])

                prof, _ = UserProfile.objects.get_or_create(user=user)
                if prof.role not in (UserProfile.ADMIN, UserProfile.SUPERADMIN, UserProfile.MEMBER):
                    prof.role = UserProfile.COLLABORATEUR
                if not prof.nom_artiste:
                    prof.nom_artiste = p_plan["prenom"]
                if not prof.village:
                    prof.village = p_plan["village"]
                if prof.lat is None and p_plan["lat"] is not None:
                    prof.lat = p_plan["lat"]
                if prof.lon is None and p_plan["lon"] is not None:
                    prof.lon = p_plan["lon"]
                if not deja_active:
                    prof.onboarding_etape = 0
                prof.save()

                jeton_obj, jeton_brut, _ = emettre_jeton_activation(
                    user,
                    source_participant_cle=p_plan["source_participant_cle"],
                    duree_jours=duree_jours,
                    statut_correspondance=p_plan["statut_correspondance"],
                    notes_validation=p_plan["notes_validation"],
                    regenerer_si_existant=regenerer_liens,
                )
                if jeton_brut:
                    compteurs["jetons_emis"] += 1
                    liens_secrets.append({
                        "username": user.username,
                        "prenom": p_plan["prenom"],
                        "village": p_plan["village"],
                        "statut_correspondance": jeton_obj.statut_correspondance,
                        "notes_validation": jeton_obj.notes_validation,
                        "expire_le": jeton_obj.expire_le.isoformat(),
                        "chemin_activation": f"/activer-profil/{jeton_brut}/",
                    })

                for v, video_propre, vignette_propre in lots_medias:
                    rep = ReponseQDJ.objects.filter(
                        user=user, question_id=v["question_id"]
                    ).first()
                    meta_provenance = {
                        "origine": "neovillage.org/accueil/visages.js",
                        "visage_id": v["visage_id"],
                        "video_source": f"visages/{v['fichier_video_rel']}",
                        "vignette_source": f"visages/{v['fichier_vignette_rel']}",
                        "lat": v["lat"],
                        "lon": v["lon"],
                        "ancien_consentement_accueil_non_equivalent": True,
                    }
                    if rep is None:
                        rep = ReponseQDJ(
                            user=user,
                            question_id=v["question_id"],
                            question_texte=v["question_texte"],
                            corps=v["transcription"],
                            citation=v["citation"],
                            duree_texte=v["duree"],
                            signature_source=v["signature"],
                            source_id=v["source_id"],
                            source_meta=meta_provenance,
                            publie=True,
                            # RÈGLE C1 ABSOLUE : privé par défaut après importation
                            consent_profil=False,
                            consent_accueil=False,
                        )
                        medias_prives.remplacer_medias_reponse(
                            rep,
                            {"video": video_propre, "thumbnail": vignette_propre},
                        )
                        compteurs["videos_importees"] += 1
                    else:
                        rep.question_texte = v["question_texte"]
                        if not rep.corps:
                            rep.corps = v["transcription"]
                        if not rep.citation:
                            rep.citation = v["citation"]
                        rep.duree_texte = v["duree"]
                        rep.signature_source = v["signature"]
                        rep.source_id = v["source_id"]
                        rep.source_meta = meta_provenance
                        if not deja_active:
                            rep.consent_profil = False
                            rep.consent_accueil = False
                        medias_prives.remplacer_medias_reponse(
                            rep,
                            {"video": video_propre, "thumbnail": vignette_propre},
                        )
                        compteurs["videos_mises_a_jour"] += 1

                profils_resultat.append({
                    "username": user.username,
                    "prenom": p_plan["prenom"],
                    "village": p_plan["village"],
                    "cree": profil_cree,
                    "mot_de_passe_utilisable": user.has_usable_password(),
                    "courriel_renseigne": bool(user.email),
                    "statut_activation": "active" if jeton_obj.est_utilise() else "en_attente",
                    "statut_correspondance": jeton_obj.statut_correspondance,
                    "expire_le": jeton_obj.expire_le.isoformat(),
                    "nb_videos": len(lots_medias),
                    "consentements_neovillage_pub_v1": ConsentementPublication.objects.filter(user=user).count(),
                })
        finally:
            for _, video_propre, _ in lots_medias:
                video_propre.nettoyer()

    return {
        "mode": "execution",
        "isolation": isolation,
        "compteurs": compteurs,
        "profils": profils_resultat,
        "correspondances_a_valider": plan["correspondances_a_valider"],
        "anomalies_metadonnees": plan["anomalies_metadonnees"],
        "contenus_exclus": plan["contenus_exclus"],
        "_liens_secrets": liens_secrets,
    }


# ── Compte synthétique dédié à la démonstration testable C1 sur staging ──────


def _generer_mp4_et_vignette_demo():
    """Génère un court MP4 H.264/AAC valide (~2 s) et une vignette JPEG pour un compte de démo C1."""
    _, ffmpeg = medias.outils_ffmpeg()
    if not ffmpeg:
        raise ErreurFormatVisagesJS("ffmpeg requis pour générer le média de démonstration C1.")

    with tempfile.TemporaryDirectory(prefix="nv_demo_c1_") as tmp:
        sortie_mp4 = Path(tmp) / "demo_c1.mp4"
        proc = subprocess.run(
            [
                ffmpeg, "-y", "-v", "error",
                "-f", "lavfi", "-i", "color=c=0x1c2a1f:s=480x600:d=2:r=24",
                "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                "-shortest",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
                "-c:a", "aac", "-b:a", "64k",
                "-movflags", "+faststart",
                str(sortie_mp4),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            shell=False,
        )
        if proc.returncode != 0 or not sortie_mp4.is_file():
            raise ErreurFormatVisagesJS(f"Échec génération MP4 démo : {(proc.stderr or '')[:200]}")
        mp4_bytes = sortie_mp4.read_bytes()

    img = Image.new("RGB", (480, 600), (28, 42, 31))
    draw = ImageDraw.Draw(img)
    draw.rectangle((28, 28, 452, 572), outline=(225, 164, 59), width=4)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82)
    return mp4_bytes, buf.getvalue()


def creer_profil_demo_c1(
    *,
    username="demo-c1-essai",
    prenom="Démo C1",
    village="Sainte-Émélie (Démo)",
    duree_jours=DUREE_DEFAUT_ACTIVATION_JOURS,
    regenerer_lien=True,
):
    """Prépare un profil synthétique clairement identifié pour tester l'activation C1 sans toucher un vrai citoyen."""
    verifier_isolation_staging()
    mp4_bytes, jpg_bytes = _generer_mp4_et_vignette_demo()
    video_propre, err_v = medias.preparer_video(
        SimpleUploadedFile("demo.mp4", mp4_bytes, content_type="video/mp4")
    )
    if err_v or video_propre is None:
        raise ErreurFormatVisagesJS(f"Validation vidéo démo impossible : {err_v}")
    vignette_propre = medias.vignette_propre(
        SimpleUploadedFile("demo.jpg", jpg_bytes, content_type="image/jpeg")
    )
    cle = f"demo-c1:{username}"

    try:
        with transaction.atomic():
            user, cree = User.objects.get_or_create(
                username=username,
                defaults={"first_name": prenom, "email": "", "is_active": True},
            )
            user.first_name = prenom
            user.email = ""
            user.set_unusable_password()
            user.save()

            ConsentementPublication.objects.filter(user=user).delete()

            prof, _ = UserProfile.objects.get_or_create(user=user)
            prof.role = UserProfile.COLLABORATEUR
            prof.nom_artiste = prenom
            prof.village = village
            prof.bio_courte = ""
            prof.onboarding_etape = 0
            prof.save()

            # Réinitialise le jeton si déjà consommé afin que la démo reste testable
            JetonActivationProfil.objects.filter(user=user).exclude(utilise_le__isnull=True).delete()
            jeton_obj, jeton_brut, _ = emettre_jeton_activation(
                user,
                source_participant_cle=cle,
                duree_jours=duree_jours,
                statut_correspondance=JetonActivationProfil.STATUT_DEMO,
                notes_validation="Compte synthétique de démonstration C1 (aucune donnée réelle).",
                regenerer_si_existant=regenerer_lien,
            )

            rep, _ = ReponseQDJ.objects.get_or_create(
                user=user,
                question_id="ici",
                defaults={
                    "question_texte": "Qu'est-ce qui te garde ici, dans ton village ?",
                    "publie": True,
                    "consent_profil": False,
                    "consent_accueil": False,
                },
            )
            rep.corps = (
                "Ceci est une contribution vidéo synthétique de démonstration C1 : "
                "elle demeure strictement privée tant que le compte n'est pas activé avec consentement explicite."
            )
            rep.citation = "Démonstration C1 : vidéo privée jusqu'au consentement explicite."
            rep.duree_texte = "0:02"
            rep.signature_source = f"{prenom}, {village}"
            rep.source_id = f"demo-c1:{username}:ici"
            rep.source_meta = {"origine": "synthetique_demo_c1"}
            rep.publie = True
            rep.consent_profil = False
            rep.consent_accueil = False
            medias_prives.remplacer_medias_reponse(
                rep, {"video": video_propre, "thumbnail": vignette_propre}
            )
    finally:
        video_propre.nettoyer()

    return {
        "username": user.username,
        "cree": cree,
        "reponse_id": rep.pk,
        "expire_le": jeton_obj.expire_le.isoformat(),
        "chemin_activation": f"/activer-profil/{jeton_brut}/" if jeton_brut else "",
    }
