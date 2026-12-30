import logging
import os
import sys

from apscheduler.schedulers.background import BackgroundScheduler
from django.utils import timezone as dj_timezone

logger = logging.getLogger(__name__)

_scheduler = None

# Not strftime('%a'), which depends on the locale.
DAY_NAMES = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')


def rule_is_active(rule, now) -> bool:
    """
    Whether a rule's window covers `now` (local time). A window that passes
    midnight belongs to the day it starts: Fri 22:00-06:00 runs into Saturday.
    """
    days = [d.strip() for d in rule.days.split(',')]
    clock = now.time()
    today = DAY_NAMES[now.weekday()] in days
    yesterday = DAY_NAMES[now.weekday() - 1] in days
    if rule.start_time <= rule.end_time:
        return today and rule.start_time <= clock <= rule.end_time
    return (today and clock >= rule.start_time) or (yesterday and clock <= rule.end_time)


def check_scheduled_rules():
    """
    Switch scheduled blocks on and off, in the machine's own timezone.
    Runs every minute. A target shared by several rules is on if any is active.
    """
    from dns.models import ScheduledRule, SystemEvent
    from blocks.models import BlockedDomain, Pattern, AppControl
    from dns.views import _reload_matcher

    lookups = {
        'domain': (BlockedDomain, 'domain'),
        'pattern': (Pattern, 'name'),
        'app_category': (AppControl, 'category__name'),
    }
    now = dj_timezone.now().astimezone(host_timezone())
    targets = {}
    for rule in ScheduledRule.objects.filter(enabled=True):
        if rule.rule_type in lookups:
            targets.setdefault((rule.rule_type, rule.target, rule.group_id), []).append(rule)

    changed = False
    for (rule_type, target, group_id), rules in targets.items():
        try:
            active = [r for r in rules if rule_is_active(r, now)]
            model, field = lookups[rule_type]
            updated = (model.objects.filter(**{field: target}, group_id=group_id)
                       .exclude(enabled=bool(active)))
            ids = list(updated.values_list('id', flat=True))
            if not ids:
                continue
            model.objects.filter(id__in=ids).update(enabled=bool(active))
            changed = True
            rule = (active or rules)[0]
            msg = f"Schedule '{rule.name}' {'activated' if active else 'deactivated'} for {target}"
            logger.info(msg)
            SystemEvent.objects.create(
                type='schedule_event',
                message=msg,
                severity='info',
                data={'rule_id': rule.id, 'active': bool(active)},
            )
        except Exception as e:
            logger.error(f'Error applying schedule for {target}: {e}')

    if changed:
        _reload_matcher()


def check_ai_auto_profiler():
    """Run Smart AI behavioral profiler when the configured interval is due."""
    try:
        from dns.ai_worker import maybe_run_auto_profiler
        maybe_run_auto_profiler()
    except Exception as e:
        logger.error('AI auto profiler tick failed: %s', e)


def identify_categories():
    """Find the category of new websites, when switched on in the AI settings."""
    try:
        from dns.domain_category import identify_pending
        identify_pending()
    except Exception as e:
        logger.warning('Automatic website categories failed, next try in an hour: %s', e)


def cleanup_old_query_logs():
    """
    Delete query logs older than log_retention_days (default 30).
    Batched deletes keep SQLite responsive under large tables (~1M+ rows).
    """
    from datetime import timedelta

    from dns.models import QueryLog, SystemSetting

    try:
        row = SystemSetting.objects.filter(key='log_retention_days').first()
        days = int(row.value) if row and str(row.value).isdigit() else 30
    except Exception:
        days = 30

    if days <= 0:
        return

    cutoff = dj_timezone.now() - timedelta(days=days)
    batch_size = 5000
    total = 0
    while True:
        ids = list(
            QueryLog.objects.filter(timestamp__lt=cutoff)
            .values_list('id', flat=True)[:batch_size]
        )
        if not ids:
            break
        deleted, _ = QueryLog.objects.filter(id__in=ids).delete()
        total += deleted
        if deleted < batch_size:
            break

    if total:
        logger.info('Purged %s query logs older than %s days', total, days)


def update_blocklists():
    """Refresh every enabled blocklist. A list that fails keeps its current domains."""
    import asyncio

    from gravity.updater import run_gravity_update
    asyncio.run(run_gravity_update())


def check_health():
    from dns.health_alerts import run_health_checks
    run_health_checks()


def host_timezone():
    """The machine's own timezone. Django sets TZ to UTC, which hides it from APScheduler."""
    from zoneinfo import ZoneInfo
    try:
        with open('/etc/localtime', 'rb') as f:
            return ZoneInfo.from_file(f)
    except (OSError, ValueError):
        return ZoneInfo('UTC')


def start_scheduler():
    global _scheduler
    if _scheduler is not None:
        return _scheduler

    _scheduler = BackgroundScheduler()
    _scheduler.add_job(check_scheduled_rules, 'interval', minutes=1, id='check_schedules', replace_existing=True)
    _scheduler.add_job(check_ai_auto_profiler, 'interval', minutes=1, id='ai_auto_profiler', replace_existing=True)
    _scheduler.add_job(identify_categories, 'interval', minutes=10, id='identify_categories', replace_existing=True)
    _scheduler.add_job(
        cleanup_old_query_logs,
        'interval',
        hours=6,
        id='query_log_retention',
        replace_existing=True,
    )
    _scheduler.add_job(
        update_blocklists,
        'cron',
        hour=3,
        minute=30,
        timezone=host_timezone(),
        misfire_grace_time=3600,
        id='blocklist_update',
        replace_existing=True,
    )
    _scheduler.add_job(check_health, 'interval', hours=1, id='health_checks', replace_existing=True)
    _scheduler.start()
    logger.info('DNS Shield background scheduler started (rules + AI + log retention + blocklists + health).')
    return _scheduler


def should_start_on_ready() -> bool:
    """Avoid starting during migrate/collectstatic and Django autoreload parent."""
    skip_cmds = {
        'migrate', 'makemigrations', 'collectstatic', 'shell', 'test',
        'createsuperuser', 'create_default_settings', 'db_maintenance',
        # The DNS proxy is a separate process: running the scheduler there too
        # meant every job (schedule rules, AI profiler, log purge) ran twice.
        'run_proxy',
    }
    if any(cmd in sys.argv for cmd in skip_cmds):
        return False
    # Django runserver: only start in the reloader child
    if 'runserver' in sys.argv and os.environ.get('RUN_MAIN') != 'true':
        return False
    return True
