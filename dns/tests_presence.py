"""Connected-now list. Run: python manage.py test dns.tests_presence"""
import time
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from dns.models import Client
from dns.serializers import ClientSerializer
from dns_proxy import presence, runtime_stats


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
