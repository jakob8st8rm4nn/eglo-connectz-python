"""CCCD-free ESPHome transport tests, no actual BLE or network I/O."""
import asyncio
from types import ModuleType, SimpleNamespace
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

from _bleak_test_support import active_notify_handle
from awox import BleakGattTransport
from awox.esphome_transport import ESPHomeNoCCCDTransport
from awox.frames import NOTIFY_UUID, SERVICE_UUID
from awox.transport import ConnectionLost, GattChannel, GattOperation, OperationKind


class APIConnectionError(Exception):
    pass


class ConnectionNotEstablishedAPIError(APIConnectionError):
    pass


def mock_api_errors():
    api = ModuleType("aioesphomeapi.core")
    api.APIConnectionError = APIConnectionError
    api.ConnectionNotEstablishedAPIError = ConnectionNotEstablishedAPIError
    return patch.dict(sys.modules, {"aioesphomeapi.core": api})


class FakeBackend:
    def __init__(self):
        self._client = self
        self._address_as_int = 0x112233445566
        self._notify_cancels = {}
        self.events = []
        self.callback = None

    async def bluetooth_gatt_start_notify(self, address, handle, callback, timeout):
        self.events.append(('subscribe', address, handle))
        self.callback = callback
        async def stop():
            self.events.append(('stop', handle))
        def remove_callback():
            self.events.append(('remove_callback', handle))
        return stop, remove_callback


class FakeClient:
    def __init__(self, device, *, disconnected_callback):
        self.disconnected_callback = disconnected_callback
        self.is_connected = False
        self._backend = FakeBackend()
        notify = SimpleNamespace(uuid=NOTIFY_UUID, handle=0x12,
                                 properties=['notify', 'write', 'read'],
                                 descriptors=[SimpleNamespace(uuid='00002901-0000-1000-8000-00805f9b34fb')])
        self.notify_char = notify
        self.services = [SimpleNamespace(uuid=SERVICE_UUID, characteristics=[notify])]
        self.events = []

    async def connect(self):
        self.is_connected = True

    async def disconnect(self):
        self.is_connected = False

    async def stop_notify(self, characteristic):
        self.events.append(('stop_notify', characteristic.handle))
        stop, remove_callback = self._backend._notify_cancels.pop(characteristic.handle)
        remove_callback()
        await stop()


def factory(*args, **kwargs):
    kwargs.pop('pair', None)
    kwargs.pop('_is_retry_client', None)
    return FakeClient(*args, **kwargs)


class TransportTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        async def fake_establish(factory, device, **kwargs):
            client = factory(device, disconnected_callback=kwargs['disconnected_callback'])
            await client.connect()
            return client
        self._connector_patch = patch.dict(sys.modules, {
            'bleak_retry_connector': SimpleNamespace(establish_connection=fake_establish)
        })
        self._connector_patch.start()
        self.addCleanup(self._connector_patch.stop)
        self.t = ESPHomeNoCCCDTransport(SimpleNamespace(address='11:22:33:44:55:66', name='EGLO'), client_factory=factory,
                                        backend_type=FakeBackend)
        self.ch = GattChannel(self.t)
        await self.ch.connect(lambda status: None)
        await self.t.discover_services()

    async def asyncTearDown(self):
        if self.ch.active:
            await self.ch.close()

    async def test_pending_connect_rejection_preserves_esphome_epoch(self):
        started, release = asyncio.Event(), asyncio.Event()
        client_count = 0

        def delayed_factory(*args, **kwargs):
            nonlocal client_count
            client_count += 1
            client = factory(*args, **kwargs)
            original_connect = client.connect

            async def connect():
                started.set()
                await release.wait()
                await original_connect()

            client.connect = connect
            return client

        self.t._factory = delayed_factory
        pending = asyncio.create_task(self.t.connect(lambda _: None))
        try:
            await asyncio.wait_for(started.wait(), 1)
            owner = self.t._owner
            with self.assertRaisesRegex(ConnectionLost, "attempt is still pending"):
                await self.t.connect(lambda _: None)
            self.assertIs(self.t._owner, owner)
            self.assertEqual(client_count, 1)
        finally:
            release.set()
            await pending

    async def test_notification_and_disconnect_contracts_for_both_esphome_entries(self):
        for transport_type, option in (
            (ESPHomeNoCCCDTransport, "backend_type"),
            (BleakGattTransport, "esphome_backend_type"),
        ):
            with self.subTest(transport=transport_type.__name__):
                transport = transport_type(
                    self.t.device, client_factory=factory, **{option: FakeBackend}
                )
                loss = Mock()
                await transport.connect(loss)
                try:
                    await transport.discover_services()
                    receive = Mock(side_effect=[RuntimeError("application error"), None])
                    await transport.start_notify(NOTIFY_UUID, receive)
                    client = transport._client
                    notify = client._backend.callback
                    with self.assertLogs("awox.esphome_transport", level="ERROR"):
                        notify(0x12, b"first")
                        await asyncio.sleep(0)
                    notify(0x12, b"second")
                    await asyncio.sleep(0)
                    client.is_connected = False
                    notify(0x12, b"stale")
                    await asyncio.sleep(0)
                    self.assertEqual(receive.call_count, 2)
                    client.disconnected_callback(client)
                    client.disconnected_callback(client)
                    loss.assert_called_once_with(0)
                finally:
                    await transport.disconnect()

    async def test_rejected_connect_preserves_subscription(self):
        await self.t.start_notify(NOTIFY_UUID, lambda data: None)
        subscription = self.t._notification.resource.subscription
        owner = self.t._owner
        async with self.t._cleanup_lock:
            with self.assertRaisesRegex(ConnectionLost, "cleanup is still pending"):
                await self.t.connect(lambda status: None)
        self.assertIs(self.t._notification.resource.subscription, subscription)
        self.assertIs(self.t._owner, owner)

    async def test_cleanup_cancellation_at_lock_acquisition_releases_lock(self):
        await self.t.start_notify(NOTIFY_UUID, Mock())
        owner = self.t._owner
        lock = self.t._esphome._notify_serial_lock
        acquire = lock.acquire

        async def acquire_then_cancel():
            acquired = await acquire()
            asyncio.current_task().add_done_callback(lambda _: closing.cancel())
            return acquired

        with patch.object(lock, "acquire", acquire_then_cancel):
            closing = asyncio.create_task(self.t.disconnect())
            with self.assertRaises(asyncio.CancelledError):
                await closing

        self.assertFalse(lock.locked())
        self.assertIs(self.t._owner, owner)
        self.assertFalse(owner.notification.valid)
        await asyncio.wait_for(self.t.disconnect(), 1)
        self.assertFalse(lock.locked())
        self.assertIsNone(self.t._owner)

    async def test_cancellation_wins_when_native_subscription_completes(self):
        backend = self.t._client._backend
        original_start = backend.bluetooth_gatt_start_notify
        received = Mock()

        async def start(address, handle, callback, timeout):
            result = await original_start(address, handle, callback, timeout)
            asyncio.current_task().add_done_callback(lambda _: caller.cancel())
            return result

        backend.bluetooth_gatt_start_notify = start
        caller = asyncio.create_task(self.t.start_notify(NOTIFY_UUID, received))
        with self.assertRaises(asyncio.CancelledError):
            await caller

        registration = self.t._notification
        self.assertFalse(registration.valid)
        self.assertTrue(registration.resource.subscription.done())
        self.assertEqual(backend._notify_cancels, {})
        backend.callback(0x12, b"stale")
        await asyncio.sleep(0)
        received.assert_not_called()

        await self.t.disconnect()
        self.assertEqual(backend.events.count(("remove_callback", 0x12)), 1)
        self.assertNotIn(("stop", 0x12), backend.events)
        self.assertIsNone(self.t._owner)

    async def test_esphome_waits_for_registration_and_drops_old_queued_packet(self):
        backend = self.t._client._backend
        original_start = backend.bluetooth_gatt_start_notify
        received = Mock()

        async def start(address, handle, callback, timeout):
            result = await original_start(address, handle, callback, timeout)
            callback(handle, b"early")
            await asyncio.sleep(0)
            received.assert_not_called()
            return result

        backend.bluetooth_gatt_start_notify = start
        await self.t.start_notify(NOTIFY_UUID, received)
        old_callback = backend.callback
        old_callback(0x12, b"first")
        await asyncio.sleep(0)
        received.assert_called_once_with(b"first")

        old_callback(0x12, b"queued before stop")
        await self.t.stop_notify(NOTIFY_UUID)
        backend.bluetooth_gatt_start_notify = original_start
        replacement = Mock()
        await self.t.start_notify(NOTIFY_UUID, replacement)
        old_callback(0x12, b"old registration")
        backend.callback(0x12, b"replacement")
        await asyncio.sleep(0)
        received.assert_called_once_with(b"first")
        replacement.assert_called_once_with(b"replacement")

    async def test_queued_start_cannot_subscribe_on_replacement_connection(self):
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                device = SimpleNamespace(address="11:22:33:44:55:66")
                if automatic:
                    transport = BleakGattTransport(
                        device, client_factory=factory, esphome_backend_type=FakeBackend,
                    )
                else:
                    transport = ESPHomeNoCCCDTransport(
                        device, client_factory=factory, backend_type=FakeBackend,
                    )
                stale = Mock()
                pending = None
                try:
                    await transport.connect(Mock())
                    await transport.discover_services()
                    old_backend = transport._client._backend
                    async with transport._esphome._notify_serial_lock:
                        pending = asyncio.create_task(transport.start_notify(NOTIFY_UUID, stale))
                        await asyncio.sleep(0)
                        self.assertFalse(pending.done())
                        await transport.disconnect()
                        await transport.connect(Mock())
                        await transport.discover_services()
                    with self.assertRaisesRegex(ConnectionLost, "changed during notification setup"):
                        await pending
                    replacement = transport._client._backend
                    self.assertIsNot(replacement, old_backend)
                    self.assertEqual(old_backend.events, [])
                    self.assertEqual(replacement.events, [])
                    fresh = Mock()
                    await transport.start_notify(NOTIFY_UUID, fresh)
                    replacement.callback(transport._client.notify_char.handle, b"fresh")
                    await asyncio.sleep(0)
                    fresh.assert_called_once_with(b"fresh")
                    stale.assert_not_called()
                    await transport.stop_notify(NOTIFY_UUID)
                finally:
                    if pending is not None:
                        await asyncio.gather(pending, return_exceptions=True)
                    await transport.disconnect()

    async def test_start_keeps_cleanup_when_characteristic_handle_changes(self):
        client = self.t._client
        native = client._backend
        original = native.bluetooth_gatt_start_notify
        received = Mock()
        handle = client.notify_char.handle

        async def subscribe(*args, **kwargs):
            result = await original(*args, **kwargs)
            client.notify_char.handle += 1
            await self.t.discover_services()
            return result

        native.bluetooth_gatt_start_notify = subscribe
        with self.assertRaisesRegex(ConnectionLost, "notification handle changed"):
            await self.t.start_notify(NOTIFY_UUID, received)
        self.assertEqual(native.events, [("subscribe", native._address_as_int, handle)])
        self.assertEqual(native._notify_cancels, {})
        self.assertFalse(self.t._notification.valid)
        native.callback(handle, b"old")
        await asyncio.sleep(0)
        received.assert_not_called()
        await self.t.disconnect()
        self.assertIsNone(self.t._owner)
        self.assertEqual(native.events[-1], ("remove_callback", handle))

    async def test_activation_rejects_changed_handle_before_write(self):
        client = self.t._client
        client.write_gatt_char = AsyncMock()
        await self.t.start_notify(NOTIFY_UUID, Mock())
        replacement = SimpleNamespace(**vars(client.notify_char))
        replacement.handle += 1
        client.services[0].characteristics = [replacement]
        await self.t.discover_services()
        with self.assertRaisesRegex(ConnectionLost, "notification handle changed"):
            await self.t.write(NOTIFY_UUID, b"\x01")
        client.write_gatt_char.assert_not_awaited()

    async def test_activation_rejects_foreign_registry_entry(self):
        client = self.t._client
        received = Mock()
        await self.t.start_notify(NOTIFY_UUID, received)
        registry = client._backend._notify_cancels
        handle = client.notify_char.handle
        original = registry[handle]
        foreign = (Mock(), Mock())
        registry[handle] = foreign
        try:
            with self.assertRaisesRegex(ConnectionLost, "subscription registry changed"):
                await self.t.write(NOTIFY_UUID, b"\x01")
            self.assertIs(registry[handle], foreign)
            self.assertFalse(self.t._notification.valid)
        finally:
            registry[handle] = original

    async def test_stop_rejects_replaced_characteristic_handle(self):
        client = self.t._client
        received = Mock()
        await self.t.start_notify(NOTIFY_UUID, received)
        registration = self.t._notification
        original = client.notify_char
        replacement = SimpleNamespace(
            uuid=original.uuid, handle=original.handle + 1,
            properties=original.properties, descriptors=original.descriptors,
        )
        registry = client._backend._notify_cancels
        original_cleanup = registry[original.handle]
        foreign_stop, foreign_remove = AsyncMock(), Mock()
        foreign_cleanup = (foreign_stop, foreign_remove)
        registry[replacement.handle] = foreign_cleanup
        client.services[0].characteristics = [replacement]
        await self.t.discover_services()

        with self.assertRaisesRegex(ConnectionLost, "notification handle changed"):
            await self.t.stop_notify(NOTIFY_UUID)
        self.assertIs(registry[original.handle], original_cleanup)
        self.assertIs(registry[replacement.handle], foreign_cleanup)
        self.assertIs(self.t._notification, registration)
        self.assertFalse(registration.valid)
        self.assertTrue(registration.resource.cleanup_uncertain)
        foreign_stop.assert_not_awaited()
        foreign_remove.assert_not_called()

        await self.t.disconnect()
        self.assertIsNone(self.t._owner)
        self.assertIs(registry[replacement.handle], foreign_cleanup)
        foreign_stop.assert_not_awaited()
        foreign_remove.assert_not_called()

    async def test_queued_stop_does_not_remove_new_subscription(self):
        client = self.t._client
        received = []
        entered, release = asyncio.Event(), asyncio.Event()
        await self.t.start_notify(NOTIFY_UUID, lambda data: None)
        original_stop = client.stop_notify

        async def hold_stop(characteristic):
            entered.set()
            await release.wait()
            await original_stop(characteristic)

        with patch.object(client, "stop_notify", hold_stop):
            first = asyncio.create_task(self.t.stop_notify(NOTIFY_UUID))
            await entered.wait()
            start = asyncio.create_task(self.t.start_notify(NOTIFY_UUID, received.append))
            await asyncio.sleep(0)
            second = asyncio.create_task(self.t.stop_notify(NOTIFY_UUID))
            await asyncio.sleep(0)
            release.set()
            await asyncio.gather(first, start, second)

        client._backend.callback(client.notify_char.handle, b"fresh")
        await asyncio.sleep(0)
        self.assertEqual(received, [b"fresh"])
        self.assertEqual(client.events, [("stop_notify", client.notify_char.handle)])

    async def test_early_disconnect_classifies_newly_visible_esphome_backend(self):
        for automatic, initial_backend in (
            (False, None), (True, None), (False, object()), (True, object()),
        ):
            with self.subTest(automatic=automatic, replaces_backend=initial_backend is not None):
                device = SimpleNamespace(address="11:22:33:44:55:66")
                visible, release = asyncio.Event(), asyncio.Event()
                connect_error = OSError("late connect failed")

                class LateBackendClient(FakeClient):
                    async def connect(self):
                        self._backend = FakeBackend()
                        self._backend.is_connected = False
                        visible.set()
                        await release.wait()
                        raise connect_error

                client = LateBackendClient(device, disconnected_callback=None)
                client._backend = initial_backend

                async def disconnect():
                    client.events.append("disconnect")
                    raise ConnectionNotEstablishedAPIError()

                client.disconnect = disconnect
                create = Mock(return_value=client)
                if automatic:
                    transport = BleakGattTransport(
                        device, client_factory=create, esphome_backend_type=FakeBackend,
                    )
                    transport._bluez._bluez_backend_type = None
                else:
                    transport = ESPHomeNoCCCDTransport(
                        device, client_factory=create, backend_type=FakeBackend,
                    )

                with mock_api_errors(), patch.object(
                    transport, "_select_support", wraps=transport._select_support,
                ) as classify:
                    pending = asyncio.create_task(transport.connect(Mock()))
                    try:
                        await asyncio.wait_for(visible.wait(), 1)
                        owner = transport._owner
                        await transport.disconnect()
                        self.assertIs(transport._owner, owner)
                        self.assertIs(owner.backend, client._backend)
                        self.assertIs(owner.support, transport._esphome)
                        self.assertEqual(client.events, ["disconnect"])
                    finally:
                        release.set()
                        result, = await asyncio.gather(pending, return_exceptions=True)

                self.assertIs(result, connect_error)
                self.assertEqual(client.events, ["disconnect", "disconnect"])
                expected = [client._backend]
                if initial_backend is not None:
                    expected.insert(0, initial_backend)
                self.assertEqual([call.args[0] for call in classify.call_args_list], expected)
                self.assertIsNone(transport._owner)

    async def test_disconnect_after_confirmed_proxy_loss_releases_client(self):
        await self.check_confirmed_proxy_loss(ConnectionNotEstablishedAPIError, None)

    async def test_generic_api_error_releases_client_if_proxy_api_is_down(self):
        await self.check_confirmed_proxy_loss(APIConnectionError, False)

    async def check_confirmed_proxy_loss(self, error_type, api_connected):
        async def failed_disconnect():
            raise RuntimeError("BLE wrapper") from error_type()

        client = self.t._client
        client.is_connected = False
        client._backend.is_connected = False
        if api_connected is not None:
            client._backend._client = SimpleNamespace(is_connected=api_connected)
        client._connected_scanner = None
        with mock_api_errors():
            with patch.object(client, "disconnect", failed_disconnect):
                await self.ch.close()
        self.assertIsNone(self.t._owner)
        await self.ch.connect(lambda status: None)
        self.assertIsNot(self.t._client, client)

    async def test_proxy_error_during_disconnect_keeps_uncertain_client(self):
        client = self.t._client
        client._backend.is_connected = True
        async def failed_disconnect():
            client.is_connected = False
            client._backend.is_connected = False
            raise RuntimeError("BLE wrapper") from ConnectionNotEstablishedAPIError()

        with mock_api_errors():
            with patch.object(client, "disconnect", failed_disconnect):
                with self.assertRaisesRegex(RuntimeError, "BLE wrapper"):
                    await self.ch.close()
        self.assertIs(self.t._owner.client, client)
        self.assertIsNone(self.t._client)
        await self.t.disconnect()

    async def test_generic_api_error_keeps_client_if_proxy_api_is_still_up(self):
        async def failed_disconnect():
            raise RuntimeError("BLE wrapper") from APIConnectionError()

        client = self.t._client
        client.is_connected = False
        client._backend.is_connected = False
        client._backend._client = SimpleNamespace(is_connected=True)
        with mock_api_errors(), patch.object(client, "disconnect", failed_disconnect):
            with self.assertRaisesRegex(RuntimeError, "BLE wrapper"):
                await self.ch.close()
        self.assertIs(self.t._owner.client, client)
        self.assertIsNone(self.t._client)
        await self.t.disconnect()

    async def test_subscribe_notify_and_stop(self):
        packets = []
        await self.ch.execute(GattOperation(OperationKind.ENABLE_NOTIFY, NOTIFY_UUID),
                              packets.append)
        callback = self.t._client._backend.callback
        callback(0x12, b'\x80' + b'\x00' * 19)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(packets, [b'\x80' + b'\x00' * 19])
        self.assertIn(0x12, self.t._client._backend._notify_cancels)
        await self.ch.execute(GattOperation(OperationKind.DISABLE_NOTIFY, NOTIFY_UUID))
        self.assertEqual(self.t._client.events, [('stop_notify', 0x12)])
        self.assertEqual(self.t._client._backend.events[-2:],
                         [('remove_callback', 0x12), ('stop', 0x12)])
        callback(0x12, b'stale')
        await asyncio.sleep(0)
        self.assertEqual(len(packets), 1)

    async def test_reject_other_backend_without_registration(self):
        self.t._client._backend = object()
        with self.assertRaises(RuntimeError):
            await self.ch.execute(GattOperation(OperationKind.ENABLE_NOTIFY, NOTIFY_UUID),
                                  lambda x: None)

    async def test_cccd_refusal(self):
        self.t._client.notify_char.descriptors.append(
            SimpleNamespace(uuid='00002902-0000-1000-8000-00805f9b34fb'))
        with self.assertRaises(ValueError):
            await self.ch.execute(GattOperation(OperationKind.ENABLE_NOTIFY, NOTIFY_UUID),
                                  lambda x: None)

    async def test_old_callback_does_not_deliver_after_reconnect(self):
        events = []
        await self.ch.execute(GattOperation(OperationKind.ENABLE_NOTIFY, NOTIFY_UUID), events.append)
        callback = self.t._client._backend.callback
        await self.ch.close()
        await self.ch.connect(lambda status: None)
        await self.t.discover_services()
        callback(0x12, b'old')
        await asyncio.sleep(0)
        self.assertEqual(events, [])

    async def test_failed_stop_restores_owned_registration_for_explicit_retry(self):
        backend = self.t._client._backend
        client = self.t._client
        received = []
        await self.t.start_notify(NOTIFY_UUID, received.append)
        original_cleanup = backend._notify_cancels[0x12]
        callback = backend.callback
        original_stop = client.stop_notify
        stops = 0

        async def fail_after_pop(characteristic):
            nonlocal stops
            stops += 1
            backend._notify_cancels.pop(characteristic.handle)
            raise OSError('backend stop failed after removing registration')

        client.stop_notify = fail_after_pop
        with self.assertRaisesRegex(OSError, 'backend stop failed'):
            await self.t.stop_notify(NOTIFY_UUID)
        self.assertEqual(stops, 1)
        self.assertIs(backend._notify_cancels[0x12], original_cleanup)
        self.assertEqual(active_notify_handle(self.t), 0x12)
        callback(0x12, b'old')
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(received, [])  # Epoch invalidated despite stop failure.

        client.stop_notify = original_stop
        await self.t.stop_notify(NOTIFY_UUID)
        self.assertEqual(backend._notify_cancels, {})
        self.assertIsNone(active_notify_handle(self.t))
        self.assertEqual(backend.events[-2:], [('remove_callback', 0x12), ('stop', 0x12)])

    async def test_failed_stop_after_link_loss_leaves_local_removal_to_cleanup(self):
        client = self.t._client
        backend = client._backend
        await self.t.start_notify(NOTIFY_UUID, Mock())
        handle = client.notify_char.handle

        async def fail_after_pop(characteristic):
            backend._notify_cancels.pop(characteristic.handle)
            client.is_connected = False
            client.disconnected_callback(client)
            raise OSError("native stop failed after link loss")

        client.stop_notify = fail_after_pop
        with self.assertRaisesRegex(OSError, "native stop failed"):
            await self.t.stop_notify(NOTIFY_UUID)
        self.assertNotIn(handle, backend._notify_cancels)
        await self.t.disconnect()
        self.assertEqual(backend.events.count(("remove_callback", handle)), 1)
        self.assertNotIn(("stop", handle), backend.events)

    async def test_cancelled_stop_restores_owned_registration_on_live_link(self):
        client = self.t._client
        registry = client._backend._notify_cancels
        await self.t.start_notify(NOTIFY_UUID, Mock())
        cleanup = registry[0x12]
        original_stop = client.stop_notify
        entered = asyncio.Event()

        async def stop(characteristic):
            registry.pop(characteristic.handle)
            entered.set()
            await asyncio.Future()

        client.stop_notify = stop
        task = asyncio.create_task(self.t.stop_notify(NOTIFY_UUID))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(client.is_connected)
            self.assertIs(registry[0x12], cleanup)
            self.assertEqual(active_notify_handle(self.t), 0x12)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            client.stop_notify = original_stop
            await self.t.stop_notify(NOTIFY_UUID)
        self.assertTrue(client.is_connected)
        self.assertEqual(registry, {})
        self.assertIsNone(active_notify_handle(self.t))

    async def test_failed_stop_does_not_overwrite_competing_registration(self):
        backend = self.t._client._backend
        client = self.t._client
        await self.t.start_notify(NOTIFY_UUID, lambda _: None)
        original_stop = client.stop_notify
        calls = []

        async def foreign_stop():
            calls.append("stop")

        def foreign_remove():
            calls.append("remove")

        competitor = (foreign_stop, foreign_remove)

        async def fail_with_replacement(characteristic):
            backend._notify_cancels[characteristic.handle] = competitor
            raise OSError('another backend owner replaced the handle')

        client.stop_notify = fail_with_replacement
        with self.assertRaisesRegex(OSError, 'another backend owner'):
            await self.t.stop_notify(NOTIFY_UUID)
        self.assertIs(backend._notify_cancels[0x12], competitor)
        client.stop_notify = original_stop
        with self.assertRaisesRegex(ConnectionLost, "disconnect required"):
            await self.t.stop_notify(NOTIFY_UUID)
        self.assertIs(backend._notify_cancels[0x12], competitor)
        self.assertEqual(calls, [])
        backend._notify_cancels.clear()

    async def test_missing_registry_entry_requires_disconnect_and_removes_callback(self):
        backend = self.t._client._backend
        await self.t.start_notify(NOTIFY_UUID, lambda _: None)
        backend._notify_cancels.clear()
        with self.assertRaisesRegex(ConnectionLost, "disconnect required"):
            await self.t.stop_notify(NOTIFY_UUID)
        with self.assertRaisesRegex(RuntimeError, "already subscribed"):
            await self.t.start_notify(NOTIFY_UUID, lambda _: None)
        await self.t.disconnect()
        self.assertIn(("remove_callback", 0x12), backend.events)
        self.assertNotIn(("stop", 0x12), backend.events)

    async def test_cannot_subscribe_twice(self):
        await self.ch.execute(GattOperation(OperationKind.ENABLE_NOTIFY, NOTIFY_UUID), lambda x: None)
        with self.assertRaises(RuntimeError):
            await self.t.start_notify(NOTIFY_UUID, lambda x: None)

    async def test_collision_removes_only_new_callback_and_preserves_competitor(self):
        backend = self.t._client._backend
        competitor = object()
        events, packets = [], []
        callbacks = []

        async def subscribe(address, handle, callback, timeout):
            callbacks.append(callback)
            backend._notify_cancels[handle] = competitor
            async def stop():
                events.append('stop')
            def remove_callback():
                events.append('remove_callback')
            return stop, remove_callback

        backend.bluetooth_gatt_start_notify = subscribe
        with self.assertRaisesRegex(RuntimeError, 'registry changed concurrently'):
            await self.t.start_notify(NOTIFY_UUID, packets.append)
        self.assertEqual(events, ['remove_callback'])
        self.assertIs(backend._notify_cancels[0x12], competitor)
        self.assertIsNone(active_notify_handle(self.t))
        callbacks[0](0x12, b'late')
        await asyncio.sleep(0)
        self.assertEqual(packets, [])

    async def test_existing_registration_is_rejected_before_subscribe(self):
        backend = self.t._client._backend
        competitor = object()
        backend._notify_cancels[0x12] = competitor
        with self.assertRaisesRegex(RuntimeError, 'already registered in backend'):
            await self.t.start_notify(NOTIFY_UUID, lambda _: None)
        self.assertEqual(backend.events, [])
        self.assertIs(backend._notify_cancels[0x12], competitor)

    async def test_collision_allows_new_subscription_after_competitor_is_removed(self):
        backend = self.t._client._backend
        original = backend.bluetooth_gatt_start_notify

        async def subscribe(address, handle, callback, timeout):
            result = await original(address, handle, callback, timeout)
            backend._notify_cancels[handle] = object()
            return result

        backend.bluetooth_gatt_start_notify = subscribe
        with self.assertRaisesRegex(RuntimeError, 'registry changed concurrently'):
            await self.t.start_notify(NOTIFY_UUID, lambda _: None)
        backend._notify_cancels.clear()
        backend.bluetooth_gatt_start_notify = original
        await self.t.start_notify(NOTIFY_UUID, lambda _: None)
        await self.t.stop_notify(NOTIFY_UUID)
        self.assertNotIn(0x12, backend._notify_cancels)
