"""DNS Settings page. Run: python manage.py test dns.tests_dns_settings"""
import socket
from unittest import mock

import dnslib
from django.contrib.auth import get_user_model
from django.test import TestCase

from dns.dns_settings import problem
from dns.models import SystemSetting


class DnsSettingsTests(TestCase):
    def patch(self, **body):
        admin = get_user_model().objects.create_superuser('a', password='x')
        admin.profile.role = 'admin'
        admin.profile.save()
        self.client.force_login(admin)
        return self.client.patch('/api/settings', body, content_type='application/json')

    def test_problem(self):
        good = {'block_mode': 'block_page', 'log_retention_days': '30', 'cache_min_ttl': '0', 'block_ip_v6': '::',
                'access_allowed_clients': '192.168.0.0/24, 10.0.0.5', 'upstream_extra_servers': '1.1.1.1:53, 8.8.8.8',
                'block_page_ip': '', 'unknown_key': 'anything'}
        bad = {'block_mode': 'nxdomian', 'log_retention_days': '0', 'cache_min_ttl': '-1', 'block_ip_v4': '::',
               'access_allowed_clients': '192.168.0.0/33', 'upstream_extra_servers': '1.1.1.1:99999',
               'bogus_nxdomain_ips': '1.2.3', 'upstream_mode': 'x'}
        for key, value in good.items():
            self.assertIsNone(problem(key, value), key)
        for key, value in bad.items():
            self.assertTrue(problem(key, value), key)

    def test_bad_value_saves_nothing_but_old_ones_do_not_get_in_the_way(self):
        SystemSetting.objects.update_or_create(key='cache_min_ttl', defaults={'value': 'old junk'})
        res = self.patch(block_mode='oops', log_retention_days='7', cache_min_ttl='old junk')
        self.assertEqual((res.status_code, list(res.json()['errors'])), (400, ['block_mode']))
        self.assertFalse(SystemSetting.objects.filter(key='log_retention_days', value='7').exists())
        res = self.client.patch('/api/settings', {'log_retention_days': '7', 'cache_min_ttl': 'old junk'},
                                content_type='application/json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(SystemSetting.objects.get(key='log_retention_days').value, '7')

    def test_diagnostics_understands_every_block_mode(self):
        def blocked(answer, rcode=0):
            class FakeSocket:
                def __init__(self, *args):
                    pass
                settimeout = close = __init__

                def sendto(self, data, addr):
                    self.query = dnslib.DNSRecord.parse(data)

                def recvfrom(self, size):
                    reply = self.query.reply()
                    reply.header.rcode = rcode
                    if answer:
                        reply.add_answer(*dnslib.RR.fromZone(f'{self.query.q.qname} 60 A {answer}'))
                    return reply.pack(), None
            with mock.patch.object(socket, 'socket', FakeSocket), \
                    mock.patch('dns_proxy.matcher.detect_block_page_ip', return_value='192.168.0.50'):
                result = self.client.post('/api/system/diagnostics').json()['block_test']
                self.assertNotIn('error', result)
                return result['success']
        self.assertTrue(blocked('192.168.0.50'))   # block page
        self.assertTrue(blocked('0.0.0.0'))
        self.assertTrue(blocked(None, dnslib.RCODE.NXDOMAIN))
        self.assertTrue(blocked(None, dnslib.RCODE.REFUSED))
        self.assertFalse(blocked('142.250.1.1'))
