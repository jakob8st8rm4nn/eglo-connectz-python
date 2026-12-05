"""Round six: mesh readiness and native teardown equivalence (offline)."""
import asyncio
import unittest
from unittest.mock import Mock

from awox.connection import MeshConnection
from awox.frames import NOTIFY_UUID
from test_session_operations import CREDS, FakeTransport


def task_factories():
    yield None
    if hasattr(asyncio, 'eager_task_factory'):
        yield asyncio.eager_task_factory


class ReductionRoundSix(unittest.IsolatedAsyncioTestCase):
    async def test_mesh_reconnect_is_not_ready_until_receive_activation(self):
        """The lower-level channel can close without a physical loss callback."""
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        for task_factory in task_factories():
            with self.subTest(factory=task_factory):
                transport = FakeTransport()
                mesh = MeshConnection(transport, CREDS)
                original_start = transport.start_notify
                original_write = transport.write
                observed = []

                async def start(characteristic, callback):
                    observed.append(('subscribe', mesh.login_accepted, mesh.connected))
                    await original_start(characteristic, callback)

                async def write(characteristic, data, response):
                    if characteristic == NOTIFY_UUID:
                        observed.append(('activate', mesh.login_accepted, mesh.connected))
                    await original_write(characteristic, data, response)

                try:
                    loop.set_task_factory(task_factory)
                    await mesh.connect()
                    self.assertTrue(mesh.connected)
                    # Explicit GATT teardown does not call MeshConnection._on_disconnect.
                    await mesh.channel.close()
                    self.assertFalse(mesh.connected)
                    transport.start_notify = start
                    transport.write = write
                    await mesh.connect()
                    self.assertEqual(observed, [('subscribe', True, False),
                                                ('activate', True, False)])
                    self.assertTrue(mesh.connected)
                    self.assertEqual(transport.disconnects, 1)
                finally:
                    loop.set_task_factory(original_factory)
                    await mesh.disconnect()

    async def test_mesh_physical_loss_and_reconnect_readiness(self):
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        for task_factory in task_factories():
            with self.subTest(factory=task_factory):
                transport = FakeTransport()
                mesh = MeshConnection(transport, CREDS)
                loss = Mock()
                mesh.set_disconnect_observer(loss)
                original_start = transport.start_notify
                observed = []

                async def start(characteristic, callback):
                    observed.append((mesh.login_accepted, mesh.connected))
                    await original_start(characteristic, callback)

                try:
                    loop.set_task_factory(task_factory)
                    await mesh.connect()
                    transport.connected = False
                    transport.loss(0)
                    transport.loss(0)
                    loss.assert_called_once_with()
                    self.assertFalse(mesh.connected)
                    transport.start_notify = start
                    await mesh.connect()
                    self.assertEqual(observed, [(True, False)])
                    self.assertTrue(mesh.connected)
                    loss.assert_called_once_with()
                finally:
                    loop.set_task_factory(original_factory)
                    await mesh.disconnect()

    async def test_cleanup_admission_matrix_on_all_connection_layers(self):
        from awox import AwoXMeshSession, ConnectionLost
        from awox.transport import GattChannel

        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        for task_factory in task_factories():
            for layer in ('gatt', 'mesh', 'session'):
                for state in ('absent', 'pending', 'success', 'failed', 'cancelled'):
                    with self.subTest(factory=task_factory, layer=layer, state=state):
                        transport = FakeTransport()
                        if layer == 'gatt':
                            owner = GattChannel(transport)
                            field = '_closing_task'
                            resource = 'transport disconnect'
                            failure = 'did not complete successfully'
                            connect = lambda: owner.connect(Mock())
                            close = owner.close
                        elif layer == 'mesh':
                            owner = MeshConnection(transport, CREDS)
                            field = '_setup_cleanup'
                            resource = 'connection setup cleanup'
                            failure = 'failed'
                            connect, close = owner.connect, owner.disconnect
                        else:
                            owner = AwoXMeshSession(lambda: transport, CREDS)
                            field = '_cleanup_task'
                            resource = 'connection cleanup'
                            failure = 'failed; call disconnect() explicitly'
                            connect, close = owner.connect, owner.disconnect
                        blocker = asyncio.Event()

                        async def prior_cleanup():
                            if state in ('pending', 'cancelled'):
                                await blocker.wait()
                            elif state == 'failed':
                                raise OSError('native cleanup failure')

                        task = None
                        try:
                            loop.set_task_factory(task_factory)
                            if state != 'absent':
                                task = asyncio.create_task(prior_cleanup())
                                if state == 'cancelled':
                                    task.cancel()
                                if state != 'pending':
                                    await asyncio.wait({task})
                                setattr(owner, field, task)
                            if state in ('pending', 'failed', 'cancelled'):
                                suffix = 'is still pending' if state == 'pending' else failure
                                with self.assertRaises(ConnectionLost) as caught:
                                    await connect()
                                self.assertEqual(str(caught.exception), f'previous {resource} {suffix}')
                                self.assertIs(getattr(owner, field), task)
                                self.assertIsNone(transport.loss)
                                self.assertEqual(transport.disconnects, 0)
                            else:
                                await connect()
                                self.assertTrue(transport.connected)
                                if layer != 'mesh':
                                    self.assertIsNone(getattr(owner, field))
                                else:
                                    self.assertIs(getattr(owner, field), task)
                        finally:
                            loop.set_task_factory(original_factory)
                            if task is not None:
                                if not task.done():
                                    task.cancel()
                                    await asyncio.wait({task})
                                if not task.cancelled():
                                    task.exception()
                            # Remove only the artificial prior cleanup injected by this test.
                            if getattr(owner, field) is task:
                                setattr(owner, field, None)
                            if transport.connected:
                                await close()

    async def test_proxy_start_error_survives_failed_stop_and_explicit_retry(self):
        import sys
        from unittest.mock import patch
        from awox import ESPHomeProxy
        from test_proxy_cleanup_disconnect_validation import FakeProxyDeps

        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        for task_factory in task_factories():
            with self.subTest(factory=task_factory):
                start_error = OSError('original startup failure')
                deps = FakeProxyDeps(start_error=start_error,
                                     stop_error=RuntimeError('native stop failure'),
                                     stop_is_async=True)
                original_manager = deps.manager
                proxy = ESPHomeProxy('offline.example')
                with patch.dict(sys.modules, deps.modules):
                    try:
                        loop.set_task_factory(task_factory)
                        with self.assertLogs('awox.esphome_proxy', 'ERROR'):
                            with self.assertRaises(OSError) as caught:
                                await proxy.__aenter__()
                        self.assertIs(caught.exception, start_error)
                        self.assertIsNot(deps.manager, original_manager)
                        self.assertEqual(deps.events.count('api.stop'), 1)
                        self.assertEqual(deps.events.count('bluetooth.stop.awaited'), 1)
                        self.assertIsNotNone(proxy._cleanup_action)
                        deps.stop_error = None
                        await proxy.__aexit__()
                        self.assertIs(deps.manager, original_manager)
                        self.assertEqual(deps.events.count('api.stop'), 2)
                        self.assertEqual(deps.events.count('bluetooth.stop.awaited'), 1)
                        self.assertIsNone(proxy._cleanup_action)
                        self.assertIsNone(proxy._cleanup_task)
                    finally:
                        loop.set_task_factory(original_factory)
                        deps.stop_error = None
                        await proxy.__aexit__()
