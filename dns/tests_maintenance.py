"""Blocklist updates, health alerts, hidden secrets, block page POSTs.
Run: python manage.py test dns.tests_maintenance"""
import asyncio
import json
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from blocks.models import Adlist, GravityDomain
from dns import alerts, health_alerts
from dns.models import AIUsageLog, SystemEvent, SystemSetting
from gravity import updater


class SpecialRuleTests(TestCase):
    def test_only_rules_gravity_cannot_hold(self):
        text = '! c\n||plain.com^\n@@||ok.com^|\n||x.com^$important\nsite.com##.ad\n/re[0-9]/\n'
        self.assertEqual(updater.special_rules(text),
                         ['@@||ok.com^|', '||ok.com^', '||x.com^$important', '/re[0-9]/'])
        self.assertEqual(updater.parse_list(text), {'plain.com'})

    def test_plain_lists_have_none(self):
        self.assertEqual(updater.special_rules('# c\n127.0.0.1 localhost\n0.0.0.0 a.com\nb.com\n'), [])
        self.assertEqual(updater.parse_list('0.0.0.0 a.com\nb.com\nsub_x.c-d.com\n'),
                         {'a.com', 'b.com', 'sub_x.c-d.com'})


class SaveDomainsTests(TestCase):
    def setUp(self):
        self.adlist = Adlist.objects.create(url='http://l/1', name='one')

    def stored(self):
        return set(GravityDomain.objects.filter(adlist=self.adlist).values_list('domain', flat=True))

    def test_applies_only_differences(self):
        updater._save_domains(self.adlist, {'a.com', 'b.com'})
        kept = GravityDomain.objects.get(domain='b.com').id
        updater._save_domains(self.adlist, {'b.com', 'c.com'})
        self.assertEqual(self.stored(), {'b.com', 'c.com'})
        self.assertEqual(GravityDomain.objects.get(domain='b.com').id, kept)

    def test_broken_downloads_keep_the_list(self):
        full = {f'd{i}.com' for i in range(1500)}
        updater._save_domains(self.adlist, full)
        for bad in (set(), {'only.com'}):
            with self.assertRaises(ValueError):
                updater._save_domains(self.adlist, bad)
        self.assertEqual(self.stored(), full)


class UpdateRunTests(TransactionTestCase):
    def test_one_failing_list_does_not_stop_the_rest(self):
        import httpx
        good = Adlist.objects.create(url='http://l/good', name='good')
        gone = Adlist.objects.create(url='http://l/gone', name='gone')
        GravityDomain.objects.create(domain='old.com', adlist=gone)

        def serve(request):
            if request.url.path == '/gone':
                return httpx.Response(410)
            return httpx.Response(200, text='||new.com^\n@@||fine.com^\n')

        client = httpx.AsyncClient
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(updater, '_filters_dir', return_value=Path(folder)), \
                mock.patch.object(updater, 'broadcast', mock.AsyncMock()), \
                mock.patch.object(updater.httpx, 'AsyncClient',
                                  lambda **k: client(transport=httpx.MockTransport(serve))):
            asyncio.run(updater.run_gravity_update())
            self.assertEqual((Path(folder) / f'adlist_{good.id}.txt').read_text(), '@@||fine.com^\n||fine.com^')
        self.assertEqual(set(GravityDomain.objects.values_list('domain', flat=True)), {'new.com', 'old.com'})
        gone.refresh_from_db()
        good.refresh_from_db()
        self.assertIn('410', gone.last_error)
        self.assertIsNotNone(good.last_updated)

    def test_async_alert_reaches_the_database(self):
        asyncio.run(alerts.notify_event('gravity_fail', 'x'))
        self.assertEqual(SystemEvent.objects.get().severity, 'critical')


class HealthTests(TestCase):
    def run_checks(self, stats=None):
        stats = stats or {'started_at': 1, 'queries_total': 100, 'upstream_timeouts': 0}
        with mock.patch('dns_proxy.runtime_stats.read', return_value=stats):
            health_alerts.run_health_checks()
        return list(SystemEvent.objects.order_by('id').values_list('data__check', flat=True))

    def test_healthy_is_silent(self):
        Adlist.objects.create(url='http://l/1', name='one', last_updated=timezone.now())
        self.assertEqual(self.run_checks(), [])

    def test_stale_list_alerts_once_then_again_after_recovery(self):
        adlist = Adlist.objects.create(url='http://l/1', name='one', last_updated=timezone.now() - timedelta(days=9))
        self.run_checks()
        self.assertEqual(self.run_checks(), ['lists'])
        Adlist.objects.filter(id=adlist.id).update(last_updated=timezone.now())
        self.run_checks()
        Adlist.objects.filter(id=adlist.id).update(last_updated=None)
        self.assertEqual(self.run_checks(), ['lists', 'lists'])

    def test_ai_failures(self):
        for _ in range(3):
            AIUsageLog.objects.create(feature='f', provider='claude_browser', status='error')
        AIUsageLog.objects.create(feature='f', provider='fallback', status='ok')
        self.assertEqual(self.run_checks(), ['ai'])
        self.assertIn('fallback AI is answering', SystemEvent.objects.get().message)

    def test_timeouts_use_the_change_since_last_check(self):
        self.run_checks({'started_at': 1, 'queries_total': 100000, 'upstream_timeouts': 500})
        self.assertEqual(self.run_checks({'started_at': 1, 'queries_total': 101000, 'upstream_timeouts': 510}), [])
        self.assertEqual(self.run_checks({'started_at': 1, 'queries_total': 102000, 'upstream_timeouts': 600}), ['dns'])


class WebTests(TestCase):
    def test_settings_hide_secrets_from_users(self):
        for key in ('ai_api_key', 'ai_fallback_api_key', 'api_token_1', 'ai_claude_browser_accounts'):
            SystemSetting.objects.create(key=key, value='SECRET')
        user = get_user_model().objects.create_user('viewer', password='x')
        self.client.force_login(user)
        response = self.client.get('/api/settings')
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'SECRET')
        self.assertEqual(response.json()['ai_has_key'], 'true')

    def test_app_posts_to_blocked_sites_are_quiet(self):
        post = lambda data: self.client.post('/__blockpage__', data, headers={'X-Blocked-Host': 'ads.example'})
        self.assertEqual(post({'v': '1'}).status_code, 204)
        self.assertEqual(self.client.post('/__blockpage__', json.dumps({}), content_type='application/json',
                                          headers={'X-Blocked-Host': 'ads.example'}).status_code, 204)
        self.assertEqual(post({'token': 'forged'}).status_code, 400)


class SideFileTests(TestCase):
    def test_side_files_copy_the_database_permissions(self):
        from config.db_tuning import _fix_side_file_perms
        with tempfile.TemporaryDirectory() as folder:
            db = os.path.join(folder, 'db.sqlite3')
            for path, mode in ((db, 0o660), (db + '-wal', 0o666), (db + '-shm', 0o600)):
                Path(path).touch()
                os.chmod(path, mode)
            _fix_side_file_perms(db)
            for suffix in ('-wal', '-shm'):
                self.assertEqual(os.stat(db + suffix).st_mode & 0o777, 0o660)


class BackupSecretsTests(TestCase):
    SECRETS = {'ai_api_key': 'k1-secret', 'ai_fallback_api_key': 'k2-secret',
               'ai_claude_browser_accounts': '[{"session_key": "k3-secret"}]', 'api_token_7': 'k4-secret'}

    def setUp(self):
        from dns.models import SystemSetting
        for key, value in {**self.SECRETS, 'block_mode': 'null_ip'}.items():
            SystemSetting.objects.update_or_create(key=key, defaults={'value': value})

    def test_secrets_only_exported_when_asked(self):
        import json
        from dns.backup_manager import export_config
        plain = json.dumps(export_config())
        self.assertNotIn('-secret', plain)
        self.assertIn('null_ip', plain)
        full = json.dumps(export_config(include_secrets=True))
        for n in range(1, 5):
            self.assertIn(f'k{n}-secret', full)

    def test_replace_keeps_secrets_and_phone_names(self):
        from dns.backup_manager import export_config, import_config
        from dns.models import Client, PrivateDnsName, SystemSetting
        phone = Client.objects.create(ip='10.53.53.1', name='Phone')
        PrivateDnsName.objects.create(label='phone-x', client=phone)
        backup = export_config()
        Client.objects.create(ip='192.168.0.9', name='Added later')
        import_config(backup, mode='replace')
        for key, value in self.SECRETS.items():
            self.assertEqual(SystemSetting.objects.get(key=key).value, value)
        self.assertEqual(PrivateDnsName.objects.get().client.ip, '10.53.53.1')
        self.assertFalse(Client.objects.filter(ip='192.168.0.9').exists())
