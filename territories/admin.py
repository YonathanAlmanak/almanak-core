from django.contrib import admin

from .models import NouvelleMunicipale


@admin.register(NouvelleMunicipale)
class NouvelleMunicipaleAdmin(admin.ModelAdmin):
    list_display = ("titre", "emetteur", "mrc", "date_publication", "statut", "semaine", "validee")
    list_filter = ("statut", "mrc", "validee", "source_type")
    search_fields = ("titre", "emetteur", "village", "url")
