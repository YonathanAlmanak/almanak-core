from django.db import migrations


def creer_parvis(apps, schema_editor):
    Salon = apps.get_model('profiles', 'Salon')
    Salon.objects.get_or_create(
        slug='parvis',
        defaults={'nom': 'Le Parvis', 'acces': 'tous',
                  'description': 'Le salon général du village : pionniers et collaborateurs.'},
    )


class Migration(migrations.Migration):
    dependencies = [('profiles', '0020_collaborateur')]
    operations = [migrations.RunPython(creer_parvis, migrations.RunPython.noop)]
