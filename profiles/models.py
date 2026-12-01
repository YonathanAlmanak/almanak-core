from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone


class UserProfile(models.Model):
    MEMBER = 'member'
    ADMIN = 'admin'
    SUPERADMIN = 'superadmin'
    # Collaborateur (30/11/26) : invité sans Bidoo, entré par le lien d'un pionnier (son parrain).
    # Portrait, Questions / Micro ouvert, Le Parvis ; promu « member » à la remise de son Bidoo.
    COLLABORATEUR = 'collaborateur'
    ROLE_CHOICES = [
        (COLLABORATEUR, 'Collaborateur'),
        (MEMBER, 'Membre'),
        (ADMIN, 'Admin'),
        (SUPERADMIN, 'Superadmin'),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    nc_username = models.CharField(max_length=150, blank=True)
    nc_server = models.CharField(max_length=255, blank=True, default='atelier.neovillage.org')
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default=MEMBER)
    # Badge « éditeur » (30/11/26) : un admin ou un superadmin qui le porte a l'onglet Revue
    # (tri de la revue de presse). Le rôle donne le pouvoir, le badge donne la tâche.
    badge_editeur = models.BooleanField(default=False)
    # Chantier collaborateur : qui l'a invité, et quand il a accepté l'Entente de collaboration.
    parrain = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name='filleuls')
    entente_acceptee_le = models.DateTimeField(null=True, blank=True)

    # Champs de profil public (alimentent la vitrine /p/<username>/)
    photo = models.ImageField(upload_to='photos/', blank=True)
    photo_banniere = models.ImageField(upload_to='bannieres/', blank=True)
    nom_artiste = models.CharField(max_length=100, blank=True)
    village = models.CharField(max_length=100, blank=True)
    # Coordonnées du village (géolocalisées à l'enregistrement) : le point sur la carte du réseau.
    lat = models.FloatField(null=True, blank=True)
    lon = models.FloatField(null=True, blank=True)
    bio_courte = models.CharField(max_length=280, blank=True)
    passions = models.TextField(blank=True)
    experience = models.TextField(blank=True)
    relations_cherchees = models.TextField(blank=True)
    offre_culturelle = models.TextField(blank=True)

    # Suivi de l'onboarding : 0 = pas commencé, 1–8 = étape courante, 9 = terminé
    onboarding_etape = models.PositiveSmallIntegerField(default=0)

    # Widgets masqués sur le tableau de bord (IDs séparés par des virgules)
    widgets_caches = models.CharField(max_length=500, blank=True, default='babillard,sur-la-table,agenda')

    # Voûte Nextcloud — True si la structure Almanak/ a été créée
    voute_initialisee = models.BooleanField(default=False)

    # Voûte fédérée (Lot 2) — Nextcloud externe du pionnier
    nc_externe_url = models.CharField(max_length=255, blank=True)
    nc_externe_token = models.CharField(max_length=500, blank=True)  # Application Password NC

    # Profil "agence d'artistes" — champs publics (vitrine /p/<username>/)
    photo_action = models.ImageField(upload_to='photos/action/', blank=True)
    casquettes = models.TextField(blank=True)    # CSV : "Artiste, Entrepreneur, Père"
    specialites = models.TextField(blank=True)   # CSV : "Guitare, Menuiserie, Marketing"
    engagements = models.JSONField(default=list, blank=True)  # [{nom, type}]
    liens = models.JSONField(default=list, blank=True)        # [{type, label, url}]
    photos_carrousel = models.JSONField(default=list, blank=True)  # [{url, label}]
    # Sources actives + ordre du carousel public : ["liens","photos","qdj"] ou sous-ensemble
    carrousel_sources = models.JSONField(default=list, blank=True)

    # URL iCal du calendrier personnel (Google Calendar, Apple Calendar, etc.)
    ical_url = models.CharField(max_length=1000, blank=True)

    # Champ privé (jamais affiché publiquement)
    saboteur = models.TextField(blank=True)

    # Grille d'incarnation — dimensions académie, économie, mécénat
    peut_enseigner = models.TextField(blank=True)   # CSV : "Guitare, Comptabilité créative"
    je_cherche = models.TextField(blank=True)       # Ce que le pionnier cherche dans le réseau
    est_en_vedette = models.BooleanField(default=False)  # Pionnier mis en avant sur la page d'accueil
    derniere_activite = models.DateTimeField(null=True, blank=True)  # Pour le signal de décrochage

    def peut_enseigner_liste(self):
        return [t.strip() for t in self.peut_enseigner.split(',') if t.strip()]

    def pourcentage_profil(self):
        if self.is_collaborateur():
            # Son parcours ne demande que cinq choses : la barre doit pouvoir atteindre 100 %.
            faits = sum(1 for c in ('nom_artiste', 'village', 'bio_courte', 'offre_culturelle')
                        if getattr(self, c, '').strip()) + (1 if self.photo else 0)
            return faits * 20
        champs_texte = ['nom_artiste', 'village', 'bio_courte', 'passions',
                        'experience', 'relations_cherchees', 'offre_culturelle',
                        'casquettes', 'specialites', 'peut_enseigner', 'je_cherche']
        remplis = sum(1 for c in champs_texte if getattr(self, c, '').strip())
        if self.photo:
            remplis += 1
        if self.photo_action:
            remplis += 1
        return int(remplis / 13 * 100)

    def hud(self, public=False):
        """Indicateurs de présence réelle pour le HUD du profil public.
        L'Orenda est retiré : son algorithme n'est pas finalisé (widget admin seulement).
        public=True : ni conversations privées, ni réponses gardées pour soi."""
        from profiles.models import Vouch, ReponseQDJ, Conversation
        from django.db.models import Q
        qdj = ReponseQDJ.objects.filter(user=self.user, publie=True)
        if public:
            qdj = qdj.filter(consent_profil=True)
        donnees = {
            'nb_garants': Vouch.objects.filter(cible=self.user).count(),
            'nb_temoignages': Vouch.objects.filter(cible=self.user).exclude(message='').count(),
            'nb_qdj': qdj.count(),
            'nb_micro': ReponseQDJ.objects.filter(
                user=self.user, publie=True, consent_profil=True
            ).exclude(audio='').count() + ReponseQDJ.objects.filter(
                user=self.user, publie=True, consent_profil=True
            ).exclude(video='').count(),
        }
        if not public:
            donnees['nb_conversations'] = Conversation.objects.filter(
                Q(user1=self.user) | Q(user2=self.user)
            ).count()
        return donnees

    def casquettes_liste(self):
        return [t.strip() for t in self.casquettes.split(',') if t.strip()]

    def specialites_liste(self):
        return [t.strip() for t in self.specialites.split(',') if t.strip()]

    def orenda_score(self):
        """Score de confiance v0.1 : présence (20) + profil (30) + vouches reçus (50)."""
        from profiles.models import Vouch
        nb_vouches = Vouch.objects.filter(cible=self.user).count()
        pts_vouches = min(nb_vouches * 8, 50)
        pts_profil = int(self.pourcentage_profil() * 0.30)
        return 20 + pts_profil + pts_vouches

    def is_admin(self):
        return self.role in (self.ADMIN, self.SUPERADMIN)

    def is_superadmin(self):
        return self.role == self.SUPERADMIN

    def is_collaborateur(self):
        return self.role == self.COLLABORATEUR

    def est_autonome(self):
        """Publie sans relecture : tout pionnier, et le collaborateur qui a reçu un vouch (Q727)."""
        if not self.is_collaborateur():
            return True
        return Vouch.objects.filter(cible_id=self.user_id).exists()

    def peut_ecrire_a(self, autre_user):
        """Un collaborateur n'écrit en privé qu'à son parrain et aux admins ;
        les pionniers écrivent à qui ils veulent."""
        if not self.is_collaborateur():
            return True
        if self.parrain_id and autre_user.pk == self.parrain_id:
            return True
        autre = UserProfile.objects.filter(user=autre_user).first()
        return bool(autre and autre.is_admin())

    def is_editeur(self):
        return self.badge_editeur and self.is_admin()

    def __str__(self):
        return f"Profil de {self.user.username} ({self.role})"


class Conversation(models.Model):
    """Échange direct 1:1 entre deux pionniers."""
    user1 = models.ForeignKey(User, on_delete=models.CASCADE, related_name='conversations_initiees')
    user2 = models.ForeignKey(User, on_delete=models.CASCADE, related_name='conversations_recues')
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = ('user1', 'user2')
        ordering = ['-created']

    @classmethod
    def entre(cls, user_a, user_b):
        u1, u2 = sorted([user_a, user_b], key=lambda u: u.id)
        conv, _ = cls.objects.get_or_create(user1=u1, user2=u2)
        return conv

    def autre(self, user):
        return self.user2 if self.user1 == user else self.user1

    def dernier_message(self):
        return self.messages_conv.order_by('-created').first()

    def nb_non_lus(self, user):
        return self.messages_conv.filter(lu=False).exclude(auteur=user).count()

    def __str__(self):
        return f"{self.user1.username} ↔ {self.user2.username}"


class MessageDirect(models.Model):
    """Message dans une conversation 1:1."""
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='messages_conv')
    auteur = models.ForeignKey(User, on_delete=models.CASCADE, related_name='messages_envoyes')
    corps = models.TextField()
    lu = models.BooleanField(default=False)
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['created']

    def __str__(self):
        return f"[{self.auteur.username}] {self.corps[:60]}"


QUESTIONS_QDJ = [
    {"id": "medaille",  "texte": "Quel voisin mérite une médaille, et pourquoi ?"},
    {"id": "ici",       "texte": "Qu'est-ce qui te garde ici, dans ton village ?"},
    {"id": "matin",     "texte": "Qu'est-ce qui te fait sortir du lit le matin ?"},
    {"id": "projet",    "texte": "Un projet qui te tient à cœur en ce moment ?"},
    {"id": "cherche",   "texte": "Qu'est-ce que tu cherches comme collaborateurs ou alliés ?"},
    {"id": "fierte",    "texte": "Quelle est ta plus grande fierté de la dernière année ?"},
    {"id": "vision",    "texte": "Dans dix ans, à quoi ressemble ton village idéal ?"},
    {"id": "obstacle",  "texte": "Quel est le plus grand obstacle que tu as surmonté ?"},
    {"id": "offre",     "texte": "Qu'est-ce que tu peux offrir à ton réseau de confiance ?"},
    {"id": "renaissance", "texte": "Si tu pouvais rebâtir une chose dans ton village, ce serait quoi ?"},
]


class ReponseQDJ(models.Model):
    """Réponse d'un pionnier à une Question du jour (texte, audio ou vidéo) — widget Micro Ouvert."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='reponses_qdj')
    question_id = models.CharField(max_length=50)
    question_texte = models.CharField(max_length=300)
    corps = models.TextField(blank=True)
    citation = models.CharField(max_length=280, blank=True)
    audio = models.FileField(upload_to='qdj/audios/', blank=True)
    video = models.FileField(upload_to='qdj/videos/', blank=True)
    thumbnail = models.ImageField(upload_to='qdj/thumbnails/', blank=True)
    publie = models.BooleanField(default=True)
    # Consentements Micro Ouvert — deux niveaux distincts
    consent_profil = models.BooleanField(default=True)   # visible du public : Portrait, Questions, Micro ouvert
    consent_accueil = models.BooleanField(default=False)  # visible sur l'accueil Néovillage
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created']
        unique_together = ('user', 'question_id')

    def type_reponse(self):
        if self.video:
            return 'video'
        if self.audio:
            return 'audio'
        return 'texte'

    def extrait(self):
        return self.citation or (self.corps[:160] + '…' if len(self.corps) > 160 else self.corps)

    def __str__(self):
        return f"[{self.user.username}] {self.question_id}"


class QuestionVedette(models.Model):
    """La question de la semaine — affichée sur l'accueil Néovillage (widget Micro Ouvert)."""
    question_id = models.CharField(max_length=50, blank=True)
    question_texte = models.CharField(max_length=300)
    active = models.BooleanField(default=True)
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created']

    def __str__(self):
        return f"{'★ ' if self.active else ''}{ self.question_texte[:60]}"


class Notification(models.Model):
    NOUVEAU_PIONNIER = 'nouveau_pionnier'
    BABILLARD = 'babillard'
    MESSAGE = 'message'
    TYPE_CHOICES = [
        (NOUVEAU_PIONNIER, 'Nouveau pionnier'),
        (BABILLARD, 'Babillard'),
        (MESSAGE, 'Message direct'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='notifications')
    type = models.CharField(max_length=30, choices=TYPE_CHOICES, default=NOUVEAU_PIONNIER)
    texte = models.CharField(max_length=255)
    lien = models.CharField(max_length=255, blank=True)
    lu = models.BooleanField(default=False)
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created']

    def __str__(self):
        return f"[{self.type}] {self.user.username} — {self.texte[:60]}"


class Evenement(models.Model):
    """Rassemblement physique ou virtuel — présence physique et culturelle."""
    titre = models.CharField(max_length=200)
    lieu = models.CharField(max_length=200, blank=True)
    date_debut = models.DateField()
    lien = models.CharField(max_length=500, blank=True)
    description = models.CharField(max_length=400, blank=True)
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name='evenements_crees')
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['date_debut']

    def __str__(self):
        return f"{self.date_debut} — {self.titre}"


class Vouch(models.Model):
    """Un pionnier confirme sa confiance envers un autre (1 seul vouch par paire)."""
    source = models.ForeignKey(User, on_delete=models.CASCADE, related_name='vouches_donnes')
    cible = models.ForeignKey(User, on_delete=models.CASCADE, related_name='vouches_recus')
    message = models.CharField(max_length=280, blank=True)
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = ('source', 'cible')
        ordering = ['-created']

    def __str__(self):
        return f"{self.source.username} → {self.cible.username}"


class ResonanceMicroOuvert(models.Model):
    """Réaction d'un pionnier à la réponse QDJ d'un autre — swipe du Micro Ouvert."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='resonances_donnees')
    reponse = models.ForeignKey(ReponseQDJ, on_delete=models.CASCADE, related_name='resonances')
    type = models.CharField(max_length=12, default='resonance')  # 'resonance' ou 'passe'
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = ('user', 'reponse')
        ordering = ['-created']

    def __str__(self):
        return f"{self.user.username} {self.type} → {self.reponse_id}"


def _jeton_invitation():
    import secrets
    return secrets.token_urlsafe(24)


class Invitation(models.Model):
    """Lien d'invitation d'un pionnier (le parrain) à un collaborateur (30/11/26)."""
    jeton = models.CharField(max_length=64, unique=True, default=_jeton_invitation)
    parrain = models.ForeignKey(User, on_delete=models.CASCADE, related_name='invitations_envoyees')
    prenom = models.CharField(max_length=60)
    courriel = models.EmailField(blank=True)
    created = models.DateTimeField(default=timezone.now)
    utilisee_par = models.OneToOneField(User, null=True, blank=True, on_delete=models.SET_NULL,
                                        related_name='invitation_recue')
    utilisee_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created']

    def lien(self):
        return f"https://almanak.neovillage.org/rejoindre/collaborateur/{self.jeton}/"

    def __str__(self):
        return f"Invitation de {self.parrain.username} à {self.prenom}"


class OffreCulturelle(models.Model):
    """Ce qu'une personne offre au village : atelier, spectacle, service, œuvre (30/11/26)."""
    TYPES = [
        ('atelier', 'Atelier'),
        ('spectacle', 'Spectacle'),
        ('service', 'Service'),
        ('oeuvre', 'Œuvre'),
        ('autre', 'Autre'),
    ]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='offres')
    titre = models.CharField(max_length=150)
    type = models.CharField(max_length=20, choices=TYPES, default='autre')
    description = models.TextField(blank=True)
    date = models.DateField(null=True, blank=True)
    lieu = models.CharField(max_length=150, blank=True)
    prix = models.CharField(max_length=60, blank=True)
    image = models.ImageField(upload_to='offres/', blank=True)
    publie = models.BooleanField(default=False)
    created = models.DateTimeField(default=timezone.now)

    # Relecture jusqu'au vouch (Q727) : un collaborateur sans vouch est relu
    # par son parrain (ou un éditeur) avant que l'offre paraisse sur son Portrait.
    relue = models.BooleanField(default=False)

    # Curation vers neovillage.org (Q728) : la pile « Contributions » de la Revue.
    A_TRIER = 'a_trier'
    GARDEE = 'gardee'
    ECARTEE = 'ecartee'
    VEDETTE = 'vedette'
    STATUTS_CURATION = [
        (A_TRIER, 'À trier'),
        (GARDEE, 'Gardée pour neovillage.org'),
        (ECARTEE, 'Écartée'),
        (VEDETTE, "En vedette (dépêche d'Alma)"),
    ]
    statut_curation = models.CharField(max_length=20, choices=STATUTS_CURATION, default=A_TRIER)
    titre_suggere = models.CharField(max_length=150, blank=True)  # titre proposé par l'éditeur
    curee_par = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name='offres_curees')
    curee_le = models.DateTimeField(null=True, blank=True)
    # Copie dans la voûte : remplie seulement quand tout y est vraiment arrivé.
    voute_chemin = models.CharField(max_length=255, blank=True)
    voute_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created']

    def auteur_autonome(self):
        profile = UserProfile.objects.filter(user=self.user).first()
        return profile is None or profile.est_autonome()

    def visible_sur_portrait(self):
        return self.publie and (self.relue or self.auteur_autonome())

    def natures(self):
        """Étiquettes tirées du contenu : texte, photo, document, audio."""
        n = ['texte'] if self.description.strip() else []
        for f in self.fichiers.all():
            x = f.nature()
            if x not in n:
                n.append(x)
        return n

    def corps(self):
        """Le texte, sans sa première ligne si elle sert déjà de titre."""
        texte = self.description.strip()
        premiere, _, reste = texte.partition("\n")
        return reste.strip() if reste.strip() and premiere.strip() == self.titre else texte

    def empreinte(self):
        """Change dès que le contenu change : on n'approuve que ce qu'on a lu."""
        import hashlib
        morceaux = [self.titre, self.titre_suggere, self.description, self.type, str(self.date),
                    self.lieu, self.image.name or ""] + [f"{f.pk}:{f.nom}" for f in self.fichiers.all()]
        return hashlib.sha256("\x00".join(morceaux).encode()).hexdigest()[:24]

    def premiere_photo(self):
        return next((f for f in self.fichiers.all() if f.est_image()), None)

    def titre_public(self):
        return self.titre_suggere or self.titre

    def __str__(self):
        return f"{self.titre} ({self.user.username})"


def stockage_depots():
    from django.conf import settings
    from django.core.files.storage import FileSystemStorage
    return FileSystemStorage(location=str(settings.DEPOTS_ROOT), base_url=None)


def _chemin_depot(instance, nom):
    import os
    import uuid
    return f"{instance.offre.user_id}/{uuid.uuid4().hex}{os.path.splitext(nom)[1].lower()}"


class FichierDepot(models.Model):
    """Fichier déposé par un collaborateur ou un pionnier (30/11/26).
    Hors de /media/ (public) : servi par une vue qui vérifie le droit de le voir."""
    offre = models.ForeignKey(OffreCulturelle, on_delete=models.CASCADE, related_name='fichiers')
    fichier = models.FileField(upload_to=_chemin_depot, storage=stockage_depots)
    nom = models.CharField(max_length=200)
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['id']

    def nature(self):
        if self.est_image():
            return 'photo'
        return 'audio' if self.nom.lower().endswith(('.mp3', '.m4a')) else 'document'

    def est_image(self):
        return self.nom.lower().endswith(('.jpg', '.jpeg', '.png', '.webp'))

    def __str__(self):
        return self.nom


class Salon(models.Model):
    """Salon de groupe de la messagerie d'Almanak. Le Parvis est ouvert à tous (30/11/26)."""
    TOUS = 'tous'
    PIONNIERS = 'pionniers'
    ACCES = [(TOUS, 'Tout le monde'), (PIONNIERS, 'Pionniers seulement')]
    nom = models.CharField(max_length=80)
    slug = models.SlugField(unique=True)
    acces = models.CharField(max_length=20, choices=ACCES, default=TOUS)
    description = models.CharField(max_length=200, blank=True)

    def ouvert_a(self, user):
        if self.acces == self.TOUS:
            return True
        profile = UserProfile.objects.filter(user=user).first()
        return not (profile and profile.is_collaborateur())

    def __str__(self):
        return self.nom


class MessageSalon(models.Model):
    salon = models.ForeignKey(Salon, on_delete=models.CASCADE, related_name='messages_salon')
    auteur = models.ForeignKey(User, on_delete=models.CASCADE, related_name='messages_salon')
    corps = models.TextField(max_length=2000)
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['created']

    def __str__(self):
        return f"{self.auteur.username} @ {self.salon.slug}"
