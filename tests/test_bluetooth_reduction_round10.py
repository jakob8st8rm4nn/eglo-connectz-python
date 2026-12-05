"""Round ten: a late ESPHome start must use the existing registry guard."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from awox.frames import NOTIFY_UUID
from awox.transport import ConnectionLost
from test_bluetooth_reduction_round9 import cases, make_transport


class ReductionRoundTen(unittest.IsolatedAsyncioTestCase):
    async def test_late_subscription_respects_registry_conflict(self):
        for task_factory, transport_type, option in cases():
            for location in ('same', 'old', 'new'):
                with self.subTest(factory=task_factory, transport=transport_type.__name__,
                                  registry=location):
                    await self.check_late_start(task_factory, transport_type, option, location)

    async def test_late_subscription_without_conflict_keeps_cleanup_contract(self):
        for task_factory, transport_type, option in cases():
            with self.subTest(factory=task_factory, transport=transport_type.__name__):
                await self.check_late_start(task_factory, transport_type, option, None)

    async def test_conflict_appears_while_disconnect_waits_for_native_start(self):
        for task_factory, transport_type, option in cases():
            with self.subTest(factory=task_factory, transport=transport_type.__name__):
                await self.check_late_start(task_factory, transport_type, option, 'new',
                                            during_disconnect=True)

    async def check_late_start(self, task_factory, transport_type, option, location,
                               *, during_disconnect=False):
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        transport = make_transport(transport_type, option)
        entered, release, link_down = asyncio.Event(), asyncio.Event(), asyncio.Event()
        competitor, received = object(), Mock()
        calls, callbacks = [], []
        start = closing = None
        loop.set_task_factory(task_factory)
        try:
            await transport.connect(Mock())
            await transport.discover_services()
            client = transport._client
            backend = client._backend
            registry = backend._notify_cancels
            original_disconnect = client.disconnect

            async def close_link():
                await original_disconnect()
                link_down.set()

            native_disconnect = client.disconnect = AsyncMock(side_effect=close_link)

            async def remote_stop():
                calls.append('remote stop')

            def remove_callback():
                calls.append('remove')
                callbacks[0](0x12, b'stale')
                # Simulate a callback removal that is not always successful.
                if calls.count('remove') == 1:
                    raise OSError('local callback removal failed')

            async def subscribe(address, handle, callback, timeout):
                callbacks.append(callback)
                entered.set()
                await release.wait()
                return remote_stop, remove_callback

            backend.bluetooth_gatt_start_notify = subscribe
            start = asyncio.create_task(transport.start_notify(NOTIFY_UUID, received))
            await asyncio.wait_for(entered.wait(), 1)
            start.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await start
            registration = transport._notification
            native = registration.resource.subscription
            self.assertFalse(registration.valid)
            if during_disconnect:
                closing = asyncio.create_task(transport.disconnect())
                await asyncio.wait_for(link_down.wait(), 1)
                self.assertFalse(closing.done())
            if location in ('same', 'old'):
                registry[0x12] = competitor
            if location in ('old', 'new'):
                backend._notify_cancels = {0x12: competitor} if location == 'new' else {}
            active = backend._notify_cancels if location == 'new' else registry
            release.set()
            await asyncio.wait_for(asyncio.shield(native), 1)
            if location is not None:
                with self.assertRaisesRegex(ConnectionLost, 'another owner'):
                    if closing is None:
                        await transport.disconnect()
                    else:
                        await closing
                self.assertEqual(calls, [])
                self.assertIs(active[0x12], competitor)
                self.assertIs(transport._notification, registration)
                active.clear()
            with self.assertRaisesRegex(OSError, 'local callback removal failed'):
                await transport.disconnect()
            self.assertIs(transport._notification, registration)
            self.assertEqual(calls, ['remove'])
            await transport.disconnect()
            self.assertEqual(calls, ['remove', 'remove'])
            native_disconnect.assert_awaited_once()
            self.assertIsNone(transport._owner)
            callbacks[0](0x12, b'late')
            await asyncio.sleep(0)
            received.assert_not_called()
            await transport.connect(Mock())
            await transport.discover_services()
            await transport.start_notify(NOTIFY_UUID, received)
            await transport.stop_notify(NOTIFY_UUID)
        finally:
            loop.set_task_factory(original_factory)
            release.set()
            if start is not None:
                await asyncio.gather(start, return_exceptions=True)
            if closing is not None:
                await asyncio.gather(closing, return_exceptions=True)
            if 'registry' in locals():
                registry.clear()
                backend._notify_cancels.clear()
            await transport.disconnect()
