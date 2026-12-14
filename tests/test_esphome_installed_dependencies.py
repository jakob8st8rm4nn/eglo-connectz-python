"""Smoke-check real optional ESPHome packages without a proxy or BLE device.

Offline test runs skip these checks if [esphome] is not installed. A separate
CI job installs [esphome] and runs this test against actual installed packages.
This is not an end-to-end hardware or APK compatibility test.
"""

import asyncio
import importlib.util
import inspect
from _bleak_test_support import seed_client
import unittest
from importlib.metadata import version
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


@unittest.skipUnless(
    all(importlib.util.find_spec(name) is not None for name in
        ("bleak_esphome", "habluetooth", "bleak", "aioesphomeapi")),
    "Optional ESPHome packages are not installed; use pip install '.[esphome]'",
)
class InstalledESPHomeInterfaces(unittest.TestCase):
    def test_required_proxy_and_client_entrypoints(self):
        from bleak_esphome import APIConnectionManager
        from bleak_esphome.backend.client import ESPHomeClient
        from habluetooth import BluetoothManager, HaBleakClientWrapper
        import habluetooth

        self.assertTrue(callable(APIConnectionManager))
        self.assertTrue(callable(ESPHomeClient))
        self.assertTrue(callable(HaBleakClientWrapper))
        for name in ("start", "stop"):
            with self.subTest(api_connection_manager=name):
                self.assertTrue(callable(getattr(APIConnectionManager, name, None)))
        for name in ("async_setup", "async_discovered_service_info",
                     "async_register_advertisement_callback", "_discover_service_info"):
            with self.subTest(bluetooth_manager=name):
                self.assertTrue(callable(getattr(BluetoothManager, name, None)),
                                f"habluetooth.BluetoothManager.{name} missing")
        self.assertTrue(callable(getattr(habluetooth, "get_manager", None)))
        self.assertTrue(callable(getattr(habluetooth, "set_manager", None)))
        # Our adapter calls these methods on the actual ESPHome-aware client.
        for name in ("stop_notify", "write_gatt_char", "read_gatt_char"):
            with self.subTest(esphome_client=name):
                self.assertTrue(callable(getattr(ESPHomeClient, name, None)))
        self.assertIn("config", inspect.signature(APIConnectionManager).parameters)

    def test_proxy_loss_releases_notifications_and_scanner(self):
        asyncio.run(self._check_proxy_loss_cleanup())

    def test_detached_native_backend_released_after_proxy_loss(self):
        asyncio.run(self._check_proxy_loss_cleanup(detached=True))

    async def _check_proxy_loss_cleanup(self, *, detached=False):
        from aioesphomeapi.core import APIConnectionError
        from bleak.backends.device import BLEDevice
        from bleak_esphome.backend.client import ESPHomeClient
        from habluetooth import HaBleakClientWrapper

        from awox.esphome_transport import ESPHomeNoCCCDTransport

        device = BLEDevice("A4:C1:38:00:00:01", "Test lamp",
                           {"source": "test-proxy", "address_type": 0})
        api = SimpleNamespace(
            is_connected=False,
            bluetooth_device_disconnect=AsyncMock(side_effect=APIConnectionError("Proxy lost")),
        )
        remote_device = SimpleNamespace(cache={}, async_untrack_client=Mock())
        scanner = SimpleNamespace(_clients=set())
        backend = ESPHomeClient(
            device,
            disconnected_callback=None,
            client_data=SimpleNamespace(
                client=api, bluetooth_device=remote_device, scanner=scanner,
                device_info=SimpleNamespace(bluetooth_proxy_feature_flags_compat=lambda _: 0),
                api_version=None, title="Offline test", disconnect_callbacks=set(),
            ),
        )
        # Initialize wrapper state without registering a global manager.
        with patch("habluetooth.wrappers.get_manager", return_value=Mock()):
            wrapper = HaBleakClientWrapper(device)
        wrapper._backend = backend
        wrapper._connected_scanner = scanner
        wrapper._connected_device = device
        scanner._clients.add(wrapper)

        backend._is_connected = True
        backend._disconnect_callbacks.add(backend._async_esp_disconnected)
        registry = backend._notify_cancels
        # Native stop removes exactly the selected entry while the BLE link
        # stays connected. Interrupted stop may already have popped the entry.
        stopped, stop_abort = AsyncMock(), Mock()
        registry[2] = (stopped, stop_abort)
        await backend.stop_notify(SimpleNamespace(handle=2))
        stopped.assert_awaited_once_with()
        stop_abort.assert_not_called()
        self.assertNotIn(2, registry)
        self.assertTrue(backend.is_connected)
        interrupted, interrupted_abort = AsyncMock(side_effect=asyncio.CancelledError), Mock()
        registry[3] = (interrupted, interrupted_abort)
        with self.assertRaises(asyncio.CancelledError):
            await backend.stop_notify(SimpleNamespace(handle=3))
        self.assertNotIn(3, registry)
        self.assertTrue(backend.is_connected)
        self.assertIs(backend._notify_cancels, registry)
        # Model the library restoring its own popped entry for link cleanup.
        registry[3] = (interrupted, interrupted_abort)
        notify_stop, notify_abort = AsyncMock(), Mock()
        registry[1] = (notify_stop, notify_abort)
        transport = ESPHomeNoCCCDTransport(device, backend_type=ESPHomeClient)
        seed_client(transport, wrapper)

        backend._async_esp_disconnected()
        self.assertFalse(wrapper.is_connected)
        notify_abort.assert_called_once_with()
        notify_stop.assert_not_awaited()
        interrupted_abort.assert_called_once_with()
        self.assertIs(backend._notify_cancels, registry)
        self.assertEqual(registry, {})
        self.assertNotIn(backend._async_esp_disconnected, backend._disconnect_callbacks)

        if detached:
            # Mirror HA's failure/untrack path: the retained native backend is
            # still owned by AwoX, but the wrapper no longer exposes it.
            scanner._clients.discard(wrapper)
            wrapper._connected_scanner = None
            wrapper._connected_device = None
            wrapper._backend = None

        await transport.disconnect()
        api.bluetooth_device_disconnect.assert_awaited_once()
        self.assertIsNone(wrapper._connected_scanner)
        self.assertIsNone(wrapper._connected_device)
        self.assertNotIn(wrapper, scanner._clients)
        self.assertIsNone(transport._owner)

    def test_deferred_route_monitor_with_installed_ha_wrapper(self):
        for local_link, local_slot, connector_factory in (
            (None, False, False),
            (False, True, False),
            (True, False, False),
            (False, False, False),
            (None, False, True),
        ):
            with self.subTest(local_link=local_link, local_slot=local_slot,
                              connector_factory=connector_factory):
                asyncio.run(self._check_deferred_route_monitor(
                    local_link, local_slot, connector_factory,
                ))

    def test_deferred_esphome_rejects_invalid_registry_before_pairing(self):
        asyncio.run(self._check_deferred_route_monitor(None, False, False, check_preflight=True))

    def test_esphome_only_rejects_fixed_native_backend_before_connect(self):
        from bleak.backends.client import BaseBleakClient

        from awox import ESPHomeNoCCCDTransport

        async def check():
            backend = Mock(spec=BaseBleakClient, is_connected=True)
            client = SimpleNamespace(_backend=backend, connect=AsyncMock(), disconnect=AsyncMock())
            transport = ESPHomeNoCCCDTransport(
                SimpleNamespace(address="A4:C1:38:00:00:01"),
                client_factory=lambda *args, **kwargs: client,
                backend_type=type("ProxyBackend", (), {}),
            )
            with self.assertRaisesRegex(RuntimeError, "non-ESPHome BLE backend refused"):
                await transport.connect(Mock())
            await transport.disconnect()
            client.connect.assert_not_awaited()
            client.disconnect.assert_not_awaited()
            self.assertTrue(backend.is_connected)

        asyncio.run(check())

    def test_esphome_only_validates_deferred_route_before_connect(self):
        for incompatible in (False, True):
            with self.subTest(incompatible=incompatible):
                asyncio.run(self._check_deferred_route_monitor(
                    False, True, True, esp_only=True, incompatible=incompatible,
                ))

    async def _check_deferred_route_monitor(
        self, local_link, local_slot, connector_factory, *, check_preflight=False,
        esp_only=False, incompatible=False,
    ):
        from unittest.mock import patch
        from bleak.backends.device import BLEDevice
        from habluetooth.wrappers import HaBleakClientWrapper

        from awox import BleakGattTransport, Credentials, ESPHomeNoCCCDTransport
        from awox.connection import MeshConnection
        from awox.frames import COMMAND_UUID, NOTIFY_UUID, PAIR_UUID, SERVICE_UUID

        address = "A4:C1:38:00:00:01"
        path = "/org/bluez/hci0/dev_A4_C1_38_00_00_01"
        events = []

        class NativeBackend:
            def __init__(self, device, **kwargs):
                self.is_connected = False
                events.append("construct:" + self.route)

            async def connect(self, *args, **kwargs):
                events.append("connect:" + self.route)
                self.is_connected = True

            async def disconnect(self):
                if esp_only:
                    events.append("disconnect:" + self.route)
                self.is_connected = False

        class BlueZBackend(NativeBackend):
            route = "local"

        class ProxyBackend(NativeBackend):
            route = "proxy"

        pair_read, pair_write, subscribe = AsyncMock(), AsyncMock(), AsyncMock()
        if check_preflight:
            ProxyBackend.services = [SimpleNamespace(uuid=SERVICE_UUID, characteristics=[
                SimpleNamespace(uuid=uuid, handle=handle, properties=["notify"], descriptors=[])
                for handle, uuid in enumerate((PAIR_UUID, COMMAND_UUID, NOTIFY_UUID), 1)
            ])]
            ProxyBackend.read_gatt_char = pair_read
            ProxyBackend.write_gatt_char = pair_write
            ProxyBackend._notify_cancels = []
            ProxyBackend._address_as_int = 1
            ProxyBackend._client = SimpleNamespace(bluetooth_gatt_start_notify=subscribe)

        def scanner(source, connector=None):
            return SimpleNamespace(
                source=source, name=source, connector=connector, adapter_idx=None,
                _clients=set(), _add_connecting=Mock(), _finished_connecting=Mock(),
                get_allocations=Mock(return_value=None), connection_failures=Mock(return_value=0),
                connections_in_progress=Mock(return_value=0),
            )

        def candidate(adapter, device, rssi):
            return SimpleNamespace(
                scanner=adapter, ble_device=device, advertisement=SimpleNamespace(rssi=rssi),
                score_connection_path=lambda _: rssi,
            )

        local_device = BLEDevice(address, "Lamp", {"path": path})
        proxy_device = BLEDevice(address, "Lamp", {"source": "proxy"})
        local = scanner("local")
        factory = (lambda *a, **kw: ProxyBackend(*a, **kw)) if connector_factory else ProxyBackend
        proxy = scanner("proxy", SimpleNamespace(client=factory, can_connect=lambda: True))
        candidates = [candidate(proxy, proxy_device, -60)]
        if local_link is not None:
            candidates.insert(0, candidate(local, local_device, -40))

        def reserve_slot(device):
            events.append("reserve")
            return local_slot

        def check_link(device_path, interface, prop):
            self.assertEqual((device_path, interface, prop), (path, "org.bluez.Device1", "Connected"))
            events.append("check")
            return local_link

        ha_manager = SimpleNamespace(
            shutdown=False, async_scanner_devices_by_address=Mock(return_value=candidates),
            async_allocate_connection_slot=Mock(side_effect=reserve_slot),
            async_scanner_by_source={"local": local, "proxy": proxy}.get,
        )
        bluez_manager = SimpleNamespace(_get_device_property=check_link)
        monitor = Mock()
        monitor.start.side_effect = lambda: events.append("monitor")
        monitor.close.side_effect = lambda: events.append("close-monitor")
        if esp_only:
            transport = ESPHomeNoCCCDTransport(
                proxy_device, client_factory=HaBleakClientWrapper,
                backend_type=type("OtherProxyBackend", (), {}) if incompatible else ProxyBackend,
            )
        else:
            transport = BleakGattTransport(
                proxy_device, client_factory=HaBleakClientWrapper, esphome_backend_type=ProxyBackend,
            )
            transport._bluez._bluez_backend_type = BlueZBackend
        with (
            patch("habluetooth.wrappers.get_manager", return_value=ha_manager),
            patch("habluetooth.wrappers.get_platform_client_backend_type",
                  return_value=(BlueZBackend, "bluez")),
            patch("awox._bluez_routing._bluez_manager", AsyncMock(return_value=bluez_manager)),
            patch("awox.bluez_transport.HciMonitor", return_value=monitor),
        ):
            try:
                if esp_only:
                    if incompatible:
                        with self.assertRaisesRegex(RuntimeError, "non-ESPHome BLE backend refused"):
                            await transport.connect(Mock())
                        self.assertIsNone(transport._owner)
                        self.assertFalse(proxy._clients)
                        self.assertEqual(events, ["construct:proxy"])
                    else:
                        await transport.connect(Mock())
                        self.assertEqual(events, ["construct:proxy", "connect:proxy"])
                        self.assertIsInstance(transport._owner.backend, ProxyBackend)
                    ha_manager.async_allocate_connection_slot.assert_not_called()
                    return
                if check_preflight:
                    mesh = MeshConnection(transport, Credentials("test", "test"))
                    with self.assertRaisesRegex(RuntimeError, "private subscription interface changed"):
                        await mesh.connect()
                    self.assertFalse(mesh.connected)
                    self.assertIsNone(transport._owner)
                    self.assertFalse(proxy._clients)
                    self.assertEqual(events, ["construct:proxy", "connect:proxy"])
                    pair_read.assert_not_awaited()
                    pair_write.assert_not_awaited()
                    subscribe.assert_not_awaited()
                    return
                await transport.connect(Mock())
                expected = [] if local_link is None else ["check"]
                if local_link is False:
                    expected.extend(["monitor", "reserve"])
                if connector_factory:
                    expected.append("monitor")
                route = "local" if local_slot else "proxy"
                expected.extend([f"construct:{route}", f"connect:{route}"])
                if (local_link is False and not local_slot) or connector_factory:
                    expected.append("close-monitor")
                self.assertEqual(events, expected)
                self.assertIsInstance(transport._owner.backend, BlueZBackend if local_slot else ProxyBackend)
                wrapper = transport._owner.client
                self.assertNotIn("_async_get_backend_for_ble_device", vars(wrapper))
                self.assertNotIn("_async_get_best_available_backend_and_device", vars(wrapper))
            finally:
                await transport.disconnect()

    def test_interrupted_subscription_drains_real_api_callback(self):
        for error in (None, OSError("negative proxy response"), asyncio.TimeoutError()):
            with self.subTest(error=type(error).__name__):
                asyncio.run(self._check_interrupted_subscription(error))

    async def _check_interrupted_subscription(self, error):
        from aioesphomeapi import APIClient

        from awox.esphome_transport import ESPHomeNoCCCDTransport
        from awox.frames import NOTIFY_UUID
        from awox.transport import ConnectionLost
        from test_esphome_no_cccd_transport import FakeBackend, factory

        started, release = asyncio.Event(), asyncio.Event()
        callbacks = set()

        def add_message_callback(callback, _types):
            callbacks.add(callback)
            return lambda: callbacks.remove(callback)

        class SimulatedProxy(APIClient):
            def _get_connection(self):
                return SimpleNamespace(add_message_callback=add_message_callback)

            async def _send_bluetooth_message_await_response(self, *args, **kwargs):
                started.set()
                await release.wait()
                if error is not None:
                    raise error

            def bluetooth_gatt_stop_notify(self, *args, **kwargs):
                self.remote_stop_called = True

        api = SimulatedProxy("offline.invalid", 6053, None)
        api.remote_stop_called = False
        device = SimpleNamespace(address="A4:C1:38:00:00:01")
        client = factory(device, disconnected_callback=None)
        client._backend._client = api
        await client.connect()
        transport = ESPHomeNoCCCDTransport(device, backend_type=FakeBackend)
        seed_client(transport, client)
        await transport.discover_services()

        start = asyncio.create_task(transport.start_notify(NOTIFY_UUID, lambda _: None))
        try:
            await asyncio.wait_for(started.wait(), 1)
            start.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await start
            self.assertEqual(len(callbacks), 1)
            with self.assertRaisesRegex(ConnectionLost, "requires disconnect"):
                await transport.start_notify(NOTIFY_UUID, lambda _: None)
        finally:
            release.set()
            await asyncio.gather(start, return_exceptions=True)
            await transport.disconnect()
        self.assertEqual(callbacks, set())
        self.assertFalse(api.remote_stop_called)

    def test_optional_versions_are_recorded_by_ci(self):
        # A CI build log and dependency artifact state precisely what ran.
        for project in ("bleak-esphome", "habluetooth", "bleak", "aioesphomeapi"):
            with self.subTest(project=project):
                self.assertTrue(version(project))


if __name__ == "__main__":
    unittest.main()
