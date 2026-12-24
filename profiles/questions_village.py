"""Questions citoyennes posées au village (Micro Ouvert — NeoVillage).

Architecture prévue pour l'évolution :
- En v1, la « Phrase-clé » facultative est saisie manuellement par le membre
  (`source_phrase_cle = "membre"`).
- Le point d'extension `generer_phrase_cle_ia(texte_question)` est prêt à recevoir
  ultérieurement un service de synthèse IA (`source_phrase_cle = "ia"`) sans aucune
  migration de base ni modification des vues ou des gabarits. Aucune automatisation IA
  n'est exécutée dans cette version.
"""
import re
import unicodedata

from django.contrib import messages as flash
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from . import images, medias
from .models import QUESTIONS_QDJ, QuestionVedette, QuestionVillage


def _nettoyer_contexte(texte):
    """Préserve les sauts de ligne utiles sans espaces superflus (500 car. max)."""
    lignes = [" ".join(ligne.split()) for ligne in (texte or "").splitlines()]
    propre = "\n".join(ligne for ligne in lignes if ligne)
    return propre[:500]


def _nettoyer_amorces(texte):
    """Normalise jusqu'à 4 amorces de phrases (une par ligne, 400 car. max)."""
    lignes = []
    for brut in (texte or "").splitlines():
        propre = " ".join(brut.strip().lstrip("•-*—–").split())[:140]
        if propre:
            lignes.append(propre)
        if len(lignes) >= 4:
            break
    return "\n".join(lignes)[:400]


def _est_admin_question(user):
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    profil = getattr(user, "profile", None)
    return bool(profil and profil.is_admin())


def generer_phrase_cle_ia(texte_question):
    """Point d'extension futur pour la génération automatique de phrase-clé par IA.

    Retourne volontairement ``None`` en v1 (saisie manuelle uniquement).
    """
    return None


def resoudre_phrase_cle(texte_question, phrase_cle_saisie=""):
    """Détermine la phrase-clé et sa source (`membre`, `ia` ou `aucune`)."""
    manuelle = " ".join((phrase_cle_saisie or "").split())[:120]
    if manuelle:
        return manuelle, QuestionVillage.SOURCE_MEMBRE

    auto = generer_phrase_cle_ia(texte_question)
    if auto:
        auto_propre = " ".join(str(auto).split())[:120]
        if auto_propre:
            return auto_propre, QuestionVillage.SOURCE_IA

    return "", QuestionVillage.SOURCE_AUCUNE


def _generer_slug_question(texte):
    ids_reserves = {q["id"] for q in QUESTIONS_QDJ}
    ascii_txt = unicodedata.normalize("NFKD", texte or "").encode("ascii", "ignore").decode("ascii")
    base = re.sub(r"[^a-z0-9]+", "-", ascii_txt.lower()).strip("-")[:36] or "question"
    racine = f"qv-{base}"[:44].rstrip("-")
    candidat = racine
    n = 2
    while candidat in ids_reserves or QuestionVillage.objects.filter(slug=candidat).exists():
        suffixe = f"-{n}"
        candidat = f"{racine[: 50 - len(suffixe)]}{suffixe}"
        n += 1
    return candidat


def creer_question_village(
    auteur,
    texte,
    phrase_cle="",
    video=None,
    thumbnail=None,
    contexte="",
    amorces="",
    porteur_nom="",
    porteur_village="",
    porteur_photo=None,
    mettre_en_vedette=False,
):
    """Valide et enregistre une nouvelle question citoyenne destinée au village."""
    texte_propre = " ".join((texte or "").split())[:240]
    phrase_finale, source = resoudre_phrase_cle(texte_propre, phrase_cle)
    contexte_propre = _nettoyer_contexte(contexte)
    amorces_propres = _nettoyer_amorces(amorces)
    nom_propre = " ".join((porteur_nom or "").split())[:80]
    village_propre = " ".join((porteur_village or "").split())[:100]
    slug = _generer_slug_question(texte_propre)

    with transaction.atomic():
        qv = QuestionVillage.objects.create(
            slug=slug,
            auteur=auteur,
            texte=texte_propre,
            phrase_cle=phrase_finale,
            contexte=contexte_propre,
            amorces=amorces_propres,
            porteur_nom=nom_propre,
            porteur_village=village_propre,
            source_phrase_cle=source,
            publie=True,
        )
        champs_medias = []
        if video:
            ext = video.name.rsplit(".", 1)[-1] if "." in video.name else "mp4"
            qv.video.save(f"{slug}.{ext}", video, save=False)
            champs_medias.append("video")
        if thumbnail:
            qv.thumbnail.save(f"{slug}-thumb.jpg", thumbnail, save=False)
            champs_medias.append("thumbnail")
        if porteur_photo:
            qv.porteur_photo.save(f"{slug}-porteur.jpg", porteur_photo, save=False)
            champs_medias.append("porteur_photo")
        if champs_medias:
            qv.save(update_fields=champs_medias)
        if mettre_en_vedette:
            QuestionVedette.objects.filter(active=True).update(active=False)
            QuestionVedette.objects.create(
                question_id=qv.slug,
                question_texte=qv.texte,
                active=True,
            )
    return qv


@login_required
@require_POST
def mettre_question_en_vedette(request, slug):
    """Permet à un admin/superadmin de passer une QuestionVillage en Question de la semaine en 1 clic."""
    if not _est_admin_question(request.user):
        return HttpResponseForbidden("Réservé aux administrateurs du village.")
    qv = get_object_or_404(QuestionVillage, slug=slug, publie=True)
    with transaction.atomic():
        QuestionVedette.objects.filter(active=True).update(active=False)
        QuestionVedette.objects.create(
            question_id=qv.slug,
            question_texte=qv.texte,
            active=True,
        )
    flash.success(request, f"« {qv.texte[:70]} » est maintenant la Question de la semaine ✦")
    return redirect(f"/questions/?q={qv.slug}")


@login_required
def poser_question_village(request):
    """Formulaire mobile caméra d'abord pour poser une question au village."""
    est_admin = _est_admin_question(request.user)
    saisie = {
        "texte": "",
        "phrase_cle": "",
        "contexte": "",
        "amorces": "",
        "porteur_nom": "",
        "porteur_village": "",
        "mettre_en_vedette": False,
    }
    erreur = ""

    if request.method == "POST":
        texte = " ".join(request.POST.get("texte", "").split())[:240]
        phrase_cle = " ".join(request.POST.get("phrase_cle", "").split())[:120]
        contexte = _nettoyer_contexte(request.POST.get("contexte", ""))
        amorces = _nettoyer_amorces(request.POST.get("amorces", ""))
        porteur_nom = " ".join(request.POST.get("porteur_nom", "").split())[:80] if est_admin else ""
        porteur_village = " ".join(request.POST.get("porteur_village", "").split())[:100] if est_admin else ""
        mettre_en_vedette = bool(est_admin and request.POST.get("mettre_en_vedette") == "1")
        video_fichier = request.FILES.get("video")
        vignette_fichier = request.FILES.get("vignette")
        porteur_photo_fichier = request.FILES.get("porteur_photo") if est_admin else None
        saisie = {
            "texte": texte,
            "phrase_cle": phrase_cle,
            "contexte": contexte,
            "amorces": amorces,
            "porteur_nom": porteur_nom,
            "porteur_village": porteur_village,
            "mettre_en_vedette": mettre_en_vedette,
        }

        if len(texte) < 8:
            erreur = "Écris ta question en quelques mots pour le village."
        else:
            video_propre = None
            vignette_propre = None
            porteur_photo_propre = None
            try:
                if video_fichier:
                    video_propre, err_video = medias.preparer_video(video_fichier)
                    if err_video:
                        erreur = err_video
                    elif vignette_fichier:
                        vignette_propre = medias.vignette_propre(vignette_fichier)
                if not erreur and porteur_photo_fichier:
                    porteur_photo_propre, err_photo = images.preparer_image(porteur_photo_fichier, max_mo=5)
                    if err_photo:
                        erreur = err_photo
                if not erreur:
                    qv = creer_question_village(
                        request.user,
                        texte,
                        phrase_cle,
                        video=video_propre,
                        thumbnail=vignette_propre,
                        contexte=contexte,
                        amorces=amorces,
                        porteur_nom=porteur_nom,
                        porteur_village=porteur_village,
                        porteur_photo=porteur_photo_propre,
                        mettre_en_vedette=mettre_en_vedette,
                    )
                    if mettre_en_vedette:
                        flash.success(
                            request,
                            "Ta question est maintenant la Question de la semaine ✦",
                        )
                    else:
                        flash.success(
                            request,
                            "Ta question est posée au village ✦",
                        )
                    return redirect(f"/questions/?q={qv.slug}")
            finally:
                if video_propre is not None:
                    video_propre.nettoyer()

    resp = render(request, "poser_question.html", {
        "saisie": saisie,
        "erreur": erreur,
        "est_admin": est_admin,
        "video_max_mo": medias.VIDEO_MAX_MO,
    })
    resp["Permissions-Policy"] = "camera=(self), microphone=(self)"
    return resp
