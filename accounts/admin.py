from django.contrib import admin

from .models import JetonConnexionCourriel


@admin.register(JetonConnexionCourriel)
class JetonConnexionCourrielAdmin(admin.ModelAdmin):
    list_display = ("user", "email_envoye", "essais", "expire_le", "utilise_le", "cree_le")
    list_filter = ("garder_session",)
    search_fields = ("user__username", "email_envoye")
    readonly_fields = ("code_hash", "jeton_hash", "cree_le", "utilise_le")
