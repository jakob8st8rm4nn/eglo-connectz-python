"""Local BLE work: reuse notification dispatch and release completed workers."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

from awox import BleakGattTransport, ESPHomeNoCCCDTransport, ESPHomeProxy
from awox.frames import NOTIFY_UUID
from awox.transport import CCCD_UUID, ConnectionLost, GattChannel, GattOperation, OperationKind
from test_esphome_no_cccd_transport import FakeBackend, factory


def make_transport(automatic):
    device = SimpleNamespace(address='11:22:33:44:55:66')
    if automatic:
        t = BleakGattTransport(device, client_factory=factory, esphome_backend_type=FakeBackend)
        t._bluez._bluez_backend_type = None
        return t
    return ESPHomeNoCCCDTransport(device, client_factory=factory, backend_type=FakeBackend)


class LocalWorkReview(unittest.IsolatedAsyncioTestCase):
    async def test_stale_connection_owner_skips_client_lookup(self):
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                transport = make_transport(automatic)
                await transport.connect(Mock())
                try:
                    owner = transport._owner
                    client = transport._client
                    with patch.object(type(transport), "_client", new_callable=PropertyMock) as lookup:
                        lookup.return_value = client
                        self.assertFalse(transport._owner_is_live(object()))
                        lookup.assert_not_called()
                        self.assertTrue(transport._owner_is_live(owner))
                        lookup.assert_called_once_with()
                finally:
                    await transport.disconnect()

    @unittest.skipUnless(hasattr(asyncio, "eager_task_factory"), "requires eager tasks")
    async def test_eager_proxy_stop_releases_only_successful_stops(self):
        proxy = ESPHomeProxy("offline.invalid")
        lock = asyncio.Lock()
        manager = SimpleNamespace(stop=AsyncMock())
        loop = asyncio.get_running_loop()
        factory = loop.get_task_factory()
        try:
            loop.set_task_factory(asyncio.eager_task_factory)
            with self.assertLogs("awox.esphome_proxy", level="ERROR"):
                manager.stop.side_effect = OSError("stop failed")
                failed = proxy._start_late_stop(manager, lock)
                self.assertIs(proxy._late_stops[lock][1], failed)
            manager.stop.side_effect = asyncio.CancelledError
            cancelled = proxy._start_late_stop(manager, lock)
            self.assertTrue(cancelled.cancelled())
            self.assertIs(proxy._late_stops[lock][1], cancelled)
            manager.stop.side_effect = None
            successful = proxy._start_late_stop(manager, lock)
            self.assertTrue(successful.done())
            self.assertNotIn(lock, proxy._late_stops)
        finally:
            loop.set_task_factory(factory)

    async def test_stale_notification_skips_client_lookup(self):
        for automatic in (False, True):
            transport = make_transport(automatic)
            await transport.connect(Mock())
            try:
                await transport.discover_services()
                await transport.start_notify(NOTIFY_UUID, Mock())
                old = transport._notification
                await transport.stop_notify(NOTIFY_UUID)
                await transport.start_notify(NOTIFY_UUID, Mock())
                active = transport._notification
                with patch.object(type(transport), "_client", new_callable=PropertyMock) as lookup:
                    self.assertFalse(transport._notification_is_current(old))
                    self.assertFalse(transport._owns_notification(old))
                    active.valid = False
                    self.assertFalse(transport._notification_is_current(active))
                    self.assertFalse(lookup.mock_calls)
            finally:
                await transport.disconnect()

    @unittest.skipUnless(hasattr(asyncio, "eager_task_factory"), "requires eager tasks")
    async def test_bluez_eager_tasks_only_track_pending_native_work(self):
        transport = make_transport(True)
        await transport.connect(Mock())
        loop = asyncio.get_running_loop()
        previous = loop.get_task_factory()
        gate = asyncio.Event()
        async def work(error):
            if error is not None:
                raise error
            return 42
        try:
            loop.set_task_factory(asyncio.eager_task_factory)
            owner = transport._owner
            for error in (None, OSError("native error"), asyncio.CancelledError()):
                task = transport._bluez._track_native_task(owner, work, error)
                self.assertTrue(task.done())
                self.assertFalse(owner.native_tasks)
                if error is None:
                    self.assertEqual(task.result(), 42)
                else:
                    with self.assertRaises(type(error)):
                        task.result()
            pending = transport._bluez._track_native_task(owner, gate.wait)
            self.assertIn(pending, owner.native_tasks)
            gate.set()
            await pending
            self.assertNotIn(pending, owner.native_tasks)
        finally:
            loop.set_task_factory(previous)
            gate.set()
            await transport.disconnect()

    async def test_one_delivery_function_per_esphome_subscription(self):
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                t = make_transport(automatic)
                await t.connect(Mock())
                try:
                    await t.discover_services()
                    receive = Mock()
                    await t.start_notify(NOTIFY_UUID, receive)
                    callback = t._client._backend.callback
                    loop = asyncio.get_running_loop()
                    with patch.object(loop, 'call_soon', wraps=loop.call_soon) as enqueue:
                        for n in range(100):
                            packet = bytearray([n])
                            callback(0x12, packet)
                            packet[0] = 255
                        calls = enqueue.call_args_list
                    self.assertEqual(len(calls), 100)
                    self.assertEqual(len({call.args[0] for call in calls}), 1)
                    receive.assert_not_called()
                    await asyncio.sleep(0)
                    self.assertEqual([call.args[0] for call in receive.call_args_list],
                                     [bytes([n]) for n in range(100)])
                finally:
                    await t.disconnect()

    async def test_descriptor_check_stops_at_cccd(self):
        class CountedUUID(str):
            reads = 0
            def lower(self):
                type(self).reads += 1
                return super().lower()
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                t = make_transport(automatic)
                await t.connect(Mock())
                try:
                    await t.discover_services()
                    CountedUUID.reads = 0
                    t._client.notify_char.descriptors = [SimpleNamespace(uuid=CountedUUID(uuid))
                        for uuid in (CCCD_UUID, 'other1', 'other2')]
                    with self.assertRaisesRegex(ValueError, 'has a CCCD'):
                        await t.start_notify(NOTIFY_UUID, Mock())
                    self.assertEqual(CountedUUID.reads, 1)
                    self.assertEqual(t._client._backend.events, [])
                finally:
                    await t.disconnect()

    async def test_completed_gatt_worker_released_before_return(self):
        loop = asyncio.get_running_loop()
        old_factory = loop.get_task_factory()
        for task_factory in (None, getattr(asyncio, 'eager_task_factory', None)):
            with self.subTest(task_factory=task_factory):
                loop.set_task_factory(task_factory)
                backend = SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock(),
                    read=AsyncMock(return_value=b'read'), write=AsyncMock(),
                    start_notify=AsyncMock(), stop_notify=AsyncMock(), request_mtu=AsyncMock(return_value=64))
                channel = GattChannel(backend)
                try:
                    await channel.connect(Mock())
                    for kind in OperationKind:
                        with self.subTest(kind=kind):
                            await channel.execute(GattOperation(kind, NOTIFY_UUID, b'write'), Mock())
                            self.assertIsNone(channel._operation)
                            self.assertIsNone(channel._operation_invalidated)
                            self.assertTrue(channel.active)
                finally:
                    await channel.close()
                    loop.set_task_factory(old_factory)

    async def test_backend_change_rejects_all_late_results(self):
        for automatic in (False, True):
            for kind in ('read', 'write', 'mtu'):
                with self.subTest(automatic=automatic, kind=kind):
                    t = make_transport(automatic)
                    await t.connect(Mock())
                    await t.discover_services()
                    client = t._client
                    backend = client._backend
                    entered, release = asyncio.Event(), asyncio.Event()
                    async def delayed(*args, **kwargs):
                        entered.set()
                        await release.wait()
                        return 64 if kind == 'mtu' else b'old'
                    if kind == 'read':
                        client.read_gatt_char = delayed
                        call = t.read(NOTIFY_UUID)
                    elif kind == 'write':
                        client.write_gatt_char = delayed
                        call = t.write(NOTIFY_UUID, b'data')
                    else:
                        t._esphome.read_mtu = delayed
                        call = t.get_mtu_size()
                    task = asyncio.create_task(call)
                    try:
                        await asyncio.wait_for(entered.wait(), 1)
                        client._backend = FakeBackend()
                        release.set()
                        if kind == 'mtu':
                            self.assertIsNone(await task)
                        else:
                            with self.assertRaises(ConnectionLost):
                                await task
                    finally:
                        release.set()
                        await asyncio.gather(task, return_exceptions=True)
                        client._backend = backend
                        await t.disconnect()
