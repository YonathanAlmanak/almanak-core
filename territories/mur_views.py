"""Vues & logique du Mur interne des pionniers parrainés (/profil/ et /mur/).

Sécurité & confidentialité (Loi 25) :
- Accès strictement réservé aux pionniers parrainés (vouch / parrain / invitation) et admins/superadmins.
- Toute publication est interne par défaut ; l'auteur contrôle seul `visible_page_publique` et
  `propose_neovillage` (droit de retrait immédiat à tout moment).
- Les aperçus de liens passent par `verifier_url_publique()` (anti-SSRF).
- Les photos sont nettoyées via Pillow (EXIF supprimé, ≤ 1 920 px), stockées hors `/media/`
  dans `/opt/almanak/data/mur`, et servies selon la visibilité réelle de la publication.
"""

from __future__ import annotations

import html
import io
import os
import re
import uuid
from pathlib import Path
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages as flash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from PIL import Image, ImageOps, UnidentifiedImageError

from profiles.medias_prives import resoudre_chemin_sur
from profiles.models import Invitation, MessageSalon, QuestionVillage, ReponseQDJ, UserProfile, Vouch
from profiles.super_admin import journaliser_action_admin, superadmin_requis

from . import mur_voute
from .models import CommentaireMur, PublicationMur, ResonanceMur, SourceVeille, SuiviMur
from .veille_sources import (
    ErreurUrlInterdite,
    THEMES_VALIDES,
    lire_url_publique,
    nettoyer_texte,
    verifier_url_publique,
)

MAX_PHOTO_OCTETS = 8 * 1024 * 1024  # 8 Mo
MAX_PHOTO_DIM = 1920
TYPES_VALIDES = frozenset(code for code, _ in PublicationMur.TYPES)


def est_pionnier_parraine(user) -> bool:
    """True si le membre connecté est un pionnier parrainé/vouché (ou admin/superadmin)."""
    if not user or not getattr(user, "is_authenticated", False) or not user.is_active:
        return False
    if user.is_superuser:
        return True
    profile = UserProfile.objects.filter(user=user).only("role", "parrain_id").first()
    if not profile:
        return False
    if profile.is_superadmin() or profile.is_admin():
        return True
    if profile.is_collaborateur():
        return False
    # Pionnier (`member`) : doit être parrainé (parrain explicite, Vouch reçu, ou invitation nominative)
    if profile.parrain_id:
        return True
    if Vouch.objects.filter(cible_id=user.id).exists():
        return True
    if Invitation.objects.filter(utilisee_par_id=user.id).exists():
        return True
    return False


def racine_medias_mur() -> Path:
    custom = getattr(settings, "MUR_MEDIA_ROOT", None) or os.environ.get("MUR_MEDIA_ROOT")
    if custom:
        racine = Path(custom)
    else:
        opt_data = Path("/opt/almanak/data/mur")
        if (opt_data.exists() and os.access(opt_data, os.W_OK)) or (
            opt_data.parent.exists() and os.access(opt_data.parent, os.W_OK)
        ):
            racine = opt_data
        else:
            racine = Path(settings.BASE_DIR) / "data" / "mur"
    racine.mkdir(parents=True, exist_ok=True)
    return racine


def _sauver_photo_mur(fichier) -> tuple[str, str]:
    if fichier.size > MAX_PHOTO_OCTETS:
        raise ValueError("La photo dépasse 8 Mo.")
    brut = fichier.read()
    try:
        img = Image.open(io.BytesIO(brut))
        img.verify()
        img = Image.open(io.BytesIO(brut))
        img = ImageOps.exif_transpose(img)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValueError("Image invalide ou corrompue.") from exc

    if img.width > MAX_PHOTO_DIM or img.height > MAX_PHOTO_DIM:
        img.thumbnail((MAX_PHOTO_DIM, MAX_PHOTO_DIM), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    if img.mode in ("RGBA", "LA", "P"):
        img.convert("RGBA").save(buf, format="PNG", optimize=True)
        ext, mime = ".png", "image/png"
    else:
        img.convert("RGB").save(buf, format="JPEG", quality=84, optimize=True)
        ext, mime = ".jpg", "image/jpeg"

    nom_relatif = f"mur_{timezone.now():%Y%m%d}_{uuid.uuid4().hex[:12]}{ext}"
    (racine_medias_mur() / nom_relatif).write_bytes(buf.getvalue())
    return nom_relatif, mime


def _supprimer_photo_mur(nom_relatif: str) -> None:
    if not nom_relatif:
        return
    try:
        chemin, _ = resoudre_chemin_sur(racine_medias_mur(), nom_relatif)
        if chemin and chemin.is_file():
            chemin.unlink(missing_ok=True)
    except Exception:
        pass


def _extraire_youtube_id(url: str) -> str:
    m = re.search(
        r"(?:youtube\.com/(?:watch\?[^#]*v=|embed/|shorts/)|youtu\.be/)([\w-]{11})",
        url or "",
    )
    return m.group(1) if m else ""


def _extraire_apercu_lien(url: str) -> dict:
    """Récupère titre + miniature OG/YouTube en toute sécurité (SSRF-safe, non bloquant)."""
    verifier_url_publique(url)
    yt_id = _extraire_youtube_id(url)
    titre = ""
    image = f"https://img.youtube.com/vi/{yt_id}/hqdefault.jpg" if yt_id else ""
    try:
        brut = lire_url_publique(url)[:131072].decode("utf-8", errors="ignore")
        m_og_t = (
            re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', brut, re.I)
            or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title["\']', brut, re.I)
            or re.search(r"<title[^>]*>(.*?)</title>", brut, re.I | re.S)
        )
        if m_og_t:
            titre = nettoyer_texte(html.unescape(m_og_t.group(1)), 200)
        if not image:
            m_og_i = (
                re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', brut, re.I)
                or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']', brut, re.I)
            )
            if m_og_i:
                cand = html.unescape(m_og_i.group(1)).strip()
                if cand.startswith(("https://", "http://")):
                    image = cand[:500]
    except Exception:
        pass
    return {"youtube_id": yt_id, "titre_lien": titre[:220], "image_lien": image[:500]}


def _nom_affiche(user) -> str:
    prof = getattr(user, "profile", None)
    if prof and prof.nom_artiste:
        return prof.nom_artiste.strip()
    return (user.first_name or "").strip() or user.username


def _texte_resonances(resonances: list[ResonanceMur], user_id: int) -> tuple[bool, str]:
    """Texte sobre sans compteur d'ego : « Résonne avec toi et Marie »."""
    moi = any(r.auteur_id == user_id for r in resonances)
    autres = [_nom_affiche(r.auteur) for r in resonances if r.auteur_id != user_id]
    if not moi and not autres:
        return False, ""
    noms = (["toi"] if moi else []) + autres
    if len(noms) == 1:
        return moi, f"Résonne avec {noms[0]}"
    if len(noms) == 2:
        return moi, f"Résonne avec {noms[0]} et {noms[1]}"
    reste = len(noms) - 2
    plur = "s" if reste > 1 else ""
    return moi, f"Résonne avec {noms[0]}, {noms[1]} et {reste} autre{plur} pionnier{plur}"


@never_cache
@login_required
def mur_pionniers(request):
    """Écran d'accueil V1 de Mon Almanak : le Mur interne des pionniers parrainés."""
    if not est_pionnier_parraine(request.user):
        prof = UserProfile.objects.filter(user=request.user).first()
        return render(
            request,
            "mur_acces_parraine.html",
            {
                "profil_membre": prof,
                "est_collaborateur": bool(prof and prof.is_collaborateur()),
            },
        )

    filtre = (request.GET.get("filtre") or "tous").strip().lower()
    if filtre not in ("tous", "texte", "republication", "micro_ouvert", "mes"):
        filtre = "tous"

    qs = (
        PublicationMur.objects.select_related("auteur", "auteur__profile", "reponse_qdj")
        .prefetch_related("commentaires__auteur__profile", "resonances__auteur__profile")
        .filter(auteur__is_active=True)
        .exclude(auteur__profile__role=UserProfile.COLLABORATEUR)
        .filter(
            Q(auteur__is_superuser=True)
            | Q(auteur__profile__role__in=(UserProfile.ADMIN, UserProfile.SUPERADMIN))
            | Q(auteur__profile__parrain__isnull=False)
            | Q(auteur__vouches_recus__isnull=False)
            | Q(auteur__invitation_recue__isnull=False)
        )
        .distinct()
    )
    if filtre in ("texte", "republication", "micro_ouvert"):
        qs = qs.filter(type=filtre)
    elif filtre == "mes":
        qs = qs.filter(auteur=request.user)

    publications = list(qs[:50])

    suivis = set(SuiviMur.objects.filter(personne=request.user, publication__in=publications)
                 .values_list("publication_id", flat=True))
    entrees_fil = []
    for p in publications:
        moi_res, txt_res = _texte_resonances(list(p.resonances.all()), request.user.id)
        prof = getattr(p.auteur, "profile", None)
        entrees_fil.append({
            "kind": "publication",
            "date_tri": p.cree_le,
            "pub": p,
            "auteur_nom": _nom_affiche(p.auteur),
            "auteur_village": (prof.village if prof else "") or "",
            "auteur_photo": prof.photo.url if (prof and prof.photo) else "",
            "est_moi": p.auteur_id == request.user.id,
            "moi_resonne": moi_res,
            "texte_resonance": txt_res,
            "je_suis": p.pk in suivis,
            "commentaires": [
                {
                    "id": c.pk,
                    "auteur_nom": _nom_affiche(c.auteur),
                    "auteur_username": c.auteur.username,
                    "texte": c.texte if not c.retire else "",
                    "retire": c.retire,
                    "mention_retire": mur_voute.mention_commentaire_retire(_nom_affiche(c.auteur), c.retire_le or c.cree_le),
                    "cree_le": c.cree_le,
                    "peut_supprimer": not c.retire and (c.auteur_id == request.user.id or request.user.is_superuser),
                }
                for c in p.commentaires.all()
            ],
        })

    # Capsules Micro Ouvert dans un carrousel horizontal + visionneur plein écran swipe (façon TikTok)
    # pour éviter tout défilement vertical interminable de vidéos dans le Mur.
    capsules_micro = []
    if filtre in ("tous", "micro_ouvert"):
        qdj_qs = (
            ReponseQDJ.objects.filter(publie=True)
            .select_related("user", "user__profile")
            .order_by("-created")[:20]
        )
        for rep in qdj_qs:
            prof = getattr(rep.user, "profile", None)
            type_cap = rep.type_reponse()
            capsules_micro.append({
                "id": rep.pk,
                "type": type_cap,
                "video_url": rep.video.url if rep.video else "",
                "audio_url": rep.audio.url if rep.audio else "",
                "thumb_url": rep.thumbnail.url if rep.thumbnail else (prof.photo.url if (prof and prof.photo) else ""),
                "question_texte": rep.question_texte or "",
                "extrait": rep.extrait() or "",
                "corps": rep.corps or "",
                "duree": rep.duree_texte or ("Vidéo" if type_cap == "video" else ("Audio" if type_cap == "audio" else "Écrit")),
                "auteur_nom": _nom_affiche(rep.user),
                "auteur_username": rep.user.username,
                "auteur_village": (prof.village if prof else "") or "",
                "auteur_photo": prof.photo.url if (prof and prof.photo) else "",
                "date_label": rep.created.strftime("%d/%m/%Y"),
                "est_moi": rep.user_id == request.user.id,
            })

    entrees_fil.sort(key=lambda x: x["date_tri"], reverse=True)

    # Question active Micro Ouvert + propres capsules Micro Ouvert partageables en 1 clic
    question_active = QuestionVillage.objects.filter(publie=True).order_by("-created").first()
    mes_capsules = list(
        ReponseQDJ.objects.filter(user=request.user, publie=True).order_by("-created")[:10]
    )

    # 4 premières missions du pionnier (auto-cochées depuis la vraie BD, disparaissent à 4/4)
    mon_profil = UserProfile.objects.filter(user=request.user).first()
    portrait_pret = bool(
        mon_profil
        and (mon_profil.village or "").strip()
        and (mon_profil.bio_courte or "").strip()
        and bool(mon_profil.photo)
    )
    a_micro = ReponseQDJ.objects.filter(user=request.user).exists()
    a_parvis = MessageSalon.objects.filter(auteur=request.user).exists()
    a_mur = PublicationMur.objects.filter(auteur=request.user).exists()
    missions_depart = [
        {
            "id": "portrait",
            "fait": portrait_pret,
            "titre": "Bâtir mon portrait avec Alma",
            "sous": "Village, photo, passions, projets actifs et amorce de ta voûte (2 min).",
            "lien": "/accueil-alma/",
            "cta": "Faire avec Alma →",
        },
        {
            "id": "micro",
            "fait": a_micro,
            "titre": "Prendre le micro (1 min)",
            "sous": "Réponds à la question de la semaine en vidéo, vocal ou écrit.",
            "lien": f"/questions/repondre/?q={question_active.slug}" if question_active else "/questions/repondre/",
            "cta": "Répondre →",
        },
        {
            "id": "parvis",
            "fait": a_parvis,
            "titre": "Dire bonjour sur Le Parvis",
            "sous": "Découvre les autres membres et laisse un premier mot au village.",
            "lien": "/parvis/",
            "cta": "Le Parvis →",
        },
        {
            "id": "mur",
            "fait": a_mur,
            "titre": "Partager un premier mot ou lien ici",
            "sous": "Une pensée, une découverte YouTube/Substack ou une photo sur Le Mur.",
            "lien": "#mur-composer",
            "cta": "Publier ↓",
        },
    ]
    missions_faites = sum(1 for m in missions_depart if m["fait"])
    afficher_missions = missions_faites < len(missions_depart)

    return render(
        request,
        "mur.html",
        {
            "entrees_fil": entrees_fil[:50],
            "avis_mur": mur_voute.AVIS,
            "capsules_micro": capsules_micro,
            "filtre": filtre,
            "themes_choix": SourceVeille.THEMES_CHOIX,
            "question_active": question_active,
            "mes_capsules": mes_capsules,
            "missions_depart": missions_depart,
            "missions_faites": missions_faites,
            "afficher_missions": afficher_missions,
        },
    )


@login_required
@require_POST
def mur_publier(request):
    """Publie un texte, une republication (lien) ou une capsule Micro Ouvert sur le Mur."""
    if not est_pionnier_parraine(request.user):
        return HttpResponse("Accès réservé aux pionniers parrainés.", status=403)

    type_pub = (request.POST.get("type") or PublicationMur.TEXTE).strip()
    if type_pub not in TYPES_VALIDES:
        type_pub = PublicationMur.TEXTE

    titre = (request.POST.get("titre") or "").strip()[:180]
    texte = (request.POST.get("texte") or "").strip()[:2500]
    lien = (request.POST.get("lien") or "").strip()[:500]
    theme = (request.POST.get("theme") or "").strip().lower()
    if theme not in THEMES_VALIDES:
        theme = ""

    visible_public = request.POST.get("visible_page_publique") == "1"
    propose_site = request.POST.get("propose_neovillage") == "1"

    reponse_qdj = None
    if type_pub == PublicationMur.MICRO_OUVERT:
        qdj_id = (request.POST.get("reponse_qdj_id") or "").strip()
        if qdj_id.isdigit():
            reponse_qdj = ReponseQDJ.objects.filter(pk=int(qdj_id), user=request.user).first()
        if not reponse_qdj and not texte and not lien:
            flash.error(request, "Choisis une de tes capsules Micro Ouvert ou enregistre-en une nouvelle.")
            return redirect("/mur/")

    titre_lien = ""
    image_lien = ""
    youtube_id = ""
    if lien:
        if not lien.startswith(("http://", "https://")):
            lien = "https://" + lien
        try:
            apercu = _extraire_apercu_lien(lien)
            titre_lien = apercu["titre_lien"]
            image_lien = apercu["image_lien"]
            youtube_id = apercu["youtube_id"]
        except ErreurUrlInterdite as exc:
            flash.error(request, f"Lien refusé : {exc}")
            return redirect("/mur/")
        if type_pub == PublicationMur.TEXTE and not texte:
            type_pub = PublicationMur.REPUBLICATION

    image_relatif = ""
    image_mime = ""
    fichier_photo = request.FILES.get("photo")
    if fichier_photo:
        try:
            image_relatif, image_mime = _sauver_photo_mur(fichier_photo)
        except ValueError as exc:
            flash.error(request, str(exc))
            return redirect("/mur/")

    if not texte and not lien and not image_relatif and not reponse_qdj:
        flash.error(request, "Ajoute un texte, un lien, une photo ou une capsule Micro Ouvert.")
        return redirect("/mur/")

    statut_editorial = PublicationMur.EN_ATTENTE if propose_site else PublicationMur.INTERNE
    pub = PublicationMur.objects.create(
        auteur=request.user,
        type=type_pub,
        titre=titre,
        texte=texte,
        lien=lien,
        titre_lien=titre_lien,
        image_lien=image_lien,
        youtube_id=youtube_id,
        image_relatif=image_relatif,
        image_mime=image_mime,
        reponse_qdj=reponse_qdj,
        theme=theme,
        visible_page_publique=visible_public,
        propose_neovillage=propose_site,
        statut_editorial=statut_editorial,
    )
    mur_voute.suivre(pub, request.user)
    mur_voute.a_jour(pub.pk)

    msg = "Publié sur le Mur des pionniers."
    if propose_site:
        msg += " Proposé à la rédaction pour neovillage.org."
    elif visible_public:
        msg += " Visible aussi sur ta page publique."
    flash.success(request, msg)
    return redirect(f"/mur/#pub-{pub.pk}")


@login_required
@require_POST
def mur_reagir(request, pk: int):
    """Bascule la Résonance sobre d'un pionnier sur une publication."""
    if not est_pionnier_parraine(request.user):
        return JsonResponse({"ok": False, "erreur": "Accès réservé aux pionniers parrainés."}, status=403)
    pub = get_object_or_404(PublicationMur, pk=pk)
    existant = ResonanceMur.objects.filter(publication=pub, auteur=request.user).first()
    if existant:
        existant.delete()
        actif = False
    else:
        ResonanceMur.objects.create(publication=pub, auteur=request.user)
        actif = True
    mur_voute.a_jour(pub.pk)
    resonances = list(pub.resonances.select_related("auteur", "auteur__profile").all())
    _, texte = _texte_resonances(resonances, request.user.id)
    if "application/json" in (request.META.get("HTTP_ACCEPT") or "") or request.META.get("HTTP_X_REQUESTED_WITH") == "XMLHttpRequest":
        return JsonResponse({"ok": True, "actif": actif, "texte": texte})
    return redirect(f"/mur/#pub-{pub.pk}")


@login_required
@require_POST
def mur_commenter(request, pk: int):
    """Ajoute un commentaire court sous une publication du Mur."""
    if not est_pionnier_parraine(request.user):
        return HttpResponse("Accès réservé aux pionniers parrainés.", status=403)
    pub = get_object_or_404(PublicationMur, pk=pk)
    texte = (request.POST.get("texte") or "").strip()[:600]
    if len(texte) < 1:
        flash.error(request, "Écris un petit mot avant d'envoyer.")
        return redirect(f"/mur/#pub-{pub.pk}")
    CommentaireMur.objects.create(publication=pub, auteur=request.user, texte=texte)
    mur_voute.suivre(pub, request.user)  # commenter vaut suivre
    mur_voute.a_jour(pub.pk)
    return redirect(f"/mur/#pub-{pub.pk}")


@login_required
@require_POST
def mur_commentaire_supprimer(request, pk: int):
    """Retire un commentaire : le texte disparaît, la place reste (principe « confié »)."""
    c = get_object_or_404(CommentaireMur, pk=pk)
    if c.auteur_id != request.user.id and not request.user.is_superuser:
        return HttpResponse("Accès refusé.", status=403)
    pub_id = c.publication_id
    c.retire = True
    c.retire_le = timezone.now()
    c.texte = ""
    c.save(update_fields=["retire", "retire_le", "texte"])
    mur_voute.a_jour(pub_id)
    return redirect(f"/mur/#pub-{pub_id}")


@login_required
@require_POST
def mur_suivre(request, pk: int):
    """Suivre une publication (fiche de renvoi dans sa voûte), ou ne plus la suivre."""
    if not est_pionnier_parraine(request.user):
        return HttpResponse("Accès réservé aux pionniers parrainés.", status=403)
    pub = get_object_or_404(PublicationMur, pk=pk)
    existant = SuiviMur.objects.filter(publication=pub, personne=request.user).first()
    if existant:
        existant.delete()
        flash.success(request, "Tu ne suis plus cette conversation. Sa fiche reste dans ta voûte, à toi de la ranger.")
    else:
        mur_voute.suivre(pub, request.user)
        mur_voute.a_jour(pub.pk)
        flash.success(request, "Tu suis cette conversation : une fiche de renvoi arrive dans ta voûte, dossier Mur.")
    return redirect(f"/mur/#pub-{pub.pk}")


@login_required
@require_POST
def mur_publication_action(request, pk: int):
    """Contrôle Loi 25 de l'auteur : page publique, proposition site ou suppression."""
    pub = get_object_or_404(PublicationMur, pk=pk)
    est_auteur = pub.auteur_id == request.user.id
    est_sa = request.user.is_superuser or UserProfile.objects.filter(user=request.user, role=UserProfile.SUPERADMIN).exists()
    if not est_auteur and not est_sa:
        return HttpResponse("Accès refusé.", status=403)

    action = (request.POST.get("action") or "").strip()
    if action == "bascule_public":
        pub.visible_page_publique = not pub.visible_page_publique
        pub.save(update_fields=["visible_page_publique", "modifie_le"])
        flash.success(
            request,
            "Visible sur ta page publique." if pub.visible_page_publique else "Retiré de ta page publique (interne seulement).",
        )
    elif action == "bascule_site":
        pub.propose_neovillage = not pub.propose_neovillage
        pub.statut_editorial = PublicationMur.EN_ATTENTE if pub.propose_neovillage else PublicationMur.INTERNE
        pub.save(update_fields=["propose_neovillage", "statut_editorial", "modifie_le"])
        flash.success(
            request,
            "Proposé à la rédaction pour neovillage.org." if pub.propose_neovillage else "Retiré de neovillage.org.",
        )
    elif action == "supprimer":
        _supprimer_photo_mur(pub.image_relatif)
        mur_voute.retirer(pub)  # avant la suppression : la liste des fiches à vider en dépend
        pub.delete()
        flash.success(request, "Publication supprimée.")
        return redirect("/mur/")
    return redirect(f"/mur/#pub-{pub.pk}")


@never_cache
def mur_media(request, pk: int):
    """Sert la photo d'une publication du Mur selon sa visibilité interne ou publique."""
    pub = PublicationMur.objects.filter(pk=pk).first()
    if not pub or not pub.image_relatif:
        raise Http404

    est_publique = pub.visible_page_publique or pub.statut_editorial == PublicationMur.PUBLIE_SITE
    if not est_publique:
        if not request.user.is_authenticated:
            return HttpResponse("Connexion requise.", status=401)
        auteur_est_pionnier = est_pionnier_parraine(pub.auteur)
        if pub.auteur_id != request.user.id and not (auteur_est_pionnier and est_pionnier_parraine(request.user)):
            return HttpResponse("Accès refusé.", status=403)

    chemin, _ = resoudre_chemin_sur(racine_medias_mur(), pub.image_relatif)
    if not chemin or not chemin.is_file():
        raise Http404

    resp = FileResponse(open(chemin, "rb"), content_type=pub.image_mime or "image/jpeg")
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "public, max-age=300" if est_publique else "private, no-store"
    return resp


@superadmin_requis
@require_POST
def super_admin_mur_action(request, pk: int):
    """Approbation ou retrait en 1 clic d'une publication pionnier proposée pour neovillage.org."""
    pub = get_object_or_404(PublicationMur, pk=pk)
    action = (request.POST.get("action") or "").strip()
    if action == "publier_site":
        if not pub.propose_neovillage:
            flash.error(request, "L'auteur n'a pas autorisé la republication sur neovillage.org.")
            return redirect("/super-admin/sources/")
        pub.statut_editorial = PublicationMur.PUBLIE_SITE
        pub.approuve_par = request.user
        pub.approuve_le = timezone.now()
        pub.save(update_fields=["statut_editorial", "approuve_par", "approuve_le", "modifie_le"])
        journaliser_action_admin(
            request,
            action="mur_publie_site",
            resume=f"Publication Mur #{pub.pk} approuvée pour neovillage.org",
            cible_user=pub.auteur,
        )
        flash.success(request, f"Publication de {_nom_affiche(pub.auteur)} publiée sur neovillage.org (/api/catalogue/).")
    elif action == "ecarter":
        pub.statut_editorial = PublicationMur.ECARTE
        pub.save(update_fields=["statut_editorial", "modifie_le"])
        flash.success(request, "Publication écartée de neovillage.org (elle reste sur le Mur interne).")
    return redirect("/super-admin/sources/")


# ── Mur personnel sur /p/<username>/ (ouvert à chaque membre sur son propre mur) ──


def _peut_interagir_mur_personnel(user, pub: PublicationMur) -> bool:
    """True si `user` a le droit de résonner ou commenter sur cette publication du mur personnel."""
    if not user or not getattr(user, "is_authenticated", False) or not user.is_active:
        return False
    if pub.visible_page_publique:
        return True
    if pub.auteur_id == user.id:
        return True
    if est_pionnier_parraine(pub.auteur) and est_pionnier_parraine(user):
        return True
    return False


def _url_mur_perso(username: str, ancre: str = "mon-mur") -> str:
    return f"/p/{quote(username, safe='')}/#{ancre}"


@login_required
@require_POST
def mur_personnel_publier(request, username: str):
    """Permet à tout membre connecté (pionnier ou compte gratuit niveau 1) de publier sur son propre mur."""
    cible = get_object_or_404(User, username=username, is_active=True)
    if request.user.pk != cible.pk:
        return HttpResponse("Tu peux uniquement publier sur ton propre mur.", status=403)

    titre = (request.POST.get("titre") or "").strip()[:180]
    texte = (request.POST.get("texte") or "").strip()[:2500]
    lien = (request.POST.get("lien") or "").strip()[:500]
    visibilite = (request.POST.get("visibilite") or "public").strip().lower()
    visible_public = visibilite != "prive"

    auteur_est_pionnier = est_pionnier_parraine(request.user)
    propose_site = auteur_est_pionnier and request.POST.get("propose_neovillage") == "1"

    titre_lien = ""
    image_lien = ""
    youtube_id = ""
    type_pub = PublicationMur.TEXTE
    if lien:
        if not lien.startswith(("http://", "https://")):
            lien = "https://" + lien
        try:
            apercu = _extraire_apercu_lien(lien)
            titre_lien = apercu["titre_lien"]
            image_lien = apercu["image_lien"]
            youtube_id = apercu["youtube_id"]
        except ErreurUrlInterdite as exc:
            flash.error(request, f"Lien refusé : {exc}")
            return redirect(_url_mur_perso(cible.username))
        if not texte:
            type_pub = PublicationMur.REPUBLICATION

    image_relatif = ""
    image_mime = ""
    fichier_photo = request.FILES.get("photo")
    if fichier_photo:
        try:
            image_relatif, image_mime = _sauver_photo_mur(fichier_photo)
        except ValueError as exc:
            flash.error(request, str(exc))
            return redirect(_url_mur_perso(cible.username))

    if not texte and not lien and not image_relatif:
        flash.error(request, "Écris un petit mot, ajoute une photo ou partage un lien avant de publier.")
        return redirect(_url_mur_perso(cible.username))

    statut_editorial = PublicationMur.EN_ATTENTE if propose_site else PublicationMur.INTERNE
    pub = PublicationMur.objects.create(
        auteur=request.user,
        type=type_pub,
        titre=titre,
        texte=texte,
        lien=lien,
        titre_lien=titre_lien,
        image_lien=image_lien,
        youtube_id=youtube_id,
        image_relatif=image_relatif,
        image_mime=image_mime,
        visible_page_publique=visible_public,
        propose_neovillage=propose_site,
        statut_editorial=statut_editorial,
    )
    if auteur_est_pionnier:
        mur_voute.suivre(pub, request.user)
        mur_voute.a_jour(pub.pk)

    if visible_public:
        flash.success(request, "Publié sur ton mur !")
    elif auteur_est_pionnier:
        flash.success(request, "Publié en mode pionniers seulement.")
    else:
        flash.success(request, "Enregistré sur ton mur en mode privé (visible par toi seulement).")
    return redirect(_url_mur_perso(cible.username, f"pub-{pub.pk}"))


@login_required
@require_POST
def mur_personnel_action(request, username: str, pk: int):
    """Bascule visibilité (public / privé) ou suppression d'une publication de son mur."""
    cible = get_object_or_404(User, username=username, is_active=True)
    pub = get_object_or_404(PublicationMur, pk=pk, auteur=cible)
    est_auteur = pub.auteur_id == request.user.id
    est_sa = request.user.is_superuser or UserProfile.objects.filter(user=request.user, role=UserProfile.SUPERADMIN).exists()
    if not est_auteur and not est_sa:
        return HttpResponse("Accès refusé.", status=403)

    action = (request.POST.get("action") or "").strip()
    if action == "bascule_public":
        pub.visible_page_publique = not pub.visible_page_publique
        pub.save(update_fields=["visible_page_publique", "modifie_le"])
        if pub.visible_page_publique:
            flash.success(request, "Publication rendue publique sur ton mur.")
        elif est_pionnier_parraine(cible):
            flash.success(request, "Publication passée en mode pionniers seulement.")
        else:
            flash.success(request, "Publication passée en mode privé (moi seulement).")
        return redirect(_url_mur_perso(cible.username, f"pub-{pub.pk}"))

    if action == "supprimer":
        _supprimer_photo_mur(pub.image_relatif)
        if est_pionnier_parraine(cible):
            mur_voute.retirer(pub)
        pub.delete()
        flash.success(request, "Publication supprimée de ton mur.")
        return redirect(_url_mur_perso(cible.username))

    return redirect(_url_mur_perso(cible.username, f"pub-{pub.pk}"))


@login_required
@require_POST
def mur_personnel_reagir(request, username: str, pk: int):
    """Bascule la Résonance sobre sur une publication d'un mur personnel."""
    cible = get_object_or_404(User, username=username, is_active=True)
    pub = get_object_or_404(PublicationMur, pk=pk, auteur=cible)
    if not _peut_interagir_mur_personnel(request.user, pub):
        return JsonResponse({"ok": False, "erreur": "Publication privée."}, status=403)

    existant = ResonanceMur.objects.filter(publication=pub, auteur=request.user).first()
    if existant:
        existant.delete()
        actif = False
    else:
        ResonanceMur.objects.create(publication=pub, auteur=request.user)
        actif = True

    if est_pionnier_parraine(cible):
        mur_voute.a_jour(pub.pk)

    resonances = list(pub.resonances.select_related("auteur", "auteur__profile").all())
    _, texte = _texte_resonances(resonances, request.user.id)
    if "application/json" in (request.META.get("HTTP_ACCEPT") or "") or request.META.get("HTTP_X_REQUESTED_WITH") == "XMLHttpRequest":
        return JsonResponse({"ok": True, "actif": actif, "texte": texte})
    return redirect(_url_mur_perso(cible.username, f"pub-{pub.pk}"))


@login_required
@require_POST
def mur_personnel_commenter(request, username: str, pk: int):
    """Ajoute un commentaire court sous une publication d'un mur personnel."""
    cible = get_object_or_404(User, username=username, is_active=True)
    pub = get_object_or_404(PublicationMur, pk=pk, auteur=cible)
    if not _peut_interagir_mur_personnel(request.user, pub):
        return HttpResponse("Publication privée.", status=403)

    texte = (request.POST.get("texte") or "").strip()[:600]
    if not texte:
        flash.error(request, "Écris un petit mot avant d'envoyer.")
        return redirect(_url_mur_perso(cible.username, f"pub-{pub.pk}"))

    CommentaireMur.objects.create(publication=pub, auteur=request.user, texte=texte)
    if est_pionnier_parraine(cible) and est_pionnier_parraine(request.user):
        mur_voute.suivre(pub, request.user)
        mur_voute.a_jour(pub.pk)
    return redirect(_url_mur_perso(cible.username, f"pub-{pub.pk}"))


@login_required
@require_POST
def mur_personnel_commentaire_supprimer(request, username: str, pk: int):
    """Retire un commentaire sur un mur personnel (seul son auteur peut le retirer, soft-delete partout).

    Décision du 22 déc. : le texte d'un commentaire reste à son auteur ; le propriétaire d'un mur
    ne retire pas le commentaire d'une autre personne (seul le village masque avec trace, avis et appel).
    """
    cible = get_object_or_404(User, username=username, is_active=True)
    c = get_object_or_404(CommentaireMur, pk=pk, publication__auteur=cible)
    if c.auteur_id != request.user.id:
        return HttpResponse("Seul l'auteur d'un commentaire peut le retirer.", status=403)
    pub_id = c.publication_id
    c.retire = True
    c.retire_le = timezone.now()
    c.texte = ""
    c.save(update_fields=["retire", "retire_le", "texte"])
    if est_pionnier_parraine(cible):
        mur_voute.a_jour(pub_id)
    return redirect(_url_mur_perso(cible.username, f"pub-{pub_id}"))
