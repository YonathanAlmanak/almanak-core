"""
Calendrier communautaire Almanak (21/12/26).

- /calendrier/              : vue mensuelle + liste
- /calendrier/proposer/     : un membre propose un événement
- /calendrier/<pk>/         : détail d'un événement
- /calendrier/<pk>/moderer/ : admin approuve ou refuse
- /calendrier/<pk>/photo/   : sert la photo d'un événement
- /calendrier.ics           : export iCal (abonnement externe)
- /api/calendrier/communaute/ : événements JSON (pour le frontend)
"""
import calendar as cal_mod
import io
import logging
import os
import uuid
from datetime import date, timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from PIL import Image, ImageOps

from .medias_prives import resoudre_chemin_sur
from .models import Evenement, UserProfile

logger = logging.getLogger(__name__)

MAX_PHOTO_OCTETS = 8 * 1024 * 1024
MAX_PHOTO_DIM = 1920


def _racine_medias_calendrier() -> Path:
    custom = getattr(settings, "CALENDRIER_MEDIA_ROOT", None) or os.environ.get("CALENDRIER_MEDIA_ROOT")
    if custom:
        racine = Path(custom)
    else:
        opt_data = Path("/opt/almanak/data/calendrier")
        if opt_data.parent.exists() and os.access(opt_data.parent, os.W_OK):
            racine = opt_data
        else:
            racine = Path(settings.BASE_DIR) / "data" / "calendrier"
    racine.mkdir(parents=True, exist_ok=True)
    return racine


def _sauver_photo_evenement(fichier) -> tuple[str, str]:
    if fichier.size > MAX_PHOTO_OCTETS:
        raise ValueError("La photo dépasse 8 Mo.")
    brut = fichier.read()
    img = Image.open(io.BytesIO(brut))
    img.verify()
    img = Image.open(io.BytesIO(brut))
    img = ImageOps.exif_transpose(img)
    if img.width > MAX_PHOTO_DIM or img.height > MAX_PHOTO_DIM:
        img.thumbnail((MAX_PHOTO_DIM, MAX_PHOTO_DIM), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    if img.mode in ("RGBA", "LA", "P"):
        img.convert("RGBA").save(buf, format="PNG", optimize=True)
        ext, mime = ".png", "image/png"
    else:
        img.convert("RGB").save(buf, format="JPEG", quality=84, optimize=True)
        ext, mime = ".jpg", "image/jpeg"
    nom_relatif = f"cal_{timezone.now():%Y%m%d}_{uuid.uuid4().hex[:12]}{ext}"
    (_racine_medias_calendrier() / nom_relatif).write_bytes(buf.getvalue())
    return nom_relatif, mime

logger = logging.getLogger(__name__)


@login_required
def calendrier(request):
    """Vue calendrier mensuelle + liste des événements à venir."""
    today = date.today()
    try:
        annee = int(request.GET.get("a", today.year))
        mois = int(request.GET.get("m", today.month))
        if not (1 <= mois <= 12) or not (2020 <= annee <= 2040):
            raise ValueError
    except (ValueError, TypeError):
        annee, mois = today.year, today.month

    premier = date(annee, mois, 1)
    if mois == 12:
        dernier = date(annee + 1, 1, 1) - timedelta(days=1)
    else:
        dernier = date(annee, mois + 1, 1) - timedelta(days=1)

    profil = UserProfile.objects.filter(user=request.user).first()
    est_admin = request.user.is_staff or request.user.is_superuser

    events_qs = Evenement.objects.filter(
        date_debut__gte=premier, date_debut__lte=dernier,
    ).select_related("cree_par", "cree_par__profile")

    if est_admin:
        events = list(events_qs)
    else:
        events = list(events_qs.filter(statut=Evenement.APPROUVE).exclude(
            visibilite=Evenement.PERSONNEL,
        )) + list(events_qs.filter(
            cree_par=request.user, visibilite=Evenement.PERSONNEL,
        ))

    events_par_jour = {}
    for ev in events:
        jour = ev.date_debut.day
        events_par_jour.setdefault(jour, []).append(ev)

    semaines = cal_mod.monthcalendar(annee, mois)
    grille = []
    for semaine in semaines:
        row = []
        for jour in semaine:
            if jour == 0:
                row.append({"jour": 0, "events": [], "today": False})
            else:
                row.append({
                    "jour": jour,
                    "events": events_par_jour.get(jour, []),
                    "today": (jour == today.day and mois == today.month and annee == today.year),
                })
        grille.append(row)

    prochains = list(
        Evenement.objects.filter(
            date_debut__gte=today, statut=Evenement.APPROUVE,
        ).exclude(visibilite=Evenement.PERSONNEL)
        .select_related("cree_par", "cree_par__profile")[:8]
    )

    a_moderer = 0
    if est_admin:
        a_moderer = Evenement.objects.filter(statut=Evenement.PROPOSE).count()

    mois_prec = date(annee, mois, 1) - timedelta(days=1)
    if mois == 12:
        mois_suiv = date(annee + 1, 1, 1)
    else:
        mois_suiv = date(annee, mois + 1, 1)

    MOIS_FR = [
        "", "Janvier", "Février", "Mars", "Avril", "Mai", "Juin",
        "Juillet", "Août", "Septembre", "Octobre", "Novembre", "Décembre",
    ]

    return render(request, "calendrier.html", {
        "annee": annee,
        "mois": mois,
        "mois_nom": MOIS_FR[mois],
        "grille": grille,
        "prochains": prochains,
        "a_moderer": a_moderer,
        "est_admin": est_admin,
        "mois_prec_a": mois_prec.year,
        "mois_prec_m": mois_prec.month,
        "mois_suiv_a": mois_suiv.year,
        "mois_suiv_m": mois_suiv.month,
    })


@login_required
def proposer_evenement(request):
    """Un membre propose un événement à la communauté."""
    if request.method != "POST":
        return render(request, "calendrier_proposer.html")

    titre = request.POST.get("titre", "").strip()[:200]
    lieu = request.POST.get("lieu", "").strip()[:200]
    date_str = request.POST.get("date_debut", "").strip()
    heure_str = request.POST.get("heure_debut", "").strip()
    lien = request.POST.get("lien", "").strip()[:500]
    description = request.POST.get("description", "").strip()[:800]
    visibilite = request.POST.get("visibilite", Evenement.COMMUNAUTE)

    if not titre:
        return render(request, "calendrier_proposer.html", {"erreur": "Donne un titre."})
    if not date_str:
        return render(request, "calendrier_proposer.html", {"erreur": "Choisis une date."})

    try:
        date_debut = date.fromisoformat(date_str)
    except ValueError:
        return render(request, "calendrier_proposer.html", {"erreur": "Format de date invalide."})

    heure_debut = None
    if heure_str:
        try:
            parts = heure_str.replace("h", ":").replace("H", ":").split(":")
            h = int(parts[0])
            m = int(parts[1]) if len(parts) > 1 and parts[1] else 0
            from datetime import time
            heure_debut = time(h, m)
        except (ValueError, IndexError):
            pass

    image_relatif = ""
    image_mime = ""
    photo = request.FILES.get("photo")
    if photo:
        try:
            image_relatif, image_mime = _sauver_photo_evenement(photo)
        except Exception:
            return render(request, "calendrier_proposer.html", {
                "erreur": "Photo invalide ou trop lourde (max 8 Mo).",
            })

    est_admin = request.user.is_staff or request.user.is_superuser
    if visibilite == Evenement.PERSONNEL:
        statut = Evenement.APPROUVE
    elif est_admin:
        statut = Evenement.APPROUVE
    else:
        statut = Evenement.PROPOSE

    Evenement.objects.create(
        titre=titre, lieu=lieu, date_debut=date_debut, heure_debut=heure_debut,
        lien=lien, description=description, visibilite=visibilite,
        statut=statut, cree_par=request.user,
        image_relatif=image_relatif,
    )

    if statut == Evenement.PROPOSE:
        from django.contrib import messages as flash
        flash.success(request, "Ton événement a été soumis pour approbation. Tu seras notifié quand il sera publié.")
    else:
        from django.contrib import messages as flash
        flash.success(request, "Événement ajouté au calendrier.")

    return redirect("/calendrier/")


@login_required
def detail_evenement(request, pk):
    """Détail d'un événement."""
    ev = get_object_or_404(Evenement, pk=pk)
    est_admin = request.user.is_staff or request.user.is_superuser
    if ev.statut != Evenement.APPROUVE and ev.cree_par != request.user and not est_admin:
        from django.http import Http404
        raise Http404
    nom_createur = ""
    if ev.cree_par:
        p = UserProfile.objects.filter(user=ev.cree_par).first()
        nom_createur = (p.nom_artiste if p else "") or ev.cree_par.first_name or ev.cree_par.username
    return render(request, "calendrier_detail.html", {
        "ev": ev, "nom_createur": nom_createur, "est_admin": est_admin,
    })


@require_POST
@login_required
def moderer_evenement(request, pk):
    """Admin approuve ou refuse un événement proposé."""
    if not (request.user.is_staff or request.user.is_superuser):
        from django.http import HttpResponseForbidden
        return HttpResponseForbidden()

    ev = get_object_or_404(Evenement, pk=pk)
    action = request.POST.get("action", "")

    if action == "approuver":
        ev.statut = Evenement.APPROUVE
        ev.modere_par = request.user
        ev.save(update_fields=["statut", "modere_par"])
        if ev.cree_par:
            from .models import Notification
            Notification.objects.create(
                user=ev.cree_par, type="evenement_approuve",
                texte=f"Ton événement « {ev.titre} » a été approuvé et est maintenant visible.",
                lien=f"/calendrier/{ev.pk}/",
            )
    elif action == "refuser":
        ev.statut = Evenement.REFUSE
        ev.modere_par = request.user
        ev.save(update_fields=["statut", "modere_par"])

    return redirect("/calendrier/")


@login_required
def file_moderation(request):
    """File de modération des événements proposés (admin)."""
    if not (request.user.is_staff or request.user.is_superuser):
        from django.http import HttpResponseForbidden
        return HttpResponseForbidden()

    proposes = Evenement.objects.filter(statut=Evenement.PROPOSE).select_related(
        "cree_par", "cree_par__profile",
    ).order_by("created")

    return render(request, "calendrier_moderation.html", {"proposes": proposes})


def export_ical(request):
    """Export iCal public — les membres s'abonnent depuis Google Calendar, Apple, etc."""
    events = Evenement.objects.filter(
        statut=Evenement.APPROUVE, visibilite=Evenement.COMMUNAUTE,
    ).order_by("date_debut")[:200]

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Almanak//NeoVillage//FR",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:NeoVillage",
        "X-WR-TIMEZONE:America/Montreal",
    ]

    for ev in events:
        dtstart = ev.date_debut.strftime("%Y%m%d")
        if ev.heure_debut:
            dtstart += "T" + ev.heure_debut.strftime("%H%M%S")

        dtend = ""
        if ev.date_fin:
            dtend = ev.date_fin.strftime("%Y%m%d")
            if ev.heure_fin:
                dtend += "T" + ev.heure_fin.strftime("%H%M%S")
        elif ev.heure_debut:
            from datetime import datetime, timedelta as td
            fin = datetime.combine(ev.date_debut, ev.heure_debut) + td(hours=2)
            dtend = fin.strftime("%Y%m%dT%H%M%S")
        else:
            dtend = (ev.date_debut + timedelta(days=1)).strftime("%Y%m%d")

        desc = (ev.description or "").replace("\n", "\\n").replace(",", "\\,")
        titre_esc = (ev.titre or "").replace(",", "\\,")

        lines.append("BEGIN:VEVENT")
        if ev.heure_debut:
            lines.append(f"DTSTART;TZID=America/Montreal:{dtstart}")
            lines.append(f"DTEND;TZID=America/Montreal:{dtend}")
        else:
            lines.append(f"DTSTART;VALUE=DATE:{dtstart}")
            lines.append(f"DTEND;VALUE=DATE:{dtend}")
        lines.append(f"SUMMARY:{titre_esc}")
        if ev.lieu:
            lines.append(f"LOCATION:{ev.lieu.replace(',', chr(92) + ',')}")
        if desc:
            lines.append(f"DESCRIPTION:{desc}")
        if ev.lien:
            lines.append(f"URL:{ev.lien}")
        lines.append(f"UID:ev-{ev.pk}@almanak.neovillage.org")
        lines.append(f"DTSTAMP:{ev.created.strftime('%Y%m%dT%H%M%SZ')}")
        lines.append("END:VEVENT")

    lines.append("END:VCALENDAR")

    content = "\r\n".join(lines)
    resp = HttpResponse(content, content_type="text/calendar; charset=utf-8")
    resp["Content-Disposition"] = 'inline; filename="neovillage.ics"'
    return resp


def calendrier_media(request, pk):
    """Sert la photo d'un événement du calendrier."""
    ev = Evenement.objects.filter(pk=pk).first()
    if not ev or not ev.image_relatif:
        raise Http404

    if ev.statut != Evenement.APPROUVE:
        if not request.user.is_authenticated:
            raise Http404
        est_admin = request.user.is_staff or request.user.is_superuser
        if ev.cree_par != request.user and not est_admin:
            raise Http404

    chemin, _ = resoudre_chemin_sur(_racine_medias_calendrier(), ev.image_relatif)
    if not chemin or not chemin.is_file():
        raise Http404

    resp = FileResponse(open(chemin, "rb"), content_type="image/jpeg")
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "public, max-age=300"
    return resp


def api_calendrier_communaute(request):
    """Événements communautaires approuvés (JSON) — CORS ouvert, public."""
    if request.method == "OPTIONS":
        resp = HttpResponse()
        resp["Access-Control-Allow-Origin"] = "*"
        resp["Access-Control-Allow-Methods"] = "GET, OPTIONS"
        return resp

    today = date.today()
    events = Evenement.objects.filter(
        statut=Evenement.APPROUVE, date_debut__gte=today - timedelta(days=7),
    ).exclude(visibilite=Evenement.PERSONNEL).select_related(
        "cree_par", "cree_par__profile",
    )[:50]

    result = []
    for ev in events:
        nom = ""
        if ev.cree_par:
            p = getattr(ev.cree_par, "profile", None)
            nom = (p.nom_artiste if p else "") or ev.cree_par.first_name or ""
        entry = {
            "id": ev.pk,
            "titre": ev.titre,
            "lieu": ev.lieu,
            "date_debut": ev.date_debut.isoformat(),
            "heure": ev.heure_fmt(),
            "lien": ev.lien,
            "description": ev.description[:200],
            "cree_par": nom,
            "visibilite": ev.visibilite,
        }
        if ev.image_relatif:
            entry["photo"] = f"/calendrier/{ev.pk}/photo/"
        result.append(entry)

    resp = JsonResponse({"evenements": result})
    resp["Access-Control-Allow-Origin"] = "*"
    resp["Access-Control-Allow-Methods"] = "GET, OPTIONS"
    return resp
