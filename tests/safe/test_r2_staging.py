"""LIVE-001C1: synthetic credentials, fake S3, no dotenv or network."""

import hashlib
import importlib
import traceback
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError, EndpointConnectionError, ReadTimeoutError
from django.test import SimpleTestCase

from content_engine.delivery.errors import (
    AdapterConfigurationError, AdapterPermanentError, AdapterTransientError,
)
from content_engine.delivery.r2_staging import R2Config, R2MediaStaging
from content_engine.delivery.staging import JpegConversionSpec, PinnedMedia, TransportMedia

NOW = datetime(2026, 9, 6, tzinfo=timezone.utc)
TTL = timedelta(minutes=10)
SECRET = 'synthetic-r2-secret'
ACCESS = 'synthetic-r2-access'
URL = 'https://r2.example.test/object?X-Amz-Signature=synthetic-signature'


def config():
    return R2Config(ACCESS, SECRET, 'https://r2.example.test', 'magicscore-media-staging')


def media(content=b'exact transport bytes'):
    source = PinnedMedia('a' * 64, 'artifacts/content/master.png',
                         hashlib.sha256(content).hexdigest(), 'image/png')
    return TransportMedia(source, content, 'image/png')


def failure(status, code):
    return ClientError({'Error': {'Code': code, 'Message': SECRET + URL},
                        'ResponseMetadata': {'HTTPStatusCode': status}}, 'synthetic')


class R2MediaStagingTests(SimpleTestCase):
    def setUp(self):
        super().setUp()
        for target in ('socket.create_connection', 'socket.getaddrinfo',
                       'socket.socket.connect', 'socket.socket.connect_ex', 'dotenv.load_dotenv'):
            self.enterContext(patch(target, side_effect=AssertionError('Forbidden IO')))
        self.client = Mock(spec=['put_object', 'generate_presigned_url', 'delete_object'])
        self.client.generate_presigned_url.return_value = URL
        self.clock = Mock(return_value=NOW)
        self.staging = R2MediaStaging(config(), client=self.client, clock=self.clock)

    def stage(self, **kwargs):
        return self.staging.stage(media(), now=NOW, ttl=TTL, **kwargs)

    def test_lazy_environment_and_import_without_credentials(self):
        with patch.dict('os.environ', {}, clear=True), patch('boto3.client') as factory:
            importlib.import_module('content_engine.delivery.r2_staging')
            empty = R2Config.from_environment()
            self.assertEqual(empty.access_key_id, '')
            with self.assertRaises(AdapterConfigurationError):
                R2MediaStaging()
            factory.assert_not_called()
        values = dict(zip(('R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'R2_ENDPOINT',
                           'R2_BUCKET_NAME'), (ACCESS, SECRET, config().endpoint, config().bucket_name)))
        self.assertEqual(R2Config.from_environment(values), config())

    def test_configuration_validation_and_redaction(self):
        for field in ('access_key_id', 'secret_access_key', 'endpoint', 'bucket_name'):
            for value in ('', None, ' '):
                with self.subTest(field=field, value=value), self.assertRaises(AdapterConfigurationError):
                    R2MediaStaging(replace(config(), **{field: value}), client=self.client)
        for endpoint in ('http://r2.example.test', 'https://r2.example.test/?secret=' + SECRET,
                         'https://r2.example.test/path', 'https://localhost',
                         'https://' + SECRET + '@r2.example.test'):
            with self.assertRaises(AdapterConfigurationError) as caught:
                R2MediaStaging(replace(config(), endpoint=endpoint), client=self.client)
            self.assertNotIn(SECRET, repr(caught.exception))
        for value in (config(), self.staging):
            for secret in (SECRET, ACCESS, URL):
                self.assertNotIn(secret, repr(value))

    def test_live_factory_explicit_configuration_and_no_network(self):
        with patch('boto3.client', return_value=self.client) as factory:
            R2MediaStaging(config())
        args, kwargs = factory.call_args
        self.assertEqual(args, ('s3',))
        self.assertEqual(kwargs['endpoint_url'], config().endpoint)
        self.assertEqual(kwargs['region_name'], 'auto')
        self.assertEqual(kwargs['aws_access_key_id'], ACCESS)
        self.assertEqual(kwargs['aws_secret_access_key'], SECRET)
        policy = kwargs['config']
        self.assertEqual(policy.signature_version, 's3v4')
        self.assertEqual((policy.connect_timeout, policy.read_timeout), (5, 30))
        self.assertEqual(policy.retries, {'mode': 'standard', 'total_max_attempts': 1})
        # Construct the actual SDK client under socket/DNS guards; it must stay lazy.
        live = R2MediaStaging(config())
        self.assertEqual(live._client.meta.config.retries['total_max_attempts'], 1)
        live._client.close()

    def test_exact_upload_identity_private_bucket_and_presigning(self):
        first = self.stage()
        second = self.stage()
        self.assertEqual(first, second)
        put = self.client.put_object.call_args.kwargs
        key = put['Key']
        self.assertEqual(key, f'staging/v1/{media().identity}/{first.identity}')
        self.assertNotIn('master.png', key)
        self.assertEqual(put, {'Bucket': 'magicscore-media-staging', 'Key': key,
                              'Body': media().content, 'ContentType': 'image/png', 'CacheControl': 'no-store'})
        self.client.generate_presigned_url.assert_called_with(
            ClientMethod='get_object', Params={'Bucket': config().bucket_name, 'Key': key},
            ExpiresIn=600, HttpMethod='GET')
        self.assertEqual(first.transport_sha256, media().sha256)
        self.assertEqual(first.expires_at, NOW + TTL)
        self.assertNotIn(URL, repr(first))
        other = self.staging.stage(media(b'different'), now=NOW, ttl=TTL)
        self.assertNotEqual(first.identity, other.identity)
        self.assertNotEqual(key, self.client.put_object.call_args.kwargs['Key'])
        equivalent = self.staging.stage(media(), now=NOW.astimezone(timezone(timedelta(hours=3))), ttl=TTL)
        self.assertEqual(first.identity, equivalent.identity)

    def test_same_master_different_transport_bytes_and_exact_jpeg_type(self):
        first_media = TransportMedia(media().source, b'jpeg-one', 'image/jpeg',
                                     JpegConversionSpec(), 'synthetic-encoder')
        second_media = replace(first_media, content=b'jpeg-two')
        first = self.staging.stage(first_media, now=NOW, ttl=TTL)
        first_key = self.client.put_object.call_args.kwargs['Key']
        second = self.staging.stage(second_media, now=NOW, ttl=TTL)
        self.assertEqual(first.source, second.source)
        self.assertNotEqual(first.transport_sha256, second.transport_sha256)
        self.assertNotEqual(first_key, self.client.put_object.call_args.kwargs['Key'])
        self.assertEqual(self.client.put_object.call_args.kwargs['Body'], b'jpeg-two')
        self.assertEqual(self.client.put_object.call_args.kwargs['ContentType'], 'image/jpeg')

    def test_lease_expiring_during_upload_is_not_signed(self):
        self.clock.side_effect = [NOW, NOW + TTL]
        with self.assertRaises(AdapterPermanentError):
            self.stage()
        self.client.generate_presigned_url.assert_not_called()
        self.assertEqual(self.staging.cleanup(now=NOW + TTL), 1)

    def test_elapsed_upload_time_reduces_url_ttl(self):
        self.clock.side_effect = [NOW, NOW + timedelta(seconds=7)]
        staged = self.stage()
        self.assertEqual(self.client.generate_presigned_url.call_args.kwargs['ExpiresIn'], 593)
        self.assertEqual(staged.expires_at, NOW + TTL)

    def test_invalid_contract_and_expired_or_future_lease(self):
        for ttl in (None, 0, timedelta(0), timedelta(seconds=-1), timedelta(microseconds=1),
                    timedelta(hours=1, seconds=1)):
            with self.assertRaises(AdapterPermanentError):
                self.staging.stage(media(), now=NOW, ttl=ttl)
        for now in (None, NOW.replace(tzinfo=None), NOW + TTL, NOW - TTL):
            with self.assertRaises(AdapterPermanentError):
                self.staging.stage(media(), now=now, ttl=TTL)
        with self.assertRaises(AdapterPermanentError):
            self.staging.stage('filename.png', now=NOW, ttl=TTL)
        self.client.put_object.assert_not_called()

    def test_invalid_signed_url_is_redacted_and_object_remains_known_for_cleanup(self):
        for url in ('http://r2.example.test/?secret=' + SECRET, None, 'https://localhost/a'):
            self.client.generate_presigned_url.return_value = url
            with self.assertRaises(AdapterConfigurationError) as caught:
                self.stage()
            self.assertNotIn(SECRET, repr(caught.exception))
        self.assertEqual(self.staging.cleanup(now=NOW + TTL), 1)

    def test_revoke_is_idempotent_and_isolates_later_lease(self):
        first = self.stage()
        first_key = self.client.put_object.call_args.kwargs['Key']
        self.clock.return_value = NOW + timedelta(seconds=1)
        later = self.staging.stage(media(), now=self.clock(), ttl=TTL)
        later_key = self.client.put_object.call_args.kwargs['Key']
        self.assertNotEqual(first_key, later_key)
        self.assertEqual(first.transport_identity, later.transport_identity)
        self.staging.revoke(first.identity)
        self.staging.revoke(first.identity)
        self.client.delete_object.assert_called_once_with(Bucket=config().bucket_name, Key=first_key)
        with self.assertRaises(AdapterPermanentError):
            self.stage()
        self.assertEqual(self.staging.cleanup(now=NOW + TTL), 0)
        self.assertEqual(self.staging.cleanup(now=later.expires_at), 1)
        self.assertEqual(self.client.delete_object.call_args.kwargs['Key'], later_key)

    def test_missing_object_revoke(self):
        staged = self.stage()
        self.client.delete_object.side_effect = failure(404, 'NoSuchKey')
        self.staging.revoke(staged.identity)
        self.staging.revoke(staged.identity)
        self.assertEqual(self.client.delete_object.call_count, 1)

    def test_cleanup_only_known_expired_leases_and_restart_limitation(self):
        staged = self.stage()
        self.assertEqual(self.staging.cleanup(now=NOW), 0)
        self.staging.revoke('b' * 64)
        for invalid in ('../../master', 'artifacts/content/master.png', None):
            with self.assertRaises(AdapterPermanentError):
                self.staging.revoke(invalid)
        restarted = R2MediaStaging(config(), client=self.client, clock=self.clock)
        restarted.revoke(staged.identity)
        self.assertEqual(restarted.cleanup(now=NOW + TTL), 0)
        self.client.delete_object.assert_not_called()
        self.assertEqual(self.staging.cleanup(now=NOW + TTL), 1)
        self.assertEqual(self.staging.cleanup(now=NOW + TTL), 0)

    def test_error_mapping_and_no_sensitive_exception_context(self):
        errors = [(failure(s, 'Unknown'), AdapterTransientError) for s in (429, 500, 502, 503)]
        errors += [(failure(400, 'SlowDown'), AdapterTransientError),
                   (EndpointConnectionError(endpoint_url=URL), AdapterTransientError),
                   (ReadTimeoutError(endpoint_url=URL), AdapterTransientError),
                   (TimeoutError(SECRET), AdapterTransientError),
                   (failure(403, 'AccessDenied'), AdapterConfigurationError),
                   (failure(404, 'NoSuchBucket'), AdapterConfigurationError),
                   (failure(400, 'InvalidAccessKeyId'), AdapterConfigurationError),
                   (failure(400, 'EntityTooLarge'), AdapterPermanentError),
                   (RuntimeError(SECRET + URL), AdapterPermanentError)]
        for method in ('put_object', 'generate_presigned_url', 'delete_object'):
            for error, expected in errors:
                with self.subTest(method=method, expected=expected):
                    staged = self.stage()
                    operation = getattr(self.client, method)
                    operation.side_effect = error
                    with self.assertRaises(expected) as caught:
                        self.staging.revoke(staged.identity) if method == 'delete_object' else self.stage()
                    operation.side_effect = None
                    exc = caught.exception
                    output = ''.join(traceback.format_exception(exc)) + repr(vars(exc))
                    self.assertIsNone(exc.__context__)
                    self.assertIsNone(exc.__cause__)
                    for secret in (SECRET, ACCESS, URL):
                        self.assertNotIn(secret, output)
        # Failed delete retains the lease so cleanup can retry safely.
        self.assertEqual(self.staging.cleanup(now=NOW + TTL), 1)

    def test_failed_upload_and_signing_are_known_to_cleanup(self):
        for method in ('put_object', 'generate_presigned_url'):
            staging = R2MediaStaging(config(), client=self.client, clock=self.clock)
            getattr(self.client, method).side_effect = TimeoutError(SECRET)
            with self.assertRaises(AdapterTransientError):
                staging.stage(media(), now=NOW, ttl=TTL)
            getattr(self.client, method).side_effect = None
            self.assertEqual(staging.cleanup(now=NOW + TTL), 1)

    def test_client_creation_error_redaction(self):
        for error in (RuntimeError(SECRET + URL), ImportError(SECRET)):
            with patch('boto3.client', side_effect=error):
                with self.assertRaises((AdapterConfigurationError, AdapterPermanentError)) as caught:
                    R2MediaStaging(config())
            self.assertIsNone(caught.exception.__context__)
            self.assertNotIn(SECRET, ''.join(traceback.format_exception(caught.exception)))
