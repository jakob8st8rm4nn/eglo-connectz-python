"""Round 15: the confirmed proxy-loss rule applies to detached HA backends too."""
import asyncio
import unittest
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from awox import BleakGattTransport, ESPHomeNoCCCDTransport
from awox.transport import ConnectionLost, GattChannel
from _bleak_test_support import seed_client
from test_bluetooth_reduction_equivalence import task_factories
from test_esphome_no_cccd_transport import (
    APIConnectionError, ConnectionNotEstablishedAPIError, FakeBackend,
    mock_api_errors,
)


DEVICE = SimpleNamespace(address='11:22:33:44:55:66')


def make_transport(automatic, factory=None):
    if automatic:
        transport = BleakGattTransport(DEVICE, client_factory=factory or Mock(),
                                       esphome_backend_type=FakeBackend)
        transport._bluez._bluez_backend_type = None
        return transport
    return ESPHomeNoCCCDTransport(DEVICE, client_factory=factory,
                                 backend_type=FakeBackend)


class DetachedProxyCleanupMatrix(unittest.IsolatedAsyncioTestCase):
    async def test_detached_and_attached_cleanup_have_same_error_policy(self):
        # Backend and wrapper must be down before AND after; API-loss evidence
        # and released scanner tracking are required. No arbitrary error swallowing.
        cases = (
            (False, False, False, False, None, None, ConnectionNotEstablishedAPIError, True),
            (False, False, False, False, False, None, APIConnectionError, True),
            (False, False, False, False, True, None, APIConnectionError, False),
            (False, False, False, False, None, None, APIConnectionError, False),
            (True, False, False, False, False, None, ConnectionNotEstablishedAPIError, False),
            (False, True, False, False, False, None, ConnectionNotEstablishedAPIError, False),
            (False, False, True, False, False, None, ConnectionNotEstablishedAPIError, False),
            (False, False, False, True, False, None, ConnectionNotEstablishedAPIError, False),
            (False, False, False, False, False, object(), ConnectionNotEstablishedAPIError, False),
            (0, False, False, False, False, None, ConnectionNotEstablishedAPIError, False),
            (False, False, False, False, False, None, OSError, False),
            (False, False, False, False, False, None, asyncio.CancelledError, False),
        )
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        try:
            for task_factory in task_factories():
                loop.set_task_factory(task_factory)
                for automatic in (False, True):
                    for detached in (False, True):
                        for index, case in enumerate(cases):
                            # Cancellation has no chained variant.
                            chains = (False,) if case[-2] is asyncio.CancelledError else (False, True)
                            for chained in chains:
                                with self.subTest(factory=task_factory, automatic=automatic,
                                                  detached=detached, chained=chained, case=index):
                                    await self.check_policy(automatic, detached, chained, case)
            loop.set_task_factory(None)
            with self.subTest(case="wrapper state unknown after disconnect"):
                await self.check_policy(False, False, False, (
                    False, False, False, None, False, None, ConnectionNotEstablishedAPIError, False,
                ))
        finally:
            loop.set_task_factory(original_factory)

    async def check_policy(self, automatic, detached, chained, case):
        before_backend, before_wrapper, after_backend, after_wrapper, api_up, scanner, error_type, accepted = case
        transport = make_transport(automatic)
        backend = FakeBackend()
        backend.is_connected = before_backend
        backend._client = SimpleNamespace(is_connected=api_up)
        client = SimpleNamespace(_backend=backend, is_connected=before_wrapper,
                                 _connected_scanner=scanner)
        seed_client(transport, client)
        owner = transport._owner
        if detached:
            client._backend = None
        error = error_type('native disconnect failure')
        # CancelledError is a BaseException, not a wrapped API failure.
        chained = chained and error_type is not asyncio.CancelledError
        outer = RuntimeError('BLE wrapper error') if chained else error

        async def fail():
            backend.is_connected, client.is_connected = after_backend, after_wrapper
            if chained:
                raise outer from error
            raise error

        backend.disconnect = AsyncMock(side_effect=fail)
        client.disconnect = AsyncMock(side_effect=fail)
        target = backend if detached else client
        other = client if detached else backend
        try:
            with mock_api_errors():
                if accepted:
                    await transport.disconnect()
                    self.assertIsNone(transport._owner)
                else:
                    with self.assertRaises(type(outer)) as caught:
                        await transport.disconnect()
                    self.assertIs(caught.exception, outer)
                    self.assertIs(transport._owner, owner)
                    self.assertIs(owner.client, client)
                    self.assertTrue(owner.close_required)
                    self.assertIsNone(transport._client)
                target.disconnect.assert_awaited_once_with()
                other.disconnect.assert_not_awaited()
        finally:
            # Explicit retry succeeds after the native error has been resolved.
            target.disconnect.side_effect = None
            await transport.disconnect()
            self.assertIsNone(transport._owner)

    async def test_failed_ha_connect_can_reconnect_after_confirmed_api_loss(self):
        for task_factory in task_factories():
            for automatic in (False, True):
                for error_type in (ConnectionNotEstablishedAPIError, APIConnectionError):
                    with self.subTest(factory=task_factory, automatic=automatic, error=error_type):
                        await self.check_reconnect(task_factory, automatic, error_type)

    async def check_reconnect(self, task_factory, automatic, error_type):
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        backend = FakeBackend()
        backend.is_connected = False
        backend._client = SimpleNamespace(is_connected=False)
        native_error = error_type('proxy unavailable')
        connect_error = OSError('HA connect failed')

        async def disconnect_backend():
            raise RuntimeError('native BLE error') from native_error

        backend.disconnect = AsyncMock(side_effect=disconnect_backend)

        @dataclass
        class Route:
            client: object

        class FailedWrapper:
            _backend = None
            _connected_scanner = None

            @property
            def is_connected(self):
                return self._backend is not None and self._backend.is_connected

            def _async_get_best_available_backend_and_device(self, manager):
                return Route(lambda: backend)

            async def connect(self):
                self._backend = self._async_get_best_available_backend_and_device(None).client()
                self._backend = None
                raise connect_error

            async def disconnect(self):
                raise AssertionError('detached wrapper cannot close the retained backend')

        failed = FailedWrapper()
        next_backend = FakeBackend()
        next_client = SimpleNamespace(_backend=next_backend, is_connected=False)

        async def next_connect():
            next_client.is_connected = True
            next_backend.is_connected = True

        async def next_disconnect():
            next_client.is_connected = False
            next_backend.is_connected = False

        next_client.connect = AsyncMock(side_effect=next_connect)
        next_client.disconnect = AsyncMock(side_effect=next_disconnect)
        factory = Mock(side_effect=[failed, next_client])
        transport = make_transport(automatic, factory)
        channel = GattChannel(transport, operation_timeout=1)
        loop.set_task_factory(task_factory)
        try:
            with mock_api_errors():
                with self.assertRaises(OSError) as caught:
                    await channel.connect(Mock())
                self.assertIs(caught.exception, connect_error)
                self.assertNotIn('_async_get_best_available_backend_and_device', vars(failed))
                self.assertFalse(channel.active)
                self.assertIsNone(transport._owner)
                self.assertIsNone(channel._closing_task.exception())
                backend.disconnect.assert_awaited_once_with()
                # No explicit retry should be necessary: API loss was confirmed.
                await channel.connect(Mock())
                self.assertTrue(channel.active)
                self.assertIs(transport._client, next_client)
                await channel.close()
                next_client.disconnect.assert_awaited_once_with()
        finally:
            backend.disconnect.side_effect = None
            try:
                await channel.close()
            finally:
                loop.set_task_factory(original_factory)


class MeshSetupMatrix(unittest.IsolatedAsyncioTestCase):
    async def test_native_setup_abort_matrix(self):
        """No abandoned setup may authenticate or publish a late connection."""
        for task_factory in task_factories():
            for phase in ('connect', 'discover'):
                for trigger in ('caller cancel', 'explicit disconnect', 'timeout'):
                    for outcome in ('late success', 'late failure'):
                        with self.subTest(factory=task_factory, phase=phase,
                                          trigger=trigger, outcome=outcome):
                            await self.check_setup(task_factory, phase, trigger, outcome)

    async def check_setup(self, task_factory, phase, trigger, outcome):
        from awox.connection import MeshConnection
        from test_session_operations import CREDS, FakeTransport

        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        native = FakeTransport()
        mesh = MeshConnection(native, CREDS, connect_timeout=.025 if trigger == 'timeout' else 1,
                              operation_timeout=1)
        entered, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        method = 'connect' if phase == 'connect' else 'discover_services'
        original = getattr(native, method)
        connect = closing = None

        async def late(*args):
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
            result = await original(*args)
            if outcome == 'late failure':
                raise OSError('native setup failed after abandonment')
            return result

        setattr(native, method, late)
        loop.set_task_factory(task_factory)
        try:
            connect = asyncio.create_task(mesh.connect())
            await asyncio.wait_for(entered.wait(), 1)
            if trigger == 'caller cancel':
                connect.cancel()
            elif trigger == 'explicit disconnect':
                closing = asyncio.create_task(mesh.disconnect())
            expected = asyncio.TimeoutError if trigger == 'timeout' else asyncio.CancelledError
            with self.assertRaises(expected):
                await asyncio.wait_for(asyncio.shield(connect), 1)
            self.assertTrue(cancelled.is_set())
            self.assertFalse(mesh.connected)
            self.assertFalse(mesh.login_accepted)
            self.assertEqual(native.writes, [])
            cleanup = mesh._setup_cleanup
            self.assertIsNotNone(cleanup)
            self.assertFalse(cleanup.done())
            if closing is None:
                with self.assertRaisesRegex(ConnectionLost, 'cleanup is still pending'):
                    await mesh.connect()
            else:
                self.assertFalse(closing.done())
            release.set()
            await asyncio.wait_for(asyncio.shield(cleanup), 1)
            if closing is not None:
                await asyncio.wait_for(closing, 1)
            else:
                await mesh.disconnect()
            self.assertFalse(native.connected)
            self.assertFalse(mesh.connected)
            self.assertIsNone(mesh._setup_cleanup)
            self.assertEqual(native.writes, [])
            # Reconnect normally, without reuse of stale setup results.
            setattr(native, method, original)
            mesh._connect_timeout = 1
            await mesh.connect()
            self.assertTrue(mesh.connected)
            self.assertTrue(native.connected)
        finally:
            release.set()
            setattr(native, method, original)
            try:
                for task in (connect, closing, mesh._setup_cleanup):
                    if task is not None:
                        await asyncio.gather(task, return_exceptions=True)
                await mesh.disconnect()
            finally:
                loop.set_task_factory(original_factory)


class ProxyStartupMatrix(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_exit_preserves_native_start_outcome(self):
        for task_factory in task_factories():
            for trigger in ('caller cancel', 'explicit exit'):
                for outcome in ('success', 'failure', 'typed abort'):
                    with self.subTest(factory=task_factory, trigger=trigger, outcome=outcome):
                        await self.check_start(task_factory, trigger, outcome)

    async def check_start(self, task_factory, trigger, outcome):
        import sys
        from unittest.mock import patch
        from awox import ESPHomeProxy
        from test_proxy_cleanup_disconnect_validation import FakeProxyDeps

        deps = FakeProxyDeps()
        original_global = deps.manager
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        entered, release, completed, second_stop = (asyncio.Event() for _ in range(4))
        calls = []

        class StartAborted(Exception):
            pass

        native_error = StartAborted('start aborted by stop') if outcome == 'typed abort' else OSError('late start failure')
        api_cls = deps.modules['bleak_esphome'].APIConnectionManager
        deps.modules['bleak_esphome'].ESPHomeStartAborted = StartAborted

        async def start(_):
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            finally:
                completed.set()
            if outcome != 'success':
                raise native_error

        async def stop(manager):
            calls.append(manager)
            release.set()
            if len(calls) == 2:
                second_stop.set()

        proxy = ESPHomeProxy('offline.invalid')
        opening = None
        with patch.dict(sys.modules, deps.modules), patch.object(api_cls, 'start', start), patch.object(api_cls, 'stop', stop):
            loop.set_task_factory(task_factory)
            try:
                opening = asyncio.create_task(proxy.__aenter__())
                await asyncio.wait_for(entered.wait(), 1)
                manager = proxy._manager
                if trigger == 'caller cancel':
                    opening.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(asyncio.shield(opening), 1)
                else:
                    await proxy.__aexit__()
                    expected = RuntimeError if outcome == 'success' else type(native_error)
                    with self.assertRaises(expected) as caught:
                        await asyncio.wait_for(asyncio.shield(opening), 1)
                    if outcome != 'success':
                        self.assertIs(caught.exception, native_error)
                await asyncio.wait_for(completed.wait(), 1)
                if outcome != 'typed abort':
                    await asyncio.wait_for(second_stop.wait(), 1)
                # Give already-queued callbacks the opportunity to finish.
                for _ in range(4):
                    await asyncio.sleep(0)
                await proxy.__aexit__()
                self.assertEqual(calls, [manager] * (1 if outcome == 'typed abort' else 2))
                self.assertIsNone(proxy._bluetooth)
                self.assertIsNone(proxy._manager)
                self.assertFalse(proxy._late_stops)
                self.assertIs(deps.manager, original_global)
            finally:
                release.set()
                try:
                    if opening is not None:
                        await asyncio.gather(opening, return_exceptions=True)
                    await proxy.__aexit__()
                finally:
                    loop.set_task_factory(original_factory)
