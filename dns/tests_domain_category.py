"""Website category + score. Run: python manage.py test dns.tests_domain_category"""
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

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

    def test_query_log_filter(self):
        for domain, category in (('shop.com', 'shopping'), ('help.shop.com', 'tech'), ('bbc.com', 'news')):
            DomainCategory.objects.create(domain=domain, category=category)
        DomainTrust.objects.create(domain='scored.com', trust_score=80)
        for domain in ('shop.com', 'www.shop.com', 'www.shop.com', 'help.shop.com', 'new.com', 'scored.com'):
            QueryLog.objects.create(domain=domain, client_ip='10.0.0.5', status='allowed')

        def got(query):
            data = self.client.get(f'/api/queries?{query}').json()
            self.assertEqual(data['count'], len(data['results']))
            return sorted(r['domain'] for r in data['results'])
        self.assertEqual(got('category=shopping'), ['shop.com', 'www.shop.com', 'www.shop.com'])
        self.assertEqual(got('category=tech'), ['help.shop.com'])
        self.assertEqual(got('category=news'), [])
        self.assertEqual(got('category=none'), ['new.com', 'scored.com'])
        self.assertEqual(got('category=shopping&domain=www'), ['www.shop.com', 'www.shop.com'])
        self.assertEqual(len(got('')), 6)
        QueryLog.objects.all().delete()
        self.assertEqual(got('category=none'), [])

    def test_category_counts(self):
        cache.delete_many([f"stats:StatsCategoriesView:/api/stats/categories?range={r}" for r in ("24h", "7d")])
        DomainCategory.objects.create(domain='shop.com', category='shopping')
        for domain, status in (('shop.com', 'allowed'), ('www.shop.com', 'blocked_list'),
                               ('www.shop.com', 'allowed'), ('new.com', 'blocked_ai'), ('old.com', 'allowed')):
            QueryLog.objects.create(domain=domain, client_ip='10.0.0.5', status=status)
        QueryLog.objects.filter(domain='old.com').update(timestamp=timezone.now() - timedelta(days=3))
        self.assertEqual(self.client.get('/api/stats/categories?range=24h').json(), [
            {'category': 'shopping', 'count': 3, 'blocked': 1},
            {'category': 'none', 'count': 1, 'blocked': 1},
        ])
        week = self.client.get('/api/stats/categories?range=7d').json()
        self.assertEqual(week[1], {'category': 'none', 'count': 2, 'blocked': 1})

    def test_automatic_identification(self):
        from dns.domain_category import AUTO_PAUSE, identify_pending
        cache.delete_many([AUTO_PAUSE, 'category_skip:quiet.com', 'category_skip:shop.co.uk', 'category_skip:me.github.io'])
        self.addCleanup(cache.delete_many, [AUTO_PAUSE, 'category_skip:quiet.com'])
        DomainCategory.objects.create(domain='known.com', category='news')
        for domain, times in (('a.b.shop.co.uk', 3), ('x.me.github.io', 2), ('quiet.com', 1),
                              ('www.known.com', 5), ('nas.local', 9)):
            for _ in range(times):
                QueryLog.objects.create(domain=domain, client_ip='10.0.0.5', status='allowed')
        reply = {'items': [{'domain': 'shop.co.uk', 'category': 'shopping', 'score': 90},
                           {'domain': 'me.github.io', 'category': 'tech', 'score': 70}]}
        with mock.patch('dns.ai_service.ask_ai', return_value=reply) as ask:
            self.assertEqual(identify_pending(), 0)   # off until switched on
            ask.assert_not_called()
            SystemSetting.objects.update_or_create(key='ai_auto_categories', defaults={'value': 'true'})
            self.assertEqual(identify_pending(), 2)
            self.assertTrue(ask.call_args.args[1].endswith('1. shop.co.uk\n2. me.github.io\n3. quiet.com'))
            self.assertEqual(identify_pending(), 0)   # quiet.com got no answer: not asked again
            self.assertEqual(ask.call_count, 1)
        self.assertEqual(lookup(['a.b.shop.co.uk'])['a.b.shop.co.uk']['category'], 'shopping')
        QueryLog.objects.create(domain='late.com', client_ip='10.0.0.5', status='allowed')
        with mock.patch('dns.ai_service.ask_ai', side_effect=ValueError('down')) as ask:
            self.assertRaises(ValueError, identify_pending)
            self.assertEqual(identify_pending(), 0)   # waits before trying a failing AI again
            self.assertEqual(ask.call_count, 1)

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
