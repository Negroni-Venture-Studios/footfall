"""The settings page's storage: the settings row, a person's own ceiling, who started a run and
its action ceiling, and the two new audit actions."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('runs', '0003_audit_log_append_only'),
    ]

    operations = [
        migrations.AddField(
            model_name='person',
            name='day_ceiling_usd',
            field=models.DecimalField(decimal_places=2, max_digits=10, null=True),
        ),
        migrations.AddField(
            model_name='run',
            name='max_actions',
            field=models.PositiveSmallIntegerField(default=30),
        ),
        migrations.AddField(
            model_name='run',
            name='started_by',
            field=models.BigIntegerField(db_index=True, null=True),
        ),
        # The new actions are choices only, so the table is left alone: SQLite would rebuild
        # `runs_auditevent` for an AlterField, and the rebuild drops the append-only triggers
        # that `0003_audit_log_append_only` made.
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AlterField(
                    model_name="auditevent",
                    name="action",
                    field=models.CharField(
                        choices=[
                            ("setup_code_used", "Setup Code Used"),
                            ("setup_code_wrong", "Setup Code Wrong"),
                            ("app_created", "App Created"),
                            ("app_installed", "App Installed"),
                            ("app_uninstalled", "App Uninstalled"),
                            ("signed_in", "Signed In"),
                            ("sign_in_refused", "Sign In Refused"),
                            ("access_lost", "Access Lost"),
                            ("role_changed", "Role Changed"),
                            ("setting_changed", "Setting Changed"),
                            ("key_changed", "Key Changed"),
                        ],
                        max_length=32,
                    ),
                ),
            ],
        ),
        migrations.CreateModel(
            name='InstanceSettings',
            fields=[
                ('id', models.PositiveSmallIntegerField(default=1, primary_key=True, serialize=False)),
                ('model', models.CharField(max_length=100, null=True)),
                ('personas_per_run', models.PositiveIntegerField(null=True)),
                ('personas_at_once', models.PositiveIntegerField(null=True)),
                ('queued_runs', models.PositiveIntegerField(null=True)),
                ('retention_days', models.PositiveIntegerField(null=True)),
                ('max_actions', models.PositiveIntegerField(null=True)),
                ('run_ceiling_usd', models.DecimalField(decimal_places=2, max_digits=10, null=True)),
                ('day_ceiling_usd', models.DecimalField(decimal_places=2, max_digits=10, null=True)),
                ('default_personas', models.JSONField(null=True)),
            ],
            options={
                'constraints': [models.CheckConstraint(condition=models.Q(('id', 1)), name='instance_settings_is_one_row')],
            },
        ),
    ]
