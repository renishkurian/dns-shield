"""Connected-now list. Run: python manage.py test dns.tests_presence"""
import time
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from dns.models import Client, QueryLog
from dns.serializers import ClientSerializer
from dns_proxy import presence, private_names, runtime_stats


class PresenceTests(TestCase):
    def setUp(self):
        presence._seen.clear()
        presence._tls_open.clear()
        self.phone = Client.objects.create(ip='10.0.0.5', name='Phone',
                                           last_seen=timezone.now() - timedelta(days=90))

    def test_last_seen_follows_lookups(self):
        self.assertFalse(ClientSerializer(self.phone).data['is_active'])
        presence.mark('10.0.0.5', secure=True)
        presence.mark('10.0.0.6')
        presence.save_last_seen()
        self.phone.refresh_from_db()
        self.assertTrue(ClientSerializer(self.phone).data['is_active'])
        self.assertEqual(Client.objects.count(), 1)

    def test_live_list(self):
        self.assertIn(self.client.get('/api/clients/live').status_code, (401, 403))
        self.client.force_login(get_user_model().objects.create_user('u', password='x'))
        presence.mark('10.0.0.5', secure=True)
        presence.mark('10.0.0.6')
        stats = {'published_at': time.time(), 'clients': presence.active()}
        with mock.patch.object(runtime_stats, 'read', return_value=stats):
            data = self.client.get('/api/clients/live').json()
        got = {d['ip']: (d['name'], d['private_dns'], d['client_id']) for d in data['devices']}
        self.assertEqual(got, {'10.0.0.5': ('Phone', True, self.phone.id), '10.0.0.6': ('', False, None)})
        with mock.patch.object(runtime_stats, 'read', return_value=None):
            self.assertFalse(self.client.get('/api/clients/live').json()['available'])

    def test_only_devices_without_history_are_new(self):
        self.client.force_login(get_user_model().objects.create_user('u', password='x'))
        for ip, minutes in (('10.0.0.6', 60), ('10.0.0.7', 1)):
            row = QueryLog.objects.create(domain='x.com', client_ip=ip, status='allowed')
            QueryLog.objects.filter(pk=row.pk).update(timestamp=timezone.now() - timedelta(minutes=minutes))
        Client.objects.create(ip='10.0.0.8', name='New phone')
        for n in (5, 6, 7, 8):
            presence.mark(f'10.0.0.{n}')
        stats = {'published_at': time.time(), 'clients': presence.active()}
        with mock.patch.object(runtime_stats, 'read', return_value=stats):
            data = self.client.get('/api/clients/live').json()
        self.assertEqual({d['ip'] for d in data['devices'] if d['is_new']}, {'10.0.0.7', '10.0.0.8'})

    def test_query_log_device_filter_is_exact(self):
        self.client.force_login(get_user_model().objects.create_user('u', password='x'))
        for ip in ('192.168.0.10', '192.168.0.102'):
            QueryLog.objects.create(domain='x.com', client_ip=ip, status='allowed')
        data = self.client.get('/api/queries?device=192.168.0.10&page=1&page_size=50').json()
        self.assertEqual([q['client_ip'] for q in data['results']], ['192.168.0.10'])


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
                                       'LOCATION': 'tests-clear-log'}})
class ClearQueryLogTests(TestCase):
    URL = '/api/system/clear-queries'

    def setUp(self):
        cache.clear()
        for ip in ('192.168.0.10', '192.168.0.10', '192.168.0.10', '192.168.0.102'):
            QueryLog.objects.create(domain='x.com', client_ip=ip, status='allowed')

    def login(self):
        self.client.force_login(get_user_model().objects.create_user('u', password='x'))

    def clear(self, body):
        return self.client.post(self.URL, body, content_type='application/json')

    def test_needs_login(self):
        self.assertIn(self.clear({}).status_code, (401, 403))
        self.assertEqual(QueryLog.objects.count(), 4)

    def test_one_device_only(self):
        self.login()
        with mock.patch('dns.views.ClearQueryLogView.BATCH', 2):
            self.assertEqual(self.clear({'device': '192.168.0.10'}).json()['deleted'], 3)
        self.assertEqual([q.client_ip for q in QueryLog.objects.all()], ['192.168.0.102'])

    def test_bad_device_deletes_nothing(self):
        self.login()
        for bad in ('', '  ', None, 'phone', '192.168.0'):
            self.assertEqual(self.clear({'device': bad}).status_code, 400, bad)
        self.assertEqual(self.client.post(self.URL + '?device=').status_code, 400)
        self.assertEqual(QueryLog.objects.count(), 4)

    def test_all(self):
        self.login()
        self.assertEqual(self.clear({}).json()['deleted'], 4)
        self.assertEqual(QueryLog.objects.count(), 0)

    def test_failure_is_reported(self):
        self.login()
        with mock.patch('dns.views.ClearQueryLogView._clear_device', side_effect=RuntimeError('db path')), \
                self.assertLogs('dns.views', 'ERROR'):
            res = self.clear({'device': '192.168.0.10'})
        self.assertEqual(res.status_code, 500)
        self.assertNotIn('db path', res.json()['error'])

    def test_cleared_device_is_not_called_new(self):
        self.login()
        self.clear({'device': '192.168.0.10'})
        live = [{'ip': ip, 'last_query': time.time()} for ip in ('192.168.0.10', '192.168.0.77')]
        with mock.patch.object(runtime_stats, 'read', return_value={'clients': live}):
            data = self.client.get('/api/clients/live').json()
        self.assertEqual([d['ip'] for d in data['devices'] if d['is_new']], ['192.168.0.77'])


class PrivateDnsNameTests(TestCase):
    def setUp(self):
        self.addCleanup(setattr, private_names, '_names', {})

    def login(self, role):
        user = get_user_model().objects.create_user(role, password='x', is_superuser=role == 'admin')
        profile = getattr(user, 'profile', None)
        if profile is not None:
            profile.role = role
            profile.save()
        self.client.force_login(user)

    def test_admin_only(self):
        self.login('user')
        self.assertEqual(self.client.get('/api/private-dns').status_code, 403)
        self.assertEqual(self.client.post('/api/private-dns', {'device': 'x'}).status_code, 403)

    def test_add_and_remove(self):
        self.login('admin')
        self.assertEqual(self.client.post('/api/private-dns', {'device': ' '}).status_code, 400)
        a = self.client.post('/api/private-dns', {'device': "Mum's Phone"}).json()
        b = self.client.post('/api/private-dns', {'device': 'Dad'}).json()
        self.assertRegex(a['hostname'], r'^mum-s-phone-[a-z0-9]{12}\.shield\.rklab\.online$')
        self.assertNotEqual(a['ip'], b['ip'])
        private_names.refresh(force=True)
        self.assertEqual(private_names.client_for(a['hostname'].upper()), a['ip'])
        self.assertEqual(len(self.client.get('/api/private-dns').json()['names']), 2)
        QueryLog.objects.create(domain='x.com', client_ip=a['ip'], status='allowed')
        self.assertEqual(self.client.delete(f"/api/private-dns/{a['id']}").status_code, 204)
        private_names.refresh(force=True)
        self.assertIsNone(private_names.client_for(a['hostname']))
        self.assertFalse(Client.objects.filter(ip=a['ip']).exists())
        self.assertNotEqual(self.client.post('/api/private-dns', {'device': 'New'}).json()['ip'], a['ip'])
