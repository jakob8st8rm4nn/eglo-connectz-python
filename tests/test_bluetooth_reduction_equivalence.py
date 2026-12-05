"""Behavioral equivalence probes runnable on the pre-reduction implementation."""
import asyncio
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from awox import BleakGattTransport, ESPHomeNoCCCDTransport, ESPHomeProxy
from awox.authentication import Credentials
from awox.connection import MeshConnection
from awox.frames import NOTIFY_UUID
from awox.transport import ConnectionLost, GattChannel, GattOperation, GattOperationTimeout, OperationKind
from test_esphome_no_cccd_transport import FakeBackend, factory
from test_proxy_cleanup_disconnect_validation import FakeProxyDeps


def task_factories():
    yield None
    if hasattr(asyncio, 'eager_task_factory'):
        yield asyncio.eager_task_factory


class ReductionEquivalence(unittest.IsolatedAsyncioTestCase):
    async def test_local_hook_failures_keep_channel_and_original_error(self):
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        for task_factory in task_factories():
            for kind in (ValueError, asyncio.TimeoutError, NotImplementedError, asyncio.CancelledError):
                with self.subTest(factory=task_factory, error=kind):
                    backend = SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock(), write=AsyncMock())
                    channel = GattChannel(backend)
                    await channel.connect(Mock())
                    error = kind('local hook failed')

                    def hook():
                        raise error

                    try:
                        loop.set_task_factory(task_factory)
                        with self.assertRaises(kind) as caught:
                            await channel.execute(GattOperation(OperationKind.WRITE, 'test', b'packet'), before_write=hook)
                        self.assertIs(caught.exception, error)
                        backend.write.assert_not_awaited()
                        backend.disconnect.assert_not_awaited()
                        self.assertTrue(channel.active)
                        await channel.execute(GattOperation(OperationKind.WRITE, 'test', b'next'))
                        backend.write.assert_awaited_once_with('test', b'next', True)
                    finally:
                        loop.set_task_factory(original_factory)
                        await channel.close()

    async def test_backend_error_matrix_preserves_error_and_close_policy(self):
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        for task_factory in task_factories():
            for operation_kind in OperationKind:
                for error_type in (OSError, asyncio.TimeoutError, NotImplementedError, asyncio.CancelledError):
                    with self.subTest(factory=task_factory, operation=operation_kind, error=error_type):
                        error = error_type('native failure')
                        io = AsyncMock(side_effect=error)
                        backend = SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock(),
                            read=io, write=io, request_mtu=io, start_notify=io, stop_notify=io)
                        channel = GattChannel(backend)
                        await channel.connect(Mock())
                        expected = (GattOperationTimeout if error_type is asyncio.TimeoutError else
                                    ConnectionLost if error_type is asyncio.CancelledError else error_type)
                        keep_link = operation_kind is OperationKind.MTU and error_type is NotImplementedError
                        try:
                            loop.set_task_factory(task_factory)
                            with self.assertRaises(expected) as caught:
                                await channel.execute(GattOperation(operation_kind, 'test', b'packet'), Mock())
                            if expected is GattOperationTimeout:
                                self.assertIs(caught.exception.__cause__, error)
                            elif expected is error_type:
                                self.assertIs(caught.exception, error)
                            self.assertIs(channel.active, keep_link)
                            self.assertEqual(backend.disconnect.await_count, 0 if keep_link else 1)
                            self.assertEqual(io.await_count, 1)
                        finally:
                            loop.set_task_factory(original_factory)
                            await channel.close()

    @unittest.skipUnless(hasattr(asyncio, 'eager_task_factory'), 'requires eager tasks')
    async def test_setup_deadline_preserves_late_backend_error_precedence(self):
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        for failure in (False, True):
            with self.subTest(failure=failure):
                connection = MeshConnection(object(), Credentials('example', 'password'), connect_timeout=.01)
                error = OSError('backend error after deadline')

                async def setup():
                    time.sleep(.025)
                    if failure:
                        raise error
                    return 'late success'

                try:
                    loop.set_task_factory(asyncio.eager_task_factory)
                    with self.assertRaises(OSError if failure else asyncio.TimeoutError) as caught:
                        await connection._await_setup(setup())
                    if failure:
                        self.assertIs(caught.exception, error)
                    self.assertIsNone(connection._setup_cleanup)
                finally:
                    loop.set_task_factory(original_factory)

    async def test_esphome_pending_then_active_notification_contract(self):
        for task_factory in task_factories():
            for automatic in (False, True):
                with self.subTest(factory=task_factory, automatic=automatic):
                    loop = asyncio.get_running_loop()
                    previous_factory = loop.get_task_factory()
                    device = SimpleNamespace(address='11:22:33:44:55:66')
                    if automatic:
                        transport = BleakGattTransport(device, client_factory=factory, esphome_backend_type=FakeBackend)
                        transport._bluez._bluez_backend_type = None
                    else:
                        transport = ESPHomeNoCCCDTransport(device, client_factory=factory, backend_type=FakeBackend)
                    await transport.connect(Mock())
                    await transport.discover_services()
                    client = transport._client
                    backend = client._backend
                    entered, release = asyncio.Event(), asyncio.Event()
                    original_start = backend.bluetooth_gatt_start_notify

                    async def start(address, handle, callback, timeout):
                        callback(handle, b'early')
                        entered.set()
                        await release.wait()
                        return await original_start(address, handle, callback, timeout)

                    backend.bluetooth_gatt_start_notify = start
                    received = Mock()
                    pending = None
                    try:
                        loop.set_task_factory(task_factory)
                        pending = asyncio.create_task(transport.start_notify(NOTIFY_UUID, received))
                        await asyncio.wait_for(entered.wait(), 1)
                        await asyncio.sleep(0)
                        received.assert_not_called()
                        release.set()
                        await asyncio.wait_for(pending, 1)
                        old_callback = backend.callback
                        old_callback(0x12, b'active')
                        await asyncio.sleep(0)
                        received.assert_called_once_with(b'active')
                        await transport.stop_notify(NOTIFY_UUID)
                        # Only the first subscription is deliberately held pending.
                        backend.bluetooth_gatt_start_notify = original_start
                        await transport.start_notify(NOTIFY_UUID, received)
                        old_callback(0x12, b'superseded')
                        backend.callback(0x12, b'new')
                        await asyncio.sleep(0)
                        self.assertEqual([x.args[0] for x in received.call_args_list], [b'active', b'new'])
                        await transport.stop_notify(NOTIFY_UUID)
                        self.assertEqual(backend.events.count(('remove_callback', 0x12)), 2)
                    finally:
                        release.set()
                        if pending is not None:
                            await asyncio.gather(pending, return_exceptions=True)
                        loop.set_task_factory(previous_factory)
                        await transport.disconnect()

    async def test_old_proxy_transport_rejected_after_reopen_with_same_types(self):
        deps = FakeProxyDeps()
        proxy = ESPHomeProxy('offline.example')
        address = 'AA:BB:CC:DD:EE:FF'
        device = SimpleNamespace(address=address)
        with patch.dict(sys.modules, deps.modules):
            async with proxy:
                proxy._bluetooth.async_ble_device_from_address = lambda *_: device
                transport = await proxy.create_transport(address)
            async with proxy:
                proxy._bluetooth.async_ble_device_from_address = lambda *_: device
                with self.assertRaisesRegex(RuntimeError, 'belongs to a closed context'):
                    await transport.connect(Mock())
                replacement = await proxy.create_transport(address)
                self.assertIsNot(transport, replacement)
