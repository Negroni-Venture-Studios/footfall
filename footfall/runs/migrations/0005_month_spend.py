"""Each person's spend for each month, which the sweep keeps as it deletes their runs."""

from decimal import Decimal
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('runs', '0004_settings'),
    ]

    operations = [
        migrations.CreateModel(
            name='MonthSpend',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('person', models.BigIntegerField()),
                ('month', models.DateField()),
                ('usd', models.DecimalField(decimal_places=6, default=Decimal('0'), max_digits=14)),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('person', 'month'), name='one_total_per_month')],
            },
        ),
    ]
