from django.contrib import admin

from .models import CommentaireSite, ContenuVeille, NouvelleMunicipale, SourceVeille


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


@admin.register(SourceVeille)
class SourceVeilleAdmin(admin.ModelAdmin):
    list_display = ("nom", "plateforme", "statut", "actif", "auto_publier", "derniere_sync")
    list_filter = ("plateforme", "statut", "actif", "auto_publier")
    search_fields = ("nom", "url", "note")
    readonly_fields = ("derniere_sync", "derniere_erreur", "cree_le", "modifie_le")


@admin.register(ContenuVeille)
class ContenuVeilleAdmin(admin.ModelAdmin):
    list_display = ("titre", "source", "type", "statut_source", "date_publication", "etat")
    list_filter = ("etat", "plateforme", "type", "statut_source")
    search_fields = ("titre", "signature", "lien", "youtube_id")
    readonly_fields = ("cree_le", "modifie_le")
