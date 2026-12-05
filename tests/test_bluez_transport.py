import asyncio
import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from awox import AwoXMeshSession, BleakGattTransport, Credentials, ESPHomeNoCCCDTransport
from awox.frames import COMMAND_UUID, NOTIFY_UUID, SERVICE_UUID
from awox.transport import CCCD_UUID, CommunicationError, ConnectionLost, MissingCharacteristic

ADDRESS = "A4:C1:38:00:00:01"
PATH = "/org/bluez/hci3/dev_A4_C1_38_00_00_01"


class BlueZBackend:
    pass


class ESPHomeBackend:
    pass


class BleakTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.notify = SimpleNamespace(
            uuid=NOTIFY_UUID, properties=["notify"], handle=17,
            descriptors=[SimpleNamespace(uuid=CCCD_UUID, handle=19)],
        )
        self.backend = BlueZBackend()
        self.backend.disconnect = AsyncMock()
        self.backend._device_path = PATH
        command = SimpleNamespace(uuid=COMMAND_UUID, obj=(PATH + "/char0014",))
        self.client = SimpleNamespace(
            _backend=self.backend, is_connected=True,
            services=[SimpleNamespace(uuid=SERVICE_UUID, characteristics=[command, self.notify])],
            connect=AsyncMock(), disconnect=AsyncMock(), start_notify=AsyncMock(),
            stop_notify=AsyncMock(), read_gatt_descriptor=AsyncMock(return_value=b"Status"),
            write_gatt_char=AsyncMock(),
        )
        self.monitor = Mock(error=None, value_handle=18)
        self.monitor.select_adapter = AsyncMock()
        self.monitor.activation_seen.wait = AsyncMock()
        self.device = SimpleNamespace(address=ADDRESS)
        self.factory = Mock(return_value=self.client)
        self.transport = BleakGattTransport(
            self.device, client_factory=self.factory, esphome_backend_type=ESPHomeBackend,
        )
        self.transport._bluez._bluez_backend_type = BlueZBackend
        patcher = patch("awox.bluez_transport.HciMonitor", return_value=self.monitor)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.preflight = patch.object(
            self.transport._bluez, "check_before_connect", new_callable=AsyncMock
        )
        self.preflight.start()
        self.addCleanup(self.preflight.stop)
        await self.transport.connect(Mock())
        await self.transport.discover_services()
        self.addAsyncCleanup(self.transport.disconnect)

    async def test_bluez_only_defers_disconnect_while_bleak_connects(self):
        disconnected = Mock()

        async def connect():
            callback = self.factory.call_args.kwargs["disconnected_callback"]
            self.client.is_connected = False
            callback(self.client)
            disconnected.assert_not_called()
            self.client.is_connected = True

        self.client.connect.side_effect = connect
        await self.transport.connect(disconnected)
        self.assertIs(self.transport._bluez._monitor, self.monitor)
        self.client.is_connected = False
        self.factory.call_args.kwargs["disconnected_callback"](self.client)
        disconnected.assert_called_once_with(0)
        self.assertIsNone(self.transport._bluez._monitor)

    async def test_pending_connect_rejection_preserves_bluez_monitor(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def stalled_connect():
            started.set()
            await release.wait()

        self.client.connect.side_effect = stalled_connect
        pending = asyncio.create_task(self.transport.connect(Mock()))
        try:
            await asyncio.wait_for(started.wait(), 1)
            self.monitor.close.reset_mock()
            with self.assertRaisesRegex(ConnectionLost, "attempt is still pending"):
                await self.transport.connect(Mock())
            self.monitor.close.assert_not_called()
            self.assertIs(self.transport._bluez._monitor, self.monitor)
        finally:
            release.set()
            await pending

    async def assert_late_connect_is_closed(self, backend):
        await self.transport.disconnect()
        self.client.is_connected = False
        self.client._backend = backend
        self.client.disconnect.reset_mock()
        connect_started, complete_connect = asyncio.Event(), asyncio.Event()
        link_closed, complete_disconnect = asyncio.Event(), asyncio.Event()

        async def late_connect():
            connect_started.set()
            await complete_connect.wait()
            self.client.is_connected = True

        async def disconnect():
            self.client.is_connected = False
            link_closed.set()
            await complete_disconnect.wait()

        self.client.connect.side_effect = late_connect
        self.client.disconnect.side_effect = disconnect
        connecting = asyncio.create_task(self.transport.connect(Mock()))
        closing = None
        try:
            await asyncio.wait_for(connect_started.wait(), 1)
            closing = asyncio.create_task(self.transport.disconnect())
            await asyncio.wait_for(link_closed.wait(), 1)
            self.assertFalse(self.client.is_connected)

            complete_connect.set()
            # Let the late connection reopen the link while the first
            # disconnect still holds the cleanup lock.
            await asyncio.sleep(0)
            self.assertTrue(self.client.is_connected)
        finally:
            complete_connect.set()
            complete_disconnect.set()
            tasks = [connecting] if closing is None else [connecting, closing]
            results = await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True), 1
            )

        self.assertIsInstance(results[0], ConnectionLost)
        self.assertIsNone(results[1])
        self.assertEqual(self.client.disconnect.await_count, 2)
        self.assertFalse(self.client.is_connected)
        self.assertIsNone(self.transport._owner)

    async def test_late_bluez_connect_is_closed_after_inflight_disconnect(self):
        await self.assert_late_connect_is_closed(self.backend)

    async def test_late_esphome_connect_is_closed_after_inflight_disconnect(self):
        await self.assert_late_connect_is_closed(ESPHomeBackend())

    async def test_session_cleans_partially_connected_client_after_late_error(self):
        await self.transport.disconnect()
        for backend_type in (BlueZBackend, ESPHomeBackend):
            for error in (OSError("late link failure"), asyncio.CancelledError()):
                with self.subTest(backend=backend_type.__name__, error=type(error).__name__):
                    release, closed = asyncio.Event(), asyncio.Event()
                    self.client._backend = backend_type()
                    self.client.is_connected = False
                    self.client.disconnect.reset_mock()

                    async def connect():
                        while not release.is_set():
                            try:
                                await release.wait()
                            except asyncio.CancelledError:
                                continue
                        self.client.is_connected = True
                        raise error

                    async def disconnect():
                        self.client.is_connected = False
                        closed.set()

                    self.client.connect.side_effect = connect
                    self.client.disconnect.side_effect = disconnect
                    session = AwoXMeshSession(lambda: self.transport, Credentials("test", "test"))
                    try:
                        with self.assertRaises(asyncio.TimeoutError):
                            await session.connect(timeout=.03)
                        await asyncio.wait_for(closed.wait(), 1)
                        self.assertIs(self.transport._owner.client, self.client)
                        self.assertIsNone(self.transport._client)
                    finally:
                        release.set()
                        await asyncio.wait_for(session.disconnect(wait_for_cleanup=True), 1)
                    self.assertFalse(self.client.is_connected)
                    self.assertEqual(self.client.disconnect.await_count, 2)
                    self.assertIsNone(self.transport._owner)

    async def test_cancelled_backend_cleanup_preserves_connect_error(self):
        for backend_type in (BlueZBackend, ESPHomeBackend):
            with self.subTest(backend=backend_type.__name__):
                await self.transport.disconnect()
                self.client._backend = backend_type()
                self.client.is_connected = False
                started, release = asyncio.Event(), asyncio.Event()
                closes = 0

                async def connect():
                    started.set()
                    await release.wait()
                    self.client.is_connected = True
                    raise OSError("primary connect error")

                async def disconnect():
                    nonlocal closes
                    closes += 1
                    if closes == 2:
                        raise asyncio.CancelledError("backend cancelled its cleanup")
                    self.client.is_connected = False

                self.client.connect.side_effect = connect
                self.client.disconnect.side_effect = disconnect
                pending = asyncio.create_task(self.transport.connect(Mock()))
                try:
                    await asyncio.wait_for(started.wait(), 1)
                    await self.transport.disconnect()
                    release.set()
                    with self.assertRaisesRegex(OSError, "primary connect error"):
                        await asyncio.wait_for(pending, 1)
                    self.assertTrue(self.client.is_connected)
                    self.assertIs(self.transport._owner.client, self.client)
                    self.assertIsNone(self.transport._client)
                finally:
                    release.set()
                    await asyncio.gather(pending, return_exceptions=True)
                    await self.transport.disconnect()
                self.assertEqual(closes, 3)
                self.assertFalse(self.client.is_connected)
                self.assertIsNone(self.transport._owner)

    async def test_bluez_connect_failure_still_propagates(self):
        disconnected = Mock()

        async def connect():
            self.client.is_connected = False
            self.factory.call_args.kwargs["disconnected_callback"](self.client)
            raise RuntimeError("BLE recovery failed")

        self.client.connect.side_effect = connect
        with self.assertRaisesRegex(RuntimeError, "BLE recovery failed"):
            await self.transport.connect(disconnected)
        disconnected.assert_not_called()
        self.assertIsNone(self.transport._bluez._monitor)

    async def test_esphome_disconnect_during_connect_is_forwarded(self):
        self.client._backend = ESPHomeBackend()
        disconnected = Mock()

        async def connect():
            self.factory.call_args.kwargs["disconnected_callback"](self.client)
            disconnected.assert_called_once_with(0)

        self.client.connect.side_effect = connect
        with self.assertRaises(ConnectionLost):
            await self.transport.connect(disconnected)
        disconnected.assert_called_once_with(0)
        self.backend.disconnect.assert_awaited_once()
        self.assertIsNone(self.transport._client)
        self.assertIsNone(self.transport._owner)

    async def test_open_bluez_link_is_refused_before_login_or_cleanup(self):
        from awox import AwoXMeshSession, Credentials

        await self.transport.disconnect()
        self.preflight.stop()
        self.client.connect.reset_mock()
        self.client.disconnect.reset_mock()
        self.client.is_connected = False
        manager = SimpleNamespace(_get_device_property=Mock(return_value=True))
        package = ModuleType("bleak.backends.bluezdbus.manager")
        package.get_global_bluez_manager = AsyncMock(return_value=manager)
        with patch.dict(sys.modules, {package.__name__: package}):
            mesh = AwoXMeshSession(
                lambda: self.transport, Credentials("test", "test"), {1: ADDRESS}
            )
            with self.assertRaisesRegex(CommunicationError, "existing BlueZ BLE connection"):
                await mesh.connect()
            await mesh.disconnect(wait_for_cleanup=True)
        manager._get_device_property.assert_called_once_with(PATH, "org.bluez.Device1", "Connected")
        self.client.connect.assert_not_awaited()
        self.client.disconnect.assert_not_awaited()
        self.client.write_gatt_char.assert_not_awaited()

    def _defer_backend(self, backend):
        self.client._backend = None
        try:
            from habluetooth.wrappers import HaBleakClientWrapper
        except ImportError:
            module = ModuleType("habluetooth.wrappers")
            module.device_source = lambda device: device.details.get("source")
            patcher = patch.dict(sys.modules, {module.__name__: module})
            patcher.start()
            self.addCleanup(patcher.stop)
            HaBleakClientWrapper = None

        remote = isinstance(backend, ESPHomeBackend)
        details = {"path": PATH, "source": "proxy"} if remote else {"path": PATH}
        device = SimpleNamespace(details=details)
        scanner = SimpleNamespace(connector=SimpleNamespace(
            can_connect=lambda: True, client=ESPHomeBackend,
        ))
        self.allocate_slot = Mock(return_value=True)
        manager = SimpleNamespace(async_allocate_connection_slot=self.allocate_slot)

        def select(manager, scanner, device):
            if HaBleakClientWrapper is not None:
                with patch("habluetooth.wrappers.get_platform_client_backend_type",
                           return_value=(BlueZBackend, "bluez")):
                    return HaBleakClientWrapper._async_get_backend_for_ble_device(
                        self.client, manager, scanner, device
                    )
            if not device.details.get("source") and not manager.async_allocate_connection_slot(device):
                return None
            return SimpleNamespace(client=type(backend))

        selector = Mock(side_effect=select)
        self.client._async_get_backend_for_ble_device = selector
        backend_connect = Mock()

        async def connect():
            if self.client._async_get_backend_for_ble_device(manager, scanner, device) is None:
                raise RuntimeError("no route")
            self.client._backend = backend
            backend_connect()

        self.client.connect.side_effect = connect
        return selector, backend_connect

    async def test_ha_routing_restores_both_hooks_on_failure_and_cancellation(self):
        from dataclasses import dataclass

        from awox._bluez_routing import capture_ha_backend, connect_deferred

        try:
            from habluetooth.wrappers import device_source
        except ImportError:
            module = ModuleType("habluetooth.wrappers")
            module.device_source = lambda device: device.details.get("source")
            patcher = patch.dict(sys.modules, {module.__name__: module})
            patcher.start()
            self.addCleanup(patcher.stop)

        candidate_name = "_async_get_backend_for_ble_device"
        route_name = "_async_get_best_available_backend_and_device"

        @dataclass
        class Route:
            client: object

        device = SimpleNamespace(details={"source": "proxy"})
        scanner = SimpleNamespace(connector=SimpleNamespace(client=ESPHomeBackend))

        class Client:
            def _async_get_backend_for_ble_device(self, manager, scanner, device):
                return Route(ESPHomeBackend)

            def _async_get_best_available_backend_and_device(self):
                return self._async_get_backend_for_ble_device(None, scanner, device)

            async def connect(self):
                backend = self._async_get_best_available_backend_and_device().client()
                self._backend = None
                self.constructed = backend
                if error is not None:
                    raise error

        for error in (None, OSError("connect failed"), asyncio.CancelledError()):
            for instance_override in (False, True):
                with self.subTest(error=type(error).__name__, instance_override=instance_override):
                    client = Client()
                    names = (candidate_name, route_name)
                    if instance_override:
                        for name in names:
                            setattr(client, name, Mock(wraps=getattr(client, name)))
                    originals = {name: vars(client)[name] for name in names if name in vars(client)}
                    owner = SimpleNamespace(phase="opening")
                    remember, monitor = Mock(), Mock()
                    with patch("awox._bluez_routing._bluez_manager", AsyncMock(return_value=None)):
                        with capture_ha_backend(client, owner, remember):
                            if error is None:
                                await connect_deferred(client, owner, monitor, BlueZBackend)
                            else:
                                with self.assertRaises(type(error)) as raised:
                                    await connect_deferred(client, owner, monitor, BlueZBackend)
                                self.assertIs(raised.exception, error)
                    for name in names:
                        if name in originals:
                            self.assertIs(vars(client)[name], originals[name])
                        else:
                            self.assertNotIn(name, vars(client))
                    remember.assert_called_once_with(owner, client.constructed)
                    monitor.assert_not_called()

    async def test_deferred_esphome_route_is_independent_of_local_bluez(self):
        for state in (OSError("BlueZ unavailable"), {PATH}):
            with self.subTest(state=state):
                await self.transport.disconnect()
                selector, backend_connect = self._defer_backend(ESPHomeBackend())
                self.monitor.start.reset_mock()
                snapshot = AsyncMock()
                if isinstance(state, Exception):
                    snapshot.side_effect = state
                else:
                    snapshot.return_value = SimpleNamespace(
                        _get_device_property=Mock(side_effect=lambda path, *_: path in state)
                    )
                with patch("awox._bluez_routing._bluez_manager", snapshot):
                    await self.transport.connect(Mock())
                backend_connect.assert_called_once()
                self.monitor.start.assert_not_called()
                self.allocate_slot.assert_not_called()
                self.assertIs(self.client._async_get_backend_for_ble_device, selector)

    async def test_late_rejected_ha_route_is_not_disconnected_again(self):
        await self.transport.disconnect()
        self.client.is_connected = False
        self.client.disconnect.reset_mock()
        selector, backend_connect = self._defer_backend(BlueZBackend())
        select_route = self.client.connect.side_effect
        started, release = asyncio.Event(), asyncio.Event()

        async def late_route():
            started.set()
            await release.wait()
            await select_route()

        self.client.connect.side_effect = late_route
        manager = SimpleNamespace(_get_device_property=Mock(return_value=True))
        with patch("awox._bluez_routing._bluez_manager", AsyncMock(return_value=manager)):
            pending = asyncio.create_task(self.transport.connect(Mock()))
            try:
                await asyncio.wait_for(started.wait(), 1)
                await self.transport.disconnect()
                calls_before_rejection = self.client.disconnect.await_count
                release.set()
                with self.assertRaisesRegex(CommunicationError, "existing BlueZ BLE connection"):
                    await asyncio.wait_for(pending, 1)
            finally:
                release.set()
                await asyncio.gather(pending, return_exceptions=True)
        self.client._async_get_backend_for_ble_device.assert_not_called()
        self.assertIs(self.client._async_get_backend_for_ble_device, selector)
        backend_connect.assert_not_called()
        self.allocate_slot.assert_not_called()
        self.assertEqual(self.client.disconnect.await_count, calls_before_rejection)
        self.assertIsNone(self.transport._owner)

    async def test_deferred_bluez_rejects_existing_link_or_unknown_snapshot(self):
        for state, message in (
            ({PATH}, "existing BlueZ BLE connection"),
            (OSError("BlueZ unavailable"), "Cannot verify ownership"),
        ):
            with self.subTest(state=state):
                await self.transport.disconnect()
                self.client.disconnect.reset_mock()
                selector, backend_connect = self._defer_backend(self.backend)
                self.monitor.start.reset_mock()
                snapshot = AsyncMock()
                if isinstance(state, Exception):
                    snapshot.side_effect = state
                else:
                    snapshot.return_value = SimpleNamespace(
                        _get_device_property=Mock(side_effect=lambda path, *_: path in state)
                    )
                with patch("awox._bluez_routing._bluez_manager", snapshot):
                    with self.assertRaisesRegex(CommunicationError, message):
                        await self.transport.connect(Mock())
                self.assertIs(self.client._async_get_backend_for_ble_device, selector)
                backend_connect.assert_not_called()
                self.monitor.start.assert_not_called()
                self.allocate_slot.assert_not_called()
                await self.transport.disconnect()
                self.client.disconnect.assert_not_awaited()
                self.client.write_gatt_char.assert_not_awaited()

    async def test_unknown_bluez_path_is_rejected_before_backend_connect(self):
        await self.transport.disconnect()
        self.preflight.stop()
        self.client.connect.reset_mock()
        self.client.disconnect.reset_mock()
        self.client.is_connected = False
        manager = SimpleNamespace(
            _get_device_property=Mock(side_effect=KeyError("Connected")),
        )

        with patch("awox._bluez_routing._bluez_manager", AsyncMock(return_value=manager)):
            with self.assertRaisesRegex(CommunicationError, "Cannot verify ownership"):
                await self.transport.connect(Mock())
            self.client.connect.assert_not_awaited()
            _, backend_connect = self._defer_backend(self.backend)
            with self.assertRaisesRegex(CommunicationError, "Cannot verify ownership"):
                await self.transport.connect(Mock())

        self.assertEqual(
            manager._get_device_property.call_args_list,
            [unittest.mock.call(PATH, "org.bluez.Device1", "Connected")] * 2,
        )
        backend_connect.assert_not_called()
        self.allocate_slot.assert_not_called()
        await self.transport.disconnect()
        self.client.disconnect.assert_not_awaited()

    async def test_deferred_bluez_connects_when_selected_link_is_free(self):
        await self.transport.disconnect()
        _, backend_connect = self._defer_backend(self.backend)
        def check_path(path, interface, prop):
            self.assertEqual((path, interface, prop), (PATH, "org.bluez.Device1", "Connected"))
            self.allocate_slot.assert_not_called()
            return False

        manager = SimpleNamespace(_get_device_property=Mock(side_effect=check_path))
        self.monitor.start.reset_mock()

        def reserve_slot(device):
            self.monitor.start.assert_called_once()
            return True

        self.allocate_slot.side_effect = reserve_slot
        with patch("awox._bluez_routing._bluez_manager", AsyncMock(return_value=manager)):
            await self.transport.connect(Mock())
        manager._get_device_property.assert_called_once_with(PATH, "org.bluez.Device1", "Connected")
        backend_connect.assert_called_once()
        self.allocate_slot.assert_called_once()

    async def test_stop_during_descriptor_read_allows_new_registration(self):
        import asyncio

        entered, release = asyncio.Event(), asyncio.Event()

        async def read(handle):
            entered.set()
            await release.wait()
            return b"Status"

        self.client.read_gatt_descriptor.side_effect = read
        first = asyncio.create_task(self.transport.start_notify(NOTIFY_UUID, Mock()))
        await entered.wait()
        await self.transport.stop_notify(NOTIFY_UUID)
        release.set()
        from awox.transport import ConnectionLost
        with self.assertRaises(ConnectionLost):
            await first
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        self.monitor.subscribe.assert_called_once()

    async def test_stop_waits_for_late_native_registration(self):
        import asyncio
        from awox.transport import ConnectionLost

        entered, release = asyncio.Event(), asyncio.Event()
        self.client.read_gatt_descriptor.return_value = b"\x00\x00"
        calls = []

        async def start(*args):
            entered.set()
            await release.wait()
            calls.append("start")

        async def stop(*args):
            calls.append("stop")

        self.client.start_notify.side_effect = start
        self.client.stop_notify.side_effect = stop
        start_task = asyncio.create_task(self.transport.start_notify(NOTIFY_UUID, Mock()))
        await entered.wait()
        stop_task = asyncio.create_task(self.transport.stop_notify(NOTIFY_UUID))
        await asyncio.sleep(0)
        self.client.stop_notify.assert_not_awaited()
        release.set()
        with self.assertRaises(ConnectionLost):
            await start_task
        await stop_task
        self.assertEqual(calls, ["start", "stop"])

    async def test_hci_selection_does_not_allow_second_start(self):
        import asyncio

        entered, release = asyncio.Event(), asyncio.Event()

        async def select(adapter):
            entered.set()
            await release.wait()

        self.monitor.select_adapter.side_effect = select
        first = asyncio.create_task(self.transport.start_notify(NOTIFY_UUID, Mock()))
        await entered.wait()
        with self.assertRaisesRegex(RuntimeError, "already subscribed"):
            await self.transport.start_notify(NOTIFY_UUID, Mock())
        release.set()
        await first
        self.monitor.select_adapter.assert_awaited_once()

    async def test_bad_hci_write_uses_common_type_validation(self):
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        with self.assertRaisesRegex(TypeError, "bytes-like"):
            await self.transport.write(NOTIFY_UUID, -1)
        self.client.write_gatt_char.assert_not_awaited()

    async def test_second_stop_does_not_remove_replacement_subscription(self):
        import asyncio

        self.client.read_gatt_descriptor.return_value = b"\x00\x00"
        entered, release = asyncio.Event(), asyncio.Event()
        received = Mock()

        async def stop(char):
            entered.set()
            await release.wait()

        async def replace():
            await self.transport.stop_notify(NOTIFY_UUID)
            await self.transport.start_notify(NOTIFY_UUID, received)

        await self.transport.start_notify(NOTIFY_UUID, Mock())
        self.client.stop_notify.side_effect = stop
        first = asyncio.create_task(replace())
        await entered.wait()
        second = asyncio.create_task(self.transport.stop_notify(NOTIFY_UUID))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(first, second)
        callback = self.client.start_notify.call_args.args[1]
        callback(self.notify, b"fresh")
        received.assert_called_once_with(b"fresh")
        self.client.stop_notify.assert_awaited_once_with(self.notify)

    async def test_cancelled_native_stop_finishes_before_replacement(self):
        import asyncio

        self.client.read_gatt_descriptor.return_value = b"\x00\x00"
        entered, release = asyncio.Event(), asyncio.Event()
        received = Mock()

        async def stop(char):
            entered.set()
            await release.wait()

        await self.transport.start_notify(NOTIFY_UUID, Mock())
        self.client.stop_notify.side_effect = stop
        first = asyncio.create_task(self.transport.stop_notify(NOTIFY_UUID))
        await entered.wait()
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        follow_up = asyncio.create_task(self.transport.stop_notify(NOTIFY_UUID))
        await asyncio.sleep(0)
        with self.assertRaisesRegex(RuntimeError, "already subscribed"):
            await self.transport.start_notify(NOTIFY_UUID, received)
        release.set()
        await follow_up
        await self.transport.start_notify(NOTIFY_UUID, received)
        callback = self.client.start_notify.call_args.args[1]
        callback(self.notify, b"fresh")
        received.assert_called_once_with(b"fresh")
        self.client.stop_notify.assert_awaited_once_with(self.notify)

    async def test_cancelled_native_registration_can_still_be_stopped(self):
        import asyncio

        self.client.read_gatt_descriptor.return_value = b"\x00\x00"
        self.client.start_notify.side_effect = asyncio.CancelledError
        received = Mock()
        with self.assertRaises(asyncio.CancelledError):
            await self.transport.start_notify(NOTIFY_UUID, received)
        callback = self.client.start_notify.call_args.args[1]
        callback(self.notify, b"stale")
        received.assert_not_called()
        await self.transport.stop_notify(NOTIFY_UUID)
        self.client.stop_notify.assert_awaited_once_with(self.notify)

    async def test_cancelled_descriptor_read_can_be_retried(self):
        import asyncio

        self.client.read_gatt_descriptor.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.transport.start_notify(NOTIFY_UUID, Mock())
        self.client.read_gatt_descriptor.side_effect = None
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        self.monitor.subscribe.assert_called_once()

    async def test_failed_hci_subscription_can_be_retried(self):
        self.monitor.subscribe.side_effect = ConnectionError("HCI unavailable")
        with self.assertRaisesRegex(ConnectionError, "HCI unavailable"):
            await self.transport.start_notify(NOTIFY_UUID, Mock())
        self.monitor.subscribe.side_effect = None
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        self.assertEqual(self.monitor.subscribe.call_count, 2)

    async def test_rejected_connect_preserves_current_state(self):
        monitor = self.transport._bluez._monitor
        owner = self.transport._owner
        callback = owner.disconnected
        async with self.transport._cleanup_lock:
            with self.assertRaisesRegex(ConnectionLost, "cleanup is still pending"):
                await self.transport.connect(Mock())
        self.assertIs(self.transport._bluez._monitor, monitor)
        self.assertIs(self.transport._owner, owner)
        self.assertIs(owner.disconnected, callback)
        monitor.close.assert_not_called()

    async def test_direct_hci_activation_snapshots_mutable_write_before_lock(self):
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        for view in (False, True):
            with self.subTest(memoryview=view):
                self.client.write_gatt_char.reset_mock()
                buffer = bytearray(b"\x01")
                data = memoryview(buffer) if view else buffer
                async with self.transport._bluez._activation_lock:
                    pending = asyncio.create_task(self.transport.write(NOTIFY_UUID, data))
                    await asyncio.sleep(0)
                    self.assertFalse(pending.done())
                    self.client.write_gatt_char.assert_not_awaited()
                    buffer[0] = 0
                await pending
                self.client.write_gatt_char.assert_awaited_once_with(
                    self.notify, b"\x01", response=True
                )

    async def test_standard_stop_checks_target_and_invalidates_callback(self):
        for case in ("same target", "new handle", "new path", "missing", "ambiguous", "wrong UUID"):
            with self.subTest(case=case):
                command = self.client.services[0].characteristics[0]
                self.notify.obj = (PATH + "/char0011",)
                self.client.read_gatt_descriptor.return_value = b"\x00\x00"
                received = Mock()
                await self.transport.start_notify(NOTIFY_UUID, received)
                registration = self.transport._notification
                callback = self.client.start_notify.await_args.args[1]
                target = SimpleNamespace(**vars(self.notify))
                if case == "new handle":
                    target.handle += 1
                if case == "new path":
                    target.obj = (PATH + "/char0012",)
                targets = [target]
                if case == "missing":
                    targets = []
                if case == "ambiguous":
                    targets.append(self.notify)
                self.client.services[0].characteristics = [command, *targets]
                await self.transport.discover_services()
                self.client.stop_notify.reset_mock()

                if case == "same target":
                    await self.transport.stop_notify(NOTIFY_UUID)
                    self.client.stop_notify.assert_awaited_once_with(target)
                    self.assertIsNone(self.transport._notification)
                else:
                    error = (ValueError if case == "wrong UUID" else MissingCharacteristic
                             if case in ("missing", "ambiguous") else ConnectionLost)
                    with self.assertRaises(error):
                        await self.transport.stop_notify(COMMAND_UUID if case == "wrong UUID" else NOTIFY_UUID)
                    self.client.stop_notify.assert_not_awaited()
                    self.assertIs(self.transport._notification, registration)
                    self.assertEqual(registration.valid, case == "wrong UUID")

                callback(None, b"packet")
                if case == "wrong UUID":
                    received.assert_called_once_with(b"packet")
                else:
                    received.assert_not_called()

                self.client.services[0].characteristics = [command, self.notify]
                await self.transport.discover_services()
                if self.transport._notification is not None:
                    await self.transport.stop_notify(NOTIFY_UUID)

    async def test_hci_activation_rechecks_target_after_lock(self):
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        command = self.client.services[0].characteristics[0]
        replacement = SimpleNamespace(**vars(self.notify))
        replacement.handle += 1
        async with self.transport._bluez._activation_lock:
            pending = asyncio.create_task(self.transport.write(NOTIFY_UUID, b"\x01"))
            await asyncio.sleep(0)
            self.assertFalse(pending.done())
            self.client.services[0].characteristics = [command, replacement]
            await self.transport.discover_services()

        with self.assertRaisesRegex(ConnectionLost, "notification target changed"):
            await pending
        self.client.write_gatt_char.assert_not_awaited()
        self.assertIsNotNone(self.transport._notification)

        self.client.services[0].characteristics = [command, self.notify]
        await self.transport.discover_services()
        with self.assertRaisesRegex(ConnectionLost, "subscription changed"):
            await self.transport.write(NOTIFY_UUID, b"\x01")
        self.client.write_gatt_char.assert_not_awaited()

    async def test_bluez_start_rejects_target_changed_during_setup(self):
        for phase in ("descriptor", "native start", "adapter selection"):
            with self.subTest(phase=phase):
                services = self.client.services[0].characteristics
                replacement = SimpleNamespace(**vars(self.notify))
                replacement.handle += 1

                async def change_target(*args):
                    self.client.services[0].characteristics = [services[0], replacement]
                    await self.transport.discover_services()
                    return b"\x00\x00" if phase == "descriptor" else None

                self.client.read_gatt_descriptor.return_value = (
                    b"Status" if phase == "adapter selection" else b"\x00\x00"
                )
                step = {
                    "descriptor": self.client.read_gatt_descriptor,
                    "native start": self.client.start_notify,
                    "adapter selection": self.monitor.select_adapter,
                }[phase]
                self.client.start_notify.reset_mock()
                self.monitor.subscribe.reset_mock()
                step.side_effect = change_target
                try:
                    with self.assertRaisesRegex(ConnectionLost, "notification target changed"):
                        await self.transport.start_notify(NOTIFY_UUID, Mock())
                    self.monitor.subscribe.assert_not_called()
                    if phase == "native start":
                        self.client.start_notify.assert_awaited_once()
                        self.assertFalse(self.transport._notification.valid)
                    else:
                        self.client.start_notify.assert_not_awaited()
                        self.assertIsNone(self.transport._notification)
                finally:
                    step.side_effect = None
                    self.client.services[0].characteristics = services
                    await self.transport.discover_services()
                    await self.transport.stop_notify(NOTIFY_UUID)

    async def test_standard_activation_accepts_same_target_then_rejects_new_handle(self):
        self.client.read_gatt_descriptor.return_value = b"\x00\x00"
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        command = self.client.services[0].characteristics[0]
        replacement = SimpleNamespace(**vars(self.notify))
        self.client.services[0].characteristics = [command, replacement]
        await self.transport.discover_services()
        await self.transport.write(NOTIFY_UUID, b"\x01")
        self.client.write_gatt_char.assert_awaited_once_with(replacement, b"\x01", response=True)
        self.client.write_gatt_char.reset_mock()

        replacement.handle += 1
        await self.transport.discover_services()
        with self.assertRaisesRegex(ConnectionLost, "notification target changed"):
            await self.transport.write(NOTIFY_UUID, b"\x01")
        self.client.write_gatt_char.assert_not_awaited()

    async def test_hci_activation_rechecks_target_after_write_and_monitor_wait(self):
        for phase in ("write", "monitor"):
            with self.subTest(phase=phase):
                services = self.client.services[0].characteristics
                await self.transport.start_notify(NOTIFY_UUID, Mock())
                self.monitor.value_handle = None
                replacement = SimpleNamespace(**vars(self.notify))
                replacement.handle += 1

                async def change_target(*args, **kwargs):
                    self.client.services[0].characteristics = [services[0], replacement]
                    await self.transport.discover_services()
                    self.monitor.value_handle = 18

                step = (self.client.write_gatt_char if phase == "write"
                        else self.monitor.activation_seen.wait)
                step.side_effect = change_target
                self.client.write_gatt_char.reset_mock()
                try:
                    with self.assertRaisesRegex(ConnectionLost, "notification target changed"):
                        await self.transport.write(NOTIFY_UUID, b"\x01")
                    self.client.write_gatt_char.assert_awaited_once_with(self.notify, b"\x01", response=True)
                finally:
                    step.side_effect = None
                    self.client.services[0].characteristics = services
                    await self.transport.discover_services()
                    await self.transport.stop_notify(NOTIFY_UUID)

    async def test_old_activation_cannot_use_new_subscription_result(self):
        entered, release = asyncio.Event(), asyncio.Event()
        self.monitor.activation_seen = asyncio.Event()

        async def first_write(*args, **kwargs):
            entered.set()
            await release.wait()

        self.client.write_gatt_char.side_effect = first_write
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        self.monitor.value_handle = None
        old = asyncio.create_task(self.transport.write(NOTIFY_UUID, b"\x01"))
        await entered.wait()
        await self.transport.stop_notify(NOTIFY_UUID)
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        release.set()
        with self.assertRaisesRegex(ConnectionLost, "subscription changed"):
            await old

        async def observed(*args, **kwargs):
            self.assertTrue(self.monitor.activation_pending)
            self.monitor.value_handle = 18
            self.monitor.activation_seen.set()

        self.client.write_gatt_char.side_effect = observed
        await self.transport.write(NOTIFY_UUID, b"\x01")
        self.monitor.activation_seen.clear()
        self.client.write_gatt_char.side_effect = None
        await asyncio.wait_for(self.transport.write(NOTIFY_UUID, b"\x01"), 0.1)

    async def test_native_bluez_delivers_notifications_during_registration(self):
        self.client.read_gatt_descriptor.return_value = b"CCCD"
        received = Mock()

        async def start(characteristic, callback):
            callback(characteristic, b"early")
            received.assert_called_once_with(b"early")

        self.client.start_notify.side_effect = start
        await self.transport.start_notify(NOTIFY_UUID, received)
        received.assert_called_once_with(b"early")

    async def test_non_callable_callback_is_rejected_before_io(self):
        with self.assertRaisesRegex(TypeError, "callback must be callable"):
            await self.transport.start_notify(NOTIFY_UUID, None)
        self.client.read_gatt_descriptor.assert_not_awaited()
        self.monitor.subscribe.assert_not_called()

    async def test_callback_exception_keeps_hci_subscription(self):
        callback = Mock(side_effect=[RuntimeError("application error"), None])
        await self.transport.start_notify(NOTIFY_UUID, callback)
        receive = self.monitor.subscribe.call_args.args[1]
        with self.assertLogs("awox.bluez_transport", level="ERROR"):
            receive(b"first")
        receive(b"second")
        self.assertEqual(callback.call_count, 2)
        self.monitor.close.assert_not_called()

    async def test_disconnect_drains_abandoned_native_start_and_stop(self):
        for operation in ("start", "stop"):
            with self.subTest(operation=operation):
                if not self.transport._client:
                    await self.transport.connect(Mock())
                    await self.transport.discover_services()
                self.client.read_gatt_descriptor.return_value = b"\x00\x00"
                entered, finished = asyncio.Event(), asyncio.Event()

                async def wait(*args):
                    entered.set()
                    try:
                        await asyncio.Future()
                    finally:
                        self.assertTrue(self.client.disconnect.await_count)
                        finished.set()

                if operation == "start":
                    self.client.start_notify.side_effect = wait
                    work = self.transport.start_notify(NOTIFY_UUID, Mock())
                else:
                    await self.transport.start_notify(NOTIFY_UUID, Mock())
                    self.client.stop_notify.side_effect = wait
                    work = self.transport.stop_notify(NOTIFY_UUID)
                self.client.disconnect.reset_mock()
                task = asyncio.create_task(work)
                await entered.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                await self.transport.disconnect()
                self.assertTrue(finished.is_set())
                self.assertIsNone(self.transport._owner)
                self.client.start_notify.side_effect = None

    async def test_hci_loss_uses_common_owner_and_callback_path(self):
        from awox._hci_monitor import HciMonitor as RealMonitor

        real = RealMonitor(ADDRESS)
        real.handle = 7
        real.select_adapter = AsyncMock()
        real.close = Mock(wraps=real.close)
        self.transport._bluez._close_monitor()
        self.transport._bluez._monitor = real
        owner = self.transport._owner
        callback = Mock(side_effect=RuntimeError("application failure"))
        owner.disconnected = callback
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        with self.assertLogs("awox._bleak_client", level="ERROR"):
            real._fail(OSError("monitor failure"))
        callback.assert_called_once_with(0)
        real.close.assert_called_once()
        self.assertIs(self.transport._owner, owner)
        self.assertIsNone(self.transport._client)
        self.assertTrue(self.client.is_connected)
        with self.assertRaises(ConnectionLost):
            await self.transport.write(COMMAND_UUID, b"test")
        self.factory.call_args.kwargs["disconnected_callback"](self.client)
        callback.assert_called_once_with(0)
        await self.transport.disconnect()
        self.assertIsNone(self.transport._owner)
        real.close.assert_called_once()

    async def test_overlapping_native_start_stop_cancelled_only_once(self):
        self.client.read_gatt_descriptor.return_value = b"\x00\x00"
        entered, cancelled, release = (asyncio.Event() for _ in range(3))
        cancellations = 0

        async def start(*args):
            nonlocal cancellations
            entered.set()
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    cancellations += 1
                    cancelled.set()

        self.client.start_notify.side_effect = start
        starting = asyncio.create_task(self.transport.start_notify(NOTIFY_UUID, Mock()))
        stopping = first = second = None
        try:
            await asyncio.wait_for(entered.wait(), 1)
            stopping = asyncio.create_task(self.transport.stop_notify(NOTIFY_UUID))
            for _ in range(20):
                if len(self.transport._owner.native_tasks) == 2:
                    break
                await asyncio.sleep(0)
            self.assertEqual(len(self.transport._owner.native_tasks), 2)
            first = asyncio.create_task(self.transport.disconnect())
            await asyncio.wait_for(cancelled.wait(), 1)
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            second = asyncio.create_task(self.transport.disconnect())
            for _ in range(10):
                await asyncio.sleep(0)
            self.assertEqual(cancellations, 1)
            self.assertFalse(second.done())
            release.set()
            await asyncio.wait_for(second, 1)
            self.assertIsNone(self.transport._owner)
        finally:
            release.set()
            await asyncio.gather(*(t for t in (starting, stopping, first, second)
                                   if t is not None), return_exceptions=True)

    async def _hold_native_cleanup(self):
        started, cancelling, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def pending():
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelling.set()
                await release.wait()

        native = self.transport._bluez._track_native_task(self.transport._owner, pending)

        async def finish():
            release.set()
            await asyncio.gather(native, return_exceptions=True)

        self.addAsyncCleanup(finish)
        await started.wait()
        disconnect = asyncio.create_task(self.transport.disconnect())

        async def settle_disconnect():
            release.set()
            await asyncio.gather(disconnect, return_exceptions=True)

        self.addAsyncCleanup(settle_disconnect)
        await cancelling.wait()
        return disconnect, native, release

    async def test_native_drain_blocks_connect_and_second_disconnect(self):
        first, native, release = await self._hold_native_cleanup()
        with self.assertRaisesRegex(ConnectionLost, "cleanup is still pending"):
            await self.transport.connect(Mock())

        second = asyncio.create_task(self.transport.disconnect())
        try:
            await asyncio.sleep(0)
            self.assertFalse(second.done())
            self.assertIs(self.transport._owner.client, self.client)
            self.assertIsNone(self.transport._client)
        finally:
            release.set()
            await asyncio.gather(first, second)
        self.assertTrue(native.done())
        self.client.disconnect.assert_awaited_once()
        self.assertIsNone(self.transport._owner)

    async def test_cancelled_native_drain_keeps_client_for_retry(self):
        first, native, release = await self._hold_native_cleanup()
        second = asyncio.create_task(self.transport.disconnect())
        try:
            await asyncio.sleep(0)
            second.cancel()
            await asyncio.gather(second, return_exceptions=True)
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            self.assertFalse(native.done())
            self.assertIs(self.transport._owner.client, self.client)
            self.assertIsNone(self.transport._client)
        finally:
            release.set()
            await asyncio.gather(first, second, native, return_exceptions=True)
        await self.transport.disconnect()
        self.assertIsNone(self.transport._owner)

    async def test_native_drain_timeout_keeps_client_for_retry(self):
        first, native, release = await self._hold_native_cleanup()
        try:
            with self.assertRaisesRegex(asyncio.TimeoutError, "notification cleanup"):
                await first
            self.assertFalse(native.done())
            self.assertIs(self.transport._owner.client, self.client)
            self.assertIsNone(self.transport._client)
        finally:
            release.set()
            await asyncio.gather(first, native, return_exceptions=True)
        await self.transport.disconnect()
        self.assertIsNone(self.transport._owner)

    async def test_retry_native_drain_does_not_repeat_physical_disconnect(self):
        first, native, release = await self._hold_native_cleanup()
        try:
            with self.assertRaisesRegex(asyncio.TimeoutError, "notification cleanup"):
                await first
            self.client.disconnect.assert_awaited_once()
            self.client.disconnect.side_effect = OSError("duplicate physical close")
            release.set()
            await native
            await self.transport.disconnect()
            self.client.disconnect.assert_awaited_once()
            self.assertIsNone(self.transport._owner)
        finally:
            release.set()
            self.client.disconnect.side_effect = None

    async def test_reconnect_closes_old_ble_client_if_monitor_cleanup_fails(self):
        self.monitor.close.side_effect = RuntimeError("monitor teardown failed")
        self.factory.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "monitor teardown failed"):
            await self.transport.connect(Mock())
        self.factory.assert_not_called()
        self.client.disconnect.assert_awaited_once()
        self.assertIsNone(self.transport._client)
        self.assertIsNone(self.transport._owner)

    async def test_monitor_cleanup_failure_closes_new_esphome_client(self):
        await self.transport.disconnect()
        self.client.disconnect.reset_mock()
        self.client.connect.reset_mock()
        self._defer_backend(ESPHomeBackend())
        connect_remote = self.client.connect.side_effect
        self.monitor.start.reset_mock()
        self.monitor.close.side_effect = RuntimeError("monitor teardown failed")

        async def connect_after_local_slot_refusal():
            manager = SimpleNamespace(async_allocate_connection_slot=Mock(return_value=False))
            device = SimpleNamespace(details={"path": PATH})
            route = self.client._async_get_backend_for_ble_device(manager, None, device)
            self.assertIsNone(route)
            self.monitor.start.assert_called_once()
            manager.async_allocate_connection_slot.assert_called_once_with(device)
            await connect_remote()

        self.client.connect.side_effect = connect_after_local_slot_refusal
        manager = SimpleNamespace(_get_device_property=Mock(return_value=False))
        with patch("awox._bluez_routing._bluez_manager", AsyncMock(return_value=manager)):
            with self.assertRaisesRegex(RuntimeError, "monitor teardown failed"):
                await self.transport.connect(Mock())

        self.client.connect.assert_awaited_once()
        self.client.disconnect.assert_awaited_once()
        self.assertIsNone(self.transport._client)
        self.assertIsNone(self.transport._owner)

    async def test_operation_locks_only_allocated_for_active_bluez_route(self):
        await self.transport.disconnect()
        self.client._backend = ESPHomeBackend()
        # Patch only the module's asyncio reference, not the global Lock class.
        async_api = Mock(wraps=asyncio)
        with patch("awox.bluez_transport.asyncio", async_api):
            t = BleakGattTransport(
                self.device, client_factory=self.factory,
                esphome_backend_type=ESPHomeBackend,
            )
            t._bluez._bluez_backend_type = BlueZBackend
            async_api.Lock.assert_not_called()
            with patch.object(t._bluez, "check_before_connect", AsyncMock()):
                try:
                    await t.connect(Mock())
                    await t.disconnect()
                    async_api.Lock.assert_not_called()
                    self.client._backend = self.backend
                    await t.connect(Mock())
                    self.assertEqual(async_api.Lock.call_count, 2)
                    old_locks = (t._bluez._activation_lock, t._bluez._stop_lock)
                    self.assertIsNot(*old_locks)
                    await t.disconnect()
                    await t.connect(Mock())
                    self.assertEqual(async_api.Lock.call_count, 4)
                    self.assertIsNot(t._bluez._activation_lock, old_locks[0])
                    self.assertIsNot(t._bluez._stop_lock, old_locks[1])
                finally:
                    await t.disconnect()

    async def test_fixed_esphome_backend_is_classified_once(self):
        await self.transport.disconnect()
        backend = self.client._backend = ESPHomeBackend()
        with patch.object(self.transport, "_select_support", wraps=self.transport._select_support) as classify:
            await self.transport.connect(Mock())
        classify.assert_called_once_with(backend)
        self.assertIs(self.transport._owner.support, self.transport._esphome)

    async def test_replacement_backend_and_support_are_retained_even_on_connect_failure(self):
        for failure in (False, True):
            with self.subTest(failure=failure):
                await self.transport.disconnect()
                self.client._backend = ESPHomeBackend()

                async def replace_backend():
                    self.client._backend = self.backend
                    if failure:
                        raise RuntimeError("connect failed")

                self.client.connect.side_effect = replace_backend
                if failure:
                    with self.assertRaisesRegex(RuntimeError, "connect failed"):
                        await self.transport.connect(Mock())
                else:
                    await self.transport.connect(Mock())
                self.assertIs(self.transport._owner.backend, self.backend)
                self.assertIs(self.transport._owner.support, self.transport._bluez)

    async def test_successful_connect_cannot_publish_discarded_backend(self):
        await self.transport.disconnect()
        backend = self.client._backend = ESPHomeBackend()
        backend.disconnect = AsyncMock()

        async def discard_backend():
            self.client._backend = None

        self.client.connect.side_effect = discard_backend
        with self.assertRaisesRegex(ConnectionLost, "BLE backend changed"):
            await self.transport.connect(Mock())
        backend.disconnect.assert_awaited_once()
        self.assertIsNone(self.transport._client)
        self.assertIsNone(self.transport._owner)

    async def test_selected_esphome_needs_no_hci_monitor(self):
        await self.transport.disconnect()
        self.client._backend = ESPHomeBackend()
        with patch("awox.bluez_transport.HciMonitor") as monitor:
            await self.transport.connect(Mock())
            await self.transport.disconnect()
        monitor.assert_not_called()

    async def test_hci_and_bluez_report_link_loss_only_once(self):
        disconnected = Mock()
        await self.transport.connect(disconnected)
        await self.transport.discover_services()
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        hci_lost = self.monitor.subscribe.call_args.args[2]
        bluez_lost = self.factory.call_args.kwargs["disconnected_callback"]
        hci_lost()
        bluez_lost(self.client)
        disconnected.assert_called_once_with(0)

    async def test_direct_bluez_preflight_timeout_does_not_open_or_close_client(self):
        await self.transport.disconnect()
        self.preflight.stop()
        self.client.is_connected = False
        self.client.connect.reset_mock()
        self.client.disconnect.reset_mock()
        self.monitor.start.reset_mock()
        cancelled = asyncio.Event()

        async def stalled(path):
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        with patch("awox._bluez_routing._direct_bluez_link_state", side_effect=stalled):
            task = asyncio.create_task(self.transport.connect(Mock()))
            try:
                done, _ = await asyncio.wait({task}, timeout=3)
                self.assertIn(task, done)
                with self.assertRaises(asyncio.TimeoutError):
                    await task
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(cancelled.is_set())
        self.monitor.start.assert_not_called()
        self.client.connect.assert_not_awaited()
        self.client.disconnect.assert_not_awaited()
        self.assertIsNone(self.transport._owner)

    async def test_missing_native_session_can_be_registered_again(self):
        self.client.read_gatt_descriptor.return_value = b"\x00\x00"
        self.client.start_notify.side_effect = RuntimeError("native registration failed")
        with self.assertRaisesRegex(RuntimeError, "registration failed"):
            await self.transport.start_notify(NOTIFY_UUID, Mock())
        missing = RuntimeError("No notify session started")
        missing.dbus_error = "org.bluez.Error.Failed"
        missing.dbus_error_details = "No notify session started"
        self.client.stop_notify.side_effect = missing
        await self.transport.stop_notify(NOTIFY_UUID)
        self.client.start_notify.side_effect = None
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        self.assertEqual(self.client.start_notify.await_count, 2)

    async def test_rejected_local_candidate_does_not_mask_esphome_failure(self):
        await self.transport.disconnect()
        self.client.disconnect.reset_mock()
        self._defer_backend(ESPHomeBackend())
        remote = SimpleNamespace(details={"source": "proxy"})
        local = SimpleNamespace(details={"path": PATH})
        scanner = SimpleNamespace(connector=SimpleNamespace(
            can_connect=lambda: True, client=ESPHomeBackend,
        ))
        manager = SimpleNamespace(async_allocate_connection_slot=self.allocate_slot)
        error = OSError("ESPHome connection failed")

        async def connect():
            candidate = self.client._async_get_backend_for_ble_device
            self.assertIsNone(candidate(manager, scanner, local))
            self.assertIsNotNone(candidate(manager, scanner, remote))
            # The HA wrapper clears the selected backend when connect fails.
            self.client._backend = None
            raise error

        self.client.connect.side_effect = connect
        bluez = SimpleNamespace(_get_device_property=Mock(return_value=True))
        with patch("awox._bluez_routing._bluez_manager", AsyncMock(return_value=bluez)):
            with self.assertRaises(OSError) as exc:
                await self.transport.connect(Mock())
        self.assertIs(exc.exception, error)
        self.allocate_slot.assert_not_called()
        await self.transport.disconnect()
        self.client.disconnect.assert_awaited_once()

    async def test_mislabeled_descriptor_uses_passive_monitor(self):
        received = Mock()
        await self.transport.start_notify(NOTIFY_UUID, received)
        self.client.start_notify.assert_not_awaited()
        self.monitor.select_adapter.assert_awaited_once_with(3)
        receiver = self.monitor.subscribe.call_args.args[1]
        receiver(b"hello")
        received.assert_called_once_with(b"hello")
        async def observe_activation():
            self.monitor.value_handle = 18

        self.monitor.value_handle = None
        self.monitor.activation_seen.wait.side_effect = observe_activation
        await self.transport.write(NOTIFY_UUID, b"\x01", True)
        self.monitor.activation_seen.wait.assert_awaited_once()
        self.client.write_gatt_char.assert_awaited_once_with(self.notify, b"\x01", response=True)
        await self.transport.stop_notify(NOTIFY_UUID)
        self.monitor.unsubscribe.assert_called_once()
        self.monitor.close.assert_not_called()
        receiver(b"stale")
        received.assert_called_once()

        await self.transport.start_notify(NOTIFY_UUID, received)
        await self.transport.write(NOTIFY_UUID, b"\x01", True)
        new_receiver = self.monitor.subscribe.call_args.args[1]
        receiver(b"stale")
        new_receiver(b"fresh")
        self.assertEqual(received.call_count, 2)
        received.assert_called_with(b"fresh")

    async def test_disconnect_closes_ble_if_monitor_cleanup_fails(self):
        self.monitor.close.side_effect = RuntimeError("monitor cleanup failed")
        with self.assertRaisesRegex(RuntimeError, "monitor cleanup failed"):
            await self.transport.disconnect()
        self.client.disconnect.assert_awaited_once()

    async def test_link_loss_is_forwarded_if_monitor_cleanup_fails(self):
        disconnected = Mock()
        await self.transport.connect(disconnected)
        self.monitor.close.side_effect = RuntimeError("monitor cleanup failed")
        callback = self.factory.call_args.kwargs["disconnected_callback"]
        with self.assertLogs("awox.bluez_transport", level="ERROR") as logged:
            callback(self.client)
        disconnected.assert_called_once_with(0)
        self.assertIn("monitor cleanup failed", "\n".join(logged.output))

    async def test_monitor_permission_error_allows_native_notifications(self):
        await self.transport.disconnect()
        self.monitor.start.side_effect = PermissionError("monitor denied")
        self.client.read_gatt_descriptor.return_value = b"\x00\x00"
        await self.transport.connect(Mock())
        await self.transport.discover_services()
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        self.client.start_notify.assert_awaited_once()
        self.monitor.select_adapter.assert_not_awaited()

    async def test_standard_notification_closes_monitor(self):
        self.client.read_gatt_descriptor.return_value = b"\x00\x00"
        received = Mock()
        await self.transport.start_notify(NOTIFY_UUID, received)
        self.monitor.close.assert_called_once()
        callback = self.client.start_notify.call_args.args[1]
        callback(self.notify, bytearray(b"hello"))
        received.assert_called_once_with(b"hello")
        await self.transport.stop_notify(NOTIFY_UUID)
        self.client.stop_notify.assert_awaited_once_with(self.notify)

    async def test_monitor_cleanup_failure_rolls_back_native_subscription(self):
        self.client.read_gatt_descriptor.return_value = b"\x00\x00"
        self.monitor.close.side_effect = RuntimeError("monitor teardown failed")
        received = Mock()

        with self.assertRaisesRegex(RuntimeError, "monitor teardown failed"):
            await self.transport.start_notify(NOTIFY_UUID, received)

        self.client.stop_notify.assert_awaited_once_with(self.notify)
        self.client.start_notify.call_args.args[1](self.notify, b"stale")
        received.assert_not_called()
        await self.transport.start_notify(NOTIFY_UUID, received)
        self.client.start_notify.call_args.args[1](self.notify, b"fresh")
        received.assert_called_once_with(b"fresh")

    async def test_failed_rollback_retains_native_subscription_for_cleanup(self):
        self.client.read_gatt_descriptor.return_value = b"\x00\x00"
        self.monitor.close.side_effect = RuntimeError("monitor teardown failed")
        cleanup_error = RuntimeError("native stop failed")
        self.client.stop_notify.side_effect = [cleanup_error, None]

        with self.assertRaisesRegex(RuntimeError, "monitor teardown failed") as result:
            await self.transport.start_notify(NOTIFY_UUID, Mock())
        self.assertIs(result.exception.__cause__, cleanup_error)

        await self.transport.stop_notify(NOTIFY_UUID)
        self.assertEqual(self.client.stop_notify.await_count, 2)
        await self.transport.start_notify(NOTIFY_UUID, Mock())

    async def test_failed_standard_unsubscribe_can_be_retried(self):
        self.client.read_gatt_descriptor.return_value = b"\x00\x00"
        received = Mock()
        await self.transport.start_notify(NOTIFY_UUID, received)
        callback = self.client.start_notify.call_args.args[1]
        self.client.stop_notify.side_effect = [RuntimeError("D-Bus failure"), None]
        with self.assertRaisesRegex(RuntimeError, "D-Bus failure"):
            await self.transport.stop_notify(NOTIFY_UUID)
        callback(self.notify, b"stale")
        received.assert_not_called()
        await self.transport.stop_notify(NOTIFY_UUID)
        self.assertEqual(self.client.stop_notify.await_count, 2)

    async def test_cleanup_delegates_to_support_for_the_owned_client(self):
        for backend, selected in ((self.backend, "bluez"), (ESPHomeBackend(), "esphome")):
            with self.subTest(selected=selected):
                await self.transport.disconnect()
                self.client._backend = backend
                await self.transport.connect(Mock())
                owner = self.transport._owner

                async def check_owner(closing_owner):
                    self.assertIs(closing_owner, owner)
                    self.assertIs(closing_owner.client, self.client)
                    self.assertEqual(closing_owner.phase, "closing")

                with (
                    patch.object(self.transport._bluez, "finish_client_cleanup", new_callable=AsyncMock) as bluez,
                    patch.object(self.transport._esphome, "finish_client_cleanup", new_callable=AsyncMock) as esphome,
                ):
                    bluez.side_effect = esphome.side_effect = check_owner
                    await self.transport.disconnect()
                    if selected == "bluez":
                        bluez.assert_awaited_once_with(owner)
                        esphome.assert_not_awaited()
                    else:
                        esphome.assert_awaited_once_with(owner)
                        bluez.assert_not_awaited()

    async def test_hci_activation_propagates_cancellation_on_observation(self):
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        self.monitor.value_handle = None

        async def observe():
            self.monitor.value_handle = 18
            asyncio.get_running_loop().call_soon(activation.cancel)

        self.monitor.activation_seen.wait.side_effect = observe
        activation = asyncio.create_task(self.transport.write(NOTIFY_UUID, bytes([1])))
        with self.assertRaises(asyncio.CancelledError):
            await activation
        self.assertFalse(self.monitor.activation_pending)
        self.assertFalse(self.transport._bluez._activation_lock.locked())

    async def test_bluez_mtu_uses_dbus_without_mutating_bleak(self):
        self.backend._mtu_size = None
        self.backend._bus = SimpleNamespace(call=AsyncMock())
        package = ModuleType("dbus_fast")
        constants = ModuleType("dbus_fast.constants")
        constants.MessageType = SimpleNamespace(METHOD_RETURN=1)
        message = ModuleType("dbus_fast.message")
        message.Message = SimpleNamespace
        reply = SimpleNamespace(
            message_type=1, signature="v", body=[SimpleNamespace(signature="q", value=64)]
        )
        self.backend._bus.call.return_value = reply
        with patch.dict(sys.modules, {
            "dbus_fast": package, "dbus_fast.constants": constants, "dbus_fast.message": message,
        }):
            self.assertEqual(await self.transport.get_mtu_size(), 64)
            request = self.backend._bus.call.call_args.args[0]
            self.assertEqual(request.body, ["org.bluez.GattCharacteristic1", "MTU"])
            self.assertIsNone(self.backend._mtu_size)
            reply.body[0].value = 23
            self.assertEqual(await self.transport.get_mtu_size(), 23)
            for invalid in (True, 22, 518, "64"):
                with self.subTest(invalid=invalid):
                    reply.body[0].value = invalid
                    self.assertIsNone(await self.transport.get_mtu_size())

            async def cancel_with_reply(_request):
                asyncio.get_running_loop().call_soon(query.cancel)
                return reply

            self.backend._bus.call.side_effect = cancel_with_reply
            query = asyncio.create_task(self.transport.get_mtu_size())
            with self.assertRaises(asyncio.CancelledError):
                await query

            async def stale_reply(_request):
                await self.transport.disconnect()
                reply.body[0].value = 64
                return reply

            self.backend._bus.call.side_effect = stale_reply
            self.assertIsNone(await self.transport.get_mtu_size())
            self.backend._bus.call.side_effect = None
            self.backend._bus.call.return_value = None
            self.assertIsNone(await self.transport.get_mtu_size())

    async def test_esphome_mtu_on_both_entry_points(self):
        await self.transport.disconnect()
        self.client._backend = ESPHomeBackend()
        self.client.mtu_size = 185
        await self.transport.connect(Mock())
        self.assertEqual(await self.transport.get_mtu_size(), 185)
        esp = ESPHomeNoCCCDTransport(
            self.device, client_factory=self.factory, backend_type=ESPHomeBackend,
        )
        self.assertIsNone(await esp.get_mtu_size())
        await esp.connect(Mock())
        try:
            self.assertEqual(await esp.get_mtu_size(), 185)
            for invalid in (True, 22, 518, "185"):
                with self.subTest(invalid=invalid):
                    self.client.mtu_size = invalid
                    self.assertIsNone(await esp.get_mtu_size())
                    self.assertIsNone(await self.transport.get_mtu_size())
        finally:
            await esp.disconnect()

class HciMonitorTests(unittest.IsolatedAsyncioTestCase):
    async def test_close_releases_socket_if_reader_removal_fails(self):
        from awox._hci_monitor import HciMonitor

        monitor = HciMonitor(ADDRESS)
        sock = monitor.sock = Mock()
        monitor.loop = Mock()
        monitor.loop.remove_reader.side_effect = RuntimeError("remove reader failed")
        monitor.links[3] = 7
        with self.assertRaisesRegex(RuntimeError, "remove reader failed"):
            monitor.close()
        sock.close.assert_called_once()
        self.assertIsNone(monitor.sock)
        self.assertFalse(monitor.links)
        self.assertTrue(monitor.changed.is_set())
        self.assertTrue(monitor.activation_seen.is_set())

    async def test_monitor_failure_is_reported_if_cleanup_fails(self):
        from awox._hci_monitor import HciMonitor

        monitor = HciMonitor(ADDRESS)
        report = monitor.on_failure = Mock()
        monitor.close = Mock(side_effect=RuntimeError("monitor cleanup failed"))
        with self.assertRaisesRegex(RuntimeError, "monitor cleanup failed"):
            monitor._fail(ConnectionError("link lost"))
        report.assert_called_once()

    async def test_unsubscribe_clears_failure_callback_for_current_subscription(self):
        from awox._hci_monitor import HciMonitor

        monitor = HciMonitor(ADDRESS)
        monitor.handle = 7
        old_failure = Mock()
        monitor.subscribe(17, Mock(), old_failure)

        monitor.unsubscribe()

        self.assertIsNone(monitor.callback)
        self.assertIsNone(monitor.on_failure)
        self.assertEqual(monitor.handle, 7)

        new_failure = Mock()
        monitor.subscribe(17, Mock(), new_failure)
        monitor._fail(ConnectionError("link lost"))
        old_failure.assert_not_called()
        new_failure.assert_called_once_with()

    async def test_link_lost_before_adapter_selection_resumes(self):
        from awox._hci_monitor import HciMonitor

        monitor = HciMonitor(ADDRESS)
        monitor.links[3] = 7

        async def close_before_resuming(awaitable, timeout):
            await awaitable
            monitor.close()

        with patch("awox._hci_monitor._await_operation_with_timeout", close_before_resuming):
            with self.assertRaisesRegex(ConnectionError, "peer link lost"):
                await monitor.select_adapter(3)

    async def test_adapter_selection_propagates_cancellation_on_link_arrival(self):
        from awox._hci_monitor import HciMonitor

        monitor = HciMonitor(ADDRESS)
        monitor.sock = object()
        entered = asyncio.Event()
        wait_for_change = monitor.changed.wait

        async def wait():
            entered.set()
            await wait_for_change()

        monitor.changed.wait = wait
        selection = asyncio.create_task(monitor.select_adapter(3))
        await entered.wait()
        monitor.links[3] = 7
        monitor.changed.set()
        asyncio.get_running_loop().call_soon(selection.cancel)
        with self.assertRaises(asyncio.CancelledError):
            await selection
        self.assertIsNone(monitor.handle)

    async def test_only_selected_adapter_connection_and_value_handle_deliver(self):
        import struct

        from awox._hci_monitor import HciMonitor

        def packet(opcode, index, payload):
            return struct.pack("<HHH", opcode, index, len(payload)) + payload

        def acl(index, handle, incoming, att):
            payload = struct.pack("<HH", len(att), 4) + att
            header = struct.pack("<HH", handle, len(payload))
            return packet(5 if incoming else 4, index, header + payload)

        monitor = HciMonitor(ADDRESS)
        peer = bytes.fromhex(ADDRESS.replace(":", ""))[::-1]
        event = bytes.fromhex("3e 0c 01 00 07 00 00 00") + peer
        monitor.feed(packet(3, 3, event))
        await monitor.select_adapter(3)
        received = Mock()
        monitor.subscribe(17, received, Mock())
        monitor.activation_pending = True
        monitor.feed(acl(3, 7, False, bytes.fromhex("12 12 00 01")))
        monitor.feed(acl(4, 7, True, bytes.fromhex("1b 12 00 aa")))
        monitor.feed(acl(3, 8, True, bytes.fromhex("1b 12 00 aa")))
        monitor.feed(acl(3, 7, True, bytes.fromhex("1b 11 00 aa")))
        received.assert_not_called()
        monitor.feed(acl(3, 7, True, bytes.fromhex("1b 12 00 aa")))
        received.assert_called_once_with(b"\xaa")

        def fragment(flags, data):
            return packet(5, 3, struct.pack("<HH", flags, len(data)) + data)

        old_status = bytes.fromhex("05 00 04 00 1b 12 00 aa bb")
        monitor.feed(fragment(7, old_status[:-1]))
        monitor.unsubscribe()
        replacement = Mock()
        monitor.subscribe(17, replacement, Mock())
        monitor.activation_pending = True
        monitor.feed(acl(3, 7, False, bytes.fromhex("12 12 00 01")))
        monitor.feed(fragment(0x1007, old_status[-1:]))
        received.assert_called_once()
        replacement.assert_not_called()
        monitor.unsubscribe()
        monitor.subscribe(17, replacement, Mock())
        monitor.activation_pending = True
        monitor.feed(acl(3, 7, False, bytes.fromhex("12 11 00 01")))
        monitor.feed(acl(3, 7, True, bytes.fromhex("1b 12 00 dd")))
        replacement.assert_not_called()
        monitor.feed(acl(3, 7, True, bytes.fromhex("1b 11 00 ee")))
        replacement.assert_called_once_with(b"\xee")
