from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('profiles', '0014_micro_ouvert_audio_consentements'),
    ]

    operations = [
        migrations.AddField(
            model_name='userprofile',
            name='photos_carrousel',
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name='userprofile',
            name='carrousel_sources',
            field=models.JSONField(blank=True, default=list),
        ),
    ]
