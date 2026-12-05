"""Deterministic regressions for shared ownership and cancellation (no BLE I/O)."""
import asyncio
from dataclasses import dataclass
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from awox import AwoXMeshSession, BleakGattTransport, Credentials, ESPHomeNoCCCDTransport
from awox.esphome_proxy import ESPHomeProxy
from awox.frames import NOTIFY_UUID
from awox.transport import ConnectionLost, GattChannel
from test_esphome_no_cccd_transport import FakeBackend, factory
from test_proxy_cleanup_disconnect_validation import FakeProxyDeps


class ConsolidatedLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_closes_backend_created_and_discarded_inside_connect(self):
        backend = FakeBackend()
        backend.disconnect = AsyncMock()
        backend.is_connected = False

        @dataclass
        class Route:
            client: object

        class Wrapper:
            _backend = None

            def _async_get_best_available_backend_and_device(self, manager):
                return Route(lambda: backend)

            async def connect(self):
                self._backend = self._async_get_best_available_backend_and_device(None).client()
                backend.is_connected = True
                self._backend = None
                raise OSError("native connect failed after opening link")

            async def disconnect(self):
                if self._backend is not None:
                    await self._backend.disconnect()

        async def disconnect_backend():
            backend.is_connected = False

        backend.disconnect.side_effect = disconnect_backend
        wrapper = Wrapper()
        transport = ESPHomeNoCCCDTransport(
            SimpleNamespace(address="11:22:33:44:55:66"),
            client_factory=lambda *args, **kwargs: wrapper, backend_type=FakeBackend,
        )
        session = AwoXMeshSession(lambda: transport, Credentials("test", "test"))
        with self.assertRaisesRegex(OSError, "native connect failed"):
            await session.connect()
        await session.disconnect(wait_for_cleanup=True)
        backend.disconnect.assert_awaited_once()
        self.assertFalse(backend.is_connected)
        self.assertNotIn("_async_get_best_available_backend_and_device", vars(wrapper))

    async def test_session_closes_backend_discarded_by_wrapper_after_late_error(self):
        started, release, early_close = asyncio.Event(), asyncio.Event(), asyncio.Event()
        link = SimpleNamespace(connected=False, closes=0)

        class Backend(FakeBackend):
            async def disconnect(self):
                link.connected = False
                link.closes += 1
                early_close.set()

        backend = Backend()

        class Wrapper:
            _backend = backend

            @property
            def is_connected(self):
                return self._backend is not None and link.connected

            async def connect(self):
                started.set()
                while not release.is_set():
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        continue
                link.connected = True
                self._backend = None
                raise OSError("wrapper discarded backend")

            async def disconnect(self):
                if self._backend is not None:
                    await self._backend.disconnect()

        wrapper = Wrapper()
        transport = ESPHomeNoCCCDTransport(
            SimpleNamespace(address="11:22:33:44:55:66"),
            client_factory=lambda *args, **kwargs: wrapper, backend_type=Backend,
        )
        session = AwoXMeshSession(lambda: transport, Credentials("test", "test"))
        try:
            with self.assertRaises(asyncio.TimeoutError):
                await session.connect(timeout=.1)
            self.assertTrue(started.is_set())
            await asyncio.wait_for(early_close.wait(), 1)
        finally:
            release.set()
            await asyncio.wait_for(session.disconnect(wait_for_cleanup=True), 1)
        self.assertFalse(link.connected)
        self.assertEqual(link.closes, 2)

    def make_transport(self, automatic):
        device = SimpleNamespace(address='11:22:33:44:55:66')
        if automatic:
            t = BleakGattTransport(device, client_factory=factory,
                                   esphome_backend_type=FakeBackend)
            t._bluez._bluez_backend_type = None
            return t
        return ESPHomeNoCCCDTransport(device, client_factory=factory,
                                      backend_type=FakeBackend)

    async def test_empty_esphome_cleanup_does_not_wait_for_queued_start(self):
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                t = self.make_transport(automatic)
                await t.connect(Mock())
                await t.discover_services()
                old_client = t._client
                lock = t._esphome._notify_serial_lock
                old = None
                await lock.acquire()
                try:
                    old = asyncio.create_task(t.start_notify(NOTIFY_UUID, Mock()))
                    await asyncio.sleep(0)
                    self.assertFalse(old.done())
                    self.assertIsNone(t._notification)
                    await asyncio.wait_for(t.disconnect(), .5)
                    self.assertIsNone(t._owner)
                    self.assertFalse(old_client.is_connected)
                    await t.connect(Mock())
                    await t.discover_services()
                finally:
                    lock.release()
                    if old is not None:
                        result = (await asyncio.gather(old, return_exceptions=True))[0]
                        self.assertIsInstance(result, ConnectionLost)
                try:
                    self.assertEqual(old_client._backend.events, [])
                    received = Mock()
                    await t.start_notify(NOTIFY_UUID, received)
                    t._client._backend.callback(0x12, b'new')
                    await asyncio.sleep(0)
                    received.assert_called_once_with(b'new')
                finally:
                    await t.disconnect()

    async def test_invalidated_owner_never_becomes_active_again(self):
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                t = self.make_transport(automatic)
                await t.connect(Mock())
                await t.discover_services()
                owner, client = t._owner, t._client
                original = client.disconnect
                client.disconnect = AsyncMock(side_effect=OSError('teardown failed'))
                try:
                    with self.assertRaises(OSError):
                        await t.disconnect()
                    self.assertIs(t._owner, owner)
                    self.assertIsNone(t._client)
                    for operation in (t.discover_services(), t.read(NOTIFY_UUID),
                                      t.write(NOTIFY_UUID, b'\x01'),
                                      t.start_notify(NOTIFY_UUID, Mock())):
                        with self.assertRaises(ConnectionLost):
                            await operation
                    self.assertIsNone(await t.get_mtu_size())
                    with self.assertRaises(OSError):
                        await t.connect(Mock())
                    self.assertIs(t._owner, owner)
                finally:
                    client.disconnect = original
                    await t.disconnect()
                self.assertIsNone(t._owner)
                self.assertIsNone(owner.client)

    async def test_late_direct_read_result_is_rejected(self):
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                t = self.make_transport(automatic)
                await t.connect(Mock())
                await t.discover_services()
                entered, release = asyncio.Event(), asyncio.Event()
                async def read(_):
                    entered.set()
                    await release.wait()
                    return b'old'
                t._client.read_gatt_char = read
                old = asyncio.create_task(t.read(NOTIFY_UUID))
                try:
                    await asyncio.wait_for(entered.wait(), 1)
                    await t.disconnect()
                    await t.connect(Mock())
                    release.set()
                    with self.assertRaises(ConnectionLost):
                        await old
                    self.assertIsNotNone(t._client)
                finally:
                    release.set()
                    await asyncio.gather(old, return_exceptions=True)
                    await t.disconnect()

    async def test_retry_pending_subscription_only_finishes_local_cleanup(self):
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                t = self.make_transport(automatic)
                t._esphome._subscribe_timeout = .01
                await t.connect(Mock())
                await t.discover_services()
                owner, client = t._owner, t._client
                backend = client._backend
                original = backend.bluetooth_gatt_start_notify
                entered, release = asyncio.Event(), asyncio.Event()

                async def start(*args, **kwargs):
                    entered.set()
                    await release.wait()
                    return await original(*args, **kwargs)

                backend.bluetooth_gatt_start_notify = start
                client.disconnect = AsyncMock(side_effect=client.disconnect)
                pending = asyncio.create_task(t.start_notify(NOTIFY_UUID, Mock()))
                try:
                    await asyncio.wait_for(entered.wait(), 1)
                    pending.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await pending
                    with self.assertRaisesRegex(asyncio.TimeoutError, "cleanup is still pending"):
                        await t.disconnect()
                    self.assertIs(t._owner, owner)
                    self.assertFalse(client.is_connected)
                    client.disconnect.assert_awaited_once()
                    client.disconnect.side_effect = OSError("duplicate physical close")
                    release.set()
                    await owner.notification.resource.subscription
                    await t.disconnect()
                    client.disconnect.assert_awaited_once()
                    self.assertEqual(backend.events.count(('remove_callback', 0x12)), 1)
                    self.assertIsNone(t._owner)
                finally:
                    release.set()
                    await asyncio.gather(pending, return_exceptions=True)
                    client.disconnect.side_effect = None
                    await t.disconnect()

    async def test_registry_replacement_cannot_bypass_old_subscription(self):
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                t = self.make_transport(automatic)
                await t.connect(Mock())
                await t.discover_services()
                owner, client = t._owner, t._client
                backend = client._backend
                original_start = backend.bluetooth_gatt_start_notify
                entered, release, closed = (asyncio.Event() for _ in range(3))
                async def start(*args, **kwargs):
                    entered.set()
                    await release.wait()
                    return await original_start(*args, **kwargs)
                async def close():
                    client.is_connected = False
                    backend._notify_cancels = {}
                    closed.set()
                backend.bluetooth_gatt_start_notify = start
                client.disconnect = close
                pending = asyncio.create_task(t.start_notify(NOTIFY_UUID, Mock()))
                closing = None
                try:
                    await asyncio.wait_for(entered.wait(), 1)
                    closing = asyncio.create_task(t.disconnect())
                    await asyncio.wait_for(closed.wait(), 1)
                    self.assertFalse(closing.done())
                    self.assertIs(t._owner, owner)
                    with self.assertRaises(ConnectionLost):
                        await t.connect(Mock())
                    release.set()
                    with self.assertRaises(ConnectionLost):
                        await pending
                    await asyncio.wait_for(closing, 1)
                    self.assertIn(('remove_callback', 0x12), backend.events)
                    self.assertIsNone(t._owner)
                finally:
                    release.set()
                    await asyncio.gather(pending, *([closing] if closing else []),
                                         return_exceptions=True)
                    await t.disconnect()

    async def test_short_cleanup_waiter_does_not_cancel_shared_close(self):
        entered, release = asyncio.Event(), asyncio.Event()
        cancelled = []
        async def close():
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.append(True)
                raise
        transport = SimpleNamespace(connect=AsyncMock(), disconnect=close)
        channel = GattChannel(transport, operation_timeout=.5)
        await channel.connect(Mock())
        first = asyncio.create_task(channel.close())
        try:
            await asyncio.wait_for(entered.wait(), 1)
            channel.operation_timeout = .01
            with self.assertRaises(asyncio.TimeoutError):
                await channel.close()
            self.assertFalse(first.done())
            self.assertFalse(cancelled)
        finally:
            release.set()
            await first

    async def test_proxy_late_start_error_is_cleaned_up(self):
        for explicit_cancel in (False, True):
            with self.subTest(explicit_cancel=explicit_cancel):
                deps = FakeProxyDeps()
                entered, release, stopped_twice = (asyncio.Event() for _ in range(3))
                opened = False
                stops = []
                async def start(manager):
                    nonlocal opened
                    entered.set()
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        await release.wait()
                    opened = True
                    raise OSError('late startup error')
                async def stop(manager):
                    nonlocal opened
                    stops.append(manager)
                    opened = False
                    if len(stops) == 2:
                        stopped_twice.set()
                cls = deps.modules['bleak_esphome'].APIConnectionManager
                with (patch.dict(sys.modules, deps.modules),
                      patch.object(cls, 'start', start), patch.object(cls, 'stop', stop)):
                    proxy = ESPHomeProxy('fake.local')
                    pending = asyncio.create_task(proxy.__aenter__())
                    try:
                        await asyncio.wait_for(entered.wait(), 1)
                        if explicit_cancel:
                            pending.cancel()
                            with self.assertRaises(asyncio.CancelledError):
                                await pending
                        else:
                            await proxy.__aexit__()
                        release.set()
                        if not explicit_cancel:
                            with self.assertRaises(OSError):
                                await pending
                        await asyncio.wait_for(stopped_twice.wait(), 1)
                        self.assertFalse(opened)
                        self.assertIs(stops[0], stops[1])
                    finally:
                        release.set()
                        await asyncio.gather(pending, return_exceptions=True)
                        if proxy._bluetooth is not None:
                            await proxy.__aexit__()
