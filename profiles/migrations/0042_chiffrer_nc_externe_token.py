"""Chiffre les nc_externe_token existants qui sont encore en clair."""
from django.db import migrations


def chiffrer_tokens(apps, schema_editor):
    from config.chiffrement import chiffrer
    UserProfile = apps.get_model("profiles", "UserProfile")
    for p in UserProfile.objects.exclude(nc_externe_token=""):
        valeur = p.nc_externe_token
        if not valeur.startswith("gAAAAA"):
            p.nc_externe_token = chiffrer(valeur)
            p.save(update_fields=["nc_externe_token"])


class Migration(migrations.Migration):
    dependencies = [
        ("profiles", "0041_fetes_epingler_publier"),
    ]

    operations = [
        migrations.RunPython(chiffrer_tokens, migrations.RunPython.noop),
    ]
