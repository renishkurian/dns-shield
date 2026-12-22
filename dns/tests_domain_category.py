"""Website category + score. Run: python manage.py test dns.tests_domain_category"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase

from dns.domain_category import lookup
from dns.models import DomainCategory, DomainTrust, QueryLog, SystemSetting

IDENTIFY = '/api/queries/categories/identify'


class DomainCategoryTests(TestCase):
    def setUp(self):
        cache.delete('query_category_identify')
        self.admin = get_user_model().objects.create_superuser('a', password='x')
        self.admin.profile.role = 'admin'
        self.admin.profile.save()
        self.client.force_login(self.admin)
        for key, value in (('ai_enabled', 'true'), ('ai_provider', 'claude_browser')):
            SystemSetting.objects.update_or_create(key=key, defaults={'value': value})

    def post(self, url, domains):
        return self.client.post(url, {'domains': domains}, content_type='application/json')

    def test_lookup(self):
        DomainCategory.objects.create(domain='shop.com', category='shopping', score=90)
        DomainCategory.objects.create(domain='github.io', category='tech', score=90)
        DomainTrust.objects.create(domain='bad.shop.com', trust_score=5)
        got = lookup(['Shop.com.', 'www.shop.com', 'bad.shop.com', 'me.github.io', 'new.com'])
        self.assertEqual({d: (i['category'], i['score']) for d, i in got.items()}, {
            'Shop.com.': ('shopping', 90), 'www.shop.com': ('shopping', None),
            'bad.shop.com': ('shopping', 5),
        })

    def test_identify_saves_and_sends_only_unknown_public_names(self):
        DomainCategory.objects.create(domain='known.com', category='news', score=80)
        reply = {'items': [
            {'domain': 'tv.com', 'category': 'Electronics', 'score': 400, 'confidence': 'high'},
            {'domain': 'odd.com', 'category': 'nonsense', 'score': 'x'},
            {'domain': 'invented.com', 'category': 'news', 'score': 1}, 'junk',
        ]}
        with mock.patch('dns.ai_service.ask_ai', return_value=reply) as ask:
            res = self.post(IDENTIFY, ['tv.com', 'odd.com', 'known.com', 'nas.local', 'printer'])
        self.assertEqual(res.status_code, 200, res.content)
        prompt = ask.call_args.args[1]
        self.assertIn('tv.com', prompt)
        for name in ('known.com', 'nas.local', 'printer'):
            self.assertNotIn(name, prompt)
        rows = {r.domain: (r.category, r.score) for r in DomainCategory.objects.all()}
        self.assertEqual(rows, {'known.com': ('news', 80), 'tv.com': ('electronics', 100), 'odd.com': ('other', None)})
        # Must not mark names as trusted: that would hide them from the security profiler.
        self.assertFalse(DomainTrust.objects.exists())

    def test_ai_failure_releases_lock(self):
        with mock.patch('dns.ai_service.ask_ai', side_effect=ValueError('down')):
            self.assertEqual(self.post(IDENTIFY, ['tv.com']).status_code, 503)
            self.assertEqual(self.post(IDENTIFY, ['tv.com']).status_code, 503)

    def test_access(self):
        self.client.force_login(get_user_model().objects.create_user('viewer', password='x'))
        self.assertEqual(self.post('/api/queries/categories', ['tv.com']).json(), {'items': {}})
        self.assertEqual(self.post(IDENTIFY, ['tv.com']).status_code, 403)

    def test_csv_and_ai_report(self):
        QueryLog.objects.create(domain='tv.com', client_ip='10.0.0.5', status='allowed')
        reply = {'summary': 's', 'items': [{'domain': 'tv.com', 'category': 'electronics', 'score': 88}]}
        with mock.patch('dns.ai_service.ask_ai', return_value=reply):
            res = self.client.post('/api/ai/report', {'from': '2020-01-01', 'to': '2099-01-01'},
                                   content_type='application/json')
        self.assertEqual((res.status_code, res.json()['ai_classified']), (200, 1))
        self.assertIn('electronics,88', self.client.get('/api/queries/export').content.decode())
