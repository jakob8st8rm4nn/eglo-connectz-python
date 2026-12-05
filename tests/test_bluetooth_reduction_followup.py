"""Regression and equivalence probes for the second code-reduction review."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from awox import BleakGattTransport, ESPHomeNoCCCDTransport, ESPHomeProxy
from awox.frames import NOTIFY_UUID
from test_esphome_no_cccd_transport import FakeBackend, factory
from test_esphome_proxy_callback_ownership import info


class ReductionFollowup(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(hasattr(asyncio, 'eager_task_factory'), 'Python 3.12+')
    async def test_native_notify_start_counts_eager_time_and_retains_cleanup(self):
        loop = asyncio.get_running_loop()
        original_factory, clock = loop.get_task_factory(), loop.time
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                device = SimpleNamespace(address='11:22:33:44:55:66')
                if automatic:
                    transport = BleakGattTransport(device, client_factory=factory,
                        esphome_backend_type=FakeBackend, subscribe_timeout=.1)
                    transport._bluez._bluez_backend_type = None
                else:
                    transport = ESPHomeNoCCCDTransport(device, client_factory=factory,
                        backend_type=FakeBackend, subscribe_timeout=.1)
                await transport.connect(Mock())
                await transport.discover_services()
                backend = transport._client._backend
                offset = 0
                callback = Mock()
                remove = Mock()
                stop = Mock()

                async def start(address, handle, receive, timeout):
                    nonlocal offset
                    offset += 3  # Logical time consumed during eager execution.
                    backend.callback = receive
                    return stop, remove

                backend.bluetooth_gatt_start_notify = start
                try:
                    loop.set_task_factory(asyncio.eager_task_factory)
                    with patch.object(loop, 'time', side_effect=lambda: clock() + offset):
                        with self.assertRaises(asyncio.TimeoutError):
                            await transport.start_notify(NOTIFY_UUID, callback)
                        self.assertFalse(transport._notification.valid)
                        self.assertEqual(backend._notify_cancels, {})
                        backend.callback(18, b'late')
                        await asyncio.sleep(0)
                        callback.assert_not_called()
                finally:
                    loop.set_task_factory(original_factory)
                    await transport.disconnect()
                remove.assert_called_once_with()
                stop.assert_not_called()
                self.assertIsNone(transport._owner)

    async def test_snapshot_and_event_share_cache_without_duplicate_publication(self):
        proxy = ESPHomeProxy('offline.example')
        received = []
        proxy.on_advertisement(received.append)
        fresh, old = info(time=2.0), info(time=1.0)
        proxy._cache_service_info(fresh)
        self.assertEqual(received, [])
        self.assertTrue(proxy._handle_advertisement_event(old))
        self.assertEqual(received, [])
        self.assertTrue(proxy._handle_advertisement_event(fresh))
        self.assertEqual(len(received), 1)
        self.assertIs(received[0], proxy._latest_observations[fresh.address.upper()])
        proxy._cache_service_info(old)
        self.assertEqual(len(received), 1)
        self.assertIs(received[0], proxy._latest_observations[fresh.address.upper()])

    async def test_lookup_rejects_late_device_using_existing_deadline(self):
        proxy = ESPHomeProxy('offline.example', discovery_timeout=1)
        proxy._manager = object()
        factory = Mock()
        proxy._client_types = (factory, object)
        clock = [0.0]

        def lookup(*args):
            clock[0] = 2.0
            return SimpleNamespace(address='11:22:33:44:55:66')

        proxy._bluetooth = SimpleNamespace(async_ble_device_from_address=lookup)
        # Patch module reference rather than global time.monotonic (asyncio uses it).
        with patch('awox.esphome_proxy.time', SimpleNamespace(monotonic=lambda: clock[0])):
            with self.assertRaisesRegex(LookupError, 'no connectable'):
                await proxy.create_transport('11:22:33:44:55:66')
        factory.assert_not_called()

    async def test_parser_and_cache_agree_on_timestamp_contract(self):
        from dataclasses import replace
        from awox.advertisements import AdvertisementRecord
        for value, expected in ((None, None), (True, None), ('1', None),
                                (float('nan'), None), (float('inf'), None),
                                (float('-inf'), None), (0, 0), (-1, -1),
                                (1.25, 1.25), (10**400, 10**400)):
            with self.subTest(value=value):
                proxy = ESPHomeProxy('offline.example')
                service = info(time=value)
                parsed = AdvertisementRecord.from_service_info(service)
                self.assertEqual(parsed.received_monotonic, expected)
                observation = proxy._from_service_info(service)
                observation = replace(observation, advertisement=replace(
                    observation.advertisement, received_monotonic=value))
                proxy._save_observation(observation)
                self.assertEqual(proxy.get_advertisement(service.address).received_monotonic, expected)

    @unittest.skipUnless(hasattr(asyncio, 'eager_task_factory'), 'Python 3.12+')
    async def test_immediate_notify_start_preserves_deferred_delivery_order(self):
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                device = SimpleNamespace(address='11:22:33:44:55:66')
                if automatic:
                    transport = BleakGattTransport(device, client_factory=factory,
                        esphome_backend_type=FakeBackend)
                    transport._bluez._bluez_backend_type = None
                else:
                    transport = ESPHomeNoCCCDTransport(device, client_factory=factory,
                        backend_type=FakeBackend)
                await transport.connect(Mock())
                await transport.discover_services()
                backend = transport._client._backend
                original_start = backend.bluetooth_gatt_start_notify

                async def start(address, handle, callback, timeout):
                    callback(handle, b'early')
                    return await original_start(address, handle, callback, timeout)

                backend.bluetooth_gatt_start_notify = start
                received = []
                try:
                    loop.set_task_factory(asyncio.eager_task_factory)
                    await transport.start_notify(NOTIFY_UUID, received.append)
                    self.assertEqual(received, [])
                    await asyncio.sleep(0)
                    self.assertEqual(received, [b'early'])
                finally:
                    loop.set_task_factory(original_factory)
                    await transport.disconnect()
