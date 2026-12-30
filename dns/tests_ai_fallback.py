"""Tests for the fallback AI provider. Run: python manage.py test dns.tests_ai_fallback"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from django.test import TestCase

from dns import ai_service
from dns.models import AIUsageLog, SystemSetting


class FakeGateway(BaseHTTPRequestHandler):
    """Minimal OpenAI-compatible /v1/chat/completions."""
    status = 200
    content = 'from fallback'
    broken_models = ()
    replies = {}
    seen = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        FakeGateway.seen.append((self.path, self.headers['Authorization'], body['model']))
        out = json.dumps({
            'id': 'x', 'object': 'chat.completion', 'created': 0, 'model': body['model'],
            'choices': [{'index': 0, 'finish_reason': 'stop',
                         'message': {'role': 'assistant',
                                     'content': self.replies.get(body['model'], self.content)}}],
            'usage': {'prompt_tokens': 3, 'completion_tokens': 2, 'total_tokens': 5},
        }).encode()
        self.send_response(401 if body['model'] in self.broken_models else self.status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


class FallbackTests(TestCase):
    def setUp(self):
        FakeGateway.status, FakeGateway.content, FakeGateway.seen = 200, 'from fallback', []
        FakeGateway.broken_models, FakeGateway.replies = (), {}
        server = HTTPServer(('127.0.0.1', 0), FakeGateway)
        threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.configure(
            ai_enabled='true', ai_provider='claude_browser', ai_model='claude-sonnet-5',
            ai_fallback_enabled='true', ai_fallback_api_key='test-key', ai_fallback_model='free chat',
            ai_fallback_base_url=f'http://127.0.0.1:{server.server_port}/v1/',
        )

    def configure(self, **values):
        for key, value in values.items():
            SystemSetting.objects.update_or_create(key=key, defaults={'value': value})

    def test_gateway_as_main_provider(self):
        self.configure(ai_provider='omniroute', ai_fallback_enabled='false', ai_fallback_model='bad, good')
        FakeGateway.broken_models = ('bad',)
        self.assertEqual(ai_service.ask_ai('s', 'u'), 'from fallback')
        self.assertEqual(self.rows(), [('omniroute', 'error'), ('omniroute', 'ok')])
        FakeGateway.broken_models = ('bad', 'good')
        self.assertRaisesMessage(ValueError, 'OmniRoute failed', ai_service.ask_ai, 's', 'u')
        self.configure(ai_fallback_api_key='')
        self.assertRaisesMessage(ValueError, 'needs a URL', ai_service.ask_ai, 's', 'u')

    def rows(self):
        return list(AIUsageLog.objects.order_by('id').values_list('provider', 'status'))

    def test_failed_primary_uses_fallback(self):
        # No Claude accounts are configured, so the primary really fails.
        self.assertEqual(ai_service.ask_ai('s', 'u'), 'from fallback')
        self.assertEqual(FakeGateway.seen, [('/v1/chat/completions', 'Bearer test-key', 'free chat')])
        self.assertEqual(self.rows(), [('claude_browser', 'error'), ('fallback', 'ok')])

    def test_next_fallback_model_is_tried(self):
        self.configure(ai_fallback_model='banned, auto/best-free,')
        FakeGateway.broken_models = ('banned',)
        self.assertEqual(ai_service.ask_ai('s', 'u'), 'from fallback')
        self.assertEqual([s[2] for s in FakeGateway.seen], ['banned', 'auto/best-free'])
        self.assertEqual(self.rows(), [('claude_browser', 'error'), ('fallback', 'error'), ('fallback', 'ok')])

    def test_unreadable_json_moves_on(self):
        self.configure(ai_fallback_model='bad, good')
        FakeGateway.replies = {'bad': '{"insight":"x","label":"a",":"b"}', 'good': 'Sure:\n```json\n{"insight": "ok"}\n```'}
        with mock.patch.object(ai_service, '_ask_via_claude_browser', return_value=('no json here', 1, 1, 'm')):
            self.assertEqual(ai_service.ask_ai('s', 'u', json_kind=dict), {'insight': 'ok'})
        self.assertEqual(self.rows(), [('claude_browser', 'error'), ('fallback', 'error'), ('fallback', 'ok')])

    def test_app_domains_are_read_from_the_fallback(self):
        FakeGateway.content = '```json\n["a.test", "b.test"]\n```'
        self.assertEqual(ai_service.generate_app_domains('App'), ['a.test', 'b.test'])

    def test_working_primary_skips_fallback(self):
        with mock.patch.object(ai_service, '_ask_via_claude_browser', return_value=('hi', 1, 1, 'm')) as ask:
            self.assertEqual(ai_service.ask_ai('s', 'u'), 'hi')
        self.assertTrue(ask.call_args.kwargs['fail_fast'])
        self.assertEqual(FakeGateway.seen, [])
        self.assertEqual(self.rows(), [('claude_browser', 'ok')])

    def test_empty_primary_reply_uses_fallback(self):
        with mock.patch.object(ai_service, '_ask_via_claude_browser', return_value=('', 0, 0, 'm')):
            self.assertEqual(ai_service.ask_ai('s', 'u'), 'from fallback')

    def test_primary_without_key_uses_fallback(self):
        self.configure(ai_provider='openai', ai_api_key='')
        self.assertEqual(ai_service.ask_ai('s', 'u'), 'from fallback')

    def test_fallback_off_keeps_primary_error_and_waits(self):
        self.configure(ai_fallback_enabled='false')
        with mock.patch.object(ai_service, '_ask_via_claude_browser', side_effect=ValueError('boom')) as ask:
            with self.assertRaisesMessage(ValueError, 'boom'):
                ai_service.ask_ai('s', 'u')
        self.assertFalse(ask.call_args.kwargs['fail_fast'])
        self.assertEqual(FakeGateway.seen, [])

    def test_both_failing_reports_both(self):
        FakeGateway.status = 503
        with self.assertRaises(ValueError) as ctx:
            ai_service.ask_ai('s', 'u')
        self.assertIn('No Claude browser accounts', str(ctx.exception))
        self.assertIn('Fallback AI also failed', str(ctx.exception))
        self.assertEqual(self.rows(), [('claude_browser', 'error'), ('fallback', 'error')])

    def test_ai_disabled_never_calls_fallback(self):
        self.configure(ai_enabled='false')
        with self.assertRaises(ValueError):
            ai_service.ask_ai('s', 'u')
        self.assertEqual(FakeGateway.seen, [])

    def test_cooling_accounts_are_not_waited_for(self):
        ai_service.save_claude_browser_accounts(
            [{'id': 'a', 'name': 'a', 'session_key': 'k', 'org_id': 'o', 'is_default': True}])
        ai_service._set_account_cooldown({'id': 'a'}, ai_service.time.time() + 200)
        self.addCleanup(ai_service._clear_account_cooldown, {'id': 'a'})
        with mock.patch.object(ai_service.time, 'sleep') as sleep:
            self.assertEqual(ai_service.ask_ai('s', 'u'), 'from fallback')
        sleep.assert_not_called()

    def test_key_is_hidden_from_settings(self):
        self.configure(ai_api_key='secret-main', api_token_1='secret-token', x='1')
        ai_service.save_claude_browser_accounts([{'id': 'a', 'session_key': 'secret-cookie'}])
        out = ai_service.public_settings()
        self.assertNotIn('secret', str(out))
        self.assertNotIn('test-key', str(out))
        self.assertEqual((out['x'], out['ai_has_key'], out['ai_fallback_has_key']), ('1', 'true', 'true'))
