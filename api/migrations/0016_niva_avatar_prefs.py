from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0015_niva_jarvis_3_0"),
    ]

    operations = [
        migrations.AddField(
            model_name="nivacompanionsettings",
            name="avatar_prefs",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
