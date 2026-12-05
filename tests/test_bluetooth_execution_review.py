"""Avoid unnecessary local backend work without changing BLE semantics."""
import asyncio
import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from awox import BleakGattTransport, ESPHomeNoCCCDTransport
from awox._bluez_routing import check_local_link, connect_deferred
from awox.frames import NOTIFY_UUID
from awox.transport import CommunicationError
from test_esphome_no_cccd_transport import FakeBackend, factory


class ExecutionReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_unverifiable_path_does_not_start_bluez_manager(self):
        for path, resolved in ((None, None), ('', ''), (123, None)):
            with self.subTest(path=path, resolved=resolved):
                resolver = AsyncMock(return_value=resolved)
                backend = SimpleNamespace(_device_path=path, _get_device_path=resolver)
                client = SimpleNamespace(_backend=backend, is_connected=False)
                with patch('awox._bluez_routing._bluez_manager', new_callable=AsyncMock) as manager:
                    with self.assertRaisesRegex(CommunicationError, 'Cannot verify ownership'):
                        await check_local_link(client)
                    manager.assert_not_awaited()
                if not path:
                    resolver.assert_awaited_once()
                else:
                    resolver.assert_not_awaited()

    async def test_valid_path_still_requires_manager_and_ownership_check(self):
        path = '/org/bluez/hci0/dev_11_22_33_44_55_66'
        for known_path in (None, path):
            for connected in (True, False, None):
                with self.subTest(known_path=known_path, connected=connected):
                    backend = SimpleNamespace(_device_path=known_path, _get_device_path=AsyncMock(return_value=path))
                    client = SimpleNamespace(_backend=backend, is_connected=False)
                    prop = Mock(return_value=connected)
                    with patch('awox._bluez_routing._bluez_manager', new_callable=AsyncMock, return_value=SimpleNamespace(_get_device_property=prop)) as manager:
                        if connected is False:
                            await check_local_link(client)
                        else:
                            with self.assertRaises(CommunicationError):
                                await check_local_link(client)
                        manager.assert_awaited_once()
                        prop.assert_called_once_with(path, 'org.bluez.Device1', 'Connected')

    async def test_route_preflight_propagates_cancellation_on_result(self):
        for deferred in (False, True):
            with self.subTest(deferred=deferred):
                client = SimpleNamespace(
                    _backend=object(), is_connected=False, connect=AsyncMock(),
                    _async_get_backend_for_ble_device=Mock(),
                )
                wrappers = ModuleType("habluetooth.wrappers")
                dependency = "_bluez_manager" if deferred else "_direct_bluez_link_state"

                async def complete(*args):
                    asyncio.get_running_loop().call_soon(preflight.cancel)
                    return None if deferred else False

                with (
                    patch.dict(sys.modules, {wrappers.__name__: wrappers}),
                    patch(f"awox._bluez_routing.{dependency}", side_effect=complete),
                ):
                    wrappers.device_source = Mock()
                    operation = (
                        connect_deferred(client, SimpleNamespace(phase="opening"), Mock(), object)
                        if deferred else check_local_link(client)
                    )
                    preflight = asyncio.create_task(operation)
                    with self.assertRaises(asyncio.CancelledError):
                        await preflight
                client.connect.assert_not_awaited()

    async def test_notification_scheduling_uses_own_loop_without_wakeup(self):
        device = SimpleNamespace(address='11:22:33:44:55:66')
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                if automatic:
                    transport = BleakGattTransport(device, client_factory=factory, esphome_backend_type=FakeBackend)
                    transport._bluez._bluez_backend_type = None
                else:
                    transport = ESPHomeNoCCCDTransport(device, client_factory=factory, backend_type=FakeBackend)
                await transport.connect(Mock())
                try:
                    await transport.discover_services()
                    received = Mock()
                    await transport.start_notify(NOTIFY_UUID, received)
                    callback = transport._client._backend.callback
                    loop = asyncio.get_running_loop()
                    with patch.object(loop, 'call_soon_threadsafe', wraps=loop.call_soon_threadsafe) as wakeup:
                        for _ in range(100):
                            data = bytearray(b'original')
                            callback(0x12, data)
                            data[:] = b'changed!'
                        wakeup.assert_not_called()
                        received.assert_not_called()
                    await asyncio.sleep(0)
                    self.assertEqual(received.call_count, 100)
                    self.assertTrue(all(call.args == (b'original',) for call in received.call_args_list))
                    # Cross-thread delivery still requires call_soon_threadsafe.
                    from threading import Thread
                    with patch.object(loop, 'call_soon_threadsafe', wraps=loop.call_soon_threadsafe) as wakeup:
                        thread = Thread(target=callback, args=(0x12, b'foreign'))
                        thread.start()
                        thread.join()
                        wakeup.assert_called_once()
                        self.assertEqual(received.call_count, 100)
                    await asyncio.sleep(0)
                    received.assert_called_with(b'foreign')
                    callback(0x12, b'queued')
                    await transport.stop_notify(NOTIFY_UUID)
                    await asyncio.sleep(0)
                    self.assertEqual(received.call_count, 101)
                finally:
                    await transport.disconnect()
