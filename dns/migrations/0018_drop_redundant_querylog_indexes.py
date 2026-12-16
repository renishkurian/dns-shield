"""
Drop QueryLog indexes that duplicate others:

* timestamp      — same as the (-timestamp) index (SQLite scans either way)
* client_ip      — prefix of the (client_ip, -timestamp) index
* dnssec_status  — 3-value column, never selective enough to be used

Done with DROP INDEX (instant) rather than AlterField, which on SQLite would
rebuild the whole table.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dns', '0017_logexcludeddomain'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    'DROP INDEX IF EXISTS "dns_querylog_timestamp_9cf68a33";',
                    reverse_sql='CREATE INDEX IF NOT EXISTS "dns_querylog_timestamp_9cf68a33" ON "dns_querylog" ("timestamp");',
                ),
                migrations.RunSQL(
                    'DROP INDEX IF EXISTS "dns_querylog_client_ip_549e7199";',
                    reverse_sql='CREATE INDEX IF NOT EXISTS "dns_querylog_client_ip_549e7199" ON "dns_querylog" ("client_ip");',
                ),
                migrations.RunSQL(
                    'DROP INDEX IF EXISTS "dns_querylog_dnssec_status_a196dd31";',
                    reverse_sql='CREATE INDEX IF NOT EXISTS "dns_querylog_dnssec_status_a196dd31" ON "dns_querylog" ("dnssec_status");',
                ),
            ],
            state_operations=[
                migrations.AlterField(
                    model_name='querylog',
                    name='timestamp',
                    field=models.DateTimeField(auto_now_add=True),
                ),
                migrations.AlterField(
                    model_name='querylog',
                    name='client_ip',
                    field=models.GenericIPAddressField(),
                ),
                migrations.AlterField(
                    model_name='querylog',
                    name='dnssec_status',
                    field=models.CharField(default='N/A', max_length=20),
                ),
            ],
        ),
    ]
