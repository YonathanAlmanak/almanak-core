"""La Toile du Néovillage — mots-clés émergents, reconnaissance mutuelle & intelligence collective.

Rassemble les fils tissés par les membres :
- les passions, spécialités et savoir-faire partagés sur les portraits ;
- les témoignages de confiance (`Vouch`) déposés par les pionniers (mots, vocaux, vidéos, mots-clés) ;
- les liens « ✦ Moi aussi ! » entre voisins qui se reconnaissent dans leurs passions.
"""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import timedelta
from urllib.parse import quote

from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .inscription import nom_public_utilisateur
from .models import JetonActivationProfil, Notification, ReponseQDJ, UserProfile, Vouch

QUALITES_RECONNAISSANCE = [
    "Sagesse",
    "Humour",
    "Bâtisseur",
    "Entraide",
    "Créativité",
    "Écoute",
    "Lumineux",
    "Courage",
]

LIENS_RECONNAISSANCE = [
    "Voisin·e de village",
    "Ami·e de longue date",
    "Rencontré·e en vrai",
    "Projet commun",
    "Famille / proche",
]


def cle_mot_cle(texte: str) -> str:
    """Clé canonique sans accents ni casse pour fusionner les variantes d'un mot-clé."""
    decomp = unicodedata.normalize("NFD", (texte or "").strip().lower())
    sans = "".join(ch for ch in decomp if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]+", "", sans)


def normaliser_mot_cle(texte: str) -> str:
    """Nettoie un mot-clé (max 34 car., sans dièse ni ponctuation parasite)."""
    propre = re.sub(r"[#<>\"'`]+", "", (texte or "")).strip(" ,.;:!?•-–—\t\r\n")
    propre = re.sub(r"\s+", " ", propre)
    if not propre:
        return ""
    if len(propre) > 34:
        propre = propre[:34].rsplit(" ", 1)[0].strip() or propre[:34].strip()
    if propre == propre.lower():
        propre = propre[0].upper() + propre[1:]
    return propre


def parser_mots_cles(brut, *, max_items: int = 5) -> list[str]:
    """Accepte une liste Python, une chaîne JSON ou une chaîne séparée par virgules."""
    if not brut:
        return []
    candidats = []
    if isinstance(brut, (list, tuple)):
        candidats = [str(x) for x in brut]
    elif isinstance(brut, str):
        s = brut.strip()
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    candidats = [str(x) for x in parsed]
                else:
                    candidats = [s]
            except (ValueError, TypeError):
                candidats = re.split(r"[,;\n]+", s)
        else:
            candidats = re.split(r"[,;\n]+", s)
    resultat = []
    vus = set()
    for item in candidats:
        propre = normaliser_mot_cle(item)
        cle = cle_mot_cle(propre)
        if not cle or len(cle) < 2 or cle in vus:
            continue
        vus.add(cle)
        resultat.append(propre)
        if len(resultat) >= max_items:
            break
    return resultat


def decouper_passions_profil(profile: UserProfile, *, inclure_specialites: bool = False, max_items: int = 12) -> list[str]:
    """Extrait la liste propre des passions (et éventuellement spécialités) d'un profil."""
    morceaux = []
    if profile.passions:
        morceaux.extend(re.split(r"[,;\n•]+", profile.passions))
    if inclure_specialites:
        if profile.specialites:
            morceaux.extend(re.split(r"[,;\n•]+", profile.specialites))
        if profile.peut_enseigner:
            morceaux.extend(re.split(r"[,;\n•]+", profile.peut_enseigner))
    vus = set()
    tags = []
    for m in morceaux:
        propre = normaliser_mot_cle(m)
        cle = cle_mot_cle(propre)
        if not cle or len(cle) < 2 or cle in vus:
            continue
        vus.add(cle)
        tags.append(propre)
        if len(tags) >= max_items:
            break
    return tags


def meilleure_photo_profil(request, profile: UserProfile, *, vignette_video: str = "") -> tuple[str, bool]:
    """Retourne `(url_photo, a_vrai_visage)` en privilégiant toujours une photo humaine significative."""
    if profile.photo:
        url = profile.photo.url
        return (request.build_absolute_uri(url) if request else url), True
    if profile.photo_action:
        url = profile.photo_action.url
        return (request.build_absolute_uri(url) if request else url), True
    if vignette_video:
        return vignette_video, True
    return "", False


def _vignettes_videos_par_user(request, user_ids: list[int]) -> dict[int, str]:
    if not user_ids:
        return {}
    vignettes: dict[int, str] = {}
    for rep in (
        ReponseQDJ.objects.filter(
            user_id__in=user_ids,
            publie=True,
            consent_profil=True,
        )
        .exclude(thumbnail="")
        .order_by("-created", "-id")
    ):
        if rep.user_id not in vignettes and rep.thumbnail:
            url = rep.thumbnail.url
            vignettes[rep.user_id] = request.build_absolute_uri(url) if request else url
    return vignettes


def construire_toile(request=None, *, filtre_mot: str = "", max_mots: int = 36) -> dict:
    """Construit l'index des mots-clés émergents, les nœuds humains et les liens de la toile."""
    ids_attente_c1 = set(
        JetonActivationProfil.objects.filter(utilise_le__isnull=True).values_list("user_id", flat=True)
    )
    profils = list(
        UserProfile.objects.filter(user__is_active=True)
        .exclude(user_id__in=ids_attente_c1)
        .exclude(user__username__istartswith="profiltest")
        .select_related("user")
        .order_by("-user__date_joined", "-id")
    )
    user_ids = [p.user_id for p in profils]
    actifs_par_id = {p.user_id: p for p in profils}
    vignettes = _vignettes_videos_par_user(request, user_ids)

    vouches = list(
        Vouch.objects.filter(source_id__in=user_ids, cible_id__in=user_ids)
        .select_related("source", "cible")
        .order_by("-created")
    )
    vouches_recus_par_id: dict[int, list[Vouch]] = {}
    nb_garants_par_id: dict[int, int] = {}
    for v in vouches:
        nb_garants_par_id[v.cible_id] = nb_garants_par_id.get(v.cible_id, 0) + 1
        if not v.masque_par_cible:
            vouches_recus_par_id.setdefault(v.cible_id, []).append(v)

    seuil_nouveau = timezone.now() - timedelta(days=30)
    seuil_initiation = UserProfile.SEUIL_VOUCHES_INITIATION

    # Agrégation des mots-clés : cle -> {label, membres: set(user_id), reconnaissances: int}
    index_mots: dict[str, dict] = {}
    membres_data: list[dict] = []
    cles_par_user: dict[int, set[str]] = {}

    for p in profils:
        u = p.user
        nom = nom_public_utilisateur(u)
        photo_url, a_vrai_visage = meilleure_photo_profil(request, p, vignette_video=vignettes.get(u.pk, ""))
        nb_garants = nb_garants_par_id.get(u.pk, 0)
        en_regle = (not p.is_collaborateur()) or (nb_garants >= seuil_initiation)
        est_nouveau = (u.date_joined >= seuil_nouveau) or (p.is_collaborateur() and nb_garants < seuil_initiation)

        mots_profil = decouper_passions_profil(p, inclure_specialites=True, max_items=12)
        mots_reconnus: list[str] = []
        for v in vouches_recus_par_id.get(u.pk, []):
            for mk in parser_mots_cles(v.mots_cles, max_items=5):
                mots_reconnus.append(mk)

        cles_user: set[str] = set()
        labels_user: list[str] = []
        vus_user: set[str] = set()

        for mk in mots_profil:
            c = cle_mot_cle(mk)
            if not c:
                continue
            cles_user.add(c)
            if c not in vus_user:
                vus_user.add(c)
                labels_user.append(mk)
            entree = index_mots.setdefault(c, {"cle": c, "label": mk, "membres": set(), "reconnaissances": 0})
            entree["membres"].add(u.pk)

        for mk in mots_reconnus:
            c = cle_mot_cle(mk)
            if not c:
                continue
            cles_user.add(c)
            if c not in vus_user:
                vus_user.add(c)
                labels_user.append(mk)
            entree = index_mots.setdefault(c, {"cle": c, "label": mk, "membres": set(), "reconnaissances": 0})
            entree["membres"].add(u.pk)
            entree["reconnaissances"] += 1

        cles_par_user[u.pk] = cles_user
        membres_data.append({
            "id": u.pk,
            "username": u.username,
            "nom": nom,
            "initiale": (nom[:1] or "N").upper(),
            "village": p.village or "",
            "bio": (p.bio_courte or "")[:140],
            "photo": photo_url,
            "a_vrai_visage": a_vrai_visage,
            "url": f"/p/{u.username}/",
            "nb_garants": nb_garants,
            "seuil_garants": seuil_initiation,
            "en_regle": en_regle,
            "est_nouveau": est_nouveau,
            "statut": "collaborateur" if p.is_collaborateur() else "pionnier",
            "mots_cles": labels_user[:8],
            "mots_reconnus": list(dict.fromkeys(mots_reconnus))[:5],
            "_cles": cles_user,
        })

    # Tri du nuage de mots-clés
    mots_tries = sorted(
        index_mots.values(),
        key=lambda item: (-len(item["membres"]), -item["reconnaissances"], item["label"].lower()),
    )[:max_mots]
    nuage = [
        {
            "cle": item["cle"],
            "label": item["label"],
            "nb_membres": len(item["membres"]),
            "nb_reconnaissances": item["reconnaissances"],
            "url": f"/toile/?mot={quote(item['label'])}",
        }
        for item in mots_tries
    ]

    # Filtrage optionnel par mot-clé
    filtre_cle = cle_mot_cle(filtre_mot)
    filtre_label = ""
    if filtre_cle and filtre_cle in index_mots:
        filtre_label = index_mots[filtre_cle]["label"]
        membres_filtres = [m for m in membres_data if filtre_cle in m["_cles"]]
    elif filtre_cle:
        filtre_label = normaliser_mot_cle(filtre_mot)
        membres_filtres = [
            m for m in membres_data
            if any(filtre_cle in c for c in m["_cles"])
        ]
    else:
        membres_filtres = membres_data

    # Tri des membres affichés : vraies photos d'abord, puis plus de liens/mots-clés
    membres_filtres.sort(
        key=lambda m: (
            0 if m["a_vrai_visage"] else 1,
            -(m["nb_garants"] + len(m["mots_cles"])),
            m["nom"].lower(),
        )
    )

    # Sous-ensemble pour le graphe visuel (max 36 nœuds pour rester fluide et lisible)
    noeuds_graphe = membres_filtres[:36]
    ids_graphe = {m["id"] for m in noeuds_graphe}

    liens_vouch = []
    paires_vouch = set()
    for v in vouches:
        if v.source_id in ids_graphe and v.cible_id in ids_graphe:
            paire = tuple(sorted((v.source_id, v.cible_id)))
            paires_vouch.add(paire)
            liens_vouch.append({
                "source": actifs_par_id[v.source_id].user.username,
                "target": actifs_par_id[v.cible_id].user.username,
                "type": "vouch",
                "label": v.lien or "Garant de confiance",
            })

    liens_passion = []
    if len(noeuds_graphe) >= 2:
        for i, m1 in enumerate(noeuds_graphe):
            c1 = m1["_cles"]
            if not c1:
                continue
            for m2 in noeuds_graphe[i + 1:]:
                communs = c1 & m2["_cles"]
                if not communs:
                    continue
                paire = tuple(sorted((m1["id"], m2["id"])))
                if paire in paires_vouch:
                    continue
                premier_cle = sorted(communs)[0]
                label_commun = index_mots.get(premier_cle, {}).get("label", premier_cle)
                liens_passion.append({
                    "source": m1["username"],
                    "target": m2["username"],
                    "type": "passion",
                    "label": label_commun,
                    "poids": len(communs),
                })
        liens_passion.sort(key=lambda l: -l["poids"])
        liens_passion = liens_passion[:45]

    # Nettoyer les champs internes `_cles`
    membres_propres = [
        {k: v for k, v in m.items() if not k.startswith("_")}
        for m in membres_filtres
    ]
    noeuds_propres = [
        {k: v for k, v in m.items() if not k.startswith("_")}
        for m in noeuds_graphe
    ]

    return {
        "filtre_mot": filtre_label,
        "filtre_cle": filtre_cle,
        "nuage": nuage,
        "membres": membres_propres,
        "graphe": {
            "noeuds": noeuds_propres,
            "liens": liens_vouch + liens_passion,
        },
        "stats": {
            "nb_membres": len(membres_data),
            "nb_mots_cles": len(index_mots),
            "nb_liens_confiance": len(vouches),
            "nb_en_regle": sum(1 for m in membres_data if m["en_regle"]),
        },
    }


def stats_tisseur_pionnier(user, request=None) -> dict | None:
    """Statistiques ludiques & bienveillantes de Tisseur de toile pour un pionnier connecté."""
    if not user or not getattr(user, "is_authenticated", False):
        return None
    profil = UserProfile.objects.filter(user=user).first()
    if not profil or profil.is_collaborateur():
        return None

    mes_vouches = list(Vouch.objects.filter(source=user))
    ids_deja_reconnus = {v.cible_id for v in mes_vouches}
    nb_reconnus = len(mes_vouches)
    nb_temoignages = sum(1 for v in mes_vouches if v.message or v.audio or v.video)
    mots_tisses = set()
    for v in mes_vouches:
        for mk in parser_mots_cles(v.mots_cles, max_items=5):
            mots_tisses.add(cle_mot_cle(mk))

    if nb_reconnus >= 6:
        palier = "Gardien de la toile"
    elif nb_reconnus >= 3:
        palier = "Pilier du village"
    elif nb_reconnus >= 1:
        palier = "Tisseur de liens"
    else:
        palier = "Premier fil à tisser"

    # Chercher les nouveaux arrivants à accueillir (priorité < 6 garants, pas encore reconnus)
    ids_attente_c1 = set(
        JetonActivationProfil.objects.filter(utilise_le__isnull=True).values_list("user_id", flat=True)
    )
    seuil_initiation = UserProfile.SEUIL_VOUCHES_INITIATION
    seuil_nouveau = timezone.now() - timedelta(days=45)
    candidats = list(
        UserProfile.objects.filter(user__is_active=True)
        .exclude(user_id=user.pk)
        .exclude(user_id__in=ids_deja_reconnus)
        .exclude(user_id__in=ids_attente_c1)
        .select_related("user")
        .order_by("-user__date_joined")[:60]
    )
    garants_map: dict[int, int] = {}
    if candidats:
        for cid in Vouch.objects.filter(cible_id__in=[c.user_id for c in candidats]).values_list("cible_id", flat=True):
            garants_map[cid] = garants_map.get(cid, 0) + 1

    mes_passions_cles = {cle_mot_cle(t) for t in decouper_passions_profil(profil, inclure_specialites=True)}
    mon_village = (profil.village or "").strip().lower()

    a_accueillir = []
    for c in candidats:
        nb_g = garants_map.get(c.user_id, 0)
        if nb_g >= seuil_initiation and c.user.date_joined < seuil_nouveau:
            continue
        score = 0
        raisons = []
        if c.photo or c.photo_action:
            score += 3
        if nb_g < seuil_initiation:
            score += 4
        if mon_village and (c.village or "").strip().lower() == mon_village:
            score += 4
            raisons.append(f"même village ({c.village})")
        passions_c = decouper_passions_profil(c, inclure_specialites=True, max_items=6)
        for pt in passions_c:
            if cle_mot_cle(pt) in mes_passions_cles:
                score += 5
                raisons.append(f"aime aussi {pt}")
                break
        if not raisons and nb_g < seuil_initiation:
            raisons.append(f"{nb_g}/{seuil_initiation} garants")
        a_accueillir.append((score, nb_g, c, raisons[0] if raisons else "nouveau visage"))

    a_accueillir.sort(key=lambda item: (-item[0], item[1], -item[2].user_id))
    prochain = None
    if a_accueillir:
        _, nb_g, c, raison = a_accueillir[0]
        photo_url, _ = meilleure_photo_profil(request, c)
        prochain = {
            "username": c.user.username,
            "nom": nom_public_utilisateur(c.user),
            "village": c.village or "",
            "photo": photo_url,
            "nb_garants": nb_g,
            "seuil_garants": seuil_initiation,
            "raison": raison,
            "url": f"/p/{c.user.username}/#reconnaitre",
        }

    return {
        "palier": palier,
        "nb_reconnus": nb_reconnus,
        "nb_temoignages": nb_temoignages,
        "nb_mots_cles": len(mots_tisses),
        "nb_a_accueillir": len(a_accueillir),
        "prochain_visage": prochain,
    }


def trouver_voisins_par_mots_cles(user, mots: list[str], *, max_voisins: int = 3) -> list[dict]:
    """Helper d'intelligence collective lu par Alma pour repérer les voisins liés à des mots-clés."""
    cles_cibles = {cle_mot_cle(m) for m in (mots or []) if cle_mot_cle(m)}
    if not cles_cibles:
        return []
    toile = construire_toile(None, max_mots=80)
    matches = []
    for m in toile["membres"]:
        if user and m["id"] == user.pk:
            continue
        mots_m = {cle_mot_cle(t): t for t in m["mots_cles"]}
        communs = [mots_m[c] for c in cles_cibles if c in mots_m]
        if communs:
            matches.append((len(communs), m["a_vrai_visage"], m, communs[0]))
    matches.sort(key=lambda x: (-x[0], not x[1], x[2]["nom"].lower()))
    return [
        {
            "username": m["username"],
            "nom": m["nom"],
            "village": m["village"],
            "mot_commun": mot,
            "url": m["url"],
        }
        for _, _, m, mot in matches[:max_voisins]
    ]


@never_cache
def api_toile(request):
    """Flux JSON souverain de la toile des mots-clés et liens du Néovillage."""
    mot = request.GET.get("mot", "").strip()
    data = construire_toile(request, filtre_mot=mot)
    resp = JsonResponse(data, json_dumps_params={"ensure_ascii": False})
    resp["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


def toile_page(request):
    """Page interactive « La toile du Néovillage » : nuage vivant de mots-clés + graphe des liens."""
    mot = request.GET.get("mot", "").strip()
    data = construire_toile(request, filtre_mot=mot)
    tisseur = stats_tisseur_pionnier(request.user, request=request)
    mon_profil = UserProfile.objects.filter(user=request.user).first() if request.user.is_authenticated else None
    est_pionnier = bool(mon_profil and not mon_profil.is_collaborateur())
    return render(
        request,
        "toile.html",
        {
            "toile": data,
            "graphe_json": json.dumps(data["graphe"], ensure_ascii=False),
            "tisseur": tisseur,
            "est_pionnier": est_pionnier,
            "mot_actif": data["filtre_mot"],
        },
    )


@login_required
@require_POST
def api_passion_moi_aussi(request):
    """Se reconnaître dans la passion d'un voisin (« ✦ Moi aussi ! »)."""
    passion_brut = ""
    cible_username = ""
    if request.content_type and "application/json" in request.content_type:
        try:
            body = json.loads(request.body.decode("utf-8") or "{}")
            passion_brut = str(body.get("passion") or body.get("mot") or "")
            cible_username = str(body.get("cible") or "")
        except (ValueError, UnicodeDecodeError):
            pass
    else:
        passion_brut = request.POST.get("passion") or request.POST.get("mot") or ""
        cible_username = request.POST.get("cible") or ""

    passion = normaliser_mot_cle(passion_brut)
    cle = cle_mot_cle(passion)
    if not cle or len(cle) < 2:
        return JsonResponse({"erreur": "Précise un mot-clé valide."}, status=400)

    mon_profil, _ = UserProfile.objects.get_or_create(user=request.user)
    existantes = decouper_passions_profil(mon_profil, inclure_specialites=False, max_items=30)
    cles_existantes = {cle_mot_cle(t) for t in existantes}
    ajoutee = False
    if cle not in cles_existantes:
        existantes.append(passion)
        mon_profil.passions = ", ".join(existantes)
        mon_profil.save(update_fields=["passions"])
        ajoutee = True

    # Notifier le voisin chez qui on a cliqué « Moi aussi ! » (dédupliqué)
    if cible_username and cible_username != request.user.username:
        cible = User.objects.filter(username=cible_username, is_active=True).first()
        if cible:
            nom_moi = nom_public_utilisateur(request.user)
            texte = f"{nom_moi} se reconnaît aussi dans ta passion « {passion} » !"
            lien = f"/p/{request.user.username}/"
            if not Notification.objects.filter(
                user=cible,
                type=Notification.PASSION_COMMUNE,
                texte=texte,
            ).exists():
                Notification.objects.create(
                    user=cible,
                    type=Notification.PASSION_COMMUNE,
                    texte=texte[:255],
                    lien=lien,
                )

    toile = construire_toile(None, filtre_mot=passion)
    return JsonResponse({
        "ok": True,
        "ajoutee": ajoutee,
        "passion": passion,
        "nb_voisins": len(toile["membres"]),
        "lien_toile": f"/toile/?mot={quote(passion)}",
    })
