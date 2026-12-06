from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("profiles", "0031_super_admin_et_carte_neovillage"),
    ]

    operations = [
        migrations.AddField(
            model_name="questionvillage",
            name="video",
            field=models.FileField(blank=True, default="", upload_to="questions_village/video/"),
        ),
        migrations.AddField(
            model_name="questionvillage",
            name="thumbnail",
            field=models.ImageField(blank=True, default="", upload_to="questions_village/thumb/"),
        ),
    ]
