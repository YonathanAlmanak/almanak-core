from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('profiles', '0018_resonance_micro_ouvert'),
    ]

    operations = [
        migrations.AddField(
            model_name='userprofile',
            name='ical_url',
            field=models.CharField(blank=True, max_length=1000),
        ),
    ]
