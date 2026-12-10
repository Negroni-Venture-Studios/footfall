"""People make agent tokens, and the audit log records making and revoking them."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('runs', '0008_run_hosts'),
    ]

    operations = [
        migrations.AlterField(
            model_name='auditevent',
            name='action',
            field=models.CharField(choices=[('setup_code_used', 'Setup Code Used'), ('setup_code_wrong', 'Setup Code Wrong'), ('app_created', 'App Created'), ('app_installed', 'App Installed'), ('app_uninstalled', 'App Uninstalled'), ('signed_in', 'Signed In'), ('sign_in_refused', 'Sign In Refused'), ('access_lost', 'Access Lost'), ('role_changed', 'Role Changed'), ('setting_changed', 'Setting Changed'), ('key_changed', 'Key Changed'), ('run_started', 'Run Started'), ('run_stopped', 'Run Stopped'), ('token_made', 'Token Made'), ('token_revoked', 'Token Revoked')], max_length=32),
        ),
        migrations.CreateModel(
            name='AgentToken',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=64)),
                ('digest', models.CharField(max_length=64, unique=True)),
                ('scope', models.CharField(choices=[('runs', 'Runs'), ('read', 'Read')], max_length=8)),
                ('allowance_usd', models.DecimalField(decimal_places=2, max_digits=10, null=True)),
                ('made_at', models.DateTimeField()),
                ('expires_at', models.DateTimeField(null=True)),
                ('last_used_at', models.DateTimeField(null=True)),
                ('person', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='agent_tokens', to='runs.person')),
            ],
        ),
        migrations.CreateModel(
            name='AgentTokenRepository',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('repository', models.CharField(max_length=140)),
                ('token', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='repositories', to='runs.agenttoken')),
            ],
        ),
        migrations.AddConstraint(
            model_name='agenttoken',
            constraint=models.UniqueConstraint(fields=('person', 'name'), name='token_name_once'),
        ),
        migrations.AddConstraint(
            model_name='agenttokenrepository',
            constraint=models.UniqueConstraint(fields=('token', 'repository'), name='token_repository_once'),
        ),
    ]
