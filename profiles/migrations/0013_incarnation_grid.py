from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):

    dependencies = [
        ("profiles", "0012_profil_agence_artistes"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="peut_enseigner",
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name="userprofile",
            name="je_cherche",
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name="userprofile",
            name="est_en_vedette",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="userprofile",
            name="derniere_activite",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.CreateModel(
            name="Evenement",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("titre", models.CharField(max_length=200)),
                ("lieu", models.CharField(blank=True, max_length=200)),
                ("date_debut", models.DateField()),
                ("lien", models.CharField(blank=True, max_length=500)),
                ("description", models.CharField(blank=True, max_length=400)),
                ("created", models.DateTimeField(default=django.utils.timezone.now)),
                ("cree_par", models.ForeignKey(
                    blank=True, null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name="evenements_crees",
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={"ordering": ["date_debut"]},
        ),
    ]
