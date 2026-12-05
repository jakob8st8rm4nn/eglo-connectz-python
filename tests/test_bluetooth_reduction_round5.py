"""Round five: connection publication and cleanup invariants (offline)."""
import asyncio
import unittest
from unittest.mock import patch

from awox import AwoXMeshSession, ConnectionLost
from awox.connection import MeshConnection
from test_session_operations import CREDS, FakeTransport


class ReductionRoundFive(unittest.IsolatedAsyncioTestCase):
    async def test_link_loss_after_mesh_setup_before_session_publication(self):
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        real_connect = MeshConnection.connect
        factories = [None]
        if hasattr(asyncio, 'eager_task_factory'):
            factories.append(asyncio.eager_task_factory)
        for factory in factories:
            with self.subTest(factory=factory):
                transport = FakeTransport()
                session = AwoXMeshSession(lambda: transport, CREDS)
                losses = []

                async def connect_then_lose(connection):
                    await real_connect(connection)
                    self.assertTrue(connection.connected)

                    def lose():
                        transport.connected = False
                        transport.loss(0)
                        losses.append(connection.connected)

                    # Queued before the setup task completes, but executed
                    # after initialize() has checked connection.connected.
                    loop.call_soon(lose)

                try:
                    loop.set_task_factory(factory)
                    with patch.object(MeshConnection, 'connect', connect_then_lose):
                        with self.assertRaises(ConnectionLost):
                            await session.connect()
                    self.assertEqual(losses, [False])
                    self.assertFalse(session.connected)
                    self.assertIsNone(session._connection)
                    await session.disconnect(wait_for_cleanup=True)
                    self.assertEqual(transport.disconnects, 1)
                    # No abandoned task may prevent a later explicit connect.
                    await session.connect()
                    self.assertTrue(session.connected)
                finally:
                    loop.set_task_factory(original_factory)
                    await session.disconnect(wait_for_cleanup=True)

    async def test_loss_unpublishes_before_reentrant_connect(self):
        class BlockingClose(FakeTransport):
            async def disconnect(self):
                cleanup_started.set()
                await release_cleanup.wait()
                await super().disconnect()

        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        factories = [None]
        if hasattr(asyncio, "eager_task_factory"):
            factories.append(asyncio.eager_task_factory)
        for factory in factories:
            with self.subTest(factory=factory):
                cleanup_started, release_cleanup = asyncio.Event(), asyncio.Event()
                old, replacement = BlockingClose(), FakeTransport()
                transports = iter((old, replacement))
                reconnected = []
                published_at_loss = []

                def lost():
                    published_at_loss.append((session._connection, session.connected))
                    reconnected.append(asyncio.create_task(session.connect()))

                session = AwoXMeshSession(lambda: next(transports), CREDS, on_disconnect=lost)
                try:
                    loop.set_task_factory(factory)
                    await session.connect()
                    old_loss = old.loss
                    old.connected = False
                    old_loss(0)
                    await asyncio.wait_for(cleanup_started.wait(), 1)
                    self.assertEqual(published_at_loss, [(None, False)])
                    self.assertFalse(replacement.connected)
                    release_cleanup.set()
                    await asyncio.wait_for(reconnected[0], 1)
                    old_loss(0)
                    self.assertEqual(len(reconnected), 1)
                    self.assertTrue(session.connected)
                    self.assertEqual(old.disconnects, 1)
                finally:
                    loop.set_task_factory(original_factory)
                    release_cleanup.set()
                    if reconnected:
                        await asyncio.gather(*reconnected, return_exceptions=True)
                    await session.disconnect(wait_for_cleanup=True)

    async def test_lost_connection_cleanup_can_be_retried_explicitly(self):
        class FailingClose(FakeTransport):
            async def disconnect(self):
                if fail:
                    raise OSError("old link cleanup failed")
                await super().disconnect()

        old, replacement = FailingClose(), FakeTransport()
        transports = iter((old, replacement))
        session = AwoXMeshSession(lambda: next(transports), CREDS)
        fail = True
        try:
            await session.connect()
            old.connected = False
            old.loss(0)
            with self.assertRaisesRegex(OSError, "old link cleanup failed"):
                await session.connect()
            with self.assertRaisesRegex(ConnectionLost, "cleanup failed"):
                await session.connect()
            self.assertFalse(replacement.connected)
            fail = False
            await session.disconnect(wait_for_cleanup=True)
            await session.connect()
            self.assertTrue(replacement.connected)
            self.assertEqual(old.disconnects, 1)
        finally:
            fail = False
            await session.disconnect(wait_for_cleanup=True)

    async def test_cleanup_task_alone_blocks_connect_until_setup_settles(self):
        started, cancelled, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        peer = FakeTransport()
        attempts = []

        def factory():
            attempts.append(peer)
            return peer

        async def late_setup(connection):
            await connection.channel.connect(lambda _: None)
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()

        session = AwoXMeshSession(factory, CREDS)
        with patch.object(MeshConnection, "connect", late_setup):
            pending = asyncio.create_task(session.connect())
            try:
                await asyncio.wait_for(started.wait(), 1)
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                await asyncio.wait_for(cancelled.wait(), 1)
                cleanup = session._cleanup_task
                self.assertFalse(cleanup.done())
                self.assertIsNone(session._cleanup_owner)
                with self.assertRaisesRegex(ConnectionLost, "cleanup is still pending"):
                    await session.connect()
                await session.disconnect()
                self.assertIs(session._cleanup_task, cleanup)
                self.assertEqual(attempts, [peer])
                self.assertEqual(peer.disconnects, 0)
                self.assertEqual(peer.writes, [])
            finally:
                release.set()
                await asyncio.gather(pending, return_exceptions=True)
                await session.disconnect(wait_for_cleanup=True)

        self.assertEqual(peer.disconnects, 1)
        self.assertFalse(peer.connected)
        self.assertIsNone(session._cleanup_owner)
        self.assertIsNone(session._cleanup_task)
        await session.connect()
        self.assertTrue(session.connected)
        await session.disconnect(wait_for_cleanup=True)

    async def test_successful_session_publication_and_cleanup(self):
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        factories = [None]
        if hasattr(asyncio, 'eager_task_factory'):
            factories.append(asyncio.eager_task_factory)
        for factory in factories:
            with self.subTest(factory=factory):
                transport = FakeTransport()
                session = AwoXMeshSession(lambda: transport, CREDS)
                try:
                    loop.set_task_factory(factory)
                    await session.connect()
                    self.assertTrue(session.connected)
                    await session.disconnect(wait_for_cleanup=True)
                    self.assertFalse(session.connected)
                    self.assertIsNone(session._cleanup_task)
                    self.assertIsNone(session._cleanup_owner)
                    self.assertEqual(transport.disconnects, 1)
                finally:
                    loop.set_task_factory(original_factory)
                    await session.disconnect(wait_for_cleanup=True)

    async def test_notification_backend_admission_errors_and_success(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, Mock
        from awox._bleak_client import _BleakClientTransport, _ConnectionOwner
        from awox.frames import NOTIFY_UUID

        transport = _BleakClientTransport(SimpleNamespace(address='11:22:33:44:55:66'))
        backend = object()
        client = SimpleNamespace(_backend=backend)
        support = SimpleNamespace(start_notify=AsyncMock())
        callback = Mock()
        cases = (
            (None, ConnectionLost, 'transport has no connected notification backend'),
            (_ConnectionOwner(client=client, backend=backend), ConnectionLost,
             'transport has no connected notification backend'),
            (_ConnectionOwner(client=client, backend=object(), phase='active', support=support),
             RuntimeError, 'connected BLE backend changed unexpectedly'),
            (_ConnectionOwner(client=client, backend=backend, phase='active'), ConnectionLost,
             'transport has no connected notification backend'),
        )
        for owner, error, message in cases:
            with self.subTest(message=message, owner=owner):
                transport._owner = owner
                with self.assertRaisesRegex(error, message):
                    await transport.start_notify(NOTIFY_UUID, callback)
        support.start_notify.assert_not_awaited()
        transport._owner = _ConnectionOwner(client=client, backend=backend,
                                            phase='active', support=support)
        await transport.start_notify(NOTIFY_UUID, callback)
        support.start_notify.assert_awaited_once_with(transport._owner, NOTIFY_UUID, callback)
        with self.assertRaisesRegex(TypeError, 'notification callback must be callable'):
            await transport.start_notify(NOTIFY_UUID, None)
