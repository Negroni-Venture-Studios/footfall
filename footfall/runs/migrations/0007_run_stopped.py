"""The audit log records who stops a run."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('runs', '0006_run_from_github'),
    ]

    operations = [
        migrations.AlterField(
            model_name='auditevent',
            name='action',
            field=models.CharField(choices=[('setup_code_used', 'Setup Code Used'), ('setup_code_wrong', 'Setup Code Wrong'), ('app_created', 'App Created'), ('app_installed', 'App Installed'), ('app_uninstalled', 'App Uninstalled'), ('signed_in', 'Signed In'), ('sign_in_refused', 'Sign In Refused'), ('access_lost', 'Access Lost'), ('role_changed', 'Role Changed'), ('setting_changed', 'Setting Changed'), ('key_changed', 'Key Changed'), ('run_started', 'Run Started'), ('run_stopped', 'Run Stopped')], max_length=32),
        ),
    ]
