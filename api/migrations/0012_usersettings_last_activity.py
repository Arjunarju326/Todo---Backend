# Track last authenticated activity for admin users list

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('api', '0011_niva_usage_daily'),
    ]

    operations = [
        migrations.AddField(
            model_name='usersettings',
            name='last_activity_at',
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
    ]
