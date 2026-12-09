"""A run of a repository on GitHub keeps its repository, ref and commit."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('runs', '0005_month_spend'),
    ]

    operations = [
        migrations.AddField(
            model_name='run',
            name='commit',
            field=models.CharField(blank=True, default='', max_length=40),
        ),
        migrations.AddField(
            model_name='run',
            name='ref',
            field=models.CharField(blank=True, default='', max_length=255),
        ),
        migrations.AddField(
            model_name='run',
            name='repository',
            field=models.CharField(blank=True, default='', max_length=140),
        ),
        migrations.AlterField(
            model_name='auditevent',
            name='action',
            field=models.CharField(choices=[('setup_code_used', 'Setup Code Used'), ('setup_code_wrong', 'Setup Code Wrong'), ('app_created', 'App Created'), ('app_installed', 'App Installed'), ('app_uninstalled', 'App Uninstalled'), ('signed_in', 'Signed In'), ('sign_in_refused', 'Sign In Refused'), ('access_lost', 'Access Lost'), ('role_changed', 'Role Changed'), ('setting_changed', 'Setting Changed'), ('key_changed', 'Key Changed'), ('run_started', 'Run Started')], max_length=32),
        ),
    ]
