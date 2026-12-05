"""Regression: a cancelled ESPHome 1911 registration must not be revived.

Uses in-memory async backends. No BLE access or credentials are involved.
"""
import asyncio
import unittest
from types import SimpleNamespace

from _bleak_test_support import seed_client, active_notify_handle
from awox.esphome_transport import ESPHomeNoCCCDTransport
from awox.transport import ConnectionLost
from awox.frames import NOTIFY_UUID, SERVICE_UUID


class SlowBackend:
    def __init__(self):
        self._client = self
        self._address_as_int = 1
        self._notify_cancels = {}
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancel_seen = asyncio.Event()
        self.callbacks = []
        self.immediate_replacement = False
        self.removes = 0
        self.stops = 0

    async def bluetooth_gatt_start_notify(self, address, handle, callback, timeout):
        self.callbacks.append(callback)
        self.started.set()
        if len(self.callbacks) == 1 or not self.immediate_replacement:
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                # A real backend may ignore cancellation until GATT completes.
                self.cancel_seen.set()
                await self.release.wait()

        async def stop():
            self.stops += 1

        def remove():
            self.removes += 1

        return stop, remove


class FakeClient:
    def __init__(self):
        self._backend = SlowBackend()
        self.is_connected = True
        self.characteristic = SimpleNamespace(
            uuid=NOTIFY_UUID, handle=18, properties=['notify'], descriptors=[])
        self.services = [SimpleNamespace(
            uuid=SERVICE_UUID, characteristics=[self.characteristic])]

    async def disconnect(self):
        self.is_connected = False


class NonCooperativeNotifyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = FakeClient()
        self.transport = ESPHomeNoCCCDTransport(
            SimpleNamespace(address='test'), backend_type=SlowBackend)
        seed_client(self.transport, self.client)
        self.transport._characteristics[NOTIFY_UUID] = self.client.characteristic

    async def test_cancelled_subscription_cannot_overlap_next_client_on_same_handle(self):
        old_client = self.client
        backend = old_client._backend
        old_received = []
        old = asyncio.create_task(self.transport.start_notify(NOTIFY_UUID, old_received.append))
        try:
            await asyncio.wait_for(backend.started.wait(), 1)
            old.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await old
            with self.assertRaisesRegex(ConnectionLost, "requires disconnect"):
                await self.transport.start_notify(NOTIFY_UUID, lambda _: None)
            self.assertEqual(len(backend.callbacks), 1)
            self.assertFalse(backend.cancel_seen.is_set())

            disconnect = asyncio.create_task(self.transport.disconnect())
            await asyncio.sleep(0)
            self.assertFalse(old_client.is_connected)
            self.assertFalse(disconnect.done())
            with self.assertRaisesRegex(ConnectionLost, "cleanup is still pending"):
                await self.transport.connect(lambda _: None)
            other_client = FakeClient()
            other_client._backend.release.set()
            other = ESPHomeNoCCCDTransport(
                self.transport.device, backend_type=SlowBackend
            )
            seed_client(other, other_client)
            await other.discover_services()
            try:
                await other.start_notify(NOTIFY_UUID, lambda _: None)
                self.assertIn(18, other_client._backend._notify_cancels)
            finally:
                await other.disconnect()

            backend.release.set()
            await asyncio.wait_for(disconnect, 1)
            self.assertEqual((backend.removes, backend.stops), (1, 0))

            # A different Bleak client on the same proxy, lamp and GATT handle.
            new_client = FakeClient()
            new_client._backend = backend
            self.transport._factory = lambda *args, **kwargs: new_client
            async def connect():
                new_client.is_connected = True
            new_client.connect = connect
            await self.transport.connect(lambda _: None)
            await self.transport.discover_services()
            received = []
            await self.transport.start_notify(NOTIFY_UUID, received.append)
            backend.callbacks[0](18, b'old')
            backend.callbacks[1](18, b'new')
            await asyncio.sleep(0)
            self.assertEqual(received, [b'new'])
            self.assertEqual(old_received, [])
            self.assertEqual(backend.stops, 0)
        finally:
            backend.release.set()
            await asyncio.gather(old, return_exceptions=True)
            await self.transport.disconnect()

    async def test_timeout_keeps_owner_until_local_callback_can_be_removed(self):
        self.transport._esphome._subscribe_timeout = 0.02
        backend = self.client._backend
        task = asyncio.create_task(self.transport.start_notify(NOTIFY_UUID, lambda _: None))
        try:
            await asyncio.wait_for(backend.started.wait(), 1)
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(task, 2.7)
            self.assertFalse(backend.cancel_seen.is_set())
            self.assertIsNone(active_notify_handle(self.transport))
            with self.assertRaisesRegex(asyncio.TimeoutError, "cleanup is still pending"):
                await self.transport.disconnect()
            self.assertIsNone(self.transport._client)
            self.assertIs(self.transport._owner.client, self.client)
        finally:
            backend.release.set()
            await asyncio.gather(task, return_exceptions=True)
            await self.transport.disconnect()
        self.assertEqual((backend.removes, backend.stops), (1, 0))


if __name__ == '__main__':
    unittest.main()
