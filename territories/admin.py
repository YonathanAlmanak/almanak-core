from django.contrib import admin

from .models import CommentaireSite, NouvelleMunicipale


@admin.register(NouvelleMunicipale)
class NouvelleMunicipaleAdmin(admin.ModelAdmin):
    list_display = ("titre", "emetteur", "mrc", "date_publication", "statut", "semaine", "validee")
    list_filter = ("statut", "mrc", "validee", "source_type")
    search_fields = ("titre", "emetteur", "village", "url")


@admin.register(CommentaireSite)
class CommentaireSiteAdmin(admin.ModelAdmin):
    list_display = ("id", "statut", "categorie", "domaine", "chemin", "auteur", "audio_duree_s", "cree_le")
    list_filter = ("statut", "categorie", "domaine")
    search_fields = ("texte", "transcription", "chemin", "extrait", "selecteur")
    readonly_fields = ("cree_le", "modifie_le", "resolu_le")
