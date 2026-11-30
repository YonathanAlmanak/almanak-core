"""
Les dépôts dans la voûte (30/11/26).

La base d'Almanak est la source ; la voûte reçoit une copie lisible et étiquetée :
    Almanak/1-Inbox/2026-11-30 — Titre/
        dépôt.md      (étiquettes en tête, puis le texte)
        fichiers…
Un refus de Nextcloud ne bloque jamais un dépôt : voute_le reste vide, et la
commande reparer_voutes réessaie à chaque déploiement.
"""
import json
import logging
import mimetypes
import re
import threading

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from config.nextcloud import VouteAdapter

from .models import OffreCulturelle, UserProfile

logger = logging.getLogger(__name__)


def nom_sur(texte, limite=80):
    """Un nom de fichier ou de dossier accepté partout."""
    propre = re.sub(r'[\\/:*?"<>|#\x00-\x1f]+', " ", texte or "")
    propre = re.sub(r"\s+", " ", propre).strip(" .")
    return propre[:limite].strip(" .") or "Sans titre"


def assurer_voute(profile):
    """Crée et partage la voûte si ce n'est pas fait. N'affirme jamais un succès non vérifié."""
    if not profile.nc_username:
        return False
    if profile.voute_initialisee:
        return True
    prenom = profile.user.first_name or profile.user.username
    adapter = VouteAdapter(profile)
    if profile.is_collaborateur():
        parrain = profile.parrain
        ok = adapter.creer_structure_collaborateur(
            prenom=prenom, parrain=(parrain.first_name or parrain.username) if parrain else "")
    else:
        ok = adapter.creer_structure(prenom=prenom)
    if ok:
        adapter.ecrire_index()
        profile.voute_initialisee = True
        profile.save(update_fields=["voute_initialisee"])
    return ok


def fiche(offre):
    """Le dépôt en Markdown, avec ses étiquettes."""
    profile = offre.user.profile
    q = lambda v: json.dumps(v, ensure_ascii=False)  # guillemets sûrs en YAML
    if not offre.publie:
        statut = "retiré"
    elif offre.visible_sur_portrait():
        statut = "publié"
    else:
        statut = "en relecture"
    natures = offre.natures()
    lignes = [
        "---",
        "type: depot",
        f"titre: {q(offre.titre)}",
        f"categorie: {offre.type}",
        f"natures: {q(natures)}",
        f"tags: {q(['almanak', 'depot'] + natures)}",
        f"auteur: {q(profile.nom_artiste or offre.user.first_name or offre.user.username)}",
        f"village: {q(profile.village)}",
        f"created: {timezone.localtime(offre.created).date().isoformat()}",
        "status: à trier",  # le classement commun ; la parution est à part
        f"parution: {q(statut)}",
        "---", "", f"# {offre.titre}", "",
    ]
    if offre.description:
        lignes += [offre.description, ""]
    for i, f in enumerate(offre.fichiers.all(), 1):
        lignes.append(("!" if f.est_image() else "") + f"[[{i:02d} {nom_sur(f.nom, 120)}]]")
    return "\n".join(lignes) + "\n"


def copier_depot(offre):
    """Copie un dépôt dans la voûte de son auteur. True seulement si tout est arrivé."""
    profile = UserProfile.objects.filter(user=offre.user).first()
    if profile is None or not assurer_voute(profile):
        return False
    adapter = VouteAdapter(profile)
    if not offre.voute_chemin:
        jour = timezone.localtime(offre.created).date().isoformat()
        offre.voute_chemin = f"Almanak/1-Inbox/{jour} — {nom_sur(offre.titre, 60)} ({offre.pk})"
        OffreCulturelle.objects.filter(pk=offre.pk).update(voute_chemin=offre.voute_chemin)
    ok = adapter.ecrire(f"{offre.voute_chemin}/dépôt.md", fiche(offre))
    if ok and offre.voute_le is None:
        for i, f in enumerate(offre.fichiers.all(), 1):
            with f.fichier.open("rb") as flux:
                mime = mimetypes.guess_type(f.nom)[0] or "application/octet-stream"
                ok = adapter.deposer(f"{offre.voute_chemin}/{i:02d} {nom_sur(f.nom, 120)}",
                                     flux.read(), mime) and ok
    if ok:
        adapter.ecrire_index()
        offre.voute_le = timezone.now()
        OffreCulturelle.objects.filter(pk=offre.pk).update(voute_le=offre.voute_le)
    return ok


def _tache(pk):
    try:
        offre = OffreCulturelle.objects.select_related("user").filter(pk=pk).first()
        if offre and not copier_depot(offre):
            logger.warning("Dépôt %s : pas encore dans la voûte, à réessayer.", pk)
    except Exception:
        logger.exception("Dépôt %s : copie vers la voûte impossible", pk)
    finally:
        connection.close()


def copier_en_arriere_plan(pk):
    if not settings.VOUTES_ACTIVES:
        return
    transaction.on_commit(lambda: threading.Thread(target=_tache, args=(pk,), daemon=True).start())
