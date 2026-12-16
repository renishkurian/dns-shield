"""python manage.py db_maintenance [--no-vacuum] — WAL checkpoint, VACUUM, ANALYZE."""
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'Compact and optimise the SQLite database (safe while the proxy is running).'

    def add_arguments(self, parser):
        parser.add_argument('--no-vacuum', action='store_true',
                            help='Only checkpoint + ANALYZE (fast, no file rewrite).')

    def handle(self, *args, **options):
        from dns.db_maintenance import run_maintenance
        result = run_maintenance(vacuum=not options['no_vacuum'])
        self.stdout.write(self.style.SUCCESS(
            f"Done in {result['seconds']}s: {result['size_before_mb']} MB → "
            f"{result['size_after_mb']} MB (reclaimed {result['reclaimed_mb']} MB)"))
