"""Synthetic refresh credentials and mocked HTTPS only; no DB or socket access."""
import importlib
import json
import ssl
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch
from urllib.parse import parse_qs

from django.test import SimpleTestCase

from content_engine.delivery.errors import (
    AdapterConfigurationError, AdapterPermanentError, AdapterTransientError, AdapterUncertainError,
)
from content_engine.delivery.youtube import (
    GoogleOAuthHTTPTransport, GoogleRefreshTokenProvider, OAuthToken, YouTubeClient,
    YouTubeConfig, create_live_youtube_token_provider,
)
from content_engine.delivery.youtube.errors import Phase, YouTubeFailure, map_failure
from content_engine.delivery.youtube.oauth import GoogleOAuthTokenResponse, MAX_RESPONSE_BYTES
from tests.safe.test_youtube_foundation import response, request

CLIENT = 'synthetic-client-id'
SECRET = 'synthetic-client-secret+&='
REFRESH = 'synthetic-refresh-token+&='
ACCESS = 'synthetic-access-token'
DESCRIPTION = 'sensitive-provider-description'
SECRETS = (CLIENT, SECRET, REFRESH, ACCESS, DESCRIPTION, 'Authorization', 'raw-private-body')


def success(**overrides):
    return response(payload=dict(dict(access_token=ACCESS, expires_in=3600, token_type='Bearer'), **overrides))


class YouTubeOAuthTests(SimpleTestCase):
    def setUp(self):
        self.guards = [self.enterContext(patch(target, side_effect=AssertionError('IO forbidden')))
                       for target in ('socket.create_connection', 'socket.getaddrinfo',
                                      'socket.socket.connect', 'socket.socket.connect_ex',
                                      'socket.socket.sendto',
                                      'django.db.backends.base.base.BaseDatabaseWrapper.ensure_connection')]
        self.config = YouTubeConfig(CLIENT, SECRET, REFRESH)
        self.clock = Mock(return_value=1000)

    def tearDown(self):
        for guard in self.guards:
            guard.assert_not_called()

    def provider(self, *responses):
        connections = [Mock(getresponse=Mock(return_value=item)) for item in responses]
        factory = Mock(side_effect=connections)
        transport = GoogleOAuthHTTPTransport(timeout_seconds=12, connection_factory=factory)
        provider = GoogleRefreshTokenProvider(config=self.config, transport=transport, clock=self.clock)
        return provider, connections, factory

    def assert_safe(self, value):
        rendered = str(value) + repr(value)
        if isinstance(value, Exception):
            self.assertIsNone(value.__cause__)
            self.assertIsNone(value.__context__)
            rendered += ''.join(traceback.format_exception(value))
        for secret in SECRETS:
            self.assertNotIn(secret, rendered)

    def assert_failure(self, result, kind):
        self.assertIsInstance(result, YouTubeFailure)
        self.assertEqual(result.phase, Phase.TOKEN)
        self.assertFalse(result.ambiguous)
        error = map_failure(result)
        self.assertIsInstance(error, kind)
        self.assertNotIsInstance(error, AdapterUncertainError)
        self.assert_safe(result)
        self.assert_safe(error)

    def test_import_without_environment(self):
        # Reexecute module body, rather than relying on an already cached import.
        module = importlib.import_module('content_engine.delivery.youtube.oauth')
        with patch.dict('os.environ', {}, clear=True), patch('os.environ.get', side_effect=AssertionError('env')):
            spec = importlib.util.spec_from_file_location('content_engine.delivery.youtube._oauth_import_test', module.__file__)
            isolated = importlib.util.module_from_spec(spec)
            with patch.dict(sys.modules, {spec.name: isolated}):
                spec.loader.exec_module(isolated)

    def test_construction_does_not_call_transport_or_clock(self):
        transport = Mock()
        GoogleRefreshTokenProvider(config=self.config, transport=transport, clock=self.clock)
        transport.assert_not_called()
        self.assertEqual(transport.mock_calls, [])
        self.clock.assert_not_called()

    def test_factory_accepts_config_without_io(self):
        with patch('os.environ.get', side_effect=AssertionError('env')):
            self.assertIsInstance(create_live_youtube_token_provider(self.config), GoogleRefreshTokenProvider)

    def test_missing_credentials_safely_rejected(self):
        for index in range(3):
            values = [CLIENT, SECRET, REFRESH]
            values[index] = ''
            for construct in (lambda config: create_live_youtube_token_provider(config),
                              lambda config: GoogleRefreshTokenProvider(config=config, transport=Mock())):
                with self.assertRaises(AdapterConfigurationError) as caught:
                    construct(YouTubeConfig(*values))
                self.assert_safe(caught.exception)
                self.assertEqual(caught.exception.failure.phase, Phase.TOKEN)

    def test_invalid_timeout(self):
        for timeout in (None, True, '10', 0, -1, float('inf'), float('nan')):
            with self.assertRaises(AdapterConfigurationError) as caught:
                create_live_youtube_token_provider(self.config, timeout_seconds=timeout)
            self.assert_safe(caught.exception)

    def test_refresh_wire_contract(self):
        provider, connections, factory = self.provider(success())
        provider.get_token()
        call = connections[0].request.call_args
        self.assertEqual(factory.call_args.args, ('oauth2.googleapis.com',))
        self.assertEqual(call.args, ('POST', '/token'))
        self.assertEqual(parse_qs(call.kwargs['body'].decode('ascii')), {
            'client_id': [CLIENT], 'client_secret': [SECRET], 'refresh_token': [REFRESH],
            'grant_type': ['refresh_token'],
        })
        self.assertEqual(call.kwargs['headers'], {
            'Content-Type': 'application/x-www-form-urlencoded', 'Accept': 'application/json',
            'Content-Length': str(len(call.kwargs['body'])),
        })
        for secret in SECRETS:
            self.assertNotIn(secret, repr(call.args) + repr(factory.call_args.args))

    def test_verified_tls_timeout_debug_and_close(self):
        provider, connections, factory = self.provider(success())
        provider.get_token()
        context = factory.call_args.kwargs['context']
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertEqual(factory.call_args.kwargs['timeout'], 12)
        connections[0].set_debuglevel.assert_called_once_with(0)
        connections[0].close.assert_called_once()

    def test_success_and_unknown_fields(self):
        provider, _, _ = self.provider(success(ignored={'error_description': DESCRIPTION}))
        token = provider.get_token()
        self.assertIsInstance(token, OAuthToken)
        self.assertEqual(token.value, ACCESS)
        self.assertEqual(token.expires_at, 4600)
        token.validate(1000)
        self.assert_safe(token)

    def test_expires_in_and_response_clock_respected(self):
        provider, _, _ = self.provider(success(expires_in=120))
        self.clock.side_effect = [1000, 1002]
        self.assertEqual(provider.get_token().expires_at, 1122)

    def test_cached_same_object_without_second_http(self):
        provider, _, factory = self.provider(success())
        token = provider.get_token()
        self.clock.return_value = 4569
        self.assertIs(provider.get_token(), token)
        factory.assert_called_once()

    def test_near_expiry_refreshes_at_contract_margin(self):
        provider, _, factory = self.provider(success(), success(access_token='replacement'))
        old = provider.get_token()
        self.clock.return_value = 4570
        new = provider.get_token()
        self.assertIsNot(new, old)
        self.assertEqual(new.value, 'replacement')
        self.assertEqual(new.expires_at, 8170)
        self.assertEqual(factory.call_count, 2)

    def test_expired_token_refreshes(self):
        provider, _, factory = self.provider(success(), success())
        old = provider.get_token()
        self.clock.return_value = 4601
        self.assertIsNot(provider.get_token(), old)
        self.assertEqual(factory.call_count, 2)

    def test_concurrent_calls_share_one_refresh(self):
        provider, _, factory = self.provider(success())
        with ThreadPoolExecutor(max_workers=4) as pool:
            tokens = list(pool.map(lambda _: provider.get_token(), range(8)))
        self.assertTrue(all(token is tokens[0] for token in tokens))
        factory.assert_called_once()

    def test_failed_refresh_does_not_return_stale_token_or_retry(self):
        provider, _, factory = self.provider(success(), response(503), success())
        old = provider.get_token()
        self.clock.return_value = 4570
        self.assert_failure(provider.get_token(), AdapterTransientError)
        self.assertEqual(factory.call_count, 2)
        self.assertIsNot(provider.get_token(), old)
        self.assertEqual(factory.call_count, 3)

    def check_status(self, status, kind, error='invalid_grant'):
        provider, connections, factory = self.provider(response(status, payload={
            'error': error, 'error_description': ' '.join(SECRETS),
        }))
        self.assert_failure(provider.get_token(), kind)
        factory.assert_called_once()
        connections[0].request.assert_called_once()
        connections[0].close.assert_called_once()

    def test_invalid_grant(self):
        self.check_status(400, AdapterConfigurationError)

    def test_invalid_client(self):
        self.check_status(400, AdapterConfigurationError, 'invalid_client')

    def test_unauthorized_client(self):
        self.check_status(400, AdapterConfigurationError, 'unauthorized_client')

    def test_401_and_403_even_with_unreadable_body(self):
        for status in (401, 403):
            provider, _, _ = self.provider(response(status, raw=b'raw-private-body'))
            self.assert_failure(provider.get_token(), AdapterConfigurationError)

    def test_408(self):
        self.check_status(408, AdapterTransientError)

    def test_429(self):
        self.check_status(429, AdapterTransientError)

    def test_5xx(self):
        for status in (500, 502, 503, 504, 599):
            self.check_status(status, AdapterTransientError)

    def test_other_structured_4xx_permanent(self):
        self.check_status(400, AdapterPermanentError, 'invalid_request')

    def test_network_and_unknown_exceptions_sanitized_without_chaining(self):
        for stage in ('request', 'getresponse'):
            for kind in (OSError, RuntimeError):
                provider, connections, factory = self.provider(success())
                getattr(connections[0], stage).side_effect = kind(' '.join(SECRETS))
                self.assert_failure(provider.get_token(), AdapterTransientError)
                factory.assert_called_once()
                connections[0].close.assert_called_once()

    def test_connection_factory_failure_sanitized(self):
        transport = GoogleOAuthHTTPTransport(connection_factory=Mock(side_effect=OSError(' '.join(SECRETS))))
        self.assert_failure(transport.refresh(self.config), AdapterTransientError)

    def test_malformed_json_and_nonobject(self):
        for raw in (b'raw-private-body', b'[]', b'null', b'"private"', b'\xff'):
            provider, _, _ = self.provider(response(raw=raw))
            self.assert_failure(provider.get_token(), AdapterTransientError)

    def test_malformed_400_is_transient(self):
        for payload in ({}, {'error': ['invalid_grant']}, {'error_description': DESCRIPTION}):
            provider, _, _ = self.provider(response(400, payload=payload))
            self.assert_failure(provider.get_token(), AdapterTransientError)

    def test_missing_success_fields(self):
        for missing in ('access_token', 'expires_in', 'token_type'):
            payload = dict(access_token=ACCESS, expires_in=3600, token_type='Bearer')
            del payload[missing]
            provider, _, _ = self.provider(response(payload=payload))
            self.assert_failure(provider.get_token(), AdapterTransientError)

    def test_bearer_token_type_required(self):
        for value in ('Basic', '', None, 1, 'Bearer\r\n'):
            provider, _, _ = self.provider(success(token_type=value))
            self.assert_failure(provider.get_token(), AdapterTransientError)

    def test_invalid_lifetime(self):
        for value in (True, None, '3600', 3600.5, -1, 0, 30, 2147483648):
            provider, _, _ = self.provider(success(expires_in=value))
            self.assert_failure(provider.get_token(), AdapterTransientError)

    def test_access_token_contract(self):
        for value in ('', None, 1, 'secret\r\n', 'x' * 8193):
            provider, _, _ = self.provider(success(access_token=value))
            self.assert_failure(provider.get_token(), AdapterTransientError)

    def test_response_bound_and_content_headers(self):
        for item in (response(raw=b'x' * (MAX_RESPONSE_BYTES + 1)),
                     success(), response(headers={'Content-Type': 'text/html'}),
                     response(headers={'Content-Length': '999999999'}),
                     response(headers={'Content-Length': '-1'}),
                     response(headers={'Content-Length': '999'})):
            provider, _, _ = self.provider(item)
            result = provider.get_token()
            if isinstance(result, OAuthToken):
                item.read.assert_called_once_with(MAX_RESPONSE_BYTES + 1)
            else:
                self.assert_failure(result, AdapterTransientError)

    def test_redirects_never_followed_and_proxies_not_read(self):
        with patch.dict('os.environ', {'HTTPS_PROXY': 'http://unreachable.invalid:99'}), \
                patch('urllib.request.getproxies', side_effect=AssertionError('proxy lookup')):
            for status in (301, 302, 307, 308):
                provider, connections, factory = self.provider(response(status, headers={'Location': 'https://elsewhere.invalid'}))
                self.assert_failure(provider.get_token(), AdapterTransientError)
                factory.assert_called_once()
                connections[0].request.assert_called_once()

    def test_repr_and_close_exception_redacted(self):
        provider, connections, _ = self.provider(success())
        connections[0].close.side_effect = RuntimeError(' '.join(SECRETS))
        self.assertIsInstance(provider.get_token(), OAuthToken)
        for value in (provider, provider._transport, self.config, GoogleOAuthTokenResponse(ACCESS, 3600)):
            self.assert_safe(value)

    def test_injected_transport_exception_and_invalid_result(self):
        for result in (None, object(), GoogleOAuthTokenResponse(ACCESS, -1)):
            transport = Mock(refresh=Mock(return_value=result))
            provider = GoogleRefreshTokenProvider(config=self.config, transport=transport, clock=self.clock)
            self.assert_failure(provider.get_token(), AdapterTransientError)
            transport.refresh.assert_called_once()
        transport.refresh.side_effect = RuntimeError(' '.join(SECRETS))
        self.assert_failure(provider.get_token(), AdapterTransientError)

    def test_token_phase_normalized_never_uncertain(self):
        transport = Mock(refresh=Mock(return_value=YouTubeFailure(Phase.UPLOAD, 503, ambiguous=True)))
        provider = GoogleRefreshTokenProvider(config=self.config, transport=transport, clock=self.clock)
        self.assert_failure(provider.get_token(), AdapterTransientError)

    def test_client_preserves_refresh_taxonomy_before_session(self):
        for status, kind in ((400, AdapterConfigurationError), (503, AdapterTransientError)):
            provider, _, factory = self.provider(response(status, payload={'error': 'invalid_grant',
                                                                         'error_description': DESCRIPTION}))
            upload = Mock()
            client = YouTubeClient(transport=upload, token_provider=provider)
            with self.assertRaises(kind) as caught:
                client.start_upload(request())
            self.assert_safe(caught.exception)
            self.assertEqual(caught.exception.failure.phase, Phase.TOKEN)
            upload.start_session.assert_not_called()
            factory.assert_called_once()

    def test_malformed_private_body_never_reaches_exception_chain(self):
        provider, _, _ = self.provider(response(raw=' '.join(SECRETS).encode()))
        client = YouTubeClient(transport=Mock(), token_provider=provider)
        with self.assertRaises(AdapterTransientError) as caught:
            client.start_upload(request())
        self.assert_safe(caught.exception)

    def test_refresh_does_not_write_files_or_log(self):
        provider, _, _ = self.provider(success())
        with patch('builtins.open', side_effect=AssertionError('file IO')) as files, \
                patch('logging.Logger._log', side_effect=AssertionError('logging')) as logs, \
                patch('builtins.print', side_effect=AssertionError('printing')) as prints:
            token = provider.get_token()
        self.assertIsInstance(token, OAuthToken)
        files.assert_not_called()
        logs.assert_not_called()
        prints.assert_not_called()
