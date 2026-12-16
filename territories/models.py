from datetime import date

from django.conf import settings
from django.db import models


def semaine_iso(jour=None):
    """« 2026-W49 » : la semaine ISO d'une date (aujourd'hui par défaut)."""
    jour = jour or date.today()
    annee, semaine, _ = jour.isocalendar()
    return f"{annee}-W{semaine:02d}"


class NouvelleMunicipale(models.Model):
    """Une nouvelle trouvée chez une municipalité ou une MRC, en attente de curation.

    Circuit : le script de collecte l'importe (à trier) → un admin la garde avec
    un résumé village, l'écarte ou la propose en dépêche → le superadmin valide
    la semaine → la revue hebdomadaire est générée pour neovillage.org.
    """

    A_TRIER = "a_trier"
    RETENUE = "retenue"
    ECARTEE = "ecartee"
    EN_DEPECHE = "en_depeche"
    STATUTS = [
        (A_TRIER, "À trier"),
        (RETENUE, "Retenue"),
        (ECARTEE, "Écartée"),
        (EN_DEPECHE, "Proposée en dépêche"),
    ]

    SOURCES = [("rss", "Flux RSS"), ("page", "Page Actualités"), ("courriel", "Courriel")]

    MUNICIPALE = "municipale"
    MOUVEMENTS = "mouvements"
    RUBRIQUES = [(MUNICIPALE, "Municipalités et MRC"), (MOUVEMENTS, "Mouvements du Nouvel Altermondialisme")]

    url = models.URLField(max_length=600, unique=True)
    titre = models.CharField(max_length=400)
    emetteur = models.CharField(max_length=200)
    village = models.CharField(max_length=120, blank=True)
    mrc = models.CharField(max_length=120, blank=True)
    date_publication = models.DateField(null=True, blank=True)
    extrait = models.TextField(blank=True)
    source_type = models.CharField(max_length=20, choices=SOURCES, default="rss")
    rubrique = models.CharField(max_length=20, choices=RUBRIQUES, default=MUNICIPALE, db_index=True)

    statut = models.CharField(max_length=20, choices=STATUTS, default=A_TRIER)
    resume_village = models.TextField(blank=True)
    embargo = models.DateTimeField(null=True, blank=True)
    semaine = models.CharField(max_length=10, blank=True, db_index=True)
    cure_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="nouvelles_curees",
    )
    cure_le = models.DateTimeField(null=True, blank=True)
    validee = models.BooleanField(default=False)

    importee_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["mrc", "-date_publication", "titre"]
        verbose_name = "nouvelle municipale"
        verbose_name_plural = "nouvelles municipales"

    def __str__(self):
        return f"{self.titre} ({self.emetteur})"


class CommentaireSite(models.Model):
    """Annotation en temps réel posée par un éditeur/superadmin sur neovillage.org ou almanak.neovillage.org.

    Permet de naviguer le site en direct, cliquer sur n'importe quel élément ou section,
    et consigner une remarque (texte ou dictée vocale) directement exploitable comme retouche
    #siteneovillage par Yonathan, Alma et Claude.
    """

    DESIGN = "design"
    TEXTE = "texte"
    BUG = "bug"
    IDEE = "idee"
    RETIRER = "retirer"
    CATEGORIES = [
        (DESIGN, "Design"),
        (TEXTE, "Texte"),
        (BUG, "Bug"),
        (IDEE, "Idée"),
        (RETIRER, "À retirer"),
    ]

    OUVERT = "ouvert"
    RESOLU = "resolu"
    ARCHIVE = "archive"
    STATUTS = [
        (OUVERT, "Ouvert"),
        (RESOLU, "Résolu"),
        (ARCHIVE, "Archivé"),
    ]

    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="commentaires_site",
    )
    domaine = models.CharField(max_length=120, default="neovillage.org", db_index=True)
    chemin = models.CharField(max_length=300, default="/", db_index=True)
    selecteur = models.CharField(max_length=300, blank=True, default="")
    extrait = models.CharField(max_length=240, blank=True, default="")
    viewport = models.CharField(max_length=64, blank=True, default="")
    categorie = models.CharField(max_length=24, choices=CATEGORIES, default=IDEE)
    texte = models.TextField(max_length=2000, blank=True, default="")
    audio_relatif = models.CharField(max_length=255, blank=True, default="")
    audio_mime = models.CharField(max_length=64, blank=True, default="")
    audio_duree_s = models.PositiveIntegerField(null=True, blank=True)
    transcription = models.TextField(blank=True, default="")
    capture_relatif = models.CharField(max_length=255, blank=True, default="")
    capture_mime = models.CharField(max_length=64, blank=True, default="")
    consentement_loi25 = models.BooleanField(default=True)
    statut = models.CharField(max_length=16, choices=STATUTS, default=OUVERT, db_index=True)
    resolu_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="commentaires_site_resolus",
    )
    resolu_le = models.DateTimeField(null=True, blank=True)
    cree_le = models.DateTimeField(auto_now_add=True)
    modifie_le = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-cree_le"]
        verbose_name = "commentaire de revue du site"
        verbose_name_plural = "commentaires de revue du site"

    def __str__(self):
        return f"[{self.get_categorie_display()}] {self.domaine}{self.chemin} — {self.texte[:60]}"
