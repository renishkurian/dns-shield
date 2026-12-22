"""Command desk module states. Run: python manage.py test dns.tests_desk"""
import json
import time
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from blocks.models import Adlist
from dns import ai_service, desk
from dns.models import AIUsageLog, QueryLog, SystemSetting
from dns_proxy import runtime_stats

LIVE = {
    'published_at': time.time(), 'queries_per_second': 0.43, 'uptime_seconds': 2708, 'queries_total': 100,
    'upstream_timeouts': 0, 'cache': {'hit_ratio': 32.2, 'size': 206},
    'clients': [{'ip': '10.0.0.5', 'private_dns': True}, {'ip': '10.0.0.6', 'private_dns': False}],
    'modules_info': {'adblock_engine_enabled': True, 'adblock_active': True, 'adblock_rules_count': 22,
                     **{g: True for g in desk.GUARDS}},
}


# A private in-memory cache: clearing the real one would empty Redis for the running app.
@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
                                       'LOCATION': 'desk-tests'}})
class DeskTests(TestCase):
    def setUp(self):
        cache.clear()

    def states(self, live=LIVE):
        with mock.patch.object(runtime_stats, 'read', return_value=live), \
             mock.patch.object(desk.subprocess, 'run', return_value=mock.Mock(stdout='active\n')):
            return {m['id']: (m['state'], m['detail']) for m in desk.modules()}

    def test_live_numbers(self):
        got = self.states()
        self.assertEqual(got['engine'], ('ok', '0.4 lookups/s · up 45m'))
        self.assertEqual(got['cache'], ('ok', '32% answered from memory · 206 names'))
        self.assertEqual(got['devices'], ('ok', '2 online'))
        self.assertEqual(got['guard'], ('ok', '5 of 5 checks on'))
        self.assertEqual(got['resolver'], ('ok', 'Unbound · 0 timeouts'))
        self.assertNotIn('status check failed', [d for _, d in got.values()])

    def test_stopped_engine_is_down(self):
        got = self.states(live=None)
        for key in ('engine', 'adblock', 'guard', 'resolver', 'cache', 'devices'):
            self.assertEqual(got[key], desk.NO_DATA)

    def test_old_list_needs_attention(self):
        Adlist.objects.create(url='http://a.test/1', name='a', last_updated=timezone.now(), domain_count=5)
        self.assertEqual(self.states()['lists'], ('ok', '5 domains · 1 list'))
        Adlist.objects.create(url='http://a.test/2', name='b')
        self.assertEqual(self.states()['lists'], ('warn', '1 of 2 lists out of date'))

    def test_ai_states(self):
        self.assertEqual(self.states()['ai'][0], 'off')
        for key, value in {'ai_enabled': 'true', 'ai_provider': 'claude_browser'}.items():
            SystemSetting.objects.create(key=key, value=value)
        self.assertEqual(self.states()['ai'], ('ok', 'ready · no fallback'))
        for provider, status, state in (('claude_browser', 'error', 'down'), ('fallback', 'ok', 'warn'),
                                        ('fallback', 'error', 'down'), ('claude_browser', 'ok', 'ok')):
            AIUsageLog.objects.create(feature='f', provider=provider, status=status)
            self.assertEqual(self.states()['ai'][0], state)

    def test_health_problems(self):
        SystemSetting.objects.create(key=desk.STATE_KEY, value=json.dumps({'alerted': {'disk': 1}}))
        self.assertEqual(self.states()['health'], ('warn', 'low disk space'))

    def test_api_needs_login(self):
        self.assertIn(self.client.get('/api/stats/desk').status_code, (401, 403))
        self.client.force_login(get_user_model().objects.create_user('u', password='x'))
        self.assertEqual(len(self.client.get('/api/stats/desk').json()['modules']), len(desk.MODULES))

    def test_last_ai_run(self):
        self.assertIsNone(desk.last_ai_run())
        AIUsageLog.objects.create(feature='ai_report', provider='claude_browser', status='error')
        row = AIUsageLog.objects.create(feature='ai_report', provider='fallback', status='ok')
        self.assertEqual(desk.last_ai_run(), {'id': row.id, 'feature': 'ai_report', 'ok': True, 'fallback': True})

    def test_failed_ai_insight_is_an_error_and_is_not_repeated(self):
        self.client.force_login(get_user_model().objects.create_user('u', password='x'))
        QueryLog.objects.create(domain='ads.test', client_ip='10.0.0.5', status='blocked_list')
        with mock.patch.object(ai_service, 'ask_ai', side_effect=ValueError('secret detail')) as ask:
            for _ in range(2):
                res = self.client.get('/api/stats/ai-insight')
                self.assertEqual(res.status_code, 503)
                self.assertNotIn('secret', res.content.decode())
            self.assertEqual(ask.call_count, 1)
            self.client.get('/api/stats/ai-insight?refresh=1')
            self.assertEqual(ask.call_count, 2)
