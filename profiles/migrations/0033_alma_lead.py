from django.db import migrations, models
import django.utils.timezone


class Migration(migrations.Migration):

    dependencies = [
        ("profiles", "0032_questionvillage_video_thumbnail"),
    ]

    operations = [
        migrations.CreateModel(
            name="AlmaLead",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("nom", models.CharField(max_length=150)),
                ("village", models.CharField(max_length=150)),
                ("contact", models.CharField(blank=True, default="", max_length=200)),
                ("message", models.TextField(blank=True, default="")),
                ("consentement_loi25", models.BooleanField(default=False)),
                ("texte_consentement", models.CharField(blank=True, default="", max_length=400)),
                ("page_origine", models.CharField(blank=True, default="", max_length=300)),
                ("source", models.CharField(db_index=True, default="neovillage-alma", max_length=40)),
                ("traite", models.BooleanField(db_index=True, default=False)),
                ("created", models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
            ],
            options={
                "verbose_name": "Visiteur Alma (lead)",
                "verbose_name_plural": "Visiteurs Alma (leads)",
                "ordering": ["-created", "-id"],
            },
        ),
    ]
