"""A run keeps the hosts outside the server that its containers asked for."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('runs', '0007_run_stopped'),
    ]

    operations = [
        migrations.AddField(
            model_name='run',
            name='hosts',
            field=models.JSONField(blank=True, null=True),
        ),
    ]
