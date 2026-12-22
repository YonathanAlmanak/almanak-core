"""Anniversaires (22/12/26) — se fêter pour se reconnaître.

Remplace l'Orenda Score au tableau de bord : pas de note collée sur une personne, mais un
rituel. Le jour de la fête de quelqu'un, le village lui écrit ce qu'il reconnaît chez elle.
Chaque mot de fête est un fil entre deux personnes (toile de reliance, Q726).

On ne garde que le jour et le mois : jamais l'année, donc jamais l'âge.
"""
import calendar
import datetime
import re

from django.utils import timezone

MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet",
        "août", "septembre", "octobre", "novembre", "décembre"]
HORIZON_JOURS = 14


def lire_date_fete(texte):
    """« 14/03 », « 14-3 » ou « 14 mars » → (14, 3). Vide ou invalide → (None, None)."""
    texte = (texte or "").strip().lower()
    m = re.fullmatch(r"(\d{1,2})\s*[/\-. ]\s*(\d{1,2})", texte)
    if m:
        jour, mois = int(m.group(1)), int(m.group(2))
    else:
        m = re.fullmatch(r"(\d{1,2})\s+([a-zéû]+)", texte)
        if not m or m.group(2) not in MOIS:
            return None, None
        jour, mois = int(m.group(1)), MOIS.index(m.group(2)) + 1
    if not 1 <= mois <= 12:
        return None, None
    # 2000 est bissextile : le 29 février est accepté.
    if not 1 <= jour <= calendar.monthrange(2000, mois)[1]:
        return None, None
    return jour, mois


def _fete_dans_annee(jour, mois, annee):
    """Le 29 février se fête le 28 les années non bissextiles."""
    if mois == 2 and jour == 29 and not calendar.isleap(annee):
        jour = 28
    return datetime.date(annee, mois, jour)


def prochaine_fete(jour, mois, aujourd_hui):
    d = _fete_dans_annee(jour, mois, aujourd_hui.year)
    if d < aujourd_hui:
        d = _fete_dans_annee(jour, mois, aujourd_hui.year + 1)
    return d


def _quand(jours, date):
    if jours == 0:
        return "aujourd'hui"
    if jours == 1:
        return "demain"
    if jours < 7:
        return f"dans {jours} jours"
    return f"le {date.day}{'er' if date.day == 1 else ''} {MOIS[date.month - 1]}"


def fetes_a_venir(viewer, aujourd_hui=None, horizon=HORIZON_JOURS):
    """Les fêtes des `horizon` prochains jours (aujourd'hui compris), sauf la sienne."""
    from .models import UserProfile, VoeuFete
    aujourd_hui = aujourd_hui or timezone.localdate()
    profils = (UserProfile.objects
               .filter(fete_jour__isnull=False, fete_mois__isnull=False, user__is_active=True)
               .exclude(user=viewer)
               .select_related("user"))
    fetes = []
    for p in profils:
        date = prochaine_fete(p.fete_jour, p.fete_mois, aujourd_hui)
        jours = (date - aujourd_hui).days
        if jours > horizon:
            continue
        fetes.append({
            "user": p.user,
            "nom": p.nom_artiste or p.user.first_name or p.user.username,
            "jours": jours,
            "date": date,
            "quand": _quand(jours, date),
            "annee": date.year,
        })
    deja = set(VoeuFete.objects
               .filter(source=viewer, cible__in=[f["user"] for f in fetes])
               .values_list("cible_id", "annee"))
    for f in fetes:
        f["deja"] = (f["user"].id, f["annee"]) in deja
    return sorted(fetes, key=lambda f: (f["jours"], f["nom"].lower()))


def est_sa_fete(profile, aujourd_hui=None):
    aujourd_hui = aujourd_hui or timezone.localdate()
    if not (profile.fete_jour and profile.fete_mois):
        return False
    return _fete_dans_annee(profile.fete_jour, profile.fete_mois, aujourd_hui.year) == aujourd_hui


def voeux_recus_aujourdhui(user, aujourd_hui=None):
    """Les mots reçus cette année, si c'est sa fête aujourd'hui ; sinon None."""
    from .models import VoeuFete
    aujourd_hui = aujourd_hui or timezone.localdate()
    profile = getattr(user, "profile", None)
    if profile is None or not est_sa_fete(profile, aujourd_hui):
        return None
    return list(VoeuFete.objects.filter(cible=user, annee=aujourd_hui.year)
                .select_related("source__profile"))


def annee_de_la_fete(profile, aujourd_hui=None):
    """L'année de la fête qu'on souhaite : la prochaine, ou celle d'aujourd'hui.
    Une fête passée depuis une semaine au plus compte encore (un mot en retard reste un mot)."""
    aujourd_hui = aujourd_hui or timezone.localdate()
    cette_annee = _fete_dans_annee(profile.fete_jour, profile.fete_mois, aujourd_hui.year)
    if 0 <= (aujourd_hui - cette_annee).days <= 7:
        return aujourd_hui.year
    return prochaine_fete(profile.fete_jour, profile.fete_mois, aujourd_hui).year


def voeu_ouvert(voeu, aujourd_hui=None):
    """Un mot s'ouvre le jour de la fête de l'année où il a été écrit."""
    aujourd_hui = aujourd_hui or timezone.localdate()
    if voeu.annee != aujourd_hui.year:
        return voeu.annee < aujourd_hui.year
    profile = getattr(voeu.cible, "profile", None)
    if profile is None or not profile.fete_mois:
        return True
    return _fete_dans_annee(profile.fete_jour, profile.fete_mois, voeu.annee) <= aujourd_hui


def voeux_ouverts(user, aujourd_hui=None):
    """Le carnet : les mots déjà ouverts, du plus récent au plus ancien."""
    from .models import VoeuFete
    voeux = (VoeuFete.objects.filter(cible=user)
             .select_related("cible__profile", "source__profile")
             .order_by("-annee", "-created"))
    return [v for v in voeux if voeu_ouvert(v, aujourd_hui)]


def appliquer_saisie_fete(request, profile):
    """Date de fête + case « rendre ma fête publique » (fiche et réglages).
    Retourne un message d'erreur si la date n'est pas comprise, sinon None."""
    saisie = request.POST.get("fete", "").strip()
    jour, mois = lire_date_fete(saisie)
    if saisie and mois is None:
        return "Date de fête non comprise : écris le jour et le mois, ex. 14/03."
    profile.fete_jour, profile.fete_mois = jour, mois
    profile.fete_publique = bool(mois) and request.POST.get("fete_publique") == "1"
    return None


def fetes_publiques_du_jour(aujourd_hui=None):
    """Q818 : les personnes qui fêtent aujourd'hui et l'ont rendu public (neovillage.org)."""
    from .models import JetonActivationProfil, UserProfile
    aujourd_hui = aujourd_hui or timezone.localdate()
    en_attente = JetonActivationProfil.objects.filter(utilise_le__isnull=True).values("user_id")
    profils = (UserProfile.objects
               .filter(fete_publique=True, fete_mois__isnull=False, user__is_active=True)
               .exclude(user_id__in=en_attente)
               .select_related("user"))
    return sorted((p for p in profils if est_sa_fete(p, aujourd_hui)),
                  key=lambda p: (p.nom_artiste or p.user.first_name or p.user.username).lower())
