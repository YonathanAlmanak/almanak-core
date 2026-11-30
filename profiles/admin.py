from django.contrib import admin
from .models import UserProfile, Evenement, Vouch, ReponseQDJ, QuestionVedette


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'nom_artiste', 'village', 'role', 'badge_editeur', 'est_en_vedette', 'derniere_activite')
    list_editable = ('est_en_vedette', 'badge_editeur')
    list_filter = ('role', 'est_en_vedette', 'voute_initialisee')
    search_fields = ('user__username', 'nom_artiste', 'village')
    readonly_fields = ('derniere_activite',)


@admin.register(Evenement)
class EvenementAdmin(admin.ModelAdmin):
    list_display = ('titre', 'lieu', 'date_debut', 'cree_par')
    list_filter = ('date_debut',)
    search_fields = ('titre', 'lieu')
    ordering = ('date_debut',)


@admin.register(Vouch)
class VouchAdmin(admin.ModelAdmin):
    list_display = ('source', 'cible', 'created')
    search_fields = ('source__username', 'cible__username')


@admin.register(ReponseQDJ)
class ReponseQDJAdmin(admin.ModelAdmin):
    list_display = ('user', 'question_id', 'type_reponse', 'publie', 'consent_profil', 'consent_accueil', 'created')
    list_filter = ('publie', 'consent_profil', 'consent_accueil', 'question_id')
    search_fields = ('user__username', 'corps', 'citation')
    readonly_fields = ('created',)


@admin.register(QuestionVedette)
class QuestionVedetteAdmin(admin.ModelAdmin):
    list_display = ('question_texte', 'question_id', 'active', 'created')
    list_editable = ('active',)
    ordering = ('-created',)


# ── Chantier collaborateur (30/11/26) ────────────────────────────────────────
from .models import Invitation, OffreCulturelle, Salon, MessageSalon  # noqa: E402


@admin.register(Invitation)
class InvitationAdmin(admin.ModelAdmin):
    list_display = ("prenom", "parrain", "created", "utilisee_par")
    search_fields = ("prenom", "courriel", "parrain__username")


@admin.register(OffreCulturelle)
class OffreCulturelleAdmin(admin.ModelAdmin):
    list_display = ("titre", "user", "type", "date", "publie")
    list_filter = ("type", "publie")


@admin.register(Salon)
class SalonAdmin(admin.ModelAdmin):
    list_display = ("nom", "slug", "acces")


@admin.register(MessageSalon)
class MessageSalonAdmin(admin.ModelAdmin):
    list_display = ("salon", "auteur", "created")
    list_filter = ("salon",)
