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
from django.shortcuts import redirect, render

from . import medias
from .models import QUESTIONS_QDJ, QuestionVillage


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


def creer_question_village(auteur, texte, phrase_cle="", video=None, thumbnail=None):
    """Valide et enregistre une nouvelle question citoyenne destinée au village."""
    texte_propre = " ".join((texte or "").split())[:240]
    phrase_finale, source = resoudre_phrase_cle(texte_propre, phrase_cle)
    slug = _generer_slug_question(texte_propre)
    qv = QuestionVillage.objects.create(
        slug=slug,
        auteur=auteur,
        texte=texte_propre,
        phrase_cle=phrase_finale,
        source_phrase_cle=source,
        publie=True,
    )
    if video:
        qv.video.save(f"{slug}.{video.name.rsplit('.', 1)[-1]}", video, save=False)
    if thumbnail:
        qv.thumbnail.save(f"{slug}-thumb.jpg", thumbnail, save=False)
    if video or thumbnail:
        qv.save(update_fields=["video", "thumbnail"])
    return qv


@login_required
def poser_question_village(request):
    """Formulaire mobile permettant à tout membre authentifié de poser une question au village."""
    saisie = {"texte": "", "phrase_cle": ""}
    erreur = ""

    if request.method == "POST":
        texte = " ".join(request.POST.get("texte", "").split())[:240]
        phrase_cle = " ".join(request.POST.get("phrase_cle", "").split())[:120]
        video_fichier = request.FILES.get("video")
        saisie = {"texte": texte, "phrase_cle": phrase_cle}

        if len(texte) < 8:
            erreur = "Écris une question claire d'au moins quelques mots pour le village."
        else:
            video_propre = None
            if video_fichier:
                video_propre, err_video = medias.preparer_video(video_fichier)
                if err_video:
                    erreur = err_video
            if not erreur:
                qv = creer_question_village(request.user, texte, phrase_cle, video=video_propre)
                flash.success(
                    request,
                    "Ta question est posée au village ✦ Tu peux déjà lancer la discussion en vidéo.",
                )
                return redirect(f"/questions/?q={qv.slug}")

    return render(request, "poser_question.html", {
        "saisie": saisie,
        "erreur": erreur,
    })
