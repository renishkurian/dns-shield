"""Network Map device sessions and summary. Run: python manage.py test dns.tests_device_activity"""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from dns.device_activity import sessions
from dns.models import DomainCategory, QueryLog


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
                                       'LOCATION': 'tests-device-activity'}})
class DeviceActivityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.now = timezone.now()

    def log(self, ip, minutes_ago, domain='x.com', status='allowed'):
        row = QueryLog.objects.create(domain=domain, client_ip=ip, status=status)
        QueryLog.objects.filter(pk=row.pk).update(timestamp=self.now - timedelta(minutes=minutes_ago))

    def login(self):
        self.client.force_login(get_user_model().objects.create_user('u', password='x'))

    def test_session_starts_after_the_last_long_gap(self):
        for m in (1, 10, 24, 38, 60, 70):   # 38 → 60 is a 22 minute gap
            self.log('10.0.0.5', m)
        self.log('10.0.0.6', 16)            # already gone
        self.log('10.0.0.7', 2)
        self.log('127.0.0.1', 1)
        self.assertEqual(sessions(self.now), {
            '10.0.0.5': self.now - timedelta(minutes=38), '10.0.0.7': self.now - timedelta(minutes=2)})

    def test_endpoints_need_login(self):
        for url in ('/api/clients/sessions', '/api/clients/activity?ip=10.0.0.5'):
            self.assertIn(self.client.get(url).status_code, (401, 403))

    def test_activity(self):
        self.login()
        DomainCategory.objects.create(domain='shop.co.uk', category='shopping')
        DomainCategory.objects.create(domain='cdn.net', category='cdn')
        self.log('10.0.0.5', 1, 'www.shop.co.uk')
        self.log('10.0.0.5', 2, 'www.shop.co.uk')
        self.log('10.0.0.5', 3, 'img.shop.co.uk')
        self.log('10.0.0.5', 4, 'a.cdn.net')
        self.log('10.0.0.5', 5, 'track.bad.com', 'blocked_list')
        self.log('10.0.0.5', 6, 'nas.local')
        self.log('10.0.0.5', 60 * 30, 'old.com')
        self.log('10.0.0.50', 1, 'other-device.com')
        got = self.client.get('/api/clients/activity?ip=10.0.0.5').json()
        self.assertEqual((got['total'], got['blocked']), (6, 1))
        self.assertEqual(got['sites'], [{'site': 'shop.co.uk', 'count': 3, 'category': 'shopping'}])
        self.assertEqual(got['categories'][0], {'category': 'shopping', 'count': 3})
        self.assertEqual([(r['domain'], r['count'], r['blocked']) for r in got['recent']][:4], [
            ('www.shop.co.uk', 2, False), ('img.shop.co.uk', 1, False),
            ('a.cdn.net', 1, False), ('track.bad.com', 1, True)])
        week = self.client.get('/api/clients/activity?ip=10.0.0.5&range=7d').json()
        self.assertEqual(week['total'], 7)
        self.assertEqual(self.client.get('/api/clients/activity?ip=nope').status_code, 400)
        self.assertEqual(self.client.get('/api/clients/activity?ip=10.9.9.9').json()['total'], 0)
