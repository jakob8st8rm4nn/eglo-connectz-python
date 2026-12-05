"""Behavioral guards for the GATT / routing / proxy responsibility split."""
import asyncio
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from awox.transport import CommunicationError, GattChannel, GattOperation, OperationKind
from awox.esphome_proxy import ESPHomeProxy
from awox import _bluez_routing
from test_proxy_cleanup_disconnect_validation import FakeProxyDeps


class GattBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_validation_snapshots_write_before_waiting_for_queue(self):
        backend = SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock(), write=AsyncMock())
        channel = GattChannel(backend)
        await channel.connect(Mock())
        data = bytearray(b'original')
        marker = Mock()
        try:
            async with channel.queue.lock:
                pending = asyncio.create_task(channel.execute(
                    GattOperation(OperationKind.WRITE, '1912', data), before_write=marker,
                ))
                await asyncio.sleep(0)
                backend.write.assert_not_awaited()
                marker.assert_not_called()
                data[:] = b'mutated!'
            await asyncio.wait_for(pending, 1)
            backend.write.assert_awaited_once_with('1912', b'original', True)
            marker.assert_called_once_with()
        finally:
            await channel.close()


    async def test_only_write_dispatch_runs_preparation(self):
        backend = SimpleNamespace(
            connect=AsyncMock(), disconnect=AsyncMock(), write=AsyncMock(),
            read=AsyncMock(return_value=bytearray(b'read')),
            start_notify=AsyncMock(), stop_notify=AsyncMock(),
            request_mtu=AsyncMock(return_value=64),
        )
        channel = GattChannel(backend)
        await channel.connect(Mock())
        marker, notify = Mock(), Mock()
        try:
            with patch.object(channel, "_invoke_operation", wraps=channel._invoke_operation) as invoke:
                for kind in OperationKind:
                    with self.subTest(kind=kind):
                        marker.reset_mock()
                        result = await channel.execute(
                            GattOperation(kind, '1912', b'write', mtu=64),
                            notification=notify, before_write=marker,
                        )
                        self.assertEqual(callable(invoke.call_args.args[-1]), kind == OperationKind.WRITE)
                        self.assertIsNone(channel._operation)
                        if kind is OperationKind.WRITE:
                            marker.assert_called_once_with()
                            backend.write.assert_awaited_once_with('1912', b'write', True)
                        else:
                            marker.assert_not_called()
                        if kind is OperationKind.READ:
                            self.assertEqual(result, b'read')
                            self.assertIs(type(result), bytes)
                        elif kind is OperationKind.MTU:
                            self.assertEqual(result, 64)
                        elif kind is OperationKind.ENABLE_NOTIFY:
                            callback = backend.start_notify.call_args.args[1]
                            callback(bytearray(b'packet'))
                            notify.assert_called_once_with(b'packet')
                        elif kind is OperationKind.DISABLE_NOTIFY:
                            callback(b'stale')
                            notify.assert_called_once_with(b'packet')
        finally:
            await channel.close()


class RoutingBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_link_check_accepts_only_explicit_false(self):
        client = SimpleNamespace(_backend=SimpleNamespace(), is_connected=False)
        for state in (None, True, False):
            with self.subTest(state=state), patch.object(
                _bluez_routing, '_direct_bluez_link_state', AsyncMock(return_value=state)
            ):
                if state is False:
                    await _bluez_routing.check_local_link(client)
                else:
                    with self.assertRaises(CommunicationError):
                        await _bluez_routing.check_local_link(client)


class ProxyBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_lookup_rechecks_context_after_synchronous_backend_result(self):
        proxy = ESPHomeProxy('offline.example')
        proxy._manager = object()
        factory = Mock()
        proxy._client_types = (factory, object)
        def lookup(*args):
            proxy._advertisement_epoch += 1
            return SimpleNamespace(address='AA:BB:CC:DD:EE:FF')
        proxy._bluetooth = SimpleNamespace(async_ble_device_from_address=lookup)
        with self.assertRaisesRegex(RuntimeError, 'context changed or closed'):
            await proxy.create_transport('AA:BB:CC:DD:EE:FF')
        factory.assert_not_called()

    async def test_late_api_start_success_failure_and_abort_share_cleanup_contract(self):
        class StartAborted(Exception):
            pass

        for error in (None, OSError("late startup failure"), StartAborted("stopped")):
            with self.subTest(error=error):
                deps = FakeProxyDeps()
                module = deps.modules['bleak_esphome']
                module.ESPHomeStartAborted = StartAborted
                entered, release = asyncio.Event(), asyncio.Event()

                async def start(manager):
                    entered.set()
                    await release.wait()
                    if error is not None:
                        raise error

                with patch.dict(sys.modules, deps.modules), patch.object(
                    module.APIConnectionManager, 'start', start
                ):
                    proxy = ESPHomeProxy('offline.example')
                    opening = asyncio.create_task(proxy.__aenter__())
                    try:
                        await asyncio.wait_for(entered.wait(), 1)
                        await proxy.__aexit__()
                        self.assertEqual(deps.events.count('api.stop'), 1)
                        release.set()
                        with self.assertRaises(type(error) if error is not None else RuntimeError) as caught:
                            await asyncio.wait_for(opening, 1)
                        if error is not None:
                            self.assertIs(caught.exception, error)
                        else:
                            self.assertIn('context closed during API setup', str(caught.exception))
                        self.assertEqual(deps.events.count('api.stop'),
                                         1 if isinstance(error, StartAborted) else 2)
                        self.assertIsNone(proxy._bluetooth)
                    finally:
                        release.set()
                        await asyncio.gather(opening, return_exceptions=True)
                        await proxy.__aexit__()
