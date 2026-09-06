"""LIVE-001C2 composition only: synthetic config, blocked network and artifact IO."""

import importlib
import traceback
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from content_engine.delivery import runtime
from content_engine.delivery.errors import AdapterConfigurationError
from content_engine.delivery.instagram.adapter import InstagramPlatformAdapter, LocalArtifactReader
from content_engine.delivery.instagram.http import InstagramHTTPTransport
from content_engine.delivery.r2_staging import R2MediaStaging
from content_engine.models import PublicationJob
from content_engine.delivery.adapters import RecordingPlatformAdapter


def environment():
    return {
        'INSTAGRAM_DELIVERY_ENABLED': 'true',
        'INSTAGRAM_ACCESS_TOKEN': 'synthetic-instagram-token',
        'INSTAGRAM_USER_ID': '12345',
        'INSTAGRAM_API_VERSION': 'v99.0',
        'INSTAGRAM_APP_SECRET': 'synthetic-app-secret',
        'R2_ACCESS_KEY_ID': 'synthetic-r2-access',
        'R2_SECRET_ACCESS_KEY': 'synthetic-r2-secret',
        'R2_ENDPOINT': 'https://r2.example.test',
        'R2_BUCKET_NAME': 'synthetic-media',
    }


class DeliveryRuntimeTests(SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.guards = [self.enterContext(patch(target, side_effect=AssertionError('Forbidden IO')))
                       for target in ('socket.create_connection', 'socket.getaddrinfo',
                                      'socket.socket.connect', 'socket.socket.connect_ex',
                                      'http.client.HTTPSConnection', 'pathlib.Path.read_bytes',
                                      'dotenv.load_dotenv')]
        self.addCleanup(self.assert_no_io)

    def assert_no_io(self):
        for guard in self.guards:
            guard.assert_not_called()

    def test_default_off_and_false_variants_even_with_credentials(self):
        with patch('boto3.client') as factory, patch.object(runtime, 'create_live_instagram_client') as client:
            self.assertEqual(runtime.build_publication_delivery_registry({}).registered_destinations, ())
            for flag in (None, '', 'false', 'FALSE', '0', 'no', 'off', ' Off '):
                values = environment()
                values.pop('INSTAGRAM_DELIVERY_ENABLED')
                if flag is not None:
                    values['INSTAGRAM_DELIVERY_ENABLED'] = flag
                self.assertEqual(runtime.build_publication_delivery_registry(values).registered_destinations, ())
            factory.assert_not_called()
            client.assert_not_called()

    def test_missing_required_config_fails_before_dependency_construction(self):
        for key in environment():
            if key in ('INSTAGRAM_DELIVERY_ENABLED', 'INSTAGRAM_APP_SECRET'):
                continue
            with self.subTest(key=key), patch('boto3.client') as factory:
                values = environment()
                del values[key]
                with self.assertRaises(AdapterConfigurationError):
                    runtime.build_publication_delivery_registry(values)
                factory.assert_not_called()

    @override_settings(BASE_DIR=Path('/tmp/governed-content-project'))
    def test_real_dependencies_registered_without_network_or_artifact_reads(self):
        for flag in ('true', '1', 'yes', 'on', ' TRUE '):
            values = environment()
            values['INSTAGRAM_DELIVERY_ENABLED'] = flag
            with patch.dict('os.environ', values, clear=True):
                registry = runtime.build_publication_delivery_registry()
            adapter = registry.get(PublicationJob.Destination.INSTAGRAM)
            self.addCleanup(adapter._staging._client.close)
            self.assertEqual(registry.registered_destinations, ('instagram',))
            self.assertIsInstance(adapter, InstagramPlatformAdapter)
            self.assertEqual(adapter.capabilities().destination, 'instagram')
            self.assertIsInstance(adapter._staging, R2MediaStaging)
            self.assertIsInstance(adapter._reader, LocalArtifactReader)
            self.assertEqual(adapter._reader._root, Path('/tmp/governed-content-project'))
            self.assertIs(adapter._resolver, runtime.resolve_pinned_media)
            self.assertIsInstance(adapter._client._transport, InstagramHTTPTransport)
            self.assertEqual(adapter._client._transport.timeout_seconds, 30)
            self.assertEqual(adapter._ttl.total_seconds(), 1800)
            self.assertEqual(adapter._delivery_timeout, 600)
            self.assertIsNotNone(adapter._clock().utcoffset())
            for obj in (registry, adapter, adapter._staging, adapter._client,
                        adapter._client._config, adapter._reader):
                for key in ('INSTAGRAM_ACCESS_TOKEN', 'INSTAGRAM_APP_SECRET',
                            'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY'):
                    self.assertNotIn(values[key], repr(obj))

    def test_invalid_operational_config_is_sanitized_and_rejected_before_sdk(self):
        invalid = {
            'INSTAGRAM_DELIVERY_ENABLED': 'synthetic-secret-invalid',
            'INSTAGRAM_HTTP_TIMEOUT_SECONDS': 'synthetic-secret-invalid',
            'INSTAGRAM_DELIVERY_TIMEOUT_SECONDS': 'nan',
            'INSTAGRAM_STAGING_TTL_SECONDS': '3601',
            'INSTAGRAM_POLLING_MAX_ATTEMPTS': '101',
            'INSTAGRAM_POLLING_INTERVAL_SECONDS': '0',
            'INSTAGRAM_POLLING_TIMEOUT_SECONDS': 'inf',
            'INSTAGRAM_USER_ID': 'synthetic-secret-invalid',
            'R2_ENDPOINT': 'synthetic-secret-invalid',
        }
        with patch('boto3.client') as factory:
            for key, value in invalid.items():
                with self.subTest(key=key), self.assertRaises(AdapterConfigurationError) as caught:
                    runtime.build_publication_delivery_registry({**environment(), key: value})
                self.assertNotIn('synthetic-secret-invalid', ''.join(traceback.format_exception(caught.exception)))
                self.assertIsNone(caught.exception.__context__)
            factory.assert_not_called()

    def test_import_without_environment_has_no_live_construction(self):
        with patch.dict('os.environ', {}, clear=True), patch('boto3.client') as factory:
            importlib.reload(runtime)
            self.assertEqual(runtime.build_publication_delivery_registry().registered_destinations, ())
            factory.assert_not_called()

    @override_settings(BASE_DIR=Path('relative-root'))
    def test_relative_artifact_root_rejected_before_sdk(self):
        with patch('boto3.client') as factory, self.assertRaises(AdapterConfigurationError):
            runtime.build_publication_delivery_registry(environment())
        factory.assert_not_called()

    def test_recording_registry_remains_explicit_and_independent(self):
        registry = runtime.build_publication_delivery_registry({})
        adapter = RecordingPlatformAdapter(
            destination=PublicationJob.Destination.INSTAGRAM,
            supported_placements={PublicationJob.Placement.FEED},
            supported_media_kinds={PublicationJob.MediaKind.SINGLE_IMAGE},
        )
        registry.register(adapter)
        self.assertIs(registry.get('instagram'), adapter)
        self.assertEqual(runtime.build_publication_delivery_registry({}).registered_destinations, ())

    def test_operational_overrides_and_optional_app_secret(self):
        values = {**environment(),
                  'INSTAGRAM_HTTP_TIMEOUT_SECONDS': '10',
                  'INSTAGRAM_DELIVERY_TIMEOUT_SECONDS': '300',
                  'INSTAGRAM_STAGING_TTL_SECONDS': '900',
                  'INSTAGRAM_POLLING_MAX_ATTEMPTS': '12',
                  'INSTAGRAM_POLLING_INTERVAL_SECONDS': '2.5',
                  'INSTAGRAM_POLLING_TIMEOUT_SECONDS': '45'}
        del values['INSTAGRAM_APP_SECRET']
        with patch('boto3.client'):
            adapter = runtime.build_publication_delivery_registry(values).get('instagram')
        self.assertIsNone(adapter._client._config.app_secret)
        self.assertEqual(adapter._client._transport.timeout_seconds, 10)
        self.assertEqual(adapter._delivery_timeout, 300)
        self.assertEqual(adapter._ttl.total_seconds(), 900)
        self.assertEqual(adapter._polling.max_attempts, 12)
        self.assertEqual(adapter._polling.interval_seconds, 2.5)
        self.assertEqual(adapter._polling.timeout_seconds, 45)


def facebook_environment():
    values = environment()
    values.pop('INSTAGRAM_DELIVERY_ENABLED')
    return {**values, 'FACEBOOK_DELIVERY_ENABLED': 'true',
            'FACEBOOK_PAGE_ACCESS_TOKEN': 'synthetic-facebook-token',
            'FACEBOOK_PAGE_ID': '12345', 'FACEBOOK_API_VERSION': 'v99.0'}


class FacebookRuntimeTests(SimpleTestCase):
    """Independent Facebook compositions under the same offline guards."""

    def setUp(self):
        self.guards = [self.enterContext(patch(target, side_effect=AssertionError("Forbidden IO")))
                       for target in ("socket.create_connection", "socket.getaddrinfo",
                                      "socket.socket.connect", "socket.socket.connect_ex",
                                      "socket.socket.sendto", "pathlib.Path.read_bytes", "dotenv.load_dotenv")]
        self.addCleanup(self.assert_no_io)

    assert_no_io = DeliveryRuntimeTests.assert_no_io

    def test_four_flag_combinations(self):
        for instagram in (False, True):
            for facebook in (False, True):
                values = {**facebook_environment(),
                          'INSTAGRAM_DELIVERY_ENABLED': str(instagram),
                          'FACEBOOK_DELIVERY_ENABLED': str(facebook)}
                with self.subTest(instagram=instagram, facebook=facebook), patch('boto3.client'):
                    registry = runtime.build_publication_delivery_registry(values)
                expected = tuple(sorted(name for name, enabled in (
                    ('instagram', instagram), ('facebook', facebook)) if enabled))
                self.assertEqual(registry.registered_destinations, expected)
                if instagram and facebook:
                    self.assertIsNot(registry.get('instagram'), registry.get('facebook'))
                    self.assertIsNot(registry.get('instagram')._staging, registry.get('facebook')._staging)

    def test_facebook_disabled_variants_ignore_incomplete_config(self):
        for flag in (None, '', 'false', 'FALSE', '0', 'no', 'off', ' Off '):
            values = {} if flag is None else {'FACEBOOK_DELIVERY_ENABLED': flag}
            with patch('boto3.client') as factory:
                self.assertEqual(runtime.build_publication_delivery_registry(values).registered_destinations, ())
                factory.assert_not_called()

    @override_settings(BASE_DIR=Path('/tmp/governed-content-project'))
    def test_facebook_real_composition_capabilities_defaults_and_redaction(self):
        from content_engine.delivery.facebook.adapter import FacebookPlatformAdapter
        from content_engine.delivery.facebook.http import FacebookHTTPTransport
        from content_engine.delivery.artifacts import LocalArtifactReader
        for flag in ('true', '1', 'yes', 'on', ' TRUE '):
            values = {**facebook_environment(), 'FACEBOOK_DELIVERY_ENABLED': flag}
            with patch.dict('os.environ', values, clear=True):
                registry = runtime.build_publication_delivery_registry()
            adapter = registry.get('facebook')
            self.addCleanup(adapter._staging._client.close)
            self.assertEqual(registry.registered_destinations, ('facebook',))
            self.assertIsInstance(adapter, FacebookPlatformAdapter)
            self.assertEqual(adapter.capabilities().destination, 'facebook')
            self.assertEqual(adapter.capabilities().supported_placements, {'feed'})
            self.assertEqual(adapter.capabilities().supported_media_kinds, {'single_image'})
            self.assertIsInstance(adapter._client._transport, FacebookHTTPTransport)
            self.assertIsInstance(adapter._staging, R2MediaStaging)
            self.assertIsInstance(adapter._reader, LocalArtifactReader)
            self.assertEqual(adapter._reader._root, Path('/tmp/governed-content-project'))
            self.assertIs(adapter._resolver, runtime.resolve_pinned_media)
            self.assertEqual(adapter._client._transport.timeout_seconds, 30)
            self.assertEqual(adapter._delivery_timeout, 600)
            self.assertEqual(adapter._ttl.total_seconds(), 1800)
            self.assertIsNotNone(adapter._clock().utcoffset())
            for obj in (registry, adapter, adapter._client, adapter._client._config,
                        adapter._client._transport, adapter._staging, adapter._reader):
                for key in ('FACEBOOK_PAGE_ACCESS_TOKEN', 'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY'):
                    self.assertNotIn(values[key], repr(obj))

    def test_facebook_missing_config_fails_before_construction(self):
        keys = ('FACEBOOK_PAGE_ACCESS_TOKEN', 'FACEBOOK_PAGE_ID', 'FACEBOOK_API_VERSION',
                'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY', 'R2_ENDPOINT', 'R2_BUCKET_NAME')
        for key in keys:
            values = facebook_environment()
            del values[key]
            with self.subTest(key=key), patch('boto3.client') as factory, \
                    patch.object(runtime, 'create_live_facebook_client') as client:
                with self.assertRaises(AdapterConfigurationError):
                    runtime.build_publication_delivery_registry(values)
                factory.assert_not_called()
                client.assert_not_called()

    def test_facebook_invalid_configuration_is_sanitized(self):
        from content_engine.delivery.worker import DELIVERY_LEASE_DURATION
        invalid = {
            'FACEBOOK_DELIVERY_ENABLED': ('synthetic-secret-invalid',),
            'FACEBOOK_PAGE_ACCESS_TOKEN': ('synthetic-secret-invalid\n',),
            'FACEBOOK_PAGE_ID': ('synthetic-secret-invalid', '1' * 65),
            'FACEBOOK_API_VERSION': ('synthetic-secret-invalid', 'v9.0'),
            'FACEBOOK_HTTP_TIMEOUT_SECONDS': ('0', '-1', 'nan', 'inf', '601', 'synthetic-secret-invalid'),
            'FACEBOOK_DELIVERY_TIMEOUT_SECONDS': ('0', '-1', 'nan', 'inf', '29',
                                                  str(DELIVERY_LEASE_DURATION.total_seconds())),
            'FACEBOOK_STAGING_TTL_SECONDS': ('0', '-1', '600', '3601', '1.5', 'nan', 'inf'),
        }
        for key, entries in invalid.items():
            for value in entries:
                with self.subTest(key=key, value=value), patch('boto3.client') as factory:
                    with self.assertRaises(AdapterConfigurationError) as caught:
                        runtime.build_publication_delivery_registry({**facebook_environment(), key: value})
                    rendered = ''.join(traceback.format_exception(caught.exception))
                    self.assertNotIn('synthetic-secret-invalid', rendered)
                    self.assertNotIn('synthetic-facebook-token', rendered)
                    self.assertIsNone(caught.exception.__context__)
                    factory.assert_not_called()

    def test_facebook_operational_overrides_and_r2_limit(self):
        values = {**facebook_environment(), 'FACEBOOK_HTTP_TIMEOUT_SECONDS': '10',
                  'FACEBOOK_DELIVERY_TIMEOUT_SECONDS': '300', 'FACEBOOK_STAGING_TTL_SECONDS': '3600'}
        with patch('boto3.client'):
            adapter = runtime.build_publication_delivery_registry(values).get('facebook')
        self.assertEqual(adapter._client._transport.timeout_seconds, 10)
        self.assertEqual(adapter._delivery_timeout, 300)
        self.assertEqual(adapter._ttl, R2MediaStaging.MAX_TTL)
