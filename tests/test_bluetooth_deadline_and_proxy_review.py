"""Offline review probes: eager deadline accounting and standalone teardown."""
import asyncio
import sys
import time
import unittest
from unittest.mock import Mock, patch

from awox.connection import MeshConnection
from awox.authentication import Credentials
from awox.esphome_proxy import ESPHomeProxy
from awox.transport import GattChannel, GattOperation, OperationKind
from test_proxy_cleanup_disconnect_validation import FakeProxyDeps


@unittest.skipUnless(hasattr(asyncio, 'eager_task_factory'), 'Python 3.12+ eager task factory')
class DeadlineReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_gatt_watchdog_deducts_eager_start_time(self):
        class Backend:
            async def connect(self, callback):
                pass
            async def disconnect(self):
                pass
            async def read(self, characteristic):
                time.sleep(.04)
                await asyncio.sleep(0)
                return b'ok'

        channel = GattChannel(Backend(), operation_timeout=.2)
        await channel.connect(Mock())
        loop = asyncio.get_running_loop()
        original = loop.get_task_factory()
        try:
            loop.set_task_factory(asyncio.eager_task_factory)
            with patch('asyncio.wait', wraps=asyncio.wait) as wait:
                self.assertEqual(await channel.execute(GattOperation(OperationKind.READ, 'test')), b'ok')
                self.assertLess(wait.call_args.kwargs['timeout'], .18)
        finally:
            loop.set_task_factory(original)
            await channel.close()

    async def test_mesh_setup_deducts_eager_start_time(self):
        connection = MeshConnection(object(), Credentials('example', 'password'), connect_timeout=.2)
        async def setup():
            time.sleep(.04)
            await asyncio.sleep(0)
            return 'ok'
        loop = asyncio.get_running_loop()
        original = loop.get_task_factory()
        try:
            loop.set_task_factory(asyncio.eager_task_factory)
            with patch('asyncio.wait', wraps=asyncio.wait) as wait:
                self.assertEqual(await connection._await_setup(setup()), 'ok')
                self.assertLess(wait.call_args.kwargs['timeout'], .18)
        finally:
            loop.set_task_factory(original)

    async def test_proxy_start_deducts_eager_start_time(self):
        deps = FakeProxyDeps()
        async def start(manager):
            time.sleep(.04)
            await asyncio.sleep(0)
        loop = asyncio.get_running_loop()
        original = loop.get_task_factory()
        proxy = ESPHomeProxy('offline.example')
        with patch.dict(sys.modules, deps.modules), patch.object(deps.modules['bleak_esphome'].APIConnectionManager, 'start', start):
            try:
                loop.set_task_factory(asyncio.eager_task_factory)
                with patch('asyncio.wait', wraps=asyncio.wait) as wait:
                    await proxy.__aenter__()
                    self.assertLess(wait.call_args.kwargs['timeout'], 29.98)
            finally:
                loop.set_task_factory(original)
                await proxy.__aexit__(None, None, None)

    async def test_close_deadline_starts_before_eager_disconnect(self):
        class Backend:
            async def connect(self, callback):
                pass
            async def disconnect(self):
                time.sleep(.04)
                await asyncio.sleep(0)
        channel = GattChannel(Backend(), operation_timeout=.2)
        await channel.connect(Mock())
        loop = asyncio.get_running_loop()
        original = loop.get_task_factory()
        try:
            loop.set_task_factory(asyncio.eager_task_factory)
            with patch('asyncio.wait', wraps=asyncio.wait) as wait:
                await channel.close()
                self.assertLess(wait.call_args.kwargs['timeout'], .18)
        finally:
            loop.set_task_factory(original)


class ProxyReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_sync_unsubscribe_cancel_does_not_skip_other_cleanup(self):
        deps = FakeProxyDeps()
        proxy = ESPHomeProxy('offline.example')
        cancel = Mock(side_effect=asyncio.CancelledError)
        other = Mock()
        with patch.dict(sys.modules, deps.modules):
            await proxy.__aenter__()
            proxy._unregister_per_address = {'a': cancel, 'b': other}
            try:
                await proxy.__aexit__(None, None, None)
                other.assert_called_once_with()
                self.assertIn('api.stop', deps.events)
                self.assertIn('bluetooth.stop', deps.events)
            finally:
                await proxy.__aexit__(None, None, None)

    async def test_advertisement_setup_error_survives_failed_cleanup(self):
        deps = FakeProxyDeps(stop_error=OSError('stop failed'))
        proxy = ESPHomeProxy('offline.example')
        with patch.dict(sys.modules, deps.modules), patch.object(proxy, '_start_advertisement_callbacks', side_effect=ValueError('advertisement setup failed')):
            try:
                with self.assertRaisesRegex(ValueError, 'advertisement setup failed'):
                    await proxy.__aenter__()
                self.assertIsNotNone(proxy._bluetooth)
            finally:
                deps.stop_error = None
                await proxy.__aexit__(None, None, None)
