"""TT-001A: synthetic credentials, guarded sockets/dotenv, fake R2 only."""

import hashlib
import importlib
import traceback
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from io import BytesIO
from unittest.mock import Mock, patch

from botocore.awsrequest import AWSResponse
from botocore.exceptions import (
    ClientError, EndpointConnectionError, NoCredentialsError, PartialCredentialsError,
    ReadTimeoutError,
)
from django.test import SimpleTestCase

from content_engine.delivery.errors import (
    AdapterConfigurationError, AdapterPermanentError, AdapterTransientError,
)
from content_engine.delivery.staging import PinnedMedia, TransportMedia
from content_engine.delivery.tiktok.config import TikTokR2Config
from content_engine.delivery.tiktok.staging import TikTokPublicMediaStaging

NOW = datetime(2026, 9, 7, tzinfo=timezone.utc)
TTL = timedelta(minutes=10)
ACCESS = 'synthetic-tiktok-access'
SECRET = 'synthetic-tiktok-secret'
ENV = dict(zip(('TIKTOK_R2_ACCESS_KEY_ID', 'TIKTOK_R2_SECRET_ACCESS_KEY',
                'TIKTOK_R2_ENDPOINT', 'TIKTOK_R2_BUCKET_NAME', 'TIKTOK_MEDIA_BASE_URL'),
               (ACCESS, SECRET, 'https://r2.example.test', 'magicscore-tiktok-staging',
                'https://media.magicscore.pro')))


def config():
    return TikTokR2Config.from_environment(ENV)


def media(content=b'exact master mp4 bytes', media_type='video/mp4'):
    pin = PinnedMedia('a' * 64, 'artifacts/content/team-match-master.mp4',
                      hashlib.sha256(content).hexdigest(), media_type)
    return TransportMedia(pin, content, media_type)


def failure(status, code):
    return ClientError({'Error': {'Code': code, 'Message': SECRET},
                        'ResponseMetadata': {'HTTPStatusCode': status}}, ACCESS)


class TikTokStagingTests(SimpleTestCase):
    def setUp(self):
        for target in ('socket.create_connection', 'socket.getaddrinfo', 'socket.socket.connect',
                       'socket.socket.connect_ex', 'socket.socket.sendto', 'dotenv.load_dotenv'):
            self.enterContext(patch(target, side_effect=AssertionError('Forbidden IO')))
        self.client = Mock(spec=['put_object', 'delete_object'])
        self.clock = Mock(return_value=NOW)
        self.staging = TikTokPublicMediaStaging(config(), client=self.client, clock=self.clock)

    def assert_safe(self, exc):
        self.assertIsNone(exc.__context__)
        self.assertIsNone(exc.__cause__)
        output = ''.join(traceback.format_exception(exc)) + repr(vars(exc))
        for secret in (ACCESS, SECRET):
            self.assertNotIn(secret, output)

    def test_valid_config_and_origin_normalization(self):
        value = config()
        self.assertEqual(value.bucket_name, 'magicscore-tiktok-staging')
        self.assertEqual(replace(value, endpoint=value.endpoint + '/',
                                 media_base_url=value.media_base_url + '/'), value)

    def test_each_environment_variable_required_without_r2_fallback(self):
        for name in ENV:
            values = {key: val for key, val in ENV.items() if key != name}
            values.update({'R2_' + key.removeprefix('TIKTOK_R2_'): val
                           for key, val in ENV.items() if key.startswith('TIKTOK_R2_')})
            with self.subTest(name=name), self.assertRaises(AdapterConfigurationError) as caught:
                TikTokR2Config.from_environment(values)
            self.assert_safe(caught.exception)

    def test_import_and_environment_are_lazy(self):
        with patch.dict('os.environ', {}, clear=True), patch('boto3.client') as factory:
            importlib.import_module('content_engine.delivery.tiktok.staging')
            with self.assertRaises(AdapterConfigurationError):
                TikTokPublicMediaStaging()
            factory.assert_not_called()
        with patch.dict('os.environ', ENV, clear=True):
            self.assertEqual(TikTokR2Config.from_environment(), config())

    def test_invalid_fields_are_redacted(self):
        for field in ('access_key_id', 'secret_access_key', 'endpoint', 'bucket_name', 'media_base_url'):
            for value in ('', None, ' ', SECRET + '\n'):
                with self.subTest(field=field, value=value), self.assertRaises(AdapterConfigurationError) as caught:
                    replace(config(), **{field: value})
                self.assert_safe(caught.exception)
        for value in (config(), self.staging):
            self.assertNotIn(SECRET, repr(value))
            self.assertNotIn(ACCESS, repr(value))

    def test_malformed_origins(self):
        values = ('http://example.test', 'https://example.test/path', 'https://example.test/?' + SECRET,
                  'https://example.test/#' + SECRET, 'https://' + SECRET + '@example.test',
                  'https://example.test:444', 'https://localhost', 'https://a.localhost',
                  'https://127.0.0.1', 'https://10.0.0.1', 'https://169.254.169.254',
                  'https://[::1]', 'https://[fc00::1]', 'https://[::ffff:127.0.0.1]',
                  'https://127.1', 'https://2130706433', 'https://host.local',
                  'https://a..test', 'https://-a.test', 'https://a-.test', 'https://a_test.com',
                  'https://example.test?', 'https://example.test#', 'https://example.test\\x',
                  'https://example.test\n', 'https://[bad', 'https://example.test//')
        for field in ('endpoint', 'media_base_url'):
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(AdapterConfigurationError) as caught:
                    replace(config(), **{field: value})
                self.assert_safe(caught.exception)

    def test_invalid_buckets(self):
        for name in ('ab', 'a' * 64, 'UPPER', 'with.dot', 'with/slash', '-bucket', 'bucket-',
                     '127.0.0.1', 'arn:aws:s3:::bucket', 'xn--bucket', 'bucket-s3alias'):
            with self.subTest(name=name), self.assertRaises(AdapterConfigurationError):
                replace(config(), bucket_name=name)

    def test_only_nonempty_mp4_transport(self):
        for value in (None, 'master.mp4', b'mp4', media(b''), media(media_type='image/png'),
                      media(media_type='image/jpeg')):
            with self.assertRaises(AdapterPermanentError):
                self.staging.stage(value)
        self.client.put_object.assert_not_called()

    def test_exact_upload_and_immutable_public_result(self):
        source = media()
        staging = TikTokPublicMediaStaging(config(), client=self.client, clock=self.clock,
                                           identity_factory=lambda: 'c' * 64)
        result = staging.stage(source)
        key = 'tiktok/v1/' + 'c' * 64 + '.mp4'
        self.assertEqual(self.client.put_object.call_args.kwargs,
                         dict(Bucket=config().bucket_name, Key=key, Body=source.content,
                              ContentType='video/mp4', CacheControl='no-store'))
        self.assertIs(self.client.put_object.call_args.kwargs['Body'], source.content)
        self.assertEqual(result.object_key, key)
        self.assertEqual(result.url, 'https://media.magicscore.pro/' + key)
        self.assertEqual(result.source, source.source)
        self.assertEqual(result.transport_identity, source.identity)
        self.assertEqual(result.transport_sha256, source.sha256)
        self.assertEqual(result.media_type, 'video/mp4')
        self.assertEqual((result.staged_at, result.cleanup_after), (NOW, NOW + TTL))
        self.assertFalse(hasattr(result, 'expires_at'))
        for forbidden in (ACCESS, SECRET, 'team', 'match', 'master', '?', '@'):
            self.assertNotIn(forbidden, result.url)
        with self.assertRaises(FrozenInstanceError):
            result.url = 'https://elsewhere.test'

    def test_random_identity_and_collision_never_overwrites(self):
        first, second = self.staging.stage(media()), self.staging.stage(media())
        self.assertNotEqual(first.identity, second.identity)
        self.assertRegex(first.object_key, r'^tiktok/v1/[0-9a-f]{64}\.mp4$')
        self.staging._identity_factory = lambda: first.identity
        for revoked in (False, True):
            if revoked:
                self.staging.revoke(first.identity)
            with self.assertRaises(AdapterPermanentError):
                self.staging.stage(media())
        self.assertEqual(self.client.put_object.call_count, 2)

    def test_invalid_identity_factory_and_ttl(self):
        for value in ('../other', 'a' * 63, None, 'A' * 64):
            staging = TikTokPublicMediaStaging(config(), client=self.client, clock=self.clock,
                                               identity_factory=lambda: value)
            with self.assertRaises(AdapterConfigurationError):
                staging.stage(media())
        for ttl in (None, 1, timedelta(0), timedelta(seconds=-1), timedelta(microseconds=1),
                    timedelta(hours=2)):
            with self.assertRaises(AdapterPermanentError):
                self.staging.stage(media(), ttl=ttl)
        self.clock.return_value = NOW.replace(tzinfo=None)
        with self.assertRaises(AdapterConfigurationError):
            self.staging.stage(media())
        self.client.put_object.assert_not_called()

    def test_revoke_double_revoke_and_unknown_identity(self):
        result = self.staging.stage(media())
        for identity in ('b' * 64, 'tiktok/v1/unrelated.mp4', result.object_key, None):
            if identity == 'b' * 64:
                self.staging.revoke(identity)
            else:
                with self.assertRaises(AdapterPermanentError):
                    self.staging.revoke(identity)
        self.client.delete_object.assert_not_called()
        self.staging.revoke(result.identity)
        self.staging.revoke(result.identity)
        self.client.delete_object.assert_called_once_with(Bucket=config().bucket_name, Key=result.object_key)

    def test_missing_key_and_404_are_successful_cleanup(self):
        for status, code in ((404, 'NoSuchKey'), (400, 'NoSuchKey'), (404, 'NotFound'), (404, 'Unknown')):
            result = self.staging.stage(media())
            self.client.delete_object.side_effect = failure(status, code)
            self.staging.revoke(result.identity)
            self.staging.revoke(result.identity)
        self.assertEqual(self.client.delete_object.call_count, 4)

    def test_cleanup_deadline_and_restart_limitation(self):
        result = self.staging.stage(media())
        self.assertEqual(self.staging.cleanup(now=NOW), 0)
        restarted = TikTokPublicMediaStaging(config(), client=self.client, clock=self.clock)
        restarted.revoke(result.identity)
        self.assertEqual(restarted.cleanup(now=NOW + TTL), 0)
        self.client.delete_object.assert_not_called()
        self.clock.return_value = NOW + TTL
        self.assertEqual(self.staging.cleanup(), 1)
        self.assertEqual(self.staging.cleanup(), 0)

    def test_error_taxonomy_and_secret_free_diagnostics(self):
        cases = [(failure(s, 'Unknown'), AdapterTransientError) for s in (408, 429, 500, 502, 503)]
        cases += [(failure(400, 'SlowDown'), AdapterTransientError),
                  (TimeoutError(SECRET), AdapterTransientError),
                  (EndpointConnectionError(endpoint_url=SECRET), AdapterTransientError),
                  (ReadTimeoutError(endpoint_url=SECRET), AdapterTransientError)]
        cases += [(failure(s, c), AdapterConfigurationError) for s, c in (
            (403, 'AccessDenied'), (401, 'Unknown'), (404, 'NoSuchBucket'), (400, 'InvalidAccessKeyId'),
            (400, 'SignatureDoesNotMatch'), (400, 'InvalidBucketName'), (400, 'ExpiredToken'))]
        cases += [(failure(400, 'EntityTooLarge'), AdapterPermanentError),
                  (NoCredentialsError(), AdapterConfigurationError),
                  (PartialCredentialsError(provider=SECRET, cred_var=ACCESS), AdapterConfigurationError),
                  (RuntimeError(SECRET), AdapterPermanentError)]
        for method in ('put_object', 'delete_object'):
            for error, kind in cases:
                with self.subTest(method=method, kind=kind):
                    result = self.staging.stage(media())
                    operation = getattr(self.client, method)
                    operation.side_effect = error
                    with self.assertRaises(kind) as caught:
                        if method == 'put_object':
                            self.staging.stage(media())
                        else:
                            self.staging.revoke(result.identity)
                    operation.side_effect = None
                    self.assert_safe(caught.exception)

    def test_failed_put_and_delete_remain_tracked_for_cleanup(self):
        self.client.put_object.side_effect = TimeoutError(SECRET)
        with self.assertRaises(AdapterTransientError):
            self.staging.stage(media())
        key = self.client.put_object.call_args.kwargs['Key']
        self.client.delete_object.side_effect = TimeoutError(SECRET)
        with self.assertRaises(AdapterTransientError):
            self.staging.cleanup(now=NOW + TTL)
        self.client.delete_object.side_effect = None
        self.assertEqual(self.staging.cleanup(now=NOW + TTL), 1)
        self.client.delete_object.assert_called_with(Bucket=config().bucket_name, Key=key)

    def test_failure_wrapper_does_not_retain_provider_response_locals(self):
        self.client.put_object.side_effect = failure(503, 'ServiceUnavailable')
        try:
            self.staging.stage(media())
        except AdapterTransientError as exc:
            self.assert_safe(exc)
            frames = list(traceback.walk_tb(exc.__traceback__))
            wrapper = next(frame for frame, _ in frames if frame.f_code.co_name == '_call')
            for name in ('exc', 'response', 'error', 'metadata'):
                self.assertNotIn(name, wrapper.f_locals)
        else:
            self.fail('Expected a sanitized staging error')

    def test_sdk_construction_is_offline_and_explicit(self):
        with patch('boto3.client', return_value=Mock()) as factory:
            TikTokPublicMediaStaging(config())
        kwargs = factory.call_args.kwargs
        self.assertEqual(kwargs['aws_access_key_id'], ACCESS)
        self.assertEqual(kwargs['aws_secret_access_key'], SECRET)
        self.assertEqual(kwargs['endpoint_url'], config().endpoint)
        policy = kwargs['config']
        self.assertEqual(policy.retries, {'mode': 'standard', 'total_max_attempts': 1})
        self.assertEqual(policy.proxies, {})
        self.assertEqual((policy.connect_timeout, policy.read_timeout), (5, 30))
        staging = TikTokPublicMediaStaging(config())
        staging._client.close()

    def test_sdk_failures_are_redacted(self):
        for error in (ImportError(SECRET), RuntimeError(SECRET)):
            with patch('boto3.client', side_effect=error):
                with self.assertRaises((AdapterConfigurationError, AdapterPermanentError)) as caught:
                    TikTokPublicMediaStaging(config())
            self.assert_safe(caught.exception)

    def test_real_sdk_never_redirects_or_retries(self):
        class Raw(BytesIO):
            def stream(self, amt=None, decode_content=False):
                yield self.read()

        staging = TikTokPublicMediaStaging(config(), clock=self.clock)
        self.addCleanup(staging._client.close)
        for status, code in ((301, 'PermanentRedirect'), (307, 'TemporaryRedirect'),
                             (400, 'AuthorizationHeaderMalformed'), (429, 'SlowDown'),
                             (503, 'ServiceUnavailable')):
            body = f'<Error><Code>{code}</Code><Message>{SECRET}</Message><Region>elsewhere</Region></Error>'.encode()
            response = AWSResponse(config().endpoint, status,
                                   {'location': 'https://elsewhere.test', 'x-amz-bucket-region': 'elsewhere'},
                                   Raw(body))
            with self.subTest(status=status), patch.object(staging._client._endpoint.http_session, 'send',
                                                          return_value=response) as send:
                with self.assertRaises((AdapterConfigurationError, AdapterPermanentError, AdapterTransientError)) as caught:
                    staging.stage(media())
                self.assert_safe(caught.exception)
                self.assertEqual(send.call_count, 1)
        with patch.object(staging._client._endpoint.http_session, 'send',
                          side_effect=EndpointConnectionError(endpoint_url=SECRET)) as send:
            with self.assertRaises(AdapterTransientError):
                staging.stage(media())
            self.assertEqual(send.call_count, 1)
