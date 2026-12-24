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
    list_display = ('titre', 'lieu', 'date_debut', 'heure_debut', 'statut', 'visibilite', 'cree_par')
    list_filter = ('statut', 'visibilite', 'date_debut')
    search_fields = ('titre', 'lieu')
    ordering = ('date_debut',)
    actions = ['approuver_selection']

    @admin.action(description="Approuver les événements sélectionnés")
    def approuver_selection(self, request, queryset):
        queryset.update(statut=Evenement.APPROUVE, modere_par=request.user)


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


from .models import (  # noqa: E402
    ConsentementPublication,
    JetonActivationProfil,
    JournalActionAdmin,
    QuestionVillage,
)


@admin.register(ConsentementPublication)
class ConsentementPublicationAdmin(admin.ModelAdmin):
    list_display = ("user", "identite_membre", "accorde", "version", "source", "created")
    list_filter = ("accorde", "version", "source")
    search_fields = ("user__username", "user__email", "identite_membre")
    readonly_fields = ("user", "identite_membre", "accorde", "version", "texte_consentement", "source", "created")


@admin.register(QuestionVillage)
class QuestionVillageAdmin(admin.ModelAdmin):
    list_display = ("slug", "phrase_cle", "porteur_nom", "porteur_village", "texte", "auteur", "publie", "created")
    list_filter = ("publie", "source_phrase_cle")
    search_fields = ("slug", "texte", "phrase_cle", "contexte", "porteur_nom", "porteur_village", "auteur__username")


@admin.register(JetonActivationProfil)
class JetonActivationProfilAdmin(admin.ModelAdmin):
    list_display = ("user", "source_participant_cle", "statut_correspondance", "expire_le", "utilise_le", "created")
    list_filter = ("statut_correspondance", "utilise_le")
    search_fields = ("user__username", "user__first_name", "source_participant_cle", "notes_validation")
    readonly_fields = ("jeton_hash", "created", "utilise_le")


@admin.register(JournalActionAdmin)
class JournalActionAdminDjango(admin.ModelAdmin):
    list_display = ("created", "environnement", "acteur_username", "action", "cible_username", "resume")
    list_filter = ("environnement", "action")
    search_fields = ("acteur_username", "cible_username", "resume")
    readonly_fields = (
        "acteur",
        "acteur_username",
        "cible_user",
        "cible_username",
        "action",
        "environnement",
        "hote",
        "resume",
        "details",
        "created",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


from .models import AlmaLead, RituelJour  # noqa: E402


@admin.register(AlmaLead)
class AlmaLeadAdmin(admin.ModelAdmin):
    list_display = ("nom", "village", "contact", "consentement_loi25", "traite", "source", "created")
    list_editable = ("traite",)
    list_filter = ("traite", "consentement_loi25", "source", "created")
    search_fields = ("nom", "village", "contact", "message")
    readonly_fields = ("texte_consentement", "page_origine", "source", "created")


@admin.register(RituelJour)
class RituelJourAdmin(admin.ModelAdmin):
    """Vue minimale d'administration : métadonnées de séance uniquement (données personnelles souveraines)."""

    list_display = ("user", "date", "statut_priorite", "brief_valide_le", "debrief_valide_le", "modifie_le")
    list_filter = ("statut_priorite", "date")
    search_fields = ("user__username",)
    readonly_fields = ("cree_le", "modifie_le", "brief_valide_le", "debrief_valide_le")



