"""Concurrent proxy closure/replacement during discovery; in-memory fake backend."""
import asyncio
import unittest
from types import SimpleNamespace

from awox.esphome_proxy import ESPHomeProxy


class ProxyLifecycleScanTests(unittest.IsolatedAsyncioTestCase):
    async def test_scan_does_not_call_disposed_manager_or_return_new_context_devices(self):
        proxy = ESPHomeProxy('proxy.local')
        first = object()
        entered = asyncio.Event()
        calls = []

        class Backend:
            def async_discovered_service_info(self, connectable):
                calls.append(connectable)
                entered.set()
                return []

        proxy._manager = first
        proxy._bluetooth = Backend()
        scanning = asyncio.create_task(proxy.scan_mesh_devices(0.9))
        await asyncio.wait_for(entered.wait(), 1)
        # The proxy context closes and a replacement opens while an old
        # scan has yielded. Its results belong to the previous lifecycle.
        proxy._manager = object()
        proxy._bluetooth = Backend()
        with self.assertRaisesRegex(RuntimeError, 'changed|closed'):
            await asyncio.wait_for(scanning, 1)
        self.assertEqual(calls, [False])

    async def test_old_transport_cannot_construct_client_in_replacement_context(self):
        import sys
        from unittest.mock import Mock, patch

        proxy = ESPHomeProxy("proxy.local")
        proxy._manager = object()
        device = SimpleNamespace(address="AA:BB:CC:DD:EE:FF")
        proxy._bluetooth = SimpleNamespace(async_ble_device_from_address=lambda *_: device)
        factory = Mock()
        proxy._client_types = (factory, object)
        transport = await proxy.create_transport(device.address)

        proxy._manager = object()
        with patch.dict(sys.modules, {"habluetooth": None}):
            with self.assertRaisesRegex(RuntimeError, "belongs to a closed context"):
                await transport.connect(lambda status: None)
        factory.assert_not_called()

    async def test_current_transport_refuses_missing_or_foreign_global_manager(self):
        import sys
        from types import ModuleType
        from unittest.mock import Mock, patch

        proxy = ESPHomeProxy("proxy.local")
        proxy._manager = object()
        device = SimpleNamespace(address="AA:BB:CC:DD:EE:FF")
        proxy._bluetooth = SimpleNamespace(async_ble_device_from_address=lambda *_: device)
        factory = Mock()
        proxy._client_types = (factory, object)
        transport = await proxy.create_transport(device.address)

        fake_habluetooth = ModuleType("habluetooth")
        fake_habluetooth.get_manager = Mock(side_effect=RuntimeError("no manager"))
        with patch.dict(sys.modules, {"habluetooth": fake_habluetooth}):
            with self.assertRaisesRegex(RuntimeError, "manager is unavailable"):
                await transport.connect(Mock())
            fake_habluetooth.get_manager.side_effect = None
            fake_habluetooth.get_manager.return_value = object()
            with self.assertRaisesRegex(RuntimeError, "manager changed"):
                await transport.connect(Mock())
        factory.assert_not_called()

    async def test_proxy_transport_after_context_reopen(self):
        import sys
        from unittest.mock import Mock, patch

        from awox.frames import NOTIFY_UUID
        from test_esphome_no_cccd_transport import FakeBackend, factory
        from test_proxy_cleanup_disconnect_validation import FakeProxyDeps

        loop = asyncio.get_running_loop()
        previous_factory = loop.get_task_factory()
        task_factories = [None]
        if hasattr(asyncio, "eager_task_factory"):
            task_factories.append(asyncio.eager_task_factory)
        for task_factory in task_factories:
            for reopen_same in (False, True):
                for failed_stop in (False, True):
                    with self.subTest(eager=task_factory is not None, same=reopen_same,
                                      failed_stop=failed_stop):
                        deps = FakeProxyDeps()
                        bluetooth = deps.modules["habluetooth"]
                        bluetooth.HaBleakClientWrapper = factory
                        deps.modules["bleak_esphome.backend.client"].ESPHomeClient = FakeBackend
                        device = SimpleNamespace(address="AA:BB:CC:DD:EE:FF")
                        bluetooth.BluetoothManager.async_ble_device_from_address = lambda *_: device
                        original_manager = deps.manager
                        first = ESPHomeProxy("first.local")
                        second = first if reopen_same else ESPHomeProxy("second.local")
                        loop.set_task_factory(task_factory)
                        try:
                            with patch.dict(sys.modules, deps.modules):
                                async with first:
                                    old = await first.create_transport(device.address)
                                    old_loss, old_delivery = Mock(), Mock()
                                    await old.connect(old_loss)
                                    await old.discover_services()
                                    await old.start_notify(NOTIFY_UUID, old_delivery)
                                    client = old._client
                                    callback = client._backend.callback
                                    client.is_connected = False
                                    client.disconnected_callback(client)
                                    old_loss.assert_called_once()
                                    await old.disconnect()
                                    if failed_stop:
                                        deps.stop_error = RuntimeError("proxy stop failed")
                                        with self.assertRaisesRegex(RuntimeError, "proxy stop failed"):
                                            await first.__aexit__()
                                        with self.assertRaises(RuntimeError):
                                            await second.__aenter__()
                                        deps.stop_error = None
                                async with second:
                                    with self.assertRaisesRegex(RuntimeError, "belongs to a closed context"):
                                        await old.connect(Mock())
                                    fresh = await second.create_transport(device.address)
                                    new_loss, new_delivery = Mock(), Mock()
                                    await fresh.connect(new_loss)
                                    try:
                                        await fresh.discover_services()
                                        await fresh.start_notify(NOTIFY_UUID, new_delivery)
                                        callback(0x12, b"old")
                                        client.disconnected_callback(client)
                                        fresh._client._backend.callback(0x12, b"fresh")
                                        await asyncio.sleep(0)
                                        old_loss.assert_called_once()
                                        old_delivery.assert_not_called()
                                        new_loss.assert_not_called()
                                        new_delivery.assert_called_once_with(b"fresh")
                                    finally:
                                        await fresh.disconnect()
                                self.assertIs(deps.manager, original_manager)
                        finally:
                            loop.set_task_factory(previous_factory)

    async def test_transport_lookup_stops_on_proxy_closure(self):
        proxy = ESPHomeProxy('proxy.local', discovery_timeout=1)
        proxy._manager = object()
        queried = asyncio.Event()

        class Backend:
            def async_ble_device_from_address(self, mac, connectable):
                queried.set()
                return None

        proxy._bluetooth = Backend()
        proxy._client_types = (object, object)
        searching = asyncio.create_task(proxy.create_transport('AA:BB:CC:DD:EE:FF'))
        await asyncio.wait_for(queried.wait(), 1)
        proxy._manager = None
        proxy._bluetooth = None
        with self.assertRaisesRegex(RuntimeError, 'changed|closed'):
            await asyncio.wait_for(searching, 1)

    async def test_transport_lookup_does_not_use_replacement_proxy_backend(self):
        proxy = ESPHomeProxy('proxy.local', discovery_timeout=1)
        first = object()
        proxy._manager = first
        queried = asyncio.Event()

        class Backend:
            def async_ble_device_from_address(self, mac, connectable):
                queried.set()
                return None

        proxy._bluetooth = Backend()
        proxy._client_types = (object, object)
        searching = asyncio.create_task(proxy.create_transport('AA:BB:CC:DD:EE:FF'))
        await asyncio.wait_for(queried.wait(), 1)
        proxy._manager = object()
        proxy._bluetooth = SimpleNamespace(async_ble_device_from_address=lambda *_:
                                           SimpleNamespace(address='AA:BB:CC:DD:EE:FF'))
        with self.assertRaisesRegex(RuntimeError, 'changed|closed'):
            await asyncio.wait_for(searching, 1)
