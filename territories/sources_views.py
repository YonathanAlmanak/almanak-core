"""Console Super Admin des sources de veille (/super-admin/sources/) & API publique /api/catalogue/.

Permet au superadmin d'ajouter, mettre en pause, catégoriser, synchroniser ou supprimer des sources
YouTube, Substack, podcasts et RSS sans passer par l'IA ni par un terminal, et alimente directement
les carrousels de neovillage.org via /api/catalogue/.
"""

from __future__ import annotations

from django.contrib import messages as flash
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from profiles.super_admin import _contexte_commun, journaliser_action_admin, superadmin_requis

from .models import ContenuVeille, PublicationMur, SourceVeille
from .veille_sources import (
    ErreurUrlInterdite,
    PLATEFORMES_VALIDES,
    STATUTS_VALIDES,
    TYPES_VALIDES,
    detecter_plateforme,
    importer_sources_defaut,
    inspecter_source,
    nettoyer_themes,
    normaliser_url,
    synchroniser_source,
    verifier_url_publique,
)

ICONES_PLATEFORME = {
    SourceVeille.YOUTUBE: "🎬",
    SourceVeille.SUBSTACK: "📝",
    SourceVeille.PODCAST: "🎙️",
    SourceVeille.RSS: "📰",
}


@superadmin_requis
def super_admin_sources(request):
    """Page principale Super Admin : gestion autonome des sources et approbation des contenus."""
    ctx = _contexte_commun(request, "sources")
    sources = list(
        SourceVeille.objects.annotate(
            nb_publies=Count("contenus", filter=Q(contenus__etat=ContenuVeille.PUBLIE)),
            nb_attente=Count("contenus", filter=Q(contenus__etat=ContenuVeille.EN_ATTENTE)),
        ).order_by("-actif", "statut", "nom")
    )
    for s in sources:
        s.icone = ICONES_PLATEFORME.get(s.plateforme, "🔗")

    en_attente = list(
        ContenuVeille.objects.filter(etat=ContenuVeille.EN_ATTENTE, source__actif=True)
        .select_related("source")
        .order_by("-date_publication", "-cree_le")[:40]
    )
    recents_publies = list(
        ContenuVeille.objects.filter(etat=ContenuVeille.PUBLIE, source__actif=True)
        .select_related("source")
        .order_by("-date_publication", "-cree_le")[:24]
    )
    mur_a_approuver = list(
        PublicationMur.objects.filter(
            propose_neovillage=True, statut_editorial=PublicationMur.EN_ATTENTE
        )
        .select_related("auteur", "auteur__profile")
        .order_by("-cree_le")[:25]
    )

    ctx.update({
        "sources": sources,
        "en_attente": en_attente,
        "mur_a_approuver": mur_a_approuver,
        "recents_publies": recents_publies,
        "nb_sources_actives": sum(1 for s in sources if s.actif),
        "nb_total_publies": ContenuVeille.objects.filter(etat=ContenuVeille.PUBLIE, source__actif=True).count(),
        "themes_choix": SourceVeille.THEMES_CHOIX,
        "statuts_choix": SourceVeille.STATUTS,
        "types_choix": SourceVeille.TYPES_CONTENU,
        "plateformes_choix": SourceVeille.PLATEFORMES,
    })
    return render(request, "super_admin/sources.html", ctx)


@superadmin_requis
@require_POST
def super_admin_source_ajouter(request):
    """Ajoute une nouvelle source (YouTube, Substack, podcast ou RSS) et lance sa 1re sync."""
    url_brut = (request.POST.get("url") or "").strip()
    nom_saisi = (request.POST.get("nom") or "").strip()[:160]
    statut = (request.POST.get("statut") or SourceVeille.RESEAU).strip()
    plateforme_forcee = (request.POST.get("plateforme") or "").strip()
    type_force = (request.POST.get("type_force") or "").strip()
    themes = nettoyer_themes(request.POST.getlist("themes"))
    auto_publier = request.POST.get("auto_publier") == "1"
    note = (request.POST.get("note") or "").strip()[:300]
    try:
        max_elements = max(1, min(int(request.POST.get("max_elements") or 6), 25))
    except ValueError:
        max_elements = 6

    if statut not in STATUTS_VALIDES:
        statut = SourceVeille.RESEAU
    if type_force not in TYPES_VALIDES:
        type_force = ""

    if not url_brut:
        flash.error(request, "Colle d'abord l'adresse URL de la chaîne, du Substack ou du flux RSS.")
        return redirect("/super-admin/sources/")

    try:
        if nom_saisi:
            plat = plateforme_forcee if plateforme_forcee in PLATEFORMES_VALIDES else detecter_plateforme(url_brut)
            url_norm = normaliser_url(url_brut, plat)
            verifier_url_publique(url_norm)
            info = {"url": url_norm, "nom": nom_saisi, "plateforme": plat}
        else:
            info = inspecter_source(url_brut, plateforme_forcee=plateforme_forcee or None)
    except ErreurUrlInterdite as exc:
        flash.error(request, f"URL refusée : {exc}")
        return redirect("/super-admin/sources/")
    except Exception as exc:
        flash.error(request, f"Impossible de lire cette source : {str(exc)[:180]}")
        return redirect("/super-admin/sources/")

    if SourceVeille.objects.filter(url__iexact=info["url"]).exists():
        flash.warning(request, f"Cette source est déjà suivie : {info['url']}")
        return redirect("/super-admin/sources/")

    if not type_force and statut == SourceVeille.RESEAU and info["plateforme"] == SourceVeille.YOUTUBE:
        type_force = "reseau"

    src = SourceVeille.objects.create(
        url=info["url"],
        nom=nom_saisi or info["nom"],
        plateforme=info["plateforme"],
        statut=statut,
        type_force=type_force,
        themes=themes or ["villages"],
        auto_publier=auto_publier,
        actif=True,
        max_elements=max_elements,
        note=note,
        cree_par=request.user,
    )

    res = synchroniser_source(src)
    journaliser_action_admin(
        request,
        action="source_veille_ajout",
        resume=f"Source ajoutée : {src.nom} ({src.plateforme}, {src.statut})",
        details={"source_id": src.pk, "url": src.url, "nouveaux": res["nouveaux"]},
    )
    if res["ok"]:
        flash.success(
            request,
            f"Source « {src.nom} » ajoutée ({src.get_plateforme_display()}) — "
            f"{res['nouveaux']} contenu(s) collecté(s) sur {res['total']}.",
        )
    else:
        flash.warning(
            request,
            f"Source « {src.nom} » enregistrée, mais la 1re synchronisation a échoué : {res['erreur']}",
        )
    return redirect("/super-admin/sources/")


@superadmin_requis
@require_POST
def super_admin_source_action(request, pk: int):
    """Actions sur une source existante : synchroniser, pause/reprendre, modifier, supprimer."""
    src = get_object_or_404(SourceVeille, pk=pk)
    action = (request.POST.get("action") or "").strip()

    if action == "sync":
        res = synchroniser_source(src)
        if res["ok"]:
            flash.success(request, f"« {src.nom} » synchronisée : +{res['nouveaux']} nouveau(x) sur {res['total']}.")
        else:
            flash.error(request, f"Erreur de synchronisation pour « {src.nom} » : {res['erreur']}")
    elif action == "basculer":
        src.actif = not src.actif
        src.save(update_fields=["actif", "modifie_le"])
        etat_txt = "activée" if src.actif else "mise en pause"
        flash.success(request, f"Source « {src.nom} » {etat_txt}.")
    elif action == "modifier":
        nom = (request.POST.get("nom") or "").strip()[:160]
        statut = (request.POST.get("statut") or src.statut).strip()
        type_force = (request.POST.get("type_force") or "").strip()
        themes = nettoyer_themes(request.POST.getlist("themes"))
        auto_publier = request.POST.get("auto_publier") == "1"
        note = (request.POST.get("note") or "").strip()[:300]
        try:
            max_elements = max(1, min(int(request.POST.get("max_elements") or src.max_elements), 25))
        except ValueError:
            max_elements = src.max_elements

        if nom:
            src.nom = nom
        if statut in STATUTS_VALIDES:
            src.statut = statut
        if type_force in TYPES_VALIDES:
            src.type_force = type_force
        src.themes = themes
        src.auto_publier = auto_publier
        src.max_elements = max_elements
        src.note = note
        src.save()

        # Propager immédiatement nom, statut et thèmes aux contenus déjà collectés de cette source
        maj = {"signature": src.nom, "statut_source": src.statut, "themes": src.themes}
        if src.type_force:
            maj["type"] = src.type_force
        src.contenus.update(**maj)
        flash.success(request, f"Source « {src.nom} » mise à jour (carrousels actualisés).")
    elif action == "supprimer":
        nom = src.nom
        url = src.url
        src.delete()
        journaliser_action_admin(
            request,
            action="source_veille_suppression",
            resume=f"Source supprimée : {nom}",
            details={"url": url},
        )
        flash.success(request, f"Source « {nom} » et ses contenus collectés supprimés.")
    return redirect("/super-admin/sources/")


@superadmin_requis
@require_POST
def super_admin_sources_sync_tout(request):
    """Synchronise toutes les sources actives (ou importe les 10 sources initiales si vide)."""
    if request.POST.get("importer_defauts") == "1" or not SourceVeille.objects.exists():
        aj = importer_sources_defaut()
        if aj:
            flash.info(request, f"{aj} source(s) historique(s) importée(s).")

    sources = list(SourceVeille.objects.filter(actif=True))
    nouveaux = 0
    erreurs = 0
    for src in sources:
        res = synchroniser_source(src)
        if res["ok"]:
            nouveaux += res["nouveaux"]
        else:
            erreurs += 1
    flash.success(
        request,
        f"Synchronisation terminée : {len(sources)} source(s) vérifiée(s), "
        f"+{nouveaux} nouveau(x) contenu(s)" + (f", {erreurs} erreur(s)." if erreurs else "."),
    )
    return redirect("/super-admin/sources/")


@superadmin_requis
@require_POST
def super_admin_contenu_action(request, pk: int):
    """Publie, écarte ou remet en attente un contenu collecté en 1 clic."""
    item = get_object_or_404(ContenuVeille, pk=pk)
    action = (request.POST.get("action") or "").strip()
    nouveau_type = (request.POST.get("type") or "").strip()

    mapping = {
        "publier": ContenuVeille.PUBLIE,
        "ecarter": ContenuVeille.ECARTE,
        "attente": ContenuVeille.EN_ATTENTE,
    }
    if action in mapping:
        item.etat = mapping[action]
        champs = ["etat", "modifie_le"]
        if nouveau_type and nouveau_type in TYPES_VALIDES:
            item.type = nouveau_type
            champs.append("type")
        item.save(update_fields=champs)
        label = {"publier": "publié sur neovillage.org", "ecarter": "écarté", "attente": "remis en attente"}[action]
        flash.success(request, f"« {item.titre[:60]} » {label}.")
    return redirect("/super-admin/sources/")


@require_http_methods(["GET", "OPTIONS"])
def api_catalogue(request):
    """Catalogue JSON public des contenus publiés — CORS ouvert, cache 5 min.

    Lu en direct par neovillage.org/accueil/, /nouvelles/ et /reseau-elargi/ pour
    fusionner automatiquement les contenus collectés avec le filet statique contenus.js.
    """
    if request.method == "OPTIONS":
        resp = HttpResponse(status=204)
        resp["Access-Control-Allow-Origin"] = "*"
        resp["Access-Control-Allow-Methods"] = "GET, OPTIONS"
        return resp

    qs = (
        ContenuVeille.objects.filter(etat=ContenuVeille.PUBLIE, source__actif=True)
        .select_related("source")
        .order_by("-date_publication", "-cree_le")[:150]
    )
    items = list(qs)

    # Si une vidéo YouTube est déjà embarquée dans un Substack publié, éviter le doublon
    yt_dans_substack = {c.youtube_id for c in items if c.plateforme == SourceVeille.SUBSTACK and c.youtube_id}

    sortie = []
    for c in items:
        if c.plateforme == SourceVeille.YOUTUBE and c.youtube_id and c.youtube_id in yt_dans_substack:
            continue
        entree = {
            "source": c.plateforme,
            "type": c.type,
            "statut": c.statut_source,
            "titre": c.titre,
            "date": c.date_publication,
            "resume": c.resume,
            "lien": c.lien,
            "image": c.image or None,
            "youtube": c.youtube_id or None,
            "signature": c.signature or c.source.nom,
            "themes": c.themes if isinstance(c.themes, list) else [],
        }
        if c.audio_url:
            entree["audio"] = c.audio_url
        sortie.append(entree)

    # Inclut les publications de pionniers du Mur explicitement proposées ET approuvées pour neovillage.org
    base_url = request.build_absolute_uri("/").rstrip("/")
    mur_publies = (
        PublicationMur.objects.filter(
            propose_neovillage=True,
            statut_editorial=PublicationMur.PUBLIE_SITE,
        )
        .select_related("auteur", "auteur__profile")
        .order_by("-cree_le")[:30]
    )
    for p in mur_publies:
        prof = getattr(p.auteur, "profile", None)
        nom = (prof.nom_artiste if prof and prof.nom_artiste else (p.auteur.first_name or p.auteur.username)).strip()
        village = (prof.village.strip() if prof and prof.village else "")
        sig = f"{nom} @ {village}" if village else nom
        img = (
            f"{base_url}/mur/media/{p.pk}/"
            if p.image_relatif
            else (p.image_lien or (f"https://img.youtube.com/vi/{p.youtube_id}/hqdefault.jpg" if p.youtube_id else None))
        )
        lien = p.lien or f"{base_url}/p/{p.auteur.username}/#pub-{p.pk}"
        sortie.append({
            "source": "youtube" if p.youtube_id else "neovillage",
            "type": "entrevue" if p.type == PublicationMur.MICRO_OUVERT else "texte",
            "statut": "original",
            "titre": p.titre_affiche(),
            "date": p.cree_le.strftime("%Y-%m-%d"),
            "resume": (p.texte or "")[:240],
            "lien": lien,
            "image": img,
            "youtube": p.youtube_id or None,
            "signature": sig,
            "themes": [p.theme] if p.theme else ["villages"],
        })

    sortie.sort(key=lambda x: str(x.get("date") or ""), reverse=True)

    sources_publiques = [
        {
            "nom": s.nom,
            "plateforme": s.plateforme,
            "statut": s.statut,
            "themes": s.themes if isinstance(s.themes, list) else [],
            "url": s.url,
        }
        for s in SourceVeille.objects.filter(actif=True).order_by("statut", "nom")
    ]

    resp = JsonResponse(
        {"contenus": sortie, "sources": sources_publiques, "nb": len(sortie)},
        json_dumps_params={"ensure_ascii": False},
    )
    resp["Access-Control-Allow-Origin"] = "*"
    resp["Cache-Control"] = "public, max-age=300"
    return resp
