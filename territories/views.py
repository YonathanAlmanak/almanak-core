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


def _url_sure(url):
    """Une URL d'article affichable : http(s) avec hôte, sans caractère de contrôle."""
    from urllib.parse import urlsplit
    if not isinstance(url, str) or not url or any(ord(c) <= 32 for c in url):
        return False
    try:
        morceaux = urlsplit(url)
        return morceaux.scheme in ("http", "https") and bool(morceaux.hostname)
    except ValueError:
        return False


def _par_mrc(qs):
    groupes = []
    for mrc, items in groupby(qs, key=lambda n: n.mrc):
        liste = list(items)
        for item in liste:
            item.url_sure = item.url if _url_sure(item.url) else ""
        groupes.append((mrc or "Sans MRC", liste))
    return groupes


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
    retour = request.POST.get("retour") or f"/revue/?semaine={semaine}&rubrique={nouvelle.rubrique}"
    if not retour.startswith("/revue/"):
        retour = "/revue/"
    resume = request.POST.get("resume_village")
    if action in ("garder", "depeche"):
        nouvelle.statut = N.RETENUE if action == "garder" else N.EN_DEPECHE
        if resume is not None and resume.strip():
            nouvelle.resume_village = resume.strip()
        nouvelle.semaine = semaine
    elif action == "ecarter":
        nouvelle.statut = N.ECARTEE
    elif action == "remettre":
        nouvelle.statut = N.A_TRIER
        nouvelle.semaine = ""
        nouvelle.validee = False
    elif action == "resumer":
        # Écrire ou corriger le résumé village d'une nouvelle déjà gardée (sans changer le tri).
        nouvelle.resume_village = (resume or "").strip()
        nouvelle.save(update_fields=["resume_village"])
        return JsonResponse({"ok": True}) if _par_fetch(request) else redirect(retour)
    else:
        return JsonResponse({"erreur": "action inconnue"}, status=400) if _par_fetch(request) else redirect(retour)
    nouvelle.cure_par = request.user
    nouvelle.cure_le = timezone.now()
    nouvelle.save()
    if _par_fetch(request):
        return JsonResponse({"ok": True, "id": nouvelle.pk, "statut": nouvelle.statut,
                             "reste": N.objects.filter(rubrique=nouvelle.rubrique, statut=N.A_TRIER).count()})
    return redirect(retour)


def _par_fetch(request):
    return request.headers.get("X-Requested-With") == "fetch"


@editeur_requis
def revue_tri(request):
    """Tri « à la Tinder » : une carte à la fois. Droite = garder, gauche = écarter, haut = dépêche."""
    rubrique = request.GET.get("rubrique") if request.GET.get("rubrique") in dict(N.RUBRIQUES) else N.MUNICIPALE
    qs = N.objects.filter(rubrique=rubrique, statut=N.A_TRIER).order_by("-date_publication", "id")
    cartes = [{
        "id": n.pk, "titre": n.titre, "emetteur": n.emetteur, "village": n.village, "groupe": n.mrc,
        "date": n.date_publication.strftime("%d/%m/%Y") if n.date_publication else "",
        "extrait": n.extrait[:420], "url": n.url if _url_sure(n.url) else "", "source": n.get_source_type_display(),
    } for n in qs[:60]]
    onglets = [(code, nom, N.objects.filter(rubrique=code, statut=N.A_TRIER).count()) for code, nom in N.RUBRIQUES]
    return render(request, "revue_tri.html", {
        "rubrique": rubrique, "onglets": onglets, "cartes": cartes,
        "total": qs.count(), "semaine": semaine_iso(),
    })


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
        if not _url_sure(url) or not titre:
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


def api_decisions(request):
    """Toutes les décisions de tri (gardées, en dépêche, écartées), pour entraîner le tri automatique.
    La base reste la source ; le PC en fait une copie dans la voûte (dossiers Gardées / Écartées)."""
    if not _jeton_valide(request):
        return _refus()
    qs = N.objects.exclude(statut=N.A_TRIER).exclude(cure_le=None).select_related("cure_par").order_by("cure_le")
    return JsonResponse({"decisions": [{
        "id": n.pk,
        "decision": "gardee" if n.statut in (N.RETENUE, N.EN_DEPECHE) else "ecartee",
        "en_depeche": n.statut == N.EN_DEPECHE,
        "rubrique": n.rubrique,
        "titre": n.titre,
        "emetteur": n.emetteur,
        "village": n.village,
        "groupe": n.mrc,
        "date_publication": n.date_publication.isoformat() if n.date_publication else None,
        "extrait": n.extrait,
        "url": n.url,
        "source_type": n.source_type,
        "resume_village": n.resume_village,
        "cure_par": n.cure_par.username if n.cure_par else "",
        "cure_le": n.cure_le.isoformat(),
    } for n in qs]})
