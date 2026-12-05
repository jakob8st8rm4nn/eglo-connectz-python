"""Round seven: advertisement delivery during synchronous lifecycle changes."""
import asyncio
import sys
import unittest
from unittest.mock import Mock, patch

from awox import ESPHomeProxy
from test_proxy_cleanup_disconnect_validation import FakeProxyDeps
from test_proxy_stale_callback_context import observation, ADDRESS


class ReductionRoundSeven(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(hasattr(asyncio, 'eager_task_factory'), 'Python 3.12+')
    async def test_close_from_callback_stops_remaining_deliveries(self):
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        for source in ('discovery', 'address'):
            with self.subTest(source=source):
                deps = FakeProxyDeps()
                proxy = ESPHomeProxy('offline.example')
                release = asyncio.Event()
                stop_started = asyncio.Event()
                closing = []
                received = []

                async def stop(_manager):
                    stop_started.set()
                    await release.wait()

                def first(entry):
                    received.append(('first', entry.rssi))
                    closing.append(asyncio.create_task(proxy.__aexit__()))

                with patch.dict(sys.modules, deps.modules), patch.object(
                    deps.modules['bleak_esphome'].APIConnectionManager, 'stop', stop
                ):
                    await proxy.__aenter__()
                    bluetooth = proxy._bluetooth
                    register = Mock(return_value=Mock())
                    bluetooth.async_register_advertisement_callback = register
                    if source == 'address':
                        proxy._subscribe_address(ADDRESS)
                        receive = register.call_args.args[0]
                    else:
                        receive = bluetooth._discover_service_info
                    proxy.on_advertisement(first)
                    proxy.on_advertisement(lambda entry: received.append(('second', entry.rssi)))
                    try:
                        loop.set_task_factory(asyncio.eager_task_factory)
                        receive(observation(1.0, -40))
                        self.assertTrue(stop_started.is_set())
                        self.assertEqual(received, [('first', -40)])
                        self.assertEqual(proxy._unregister_per_address, {})
                    finally:
                        loop.set_task_factory(original_factory)
                        release.set()
                        if closing:
                            await closing[0]
                        await proxy.__aexit__()
                    self.assertIsNone(proxy.get_advertisement(ADDRESS))

    async def test_callbacks_keep_snapshot_order_and_isolate_failures(self):
        proxy = ESPHomeProxy('offline.example')
        received = []

        def fail(entry):
            received.append(('first', entry.rssi))
            raise RuntimeError('application callback error')

        proxy.on_advertisement(fail)
        remove = proxy.on_advertisement(lambda entry: received.append(('second', entry.rssi)))
        with self.assertLogs('awox.esphome_proxy', 'ERROR'):
            proxy._handle_advertisement_event(observation(1.0, -40))
            remove()
            proxy._handle_advertisement_event(observation(2.0, -35))
        self.assertEqual(received, [('first', -40), ('second', -40), ('first', -35)])
        self.assertEqual(proxy.get_advertisement(ADDRESS).received_monotonic, 2.0)

    async def test_direct_and_queued_byte_contracts(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from _bleak_test_support import seed_client
        from awox._bleak_client import _BleakClientTransport
        from awox.transport import GattOperation, OperationKind, _validate_operation
        from awox.frames import COMMAND_UUID

        transport = _BleakClientTransport(SimpleNamespace(address=ADDRESS))
        characteristic = SimpleNamespace(uuid=COMMAND_UUID)
        client = SimpleNamespace(is_connected=True, read_gatt_char=AsyncMock(),
                                 write_gatt_char=AsyncMock(), disconnect=AsyncMock())
        seed_client(transport, client)
        transport._characteristics[COMMAND_UUID] = characteristic
        try:
            for value in (b'', b'\x00\xff', bytearray(b'\x00\xff'), memoryview(b'\x00\xff')):
                with self.subTest(valid=type(value).__name__):
                    client.read_gatt_char.return_value = value
                    result = await transport.read(COMMAND_UUID)
                    self.assertIs(type(result), bytes)
                    self.assertEqual(result, bytes(value))
                    await transport.write(COMMAND_UUID, value)
                    client.write_gatt_char.assert_awaited_with(characteristic, bytes(value), response=True)
                    self.assertIs(type(client.write_gatt_char.call_args.args[1]), bytes)
            writes = client.write_gatt_char.await_count
            for value in (None, 42, True, 'bad', [1, 2]):
                with self.subTest(invalid=type(value).__name__):
                    client.read_gatt_char.return_value = value
                    with self.assertRaisesRegex(TypeError, '^GATT read result must be bytes-like$'):
                        await transport.read(COMMAND_UUID)
                    with self.assertRaisesRegex(TypeError, '^GATT write data must be bytes-like$'):
                        await transport.write(COMMAND_UUID, value)
                    with self.assertRaisesRegex(TypeError, '^GATT write data must be bytes-like$'):
                        _validate_operation(GattOperation(OperationKind.WRITE, COMMAND_UUID, value, 1), None, None)
            released = memoryview(b'x')
            released.release()
            client.read_gatt_char.return_value = released
            with self.assertRaises(ValueError):
                await transport.read(COMMAND_UUID)
            with self.assertRaises(ValueError):
                await transport.write(COMMAND_UUID, released)
            # The public queue validates response before converting a released view.
            with self.assertRaisesRegex(TypeError, '^GATT write response must be bool$'):
                _validate_operation(GattOperation(OperationKind.WRITE, COMMAND_UUID, released, 1), None, None)
            self.assertEqual(client.write_gatt_char.await_count, writes)
            self.assertIs(transport._client, client)
        finally:
            await transport.disconnect()

    async def test_deferred_close_preserves_synchronous_callback_delivery(self):
        """Ordinary Task factory does not begin close until the callback returns."""
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        for source in ('discovery', 'address'):
            with self.subTest(source=source):
                deps = FakeProxyDeps()
                proxy = ESPHomeProxy('offline.example')
                closing = []
                received = []

                def first(entry):
                    received.append(('first', entry.rssi))
                    closing.append(asyncio.create_task(proxy.__aexit__()))

                with patch.dict(sys.modules, deps.modules):
                    await proxy.__aenter__()
                    bluetooth = proxy._bluetooth
                    register = Mock(return_value=Mock())
                    bluetooth.async_register_advertisement_callback = register
                    if source == 'address':
                        proxy._subscribe_address(ADDRESS)
                        receive = register.call_args.args[0]
                    else:
                        receive = bluetooth._discover_service_info
                    proxy.on_advertisement(first)
                    proxy.on_advertisement(lambda entry: received.append(('second', entry.rssi)))
                    try:
                        loop.set_task_factory(None)
                        receive(observation(1.0, -40))
                        self.assertEqual(received, [('first', -40), ('second', -40)])
                        self.assertIsNotNone(proxy._manager)
                        await closing[0]
                        receive(observation(2.0, -35))
                        self.assertEqual(received, [('first', -40), ('second', -40)])
                    finally:
                        loop.set_task_factory(original_factory)
                        if closing:
                            await closing[0]
                        await proxy.__aexit__()
