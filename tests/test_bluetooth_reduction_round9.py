"""Round nine: preserve failed local callback cleanup after registry collision."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from awox import BleakGattTransport
from awox.esphome_transport import ESPHomeNoCCCDTransport
from awox.frames import NOTIFY_UUID
from awox.transport import ConnectionLost
from test_esphome_no_cccd_transport import FakeBackend, factory


def cases():
    factories = [None]
    if hasattr(asyncio, 'eager_task_factory'):
        factories.append(asyncio.eager_task_factory)
    for task_factory in factories:
        for transport_type, option in (
            (ESPHomeNoCCCDTransport, 'backend_type'),
            (BleakGattTransport, 'esphome_backend_type'),
        ):
            yield task_factory, transport_type, option


def make_transport(transport_type, option):
    return transport_type(
        SimpleNamespace(address='11:22:33:44:55:66'),
        client_factory=factory, **{option: FakeBackend},
    )


class ReductionRoundNine(unittest.IsolatedAsyncioTestCase):
    async def test_collision_callback_failure_retains_retryable_owner(self):
        for task_factory, transport_type, option in cases():
            for registry_location in ('same', 'old', 'new'):
                with self.subTest(factory=task_factory, transport=transport_type.__name__,
                                  registry=registry_location):
                    await self.check_failed_collision(task_factory, transport_type,
                                                      option, registry_location)

    async def check_failed_collision(self, task_factory, transport_type, option,
                                     registry_location):
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        transport = make_transport(transport_type, option)
        received, calls, callbacks = Mock(), [], []
        competitor = object()
        loop.set_task_factory(task_factory)
        try:
            await transport.connect(Mock())
            client = transport._client
            backend = client._backend
            registry = backend._notify_cancels
            native_disconnect = client.disconnect = AsyncMock(wraps=client.disconnect)
            await transport.discover_services()
            # In the new-registry case also fail the first explicit retry.
            failures = 2 if registry_location == 'new' else 1

            async def remote_stop():
                calls.append('remote stop')

            def remove_callback():
                calls.append('remove')
                callbacks[0](0x12, b'stale')
                if calls.count('remove') <= failures:
                    raise OSError('local callback removal failed')

            async def subscribe(address, handle, callback, timeout):
                callbacks.append(callback)
                registry[handle] = competitor
                return remote_stop, remove_callback

            backend.bluetooth_gatt_start_notify = subscribe
            with self.assertRaisesRegex(OSError, 'local callback removal failed'):
                await transport.start_notify(NOTIFY_UUID, received)
            self.assertIs(registry[0x12], competitor)
            self.assertIsNotNone(transport._notification)
            self.assertFalse(transport._notification.valid)
            await asyncio.sleep(0)
            received.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, 'already subscribed'):
                await transport.start_notify(NOTIFY_UUID, received)

            if registry_location == 'old':
                backend._notify_cancels = {}
            elif registry_location == 'new':
                registry.clear()
                backend._notify_cancels = {0x12: competitor}
            active_registry = registry if registry_location != 'new' else backend._notify_cancels
            with self.assertRaisesRegex(ConnectionLost, 'disconnect required'):
                await transport.stop_notify(NOTIFY_UUID)
            # A local callback removal can also touch the API's handle table.
            # Retain ownership without a retry while either registry conflicts.
            with self.assertRaisesRegex(ConnectionLost, 'another owner'):
                await transport.disconnect()
            self.assertEqual(calls, ['remove'])
            self.assertIs(active_registry[0x12], competitor)
            self.assertIsNotNone(transport._owner)
            active_registry.clear()  # simulated release by the competing owner
            if failures == 2:
                with self.assertRaisesRegex(OSError, 'local callback removal failed'):
                    await transport.disconnect()
                self.assertIsNotNone(transport._owner)
                self.assertEqual(calls, ['remove', 'remove'])
            await transport.disconnect()
            self.assertEqual(calls, ['remove'] * (failures + 1))
            native_disconnect.assert_awaited_once()
            self.assertIsNone(transport._owner)
            callbacks[0](0x12, b'late')
            await asyncio.sleep(0)
            received.assert_not_called()
            await transport.connect(Mock())
            self.assertIsNot(transport._client, client)
            await transport.discover_services()
            await transport.start_notify(NOTIFY_UUID, received)
            await transport.stop_notify(NOTIFY_UUID)
        finally:
            loop.set_task_factory(original_factory)
            await transport.disconnect()

    async def test_successful_collision_cleanup_is_equivalent(self):
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        for task_factory, transport_type, option in cases():
            with self.subTest(factory=task_factory, transport=transport_type.__name__):
                transport = make_transport(transport_type, option)
                received, calls, callbacks = Mock(), [], []
                competitor = object()
                loop.set_task_factory(task_factory)
                try:
                    await transport.connect(Mock())
                    await transport.discover_services()
                    backend = transport._client._backend
                    original = backend.bluetooth_gatt_start_notify

                    async def remote_stop():
                        calls.append('remote stop')

                    def remove_callback():
                        calls.append('remove')
                        callbacks[0](0x12, b'stale')

                    async def subscribe(address, handle, callback, timeout):
                        callbacks.append(callback)
                        backend._notify_cancels[handle] = competitor
                        return remote_stop, remove_callback

                    backend.bluetooth_gatt_start_notify = subscribe
                    with self.assertRaisesRegex(RuntimeError, 'registry changed concurrently'):
                        await transport.start_notify(NOTIFY_UUID, received)
                    self.assertIsNone(transport._notification)
                    self.assertIs(backend._notify_cancels[0x12], competitor)
                    self.assertEqual(calls, ['remove'])
                    backend._notify_cancels.clear()
                    backend.bluetooth_gatt_start_notify = original
                    await transport.start_notify(NOTIFY_UUID, received)
                    callbacks[0](0x12, b'late')
                    backend.callback(0x12, b'fresh')
                    await asyncio.sleep(0)
                    received.assert_called_once_with(b'fresh')
                    await transport.stop_notify(NOTIFY_UUID)
                    self.assertIsNone(transport._notification)
                finally:
                    loop.set_task_factory(original_factory)
                    await transport.disconnect()
