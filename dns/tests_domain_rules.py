"""Domain block rules page. Run: python manage.py test dns.tests_domain_rules"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase

from blocks.models import AllowedDomain, BlockedDomain, Pattern
from dns_proxy.matcher import Matcher


class DomainRuleTests(TestCase):
    def setUp(self):
        admin = get_user_model().objects.create_superuser('a', password='x')
        admin.profile.role = 'admin'
        admin.profile.save()
        self.client.force_login(admin)

    def post(self, url, **body):
        return self.client.post(url, body, content_type='application/json')

    def test_test_box_agrees_with_the_proxy(self):
        BlockedDomain.objects.create(domain='https://s0.2mdn.net/', block_type='regex')
        BlockedDomain.objects.create(domain='taboola.com', block_type='wildcard')
        BlockedDomain.objects.create(domain='exact.com', block_type='exact')
        AllowedDomain.objects.create(domain='ok.exact.com', allow_type='exact')
        Pattern.objects.create(name='Trackers', pattern='tracker', pattern_type='keyword')
        matcher = Matcher()
        engine = {'filter.com': ('block', '||filter.com^'), 'exact.com': ('exception', '@@||exact.com^')}
        matcher.adblock_verdict = lambda d: engine.get(d)
        with mock.patch('dns_proxy.matcher.get_matcher', return_value=matcher):
            def result(domain):
                data = self.post('/api/blocks/domains/test', domain=domain).json()
                return data['result'], data['rule']
            self.assertEqual(result('https://cdn.taboola.com/x'), ('blocked_domain', 'taboola.com'))
            self.assertEqual(result('Taboola.com.'), ('blocked_domain', 'taboola.com'))
            self.assertEqual(result('https://s0.2mdn.net/'), ('allowed', None))   # the rule can never match
            self.assertEqual(result('filter.com'), ('blocked_list', 'Adblock: ||filter.com^'))
            self.assertEqual(result('exact.com')[0], 'allowed')   # an adlist exception wins over rules
            self.assertEqual(result('ok.exact.com'), ('allowed', 'allowlist'))
            self.assertEqual(result('my-tracker.com'), ('blocked_pattern', 'Trackers'))
            self.assertEqual(result('mask.icloud.com')[0], 'blocked_domain')
            with mock.patch.object(matcher, 'is_dga', return_value=True):
                self.assertEqual(result('new.com')[0], 'blocked_ai')
            for bad in ('', 'two words', 'https://['):
                self.assertEqual(self.post('/api/blocks/domains/test', domain=bad).status_code, 400, bad)

    def test_broken_regex_is_refused(self):
        def add(domain):
            return self.post('/api/blocks/domains', domain=domain, block_type='regex').status_code
        self.assertEqual(add('ads['), 400)
        self.assertEqual(add(r'^ads\d+\.'), 201)
        self.assertEqual(BlockedDomain.objects.count(), 1)
