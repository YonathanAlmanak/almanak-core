from django.contrib import admin
from .models import UserProfile, Evenement, Vouch


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'nom_artiste', 'village', 'role', 'est_en_vedette', 'derniere_activite')
    list_editable = ('est_en_vedette',)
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
