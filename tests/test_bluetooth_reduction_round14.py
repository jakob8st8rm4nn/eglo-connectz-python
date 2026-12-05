"""Systematic direct transport result and standalone proxy teardown probes."""
import asyncio
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from awox import BleakGattTransport, ESPHomeProxy
from awox.frames import NOTIFY_UUID, SERVICE_UUID
from awox.transport import ConnectionLost
from test_bluetooth_reduction_equivalence import task_factories
from test_bluetooth_reduction_round9 import make_transport, cases
from test_bluez_transport import BlueZBackend, ESPHomeBackend, ADDRESS, PATH
from test_proxy_cleanup_disconnect_validation import FakeProxyDeps


class DirectResultMatrix(unittest.IsolatedAsyncioTestCase):
    async def test_result_ownership(self):
        variants = [(factory, cls.__name__, lambda cls=cls, option=option: make_transport(cls, option))
                    for factory, cls, option in cases()]
        variants += [(factory, 'BlueZ', self.make_bluez) for factory in task_factories()]
        for factory, name, create in variants:
            for kind in ('read', 'write', 'mtu'):
                for transition in ('stable', 'link down', 'loss callback', 'close', 'reconnect', 'backend replaced'):
                    with self.subTest(factory=factory, transport=name, kind=kind, transition=transition):
                        await self.check_result(factory, create, kind, transition)

    def make_bluez(self):
        def factory(device, *, disconnected_callback, **kwargs):
            backend = BlueZBackend()
            backend._device_path = PATH
            client = SimpleNamespace(_backend=backend, is_connected=False,
                disconnected_callback=disconnected_callback,
                services=[SimpleNamespace(uuid=SERVICE_UUID, characteristics=[
                    SimpleNamespace(uuid=NOTIFY_UUID, handle=17, properties=['notify'], descriptors=[])])])
            async def connect():
                client.is_connected = True
            async def disconnect():
                client.is_connected = False
            client.connect = AsyncMock(side_effect=connect)
            client.disconnect = AsyncMock(side_effect=disconnect)
            return client
        transport = BleakGattTransport(SimpleNamespace(address=ADDRESS), client_factory=factory,
                                       esphome_backend_type=ESPHomeBackend)
        transport._bluez._bluez_backend_type = BlueZBackend
        transport._bluez.check_before_connect = AsyncMock()
        transport._bluez._start_monitor = Mock()
        return transport

    async def check_result(self, factory, create, kind, transition):
        loop = asyncio.get_running_loop()
        previous = loop.get_task_factory()
        transport = create()
        entered, release = asyncio.Event(), asyncio.Event()
        pending = None
        client = backend = None
        disconnected = Mock()
        loop.set_task_factory(factory)
        try:
            await transport.connect(disconnected)
            await transport.discover_services()
            owner = transport._owner
            client, backend = owner.client, owner.backend
            support = owner.support
            original_mtu = support.read_mtu
            async def delayed(*args, **kwargs):
                entered.set()
                await release.wait()
                return 64 if kind == 'mtu' else bytearray(b'old')
            if kind == 'read':
                client.read_gatt_char = delayed
                operation = transport.read(NOTIFY_UUID)
            elif kind == 'write':
                client.write_gatt_char = delayed
                operation = transport.write(NOTIFY_UUID, b'old')
            else:
                support.read_mtu = delayed
                operation = transport.get_mtu_size()
            pending = asyncio.create_task(operation)
            await asyncio.wait_for(entered.wait(), 1)
            if transition == 'link down':
                client.is_connected = False
            elif transition == 'loss callback':
                client.is_connected = False
                client.disconnected_callback(client)
                disconnected.assert_called_once_with(0)
            elif transition in ('close', 'reconnect'):
                await transport.disconnect()
                if transition == 'reconnect':
                    await transport.connect(Mock())
                    await transport.discover_services()
                    self.assertIsNot(transport._owner, owner)
            elif transition == 'backend replaced':
                client._backend = type(backend)()
            release.set()
            if transition == 'stable':
                result = await pending
                self.assertEqual(result, {'read': b'old', 'write': None, 'mtu': 64}[kind])
                if kind == 'read':
                    self.assertIs(type(result), bytes)
            elif kind == 'mtu':
                self.assertIsNone(await pending)
            else:
                with self.assertRaises(ConnectionLost):
                    await pending
            support.read_mtu = original_mtu
            if transition == 'reconnect':
                new_client = transport._client
                new_client.read_gatt_char = AsyncMock(return_value=b'new')
                new_client.write_gatt_char = AsyncMock()
                client.disconnected_callback(client)
                self.assertEqual(await transport.read(NOTIFY_UUID), b'new')
                await transport.write(NOTIFY_UUID, b'new')
                new_client.write_gatt_char.assert_awaited_once()
                self.assertIs(transport._client, new_client)
            if transition != 'loss callback':
                disconnected.assert_not_called()
        finally:
            release.set()
            if pending is not None:
                await asyncio.gather(pending, return_exceptions=True)
            if client is not None:
                client._backend = backend
            try:
                await transport.disconnect()
            finally:
                loop.set_task_factory(previous)


class ProxyTeardownMatrix(unittest.IsolatedAsyncioTestCase):
    async def test_failed_cleanup_steps_and_global_ownership(self):
        for factory in task_factories():
            for async_stop in (False, True):
                for failed_steps in ((), ('api',), ('bluetooth',), ('api', 'bluetooth')):
                    for replace_global in (False, True):
                        with self.subTest(factory=factory, async_stop=async_stop,
                                          failures=failed_steps, replace_global=replace_global):
                            await self.check_cleanup(factory, async_stop, failed_steps, replace_global)

    async def check_cleanup(self, factory, async_stop, failed_steps, replace_global):
        deps = FakeProxyDeps()
        original_global = deps.manager
        foreign = object()
        events = []
        counts = {'api': 0, 'bluetooth': 0}
        def stop_step(name):
            counts[name] += 1
            events.append(name)
            if name in failed_steps and counts[name] == 1:
                raise OSError(name + ' failure')
        async def api_stop(_):
            stop_step('api')
        def bt_stop(_):
            if async_stop:
                async def finish():
                    await asyncio.sleep(0)
                    stop_step('bluetooth')
                return finish()
            stop_step('bluetooth')
        api_cls = deps.modules['bleak_esphome'].APIConnectionManager
        bt_cls = deps.modules['habluetooth'].BluetoothManager
        loop = asyncio.get_running_loop()
        previous = loop.get_task_factory()
        with patch.dict(sys.modules, deps.modules), patch.object(api_cls, 'stop', api_stop), patch.object(bt_cls, 'async_stop', bt_stop):
            loop.set_task_factory(factory)
            proxy = ESPHomeProxy('offline.invalid')
            try:
                await proxy.__aenter__()
                old_bluetooth = proxy._bluetooth
                if replace_global:
                    deps.manager = foreign
                if failed_steps:
                    with self.assertRaises(OSError):
                        await proxy.__aexit__()
                    self.assertIs(proxy._bluetooth, old_bluetooth)
                    self.assertIsNone(proxy._manager)
                    with self.assertRaises(RuntimeError):
                        await proxy.__aenter__()
                    with self.assertRaises(RuntimeError):
                        await ESPHomeProxy('other.invalid').__aenter__()
                await proxy.__aexit__()
                self.assertIsNone(proxy._bluetooth)
                self.assertIsNone(proxy._cleanup_action)
                self.assertEqual(counts, {name: 1 + (name in failed_steps) for name in counts})
                self.assertEqual(events[:2], ['api', 'bluetooth'])
                self.assertIs(deps.manager, foreign if replace_global else original_global)
                await proxy.__aexit__()
                self.assertEqual(counts, {name: 1 + (name in failed_steps) for name in counts})
                async with ESPHomeProxy('other.invalid'):
                    pass
                self.assertIs(deps.manager, foreign if replace_global else original_global)
            finally:
                try:
                    await proxy.__aexit__()
                finally:
                    loop.set_task_factory(previous)
