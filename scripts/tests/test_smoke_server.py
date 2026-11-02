"""Tests for the CI client and private, offline enrollment orchestration."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
from pathlib import Path
from threading import Thread
import unittest
from unittest.mock import Mock, patch

SPEC = importlib.util.spec_from_file_location('smoke_server', Path(__file__).parents[1] / 'smoke_server.py')
smoke_server = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke_server)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        status = 200 if self.headers.get('Cookie') == 'session=synthetic-session' else 401
        self.send_response(status)
        self.end_headers()
        self.wfile.write(b'private-body')

    def do_POST(self):
        self.send_response(200)
        self.send_header('Set-Cookie', 'session=synthetic-session; Path=/; HttpOnly; SameSite=lax')
        self.end_headers()

    def log_message(self, *_):
        pass


class ClientTests(unittest.TestCase):
    def test_login_cookie_persists_and_anonymous_client_stays_isolated(self):
        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f'http://127.0.0.1:{server.server_port}'
                session, anonymous = smoke_server.Client(origin), smoke_server.Client(origin)
                self.assertEqual(session.request('/private').status, 401)
                self.assertEqual(session.request('/login', 'POST', b'{}').status, 200)
                self.assertEqual(session.request('/private').status, 200)
                self.assertEqual(anonymous.request('/private').status, 401)
            finally:
                server.shutdown()
                thread.join()

    def test_failure_never_includes_sensitive_response_body(self):
        response = Mock(status=401)
        response.read.return_value = b'secret-session-material'
        with self.assertRaisesRegex(RuntimeError, 'expected HTTP 200, received 401') as error:
            smoke_server.expect(response, 200, 'login')
        self.assertNotIn('secret-session-material', str(error.exception))
        response.read.assert_not_called()


class EnrollmentTests(unittest.TestCase):
    @patch.object(smoke_server, 'compose')
    def test_enrollment_uses_operator_cli_and_cleans_up_bundle(self, compose):
        compose.side_effect = [Mock(), Mock(stdout='123456\n'), Mock()]
        self.assertEqual(smoke_server.enroll_code(Path('.env.server')), '123456')
        calls = compose.call_args_list
        self.assertIn('studio.authentication', calls[0].args)
        self.assertIn('--default-admin', calls[0].args)
        self.assertIn('totp', calls[1].args[-1])
        self.assertIn('unlink(missing_ok=True)', calls[2].args[-1])

    @patch.object(smoke_server, 'compose')
    def test_invalid_code_is_not_logged_and_bundle_is_removed(self, compose):
        compose.side_effect = [Mock(), Mock(stdout='unexpected-private-output'), Mock()]
        with self.assertRaisesRegex(RuntimeError, 'six-digit smoke code') as error:
            smoke_server.enroll_code(Path('.env.server'))
        self.assertNotIn('unexpected-private-output', str(error.exception))
        self.assertIn('unlink(missing_ok=True)', compose.call_args.args[-1])

    @patch.object(smoke_server, 'compose')
    def test_bundle_is_removed_even_when_enrollment_fails(self, compose):
        compose.side_effect = [RuntimeError('enrollment failed'), Mock()]
        with self.assertRaisesRegex(RuntimeError, 'enrollment failed'):
            smoke_server.enroll_code(Path('.env.server'))
        self.assertEqual(compose.call_count, 2)
        self.assertIn('unlink(missing_ok=True)', compose.call_args.args[-1])

    @patch.object(smoke_server.subprocess, 'run')
    def test_container_output_is_captured(self, run):
        smoke_server.compose(Path('.env.server'), 'exec', '-T', 'songcut', 'python', '-c', 'pass')
        self.assertTrue(run.call_args.kwargs['capture_output'])
        self.assertTrue(run.call_args.kwargs['check'])


if __name__ == '__main__':
    unittest.main()
