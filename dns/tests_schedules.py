"""Tests for scheduled rules. Run: python manage.py test dns.tests_schedules"""
from datetime import datetime, time, timezone
from unittest import mock
from zoneinfo import ZoneInfo

from django.test import TestCase

from blocks.models import BlockedDomain
from dns import scheduler
from dns.models import ScheduledRule, SystemEvent

IST = ZoneInfo('Asia/Kolkata')


class ScheduleTests(TestCase):
    def setUp(self):
        self.block = BlockedDomain.objects.create(domain='game.com', block_type='exact', enabled=False)

    def rule(self, start, end, days='Fri', **kwargs):
        return ScheduledRule.objects.create(name='r', rule_type='domain', target='game.com', days=days,
                                            start_time=time(*start), end_time=time(*end), **kwargs)

    def blocked_at(self, day, hour, minute=0):
        """December 2026: the 18th is a Friday. Times are IST, passed in as UTC."""
        now = datetime(2026, 12, day, hour, minute, tzinfo=IST).astimezone(timezone.utc)
        with mock.patch.object(scheduler.dj_timezone, 'now', return_value=now), \
                mock.patch.object(scheduler, 'host_timezone', return_value=IST), \
                mock.patch('dns.views._reload_matcher'):
            scheduler.check_scheduled_rules()
        self.block.refresh_from_db()
        return self.block.enabled

    def test_uses_local_time(self):
        self.rule((22, 0), (23, 0))
        self.assertFalse(self.blocked_at(18, 21, 59))
        self.assertTrue(self.blocked_at(18, 22, 30))
        self.assertFalse(self.blocked_at(18, 23, 1))

    def test_uses_local_day(self):
        self.rule((1, 0), (3, 0))   # 02:00 IST on Friday is still Thursday in UTC
        self.assertTrue(self.blocked_at(18, 2))
        self.assertFalse(self.blocked_at(19, 2))

    def test_overnight_rule_ends_the_next_morning(self):
        self.rule((22, 0), (6, 0))
        self.assertFalse(self.blocked_at(18, 5))    # Thursday was not ticked
        self.assertTrue(self.blocked_at(18, 23))
        self.assertTrue(self.blocked_at(19, 5))
        self.assertFalse(self.blocked_at(19, 7))
        self.assertFalse(self.blocked_at(19, 23))

    def test_missed_end_is_caught_up_on_an_unticked_day(self):
        self.rule((20, 0), (23, 59))
        self.assertTrue(self.blocked_at(18, 21))
        self.assertFalse(self.blocked_at(19, 9))

    def test_rules_sharing_a_target_do_not_fight(self):
        self.rule((9, 0), (10, 0))
        self.rule((20, 0), (21, 0))
        self.assertTrue(self.blocked_at(18, 9, 30))
        self.assertTrue(self.blocked_at(18, 9, 31))
        self.assertEqual(SystemEvent.objects.count(), 1)
        self.assertFalse(self.blocked_at(18, 12))
        self.assertTrue(self.blocked_at(18, 20, 30))
