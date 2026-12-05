"""Exercise the complete registry guard across both cleanup paths and wrapper states."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from awox.frames import NOTIFY_UUID
from awox.transport import ConnectionLost
from test_bluetooth_reduction_round9 import cases, make_transport
from test_esphome_no_cccd_transport import FakeBackend


class ReductionRoundThirteen(unittest.IsolatedAsyncioTestCase):
    async def test_retained_backend_registry_matrix(self):
        for task_factory, transport_type, option in cases():
            for phase in ('pending', 'uncertain'):
                for wrapper in ('retained', 'cleared', 'replaced'):
                    with self.subTest(factory=task_factory, transport=transport_type.__name__,
                                      phase=phase, wrapper=wrapper):
                        await self.check_registry(task_factory, transport_type, option,
                                                  phase, wrapper, True)

    async def test_no_conflict_matrix(self):
        for task_factory, transport_type, option in cases():
            for phase in ('pending', 'uncertain'):
                for wrapper in ('retained', 'cleared', 'replaced'):
                    with self.subTest(factory=task_factory, transport=transport_type.__name__,
                                      phase=phase, wrapper=wrapper):
                        await self.check_registry(task_factory, transport_type, option,
                                                  phase, wrapper, False)

    async def test_other_registry_sources_remain_protected(self):
        for task_factory, transport_type, option in cases():
            for phase in ('pending', 'uncertain'):
                for wrapper, location in (('retained', 'original'), ('cleared', 'original'),
                                          ('replaced', 'original'), ('replaced', 'current'),
                                          ('replaced', 'both')):
                    with self.subTest(factory=task_factory, transport=transport_type.__name__,
                                      phase=phase, wrapper=wrapper, location=location):
                        await self.check_registry(task_factory, transport_type, option,
                                                  phase, wrapper, True, location=location)

    async def check_registry(self, task_factory, transport_type, option, phase, wrapper, conflict,
                             *, location='retained'):
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        transport = make_transport(transport_type, option)
        received, remove = Mock(), Mock()
        release, entered = asyncio.Event(), asyncio.Event()
        callbacks = []
        starting = None
        original_registry = retained_registry = replacement = None
        loop.set_task_factory(task_factory)
        try:
            await transport.connect(Mock())
            await transport.discover_services()
            owner = transport._owner
            client = transport._client
            backend = client._backend
            original_registry = backend._notify_cancels
            self.assertIs(owner.backend, backend)
            competitor = object()
            async def subscribe(address, handle, callback, timeout):
                callbacks.append(callback)
                entered.set()
                if phase == 'pending':
                    await release.wait()
                return AsyncMock(), remove

            backend.bluetooth_gatt_start_notify = subscribe
            starting = asyncio.create_task(transport.start_notify(NOTIFY_UUID, received))
            await asyncio.wait_for(entered.wait(), 1)
            if phase == 'pending':
                starting.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await starting
                release.set()
                await transport._notification.resource.subscription
            else:
                await starting
            registration = transport._notification
            # A different registry can become visible on the retained backend.
            # Keep the original dictionary empty, so it cannot hide the gap.
            original_registry.clear()
            retained_registry = backend._notify_cancels = {}
            replacement = FakeBackend() if wrapper == 'replaced' else None
            conflicts = []
            if conflict:
                if location == 'original':
                    conflicts.append(original_registry)
                if location in ('retained', 'both'):
                    conflicts.append(retained_registry)
                if location in ('current', 'both'):
                    conflicts.append(replacement._notify_cancels)
                for registry in conflicts:
                    registry[0x12] = competitor
            if phase == 'uncertain':
                with self.assertRaisesRegex(ConnectionLost, 'registry changed'):
                    await transport.stop_notify(NOTIFY_UUID)
                self.assertTrue(registration.resource.cleanup_uncertain)
            native_disconnect = client.disconnect
            async def disconnect():
                await native_disconnect()
                if wrapper == 'cleared':
                    client._backend = None
                elif wrapper == 'replaced':
                    client._backend = replacement
            client.disconnect = AsyncMock(side_effect=disconnect)
            if conflict:
                with self.assertRaisesRegex(ConnectionLost, 'another owner'):
                    await transport.disconnect()
                remove.assert_not_called()
                for registry in conflicts:
                    self.assertIs(registry[0x12], competitor)
                self.assertIs(transport._owner, owner)
                self.assertIs(owner.notification, registration)
                self.assertFalse(registration.valid)
                for registry in conflicts:
                    registry.clear()
            await transport.disconnect()
            remove.assert_called_once_with()
            client.disconnect.assert_awaited_once()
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
            if starting is not None:
                await asyncio.gather(starting, return_exceptions=True)
            if original_registry is not None:
                original_registry.clear()
            if retained_registry is not None:
                for registry in conflicts:
                    registry.clear()
            await transport.disconnect()


class GattLifecycleMatrix(unittest.IsolatedAsyncioTestCase):
    async def test_abandoned_worker_matrix(self):
        from awox.transport import OperationKind
        from test_bluetooth_reduction_equivalence import task_factories

        for factory in task_factories():
            for kind in OperationKind:
                for trigger in ('link loss', 'caller cancel', 'explicit close'):
                    for outcome in ('late success', 'late failure'):
                        with self.subTest(factory=factory, kind=kind,
                                          trigger=trigger, outcome=outcome):
                            await self.check_worker(factory, kind, trigger, outcome)

    async def check_worker(self, factory, kind, trigger, outcome):
        from types import SimpleNamespace
        from awox.transport import GattChannel, GattOperation, OperationKind

        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
        receive = Mock()
        saved_callbacks = []
        async def native(*args):
            if kind is OperationKind.ENABLE_NOTIFY:
                saved_callbacks.append(args[1])
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
            if outcome == 'late failure':
                raise OSError('late native failure')
            return b'ok' if kind is OperationKind.READ else 23 if kind is OperationKind.MTU else None

        io = AsyncMock(side_effect=native)
        backend = SimpleNamespace(connect=AsyncMock(), disconnect=AsyncMock(),
                                  read=io, write=io, request_mtu=io, start_notify=io, stop_notify=io)
        channel = GattChannel(backend, operation_timeout=1)
        operation = worker = None
        loop.set_task_factory(factory)
        try:
            await channel.connect(Mock())
            old_disconnect = backend.connect.call_args.args[0]
            operation = asyncio.create_task(channel.execute(
                GattOperation(kind, NOTIFY_UUID, b'packet'), receive))
            await asyncio.wait_for(entered.wait(), 1)
            worker = channel._operation
            if trigger == 'link loss':
                old_disconnect(8)
            elif trigger == 'caller cancel':
                operation.cancel()
            else:
                await channel.close()
            expected = asyncio.CancelledError if trigger == 'caller cancel' else ConnectionLost
            with self.assertRaises(expected):
                await operation
            self.assertFalse(channel.active)
            await asyncio.wait_for(cancelled.wait(), 1)
            self.assertFalse(worker.done())
            with self.assertRaisesRegex(ConnectionLost, 'GATT operation is still pending'):
                await channel.connect(Mock())
            if saved_callbacks:
                saved_callbacks[0](b'old before cleanup')
            receive.assert_not_called()
            release.set()
            done, _ = await asyncio.wait({worker}, timeout=1)
            self.assertEqual(done, {worker})
            await channel.close()
            backend.disconnect.assert_awaited_once()
            await channel.connect(Mock())
            generation = channel.generation
            old_disconnect(8)
            if saved_callbacks:
                saved_callbacks[0](b'old after reconnect')
            receive.assert_not_called()
            self.assertTrue(channel.active)
            self.assertEqual(channel.generation, generation)
            backend.write = AsyncMock()
            await channel.execute(GattOperation(OperationKind.WRITE, 'fresh', b'new'))
            backend.write.assert_awaited_once_with('fresh', b'new', True)
        finally:
            release.set()
            if operation is not None:
                await asyncio.gather(operation, return_exceptions=True)
            if worker is not None:
                await asyncio.gather(worker, return_exceptions=True)
            loop.set_task_factory(original_factory)
            await channel.close()
