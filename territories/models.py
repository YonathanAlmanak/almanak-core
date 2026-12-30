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


class SourceVeille(models.Model):
    """Source externe ou partenaire suivie pour alimenter les carrousels de neovillage.org.

    Gérée directement depuis /super-admin/sources/ (sans IA ni terminal) :
    YouTube, Substack, podcasts et flux RSS/Atom.
    """

    YOUTUBE = "youtube"
    SUBSTACK = "substack"
    PODCAST = "podcast"
    RSS = "rss"
    PLATEFORMES = [
        (YOUTUBE, "YouTube"),
        (SUBSTACK, "Substack"),
        (PODCAST, "Podcast"),
        (RSS, "Flux RSS / Atom"),
    ]

    ORIGINAL = "original"
    CHAINE_NEOVILLAGE = "chaine_neovillage"
    RESEAU = "reseau"
    STATUTS = [
        (ORIGINAL, "Original Néovillage"),
        (CHAINE_NEOVILLAGE, "Chaîne Néovillage (partenaire)"),
        (RESEAU, "Réseau élargi"),
    ]

    TYPES_CONTENU = [
        ("", "Automatique"),
        ("entrevue", "Entrevue"),
        ("reseau", "Réseau élargi"),
        ("texte", "Article / Texte"),
        ("balado", "Balado / Podcast"),
        ("video", "Vidéo"),
        ("chanson", "Chanson"),
    ]

    THEMES_CHOIX = [
        ("villages", "Villages & communauté"),
        ("ia", "IA & souveraineté"),
        ("autonomie", "Santé & autonomie"),
        ("culture", "Culture, art & sens"),
        ("economie", "Économie & territoire"),
    ]

    url = models.URLField(max_length=500, unique=True)
    nom = models.CharField(max_length=160)
    plateforme = models.CharField(max_length=20, choices=PLATEFORMES, default=YOUTUBE, db_index=True)
    statut = models.CharField(max_length=24, choices=STATUTS, default=RESEAU, db_index=True)
    type_force = models.CharField(max_length=20, choices=TYPES_CONTENU, blank=True, default="")
    themes = models.JSONField(default=list, blank=True)
    auto_publier = models.BooleanField(default=True)
    actif = models.BooleanField(default=True, db_index=True)
    max_elements = models.PositiveSmallIntegerField(default=8)
    note = models.CharField(max_length=300, blank=True, default="")
    derniere_sync = models.DateTimeField(null=True, blank=True)
    derniere_erreur = models.CharField(max_length=300, blank=True, default="")
    cree_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="sources_veille_creees",
    )
    cree_le = models.DateTimeField(auto_now_add=True)
    modifie_le = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["statut", "nom"]
        verbose_name = "source de veille"
        verbose_name_plural = "sources de veille"

    def __str__(self):
        return f"[{self.get_plateforme_display()}] {self.nom}"


class ContenuVeille(models.Model):
    """Élément collecté depuis une SourceVeille, exposé dans /api/catalogue/ lorsqu'il est publié."""

    EN_ATTENTE = "en_attente"
    PUBLIE = "publie"
    ECARTE = "ecarte"
    ETATS = [
        (EN_ATTENTE, "À approuver"),
        (PUBLIE, "Publié"),
        (ECARTE, "Écarté"),
    ]

    source = models.ForeignKey(
        SourceVeille,
        on_delete=models.CASCADE,
        related_name="contenus",
    )
    lien = models.URLField(max_length=500, unique=True)
    plateforme = models.CharField(max_length=20, default="youtube")
    type = models.CharField(max_length=20, default="reseau", db_index=True)
    statut_source = models.CharField(max_length=24, default="reseau", db_index=True)
    titre = models.CharField(max_length=240)
    date_publication = models.CharField(max_length=10, blank=True, default="", db_index=True)
    resume = models.TextField(blank=True, default="")
    image = models.URLField(max_length=500, blank=True, default="")
    youtube_id = models.CharField(max_length=24, blank=True, default="", db_index=True)
    audio_url = models.URLField(max_length=500, blank=True, default="")
    signature = models.CharField(max_length=160, blank=True, default="")
    themes = models.JSONField(default=list, blank=True)
    etat = models.CharField(max_length=16, choices=ETATS, default=PUBLIE, db_index=True)
    cree_le = models.DateTimeField(auto_now_add=True)
    modifie_le = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date_publication", "-cree_le"]
        verbose_name = "contenu collecté"
        verbose_name_plural = "contenus collectés"

    def __str__(self):
        return f"[{self.etat}] {self.titre[:60]}"


class PublicationMur(models.Model):
    """Publication sur le Mur interne des pionniers (republication, texte ou capsule Micro Ouvert).

    Confidentialité (Loi 25) :
    - Interne entre pionniers parrainés par défaut (`visible_page_publique=False`).
    - L'auteur peut activer/retirer à tout moment l'affichage sur sa page publique (`/p/<username>/`).
    - Si l'auteur coche `propose_neovillage=True`, la rédaction peut approuver en 1 clic
      (`statut_editorial='publie_site'`) pour faire remonter la publication dans `/api/catalogue/`
      et les carrousels de `neovillage.org`.
    """

    TEXTE = "texte"
    REPUBLICATION = "republication"
    MICRO_OUVERT = "micro_ouvert"
    TYPES = [
        (TEXTE, "Texte"),
        (REPUBLICATION, "Republication"),
        (MICRO_OUVERT, "Vidéo / Micro Ouvert"),
    ]

    INTERNE = "interne"
    EN_ATTENTE = "en_attente"
    PUBLIE_SITE = "publie_site"
    ECARTE = "ecarte"
    STATUTS_EDITORIAUX = [
        (INTERNE, "Interne seulement"),
        (EN_ATTENTE, "Proposé pour neovillage.org"),
        (PUBLIE_SITE, "Publié sur neovillage.org"),
        (ECARTE, "Écarté de neovillage.org"),
    ]

    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="publications_mur",
    )
    type = models.CharField(max_length=20, choices=TYPES, default=TEXTE, db_index=True)
    titre = models.CharField(max_length=180, blank=True, default="")
    texte = models.TextField(max_length=2500, blank=True, default="")

    # Republication (lien YouTube, Substack, article web)
    lien = models.URLField(max_length=500, blank=True, default="")
    titre_lien = models.CharField(max_length=220, blank=True, default="")
    image_lien = models.URLField(max_length=500, blank=True, default="")
    youtube_id = models.CharField(max_length=24, blank=True, default="", db_index=True)

    # Photo téléversée (stockée hors /media/ dans /opt/almanak/data/mur, EXIF supprimé)
    image_relatif = models.CharField(max_length=255, blank=True, default="")
    image_mime = models.CharField(max_length=64, blank=True, default="")

    # Liaison facultative avec une capsule Micro Ouvert (profiles.ReponseQDJ)
    reponse_qdj = models.ForeignKey(
        "profiles.ReponseQDJ",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="publications_mur",
    )

    theme = models.CharField(max_length=24, blank=True, default="", db_index=True)

    # Double clé Loi 25
    visible_page_publique = models.BooleanField(default=False, db_index=True)
    propose_neovillage = models.BooleanField(default=False, db_index=True)
    statut_editorial = models.CharField(
        max_length=20, choices=STATUTS_EDITORIAUX, default=INTERNE, db_index=True,
    )
    approuve_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="publications_mur_approuvees",
    )
    approuve_le = models.DateTimeField(null=True, blank=True)

    cree_le = models.DateTimeField(auto_now_add=True, db_index=True)
    modifie_le = models.DateTimeField(auto_now=True)

    # La conversation vit dans la voûte commune du village (décision de Steve, 22/12/26) ;
    # la base n'en est que l'index. Vrai tant que la voûte n'a pas reçu la dernière version.
    voute_en_attente = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ["-cree_le"]
        verbose_name = "publication du Mur"
        verbose_name_plural = "publications du Mur"

    def titre_affiche(self) -> str:
        if self.titre:
            return self.titre
        if self.titre_lien:
            return self.titre_lien
        if self.texte:
            premiere = self.texte.strip().splitlines()[0]
            return premiere[:110] + ("…" if len(premiere) > 110 else "")
        return "Publication"

    def __str__(self):
        return f"[{self.get_type_display()}] {self.auteur.username} — {self.titre_affiche()[:50]}"


class CommentaireMur(models.Model):
    """Commentaire court posé par un pionnier parrainé sous une publication du Mur.

    Un commentaire retiré par son auteur garde sa place dans le fil (retire=True),
    affiché « commentaire retiré » dans la voûte et l'interface. Le groupe garde la
    conversation (principe « confié »), l'auteur garde ses droits (Loi 25).
    """

    publication = models.ForeignKey(
        PublicationMur,
        on_delete=models.CASCADE,
        related_name="commentaires",
    )
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="commentaires_mur",
    )
    texte = models.TextField(max_length=600)
    retire = models.BooleanField(default=False, db_index=True)
    retire_le = models.DateTimeField(null=True, blank=True)
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["cree_le"]
        verbose_name = "commentaire du Mur"
        verbose_name_plural = "commentaires du Mur"

    def __str__(self):
        return f"{self.auteur.username} sur #{self.publication_id}"


class ResonanceMur(models.Model):
    """Réaction sobre (Résonance) d'un pionnier sur une publication du Mur — sans compteur d'ego."""

    publication = models.ForeignKey(
        PublicationMur,
        on_delete=models.CASCADE,
        related_name="resonances",
    )
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="resonances_mur",
    )
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["publication", "auteur"], name="unique_resonance_mur_auteur"),
        ]
        ordering = ["cree_le"]
        verbose_name = "résonance du Mur"
        verbose_name_plural = "résonances du Mur"

    def __str__(self):
        return f"Résonance {self.auteur.username} → #{self.publication_id}"


class ConsentementRobot(models.Model):
    """Consentement d'un pionnier pour qu'un robot accède à un dossier de sa voûte.

    Table de permissions — avis du Grand Conseil, 29 décembre 2026 :
    « Le serveur ne lit que ce que la personne a permis, dossier par dossier
    et geste par geste. »

    Le robot village n'a pas besoin de ce consentement : il n'accède qu'aux
    dossiers communautaires partagés (Mur/, Réseau/), pas aux voûtes privées.
    Ce modèle sert aux robots bibliothécaire et Alma.
    """

    ROBOT_BIBLIOTHECAIRE = "bibliothecaire"
    ROBOT_ALMA = "alma"
    ROBOTS = [
        (ROBOT_BIBLIOTHECAIRE, "Robot bibliothécaire (en-têtes, sans IA)"),
        (ROBOT_ALMA, "Robot Alma (IA, lecture des dossiers permis)"),
    ]

    ACTION_LIRE = "lire"
    ACTION_ANALYSER = "analyser"
    ACTION_RESUMER = "resumer"
    ACTION_PARTAGER = "partager"
    ACTION_PUBLIER = "publier"
    ACTIONS = [
        (ACTION_LIRE, "Lire"),
        (ACTION_ANALYSER, "Analyser"),
        (ACTION_RESUMER, "Résumer"),
        (ACTION_PARTAGER, "Partager"),
        (ACTION_PUBLIER, "Publier"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="consentements_robot",
    )
    robot = models.CharField(max_length=20, choices=ROBOTS, db_index=True)
    dossier = models.CharField(
        max_length=60,
        help_text="Dossier de la voûte (ex. 4-Ressources, 5-Archives)",
    )
    action = models.CharField(max_length=20, choices=ACTIONS)
    accorde = models.BooleanField(default=False)
    cree_le = models.DateTimeField(auto_now_add=True)
    modifie_le = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "robot", "dossier", "action"],
                name="unique_consentement_robot",
            ),
        ]
        ordering = ["user", "robot", "dossier", "action"]
        verbose_name = "consentement robot (voûte)"
        verbose_name_plural = "consentements robot (voûte)"

    def __str__(self):
        etat = "✓" if self.accorde else "✗"
        return f"{etat} {self.user.username} → {self.robot} · {self.dossier} · {self.action}"


class SuiviMur(models.Model):
    """Une personne suit une publication : elle reçoit une fiche de renvoi dans sa voûte.

    L'auteur suit sa publication d'office, et commenter vaut suivre.
    """

    publication = models.ForeignKey(
        PublicationMur,
        on_delete=models.CASCADE,
        related_name="suivis",
    )
    personne = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="suivis_mur",
    )
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["publication", "personne"], name="unique_suivi_mur_personne"),
        ]
        verbose_name = "suivi du Mur"
        verbose_name_plural = "suivis du Mur"

    def __str__(self):
        return f"{self.personne.username} suit #{self.publication_id}"
