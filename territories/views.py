"""Revue de presse municipale — tri par un admin, validation par le superadmin.

Page /revue/ : réservée aux admins (rôle ADMIN ou plus).
API /api/revue/... : protégée par le jeton admin (en-tête X-Admin-Token),
comme l'API des événements ; c'est le script de collecte du PC qui l'utilise.
"""
import json
from datetime import date
from itertools import groupby
from pathlib import Path

from django.conf import settings
from functools import wraps

from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from profiles.decorators import role_required
from profiles.models import UserProfile

from .models import NouvelleMunicipale, semaine_iso

N = NouvelleMunicipale


# ── Jeton ─────────────────────────────────────────────────────────────────────

def _fichier_jeton():
    return Path(getattr(settings, "ALMANAK_ADMIN_TOKEN_FILE", "/opt/almanak/data/.admin_token"))


def _jeton_valide(request):
    fichier = _fichier_jeton()
    attendu = fichier.read_text().strip() if fichier.exists() else ""
    return bool(attendu) and request.headers.get("X-Admin-Token", "") == attendu


def _refus():
    return JsonResponse({"erreur": "Non autorisé"}, status=403)


# ── Page de tri ───────────────────────────────────────────────────────────────

def editeur_requis(vue):
    """Admin ou superadmin qui porte le badge éditeur (rôle vérifié par role_required)."""
    @wraps(vue)
    def _vue(request, *args, **kwargs):
        if not request.user.profile.badge_editeur:
            return redirect("/profil/")
        return vue(request, *args, **kwargs)
    return role_required(UserProfile.ADMIN)(_vue)


def _par_mrc(qs):
    return [(mrc or "Sans MRC", list(items)) for mrc, items in groupby(qs, key=lambda n: n.mrc)]


@editeur_requis
def revue(request):
    semaine = request.GET.get("semaine") or semaine_iso()
    rubrique = request.GET.get("rubrique") if request.GET.get("rubrique") in dict(N.RUBRIQUES) else N.MUNICIPALE
    profil, _ = UserProfile.objects.get_or_create(user=request.user)
    a_trier = N.objects.filter(rubrique=rubrique, statut=N.A_TRIER).order_by("mrc", "-date_publication")
    retenues = N.objects.filter(rubrique=rubrique, semaine=semaine, statut__in=[N.RETENUE, N.EN_DEPECHE]).order_by("mrc", "-date_publication")
    onglets = [(code, nom, N.objects.filter(rubrique=code, statut=N.A_TRIER).count()) for code, nom in N.RUBRIQUES]
    return render(request, "revue.html", {
        "semaine": semaine,
        "rubrique": rubrique,
        "onglets": onglets,
        "a_trier": _par_mrc(a_trier),
        "nb_a_trier": a_trier.count(),
        "retenues": _par_mrc(retenues),
        "nb_retenues": retenues.count(),
        "semaine_validee": retenues.exists() and not retenues.filter(validee=False).exists(),
        "est_superadmin": profil.is_superadmin(),
    })


@require_POST
@editeur_requis
def revue_decider(request, pk):
    nouvelle = get_object_or_404(N, pk=pk)
    action = request.POST.get("action")
    semaine = request.POST.get("semaine") or semaine_iso()
    retour = f"/revue/?semaine={semaine}&rubrique={nouvelle.rubrique}"
    if action == "garder":
        nouvelle.statut = N.RETENUE
        nouvelle.resume_village = request.POST.get("resume_village", "").strip()
        nouvelle.semaine = semaine
    elif action == "depeche":
        nouvelle.statut = N.EN_DEPECHE
        nouvelle.resume_village = request.POST.get("resume_village", "").strip()
        nouvelle.semaine = semaine
    elif action == "ecarter":
        nouvelle.statut = N.ECARTEE
    elif action == "remettre":
        nouvelle.statut = N.A_TRIER
        nouvelle.semaine = ""
        nouvelle.validee = False
    else:
        return redirect(retour)
    nouvelle.cure_par = request.user
    nouvelle.cure_le = timezone.now()
    nouvelle.save()
    return redirect(retour)


@require_POST
@editeur_requis
@role_required(UserProfile.SUPERADMIN)
def revue_valider(request):
    semaine = request.POST.get("semaine") or semaine_iso()
    rubrique = request.POST.get("rubrique") if request.POST.get("rubrique") in dict(N.RUBRIQUES) else N.MUNICIPALE
    N.objects.filter(rubrique=rubrique, semaine=semaine, statut__in=[N.RETENUE, N.EN_DEPECHE]).update(validee=True)
    return redirect(f"/revue/?semaine={semaine}&rubrique={rubrique}")


# ── API pour le script de collecte ────────────────────────────────────────────

def _date(valeur):
    try:
        return date.fromisoformat(str(valeur)[:10]) if valeur else None
    except ValueError:
        return None


@csrf_exempt
@require_http_methods(["POST"])
def api_importer(request):
    """Reçoit {"nouvelles": [{url, titre, emetteur, village, mrc, date_publication, extrait, source_type}]}.
    Une URL déjà connue est ignorée (jamais écrasée : le tri humain est conservé)."""
    if not _jeton_valide(request):
        return _refus()
    try:
        donnees = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"erreur": "JSON invalide"}, status=400)
    crees, ignorees, rejetees = 0, 0, 0
    for item in donnees.get("nouvelles", []):
        url = (item.get("url") or "").strip()
        titre = (item.get("titre") or "").strip()
        if not url or not titre:
            rejetees += 1
            continue
        if N.objects.filter(url=url).exists():
            ignorees += 1
            continue
        N.objects.create(
            url=url[:600],
            titre=titre[:400],
            emetteur=(item.get("emetteur") or "")[:200],
            village=(item.get("village") or "")[:120],
            mrc=(item.get("mrc") or "")[:120],
            date_publication=_date(item.get("date_publication")),
            extrait=item.get("extrait") or "",
            source_type=item.get("source_type") if item.get("source_type") in dict(N.SOURCES) else "rss",
            rubrique=item.get("rubrique") if item.get("rubrique") in dict(N.RUBRIQUES) else N.MUNICIPALE,
        )
        crees += 1
    return JsonResponse({"ok": True, "creees": crees, "ignorees": ignorees, "rejetees": rejetees})


def api_semaine(request, semaine):
    """Les nouvelles retenues et validées d'une semaine, pour générer la page publique.
    Une nouvelle sous embargo (date future) n'est pas exportée."""
    if not _jeton_valide(request):
        return _refus()
    maintenant = timezone.now()
    rubrique = request.GET.get("rubrique") if request.GET.get("rubrique") in dict(N.RUBRIQUES) else N.MUNICIPALE
    qs = N.objects.filter(rubrique=rubrique, semaine=semaine, validee=True, statut__in=[N.RETENUE, N.EN_DEPECHE]).order_by("mrc", "-date_publication")
    sous_embargo = [n for n in qs if n.embargo and n.embargo > maintenant]
    nouvelles = [{
        "url": n.url,
        "titre": n.titre,
        "emetteur": n.emetteur,
        "village": n.village,
        "mrc": n.mrc,
        "date_publication": n.date_publication.isoformat() if n.date_publication else None,
        "resume_village": n.resume_village,
        "en_depeche": n.statut == N.EN_DEPECHE,
    } for n in qs if n not in sous_embargo]
    return JsonResponse({
        "semaine": semaine,
        "rubrique": rubrique,
        "validee": bool(nouvelles),
        "nouvelles": nouvelles,
        "sous_embargo": len(sous_embargo),
    })


def api_a_trier(request):
    """Le compte des nouvelles à trier, pour le brief du matin."""
    if not _jeton_valide(request):
        return _refus()
    semaine = semaine_iso()
    retenues = N.objects.filter(semaine=semaine, statut__in=[N.RETENUE, N.EN_DEPECHE])
    return JsonResponse({
        "a_trier": N.objects.filter(statut=N.A_TRIER).count(),
        "par_rubrique": {code: N.objects.filter(rubrique=code, statut=N.A_TRIER).count() for code, _ in N.RUBRIQUES},
        "semaine": semaine,
        "retenues": retenues.count(),
        "validee": retenues.exists() and not retenues.filter(validee=False).exists(),
    })
