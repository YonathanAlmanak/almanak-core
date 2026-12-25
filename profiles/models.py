from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone

from .medias_prives import ChampImagePrivee, ChampMediaPrive, stockage_micro_ouvert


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
    # Consentement explicite d'affichage territorial (à l'échelle du village) sur la carte interactive NeoVillage.
    consent_carte = models.BooleanField(default=False)
    consent_carte_le = models.DateTimeField(null=True, blank=True)
    bio_courte = models.CharField(max_length=600, blank=True)
    passions = models.TextField(blank=True)
    experience = models.TextField(blank=True)
    relations_cherchees = models.TextField(blank=True)
    offre_culturelle = models.TextField(blank=True)
    # Date de fête (22/12/26) : le jour et le mois seulement, jamais l'année.
    # Vide = gardée pour soi ; remplie = visible des membres connectés (widget Anniversaires).
    fete_jour = models.PositiveSmallIntegerField(null=True, blank=True)
    fete_mois = models.PositiveSmallIntegerField(null=True, blank=True)
    # Q818 : afficher « On fête aujourd'hui… » sur neovillage.org (prénom seulement).
    fete_publique = models.BooleanField(default=False)

    # Suivi de l'onboarding : 0 = pas commencé, 1–8 = étape courante, 9 = terminé
    onboarding_etape = models.PositiveSmallIntegerField(default=0)

    # Widgets masqués sur le tableau de bord (IDs séparés par des virgules)
    widgets_caches = models.CharField(max_length=500, blank=True, default='babillard,sur-la-table,agenda')

    # Voûte Nextcloud — True si la structure Almanak/ a été créée
    voute_initialisee = models.BooleanField(default=False)

    # Voûte fédérée (Lot 2) — Nextcloud externe du pionnier
    nc_externe_url = models.CharField(max_length=255, blank=True)
    nc_externe_token = models.CharField(max_length=500, blank=True)

    @property
    def nc_externe_token_clair(self):
        from config.chiffrement import dechiffrer
        return dechiffrer(self.nc_externe_token)

    @nc_externe_token_clair.setter
    def nc_externe_token_clair(self, valeur):
        from config.chiffrement import chiffrer
        self.nc_externe_token = chiffrer(valeur)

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

    SEUIL_VOUCHES_INITIATION = 6

    def progression_vouch(self):
        """Progression vers le jalon d'initiation (6 garants de confiance = Membre en règle)."""
        from profiles.models import Vouch
        nb = Vouch.objects.filter(cible_id=self.user_id).count()
        seuil = self.SEUIL_VOUCHES_INITIATION
        en_regle = (not self.is_collaborateur()) or (nb >= seuil)
        return {
            'nb': nb,
            'seuil': seuil,
            'restants': max(0, seuil - nb),
            'pourcent': min(100, int(nb / seuil * 100)),
            'en_regle': en_regle,
        }

    def hud(self, public=False):
        """Indicateurs de présence réelle pour le HUD du profil public.
        public=True : ni conversations privées, ni réponses gardées pour soi."""
        from profiles.models import Vouch, ReponseQDJ, Conversation
        from django.db.models import Q
        qdj = ReponseQDJ.objects.filter(user=self.user, publie=True)
        if public:
            qdj = qdj.filter(consent_profil=True)
        donnees = {
            'nb_garants': Vouch.objects.filter(cible=self.user).count(),
            'nb_temoignages': Vouch.objects.filter(
                cible=self.user, masque_par_cible=False,
            ).filter(
                Q(message__gt='') | Q(audio__gt='') | Q(video__gt='')
            ).count(),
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
    audio = ChampMediaPrive(upload_to='qdj/audios/', storage=stockage_micro_ouvert, blank=True)
    video = ChampMediaPrive(upload_to='qdj/videos/', storage=stockage_micro_ouvert, blank=True)
    thumbnail = ChampImagePrivee(upload_to='qdj/thumbnails/', storage=stockage_micro_ouvert, blank=True)
    publie = models.BooleanField(default=True)
    # Réponse déposée sans être connecté avec le courriel d'un compte existant : cachée tant que
    # le code reçu par courriel n'a pas prouvé que c'est bien la personne (répondre d'abord, Q808).
    en_attente_confirmation = models.BooleanField(default=False)
    # Qui a passé le micro à cette voix (lien « Passe le micro », Q809) : sert au compteur de relais.
    relais_par = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='voix_amenees')
    # Consentements Micro Ouvert — deux niveaux distincts
    consent_profil = models.BooleanField(default=True)   # visible du public : Portrait, Questions, Micro ouvert
    consent_accueil = models.BooleanField(default=False)  # visible sur l'accueil Néovillage
    est_pepite = models.BooleanField(default=False)       # épingle éditoriale « Perles des voix »
    # Métadonnées et traçabilité d'origine (import historique C1 / visages.js)
    duree_texte = models.CharField(max_length=20, blank=True, default='')
    signature_source = models.CharField(max_length=160, blank=True, default='')
    source_id = models.CharField(max_length=120, blank=True, default='', db_index=True)
    source_meta = models.JSONField(default=dict, blank=True)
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
    FETE = 'fete'
    PASSION_COMMUNE = 'passion_commune'
    INITIATION = 'initiation'
    ECHO_MICRO = 'echo_micro'
    CERCLE_ACCUEIL = 'cercle_accueil'
    TYPE_CHOICES = [
        (NOUVEAU_PIONNIER, 'Nouveau pionnier'),
        (BABILLARD, 'Babillard'),
        (MESSAGE, 'Message direct'),
        (FETE, 'Mot de fête'),
        (PASSION_COMMUNE, 'Passion commune'),
        (INITIATION, 'Initiation membre en règle'),
        (ECHO_MICRO, 'Écho Micro Ouvert'),
        (CERCLE_ACCUEIL, 'Cercle d’accueil'),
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
    PROPOSE = 'propose'
    APPROUVE = 'approuve'
    REFUSE = 'refuse'
    STATUTS = [(PROPOSE, 'Proposé'), (APPROUVE, 'Approuvé'), (REFUSE, 'Refusé')]

    COMMUNAUTE = 'communaute'
    PERSONNEL = 'personnel'
    EXTERNE = 'externe'
    VISIBILITES = [
        (COMMUNAUTE, 'Communauté (visible par tous)'),
        (PERSONNEL, 'Personnel (visible par moi)'),
        (EXTERNE, 'Externe (importé)'),
    ]

    titre = models.CharField(max_length=200)
    lieu = models.CharField(max_length=200, blank=True)
    date_debut = models.DateField()
    heure_debut = models.TimeField(null=True, blank=True)
    date_fin = models.DateField(null=True, blank=True)
    heure_fin = models.TimeField(null=True, blank=True)
    lien = models.CharField(max_length=500, blank=True)
    description = models.CharField(max_length=800, blank=True)
    image_relatif = models.CharField(max_length=260, blank=True)
    statut = models.CharField(max_length=12, choices=STATUTS, default=APPROUVE)
    visibilite = models.CharField(max_length=12, choices=VISIBILITES, default=COMMUNAUTE)
    cree_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name='evenements_crees')
    modere_par = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='evenements_moderes')
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['date_debut', 'heure_debut']

    def __str__(self):
        return f"{self.date_debut} — {self.titre}"

    def heure_fmt(self):
        if self.heure_debut:
            return self.heure_debut.strftime("%-Hh%M") if self.heure_debut.minute else self.heure_debut.strftime("%-Hh")
        return ""


class Vouch(models.Model):
    """Un pionnier confirme sa confiance envers un autre (1 seul vouch par paire).

    Peut porter un témoignage vivant (écrit, vocal ou courte vidéo face caméra),
    la façon dont on connaît la personne et les mots-clés/passions reconnus chez elle.
    """
    source = models.ForeignKey(User, on_delete=models.CASCADE, related_name='vouches_donnes')
    cible = models.ForeignKey(User, on_delete=models.CASCADE, related_name='vouches_recus')
    lien = models.CharField(max_length=80, blank=True, default='')
    message = models.CharField(max_length=360, blank=True)
    audio = models.FileField(upload_to='vouches/audios/', storage=stockage_micro_ouvert, blank=True)
    video = models.FileField(upload_to='vouches/videos/', storage=stockage_micro_ouvert, blank=True)
    thumbnail = models.ImageField(upload_to='vouches/thumbs/', storage=stockage_micro_ouvert, blank=True)
    mots_cles = models.JSONField(default=list, blank=True)
    masque_par_cible = models.BooleanField(default=False)
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = ('source', 'cible')
        ordering = ['-created']

    def a_temoignage(self):
        return bool(self.message or self.audio or self.video or self.mots_cles)

    def type_temoignage(self):
        if self.video:
            return 'video'
        if self.audio:
            return 'audio'
        if self.message:
            return 'texte'
        return ''

    @property
    def audio_url(self):
        if not self.audio or not self.pk:
            return ''
        from django.urls import reverse
        return reverse('vouch_media', kwargs={'pk': self.pk, 'kind': 'audio'})

    @property
    def video_url(self):
        if not self.video or not self.pk:
            return ''
        from django.urls import reverse
        return reverse('vouch_media', kwargs={'pk': self.pk, 'kind': 'video'})

    @property
    def thumbnail_url(self):
        if not self.thumbnail or not self.pk:
            return ''
        from django.urls import reverse
        return reverse('vouch_media', kwargs={'pk': self.pk, 'kind': 'thumbnail'})

    def __str__(self):
        return f"{self.source.username} → {self.cible.username}"


class VoeuFete(models.Model):
    """Un mot de fête (22/12/26) : le jour de son anniversaire, on nomme ce qu'on reconnaît
    chez l'autre. Remplace l'Orenda Score : la confiance est un fil entre deux personnes,
    pas une note. Un seul mot par personne et par année."""
    source = models.ForeignKey(User, on_delete=models.CASCADE, related_name='voeux_donnes')
    cible = models.ForeignKey(User, on_delete=models.CASCADE, related_name='voeux_recus')
    annee = models.PositiveSmallIntegerField()
    message = models.CharField(max_length=280)
    created = models.DateTimeField(default=timezone.now)
    # Q817 : la personne fêtée peut l'épingler sur son Portrait, comme un témoignage.
    epingle = models.BooleanField(default=False)

    class Meta:
        unique_together = ('source', 'cible', 'annee')
        ordering = ['created']

    def __str__(self):
        return f"{self.source.username} → {self.cible.username} ({self.annee})"


class ResonanceMicroOuvert(models.Model):
    """Réaction d'un membre à la réponse QDJ d'un autre (nuances sagesse / humour / lumineux + court mot)."""
    NUANCE_RESONANCE = 'resonance'
    NUANCE_SAGESSE = 'sagesse'
    NUANCE_HUMOUR = 'humour'
    NUANCE_LUMINEUX = 'lumineux'
    NUANCES = [
        (NUANCE_RESONANCE, 'Ça résonne'),
        (NUANCE_SAGESSE, 'Sagesse'),
        (NUANCE_HUMOUR, 'Humour'),
        (NUANCE_LUMINEUX, 'Lumineux'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='resonances_donnees')
    reponse = models.ForeignKey(ReponseQDJ, on_delete=models.CASCADE, related_name='resonances')
    type = models.CharField(max_length=12, default='resonance')  # 'resonance' ou 'passe'
    nuance = models.CharField(max_length=16, choices=NUANCES, default=NUANCE_RESONANCE)
    mot = models.CharField(max_length=180, blank=True, default='')
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = ('user', 'reponse')
        ordering = ['-created']

    def __str__(self):
        return f"{self.user.username} {self.type} ({self.nuance}) → {self.reponse_id}"


def _jeton_invitation():
    import secrets
    return secrets.token_urlsafe(24)


class Invitation(models.Model):
    """Lien d'invitation d'un membre (parrain ou marraine) dans le réseau NeoVillage."""
    jeton = models.CharField(max_length=64, unique=True, default=_jeton_invitation)
    parrain = models.ForeignKey(User, on_delete=models.CASCADE, related_name='invitations_envoyees')
    prenom = models.CharField(max_length=60)
    nom_complet = models.CharField(max_length=120, blank=True, default='')
    village = models.CharField(max_length=100, blank=True, default='')
    courriel = models.EmailField(blank=True)
    mot_accueil = models.CharField(max_length=240, blank=True, default='')
    created = models.DateTimeField(default=timezone.now)
    utilisee_par = models.OneToOneField(User, null=True, blank=True, on_delete=models.SET_NULL,
                                        related_name='invitation_recue')
    utilisee_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created']

    def lien(self):
        return f"https://almanak.neovillage.org/rejoindre/collaborateur/{self.jeton}/"

    def lien_inscription(self, request=None):
        chemin = f"/inscription/{self.jeton}/"
        return request.build_absolute_uri(chemin) if request is not None else chemin

    def lien_cercle(self, request=None):
        chemin = f"/inviter/cercle/{self.jeton}/"
        return request.build_absolute_uri(chemin) if request is not None else chemin

    def __str__(self):
        return f"Invitation de {self.parrain.username} à {self.prenom}"


class MotAccueilInvitation(models.Model):
    """Mot, vocal ou courte vidéo déposé par un membre sur une invitation (« Ils t'attendaient »).

    À l'arrivée de la personne invitée, chaque signature d'un pionnier se transforme
    automatiquement en Vouch vivant sur son portrait (et notifie sa tribu).
    """
    invitation = models.ForeignKey(Invitation, on_delete=models.CASCADE, related_name='mots_accueil')
    auteur = models.ForeignKey(User, on_delete=models.CASCADE, related_name='mots_accueil_laisses')
    lien = models.CharField(max_length=80, blank=True, default='')
    message = models.CharField(max_length=360, blank=True, default='')
    audio = models.FileField(upload_to='accueil_invitations/audios/', storage=stockage_micro_ouvert, blank=True)
    video = models.FileField(upload_to='accueil_invitations/videos/', storage=stockage_micro_ouvert, blank=True)
    thumbnail = models.ImageField(upload_to='accueil_invitations/thumbs/', storage=stockage_micro_ouvert, blank=True)
    mots_cles = models.JSONField(default=list, blank=True)
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = ('invitation', 'auteur')
        ordering = ['created']

    @property
    def audio_url(self):
        if not self.audio or not self.pk:
            return ''
        from django.urls import reverse
        return reverse('cercle_accueil_media', kwargs={
            'jeton': self.invitation.jeton, 'pk': self.pk, 'kind': 'audio',
        })

    @property
    def video_url(self):
        if not self.video or not self.pk:
            return ''
        from django.urls import reverse
        return reverse('cercle_accueil_media', kwargs={
            'jeton': self.invitation.jeton, 'pk': self.pk, 'kind': 'video',
        })

    @property
    def thumbnail_url(self):
        if not self.thumbnail or not self.pk:
            return ''
        from django.urls import reverse
        return reverse('cercle_accueil_media', kwargs={
            'jeton': self.invitation.jeton, 'pk': self.pk, 'kind': 'thumbnail',
        })

    def __str__(self):
        return f"Cercle {self.auteur.username} → {self.invitation.prenom}"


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
    talk_token = models.CharField(max_length=100, blank=True,
                                  help_text="Token de la conversation Nextcloud Talk liée")
    cree_par = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name='salons_crees')

    def ouvert_a(self, user):
        if self.acces == self.TOUS:
            return True
        profile = UserProfile.objects.filter(user=user).first()
        return not (profile and profile.is_collaborateur())

    def talk_url(self):
        if self.talk_token:
            return f"https://atelier.neovillage.org/call/{self.talk_token}"
        return ""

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


CONSENTEMENT_PUBLICATION_VERSION = "neovillage-pub-v1"
CONSENTEMENT_PUBLICATION_TEXTE = (
    "J'autorise NeoVillage à publier et republier sur ma page publique "
    "les contributions que je choisis de rendre publiques."
)
CONSENTEMENT_CARTE_VERSION = "neovillage-carte-v1"
CONSENTEMENT_CARTE_TEXTE = (
    "J'autorise NeoVillage à afficher ma fiche publique à l'échelle de mon village "
    "sur la carte interactive NeoVillage (aucune adresse personnelle ni localisation précise n'est exposée)."
)


class ConsentementPublication(models.Model):
    """Journal traçable et horodaté du consentement explicite de publication NeoVillage."""
    SOURCE_INSCRIPTION = "inscription"
    SOURCE_ACTIVATION = "activation_profil"
    SOURCE_MES_DROITS = "mes_droits"
    SOURCE_CONTRIBUTION = "contribution"
    SOURCE_FICHE_CARTE = "fiche_carte"
    SOURCES = [
        (SOURCE_INSCRIPTION, "Inscription"),
        (SOURCE_ACTIVATION, "Activation d'un profil en attente"),
        (SOURCE_MES_DROITS, "Mes droits & données"),
        (SOURCE_CONTRIBUTION, "Publication d'une contribution"),
        (SOURCE_FICHE_CARTE, "Fiche personnelle — Carte NeoVillage"),
    ]

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="consentements_publication",
    )
    identite_membre = models.CharField(max_length=255)
    accorde = models.BooleanField()
    version = models.CharField(max_length=40, default=CONSENTEMENT_PUBLICATION_VERSION)
    texte_consentement = models.TextField(default=CONSENTEMENT_PUBLICATION_TEXTE)
    source = models.CharField(max_length=40, choices=SOURCES, default=SOURCE_INSCRIPTION)
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created", "-id"]

    def __str__(self):
        statut = "accordé" if self.accorde else "retiré"
        return f"[{self.version}] {self.identite_membre} — {statut} ({self.created:%Y-%m-%d %H:%M})"


class QuestionVillage(models.Model):
    """Question soumise par un membre à la communauté du néovillage (Micro Ouvert)."""
    SOURCE_AUCUNE = "aucune"
    SOURCE_MEMBRE = "membre"
    SOURCE_IA = "ia"
    SOURCES_PHRASE_CLE = [
        (SOURCE_AUCUNE, "Aucune"),
        (SOURCE_MEMBRE, "Saisie par le membre"),
        (SOURCE_IA, "Générée par IA"),
    ]

    slug = models.SlugField(max_length=50, unique=True)
    auteur = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="questions_village",
    )
    texte = models.CharField(max_length=240)
    phrase_cle = models.CharField(max_length=120, blank=True, default="")
    contexte = models.TextField(max_length=500, blank=True, default="")
    amorces = models.TextField(max_length=400, blank=True, default="")
    porteur_nom = models.CharField(max_length=80, blank=True, default="")
    porteur_village = models.CharField(max_length=100, blank=True, default="")
    porteur_photo = models.ImageField(
        upload_to="questions_village/porteurs/",
        blank=True,
        default="",
    )
    source_phrase_cle = models.CharField(
        max_length=20,
        choices=SOURCES_PHRASE_CLE,
        default=SOURCE_AUCUNE,
    )
    video = models.FileField(
        upload_to="questions_village/video/",
        blank=True,
        default="",
    )
    thumbnail = models.ImageField(
        upload_to="questions_village/thumb/",
        blank=True,
        default="",
    )
    publie = models.BooleanField(default=True)
    created = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created", "-id"]

    def amorces_liste(self):
        """Retourne jusqu'à 4 amorces de phrases propres (une par ligne)."""
        lignes = []
        for brut in (self.amorces or "").splitlines():
            propre = brut.strip().lstrip("•-*—–").strip()
            if propre:
                lignes.append(propre[:140])
            if len(lignes) >= 4:
                break
        return lignes

    def porteur_infos(self):
        """Identité publique de la personne qui porte la question (prénom/nom public + village)."""
        nom_saisi = " ".join((self.porteur_nom or "").split())[:80]
        village_saisi = " ".join((self.porteur_village or "").split())[:100]
        photo_porteur = self.porteur_photo.url if self.porteur_photo else ""
        if nom_saisi:
            signature = f"{nom_saisi} · {village_saisi}" if village_saisi else nom_saisi
            return {
                "nom": nom_saisi,
                "village": village_saisi,
                "photo_url": photo_porteur,
                "username": "",
                "signature": signature,
            }
        auteur = self.auteur
        if not auteur:
            return {"nom": "", "village": village_saisi, "photo_url": photo_porteur, "username": "", "signature": ""}
        profil = getattr(auteur, "profile", None)
        nom = (profil and profil.nom_artiste) or auteur.first_name or auteur.username
        village = village_saisi or ((profil and profil.village) or "")
        photo_url = photo_porteur or (profil.photo.url if (profil and profil.photo) else "")
        signature = f"{nom} · {village}" if village else nom
        return {
            "nom": nom,
            "village": village,
            "photo_url": photo_url,
            "username": auteur.username,
            "signature": signature,
        }

    def __str__(self):
        return f"[{self.slug}] {self.phrase_cle or self.texte[:60]}"


class JetonActivationProfil(models.Model):
    """Jeton sécurisé, unique et à durée limitée pour activer un profil préparé en attente (C1).

    Seule l'empreinte SHA-256 (`jeton_hash`) du jeton secret est stockée en base.
    """
    STATUT_FIABLE = "fiable"
    STATUT_HOMONYME = "homonyme_a_valider"
    STATUT_ALIAS = "alias_a_valider"
    STATUT_COLLISION = "collision_evitee_a_valider"
    STATUT_DEMO = "demonstration"
    STATUTS_CORRESPONDANCE = [
        (STATUT_FIABLE, "Correspondance fiable"),
        (STATUT_HOMONYME, "Homonyme — à valider humainement"),
        (STATUT_ALIAS, "Alias potentiel — à valider humainement"),
        (STATUT_COLLISION, "Collision d'identifiant évitée — à valider humainement"),
        (STATUT_DEMO, "Compte de démonstration technique"),
    ]

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="jeton_activation",
    )
    source_participant_cle = models.CharField(max_length=150, unique=True)
    jeton_hash = models.CharField(max_length=64, unique=True)
    statut_correspondance = models.CharField(
        max_length=40,
        choices=STATUTS_CORRESPONDANCE,
        default=STATUT_FIABLE,
    )
    notes_validation = models.TextField(blank=True, default="")
    created = models.DateTimeField(default=timezone.now)
    expire_le = models.DateTimeField()
    utilise_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]

    def est_utilise(self):
        return self.utilise_le is not None

    def est_expire(self, maintenant=None):
        ref = maintenant or timezone.now()
        return ref >= self.expire_le

    def est_valide(self, maintenant=None):
        return not self.est_utilise() and not self.est_expire(maintenant=maintenant)

    def __str__(self):
        etat = "activé" if self.est_utilise() else ("expiré" if self.est_expire() else "en attente")
        return f"Activation {self.user.username} ({etat} · {self.statut_correspondance})"


class JournalActionAdmin(models.Model):
    """Journal immuable d'audit des opérations sensibles réalisées via le Super Admin."""

    ENV_PRODUCTION = "production"
    ENV_STAGING = "staging"
    ENV_LOCAL = "local"
    ENVIRONNEMENTS = [
        (ENV_PRODUCTION, "Production (neovillage.org)"),
        (ENV_STAGING, "Staging (test.neovillage.org)"),
        (ENV_LOCAL, "Développement local"),
    ]

    ACTION_ACTIVER_COMPTE = "activer_compte"
    ACTION_LIEN_ACTIVATION = "emettre_lien_activation"
    ACTION_SUSPENDRE_COMPTE = "suspendre_compte"
    ACTION_RETABLIR_COMPTE = "retablir_compte"
    ACTION_REINITIALISER_ACCES = "reinitialiser_acces"
    ACTION_CREER_INVITATION = "creer_invitation"
    ACTION_REVOQUER_INVITATION = "revoquer_invitation"
    ACTION_ANONYMISER_COMPTE = "anonymiser_compte"
    ACTION_SUPPRIMER_COMPTE = "supprimer_compte"
    ACTIONS = [
        (ACTION_ACTIVER_COMPTE, "Activation de compte"),
        (ACTION_LIEN_ACTIVATION, "Émission d'un lien d'activation C1"),
        (ACTION_SUSPENDRE_COMPTE, "Suspension de compte"),
        (ACTION_RETABLIR_COMPTE, "Rétablissement de compte"),
        (ACTION_REINITIALISER_ACCES, "Réinitialisation sécurisée d'accès"),
        (ACTION_CREER_INVITATION, "Création d'invitation"),
        (ACTION_REVOQUER_INVITATION, "Révocation d'invitation non utilisée"),
        (ACTION_ANONYMISER_COMPTE, "Retrait et anonymisation contrôlée"),
        (ACTION_SUPPRIMER_COMPTE, "Suppression définitive contrôlée"),
    ]

    acteur = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="actions_admin_effectuees",
    )
    acteur_username = models.CharField(max_length=150)
    cible_user = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="actions_admin_subies",
    )
    cible_username = models.CharField(max_length=150, blank=True, default="")
    action = models.CharField(max_length=40, choices=ACTIONS, db_index=True)
    environnement = models.CharField(max_length=20, choices=ENVIRONNEMENTS, db_index=True)
    hote = models.CharField(max_length=120, blank=True, default="")
    resume = models.CharField(max_length=300)
    details = models.JSONField(default=dict, blank=True)
    created = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created", "-id"]

    def __str__(self):
        cible = f" → @{self.cible_username}" if self.cible_username else ""
        return f"[{self.environnement}] @{self.acteur_username} · {self.action}{cible} ({self.created:%Y-%m-%d %H:%M})"


class AlmaLead(models.Model):
    """Visiteur accueilli par Alma sur neovillage.org (nom, village, contact optionnel, consentement Loi 25)."""

    nom = models.CharField(max_length=150)
    village = models.CharField(max_length=150)
    contact = models.CharField(max_length=200, blank=True, default="")
    message = models.TextField(blank=True, default="")
    consentement_loi25 = models.BooleanField(default=False)
    texte_consentement = models.CharField(max_length=400, blank=True, default="")
    page_origine = models.CharField(max_length=300, blank=True, default="")
    source = models.CharField(max_length=40, default="neovillage-alma", db_index=True)
    traite = models.BooleanField(default=False, db_index=True)
    created = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created", "-id"]
        verbose_name = "Visiteur Alma (lead)"
        verbose_name_plural = "Visiteurs Alma (leads)"

    def __str__(self):
        etat = "✓" if self.traite else "•"
        return f"{etat} {self.nom} — {self.village} ({self.created:%Y-%m-%d %H:%M})"


class RituelJour(models.Model):
    """Séance quotidienne (Briefing du matin & Debrief du soir) d'un pionnier.

    Ne conserve que les données propres à la séance quotidienne exprimées et confirmées
    par la personne (priorité choisie, livrable concret, statuts, bilan, apprentissages
    et idées parquées). La voûte demeure la mémoire personnelle de référence, sans
    duplication. Strictement privé par défaut ; les futures observations d'Alma (Phase 3)
    vivront dans une entité distincte.
    """

    STATUT_A_FAIRE = "a_faire"
    STATUT_EN_COURS = "en_cours"
    STATUT_TERMINE = "termine"
    STATUT_REPORTE = "reporte"
    STATUT_BLOQUE = "bloque"
    STATUTS_ENGAGEMENT = [
        (STATUT_A_FAIRE, "À faire"),
        (STATUT_EN_COURS, "En cours"),
        (STATUT_TERMINE, "Terminé"),
        (STATUT_REPORTE, "Reporté"),
        (STATUT_BLOQUE, "Bloqué"),
    ]

    OBS_AUCUNE = ""
    OBS_POSITIF = "positif"
    OBS_SABOTEUR = "saboteur"
    OBS_INTERRUPTION = "interruption"
    TYPES_OBSERVATION = [
        (OBS_AUCUNE, "Aucune étiquette"),
        (OBS_POSITIF, "Pattern positif"),
        (OBS_SABOTEUR, "Pattern saboteur"),
        (OBS_INTERRUPTION, "Interruption / rabbit hole"),
    ]

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="rituels_jour",
    )
    date = models.DateField(db_index=True)

    # ── Briefing du matin (cap, focus et livrable) ──
    priorite_principale = models.CharField(max_length=240, blank=True, default="")
    resultat_concret = models.CharField(max_length=300, blank=True, default="")
    engagements_secondaires = models.JSONField(default=list, blank=True)
    en_attente = models.JSONField(default=list, blank=True)
    distractions_a_eviter = models.CharField(max_length=300, blank=True, default="")
    posture_du_jour = models.CharField(max_length=200, blank=True, default="")
    brief_valide_le = models.DateTimeField(null=True, blank=True)

    # ── Debrief du soir (fermeture, célébration et apprentissage) ──
    statut_priorite = models.CharField(
        max_length=20,
        choices=STATUTS_ENGAGEMENT,
        default=STATUT_A_FAIRE,
    )
    progres_fierte = models.TextField(max_length=1500, blank=True, default="")
    apprentissage_pattern = models.TextField(max_length=1500, blank=True, default="")
    type_observation = models.CharField(
        max_length=20,
        choices=TYPES_OBSERVATION,
        blank=True,
        default=OBS_AUCUNE,
    )
    decisions_prises = models.TextField(max_length=1200, blank=True, default="")
    decisions_ouvertes = models.TextField(max_length=1200, blank=True, default="")
    premiere_action_demain = models.CharField(max_length=240, blank=True, default="")
    debrief_valide_le = models.DateTimeField(null=True, blank=True)

    # ── Parking d'idées du jour (capture rapide sans interrompre le cap) ──
    idees_capturees = models.JSONField(default=list, blank=True)

    cree_le = models.DateTimeField(default=timezone.now)
    modifie_le = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-date", "-id"]
        verbose_name = "Rituel du jour"
        verbose_name_plural = "Rituels du jour"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "date"],
                name="rituel_jour_unique_user_date",
            ),
        ]

    def __str__(self):
        etat = "✓" if self.debrief_valide_le else ("☀️" if self.brief_valide_le else "•")
        return f"{etat} {self.user.username} — {self.date.isoformat()}"




