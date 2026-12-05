"""Structural review: subscription ownership, snapshot ingestion and startup cleanup."""
import asyncio
from dataclasses import replace
import sys
import unittest
from unittest.mock import patch

from awox.esphome_proxy import ESPHomeProxy
from awox.transport import GattChannel, GattOperation, OperationKind
from test_advertisement_extended import info
from test_notification_input_types import NotificationBackend
from test_proxy_cleanup_disconnect_validation import FakeProxyDeps


class SubscriptionOwnershipTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_live_registrations_need_channel_entries(self):
        backend = NotificationBackend()
        channel = GattChannel(backend)
        received = []
        await channel.connect(lambda _: None)
        try:
            for i in range(32):
                characteristic = f'char-{i}'
                await channel.execute(GattOperation(OperationKind.ENABLE_NOTIFY, characteristic), received.append)
                old = backend.callback
                await channel.execute(GattOperation(OperationKind.DISABLE_NOTIFY, characteristic.upper()))
                old(b'after stop')
                await channel.execute(GattOperation(OperationKind.ENABLE_NOTIFY, characteristic), received.append)
                old(b'after replacement')
                backend.callback(b'current')
                await channel.execute(GattOperation(OperationKind.DISABLE_NOTIFY, characteristic))
            await channel.execute(GattOperation(OperationKind.DISABLE_NOTIFY, 'never registered'))
            self.assertEqual(received, [b'current'] * 32)
            # Measure retained state also against the original implementation.
            entries = getattr(channel, '_notify_tokens', None)
            if entries is None:
                entries = channel._notify_versions
            self.assertEqual(len(entries), 0)
        finally:
            await channel.close()

    async def test_stop_one_registration_preserves_other_and_close_invalidates_both(self):
        backend = NotificationBackend()
        channel = GattChannel(backend)
        received = []
        await channel.connect(lambda _: None)
        try:
            await channel.execute(GattOperation(OperationKind.ENABLE_NOTIFY, 'a'), received.append)
            a = backend.callback
            await channel.execute(GattOperation(OperationKind.ENABLE_NOTIFY, 'b'), received.append)
            b = backend.callback
            await channel.execute(GattOperation(OperationKind.DISABLE_NOTIFY, 'A'))
            a(b'stale')
            b(b'b')
            await channel.close()
            b(b'closed')
            await channel.connect(lambda _: None)
            await channel.execute(GattOperation(OperationKind.ENABLE_NOTIFY, 'b'), received.append)
            b(b'previous connection')
            backend.callback(b'new')
            self.assertEqual(received, [b'b', b'new'])
        finally:
            await channel.close()


class ProxyStructureTests(unittest.IsolatedAsyncioTestCase):
    async def test_publish_uses_exact_accepted_record_without_second_address_lookup(self):
        class Address(str):
            calls = 0
            def upper(self):
                type(self).calls += 1
                return super().upper()

        proxy = ESPHomeProxy('offline.example')
        received = []
        proxy.on_advertisement(received.append)
        original = proxy._from_service_info(info(time=1.0))
        observation = replace(original, address=Address(original.address),
                              advertisement=replace(original.advertisement, received_monotonic=float('nan')))
        proxy._save_observation(observation, publish=True)
        self.assertEqual(len(received), 1)
        self.assertIsNone(received[0].advertisement.received_monotonic)
        self.assertIs(proxy._latest_observations[original.address.upper()], received[0])
        self.assertEqual(Address.calls, 1)

    @unittest.skipUnless(hasattr(asyncio, 'eager_task_factory'), 'Python 3.12+')
    async def test_completed_eager_proxy_cleanup_does_not_leave_task_reference(self):
        deps = FakeProxyDeps()
        proxy = ESPHomeProxy('offline.example')
        loop = asyncio.get_running_loop()
        factory = loop.get_task_factory()
        with patch.dict(sys.modules, deps.modules):
            await proxy.__aenter__()
            try:
                loop.set_task_factory(asyncio.eager_task_factory)
                await proxy.__aexit__()
                self.assertIsNone(proxy._bluetooth)
                self.assertIsNone(proxy._cleanup_action)
                self.assertIsNone(proxy._cleanup_task)
                async with proxy:
                    pass
                self.assertEqual(deps.events.count('api.stop'), 2)
            finally:
                loop.set_task_factory(factory)
                await proxy.__aexit__()

    async def test_both_startup_error_paths_log_secondary_cleanup_failure(self):
        for stage in ('api', 'advertisements'):
            with self.subTest(stage=stage):
                error = ValueError('primary setup error')
                deps = FakeProxyDeps(start_error=error if stage == 'api' else None,
                                     stop_error=OSError('secondary cleanup error'))
                proxy = ESPHomeProxy('offline.example')
                with patch.dict(sys.modules, deps.modules), patch.object(
                    proxy, '_start_advertisement_callbacks', side_effect=error if stage == 'advertisements' else None
                ):
                    try:
                        with self.assertLogs('awox.esphome_proxy', level='ERROR') as logs:
                            with self.assertRaises(ValueError) as caught:
                                await proxy.__aenter__()
                            self.assertIs(caught.exception, error)
                        self.assertTrue(any('secondary cleanup error' in line for line in logs.output))
                        self.assertIsNotNone(proxy._bluetooth)
                    finally:
                        deps.stop_error = None
                        await proxy.__aexit__()
