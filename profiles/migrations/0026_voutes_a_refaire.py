from django.db import migrations


def a_refaire(apps, schema_editor):
    """Les voûtes locales étaient marquées « initialisées » alors que Nextcloud refusait tout (30/11/26)."""
    P = apps.get_model('profiles', 'UserProfile')
    P.objects.filter(nc_externe_url='').update(voute_initialisee=False)


class Migration(migrations.Migration):
    dependencies = [('profiles', '0025_voute_depots')]
    operations = [migrations.RunPython(a_refaire, migrations.RunPython.noop)]
