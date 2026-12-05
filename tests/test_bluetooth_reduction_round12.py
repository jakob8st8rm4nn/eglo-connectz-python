"""Round 12: native BlueZ start ownership before synchronous application callbacks."""
import asyncio
import unittest
from unittest.mock import Mock

from awox.frames import NOTIFY_UUID
from awox.transport import ConnectionLost
import test_bluez_transport as bluez_tests


class ReductionRoundTwelve(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = bluez_tests.BleakTransportTests.asyncSetUp

    async def test_stop_from_early_native_callback_waits_for_start(self):
        factories = [None]
        if hasattr(asyncio, 'eager_task_factory'):
            factories.append(asyncio.eager_task_factory)
        for factory in factories:
            with self.subTest(factory=factory):
                await self.check_reentrant_stop(factory)

    async def check_reentrant_stop(self, factory):
        loop = asyncio.get_running_loop()
        original = loop.get_task_factory()
        self.client.read_gatt_descriptor.return_value = b'\x00\x00'
        self.client.stop_notify.reset_mock()
        entered, release = asyncio.Event(), asyncio.Event()
        calls, stopping = [], []

        async def start(_char, receive):
            calls.append('start entered')
            receive(self.notify, b'early')
            entered.set()
            await release.wait()
            calls.append('start finished')

        def callback(_packet):
            stopping.append(asyncio.create_task(self.transport.stop_notify(NOTIFY_UUID)))

        async def stop(_char):
            calls.append('stop')

        self.client.start_notify.side_effect = start
        self.client.stop_notify.side_effect = stop
        loop.set_task_factory(factory)
        starting = asyncio.create_task(self.transport.start_notify(NOTIFY_UUID, callback))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            # Allow the stop caller to enter the native stop path if unguarded.
            for _ in range(3):
                await asyncio.sleep(0)
        finally:
            release.set()
            outcomes = await asyncio.gather(starting, *stopping, return_exceptions=True)
            loop.set_task_factory(original)
        self.assertEqual(calls, ['start entered', 'start finished', 'stop'])
        self.assertIsInstance(outcomes[0], ConnectionLost)
        self.assertIsNone(outcomes[1])
        self.assertIsNone(self.transport._notification)
        self.client.start_notify.side_effect = None
        self.client.stop_notify.side_effect = None
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        await self.transport.stop_notify(NOTIFY_UUID)

    async def test_disconnect_from_early_native_callback_drains_start(self):
        factories = [None]
        if hasattr(asyncio, 'eager_task_factory'):
            factories.append(asyncio.eager_task_factory)
        for factory in factories:
            with self.subTest(factory=factory):
                await self.check_reentrant_disconnect(factory)

    async def check_reentrant_disconnect(self, factory):
        await self.transport.connect(Mock())
        await self.transport.discover_services()
        loop = asyncio.get_running_loop()
        original = loop.get_task_factory()
        self.client.read_gatt_descriptor.return_value = b'\x00\x00'
        entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
        closing = []
        owner = self.transport._owner

        async def start(_char, receive):
            receive(self.notify, b'early')
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()

        def callback(_packet):
            closing.append(asyncio.create_task(self.transport.disconnect()))

        self.client.start_notify.side_effect = start
        loop.set_task_factory(factory)
        starting = asyncio.create_task(self.transport.start_notify(NOTIFY_UUID, callback))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            for _ in range(5):
                await asyncio.sleep(0)
            still_owned = self.transport._owner is owner
            cleanup_pending = not closing[0].done()
            cancellation_seen = cancelled.is_set()
            cancellation_owned = tuple(owner.native_tasks.values()) == (True,)
        finally:
            release.set()
            outcomes = await asyncio.gather(starting, *closing, return_exceptions=True)
            loop.set_task_factory(original)
        self.assertTrue(still_owned)
        self.assertTrue(cleanup_pending)
        self.assertTrue(cancellation_seen)
        self.assertTrue(cancellation_owned)
        self.assertIsInstance(outcomes[0], ConnectionLost)
        self.assertIsNone(outcomes[1])
        self.assertIsNone(self.transport._owner)
        self.client.start_notify.side_effect = None

    async def test_disconnect_from_native_stop_callback_drains_stop(self):
        factories = [None]
        if hasattr(asyncio, 'eager_task_factory'):
            factories.append(asyncio.eager_task_factory)
        for factory in factories:
            with self.subTest(factory=factory):
                await self.check_reentrant_stop_disconnect(factory)

    async def check_reentrant_stop_disconnect(self, factory):
        loop = asyncio.get_running_loop()
        original = loop.get_task_factory()
        self.client.read_gatt_descriptor.return_value = b'\x00\x00'
        self.client.is_connected = True
        entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
        closing = []

        def lost(_status):
            closing.append(asyncio.create_task(self.transport.disconnect()))

        await self.transport.connect(lost)
        await self.transport.discover_services()
        await self.transport.start_notify(NOTIFY_UUID, Mock())
        owner = self.transport._owner
        callback = self.factory.call_args.kwargs['disconnected_callback']

        async def stop(_char):
            self.client.is_connected = False
            callback(self.client)
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()

        self.client.stop_notify.side_effect = stop
        loop.set_task_factory(factory)
        stopping = asyncio.create_task(self.transport.stop_notify(NOTIFY_UUID))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            for _ in range(5):
                await asyncio.sleep(0)
            still_owned = self.transport._owner is owner
            cleanup_pending = not closing[0].done()
            cancellation_seen = cancelled.is_set()
            cancellation_owned = tuple(owner.native_tasks.values()) == (True,)
        finally:
            release.set()
            outcomes = await asyncio.gather(stopping, *closing, return_exceptions=True)
            loop.set_task_factory(original)
        self.assertTrue(still_owned)
        self.assertTrue(cleanup_pending)
        self.assertTrue(cancellation_seen)
        self.assertTrue(cancellation_owned)
        self.assertEqual(outcomes, [None, None])
        self.assertIsNone(self.transport._owner)
        self.client.stop_notify.side_effect = None

    async def test_native_task_cancelled_before_execution_remains_owned_until_done(self):
        loop = asyncio.get_running_loop()
        original = loop.get_task_factory()
        loop.set_task_factory(None)
        called = Mock()
        owner = self.transport._owner

        async def operation():
            called()

        try:
            task = self.transport._bluez._track_native_task(owner, operation)
            self.assertIn(task, owner.native_tasks)
            await self.transport.disconnect()
            self.assertTrue(task.cancelled())
            self.assertFalse(owner.native_tasks)
            self.assertIsNone(self.transport._owner)
            called.assert_not_called()
        finally:
            loop.set_task_factory(original)

    async def test_early_native_callback_is_delivered_without_additional_loop_turn(self):
        factories = [None]
        if hasattr(asyncio, 'eager_task_factory'):
            factories.append(asyncio.eager_task_factory)
        for factory in factories:
            with self.subTest(factory=factory):
                await self.transport.connect(Mock())
                await self.transport.discover_services()
                self.client.read_gatt_descriptor.return_value = b'\x00\x00'
                received = Mock()

                async def start(_char, receive):
                    receive(self.notify, b'early')
                    received.assert_called_once_with(b'early')

                self.client.start_notify.side_effect = start
                loop = asyncio.get_running_loop()
                original = loop.get_task_factory()
                try:
                    loop.set_task_factory(factory)
                    await self.transport.start_notify(NOTIFY_UUID, received)
                    self.assertFalse(self.transport._owner.native_tasks)
                    await self.transport.stop_notify(NOTIFY_UUID)
                finally:
                    loop.set_task_factory(original)
                    self.client.start_notify.side_effect = None
