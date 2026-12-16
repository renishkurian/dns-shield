"""
GravityDomain had three indexes starting with `domain`: the (domain, adlist)
unique constraint plus two plain domain indexes. The unique index already
serves every domain lookup, so the other two are dropped (instant DROP INDEX,
no table rebuild). Saves ~110 MB and speeds up gravity runs.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('blocks', '0003_appcategory_appcontrol'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    'DROP INDEX IF EXISTS "blocks_gravitydomain_domain_8aeea72a";',
                    reverse_sql='CREATE INDEX IF NOT EXISTS "blocks_gravitydomain_domain_8aeea72a" ON "blocks_gravitydomain" ("domain");',
                ),
                migrations.RunSQL(
                    'DROP INDEX IF EXISTS "blocks_grav_domain_4182e3_idx";',
                    reverse_sql='CREATE INDEX IF NOT EXISTS "blocks_grav_domain_4182e3_idx" ON "blocks_gravitydomain" ("domain");',
                ),
            ],
            state_operations=[
                migrations.RemoveIndex(
                    model_name='gravitydomain',
                    name='blocks_grav_domain_4182e3_idx',
                ),
                migrations.AlterField(
                    model_name='gravitydomain',
                    name='domain',
                    field=models.CharField(max_length=255),
                ),
            ],
        ),
    ]
